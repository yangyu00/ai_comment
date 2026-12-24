"""阶段 2：校验结果文件存在且非空后回传。"""

from __future__ import annotations

import asyncio
import logging
import os

from ai_comment.clients import sftp_client

logger = logging.getLogger(__name__)


class SftpUploadError(RuntimeError):
    """本地结果文件缺失或回传失败。"""


def _cancelled(config) -> bool:
    event = config.get("CANCEL_EVENT")
    return event is not None and event.is_set()


def _upload_once(config, local_path: str, remote_path: str) -> bool:
    """返回是否真的完成回传；批次已取消时不得被上层记为成功。"""
    if _cancelled(config):
        return False
    ssh = sftp_client.connect(config)
    try:
        sftp_client.upload(ssh, local_path, remote_path)
    finally:
        ssh.close()
    return True


async def sftp_put(config):
    local_path = config["OUTPUT_PATH"]
    remote_path = config["REMOTE_OUTPUT_PATH"]

    if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
        raise SftpUploadError(f"本地结果文件不存在或为空，拒绝回传: {local_path}")
    try:
        uploaded = await asyncio.to_thread(_upload_once, config, local_path, remote_path)
    except Exception as exc:
        raise SftpUploadError(f"SFTP 回传失败: {exc}") from exc
    if not uploaded:
        raise SftpUploadError("批次已取消，未执行回传")
    logger.info("传输 %s 完成", local_path)
