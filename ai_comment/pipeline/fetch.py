"""阶段 0：等待触发时间后拉取远端输入文件（原子下载）。

同步 paramiko 调用统一放到线程池；连接与信道均有超时，不会无限挂起。
异常分型：``SftpConnectionError`` 属认证/参数/信道类故障，立即上抛不轮询；
``RemoteNotReadyError``（IOError）才是「上游文件未就绪或连接暂时不可用」，按预算重试。

``FETCH_DEADLINE`` 由 CLI 按「等待触发 + 轮询 + 单次 IO 上界」算出并下发，
取数在截止前主动收尾，不会在最后一次重试前被外层 ``asyncio.wait_for`` 掐断。
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime

from ai_comment.clients import sftp_client
from ai_comment.common.atomic_io import atomic_download, is_cancelled

logger = logging.getLogger(__name__)


class SftpFetchError(RuntimeError):
    """远端输入文件在重试次数内不可用。"""


def _input_ready(local_path: str) -> bool:
    return os.path.exists(local_path) and os.path.getsize(local_path) > 0


async def _wait_until_wall_clock(target: datetime, deadline: datetime | None) -> None:
    """等待触发时刻：每轮按 datetime.now() 重算剩余，天然覆盖时钟跳变 / 唤醒过早。

    asyncio.sleep 基于单调钟，而 target 基于墙上钟；宿主机休眠 / NTP 跳变 / VM
    挂起会让两者背离，唤醒后必须复核真的到达了触发时刻（与 schedule_at 同口径）。
    deadline 由批次预算裁剪，取数不会因复核循环侵占回传预留。
    """
    while True:
        remaining = (target - datetime.now()).total_seconds()
        if remaining <= 0:
            return
        step = min(remaining, (deadline - datetime.now()).total_seconds()) \
            if deadline is not None else remaining
        if step <= 0:
            return
        await asyncio.sleep(step)
        if (target - datetime.now()).total_seconds() > 0:
            logger.warning("时钟跳变或唤醒过早，继续等待至 %s",
                           target.strftime("%Y-%m-%d %H:%M:%S"))


def _fetch_once(config, remote_path: str, local_path: str) -> None:
    if is_cancelled(config):
        return
    ssh = sftp_client.connect(config)
    try:
        atomic_download(lambda part: sftp_client.fetch(ssh, remote_path, part), local_path,
                        cancel_check=lambda: is_cancelled(config))
    finally:
        ssh.close()


async def sftp_get(config):
    """等待触发时间后，按间隔与重试次数拉取远端输入文件。"""
    trigger_time = config["trigger_time"]
    interval_seconds = config["INTERVAL_SECONDS"]
    retry_times = config["RETRY_TIMES"]
    remote_path = config["REMOTE_INPUT_PATH"]
    local_path = config["INPUT_PATH"]
    deadline = config.get("FETCH_DEADLINE")

    def _bounded_sleep(seconds: float) -> float:
        """按批次截止裁剪休眠，返回实际可休眠秒数。"""
        if deadline is None:
            return seconds
        return min(seconds, (deadline - datetime.now()).total_seconds())

    for attempt in range(1, retry_times + 1):
        if deadline is not None and datetime.now() >= deadline:
            raise SftpFetchError(
                f"取数已达批次截止时间 {deadline:%Y-%m-%d %H:%M:%S}，主动停止轮询")
        now = datetime.now()
        if now < trigger_time:
            logger.info("早于 %s, sftp_get 将休眠 %.0f 秒",
                        trigger_time.strftime("%Y-%m-%d %H:%M:%S"),
                        max(0, (trigger_time - now).total_seconds()))
            await _wait_until_wall_clock(trigger_time, deadline)

        if not _input_ready(local_path):
            logger.info("待处理文件未存在本地，尝试从远端拉取，远端路径: %s", remote_path)
            try:
                await asyncio.to_thread(_fetch_once, config, remote_path, local_path)
            except sftp_client.SftpConnectionError:
                logger.error("SFTP 连接/认证类故障，轮询无法自愈，立即上抛")
                raise
            except IOError as exc:
                # RemoteNotReadyError / 传输中断：按取数预算平稳重试
                logger.warning("远端文件尚未就绪（第 %d/%d 次）: %s", attempt, retry_times, exc)
            # 其余异常（编程错误、契约漂移等）直接上抛，由调度器包装后
            # 经退出码 3 / 监督循环暴露，不再伪装成「文件未就绪」空转轮询

        if _input_ready(local_path):
            logger.info("现本地存在待处理文件，本地路径: %s", local_path)
            return

        if attempt < retry_times:
            wait_seconds = _bounded_sleep(interval_seconds)
            logger.warning("文件拉取失败，等待 %s 秒后重试...", max(0, wait_seconds))
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)

    raise SftpFetchError(f"远端输入文件在 {retry_times} 次轮询后仍不可用: {remote_path}")
