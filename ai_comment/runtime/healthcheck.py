"""容器 HEALTHCHECK：区分「进程活着」与「调度/批次仍在推进」。

判定顺序：
1. PID 1 命令行仍为 ai_comment（无 /proc 的平台跳过此项）；
2. 若 ``output/`` 下尚无状态文件（启动期）→ 仅凭进程存活判健康；
3. 每条业务线的 ``heartbeat_at`` 未超过其自带的 ``stale_seconds``；
4. 可选：连续失败次数达到 ``AI_COMMENT_FAILURE_UNHEALTHY_THRESHOLD`` 判不健康
   （默认 0 = 关闭）。默认关闭是刻意的：整体 unhealthy 可能触发容器重启，反而
   打断其它正常业务线；批次失败应读状态文件由编排层按业务线告警。

仅依赖标准库与挂卷内的源码，不读取 .env、不连外部服务。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from .status import DEFAULT_STALE_SECONDS, status_glob

_PROC_CMDLINE = Path("/proc/1/cmdline")


def check(root: Path | None = None, now: datetime | None = None) -> tuple[bool, str]:
    root = root or Path(os.environ.get("AI_COMMENT_PROJECT_ROOT") or Path.cwd())
    now = now or datetime.now()

    if _PROC_CMDLINE.is_file() and b"ai_comment" not in _PROC_CMDLINE.read_bytes():
        return False, "PID 1 已不是 ai_comment 常驻进程"

    statuses = sorted((root / "output").glob(status_glob()))
    if not statuses:
        return True, "PID 1 存活；尚无业务线状态文件（启动期）"

    threshold = int(os.environ.get("AI_COMMENT_FAILURE_UNHEALTHY_THRESHOLD", "0") or 0)
    for path in statuses:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            return False, f"状态文件 {path.name} 无法解析: {exc}"
        raw = data.get("heartbeat_at")
        if not raw:
            return False, f"{path.name} 缺少 heartbeat_at"
        try:
            heartbeat = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            return False, f"{path.name} 的 heartbeat_at 非法: {raw!r}"
        stale = float(data.get("stale_seconds", DEFAULT_STALE_SECONDS))
        age = (now - heartbeat).total_seconds()
        if age > stale:
            return False, (f"{path.name} 心跳已陈旧 {age:.0f}s > {stale:.0f}s"
                           f"（phase={data.get('phase')}）")
        if threshold and int(data.get("consecutive_failures", 0) or 0) >= threshold:
            return False, (f"{path.name} 连续失败 "
                           f"{data.get('consecutive_failures')} 次: {data.get('last_error')}")
    return True, f"PID 1 存活，{len(statuses)} 条业务线心跳新鲜"


def main() -> int:
    ok, reason = check()
    print(f"healthcheck: {'healthy' if ok else 'unhealthy'} - {reason}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
