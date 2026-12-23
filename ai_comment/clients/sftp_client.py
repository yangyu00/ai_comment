"""SFTP 客户端：所有同步 paramiko 调用集中在此，且全部带网络超时。

超时常量独立于环境变量，避免新增配置键；连接挂起不会吃满常驻批次的超期兜底。
"""

from __future__ import annotations

CONNECT_TIMEOUT = 30
BANNER_TIMEOUT = 30
AUTH_TIMEOUT = 30
CHANNEL_TIMEOUT = 60


def connect(config):
    import paramiko  # 惰性导入：离线测试不依赖 SSH 栈

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(
        config["SFTP_HOSTNAME"], config["SFTP_PORT"],
        config["SFTP_USERNAME"], config["SFTP_PASSWORD"],
        timeout=CONNECT_TIMEOUT,
        banner_timeout=BANNER_TIMEOUT,
        auth_timeout=AUTH_TIMEOUT,
    )
    return ssh


def fetch(ssh, remote_path: str, part_path: str) -> None:
    """先确认远端文件存在，再下载到临时路径；远端未就绪时 raise IOError。"""
    sftp = ssh.open_sftp()
    try:
        sftp.get_channel().settimeout(CHANNEL_TIMEOUT)
        sftp.stat(remote_path)
        sftp.get(remote_path, part_path)
    finally:
        sftp.close()


def upload(ssh, local_path: str, remote_path: str) -> None:
    sftp = ssh.open_sftp()
    try:
        sftp.get_channel().settimeout(CHANNEL_TIMEOUT)
        sftp.put(local_path, remote_path)
    finally:
        sftp.close()
