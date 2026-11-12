# -*- coding: utf-8 -*-
"""性能测试 Celery 任务（longrun 队列）。"""
import logging

from celery import shared_task
from django.db import connection
from django.utils import timezone

from apps.core.heartbeat import HeartbeatTicker, HeartbeatWriter
from apps.core.ws_protocol import push_done, push_log, push_status
from .services import MODULE

logger = logging.getLogger(__name__)


def resolve_task_time_limits(run):
    """估算 Celery 硬上限（方案 §3.1），返回 ``(soft, hard)`` 秒。

    ``soft = ramp 时长 + run_time + 缓冲``（与 ``run_perf_test`` 内部给
    LongRunningTaskRunner 的 timeout 同源）。

    ⚠️ 仅作**兜底** —— Windows ``--pool=solo`` 下 ``soft_time_limit`` 靠 signal
       实现，支持有限。真正的"卡死"检测依赖 ``last_heartbeat`` +
       ``mark_zombie_runs``（不依赖信号）。
    """
    from .services import RUNNER_TIMEOUT_BUFFER, parse_duration, safe_int

    config = run.config or {}
    users = safe_int(config.get('users', 10), 10)
    spawn_rate = max(1, safe_int(config.get('spawn_rate', 1), 1))
    run_time = str(config.get('run_time', '1m'))
    ramp = (users / spawn_rate) if spawn_rate else 0
    soft = int(ramp + parse_duration(run_time) + RUNNER_TIMEOUT_BUFFER)
    return soft, soft + 300


@shared_task
def run_perf_test_task(run_id: int):
    """在 longrun 队列里阻塞执行一次压测。

    ⚠️ worker 写 SQLite 前必须 ``connection.close()`` 强制新连接（并发读写 readonly 教训）。
    """
    # 独立进程写 SQLite：先断开继承自父进程的旧连接
    connection.close()

    from .models import PerfTestRun
    from .services import run_perf_test

    try:
        run = PerfTestRun.objects.get(id=run_id)
    except PerfTestRun.DoesNotExist:
        logger.error('压测执行记录不存在: %s', run_id)
        return

    run.status = PerfTestRun.STATUS_RUNNING
    run.started_at = timezone.now()
    run.save(update_fields=['status', 'started_at'])
    push_status(MODULE, run.id, PerfTestRun.STATUS_RUNNING)

    # 心跳（R15）：独立 ticker 兜底，覆盖 ramp-up 阶段无采样的空档
    ticker = HeartbeatTicker(HeartbeatWriter(PerfTestRun, run.id))
    ticker.start()

    try:
        result = run_perf_test(run)
        run.status = result['status']
        run.stats_summary = result['stats_summary']
        run.artifacts = result['artifacts']
        run.finished_at = timezone.now()
        run.error_message = ''
        run.save(update_fields=['status', 'stats_summary', 'artifacts', 'finished_at', 'error_message'])
        push_status(MODULE, run.id, run.status)
        push_done(MODULE, run.id, run.stats_summary)
        logger.info('压测完成 run=%s status=%s', run.id, run.status)
    except Exception as exc:  # noqa: BLE001
        logger.exception('压测执行失败 run=%s', run.id)
        run.status = PerfTestRun.STATUS_FAILED
        run.finished_at = timezone.now()
        run.error_message = str(exc)
        run.save(update_fields=['status', 'finished_at', 'error_message'])
        push_status(MODULE, run.id, PerfTestRun.STATUS_FAILED)
        push_log(MODULE, run.id, str(exc), level='error')
    finally:
        ticker.stop()
