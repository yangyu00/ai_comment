"""统一 CLI：配置加载 → 校验 → 调度 / 单次执行 / 清理 / 自检。

启动顺序固定为 configure_logging → apply_env_file → resolve_profiles →
逐业务线 Settings.from_env(profile=...) → validate；配置实例由 run() 显式下传，
无进程内全局单例。

**常驻启动同时调度全部启用的业务线**（默认 frontline / suixiao / zhixiao 三条
平级同启），每条业务线按自己的 SETTING_DEFAULTS 调度时刻独立唤起；`--profile`
只用于 `--check` / `--once` 定位单条业务线，不用于"指定一个业务线启动"。
进程内 asyncio.Lock 与跨进程 fcntl 锁都按业务线隔离，三条互不阻塞；
每条线再由 `_supervise_profile` 单独监督，异常只重启该线，不连累其它业务线。

常驻进入调度循环前，月度业务线由 `_catch_up_if_missed()` 检测「本窗口刚过触发
时刻且产物缺失」并补跑一次，补跑与定时唤起共用 `_run_batch_cycle()` 的锁与预算。

退出码：0 成功；2 配置/连接错误（含非法日期与参数错，沿 BatchFailedError.cause /
__cause__ 链识别被包装的根因）；3 运行/启动失败（带完整异常日志）。
常驻模式的批次异常被 _supervise_profile 捕获后不退出进程，退出码 3 不适用于这条
链路：结果由 runtime/status.py 写入 .batch.<线>.status，HEALTHCHECK 与编排层据此判定。
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import logging
import sys
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path

from .clients.sftp_client import (AUTH_TIMEOUT, BANNER_TIMEOUT, CHANNEL_TIMEOUT,
                                  CONNECT_TIMEOUT, SftpConnectionError)
from .config.env import apply_env_file
from .config.settings import ConfigurationError, Settings, resolve_profiles
from .runtime import lock as file_lock
from .runtime import model_quota
from .runtime import status as batch_status
from .runtime.logging_conf import configure_logging
from .runtime.retention import TMP_MAX_AGE_SECONDS, cleanup, cleanup_many
from .runtime.scheduler import SequentialTaskScheduler, schedule_at

logger = logging.getLogger(__name__)

FINISH_MARGIN_SECONDS = 300  # 批次结束余量，保证不侵占下一次唤起

# 单次 SFTP 尝试的 IO 上界（秒），由 clients/sftp_client.py 的固定超时常量派生。
SFTP_ATTEMPT_IO_OVERHEAD = (CONNECT_TIMEOUT + BANNER_TIMEOUT
                            + AUTH_TIMEOUT + CHANNEL_TIMEOUT)


def compute_upload_reserve(settings: Settings) -> float:
    """回传侧重试预算（秒），从批次总预算里预留出来。"""
    return settings.upload_retry_times * (
        settings.upload_interval_seconds + SFTP_ATTEMPT_IO_OVERHEAD)


def compute_batch_budget(settings: Settings) -> float:
    """常驻批次总预算：等待触发 + 取数（轮询 + IO）+ 回传（重试 + IO）+ 余量。"""
    fetch_budget = (settings.delay_second
                    + settings.retry_times * (settings.interval_seconds + SFTP_ATTEMPT_IO_OVERHEAD))
    return fetch_budget + compute_upload_reserve(settings) + FINISH_MARGIN_SECONDS

# 单条业务线异常后的重启退避（秒），上限 60s；稳定运行超过 RESET 秒后复位
SUPERVISOR_BACKOFF_SECONDS = 1
SUPERVISOR_MAX_BACKOFF_SECONDS = 60
SUPERVISOR_RESET_SECONDS = 3600

# 月度窗口「错过即补跑」的最大迟到时长；超过则认为是旧窗口，不自动补跑
CATCH_UP_MAX_LATE_SECONDS = 3 * 24 * 3600

# 进程内「已尝试过启动补跑」的业务线集合。监督循环重启本线时不会再补跑一次，
# 避免「补跑失败 → 退避重启 → 立即再补跑」在 3 天窗口里反复占用整月批次预算。
# 只存在于内存；进程重启（容器重建）仍可正常补跑。
_CATCH_UP_ATTEMPTED: set[str] = set()

# 进程内批次互斥按业务线隔离：三条业务线可并行，同一业务线不重叠
_SCHEDULE_LOCKS: dict[str, asyncio.Lock] = {}

# 分块级跨进程配额：由 run() 在事件循环内显式创建，经 ContextVar 下发到每个批次的
# transport_config（与 CANCEL_EVENT / FETCH_DEADLINE 同一注入口径）。一个模型分块
# 只占一次 token，块内并发由 ModelClient 的进程内信号量限流；常驻容器与补跑容器
# 仍共享同一组 token 文件，避免每条请求都做一次 flock 扫描 + 线程池调度。
_MODEL_SEMAPHORE: ContextVar = ContextVar("ai_comment_global_model_semaphore", default=None)


def global_model_concurrency(settings_map: dict[str, Settings]) -> int:
    """总闸上限取各线配置的最大值：单线可调大，多线仍共享一个上限。"""
    return max((s.model_concurrency for s in settings_map.values()), default=1)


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
                   cancel_event: threading.Event | None = None,
                   fetch_deadline: datetime | None = None):
    from ai_comment.pipeline.fetch import sftp_get
    from ai_comment.pipeline.generate import ai_comment
    from ai_comment.pipeline.upload import sftp_put

    cfg = settings.transport_config(trigger_time)
    if cancel_event is not None:
        # 批次被 wait_for 取消后，to_thread 里尚未启动的同步 IO 不再开工
        cfg["CANCEL_EVENT"] = cancel_event
    if fetch_deadline is not None:
        # 取数在截止前主动收尾，给回传重试与清理留足余量
        cfg["FETCH_DEADLINE"] = fetch_deadline
    quota = _MODEL_SEMAPHORE.get()
    if quota is not None:
        cfg["BATCH_QUOTA"] = quota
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


async def _heartbeat_loop(settings: Settings, cancel_event: threading.Event,
                          interval_seconds: float) -> None:
    """批次进行中持续刷新状态心跳；月度线一次批次可达数周，不能只在收尾写状态。"""
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            if cancel_event.is_set():
                return
            await asyncio.to_thread(batch_status.record_heartbeat, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[%s] 心跳刷新失败（不影响批次）: %s", settings.profile, exc)


async def _run_batch_cycle(settings: Settings) -> None:
    """单条业务线的一次常驻批次：互斥、心跳与结果状态、每批次清理、超期兜底。

    供 schedule_at 唤起与启动时补跑共用同一套锁与预算。批次结果写入
    ``.batch.<业务线>.status``，使常驻模式下的失败不再只留一条日志。
    """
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
        heartbeat_task: asyncio.Task | None = None
        timed_out = False
        try:
            batch_status.record_start(settings)
            heartbeat_task = asyncio.create_task(
                _heartbeat_loop(settings, cancel_event, settings.status_heartbeat_seconds))
            trigger_time = settings.trigger_time(datetime.now())
            # 上限 = 等待触发 + 取数轮询/IO + 回传重试/IO + 余量，
            # 且给下一次唤起留出空档；月度线按最短月 28 天计，不被 24h 掐断。
            max_seconds = min(compute_batch_budget(settings),
                              settings.schedule_cycle_seconds() - FINISH_MARGIN_SECONDS)
            fetch_limit = max(0.0, max_seconds - compute_upload_reserve(settings)
                              - FINISH_MARGIN_SECONDS)
            fetch_deadline = datetime.now() + timedelta(seconds=fetch_limit)
            scheduler = SequentialTaskScheduler()
            scheduler.create_batch(
                tasks=_task_pipeline(settings, trigger_time, cancel_event, fetch_deadline),
                trigger_time=trigger_time,
            )
            try:
                await asyncio.wait_for(scheduler.run(), timeout=max_seconds)
            except (asyncio.TimeoutError, TimeoutError) as exc:
                timed_out = True
                batch_status.record_result(settings, "failure", f"批次超期: {exc}")
                raise
            except Exception as exc:
                batch_status.record_result(settings, "failure", exc)
                raise
            else:
                batch_status.record_result(settings, "success")
        finally:
            cancel_event.set()  # 阻止残留线程再启动 SFTP IO / 落正式远端名
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
            try:
                # 常驻收尾只回收本线残留；保护窗口与本线批次预算挂钩（上限 24h），
                # 避免并行常驻时 A 线收尾删掉 B 线仍在写的半成品。
                await asyncio.to_thread(
                    cleanup, settings,
                    tmp_max_age_seconds=max(
                        TMP_MAX_AGE_SECONDS,
                        min(compute_batch_budget(settings), 24 * 3600)),
                    tmp_scope="profile",
                )
            except Exception as exc:
                logger.warning("[%s] 常驻清理失败: %s", settings.profile, exc)
            if timed_out and settings.cancel_grace_seconds:
                # 取消后先给 to_thread 里已启动的同步 IO 一个可判定收尾窗口，
                # 再释放跨进程锁，避免另一进程立刻进来撞上残留线程。
                try:
                    await asyncio.sleep(settings.cancel_grace_seconds)
                except asyncio.CancelledError:
                    pass
            await asyncio.to_thread(file_lock.release, fd)


async def _catch_up_if_missed(settings: Settings, now: datetime | None = None,
                              attempted: set[str] | None = None) -> None:
    """月度业务线：本窗口已过触发时刻但本月产物缺失时，启动时立即补跑一次。

    不引入状态机 / 注册表 / last_run 文件：判据只有「当前时刻」与「本线命名契约
    对应的本地产物是否存在」，产物由保留期清理按文件内日期回收，下月自动失效。
    只在窗口刚过 ``CATCH_UP_MAX_LATE_SECONDS`` 内补跑，避免月中重启误跑旧窗口；
    仅对按月调度的业务线生效，日线由 schedule_at 次日自然唤起，不做补跑。

    ``attempted`` 是进程内集合，保证监督循环重启本线时不会反复补跑同一窗口；
    不传时使用模块级集合（即生产调用口径）。
    """
    if settings.update_day_of_month is None or not settings.catch_up_on_start:
        return
    guard = _CATCH_UP_ATTEMPTED if attempted is None else attempted
    if settings.profile in guard:
        return
    now = now or datetime.now()
    _, last_day = calendar.monthrange(now.year, now.month)
    due = datetime(now.year, now.month, min(settings.update_day_of_month, last_day),
                   settings.update_hour, settings.update_minute, settings.update_second)
    due += timedelta(seconds=settings.delay_second)
    if now < due or (now - due).total_seconds() > CATCH_UP_MAX_LATE_SECONDS:
        return
    expected = settings.output_path(settings.trigger_time(now))
    if expected.exists() and expected.stat().st_size > 0:
        return
    logger.warning(
        "[%s] 本窗口触发时刻 %s 已过且产物 %s 缺失，启动时立即补跑一次（避免丢整月窗口）",
        settings.profile, due.strftime("%Y-%m-%d %H:%M:%S"), expected.name)
    guard.add(settings.profile)
    await _run_batch_cycle(settings)


async def run_scheduled(settings: Settings) -> None:
    """单条业务线的常驻调度：先补跑漏掉的月度窗口，再进入 schedule_at 循环。"""
    await _catch_up_if_missed(settings, attempted=_CATCH_UP_ATTEMPTED)

    async def _cycle():
        await _run_batch_cycle(settings)

    decorated = schedule_at(
        hour=settings.update_hour,
        minute=settings.update_minute,
        second=settings.update_second,
        day_of_month=settings.update_day_of_month,
        # 空闲等待期也要刷新状态心跳：日线间隔约 24h、月线约 28 天，
        # 只靠批次内的 _heartbeat_loop 会让 HEALTHCHECK 在唤起之间误判不健康
        heartbeat=lambda: batch_status.record_heartbeat(settings),
        heartbeat_interval=settings.status_heartbeat_seconds,
    )(_cycle)
    await decorated()


async def _supervise_profile(settings: Settings) -> None:
    """单条业务线的监督循环：异常只重启本线，不影响 asyncio.gather 中的其它线。

    正常返回不重启（常驻的 run_scheduled 本应永不返回）；异常按退避重启该线，
    重启后从下一次唤起开始，**不会自动补跑失败批次**，补跑请用 --once。
    """
    backoff = SUPERVISOR_BACKOFF_SECONDS
    last_failure = time.monotonic()
    while True:
        try:
            await run_scheduled(settings)
            logger.warning("[%s] 常驻调度正常返回，退出该业务线监督循环", settings.profile)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            now = time.monotonic()
            # 偶发异常不该让退避永久停在 60s：稳定运行超过 RESET 秒后复位
            if now - last_failure >= SUPERVISOR_RESET_SECONDS:
                backoff = SUPERVISOR_BACKOFF_SECONDS
                logger.info("[%s] 稳定运行超过 %ss，监督退避复位为 %ss",
                            settings.profile, SUPERVISOR_RESET_SECONDS, backoff)
            last_failure = now
            logger.exception(
                "[%s] 常驻调度异常，%ss 后仅重启本业务线（不影响其它线；不自动补跑失败批次，"
                "需补跑请执行 --once）: %s", settings.profile, backoff, exc)
            await asyncio.sleep(backoff)
            backoff = min(max(backoff * 2, SUPERVISOR_BACKOFF_SECONDS),
                          SUPERVISOR_MAX_BACKOFF_SECONDS)


async def run_all_scheduled(settings_map: dict[str, Settings]) -> None:
    """常驻入口：全部启用业务线并行常驻，各自按自己的调度时刻唤起、各自异常隔离。"""
    names = ", ".join(settings_map)
    logger.info("常驻调度启动，同时运行 %d 条业务线：%s", len(settings_map), names)
    for settings in settings_map.values():
        # 先给每条线一份 idle 基线；此后由 schedule_at 的空闲心跳回调持续刷新
        batch_status.record_idle(settings)
    for settings in settings_map.values():
        logger.info("[%s] 每%s %02d:%02d:%02d 唤起，+ %ds 触发",
                    settings.profile,
                    f"月 {settings.update_day_of_month} 日"
                    if settings.update_day_of_month is not None else "日",
                    settings.update_hour, settings.update_minute, settings.update_second,
                    settings.delay_second)
    await asyncio.gather(*(_supervise_profile(s) for s in settings_map.values()))


async def run(settings_map: dict[str, Settings], args: argparse.Namespace) -> None:
    # 跨进程配额放在挂卷内的 output/，常驻与补跑容器共享同一组 token
    first = next(iter(settings_map.values()))
    _MODEL_SEMAPHORE.set(
        model_quota.build(first.local_output_dir, global_model_concurrency(settings_map)))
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

    for settings in settings_map.values():
        settings.ensure_directories()

    # 常驻 / --cleanup-only 按各线命名契约全量清理（三条前缀不同，单跑一次会漏清），
    # 由 cleanup_many 一次扫描覆盖多套契约，判定与逐线 cleanup 等价；
    # --once 只定位一条业务线，仍走单线 cleanup，不按另外两条的契约删除过期产物。
    cleanup_targets = (
        [settings_map[args.profile]]
        if args.once and args.profile in settings_map
        else list(settings_map.values())
    )
    if len(cleanup_targets) == 1:
        await asyncio.to_thread(cleanup, cleanup_targets[0])
    else:
        await asyncio.to_thread(cleanup_many, cleanup_targets)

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


def _classify_failure(exc: BaseException):
    """沿 BatchFailedError.cause / __cause__ 链找出配置或连接类根因。

    调度器会把任务异常统一包成 BatchFailedError，SftpUploadError 也会用
    ``raise ... from`` 包装底层异常；不沿链判定就会把认证失败误报成退出码 3。
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (ConfigurationError, SftpConnectionError)):
            return current
        cause = getattr(current, "cause", None) or current.__cause__
        current = cause if isinstance(cause, BaseException) else None
    return None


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
        classified = _classify_failure(exc)
        if classified is not None:
            print(f"配置/连接错误: {classified}", file=sys.stderr)
            return 2
        logger.exception("运行失败")
        print(f"运行失败: {exc}", file=sys.stderr)
        return 3
    return 0
