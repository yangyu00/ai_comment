"""保留期清理：本地输入 / 输出产物与中断残留，保证磁盘有界。

- 命中文件名契约的文件按「文件名内 8 位日期」判断是否过期，不依赖 mtime；
- 匹配正则由 Settings 的命名契约动态生成；
- .part / .tmp 中断残留一并清理，但默认只清理超过 1 小时的（避免误删另一实例
  正在写的半成品）；tmp_max_age_seconds=0 表示不做年龄保护；
- 残留作用域 tmp_scope：``all``（默认，启动前 / --cleanup-only）清理全部残留；
  ``profile``（常驻每批次收尾）只清理本业务线命名契约前缀的残留。三条线共用
  inbox/ 与 output/，不加归属过滤会让 A 线收尾时删掉 B 线正在写的半成品。
- 常驻模式由 cli._run_batch_cycle 在每次批次结束后执行一次，启动前与 --cleanup-only 也各执行一次。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

TMP_SUFFIXES = (".part", ".tmp")
TMP_MAX_AGE_SECONDS = 3600


def _patterns(settings):
    # 输入 / 输出后缀可不同（随销月度业务线为 .AVL → .csv），清理规则分别跟随
    in_suffix = re.escape(settings.effective_suffix("input"))
    out_suffix = re.escape(settings.effective_suffix("output"))
    return (
        re.compile(rf"^{re.escape(settings.input_prefix)}(\d{{8}})\d{{6}}\.{in_suffix}$"),
        re.compile(rf"^{re.escape(settings.output_prefix_csv)}(\d{{8}})\d{{6}}\.{out_suffix}$"),
    )


def _is_expired(name: str, patterns, cutoff: str) -> bool:
    for pattern in patterns:
        matched = pattern.match(name)
        if matched and matched.group(1) < cutoff:
            return True
    return False


def _belongs_to_profile(name: str, settings) -> bool:
    """临时残留是否由本业务线的命名契约产生（正式产物名 + PID + .part/.tmp）。"""
    return any(name.startswith(prefix) for prefix in
               (settings.input_prefix, settings.output_prefix_csv) if prefix)


def cleanup(settings, now: datetime | None = None,
            tmp_max_age_seconds: float = TMP_MAX_AGE_SECONDS,
            tmp_scope: str = "all") -> dict:
    """执行一次本地清理，返回 removed / candidates / dry_run。

    ``tmp_scope="profile"`` 用于并行常驻时单线批次收尾：只回收本线残留，
    其它业务线的活跃半成品交给它们自己的批次收尾 / 启动前清理处理。
    """
    if tmp_scope not in ("all", "profile"):
        raise ValueError(f"未知残留作用域: {tmp_scope!r}")
    now = now or datetime.now()
    cutoff = (now - timedelta(days=settings.retention_days)).strftime("%Y%m%d")
    directories = [settings.local_input_dir, settings.local_output_dir]
    patterns = _patterns(settings)

    candidates: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if path.name.endswith(TMP_SUFFIXES):
                if tmp_scope == "profile" and not _belongs_to_profile(path.name, settings):
                    continue
                age = now.timestamp() - path.stat().st_mtime
                if tmp_max_age_seconds > 0 and age < tmp_max_age_seconds:
                    continue
                candidates.append(path)
            elif _is_expired(path.name, patterns, cutoff):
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
