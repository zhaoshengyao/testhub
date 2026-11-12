# -*- coding: utf-8 -*-
"""安全扫描 Celery 任务（longrun 队列）。"""
import logging

from celery import shared_task
from django.db import connection
from django.utils import timezone

from apps.core.heartbeat import HeartbeatTicker, HeartbeatWriter
from apps.core.ws_protocol import push_done, push_log, push_status
from .services import MODULE

logger = logging.getLogger(__name__)

#: 单次扫描的硬上限天花板（秒）—— 5 引擎串行，semgrep 最慢
MAX_SCAN_SOFT_LIMIT = 7200


def resolve_task_time_limits(run):
    """按目标引擎超时之和估算 Celery 硬上限（方案 §3.1），返回 ``(soft, hard)`` 秒。

    ``soft = 各引擎 timeout 之和 × 1.5``，上限 2 小时。

    ⚠️ 仅作**兜底** —— Windows ``--pool=solo`` 下 ``soft_time_limit`` 靠 signal
       实现，支持有限。真正的"卡死"检测依赖 ``last_heartbeat`` +
       ``mark_zombie_runs``（不依赖信号）。
    """
    from .adapters import get_adapter

    cfg = run.config_snapshot or {}
    engines = cfg.get('engines') or []

    # S4 接口安全：没有子进程超时可加总，按"变体数 × 单请求最坏耗时"估算。
    # requests 的 timeout 固定 30s（render_request 写死），再加 delay 余量。
    if cfg.get('target_type') == 'api':
        try:
            max_variants = int(cfg.get('max_variants') or 500)
        except (TypeError, ValueError):
            max_variants = 500
        soft = max(1800, min(max_variants * 35, MAX_SCAN_SOFT_LIMIT))
        return soft, soft + 300

    total = 0
    for name in engines:
        adapter = get_adapter(name)
        if adapter is not None:
            total += int(getattr(adapter, 'timeout', 0) or 0)
    if total <= 0:
        total = 1800
    soft = min(int(total * 1.5), MAX_SCAN_SOFT_LIMIT)
    return soft, soft + 300


@shared_task
def run_security_scan_task(run_id: int):
    """在 longrun 队列里阻塞执行一次安全扫描。

    ⚠️ worker 写 SQLite 前必须 ``connection.close()`` 强制新连接（并发读写 readonly 教训）。
    """
    connection.close()

    from .models import ScanRun
    from .services import run_scan

    try:
        run = ScanRun.objects.get(id=run_id)
    except ScanRun.DoesNotExist:
        logger.error('扫描执行记录不存在: %s', run_id)
        return

    run.status = ScanRun.STATUS_RUNNING
    run.started_at = timezone.now()
    run.save(update_fields=['status', 'started_at'])
    push_status(MODULE, run.id, ScanRun.STATUS_RUNNING)

    # 心跳（R15）：必须用独立 ticker —— semgrep 可能静默跑几分钟才吐一次输出，
    # 只靠 on_event 回调会在静默期留下心跳空档 → 被误判为僵尸。
    ticker = HeartbeatTicker(HeartbeatWriter(ScanRun, run.id))
    ticker.start()

    try:
        result = run_scan(run)
        run.status = result['status']
        run.counts = result['counts']
        run.engine_status = result['engine_status']
        run.engine_files = result['engine_files']
        run.artifacts = result['artifacts']
        run.error_message = result.get('error', '')
        run.finished_at = timezone.now()
        run.save(update_fields=[
            'status', 'counts', 'engine_status', 'engine_files',
            'artifacts', 'error_message', 'finished_at',
        ])
        push_status(MODULE, run.id, run.status)
        push_done(MODULE, run.id, {
            'counts': run.counts, 'engine_status': run.engine_status,
            'engine_files': run.engine_files,
        })
        logger.info('安全扫描完成 run=%s status=%s counts=%s', run.id, run.status, run.counts)
    except Exception as exc:  # noqa: BLE001
        logger.exception('安全扫描执行失败 run=%s', run.id)
        run.status = ScanRun.STATUS_FAILED
        run.finished_at = timezone.now()
        run.error_message = str(exc)
        run.save(update_fields=['status', 'finished_at', 'error_message'])
        push_status(MODULE, run.id, ScanRun.STATUS_FAILED)
        push_log(MODULE, run.id, str(exc), level='error')
    finally:
        ticker.stop()
