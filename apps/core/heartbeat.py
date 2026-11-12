# -*- coding: utf-8 -*-
"""长任务心跳写入（方案 R15），perf / security 共用。

为什么需要心跳
--------------
长任务跑在独立 worker 进程里。若进程崩溃 / 被强杀 / 机器重启，DB 里的
``status='running'`` 会永久卡住，而前端无法分辨"还在跑"与"已经死了"。
心跳（``last_heartbeat`` 持续刷新）是唯一不依赖信号的判活手段 ——
Windows 上 Celery ``soft_time_limit`` 靠 signal 实现、支持有限，因此
**僵尸判定的可靠性全部押在心跳上**。

设计约束
--------
1. **节流**：locust 每秒产一行采样、引擎每行 stdout 都会触发回调，
   若每次回调都写库会把 DB 打满。默认最小间隔 10 秒；
2. **失败不致命**：心跳是增强而非关键路径，任何异常只记日志、绝不上抛，
   不能让一次 DB 抖动中断整个压测/扫描；
3. **单字段 UPDATE**：用 ``.update()`` 而非 ``save()``，避免读回整个对象
   与触发 ``auto_now`` 之外的副作用。
"""
import logging
import threading
import time

logger = logging.getLogger(__name__)

#: 默认最小写库间隔（秒）
DEFAULT_INTERVAL = 10.0


class HeartbeatWriter:
    """按最小间隔把 ``last_heartbeat`` 刷进 DB。

    用法::

        hb = HeartbeatWriter(PerfTestRun, run.id)
        hb.beat()             # 可在高频回调里随便调，内部节流
        hb.beat(force=True)   # 结束/异常时强制补一次
    """

    def __init__(self, model, obj_id, interval: float = DEFAULT_INTERVAL):
        self.model = model
        self.obj_id = obj_id
        self.interval = interval
        self._last_monotonic = 0.0
        self._lock = threading.Lock()

    def beat(self, force: bool = False) -> bool:
        """写一次心跳。被节流或写失败返回 False，写入成功返回 True。"""
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._last_monotonic) < self.interval:
                return False
            # 先占位，避免多个线程同时通过节流判断
            self._last_monotonic = now

        try:
            from django.utils import timezone
            self.model.objects.filter(id=self.obj_id).update(
                last_heartbeat=timezone.now()
            )
            return True
        except Exception:  # noqa: BLE001
            # 心跳失败绝不能中断主流程
            logger.warning(
                '心跳写入失败 model=%s id=%s', self.model.__name__, self.obj_id,
                exc_info=True,
            )
            return False


class HeartbeatTicker(threading.Thread):
    """后台定时心跳线程。

    为什么不能只靠事件回调：安全扫描的 semgrep 可以静默跑几分钟才吐一次输出，
    压测 ramp-up 阶段也可能长时间无采样。若只在回调里 beat()，心跳会出现
    长空档 → 被 ``mark_zombie_runs`` 误判为僵尸。所以用独立 ticker 兜底。

    ⚠️ 属性名**不能**叫 ``_stop`` —— 那会覆盖 ``threading.Thread._stop``，
       导致 ``join()`` 抛 ``TypeError: 'Event' object is not callable``。
    """

    def __init__(self, writer: HeartbeatWriter, period: float = DEFAULT_INTERVAL):
        super().__init__(
            daemon=True,
            name=f'heartbeat-{writer.model.__name__}-{writer.obj_id}',
        )
        self.writer = writer
        self.period = period
        self._stop_event = threading.Event()

    def run(self) -> None:
        # 立即补一次，避免第一个 period 内是空档
        self.writer.beat(force=True)
        while not self._stop_event.wait(self.period):
            self.writer.beat(force=True)

    def stop(self) -> None:
        self._stop_event.set()

