from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable


logger = logging.getLogger("akane.background_tasks")


@dataclass(frozen=True)
class BackgroundTaskHandle:
    task_id: str
    lane: str
    name: str
    submitted_at: float


@dataclass(frozen=True)
class _BackgroundTask:
    handle: BackgroundTaskHandle
    fn: Callable[..., Any]
    args: tuple[Any, ...] = field(default_factory=tuple)
    kwargs: dict[str, Any] = field(default_factory=dict)


class _TaskLane:
    def __init__(self, *, name: str, workers: int) -> None:
        self.name = str(name or "default")
        self.worker_count = int(workers)
        if self.worker_count < 0:
            raise ValueError("后台并发 Worker 数不能为负数。")
        self.queue: queue.Queue[_BackgroundTask | None] = queue.Queue()
        self.threads: list[threading.Thread] = []
        self.closed = threading.Event()
        for index in range(self.worker_count):
            thread = threading.Thread(
                target=self._worker_loop,
                name=f"akane-bg-{self.name}-{index + 1}",
                daemon=True,
            )
            thread.start()
            self.threads.append(thread)

    def submit(self, task: _BackgroundTask) -> None:
        if self.closed.is_set():
            raise RuntimeError(f"后台任务队列 {self.name} 已关闭。")
        if self.worker_count:
            self.queue.put(task)
            return
        # No lane cap: count work in the same drain ledger, but dispatch it
        # immediately instead of leaving it for a fixed worker pool. Runner
        # admission holds its lock through dispatch and shutdown cannot race.
        self.threads = [thread for thread in self.threads if thread.is_alive()]
        thread = threading.Thread(
            target=self._run_task,
            args=(task,),
            name=f"akane-bg-{self.name}-{task.handle.task_id}",
            daemon=True,
        )
        self.queue.put(task)
        self.queue.get_nowait()
        self.threads.append(thread)
        try:
            thread.start()
        except Exception:
            self.threads.remove(thread)
            self.queue.task_done()
            raise

    def close(self, *, timeout: float) -> bool:
        self.request_shutdown()
        deadline = time.monotonic() + max(0.0, float(timeout))
        for thread in self.threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self.threads)

    def request_shutdown(self) -> None:
        if not self.closed.is_set():
            self.closed.set()
            if self.worker_count:
                for _ in self.threads:
                    self.queue.put(None)

    def wait_idle(self, *, timeout: float) -> bool:
        deadline = time.time() + max(0.1, float(timeout))
        while time.time() < deadline:
            if self.queue.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return self.queue.unfinished_tasks == 0

    def _worker_loop(self) -> None:
        while True:
            task = self.queue.get()
            if task is None:
                self.queue.task_done()
                return
            self._run_task(task)

    def _run_task(self, task: _BackgroundTask) -> None:
        try:
            task.fn(*task.args, **task.kwargs)
        except Exception:
            logger.exception(
                "background task failed: lane=%s name=%s task_id=%s",
                task.handle.lane,
                task.handle.name,
                task.handle.task_id,
            )
            traceback.print_exc()
        finally:
            self.queue.task_done()


class BackgroundTaskRunner:
    """Small named-lane background task runner.

    Positive lane sizes use fixed workers; an explicit zero dispatches each task
    on a short-lived thread without a lane cap. Both modes share drain accounting,
    explicit close and exception logging. The default lane remains bounded.
    """

    def __init__(
        self,
        lane_workers: dict[str, int] | None = None,
        *,
        default_workers: int = 1,
    ) -> None:
        self._lane_workers = dict(lane_workers or {})
        self._default_workers = max(1, int(default_workers or 1))
        self._lanes: dict[str, _TaskLane] = {}
        self._lock = threading.RLock()
        self._closed = threading.Event()

    def submit(
        self,
        *,
        lane: str,
        name: str,
        fn: Callable[..., Any],
        args: tuple[Any, ...] | None = None,
        kwargs: dict[str, Any] | None = None,
    ) -> BackgroundTaskHandle:
        lane_name = str(lane or "default").strip() or "default"
        task_name = str(name or lane_name).strip() or lane_name
        handle = BackgroundTaskHandle(
            task_id=uuid.uuid4().hex,
            lane=lane_name,
            name=task_name,
            submitted_at=time.time(),
        )
        task = _BackgroundTask(
            handle=handle,
            fn=fn,
            args=tuple(args or ()),
            kwargs=dict(kwargs or {}),
        )
        # Admission and shutdown share the lock: an accepted task must precede
        # its lane's stop markers, and shutdown cannot miss a newly created lane.
        with self._lock:
            if self._closed.is_set():
                raise RuntimeError("后台任务调度器已关闭。")
            self._get_lane(lane_name).submit(task)
        return handle

    def close(self, *, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._lock:
            self._closed.set()
            lanes = list(self._lanes.values())
            for lane in lanes:
                lane.request_shutdown()
        stopped = True
        for lane in lanes:
            stopped = lane.close(timeout=max(0.0, deadline - time.monotonic())) and stopped
        return stopped

    def wait_idle(self, *, lane: str | None = None, timeout: float = 2.0) -> bool:
        deadline = time.time() + max(0.1, float(timeout))
        while True:
            with self._lock:
                lanes = [self._lanes[str(lane)]] if lane and str(lane) in self._lanes else list(self._lanes.values())
                if all(item.queue.unfinished_tasks == 0 for item in lanes):
                    return True
            for item in lanes:
                remaining = deadline - time.time()
                if remaining <= 0 or not item.wait_idle(timeout=remaining):
                    return False
            # A task can create another lane (e.g. thinking -> TTS) or enqueue
            # work into a lane already visited. Recheck the live set together.

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            lanes = dict(self._lanes)
        return {
            "closed": self._closed.is_set(),
            "lanes": {
                name: {
                    "workers": lane.worker_count,
                    "alive_workers": sum(thread.is_alive() for thread in lane.threads),
                    "queued_or_running": int(lane.queue.unfinished_tasks),
                    "queue_size": int(lane.queue.qsize()),
                }
                for name, lane in lanes.items()
            },
        }

    def _get_lane(self, lane_name: str) -> _TaskLane:
        with self._lock:
            existing = self._lanes.get(lane_name)
            if existing is not None:
                return existing
            workers = int(self._lane_workers.get(lane_name, self._default_workers))
            lane = _TaskLane(name=lane_name, workers=workers)
            self._lanes[lane_name] = lane
            return lane
