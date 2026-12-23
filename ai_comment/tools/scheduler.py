"""顺序任务调度器与每日定时装饰器。

- 任一任务失败即中止批次并抛出 BatchFailedError，由 CLI 转成非零退出码；
- start_async 等待全部已排批次完成（不再 fire-and-forget）；
- schedule_at 记录完整异常后上抛，不再静默重试。
"""

from __future__ import annotations

import asyncio
import calendar
import functools
import heapq
import inspect
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Callable, Coroutine, List, Optional

logger = logging.getLogger(__name__)


class BatchFailedError(RuntimeError):
    """批次中某任务失败，携带原始异常便于上层日志记录。"""

    def __init__(self, trigger_date: str, cause: BaseException):
        super().__init__(f"批次 {trigger_date} 执行失败: {cause}")
        self.trigger_date = trigger_date
        self.cause = cause


class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class SequentialTask:
    """顺序任务包装类"""
    func: Callable[..., Coroutine]
    args: tuple
    kwargs: dict
    priority: int = 0
    status: TaskStatus = TaskStatus.PENDING
    result: Any = None
    exception: Exception = None
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None


@dataclass(order=True)
class ScheduledBatch:
    """批任务调度单元"""
    trigger_time: datetime
    tasks: List[SequentialTask] = field(compare=False)
    current_task_index: int = field(default=0, compare=False)
    is_running: bool = field(default=False, compare=False)


class SequentialTaskScheduler:
    """顺序执行的任务调度器"""

    def __init__(self):
        self._scheduled_batches = []  # 最小堆，按触发时间排序
        self._running_batches = {}  # trigger_date -> ScheduledBatch

    def create_batch(
            self,
            tasks: List[tuple[Callable[..., Coroutine], tuple, dict]],
            trigger_time: datetime
    ) -> None:
        """创建一个顺序执行的批量任务。"""
        sequential_tasks = []
        for priority, (func, args, kwargs) in enumerate(tasks):
            sequential_tasks.append(SequentialTask(
                func=func, args=args, kwargs=kwargs, priority=priority,
            ))

        batch = ScheduledBatch(trigger_time=trigger_time, tasks=sequential_tasks)
        heapq.heappush(self._scheduled_batches, batch)
        logger.info("新的批任务已于 %s 创建", trigger_time.strftime("%Y-%m-%d %H:%M:%S"))

    async def _execute_batch(self, batch: ScheduledBatch) -> None:
        """按顺序执行批次中的所有任务；失败即停并上抛。"""
        batch.is_running = True
        trigger_date = batch.trigger_time.strftime("%Y-%m-%d")
        self._running_batches[trigger_date] = batch
        failure = None

        logger.info("开始执行批次 %s 任务", trigger_date)
        try:
            for i, task in enumerate(batch.tasks):
                task.start_time = datetime.now()
                task.status = TaskStatus.RUNNING
                logger.info("执行 %s 任务 %d/%d: %s",
                            trigger_date, i + 1, len(batch.tasks), task.func.__name__)
                try:
                    task.result = await task.func(*task.args, **task.kwargs)
                    task.status = TaskStatus.COMPLETED
                    logger.info("任务完成: %s", task.func.__name__)
                except Exception as exc:
                    task.status = TaskStatus.FAILED
                    task.exception = exc
                    failure = exc
                    logger.error("任务失败: %s，批次 %s 终止", exc, trigger_date)
                    break
                finally:
                    task.end_time = datetime.now()
        finally:
            batch.is_running = False
            self._running_batches.pop(trigger_date, None)
            completed = sum(1 for t in batch.tasks if t.status == TaskStatus.COMPLETED)
            failed = sum(1 for t in batch.tasks if t.status == TaskStatus.FAILED)
            cancelled = sum(1 for t in batch.tasks if t.status == TaskStatus.PENDING)
            logger.info("批次 %s 执行完成：成功 %d, 失败 %d, 未执行 %d",
                        trigger_date, completed, failed, cancelled)

        if failure is not None:
            raise BatchFailedError(trigger_date, failure)

    async def start_async(self):
        """等待全部已排批次完成；任一失败则上抛（不取消其余已启动批次）。"""
        batches = []
        while self._scheduled_batches:
            batches.append(heapq.heappop(self._scheduled_batches))
        if not batches:
            return
        results = await asyncio.gather(
            *(self._execute_batch(batch) for batch in batches),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def start_sync(self):
        """单次流水线：逐个批次顺序执行，失败即上抛。"""
        while self._scheduled_batches:
            await self._execute_batch(heapq.heappop(self._scheduled_batches))

    def _find_batch(self, trigger_date: str) -> Optional[ScheduledBatch]:
        for batch in self._scheduled_batches:
            if batch.trigger_time.strftime("%Y-%m-%d") == trigger_date:
                return batch
        return self._running_batches.get(trigger_date)

    def get_batch_status(self, trigger_date: str) -> dict:
        batch = self._find_batch(trigger_date)
        if not batch:
            return {"status": "not_found"}
        return {
            "trigger_time": batch.trigger_time.isoformat(),
            "is_running": batch.is_running,
            "current_index": batch.current_task_index if batch.is_running else None,
            "total_tasks": len(batch.tasks),
            "tasks": [{
                "function": task.func.__name__,
                "status": task.status.value,
                "result": task.result,
                "error": str(task.exception) if task.exception else None,
                "start_time": task.start_time.isoformat() if task.start_time else None,
                "end_time": task.end_time.isoformat() if task.end_time else None,
            } for task in batch.tasks],
        }


def schedule_at(hour: int, minute: int = 0, second: int = 0,
                day_of_month: Optional[int] = None):
    """异步定时任务装饰器：每天或每月特定日唤起，异常上抛不吞没。"""

    def decorator(func: Callable):
        if not inspect.iscoroutinefunction(func):
            raise TypeError(f"{func.__name__} 必须是异步函数(async def)")

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            while True:
                now = datetime.now()
                logger.info(" ===================== %s ===================== ",
                            now.strftime("%Y-%m-%d %H:%M:%S"))
                if day_of_month is None:
                    next_run = datetime(now.year, now.month, now.day, hour, minute, second)
                    if now >= next_run:
                        next_run += timedelta(days=1)
                else:
                    def get_valid_day(year: int, month: int, target_day: int) -> int:
                        _, last_day = calendar.monthrange(year, month)
                        return min(target_day, last_day)

                    valid_day = get_valid_day(now.year, now.month, day_of_month)
                    next_run = datetime(now.year, now.month, valid_day, hour, minute, second)
                    if now >= next_run:
                        next_year = now.year + 1 if now.month == 12 else now.year
                        next_month = 1 if now.month == 12 else now.month + 1
                        next_valid_day = get_valid_day(next_year, next_month, day_of_month)
                        next_run = datetime(next_year, next_month, next_valid_day,
                                            hour, minute, second)

                wait_seconds = (next_run - now).total_seconds()
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)

                try:
                    await func(*args, **kwargs)
                except Exception as exc:
                    logger.exception("定时任务执行失败: %s", exc)
                    raise

        return wrapper

    return decorator
