"""阶段 0：等待触发时间后拉取远端输入文件（原子下载）。

同步 paramiko 调用统一放到线程池；连接与信道均有超时，不会无限挂起。
异常分型：``SftpConnectionError`` 属配置/环境类故障，立即上抛不轮询；
``RemoteNotReadyError``（IOError）才是「上游文件未就绪」，按预算重试。
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime

from ai_comment.clients import sftp_client
from .atomic_io import atomic_download

logger = logging.getLogger(__name__)


class SftpFetchError(RuntimeError):
    """远端输入文件在重试次数内不可用。"""


def _input_ready(local_path: str) -> bool:
    return os.path.exists(local_path) and os.path.getsize(local_path) > 0


def _cancelled(config) -> bool:
    """批次已被超时/取消，避免残留线程再启动一次外部 IO。"""
    event = config.get("CANCEL_EVENT")
    return event is not None and event.is_set()


def _fetch_once(config, remote_path: str, local_path: str) -> None:
    if _cancelled(config):
        return
    ssh = sftp_client.connect(config)
    try:
        atomic_download(lambda part: sftp_client.fetch(ssh, remote_path, part), local_path)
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

        if not _input_ready(local_path):
            logger.info("待处理文件未存在本地，尝试从远端拉取，远端路径: %s", remote_path)
            try:
                await asyncio.to_thread(_fetch_once, config, remote_path, local_path)
            except sftp_client.SftpConnectionError:
                logger.error("SFTP 连接/认证类故障，轮询无法自愈，立即上抛")
                raise
            except IOError as exc:
                logger.warning("远端文件尚未就绪（第 %d/%d 次）: %s", attempt, retry_times, exc)
            except Exception as exc:
                logger.warning("SFTP 拉取异常（第 %d/%d 次）: %s", attempt, retry_times, exc)

        if _input_ready(local_path):
            logger.info("现本地存在待处理文件，本地路径: %s", local_path)
            return

        if attempt < retry_times:
            logger.warning("文件拉取失败，等待 %s 秒后重试...", interval_seconds)
            await asyncio.sleep(interval_seconds)

    raise SftpFetchError(f"远端输入文件在 {retry_times} 次轮询后仍不可用: {remote_path}")
