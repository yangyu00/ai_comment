"""SFTP 客户端：所有同步 paramiko 调用集中在此，且全部带网络超时。

超时常量独立于环境变量，避免新增配置键；连接挂起不会吃满常驻批次的超期兜底。
异常分型是本模块的关键契约：

* ``SftpConnectionError``：认证 / 参数 / 信道类故障，轮询不会自愈，
  由流水线立即上抛（CLI 归为退出码 2）；
* ``RemoteNotReadyError``（IOError 子类）：远端输入尚未就绪、连接暂时不可用
  或传输中断，由 ``pipeline/fetch.py`` / ``pipeline/upload.py`` 按各自预算重试。

回传与本地原子写同口径：先 put 到带 PID 的 ``.part``，取消检查通过后才
rename 成正式远端文件名，避免超时取消的残留线程留下半截文件被下游定长解析。
远端 ``.part`` 残留不由本地保留期清理回收（``retention.cleanup`` 只扫本地
inbox/ 与 output/），需要远端侧的保留策略 / 运维处理；它不会被下游定长解析误认。
"""

from __future__ import annotations

import os

CONNECT_TIMEOUT = 30
BANNER_TIMEOUT = 30
AUTH_TIMEOUT = 30
CHANNEL_TIMEOUT = 60


class SftpConnectionError(RuntimeError):
    """SFTP 连接 / 认证 / 信道故障，属于配置或环境类错误。"""


class RemoteNotReadyError(IOError):
    """远端输入文件尚未就绪、连接暂时不可用或传输中断，可重试。"""


# 认证 / 参数类异常不会因轮询而自愈；按异常类型识别而非类名字符串，
# paramiko 升级改类名时不会把认证失败误判为可重试、空转整个轮询预算。
_AUTH_EXC_ATTRS = ("AuthenticationException", "BadHostKeyException")


def _classify_connect_error(exc: Exception, paramiko_module) -> Exception:
    """把 paramiko.connect 的异常映射到快速失败 / 可重试两类。

    ``paramiko.AuthenticationException`` 覆盖了 BadAuthenticationType /
    PartialAuthentication / PasswordRequiredException 等子类；BadHostKeyException
    是主机密钥类配置错误。二者与参数类错误一样不可由轮询自愈。
    """
    auth_types = tuple(
        cls for cls in (getattr(paramiko_module, name, None) for name in _AUTH_EXC_ATTRS)
        if isinstance(cls, type) and issubclass(cls, BaseException)
    )
    if isinstance(exc, (ValueError, TypeError)) or (auth_types and isinstance(exc, auth_types)):
        return SftpConnectionError(f"SFTP 连接或认证失败: {exc}")
    return RemoteNotReadyError(f"SFTP 连接暂不可用（可重试）: {exc}")


def connect(config):
    import paramiko  # 惰性导入：离线测试不依赖 SSH 栈

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(
            config["SFTP_HOSTNAME"], config["SFTP_PORT"],
            config["SFTP_USERNAME"], config["SFTP_PASSWORD"],
            timeout=CONNECT_TIMEOUT,
            banner_timeout=BANNER_TIMEOUT,
            auth_timeout=AUTH_TIMEOUT,
        )
    except Exception as exc:
        ssh.close()
        raise _classify_connect_error(exc, paramiko) from exc
    return ssh


def _open_sftp(ssh):
    try:
        sftp = ssh.open_sftp()
        sftp.get_channel().settimeout(CHANNEL_TIMEOUT)
        return sftp
    except Exception as exc:
        raise SftpConnectionError(f"SFTP 信道打开失败: {exc}") from exc


def fetch(ssh, remote_path: str, part_path: str) -> None:
    """先确认远端文件存在，再下载到临时路径；未就绪时 raise RemoteNotReadyError。"""
    sftp = _open_sftp(ssh)
    try:
        try:
            sftp.stat(remote_path)
        except IOError as exc:
            raise RemoteNotReadyError(f"远端文件不可用 {remote_path}: {exc}") from exc
        try:
            sftp.get(remote_path, part_path)
        except IOError as exc:
            raise RemoteNotReadyError(f"远端文件下载中断 {remote_path}: {exc}") from exc
    finally:
        sftp.close()


def upload(ssh, local_path: str, remote_path: str, cancel_check=None) -> bool:
    """原子回传；返回是否真的落了正式文件名。

    ``cancel_check`` 在 put 完成后、rename 之前再查一次：批次超期取消时，
    to_thread 里已启动的同步 IO 无法中断，但至少不会把半成品 rename 成正式产物。
    """
    part = f"{remote_path}.{os.getpid()}.part"
    sftp = _open_sftp(ssh)
    try:
        try:
            sftp.put(local_path, part)
        except IOError:
            # 中断的 .part 不冒充正式文件，也不占用下次重试的远端名
            try:
                sftp.remove(part)
            except IOError:
                pass
            raise
        if cancel_check is not None and cancel_check():
            try:
                sftp.remove(part)
            except IOError:
                pass  # 远端残留不由本地清理回收，不冒充正式文件
            return False
        sftp.rename(part, remote_path)
    finally:
        sftp.close()
    return True
