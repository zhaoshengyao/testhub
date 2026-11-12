# -*- coding: utf-8 -*-
"""压测执行的**唯一入口**（手工 / 定时 / 立即执行 共用）。

为什么要抽出来：执行逻辑原先整体塞在 ``PerfScenarioViewSet.execute`` 里。定时调度若
再写一遍，就会命中本项目最贵的教训之一 ——「**同一语义别写两遍**」（PITFALLS #3）：
只改一处、测试也只盖那一处，缺口会在"全绿"下存活。

职责切分（**HTTP 语义留在视图，执行语义收进本模块**）：

============  ==========================================================
调用方         负责
============  ==========================================================
视图          ``environment_id`` → 对象的解析（请求体形状问题）；
              把 :class:`PerfLaunchError` 映射成 **400**
调度器        算 ``next_run_time``、计数；把 ``PerfLaunchError`` 映射成
              **"跳过"**（不建 run、不算失败）
本模块        参数回落 → 环境校验 → form 现读接口 → R10 并发校验 →
              建 run → 派发 longrun 队列
============  ==========================================================

``trigger_type`` 由调用方给定：手工 = ``manual``、定时 = ``scheduled``、
外部 API = ``api``。于是 ``TRIGGER_SCHEDULED`` 终于有了**唯一写入点**（调度器那处）。

⚠️ 本模块**不得** import DRF / 请求上下文 —— 否则调度器无法共用它。
"""
from __future__ import annotations

import logging

from .api_snapshot import rebuild_form_config
from .models import PerfScenario, PerfTestRun
from .tasks import resolve_task_time_limits, run_perf_test_task

logger = logging.getLogger(__name__)


class PerfLaunchError(Exception):
    """面向调用方、可直接展示的中文原因（视图 → 400，调度器 → 跳过）。"""


def _resolve_int(value, default) -> int:
    """空值 / 非法值回落默认。

    ⚠️ "留空"是**合法**输入（定时任务里不填 = 用场景默认）：``None`` 与 ``''``
    都必须回落，不能被当成 0 —— 否则"没填并发"会静默变成 0 并发。
    """
    if value is None or value == '':
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning('压测参数非整数，回落场景默认值: %r', value)
        return int(default)


def _resolve_str(value, default) -> str:
    if value is None or value == '':
        return str(default)
    return str(value)


def launch_perf_run(*, scenario, environment=None, users=None, spawn_rate=None,
                    run_time=None, trigger_type=PerfTestRun.TRIGGER_MANUAL,
                    created_by=None) -> PerfTestRun:
    """建一条 :class:`PerfTestRun` 并派发到 longrun 队列。

    **唯一执行入口** —— 手工执行、定时调度、立即执行一次都走这里，
    保证"什么情况下不能压"的判定只有一份实现。

    校验顺序**有语义、不可调换**（与 2026-10 前的 ``views.execute`` 完全一致）：
    回落参数 → 环境归属 → form 模式必须有环境 → form 模式现读接口 →
    R10 单项目并发 → 组装 config → 建 run → 派发。

    :raises PerfLaunchError: 任一前置条件不满足（原因可直接展示给用户）。
    """
    # 1. 参数取值：缺省回落场景默认（手工与定时**共用**这一处回落逻辑）
    users_value = _resolve_int(users, scenario.default_users)
    spawn_rate_value = _resolve_int(spawn_rate, scenario.default_spawn_rate)
    run_time_value = _resolve_str(run_time, scenario.default_run_time)

    # 2. 环境必须属于场景所属项目（冗余字段可能被写歪 → 这里兜住）
    if environment is not None and environment.project_id != scenario.project_id:
        raise PerfLaunchError('目标环境不存在或不属于该项目')

    # 3. 表单模式的接口路径是从接口 URL 里剥出来的**相对路径**，host 必须由环境提供，
    #    否则 locust 直接报 "host is required"（不选环境的压测没有目标地址）。
    if scenario.mode == PerfScenario.MODE_FORM and environment is None:
        raise PerfLaunchError(
            '表单模式必须选择目标环境 —— 压测路径取自接口的相对路径，'
            'host 由环境决定（这样才压得到测试环境而不是接口里写死的地址）'
        )

    # 4. 「永远跟着接口走」：表单模式的请求内容在**执行这一刻**现读，用的是接口库
    #    此刻的定义，而不是场景保存那一刻的快照。接口被删 / 移出该项目 / 新增了
    #    压测不支持的能力时，明确拒绝执行并说明原因，绝不拿旧快照"照跑"。
    form_config = scenario.form_config
    if scenario.mode == PerfScenario.MODE_FORM:
        try:
            form_config = rebuild_form_config(
                scenario.project_id, (scenario.form_config or {}).get('tasks'),
            )
        except (ValueError, TypeError) as exc:
            raise PerfLaunchError(
                '场景引用的接口当前不可用，请回到场景编辑器确认：%s' % exc
            ) from exc

    # 5. R10：同一项目同时只允许 1 个执行中的压测（并发压测互相抢资源、结果失真）
    if PerfTestRun.objects.filter(
        project_id=scenario.project_id, status=PerfTestRun.STATUS_RUNNING,
    ).exists():
        raise PerfLaunchError('该项目已有压测在执行中，请等待完成')

    # 6. 组装执行参数快照（保证历史可复现）
    config = {
        'users': users_value,
        'spawn_rate': spawn_rate_value,
        'run_time': run_time_value,
        'host': environment.base_url if environment else None,
        # 本次执行**实际**压的请求（执行时解析出的快照）—— 单次执行的可追溯证据
        'form_config': form_config,
        # 场景里存的引用（只含 request_id + weight）
        'form_config_refs': scenario.form_config,
        'project_id': scenario.project_id,
        # 变量解析来源（{{var}}）：环境变量 + base_url；项目全局变量由
        # ExecutionContext 按 project_id 自行加载
        'variables': {
            **(environment.variables or {}),
            **({'base_url': environment.base_url} if environment else {}),
        },
    }

    # 7. 建 run（**全仓唯一**的 PerfTestRun 创建点）
    run = PerfTestRun.objects.create(
        scenario=scenario,
        project_id=scenario.project_id,
        environment=environment,
        config=config,
        status=PerfTestRun.STATUS_PENDING,
        trigger_type=trigger_type,
        created_by=created_by,
    )

    # 8. 派发（队列由 CELERY_TASK_ROUTES 路由到 longrun，无需显式指定）
    #    硬上限兜底（方案 §3.1）：Windows --pool=solo 下 soft_time_limit 不可靠，
    #    真正的卡死检测靠 last_heartbeat + mark_zombie_runs
    soft_limit, hard_limit = resolve_task_time_limits(run)
    run_perf_test_task.apply_async(
        args=[run.id], soft_time_limit=soft_limit, time_limit=hard_limit,
    )
    logger.info(
        '压测已派发 run=%s scenario=%s trigger=%s users=%s duration=%s',
        run.id, scenario.id, trigger_type, users_value, run_time_value,
    )
    return run
