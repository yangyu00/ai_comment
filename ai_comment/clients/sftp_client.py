"""SFTP 客户端：所有同步 paramiko 调用集中在此，且全部带网络超时。

超时常量独立于环境变量，避免新增配置键；连接挂起不会吃满常驻批次的超期兜底。
异常分型是本模块的关键契约：

* ``SftpConnectionError``：连接 / 认证 / 信道类故障，轮询上游文件不会自愈，
  由流水线立即上抛（CLI 归为退出码 2）；
* ``RemoteNotReadyError``（IOError 子类）：远端输入尚未就绪或传输中断，
  由 ``pipeline/fetch.py`` 按 ``AC_INTERVAL_SECONDS`` 轮询重试。
"""

from __future__ import annotations

CONNECT_TIMEOUT = 30
BANNER_TIMEOUT = 30
AUTH_TIMEOUT = 30
CHANNEL_TIMEOUT = 60


class SftpConnectionError(RuntimeError):
    """SFTP 连接 / 认证 / 信道故障，属于配置或环境类错误。"""


class RemoteNotReadyError(IOError):
    """远端输入文件尚未就绪或本次下载中断，可重试。"""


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
        raise SftpConnectionError(f"SFTP 连接或认证失败: {exc}") from exc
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


def upload(ssh, local_path: str, remote_path: str) -> None:
    sftp = _open_sftp(ssh)
    try:
        sftp.put(local_path, remote_path)
    finally:
        sftp.close()
