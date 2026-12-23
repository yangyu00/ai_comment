"""SFTP 取数与回传：同步 paramiko 调用统一放到线程池，避免阻塞事件循环。

取数轮询耗尽、回传失败都上抛异常，由调度器转为批次失败与非零退出码，
不再出现「文件没拉到 / 回传失败但容器健康常驻」的静默状态。
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime

logger = logging.getLogger(__name__)


class SftpFetchError(RuntimeError):
    """远端输入文件在重试次数内不可用。"""


class SftpUploadError(RuntimeError):
    """本地结果文件缺失或回传失败。"""


def _connect(config):
    import paramiko  # 惰性导入：离线测试不依赖 SSH 栈

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(config["SFTP_HOSTNAME"], config["SFTP_PORT"],
                config["SFTP_USERNAME"], config["SFTP_PASSWORD"])
    return ssh


def _fetch_once(config, remote_path: str, local_path: str) -> None:
    ssh = _connect(config)
    try:
        sftp = ssh.open_sftp()
        try:
            sftp.stat(remote_path)  # 远端文件不存在时 raise IOError
            sftp.get(remote_path, local_path)
        finally:
            sftp.close()
    finally:
        ssh.close()


def _upload_once(config, local_path: str, remote_path: str) -> None:
    ssh = _connect(config)
    try:
        sftp = ssh.open_sftp()
        try:
            sftp.put(local_path, remote_path)
        finally:
            sftp.close()
    finally:
        ssh.close()


async def sftp_get(config):
    """等待触发时间后，按间隔与重试次数拉取远端输入文件。"""
    trigger_time = config["trigger_time"]
    interval_seconds = config["INTERVAL_SECONDS"]
    retry_times = config["RETRY_TIMES"]
    remote_path = config["REMOTE_INPUT_PATH"]
    local_path = config["INPUT_PATH"]

    for attempt in range(1, retry_times + 1):
        now = datetime.now()
        if now < trigger_time:
            wait_seconds = (trigger_time - now).total_seconds()
            logger.info("早于 %s, sftp_get 将休眠 %.0f 秒",
                        trigger_time.strftime("%Y-%m-%d %H:%M:%S"), wait_seconds)
            await asyncio.sleep(wait_seconds)

        if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
            logger.info("待处理文件未存在本地，尝试从远端拉取，远端路径: %s", remote_path)
            try:
                await asyncio.to_thread(_fetch_once, config, remote_path, local_path)
            except IOError as exc:
                logger.warning("远端文件尚未就绪（第 %d/%d 次）: %s", attempt, retry_times, exc)
            except Exception as exc:
                logger.warning("SFTP 拉取异常（第 %d/%d 次）: %s", attempt, retry_times, exc)

        if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
            logger.info("现本地存在待处理文件，本地路径: %s", local_path)
            return

        if attempt < retry_times:
            logger.warning("文件拉取失败，等待 %s 秒后重试...", interval_seconds)
            await asyncio.sleep(interval_seconds)

    raise SftpFetchError(f"远端输入文件在 {retry_times} 次轮询后仍不可用: {remote_path}")


async def sftp_put(config):
    local_path = config["OUTPUT_PATH"]
    remote_path = config["REMOTE_OUTPUT_PATH"]

    if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
        raise SftpUploadError(f"本地结果文件不存在或为空，拒绝回传: {local_path}")
    try:
        await asyncio.to_thread(_upload_once, config, local_path, remote_path)
    except Exception as exc:
        raise SftpUploadError(f"SFTP 回传失败: {exc}") from exc
    logger.info("传输 %s 完成", local_path)
