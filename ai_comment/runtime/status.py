"""批次状态与心跳：让「进程存活」与「批次成功」成为两个可判定的信号。

常驻模式下监督循环会吞掉批次异常，进程不退出、退出码 3 与 RestartCount 都不会
出现，HEALTHCHECK 若只探 PID 1 就会长期显示 healthy。本模块在 ``output/`` 下为
每条业务线维护一份 ``.batch.<业务线>.status``：

* 批次开始写 ``phase=running``，执行期间按 ``AC_STATUS_HEARTBEAT_SECONDS`` 刷新
  ``heartbeat_at``（月度线一次批次可达数周，心跳不能只在收尾时更新）；
* 收尾写 ``last_result`` / ``last_success_at`` / ``last_failure_at`` /
  ``last_error`` / ``consecutive_failures``，供编排层告警；
* 状态文件自带 ``stale_seconds``（由配置单源给出），健康检查据此判定卡死。

写入一律 best-effort：状态目录不可写时只记 warning，绝不因可观测性影响批次。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from ai_comment.common.atomic_io import atomic_text_write

logger = logging.getLogger(__name__)

STATUS_PREFIX = ".batch."
STATUS_SUFFIX = ".status"
DEFAULT_STALE_SECONDS = 300


def status_path(settings) -> Path:
    """本业务线状态文件（与锁文件同目录、不同后缀，互不干扰）。"""
    return settings.local_output_dir / f"{STATUS_PREFIX}{settings.profile}{STATUS_SUFFIX}"


def status_glob() -> str:
    return f"{STATUS_PREFIX}*{STATUS_SUFFIX}"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def read_status(settings) -> dict:
    """读取状态；缺失或损坏一律返回空 dict。"""
    try:
        data = json.loads(status_path(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def write_status(settings, **fields) -> None:
    """合并字段后原子写回，自动刷新心跳、pid 与 stale 口径。"""
    path = status_path(settings)
    try:
        # 生产路径由 Settings.ensure_directories / file_lock.acquire 保证目录存在；
        # 这里不主动 mkdir，避免在离线自检等场景往非预期目录落文件。
        if not path.parent.is_dir():
            return
        data = read_status(settings)
        data.update(fields)
        data.update({
            "profile": settings.profile,
            "pid": os.getpid(),
            "heartbeat_at": _now(),
            "stale_seconds": float(getattr(settings, "status_stale_seconds",
                                           DEFAULT_STALE_SECONDS)),
        })
        with atomic_text_write(path) as file:
            file.write(json.dumps(data, ensure_ascii=False, sort_keys=True))
    except Exception as exc:  # 状态写入不得改变批次结果
        logger.warning("[%s] 批次状态写入失败（不影响批次）: %s", settings.profile, exc)


def record_start(settings, phase: str = "running") -> None:
    """批次（或常驻循环）开始，写入可被健康检查观察到的基线。"""
    write_status(settings, phase=phase, batch_started_at=_now())


def record_heartbeat(settings) -> None:
    """批次进行中刷新心跳，不改动 last_result / 失败计数。

    调用方（批次内 _heartbeat_loop 与空闲期 schedule_at 回调）都按
    ``AC_STATUS_HEARTBEAT_SECONDS`` 触发，但落盘按 ``stale_seconds / 3`` 降频：
    只在文件里的心跳确实变旧时才做一次原子替换写，避免三线常驻每 60s 就产生
    一次 os.replace（一天约 4320 次）。该间隔使最坏新鲜度仍远小于陈旧阈值；
    外部把 heartbeat_at 改旧时能立即补写，状态目录解析口径不变。
    """
    path = status_path(settings)
    if not path.is_file():
        write_status(settings)
        return
    data = read_status(settings)
    min_interval = float(getattr(settings, "status_stale_seconds",
                                 DEFAULT_STALE_SECONDS)) / 3
    raw = data.get("heartbeat_at")
    if raw:
        try:
            age = (datetime.now() - datetime.fromisoformat(raw)).total_seconds()
            if age < min_interval:
                return
        except (TypeError, ValueError):
            pass
    write_status(settings)


def record_idle(settings) -> None:
    """常驻启动后、尚未进入批次时的基线状态。"""
    write_status(settings, phase="idle", batch_started_at=None)


def record_result(settings, result: str, error: BaseException | str | None = None) -> None:
    """收尾：success 清零连续失败，failure 累加并留下错误摘要。"""
    previous = read_status(settings)
    consecutive = int(previous.get("consecutive_failures", 0) or 0)
    fields = {
        "phase": "idle",
        "batch_started_at": None,
        "last_result": result,
        "last_error": None,
    }
    now = _now()
    if result == "success":
        consecutive = 0
        fields["last_success_at"] = now
    elif result == "failure":
        consecutive += 1
        fields["last_failure_at"] = now
        fields["last_error"] = str(error)[:500] if error else None
    fields["consecutive_failures"] = consecutive
    write_status(settings, **fields)
