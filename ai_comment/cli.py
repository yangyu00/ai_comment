"""统一 CLI：配置加载 → 校验 → 调度 / 单次执行 / 清理 / 自检。

启动顺序固定为 configure_logging → apply_env_file → Settings.from_env → validate，
保证所有模块读到的都是同一份配置；缺凭据时以退出码 2 结束，不带空配置静默运行。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from .dotenv import apply_env_file
from .logging_conf import configure_logging
from .settings import ConfigurationError, Settings

logger = logging.getLogger(__name__)

TASK_NAMES = ("sftp_get", "ai_comment", "sftp_put")


def parse_args(argv: list | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="营业厅人员 AI 绩效评语每日批处理服务")
    parser.add_argument(
        "--once", metavar="DATE",
        help="立即跑一次；DATE 支持 YYYY-MM-DD / YYYYMMDD / YYYYMMDD000000",
    )
    parser.add_argument(
        "--spec", type=int, default=0,
        help="只执行流水线某一步：1=sftp_get, 2=ai_comment, 3=sftp_put，从 1 开始",
    )
    parser.add_argument("--cleanup-only", action="store_true", help="只做一次保留期清理")
    parser.add_argument("--check", action="store_true", help="只校验配置与路径，不连任何外部服务")
    parser.add_argument("--log-level", default="INFO", help="日志级别，默认 INFO")
    parser.add_argument("--env-file", default=None, metavar="PATH", help="指定 .env 路径")
    parser.add_argument("--no-env-file", action="store_true", help="完全忽略 .env，只使用进程环境变量")
    args = parser.parse_args(argv)
    if args.once and args.cleanup_only:
        parser.error("--once 不能与 --cleanup-only 同时使用")
    if args.check and (args.once or args.cleanup_only):
        parser.error("--check 不能与 --once / --cleanup-only 同时使用")
    if not 0 <= args.spec <= 3:
        parser.error("--spec 只能是 0（全部）或 1~3")
    if args.spec and not args.once:
        parser.error("--spec 仅在 --once 下有效")
    return args


def parse_trigger_date(raw: str) -> datetime:
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y%m%d000000"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise ConfigurationError(f"非法日期 {raw!r}，应为 YYYY-MM-DD / YYYYMMDD / YYYYMMDD000000")


def _task_pipeline(settings: Settings, trigger_time: datetime):
    from ai_comment.tasks.ai_comment import ai_comment
    from ai_comment.tasks.sftp_service import sftp_get, sftp_put

    cfg = settings.transport_config(trigger_time)
    return [
        (sftp_get, (cfg,), {}),
        (ai_comment, (cfg,), {}),
        (sftp_put, (cfg,), {}),
    ]


async def run_pipeline(settings: Settings, trigger_time: datetime, spec: int = 0) -> None:
    """单次执行：按 spec 裁剪流水线，交给顺序调度器同步执行。"""
    from ai_comment.tools.scheduler import SequentialTaskScheduler

    scheduler = SequentialTaskScheduler()
    tasks = _task_pipeline(settings, trigger_time)
    if spec:
        tasks = [tasks[spec - 1]]
    scheduler.create_batch(tasks=tasks, trigger_time=trigger_time)
    await scheduler.start_sync()


async def run_daily(settings: Settings) -> None:
    """常驻每日调度，复用 @schedule_at 的每天 / 每月触发语义。"""
    from ai_comment.tools.scheduler import SequentialTaskScheduler, schedule_at

    async def _cycle():
        trigger_time = settings.trigger_time(datetime.now())
        scheduler = SequentialTaskScheduler()
        scheduler.create_batch(
            tasks=_task_pipeline(settings, trigger_time),
            trigger_time=trigger_time,
        )
        await scheduler.start_async()

    decorated = schedule_at(
        hour=settings.update_hour,
        minute=settings.update_minute,
        second=settings.update_second,
        day_of_month=settings.update_day_of_month,
    )(_cycle)
    await decorated()


async def run(settings: Settings, args: argparse.Namespace) -> None:
    settings.ensure_directories()
    if args.check:
        sample = settings.file_inner_time_str(datetime.now())
        logger.info(
            "配置自检通过：调度 %02d:%02d:%02d+%ds，批次 %d，输入 %s，输出 %s，示例时间戳 %s",
            settings.update_hour, settings.update_minute, settings.update_second,
            settings.delay_second, settings.batch_size,
            settings.local_input_dir, settings.local_output_dir, sample,
        )
        return

    if args.cleanup_only:
        from .retention import cleanup

        await asyncio.to_thread(cleanup, settings)
        return

    if args.once:
        trigger_time = parse_trigger_date(args.once)
        logger.info("单次执行：date=%s, spec=%s", trigger_time.date(), args.spec or "全部")
        await run_pipeline(settings, trigger_time, args.spec)
        return

    logger.info("常驻调度启动，每日 %02d:%02d:%02d 触发", settings.update_hour,
                settings.update_minute, settings.update_second)
    await run_daily(settings)


def main(argv: list | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.log_level)

    if not args.no_env_file:
        loaded = apply_env_file(Path(args.env_file) if args.env_file else None)
        logger.info("已从 .env 加载 %d 项配置", len(loaded))
    else:
        logger.info("已跳过 .env，仅使用进程环境变量")

    try:
        settings = Settings.from_env()
        settings.validate(strict=not (args.cleanup_only or args.check))
    except (ConfigurationError, ValueError) as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        asyncio.run(run(settings, args))
    except (RuntimeError, OSError) as exc:
        print(f"启动失败: {exc}", file=sys.stderr)
        return 3
    return 0
