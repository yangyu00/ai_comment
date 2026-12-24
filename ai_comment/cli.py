"""统一 CLI：配置加载 → 校验 → 调度 / 单次执行 / 清理 / 自检。

启动顺序固定为 configure_logging → apply_env_file → resolve_profiles →
逐业务线 Settings.from_env(profile=...) → validate；配置实例由 run() 显式下传，
无进程内全局单例。

**常驻启动同时调度全部启用的业务线**（默认 frontline / suixiao / zhixiao 三条
平级同启），每条业务线按自己的 SETTING_DEFAULTS 调度时刻独立唤起；`--profile`
只用于 `--check` / `--once` 定位单条业务线，不用于"指定一个业务线启动"。
进程内 asyncio.Lock 与跨进程 fcntl 锁都按业务线隔离，三条互不阻塞；
每条线再由 `_supervise_profile` 单独监督，异常只重启该线，不连累其它业务线。

退出码：0 成功；2 配置/连接错误（含非法日期与参数错）；3 运行/启动失败（带完整异常日志）。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import threading
from datetime import datetime
from pathlib import Path

from .clients.sftp_client import SftpConnectionError
from .config.env import apply_env_file
from .config.settings import ConfigurationError, Settings, resolve_profiles
from .runtime import lock as file_lock
from .runtime.logging_conf import configure_logging
from .runtime.retention import cleanup
from .runtime.scheduler import SequentialTaskScheduler, schedule_at

logger = logging.getLogger(__name__)

TASK_NAMES = ("sftp_get", "ai_comment", "sftp_put")

FINISH_MARGIN_SECONDS = 300  # 批次结束余量，保证不侵占下一次唤起

# 单条业务线异常后的重启退避（秒），上限 60s
SUPERVISOR_BACKOFF_SECONDS = 1
SUPERVISOR_MAX_BACKOFF_SECONDS = 60

# 进程内批次互斥按业务线隔离：三条业务线可并行，同一业务线不重叠
_SCHEDULE_LOCKS: dict[str, asyncio.Lock] = {}


def _lock_for(profile: str) -> asyncio.Lock:
    return _SCHEDULE_LOCKS.setdefault(profile, asyncio.Lock())


def parse_args(argv: list | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="营业厅人员 AI 绩效评语批处理服务")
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
    parser.add_argument("--profile", default=None,
                        help="仅用于 --check / --once 定位单条业务线：frontline | suixiao | zhixiao；"
                             "常驻模式同时启动全部业务线，不接受此参数")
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
    if args.once and not args.profile:
        parser.error("--once 必须用 --profile 指定要补跑的业务线")
    if args.profile and not (args.once or args.check):
        parser.error("--profile 仅用于 --check / --once 定位单条业务线；常驻模式同时启动全部业务线")
    return args


def parse_trigger_date(raw: str) -> datetime:
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y%m%d000000"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise ConfigurationError(f"非法日期 {raw!r}，应为 YYYY-MM-DD / YYYYMMDD / YYYYMMDD000000")


def _task_pipeline(settings: Settings, trigger_time: datetime,
                   cancel_event: threading.Event | None = None):
    from ai_comment.pipeline.fetch import sftp_get
    from ai_comment.pipeline.generate import ai_comment
    from ai_comment.pipeline.upload import sftp_put

    cfg = settings.transport_config(trigger_time)
    if cancel_event is not None:
        # 批次被 wait_for 取消后，to_thread 里尚未启动的同步 IO 不再开工
        cfg["CANCEL_EVENT"] = cancel_event
    return [
        (sftp_get, (cfg,), {}),
        (ai_comment, (cfg,), {}),
        (sftp_put, (cfg,), {}),
    ]


async def run_pipeline(settings: Settings, trigger_time: datetime, spec: int = 0) -> None:
    """单次执行：与常驻同业务线共用互斥，按 spec 裁剪流水线，失败上抛。"""
    async with _lock_for(settings.profile):
        fd = await asyncio.to_thread(file_lock.acquire, settings.lock_path())
        if fd is None:
            raise file_lock.BatchLockError(
                "另一实例持有批次锁，补跑拒绝执行（避免并发写同一份产物）")
        if fd is file_lock.UNSUPPORTED:
            logger.warning("当前平台无跨进程锁，补跑仅在进程内互斥")
        try:
            scheduler = SequentialTaskScheduler()
            tasks = _task_pipeline(settings, trigger_time)
            if spec:
                tasks = [tasks[spec - 1]]
            scheduler.create_batch(tasks=tasks, trigger_time=trigger_time)
            await scheduler.run()
        finally:
            await asyncio.to_thread(file_lock.release, fd)


async def run_scheduled(settings: Settings) -> None:
    """单条业务线的常驻调度：进程内 + 跨进程互斥、每批次清理、超期兜底。"""

    async def _cycle():
        lock = _lock_for(settings.profile)
        if lock.locked():
            logger.error("[%s] 上一批次尚未结束，跳过本次调度（避免批次重叠与重复回传）",
                         settings.profile)
            return
        async with lock:
            fd = await asyncio.to_thread(file_lock.acquire, settings.lock_path())
            if fd is None:
                logger.error("[%s] 另一实例持有批次锁，跳过本次调度（避免重复回传）",
                             settings.profile)
                return
            if fd is file_lock.UNSUPPORTED:
                logger.warning("[%s] 无跨进程锁，本次调度仅由进程内 asyncio.Lock 保护",
                               settings.profile)
            cancel_event = threading.Event()
            try:
                trigger_time = settings.trigger_time(datetime.now())
                scheduler = SequentialTaskScheduler()
                scheduler.create_batch(
                    tasks=_task_pipeline(settings, trigger_time, cancel_event),
                    trigger_time=trigger_time,
                )
                # 上限 = 等待触发 + 轮询总时长 + 余量，且给下一次唤起留出空档
                # 月度业务线的唤起周期是 28 天量级，不能用 24h 掐断其轮询预算
                budget = (settings.delay_second
                          + settings.interval_seconds * max(1, settings.retry_times))
                max_seconds = min(budget + FINISH_MARGIN_SECONDS,
                                  settings.schedule_cycle_seconds() - FINISH_MARGIN_SECONDS)
                await asyncio.wait_for(scheduler.run(), timeout=max_seconds)
            finally:
                cancel_event.set()  # 阻止残留线程再启动 SFTP IO / 落正式远端名
                try:
                    await asyncio.to_thread(cleanup, settings)  # 常驻也每日清理
                except Exception as exc:
                    logger.warning("[%s] 常驻清理失败: %s", settings.profile, exc)
                await asyncio.to_thread(file_lock.release, fd)

    decorated = schedule_at(
        hour=settings.update_hour,
        minute=settings.update_minute,
        second=settings.update_second,
        day_of_month=settings.update_day_of_month,
    )(_cycle)
    await decorated()


async def _supervise_profile(settings: Settings) -> None:
    """单条业务线的监督循环：异常只重启本线，不影响 asyncio.gather 中的其它线。

    正常返回不重启（常驻的 run_scheduled 本应永不返回）；异常按退避重启该线，
    重启后从下一次唤起开始，**不会自动补跑失败批次**，补跑请用 --once。
    """
    backoff = SUPERVISOR_BACKOFF_SECONDS
    while True:
        try:
            await run_scheduled(settings)
            logger.warning("[%s] 常驻调度正常返回，退出该业务线监督循环", settings.profile)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception(
                "[%s] 常驻调度异常，%ss 后仅重启本业务线（不影响其它线；不自动补跑失败批次，"
                "需补跑请执行 --once）: %s", settings.profile, backoff, exc)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, SUPERVISOR_MAX_BACKOFF_SECONDS)


async def run_all_scheduled(settings_map: dict[str, Settings]) -> None:
    """常驻入口：全部启用业务线并行常驻，各自按自己的调度时刻唤起、各自异常隔离。"""
    names = ", ".join(settings_map)
    logger.info("常驻调度启动，同时运行 %d 条业务线：%s", len(settings_map), names)
    for settings in settings_map.values():
        logger.info("[%s] 每%s %02d:%02d:%02d 唤起，+ %ds 触发",
                    settings.profile,
                    f"月 {settings.update_day_of_month} 日"
                    if settings.update_day_of_month is not None else "日",
                    settings.update_hour, settings.update_minute, settings.update_second,
                    settings.delay_second)
    await asyncio.gather(*(_supervise_profile(s) for s in settings_map.values()))


async def run(settings_map: dict[str, Settings], args: argparse.Namespace) -> None:
    if args.check:
        targets = [settings_map[args.profile]] if args.profile else list(settings_map.values())
        now = datetime.now()
        for settings in targets:
            logger.info(
                "配置自检通过：业务线 %s（%s），调度 %02d:%02d:%02d+%ds，批次 %d，"
                "输入 %s，输出 %s，示例 %s → %s",
                settings.profile, settings.profile_obj().description,
                settings.update_hour, settings.update_minute, settings.update_second,
                settings.delay_second, settings.batch_size,
                settings.local_input_dir, settings.local_output_dir,
                settings.input_filename(now), settings.output_filename(now),
            )
        return

    # 目录与清理按业务线各自的命名契约执行：三条前缀不同，单跑一次会漏清
    for settings in settings_map.values():
        settings.ensure_directories()
    for settings in settings_map.values():
        await asyncio.to_thread(cleanup, settings)

    if args.cleanup_only:
        return

    if args.once:
        if args.profile not in settings_map:
            raise ConfigurationError(
                f"业务线 {args.profile!r} 未启用（AC_PROFILES 当前为 {', '.join(settings_map)}）")
        settings = settings_map[args.profile]
        trigger_time = parse_trigger_date(args.once)
        logger.info("单次执行：业务线 %s, date=%s, spec=%s",
                    settings.profile, trigger_time.date(), args.spec or "全部")
        await run_pipeline(settings, trigger_time, args.spec)
        return

    await run_all_scheduled(settings_map)


def main(argv: list | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.log_level)

    # .env 加载也纳入退出码契约：编码/权限异常不能绕过 0/2/3
    try:
        if not args.no_env_file:
            loaded = apply_env_file(Path(args.env_file) if args.env_file else None)
            logger.info("已从 .env 加载 %d 项配置", len(loaded))
        else:
            logger.info("已跳过 .env，仅使用进程环境变量")
    except (ConfigurationError, ValueError, OSError) as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        # 常驻默认解析到全部注册业务线；--profile 不参与启动选择，只用于定位
        names = resolve_profiles()
        settings_map = {name: Settings.from_env(profile=name) for name in names}
        for settings in settings_map.values():
            settings.validate(strict=not (args.cleanup_only or args.check))
        if args.profile and args.profile not in settings_map:
            raise ConfigurationError(
                f"业务线 {args.profile!r} 未启用（AC_PROFILES 当前为 {', '.join(names)}）")
    except (ConfigurationError, ValueError) as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        asyncio.run(run(settings_map, args))
    except (ConfigurationError, SftpConnectionError) as exc:
        print(f"配置/连接错误: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        logger.exception("运行失败")
        print(f"运行失败: {exc}", file=sys.stderr)
        return 3
    return 0
