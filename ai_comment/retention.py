"""保留期清理：本地输入 / 输出产物与中断残留，保证磁盘有界。

- 命中文件名契约的文件按「文件名内 8 位日期」判断是否过期，不依赖 mtime；
- .part / .tmp / -wal / -shm 等中断残留一并清理；
- AC_RETENTION_DRY_RUN=true 时只返回候选清单，不删除任何文件；
- 清理入口为 --cleanup-only 与 run.sh cleanup，正常流水线启动前也会执行一次。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

INPUT_CLEANUP_RE = re.compile(r"^F09219(\d{8})\d{6}\.csv$")
OUTPUT_CLEANUP_RE = re.compile(r"^(?:WA0285)(\d{8})\d{6}\.csv$")
TMP_SUFFIXES = (".part", ".tmp", "-wal", "-shm")


def _is_expired(name: str, patterns, cutoff: str) -> bool:
    for pattern in patterns:
        matched = pattern.match(name)
        if matched and matched.group(1) < cutoff:
            return True
    return False


def cleanup(settings, now: datetime | None = None) -> dict:
    """执行一次本地清理，返回 removed / candidates / dry_run。"""
    now = now or datetime.now()
    cutoff = (now - timedelta(days=settings.retention_days)).strftime("%Y%m%d")
    directories = [settings.local_input_dir, settings.local_output_dir]
    patterns = (INPUT_CLEANUP_RE, OUTPUT_CLEANUP_RE)

    candidates: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if path.name.endswith(TMP_SUFFIXES) or _is_expired(path.name, patterns, cutoff):
                candidates.append(path)

    if settings.retention_dry_run:
        logger.info("保留期清理（dry-run）：%d 个候选文件，截止日期 %s", len(candidates), cutoff)
        return {"removed": [], "candidates": [str(p) for p in candidates], "dry_run": True}

    removed: list[str] = []
    for path in candidates:
        try:
            path.unlink()
            removed.append(str(path))
        except OSError as exc:
            logger.warning("清理失败 %s: %s", path, exc)
    logger.info("保留期清理完成：删除 %d 个文件，截止日期 %s", len(removed), cutoff)
    return {"removed": removed, "candidates": [str(p) for p in candidates], "dry_run": False}
