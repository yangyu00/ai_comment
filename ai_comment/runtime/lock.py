"""跨进程批次互斥：fcntl 文件锁，补上进程内 asyncio.Lock 覆盖不到的场景。"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    import fcntl
except ImportError:  # 目标平台为 Linux/glibc；其它平台退化为无跨进程锁
    fcntl = None


def acquire(path: Path):
    """非阻塞获取排他锁；拿不到返回 None（说明另一实例正在跑批次）。"""
    if fcntl is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def release(fd) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
