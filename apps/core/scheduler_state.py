# -*- coding: utf-8 -*-
"""调度器运行状态（文件型，R14/R15 配套）。

两个用途
--------
1. **节流**：让 ``run_all_scheduled_tasks`` 的维护作业（每日产物清理、每 5 分钟
   僵尸判定）按各自间隔触发，而不是每轮 60 秒都跑一遍；
2. **存活自检**：调度器进程若没起来，维护作业全都不会跑**且不报错** ——
   这与 R14/R15 要修的"静默失败"是同一类问题。把心跳落盘后，
   ``check_external_tools --check-scheduler`` 才能反向发现"调度器根本没在跑"。

为什么用文件而不是 DB
---------------------
零迁移；且这个状态本身就是"进程级"的，不参与业务查询。
路径放在 ``TASK_RUNS_ROOT`` **根层**（``<root>/scheduler_state.json``）——
``cleanup_task_runs`` 只遍历 ``<root>/<module>/`` 子目录，不会碰它。
"""
import json
import logging
import os
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

STATE_FILENAME = 'scheduler_state.json'

#: 维护作业的默认间隔（秒）
ZOMBIE_INTERVAL = 300.0        # 5 分钟
CLEANUP_INTERVAL = 24 * 3600.0  # 每日


def state_path() -> Path:
    from apps.core import long_task as lt
    return lt.task_runs_root() / STATE_FILENAME


def load() -> dict:
    try:
        return json.loads(state_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _save(state: dict) -> None:
    p = state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + '.tmp')
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, p)
    except OSError as exc:
        # 状态写不下来不影响调度本身，只影响节流与自检
        logger.warning('调度器状态写入失败 %s: %s', p, exc)


def _parse(raw) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=dt_timezone.utc)
    return dt


def mark_scheduler_alive(now: Optional[datetime] = None) -> None:
    """每轮调度循环开头调用，写下"我活着"。"""
    state = load()
    state['scheduler_last_seen'] = (now or _now()).isoformat()
    _save(state)


def scheduler_last_seen() -> Optional[datetime]:
    return _parse(load().get('scheduler_last_seen'))


def job_due(job: str, min_interval_seconds: float,
            now: Optional[datetime] = None) -> bool:
    """该作业距上次执行是否已超过 ``min_interval_seconds``。

    从未执行过 → ``True``（首轮即跑）。
    """
    last = _parse((load().get('jobs') or {}).get(job))
    if last is None:
        return True
    return ((now or _now()) - last).total_seconds() >= min_interval_seconds


def mark_job_ran(job: str, now: Optional[datetime] = None) -> None:
    state = load()
    jobs = state.setdefault('jobs', {})
    jobs[job] = (now or _now()).isoformat()
    _save(state)


def _now() -> datetime:
    from django.utils import timezone
    return timezone.now()
