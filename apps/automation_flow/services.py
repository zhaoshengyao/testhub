# -*- coding: utf-8 -*-
"""自动化编排服务层（方案 v3 B1+B2 范围）。

B1：状态机骨架 + 触发 + 空跑（API 分支跳过，只走 UI 分支逻辑）
B2：UI 脚本生成（match_element_by_description 主路径）+ 子进程批量执行
B3：接口分支实装（match_api_requests_by_description 匹配 + 去重组装临时套件
    + 引擎同步执行 + Allure 补调；方案 docs/AI用例采纳后自动化编排_B3接口侧小方案_2026-12-01.md）

铁律：
- 阶段产物幂等：已存在则跳过
- 重跑只删 artifacts 中本 flow 自己创建的 ID
- 取消 = 协作式哨兵，阶段边界检查 + 子进程 CANCEL
- 心跳每阶段边界刷新（mark_zombie 判据用 last_heartbeat）
"""
import copy
import json
import logging
import re
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.long_task import (
    LongRunningTaskRunner, ensure_run_dir, jsonl_path,
    cancel_requested, clear_cancel_flag, kill_process_tree, process_alive,
)
from apps.core.ws_protocol import push_log, push_progress, push_status
from apps.requirement_analysis.case_parser import split_steps_text
from apps.testcases.models import TestCase as CoreTestCase

from .matcher import (
    is_direct_nav_step,
    is_menu_like_element,
    match_api_requests_by_description,
    match_element_by_description,
    parse_action,
)
from .models import AutomationFlowRun, dj_now

logger = logging.getLogger(__name__)

# WS group 名 = task_group(MODULE, flow_id) = "automation_flow_flow_run_<uuid>"
# 与 consumers.py 的 group_prefix='automation_flow_flow' 对齐（routing 用 UUID 正则）
MODULE = 'automation_flow_flow'
VENV_PYTHON = Path(sys.executable)
BASE_DIR = Path(settings.BASE_DIR)


class FlowCancelled(Exception):
    """用户请求取消（协作式哨兵命中）。"""


def _beat(flow):
    flow.last_heartbeat = timezone.now()
    flow.save(update_fields=['last_heartbeat'])


def _log(flow, message, level='info'):
    ts = timezone.now().isoformat(timespec='seconds')
    flow.stage_logs = (flow.stage_logs or []) + [{'ts': ts, 'level': level, 'message': message}][:500]
    flow.save(update_fields=['stage_logs'])
    push_log(MODULE, flow.id, message, level=level)
    logger.info('[flow %s] %s', flow.id.hex[:8], message)


def _set_status(flow, status, stage='', progress=None, error=None):
    flow.status = status
    flow.current_stage = stage or status
    if progress is not None:
        flow.progress = progress
    if error is not None:
        flow.error_message = error or ''
    if status == AutomationFlowRun.STATUS_QUEUED and not flow.started_at:
        pass
    flow.save()
    push_status(MODULE, flow.id, status)


def _check_cancelled(flow):
    if (flow.artifacts or {}).get('cancel_requested'):
        raise FlowCancelled()
    # 子进程级取消哨兵（执行阶段写入 run_dir）
    if (flow.artifacts or {}).get('runner_run_id'):
        run_dir = ensure_run_dir(MODULE, str(flow.id))
        if cancel_requested(run_dir):
            raise FlowCancelled()


def _transition(flow, status, stage='', progress=None):
    """条件更新状态（乐观并发：仅当当前状态符合预期才推进）。"""
    _set_status(flow, status, stage=stage, progress=progress)
    if progress is not None:
        # B5：进度实时推送（WS；详情页进度条不再只靠轮询）
        push_progress(MODULE, str(flow.id), progress, stage)
    _beat(flow)


# ---------------------------------------------------------------------------
# 触发（视图调用）
# ---------------------------------------------------------------------------

VALIDATE_ENV = True  # 触发时强校验环境（方案 3.4）


def create_flow(*, user, project_id, case_ids, case_allocations=None,
                api_environment_id=None, source_run_id=None, ui_base_url='',
                login_username='', login_password='', execution_config=None):
    """创建编排（含服务端环境校验，方案 v3 3.4）。

    Returns: AutomationFlowRun
    Raises: ValueError（校验失败）
    """
    from apps.projects.models import Project
    from apps.api_testing.models import Environment, ApiRequest
    from apps.ui_automation.models import Element
    from apps.pipeline.models import PipelineRun

    try:
        project = Project.objects.get(id=project_id)
    except Project.DoesNotExist:
        raise ValueError('项目不存在')

    cases = CoreTestCase.objects.filter(id__in=case_ids, project_id=project_id)
    if cases.count() != len(set(case_ids)):
        raise ValueError('存在不属于该项目或不存在的用例，请刷新用例列表')

    allocations = {}
    for alloc in (case_allocations or []):
        try:
            cid = int(alloc.get('case_id'))
            target = alloc.get('target', 'skip')
        except (TypeError, ValueError):
            raise ValueError('分配项格式错误')
        if target not in ('ui', 'api', 'skip'):
            raise ValueError(f'非法目标体系: {target}')
        allocations[str(cid)] = target

    # 默认分配规则（方案 v3 3.4）：ui→UI；api→API；functional/integration/perf/security→跳过
    for case in cases:
        key = str(case.id)
        if key not in allocations:
            tt = (case.test_type or '').lower()
            if tt == 'ui':
                allocations[key] = 'ui'
            elif tt == 'api':
                allocations[key] = 'api'
            else:
                allocations[key] = 'skip'

    has_ui = any(v == 'ui' for v in allocations.values())
    has_api = any(v == 'api' for v in allocations.values())

    # UI 环境校验：project.ui_base_url 必填；允许请求显式补填（对话框手填，
    # 仅空项目时回写项目，下次无需再填；不覆盖既有配置）
    override = (ui_base_url or '').strip()
    if has_ui:
        if override:
            if not override.startswith(('http://', 'https://')):
                raise ValueError('UI 基础 URL 必须以 http:// 或 https:// 开头')
            ui_base_url = override
            if not (project.ui_base_url or '').strip():
                project.ui_base_url = override
                project.save(update_fields=['ui_base_url'])
        else:
            ui_base_url = (project.ui_base_url or '').strip()
        if not ui_base_url:
            raise ValueError('项目未配置 UI 基础 URL（ui_base_url），请在启动对话框中补填，或到项目设置补齐后再启动 UI 自动化编排')
        if VALIDATE_ENV:
            element_count = Element.objects.filter(project=project).count()
            if element_count == 0:
                _src = PipelineRun.objects.filter(id=source_run_id).first() if source_run_id else None
                has_snap = _src and ((_src.artifacts or {}).get('page_snapshots'))
                if not has_snap:
                    raise ValueError(
                        '项目尚无 UI 元素资产，且未选择带页面快照的流水线来源——UI 脚本将无法绑定元素。'
                        '请先通过流水线浏览器探索积累元素，或改选「接口自动化/跳过」')

    # 接口环境校验（P2-7）：归属本项目或 GLOBAL
    api_env = None
    if has_api:
        if api_environment_id:
            api_env = Environment.objects.filter(
                Q(id=api_environment_id) & (Q(project=project) | Q(scope='GLOBAL'))
            ).first()
            if not api_env:
                raise ValueError('接口环境不存在、不属于该项目且非全局环境')
        else:
            api_env = Environment.objects.filter(
                Q(project=project) | Q(scope='GLOBAL'), is_active=True
            ).order_by('sort_order').first()
            if not api_env:
                raise ValueError('项目没有可用的接口执行环境（项目环境或全局环境），请先在接口测试模块创建')

    source_run = None
    if source_run_id:
        source_run = PipelineRun.objects.filter(id=source_run_id).first()
        if not source_run:
            raise ValueError('快照来源流水线不存在')

    # 登录凭据（可选）：VariableCrypto 加密落库，仅执行子进程内存解密，不写日志明文
    input_config = {}
    account = (login_username or '').strip()
    password = login_password or ''
    if account and password:
        try:
            from apps.api_testing.crypto import VariableCrypto
            input_config['credentials_enc'] = VariableCrypto().encrypt(
                json.dumps({'account': account, 'password': password}))
        except Exception as exc:
            raise ValueError(f'登录凭据加密失败: {exc}')

    # 执行配置（可选，服务端归一化）：用例间隔 / 失败自动重试
    exec_cfg_raw = execution_config if isinstance(execution_config, dict) else {}
    try:
        interval_ms = int(exec_cfg_raw.get('case_interval_ms', 0))
    except (TypeError, ValueError):
        raise ValueError('执行配置 case_interval_ms 必须是整数')
    if not 0 <= interval_ms <= 60000:
        raise ValueError('执行配置 case_interval_ms 需在 0-60000 毫秒之间')
    retry_once = bool(exec_cfg_raw.get('retry_failed_once', True))
    exec_config = {'case_interval_ms': interval_ms, 'retry_failed_once': retry_once}

    flow = AutomationFlowRun.objects.create(
        project=project,
        creator=user,
        status=AutomationFlowRun.STATUS_CREATED,
        source_case_ids=[int(c) for c in case_ids],
        allocation=allocations,
        ui_base_url=ui_base_url,
        api_environment=api_env,
        source_run=source_run,
        input_config=input_config,
        execution_config=exec_config,
    )
    return flow


def enqueue_flow(flow):
    """条件更新置 queued 并投递 longrun（幂等：仅 created/可重跑态能领取）。"""
    rows = AutomationFlowRun.objects.filter(
        id=flow.id,
        status__in=[AutomationFlowRun.STATUS_CREATED] + AutomationFlowRun.RERUNNABLE_STATUSES,
    ).update(status=AutomationFlowRun.STATUS_QUEUED)
    if rows != 1:
        raise ValueError('当前状态不允许启动（可能已被其他操作领取）')
    flow.refresh_from_db()
    from .tasks import run_automation_flow
    run_automation_flow.delay(str(flow.id))
    return flow


def request_cancel(flow):
    """协作式取消：写哨兵（DB + 子进程 run_dir 双通道）。"""
    artifacts = flow.artifacts or {}
    artifacts['cancel_requested'] = True
    flow.artifacts = artifacts
    if flow.status in (AutomationFlowRun.STATUS_COMPLETED,):
        flow.save(update_fields=['artifacts'])
        return False
    flow.save(update_fields=['artifacts'])
    # 子进程哨兵
    run_dir = ensure_run_dir(MODULE, str(flow.id))
    (run_dir / 'CANCEL').write_text('1', encoding='utf-8')
    return True


def retry_flow(flow, user):
    """重跑：清理本 flow 自己创建的产物后重新入队（方案 3.6）。"""
    if flow.status not in AutomationFlowRun.RERUNNABLE_STATUSES:
        raise ValueError('仅失败/取消/完成的流程可重跑')
    _clean_own_artifacts(flow)
    flow.error_message = ''
    flow.started_at = None
    flow.completed_at = None
    flow.stage_logs = []
    # B5：重跑即刷新心跳 —— pending 僵尸判据用 last_heartbeat（同 pipeline 的理由，
    # created_at 是老值会把刚入队的 run 误判）
    flow.last_heartbeat = timezone.now()
    flow.save()
    run_dir = ensure_run_dir(MODULE, str(flow.id))
    clear_cancel_flag(run_dir)
    return enqueue_flow(flow)


def _clean_own_artifacts(flow):
    """只删 artifacts 里记录的、本 flow 自己创建的对象（用户铁律：禁止捞现存记录后删）。"""
    from apps.ui_automation.models import TestCase as UiTestCase, TestSuite as UiTestSuite
    from apps.api_testing.models import TestSuite as ApiTestSuite
    from apps.defects.models import Defect

    artifacts = flow.artifacts or {}
    ui_suite_id = artifacts.get('ui_suite_id')
    if ui_suite_id:
        UiTestSuite.objects.filter(id=ui_suite_id, name__startswith='编排-').delete()
    api_suite_id = artifacts.get('api_suite_id')
    if api_suite_id:
        # 级联删 TestSuiteRequest 与本 flow 的接口 TestExecution（模型外键均 CASCADE）
        ApiTestSuite.objects.filter(id=api_suite_id, name__startswith='编排-').delete()
    ui_case_ids = artifacts.get('ui_case_ids') or []
    if ui_case_ids:
        # 只删 case_map 里本 flow 生成的（按创建人=creator 双保险过滤）
        UiTestCase.objects.filter(id__in=ui_case_ids, created_by=flow.creator).delete()
    defect_ids = artifacts.get('defect_ids') or []
    if defect_ids:
        Defect.objects.filter(id__in=defect_ids, is_auto_generated=True).delete()
    flow.artifacts = {}
    flow.save(update_fields=['artifacts'])


# ---------------------------------------------------------------------------
# B4：失败自动建账 + 缺陷确认 + 终版报告
# ---------------------------------------------------------------------------

AUTO_DEFECT_LIMIT = 20  # 单次编排自动登记缺陷上限，超出截断（防雪崩）


def _source_case_for(flow, kind, key):
    """由生成产物反查源核心用例 ID（只在本 flow 生成的产物间匹配）。"""
    case_map = (flow.artifacts or {}).get('case_map') or {}
    field = 'ui_case_id' if kind == 'ui' else 'api_request_ids'
    for case_id, info in case_map.items():
        vals = info.get(field) or []
        if isinstance(vals, list):
            if key in vals:
                return int(case_id)
        elif vals == key:
            return int(case_id)
    return None


def _inferred_ui_case_ids(flow):
    """「推断规则(人工)」UI 用例 id 集合：case_map 反查源核心用例，tags 含 rule:IN- 前缀。

    IN-xxx 来自竞品惯例推断（business_model.inferred_rules），confidence < 1，
    其失败可能是推断本身不成立——不自动建缺陷，归入「待人工甄别」。
    tags 落在核心用例（testcases.TestCase）上；UiTestCase 无 tags 字段，故走 case_map。
    """
    from apps.testcases.models import TestCase as CoreTestCase

    case_map = (flow.artifacts or {}).get('case_map') or {}
    pairs = []
    for core_id, info in case_map.items():
        ui_id = (info or {}).get('ui_case_id')
        if str(core_id).isdigit() and ui_id:
            pairs.append((int(core_id), int(ui_id)))
    if not pairs:
        return set()
    inferred_core = set()
    for cid, tags in CoreTestCase.objects.filter(
            id__in=[c for c, _ in pairs]).values_list('id', 'tags'):
        if any(str(t).startswith('rule:IN-') for t in (tags or [])):
            inferred_core.add(cid)
    return {ui for core, ui in pairs if core in inferred_core}


def _collect_failed_items(flow, executions):
    """收集需要自动建账的失败项。

    UI 侧 executions 里的 id 是套件级 TestExecution，逐用例失败行要按
    ui_suite_id（重跑后随套件级联删除，天然不串批）反查 TestCaseExecution。

    Returns: (failed, inferred_manual_count)——inferred_manual_count 为因
    「推断规则(人工)」被跳过、待人工甄别的失败条数。
    """
    artifacts = flow.artifacts or {}
    inferred_ids = _inferred_ui_case_ids(flow)
    failed = []
    inferred_manual = 0
    for entry in executions:
        kind = entry.get('source', 'ui')
        if str(entry.get('status') or '').lower() == 'passed':
            continue
        if kind == 'ui':
            from apps.ui_automation.models import TestCaseExecution
            suite_id = artifacts.get('ui_suite_id')
            ui_case_ids = artifacts.get('ui_case_ids') or []
            scope = Q(test_suite_id=suite_id) if suite_id else Q(test_case_id__in=ui_case_ids)
            rows = TestCaseExecution.objects.filter(
                scope, status__in=('failed', 'error')).order_by('id')
            for row in rows:
                if row.is_flaky:
                    continue  # flaky（重试通过）属环境抖动，不建缺陷账
                if row.test_case_id in inferred_ids:
                    inferred_manual += 1  # 推断规则(人工)失败：不建账，待人工甄别
                    continue
                message = (row.error_message or '') or f'用例执行状态: {row.status}'
                failed.append({
                    'kind': 'ui', 'row': row, 'message': message, 'suite_request': None,
                    'source_case_id': _source_case_for(flow, 'ui', row.test_case_id),
                })
        else:
            from apps.api_testing.models import TestExecution, TestSuiteRequest
            execution = TestExecution.objects.filter(id=entry.get('id')).first()
            if execution is None:
                continue
            results = execution.results if isinstance(execution.results, list) else []
            # 引擎按 TestSuiteRequest 顺序逐条执行并 append（execution_engine.py:228-235）
            suite_requests = list(TestSuiteRequest.objects.filter(
                test_suite_id=execution.test_suite_id).order_by('order', 'id'))
            for idx, item in enumerate(results):
                if item.get('passed'):
                    continue
                suite_request = suite_requests[idx] if idx < len(suite_requests) else None
                message = (item.get('error')
                           or f"接口断言失败: {item.get('name') or '未知请求'}")
                failed.append({
                    'kind': 'api', 'row': item, 'message': message,
                    'suite_request': suite_request,
                    'source_case_id': (
                        _source_case_for(flow, 'api', suite_request.request_id)
                        if suite_request else None),
                })
    return failed, inferred_manual


def _auto_create_defects(flow):
    """B4：把失败执行项自动登记为待确认缺陷（status=pending，不判定有效性）。"""
    artifacts = flow.artifacts or {}
    # Stage E 只把 executions 写进报告不落 artifacts，这里按 DB 实时兜底汇总
    executions = artifacts.get('executions') or _collect_execution_summaries(flow)
    if not executions:
        return
    failed, inferred_manual = _collect_failed_items(flow, executions)
    if not failed:
        if inferred_manual:
            # 全部失败均为推断规则(人工)类：无建账也要落 skipped 计数供报告展示
            artifacts['inferred_manual_skipped'] = inferred_manual
            flow.artifacts = artifacts
            flow.save(update_fields=['artifacts'])
        _log(flow, '自动建账：无失败项，跳过缺陷登记'
                   + (f'（另有 {inferred_manual} 条推断规则(人工)类失败待人工甄别，未建账）'
                      if inferred_manual else ''))
        return

    from apps.defects.models import Defect
    env_text = flow.ui_base_url or (str(flow.api_environment) if flow.api_environment else '')
    defect_ids, defect_map, truncated = [], {}, 0
    for f in failed:
        if len(defect_ids) >= AUTO_DEFECT_LIMIT:
            truncated = len(failed) - AUTO_DEFECT_LIMIT
            break
        row, kind = f['row'], f['kind']
        if kind == 'ui':
            name = getattr(getattr(row, 'test_case', None), 'name', '') or f'UI用例#{row.test_case_id}'
            title = f'[自动] UI 用例执行失败: {name}'
            steps = ''
            expected, actual = '用例执行通过', f['message']
        else:
            name = row.get('name') or (f['suite_request'].request.name if f['suite_request'] else '未知请求')
            method = (row.get('method')
                      or (f['suite_request'].request.method if f['suite_request'] else '') or '')
            url = (row.get('url')
                   or (f['suite_request'].request.url if f['suite_request'] else '') or '')
            title = f'[自动] 接口请求失败: {name}'
            steps = f'{method} {url}'.strip()
            expected, actual = '接口请求与断言全部通过', f['message']
        description = (
            f'自动化编排自动登记（flow {flow.id}）。\n'
            f'失败信息: {f["message"]}\n'
            f'源核心用例: #{f["source_case_id"] or "未知"}'
        )
        defect = Defect.objects.create(
            title=title[:200],
            description=description,
            severity='major',
            status='pending',
            is_auto_generated=True,
            project=flow.project,
            testcase_id=int(f['source_case_id']) if f['source_case_id'] else None,
            environment=(env_text or '')[:200],
            steps_to_reproduce=steps[:2000],
            expected_result=expected[:1000],
            actual_result=actual[:1000],
            created_by=flow.creator,
        )
        defect_ids.append(defect.id)
        defect_map[str(defect.id)] = {
            'kind': kind,
            'source_case_id': f['source_case_id'],
            'name': str(name)[:200],
            'message': f['message'][:500],
        }

    artifacts['defect_ids'] = defect_ids
    artifacts['defect_map'] = defect_map
    if truncated:
        artifacts['defect_truncated'] = truncated
    if inferred_manual:
        # 2026-12-16 推断规则(人工)类失败不建账，计数入 artifacts 供报告展示
        artifacts['inferred_manual_skipped'] = inferred_manual
    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])
    _log(flow, f'自动建账：登记 {len(defect_ids)} 条待确认缺陷'
               + (f'（超出上限截断 {truncated} 项）' if truncated else '')
               + (f'；另有 {inferred_manual} 条推断规则(人工)类失败待人工甄别，未建账'
                  if inferred_manual else ''))


# UI 失败用例错误分类规则：按 error_message 关键词归桶（顺序即优先级，
# 先判精确的诊断文案，再判超时兜底）
_FAILURE_CLASS_RULES = (
    ('assertion', ('断言', '期望', '预期结果不符')),
    ('element_missing', ('候选定位诊断', '0 个匹配', '未找到匹配元素', '未找到', '没有可见')),
    ('llm', ('LLM', '429', '限流', 'rate limit')),
    ('timeout', ('Timeout', '超时', 'timed out', 'TimeoutError')),
)

_FAILURE_CLASS_ORDER = ('assertion', 'element_missing', 'llm', 'timeout',
                        'inferred_manual', 'other')


def _classify_failure_message(message):
    msg = message or ''
    for key, words in _FAILURE_CLASS_RULES:
        if any(w in msg for w in words):
            return key
    return 'other'


def _ui_case_executions_qs(flow):
    """UI 用例级执行记录：TestCaseExecution 只关联 suite（无 execution 外键），按 ui_suite_id 归集。"""
    from apps.ui_automation.models import TestCaseExecution
    qs = TestCaseExecution.objects.all()
    suite_id = (flow.artifacts or {}).get('ui_suite_id')
    return qs.filter(test_suite_id=suite_id) if suite_id else qs


def _ui_flaky_count(flow):
    return _ui_case_executions_qs(flow).filter(is_flaky=True).count()


def _ui_failure_breakdown(flow):
    """把 UI 执行的失败用例按错误关键词归类，用于报告失败分布展示。

    2026-12-16 新增 inferred_manual 桶：源核心用例 tags 含 rule:IN-（竞品推断
    规则生成，需人工甄别）的失败优先归入该桶，不再按错误关键词细分。
    tags 在核心用例上（UiTestCase 无 tags 字段），经 case_map 反查。
    """
    breakdown = {k: 0 for k in _FAILURE_CLASS_ORDER}
    inferred_ids = _inferred_ui_case_ids(flow)
    rows = _ui_case_executions_qs(flow).filter(status__in=('failed', 'error'))
    for row in rows:
        if row.test_case_id in inferred_ids:
            breakdown['inferred_manual'] += 1
        else:
            breakdown[_classify_failure_message(row.error_message)] += 1
    return breakdown


def _merge_failure_breakdown(executions):
    totals = {k: 0 for k in _FAILURE_CLASS_ORDER}
    for e in executions:
        for k, v in (e.get('failure_breakdown') or {}).items():
            if k in totals:
                totals[k] += v
    return totals


def _collect_execution_summaries(flow):
    """终版报告用：按 DB 现状实时汇总执行记录（与 Stage E 口径一致）。"""
    artifacts = flow.artifacts or {}
    executions = []
    ui_exec_id = artifacts.get('ui_execution_id')
    if ui_exec_id:
        from apps.ui_automation.models import TestExecution as UiExecution
        ui_exec = UiExecution.objects.filter(id=ui_exec_id).first()
        if ui_exec:
            executions.append({
                'source': 'ui', 'id': ui_exec.id, 'status': ui_exec.status,
                'passed': ui_exec.passed_cases, 'failed': ui_exec.failed_cases,
                'total': ui_exec.total_cases,
                'flaky': _ui_flaky_count(flow),
                'failure_breakdown': _ui_failure_breakdown(flow),
                'suite_id': artifacts.get('ui_suite_id'),
            })
    api_exec_id = artifacts.get('api_execution_id')
    if api_exec_id:
        from apps.api_testing.models import TestExecution as ApiExecution
        api_exec = ApiExecution.objects.filter(id=api_exec_id).first()
        if api_exec:
            executions.append({
                'source': 'api', 'id': api_exec.id, 'status': api_exec.status,
                'passed': api_exec.passed_requests, 'failed': api_exec.failed_requests,
                'total': api_exec.total_requests, 'suite_id': artifacts.get('api_suite_id'),
                'count_unit': 'request', 'allure': artifacts.get('api_allure_report', ''),
            })
    return executions


# ---------------------------------------------------------------------------
# 主编排（Celery task 调用）
# ---------------------------------------------------------------------------

def run_flow(flow_id):
    """主编排：状态机推进（B1+B2 范围）。"""
    flow = AutomationFlowRun.objects.filter(id=flow_id).first()
    if not flow:
        logger.error('flow %s 不存在', flow_id)
        return

    flow.started_at = timezone.now()
    flow.error_message = ''
    flow.save(update_fields=['started_at', 'error_message'])
    _set_status(flow, AutomationFlowRun.STATUS_ALLOCATING, stage='allocating', progress=5)

    try:
        _stage_allocating(flow)
        _stage_generating_ui(flow)
        _stage_generating_api(flow)  # B1: API 分支标记跳过（B3 实现）
        _stage_executing(flow)
        _stage_reporting_initial(flow)
        _auto_create_defects(flow)  # B4：失败执行项自动登记待确认缺陷
        # B4：有自动登记的缺陷则挂起待人工确认，否则直接完成
        pending_defect_ids = (flow.artifacts or {}).get('defect_ids') or []
        if pending_defect_ids:
            _set_status(flow, AutomationFlowRun.STATUS_AWAITING_CONFIRMATION,
                        stage='awaiting_confirmation', progress=95)
            _log(flow, f'编排暂停：{len(pending_defect_ids)} 条自动缺陷待确认'
                       '（详情页确认缺陷后可生成终版报告）', level='warning')
        else:
            _set_status(flow, AutomationFlowRun.STATUS_COMPLETED, stage='completed', progress=100)
            flow.completed_at = timezone.now()
            flow.save(update_fields=['completed_at'])
            _log(flow, '编排完成')
    except FlowCancelled:
        _set_status(flow, AutomationFlowRun.STATUS_CANCELLED, stage='cancelled', error='用户取消')
        _log(flow, '编排已取消', level='warning')
    except Exception as exc:
        logger.exception('flow %s 失败', flow_id)
        _set_status(flow, AutomationFlowRun.STATUS_FAILED, stage='failed', error=str(exc)[:2000])
        _log(flow, f'编排失败: {exc}', level='error')
    finally:
        # WP7：终态推送通知（取消不推——人为操作无信息量）
        if flow.status in (AutomationFlowRun.STATUS_AWAITING_CONFIRMATION,
                           AutomationFlowRun.STATUS_COMPLETED,
                           AutomationFlowRun.STATUS_FAILED):
            try:
                _notify_flow_finished(flow)
            except Exception:
                logger.exception('flow %s 通知发送异常（不影响编排结果）', flow_id)
        _beat(flow)


def _get_cases(flow, target):
    ids = [k for k, v in (flow.allocation or {}).items() if v == target]
    if not ids:
        return []
    return list(CoreTestCase.objects.filter(id__in=[int(i) for i in ids]).order_by('id'))


# ---------------------------------------------------------------------------
# WP7：终态通知 + 定时调度触发
# ---------------------------------------------------------------------------

def _notify_flow_finished(flow):
    """编排到终态（待确认/完成/失败）时推送 Webhook 通知（飞书/企微/钉钉）。

    无启用机器人时静默跳过；发送异常只记日志，绝不影响编排结果。
    """
    from django.conf import settings as dj_settings
    from apps.core.notification_service import NotificationService

    bots = NotificationService.get_active_bots()  # 编排跨 ui/api 两域，不按业务域过滤
    if not bots:
        return

    summary = {}
    report = flow.reports.filter(version=1).first()
    if report:
        summary = report.summary or {}
    passed = summary.get('passed')
    failed = summary.get('failed')
    total = summary.get('total')
    status_text = flow.get_status_display()
    lines = [f'**自动化编排执行结束**（{status_text}）',
             f'- 项目：{flow.project.name}']

    if total is not None:
        flaky = summary.get('flaky') or 0
        lines.append(f'- 结果：通过 {passed} / 失败 {failed} / 共 {total}'
                     + (f'（flaky {flaky} 条）' if flaky else ''))
        breakdown = summary.get('failure_breakdown') or {}
        parts = [f'{label} {count}' for label, count in [
            ('断言', breakdown.get('assertion')),
            ('元素缺失', breakdown.get('element_missing')),
            ('超时', breakdown.get('timeout')),
            ('LLM限流', breakdown.get('llm')),
            ('其他', breakdown.get('other')),
        ] if count]
        if parts:
            lines.append('- 失败分布：' + ' · '.join(parts))
    elif flow.status == AutomationFlowRun.STATUS_FAILED:
        lines.append(f'- 失败原因：{(flow.error_message or "未知")[:200]}')

    if flow.status == AutomationFlowRun.STATUS_AWAITING_CONFIRMATION:
        defect_ids = (flow.artifacts or {}).get('defect_ids') or []
        lines.append(f'- 待办：{len(defect_ids)} 条自动缺陷待确认后生成终版报告')

    base = (getattr(dj_settings, 'FRONTEND_BASE_URL', '') or '').rstrip('/')
    if base:
        lines.append(f'- 详情：{base}/ai-generation/automation-flows/{flow.id}')

    title = f'自动化编排{"待确认" if flow.status == AutomationFlowRun.STATUS_AWAITING_CONFIRMATION else "结束"}'
    ok_all, results = True, []
    for bot in bots:
        try:
            r = NotificationService.send_webhook(bot, '\n'.join(lines), title=title,
                                                 is_success=(flow.status != AutomationFlowRun.STATUS_FAILED))
            results.append({'bot': bot.get('name') or bot.get('type'), 'success': r.get('success')})
            if not r.get('success'):
                ok_all = False
        except Exception as exc:
            ok_all = False
            results.append({'bot': bot.get('name') or bot.get('type'), 'error': str(exc)[:200]})
    _log(flow, f'通知推送完成（{"全部成功" if ok_all else "部分失败"}：'
               f'{sum(1 for r in results if r.get("success"))}/{len(results)}）', level='info')


def trigger_schedule(schedule):
    """按调度快照创建并启动一次编排（等价人工重跑模板 run）。

    Returns: AutomationFlowRun（已排队）
    Raises: ValueError（create_flow 校验失败）
    """
    from apps.api_testing.crypto import VariableCrypto

    allocation = schedule.allocation or {}
    case_ids = [int(k) for k in allocation.keys()]
    if not case_ids:
        raise ValueError('调度缺少用例分配快照，请删除后重建')

    login_username = login_password = ''
    enc = (schedule.input_config or {}).get('credentials_enc')
    if enc:
        try:
            cred = json.loads(VariableCrypto().decrypt(enc))
            login_username = cred.get('account', '')
            login_password = cred.get('password', '')
        except Exception as exc:
            logger.warning('调度 %s 凭据解密失败，本次不带登录态: %s', schedule.name, exc)

    flow = create_flow(
        user=schedule.created_by,
        project_id=schedule.project_id,
        case_ids=case_ids,
        case_allocations=[{'case_id': int(k), 'target': v} for k, v in allocation.items()],
        api_environment_id=schedule.api_environment_id,
        # source_run_id 语义是「流水线探索 run」（PipelineRun），非编排 run
        source_run_id=schedule.source_pipeline_run_id,
        ui_base_url=schedule.ui_base_url,
        login_username=login_username,
        login_password=login_password,
        execution_config=schedule.execution_config or None,
    )
    enqueue_flow(flow)
    schedule.mark_triggered(True, {'flow_id': str(flow.id), 'status': flow.status}, flow=flow)
    logger.info('调度 %s 已触发编排 %s', schedule.name, flow.id)
    return flow


def run_due_schedules():
    """调度器 tick 调用：触发所有到点的启用调度。Returns: 触发数。"""
    from .models import AutomationFlowSchedule

    now = dj_now()
    due = list(AutomationFlowSchedule.objects
               .filter(status=AutomationFlowSchedule.STATUS_ACTIVE,
                       next_run_time__isnull=False, next_run_time__lte=now)
               .select_related('project', 'created_by'))
    for schedule in due:
        try:
            trigger_schedule(schedule)
        except Exception as exc:
            logger.error('调度 %s 触发失败: %s', schedule.name, exc, exc_info=True)
            schedule.mark_triggered(False, {'error': str(exc)[:500]})
    return len(due)


def _api_pool(flow):
    """项目 HTTP 接口资产池（B3 Stage C 候选；WEBSOCKET 类型保守排除，方案拍板点 3）。"""
    from apps.api_testing.models import ApiRequest
    return (ApiRequest.objects
            .filter(collection__project=flow.project, request_type='HTTP')
            .order_by('order', 'created_at'))


def _stage_allocating(flow):
    """Stage A：分组 + 前置校验（无资产跳过，不失败）。"""
    _check_cancelled(flow)
    artifacts = flow.artifacts or {}
    case_map = artifacts.get('case_map') or {}
    allocation_detail = {}

    ui_cases = _get_cases(flow, 'ui')
    api_cases = _get_cases(flow, 'api')

    # UI 前置：Element 资产或快照
    if ui_cases:
        from apps.ui_automation.models import Element
        has_elements = Element.objects.filter(project=flow.project).exists()
        snaps = []
        if flow.source_run:
            snaps = (flow.source_run.artifacts or {}).get('page_snapshots') or []
        if not has_elements and not snaps:
            for c in ui_cases:
                case_map[str(c.id)] = {'status': 'skipped', 'reason': '缺少 Element 资产与页面快照'}
            allocation_detail['ui'] = {'status': 'skipped', 'reason': '无元素资产/快照'}
            _log(flow, f'UI 分组 {len(ui_cases)} 条用例全部跳过：项目无 Element 资产且无快照', level='warning')
        else:
            allocation_detail['ui'] = {'status': 'ok', 'count': len(ui_cases)}
    else:
        allocation_detail['ui'] = {'status': 'empty'}

    # 接口前置：ApiRequest 资产池（B3 实装；无池跳过不失败，对齐 v3 Stage A）
    if api_cases:
        pool_count = _api_pool(flow).count()
        if pool_count == 0:
            for c in api_cases:
                case_map[str(c.id)] = {'status': 'skipped', 'reason': '项目无 ApiRequest 资产池'}
            allocation_detail['api'] = {'status': 'skipped', 'reason': '无 ApiRequest 资产池'}
            _log(flow, f'接口分组 {len(api_cases)} 条用例全部跳过：项目无 ApiRequest 资产池', level='warning')
        else:
            allocation_detail['api'] = {'status': 'ok', 'count': len(api_cases), 'pool': pool_count}
    else:
        allocation_detail['api'] = {'status': 'empty'}

    for c in _get_cases(flow, 'skip'):
        case_map.setdefault(str(c.id), {'status': 'skipped', 'reason': '用户分配跳过'})

    artifacts['allocation_detail'] = allocation_detail
    artifacts['case_map'] = case_map
    flow.artifacts = artifacts
    flow.allocation = flow.allocation or {}
    flow.save(update_fields=['artifacts'])
    _transition(flow, AutomationFlowRun.STATUS_GENERATING_UI, stage='generating_ui', progress=15)
    # 跳过数 = case_map 里被处置为 skipped 的条数（case_map 只含 skipped 写入，
    # 用总长减 UI/接口会得出负数，如全 UI 时 0-125=-125）
    skipped_count = sum(1 for v in case_map.values() if isinstance(v, dict) and v.get('status') == 'skipped')
    _log(flow, f'分配完成：UI {len(ui_cases)} / 接口 {len(api_cases)} / 跳过 {skipped_count}')


def _stage_generating_ui(flow):
    """Stage B：核心用例 → ui_automation.TestCase + TestCaseStep（元素绑定主路径）。"""
    _check_cancelled(flow)
    artifacts = flow.artifacts or {}
    if artifacts.get('ui_case_ids'):
        _log(flow, 'UI 产物已存在，幂等跳过')
        return

    case_map = artifacts.get('case_map') or {}
    ui_cases = [c for c in _get_cases(flow, 'ui')
                if (case_map.get(str(c.id)) or {}).get('status') != 'skipped']
    if not ui_cases:
        _log(flow, 'UI 分组为空或已跳过，跳过生成')
        _transition(flow, AutomationFlowRun.STATUS_GENERATING_API, stage='generating_api', progress=30)
        return

    from apps.ui_automation.models import TestCase as UiTestCase, TestCaseStep

    needs_binding_total = 0
    ui_case_ids = []
    generated = 0
    for case in ui_cases:
        _check_cancelled(flow)
        # 幂等：同名同创建人重跑恢复（clean_own_artifacts 已删，正常不会命中）
        ui_case = UiTestCase.objects.create(
            name=(case.title or f'核心用例-{case.id}')[:200],
            description=f'自动化编排生成（源核心用例 #{case.id}）',
            project=flow.project,
            status='draft',
            created_by=flow.creator,
        )
        steps = split_steps_text(case.steps or '')
        # 页面状态机导航前置：跟踪"当前页面"（起步为落地页 path）。
        # 任一步骤要操作的元素登记在非当前页页面时，在该步骤前自动补一条
        # openUrl 并更新当前页；地址栏导航步骤同样更新当前页。
        # （R17 实测：仅处理第 1 步会漏掉"登录→直接操作深层页元素"的用例，
        # 这类用例是失败大头；登录步骤元素 page 为中文名无法构造 URL，自然跳过。）
        step_rows = []
        base_path = (urlparse(flow.ui_base_url or '').path or '/').rstrip('/') or '/'
        cur_path = base_path
        for idx, parsed in enumerate(steps, start=1):
            action, needs_element = parse_action(parsed.get('action') or '')
            element = None
            confidence = 0.0
            input_value = ''
            # 地址栏导航类步骤：对象是浏览器地址栏，脚本直接 goto，
            # 不做元素匹配、不进人工绑定清单，并推进页面状态
            is_nav, nav_url = is_direct_nav_step(parsed.get('action') or '')
            if is_nav:
                action = 'openUrl'
                needs_element = False
                input_value = nav_url or ''
                if input_value.startswith('http'):
                    cur_path = (urlparse(input_value).path or '/').rstrip('/') or '/'
                elif input_value.startswith('/'):
                    cur_path = input_value.rstrip('/') or '/'
            elif needs_element:
                element, confidence = match_element_by_description(
                    flow.project, parsed.get('action') or '')
                if element is not None and not is_menu_like_element(element):
                    elem_page = (getattr(element, 'page', '') or '').strip()
                    # page 存在三种实测形态：相对路径 /finance/xxx、完整 URL
                    # http://host/finance/xxx、中文名（如"登录页"，无法构造 URL，忽略）
                    if elem_page and (elem_page.startswith('/') or elem_page.startswith('http')):
                        if elem_page.startswith('http'):
                            input_value = elem_page  # 完整 URL 直接给执行端 goto
                            norm = (urlparse(elem_page).path or '/').rstrip('/') or '/'
                        else:
                            input_value = elem_page
                            norm = ('/' + elem_page.lstrip('/')).rstrip('/') or '/'
                        if norm != cur_path:
                            # 元素不在当前页：插导航并推进页面状态
                            step_rows.append(TestCaseStep(
                                test_case=ui_case,
                                step_number=len(step_rows) + 1,
                                action_type='openUrl',
                                element=None,
                                input_value=input_value,
                                description=f'[自动导航] 打开元素所在页面 {input_value}',
                            ))
                            cur_path = norm
            description = parsed.get('action') or ''
            # 回车提交类步骤：如「点击"前往"或按回车」「点击"前往"」。AI 臆造的
            # 「前往」按钮在页面上通常不存在（Element Plus 分页跳转组件只支持
            # 回车提交）。若上一生成步骤是 fill，则转成对该输入框的 Enter 按键
            # 并复用其元素，避免无意义地进入人工绑定清单
            if (not is_nav
                    and re.search(r'按\s*(回车|enter)|点击\s*[“"]?\s*前往', description, re.I)
                    and step_rows and step_rows[-1].action_type == 'fill'
                    and step_rows[-1].element is not None):
                prev_el = step_rows[-1].element
                action = 'keyPress'
                needs_element = False
                element = prev_el
                description = f'[自动按键] 在 {prev_el.name} 上按回车提交'
            # 断言步骤细分：按描述语义分派断言类型。页面级断言（urlContains/
            # pageContains）无需绑定元素，避免「验证跳转至 XX」类步骤因无元素
            # 而以元素级 textContains 空 selector 执行失败
            generated_assert_type = ''
            if action == 'assert':
                if re.search(r'跳转|url|地址', description, re.I):
                    generated_assert_type = 'urlContains'
                elif re.search(r'页面(显示|包含|出现|应存在)|显示.{0,16}内容|正文包含', description):
                    generated_assert_type = 'pageContains'
                else:
                    generated_assert_type = 'textContains'
            if needs_element and element is None:
                description = f'[需人工绑定] {description}'
                needs_binding_total += 1
            step_rows.append(TestCaseStep(
                test_case=ui_case,
                step_number=len(step_rows) + 1,
                action_type=action,
                element=element,
                input_value=input_value,
                assert_type=generated_assert_type if action == 'assert' else '',
                assert_value=(parsed.get('expected') or '') if action == 'assert' else '',
                key_value='Enter' if action == 'keyPress' else '',
                description=description,
            ))
        if step_rows:
            TestCaseStep.objects.bulk_create(step_rows)
        ui_case_ids.append(ui_case.id)
        case_map[str(case.id)] = {
            'status': 'generated', 'ui_case_id': ui_case.id,
            'title': (case.title or f'核心用例-{case.id}')[:200],
            'steps': len(step_rows), 'needs_binding': sum(
                1 for r in step_rows if r.description.startswith('[需人工绑定]')),
        }
        generated += 1

    artifacts['ui_case_ids'] = ui_case_ids
    artifacts['case_map'] = case_map
    artifacts['needs_manual_binding'] = needs_binding_total
    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])
    _transition(flow, AutomationFlowRun.STATUS_GENERATING_API, stage='generating_api', progress=30)
    _log(flow, f'UI 脚本生成完成：{generated} 条用例，{needs_binding_total} 个步骤需人工绑定元素')


def _stage_generating_api(flow):
    """Stage C：核心用例 → 匹配 ApiRequest + 去重组装临时套件（B3，方案 v3 3.5）。"""
    _check_cancelled(flow)
    artifacts = flow.artifacts or {}
    if artifacts.get('api_suite_id'):
        _log(flow, '接口套件已存在，幂等跳过')
        _transition(flow, AutomationFlowRun.STATUS_EXECUTING, stage='executing', progress=45)
        return

    case_map = artifacts.get('case_map') or {}
    api_cases = [c for c in _get_cases(flow, 'api')
                 if (case_map.get(str(c.id)) or {}).get('status') != 'skipped']
    if api_cases:
        generate_api_scripts(flow, api_cases)
    else:
        _log(flow, '接口分组为空或已跳过，跳过接口组装')

    _transition(flow, AutomationFlowRun.STATUS_EXECUTING, stage='executing', progress=45)


def generate_api_scripts(flow, cases):
    """核心用例 → 匹配 ApiRequest + 去重组装临时套件（B3 核心实现，方案 v3 3.5 Stage C）。

    红线：
    - 不修改用户已有 ApiRequest，断言/提取器只写新建 TestSuiteRequest 覆盖层
    - 匹配不到 → case_map 标 unmatched，不凭空造 URL/method

    Returns: bool 是否产出了接口套件
    """
    from apps.api_testing.models import TestSuite as ApiTestSuite, TestSuiteRequest

    artifacts = flow.artifacts or {}
    case_map = artifacts.get('case_map') or {}

    # 1. 逐用例保守匹配（宁缺勿错）
    per_case_requests = {}
    unmatched = 0
    for case in cases:
        _check_cancelled(flow)
        case_text = ' '.join(filter(None, [case.title, case.steps, case.expected_result]))
        hits = match_api_requests_by_description(flow.project, case_text)
        if not hits:
            case_map[str(case.id)] = {
                'status': 'unmatched',
                'api_request_ids': [],
                'reason': '资产池无足够置信匹配的接口请求',
            }
            unmatched += 1
            continue
        per_case_requests[case.id] = [req for req, _score in hits]
        case_map[str(case.id)] = {
            'status': 'generated',
            'api_request_ids': [req.id for req in per_case_requests[case.id]],
        }

    if not per_case_requests:
        artifacts['case_map'] = case_map
        artifacts['api_matched'] = 0
        artifacts['api_unmatched'] = unmatched
        flow.artifacts = artifacts
        flow.save(update_fields=['artifacts'])
        _log(flow, f'接口组装完成：0 条用例匹配（unmatched {unmatched} 条），未创建套件')
        return False

    # 2. 跨用例去重合并（P1-4：TestSuiteRequest unique_together ['test_suite','request']，
    #    多条用例命中同一 ApiRequest 时只建一条关联，来源记入 api_request_sources）
    merged = {}
    order = 0
    for case_id, reqs in per_case_requests.items():
        for req in reqs:
            entry = merged.get(req.id)
            if entry is None:
                entry = merged[req.id] = {'request': req, 'order': order, 'sources': []}
                order += 1
            entry['sources'].append(case_id)

    # 3. 建临时套件 + 覆盖层（断言/提取器深拷贝自资产；continue_on_failure=True
    #    保证首败不断、B4 能拿到全量失败清单）
    suite = ApiTestSuite.objects.create(
        project=flow.project,
        name=f'编排-{str(flow.id)[:8]}-api',
        description=f'自动化编排生成（flow {flow.id}）',
        environment=flow.api_environment,
        continue_on_failure=True,
        created_by=flow.creator,
    )
    TestSuiteRequest.objects.bulk_create([
        TestSuiteRequest(
            test_suite=suite,
            request=info['request'],
            order=info['order'],
            assertions=copy.deepcopy(info['request'].assertions or []),
            extractors=copy.deepcopy(getattr(info['request'], 'extractors', []) or []),
            enabled=True,
        )
        for info in merged.values()
    ])

    artifacts['api_suite_id'] = suite.id
    artifacts['api_request_sources'] = {
        str(req_id): info['sources'] for req_id, info in merged.items()
    }
    artifacts['case_map'] = case_map
    artifacts['api_matched'] = len(per_case_requests)
    artifacts['api_unmatched'] = unmatched
    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])
    _log(flow, f'接口组装完成：{len(per_case_requests)} 条用例匹配，'
               f'{len(merged)} 个去重请求入套件（unmatched {unmatched} 条）')
    return True


def _stage_executing(flow):
    """Stage D：UI 子进程执行 + 接口引擎同步执行（B3；两类串行，solo worker）。"""
    _check_cancelled(flow)
    flow = _execute_ui_branch(flow)
    _execute_api_branch(flow)
    _transition(flow, AutomationFlowRun.STATUS_REPORTING_INITIAL, stage='reporting_initial', progress=80)


def _execute_ui_branch(flow):
    """Stage D-UI：UI 套件子进程批量执行（不走视图线程 join，方案 v3）。"""
    _check_cancelled(flow)
    artifacts = flow.artifacts or {}
    if artifacts.get('ui_execution_id'):
        _log(flow, 'UI 执行记录已存在，幂等跳过')
        return flow

    ui_case_ids = artifacts.get('ui_case_ids') or []
    if not ui_case_ids:
        _log(flow, '无可执行的 UI 用例，跳过 UI 执行阶段')
        return flow

    # B5：冻结值防漂移 —— 执行器实时读 project.ui_base_url，这里先比对触发时冻结的
    # 值；项目配置被改过就立即失败，绝不能静默跑在另一个地址上
    from apps.projects.models import Project
    current_url = Project.objects.filter(
        id=flow.project_id).values_list('ui_base_url', flat=True).first()
    if (current_url or '') != (flow.ui_base_url or ''):
        raise RuntimeError(
            f'项目 UI 基础地址已变更（触发时冻结值 {flow.ui_base_url or "空"} ≠ '
            f'当前值 {current_url or "空"}），请确认项目配置后重新发起编排')

    from apps.ui_automation.models import TestSuite, TestSuiteTestCase

    # 组临时套件（幂等：重跑前 clean_own_artifacts 已删旧套件）
    suite_name = f'编排-{str(flow.id)[:8]}'
    suite = TestSuite.objects.filter(project=flow.project, name=suite_name).first()
    if not suite:
        suite = TestSuite.objects.create(project=flow.project, name=suite_name)
    # 重建关联（幂等）
    TestSuiteTestCase.objects.filter(test_suite=suite).delete()
    rows = [TestSuiteTestCase(test_suite=suite, test_case_id=cid, order=i)
            for i, cid in enumerate(ui_case_ids)]
    TestSuiteTestCase.objects.bulk_create(rows)

    artifacts['ui_suite_id'] = suite.id
    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])

    _log(flow, f'启动 UI 套件子进程执行（{len(ui_case_ids)} 条用例，目标 {flow.ui_base_url}）')

    # 子进程入口：本文件同目录 executors/ui_runner.py
    runner_cmd = [str(VENV_PYTHON), '-m', 'apps.automation_flow.executors.ui_runner',
                  '--flow-id', str(flow.id), '--suite-id', str(suite.id)]
    run_dir = ensure_run_dir(MODULE, str(flow.id))
    arts = flow.artifacts or {}
    arts['runner_run_id'] = str(flow.id)
    flow.artifacts = arts
    flow.save(update_fields=['artifacts'])

    # 子进程事件 → WS 实时推送（逐用例进度 + 日志，前端编排详情页实时可见）
    def _on_ui_event(evt):
        etype = evt.get('type')
        if etype == 'progress':
            push_progress(MODULE, str(flow.id), evt.get('percent', 0),
                          stage=evt.get('stage', ''), detail=evt.get('detail', ''))
        elif etype == 'log':
            _log(flow, evt.get('message', ''), level=evt.get('level', 'info'))

    runner = LongRunningTaskRunner(
        runner_cmd, run_dir, cwd=str(BASE_DIR), timeout=3600, idle_timeout=600,
        on_event=_on_ui_event)
    runner.start()
    runner.wait()

    if runner.status == 'cancelled':
        raise FlowCancelled()
    if runner.status != 'success':
        raise RuntimeError(f'UI 子进程执行失败: {runner.error or runner.status}')

    # 子进程把 execution_id 写进 JSONL done 事件或直接查最新执行记录
    from apps.ui_automation.models import TestExecution
    execution = TestExecution.objects.filter(test_suite=suite).order_by('-id').first()
    artifacts = flow.artifacts or {}
    if execution:
        artifacts['ui_execution_id'] = execution.id
        stats = {
            'total': execution.total_cases,
            'passed': execution.passed_cases,
            'failed': execution.failed_cases,
            'status': execution.status,
        }
        artifacts['ui_execution_stats'] = stats
        flow.artifacts = artifacts
        flow.save(update_fields=['artifacts'])
        _log(flow, f'UI 执行完成：{execution.status}，通过 {execution.passed_cases} / 失败 {execution.failed_cases}')
    else:
        _log(flow, '未找到 UI 执行记录（子进程可能未产出）', level='warning')

    return flow


def _execute_api_branch(flow):
    """Stage D-接口：同步执行编排临时套件 + Allure 补调（B3，方案 v3 Stage D）。

    已知限制（按 v3 直接调用设计）：引擎同步执行期间无心跳刷新，取消仅在阶段边界生效，
    引擎内部不可中断；套件 continue_on_failure=True 保证全量结果供 B4 建缺陷。
    """
    artifacts = flow.artifacts or {}
    if artifacts.get('api_execution_id'):
        _log(flow, '接口执行记录已存在，幂等跳过')
        return flow

    suite_id = artifacts.get('api_suite_id')
    if not suite_id:
        return flow  # 无接口产物（空分组/全部 unmatched），如实跳过

    from apps.api_testing.models import TestSuite as ApiTestSuite
    from apps.api_testing.execution_engine import ApiExecutionEngine
    from apps.api_testing.allure_builder import build_allure_report

    suite = ApiTestSuite.objects.filter(id=suite_id, name__startswith='编排-').first()
    if not suite:
        _log(flow, '接口套件不存在（可能已被清理），跳过接口执行', level='warning')
        return flow

    env = flow.api_environment or suite.environment
    if not env:
        _log(flow, '接口环境缺失，跳过接口执行', level='warning')
        return flow

    _log(flow, f'启动接口套件同步执行（{suite.testsuiterequest_set.count()} 个请求，环境 {env.name}）')
    result = ApiExecutionEngine().execute_test_suite(
        test_suite=suite,
        executed_by=flow.creator,
        environment=env,
    )
    execution = result['execution']

    artifacts = flow.artifacts or {}
    artifacts['api_execution_id'] = execution.id
    artifacts['api_execution_stats'] = {
        'total': execution.total_requests,
        'passed': execution.passed_requests,
        'failed': execution.failed_requests,
        'status': execution.status,
    }

    # Allure 补调（API 侧不补调则无报告，v3 风险表）；失败不阻断主流程
    try:
        artifacts['api_allure_report'] = build_allure_report(execution)
    except Exception as exc:
        logger.warning('flow %s 接口 Allure 报告生成失败: %s', flow.id.hex[:8], exc)
        _log(flow, f'接口 Allure 报告生成失败（不阻断）: {exc}', level='warning')

    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])
    _log(flow, f'接口执行完成：{execution.status}，'
               f'通过 {execution.passed_requests} / 失败 {execution.failed_requests}')
    return flow


def _stage_reporting_initial(flow):
    """Stage E：初版报告（B1 版：统计 + case_map 汇总；缺陷自动建账为 B4）。"""
    _check_cancelled(flow)
    artifacts = flow.artifacts or {}

    executions = []
    ui_exec_id = artifacts.get('ui_execution_id')
    if ui_exec_id:
        from apps.ui_automation.models import TestExecution as UiExecution
        ui_exec = UiExecution.objects.filter(id=ui_exec_id).first()
        if ui_exec:
            executions.append({
                'source': 'ui',  # v3 P2-13：区分两个同名 TestExecution
                'id': ui_exec.id,
                'status': ui_exec.status,
                'passed': ui_exec.passed_cases,
                'failed': ui_exec.failed_cases,
                'total': ui_exec.total_cases,
                'flaky': _ui_flaky_count(flow),
                'failure_breakdown': _ui_failure_breakdown(flow),
                'suite_id': artifacts.get('ui_suite_id'),
            })

    api_exec_id = artifacts.get('api_execution_id')
    if api_exec_id:
        from apps.api_testing.models import TestExecution as ApiExecution
        api_exec = ApiExecution.objects.filter(id=api_exec_id).first()
        if api_exec:
            executions.append({
                'source': 'api',
                'id': api_exec.id,
                'status': api_exec.status,
                'passed': api_exec.passed_requests,
                'failed': api_exec.failed_requests,
                'total': api_exec.total_requests,
                'suite_id': artifacts.get('api_suite_id'),
                'count_unit': 'request',  # 口径：API 侧为请求级（UI 侧为用例级）
                'allure': artifacts.get('api_allure_report', ''),
            })

    case_map = artifacts.get('case_map') or {}
    summary = {
        'generated': sum(1 for v in case_map.values() if v.get('status') == 'generated'),
        'skipped': sum(1 for v in case_map.values() if v.get('status') == 'skipped'),
        'unmatched': sum(1 for v in case_map.values() if v.get('status') == 'unmatched'),
        'needs_manual_binding': artifacts.get('needs_manual_binding', 0),
        'api_matched': artifacts.get('api_matched', 0),
        'api_unmatched': artifacts.get('api_unmatched', 0),
        'executions': executions,
        'failure_breakdown': _merge_failure_breakdown(executions),
    }

    from .models import AutomationReport
    AutomationReport.objects.update_or_create(
        flow=flow, version=1,
        defaults={
            'summary': summary,
            'content': {
                'case_map': case_map,
                'ui_base_url': flow.ui_base_url,
                'api_environment': flow.api_environment_id,
                'source_run': flow.source_run_id,
                'executions': executions,
            },
            'generated_by': flow.creator,
        },
    )
    (artifacts.setdefault('report_ids', [])).append('v1')
    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])
    _log(flow, '初版报告已生成（version=1）')


def _design_method_coverage(flow):
    """设计方法覆盖统计：按 case_map 源用例的 tags 前缀 ``design:`` 聚合。

    2026-12-16 配套提示词改造（tester.md 第 9 列「设计方法」→ 落库 tags）。
    返回 {'total': N, 'methods': {方法名: 条数}, 'unlabeled': 未标注条数}；
    无用例时返回 {}。
    """
    from apps.testcases.models import TestCase as CoreTestCase

    case_map = (flow.artifacts or {}).get('case_map') or {}
    case_ids = [int(k) for k in case_map.keys() if str(k).isdigit()]
    if not case_ids:
        return {}
    methods = {}
    unlabeled = 0
    for tags in CoreTestCase.objects.filter(id__in=case_ids).values_list('tags', flat=True):
        labels = {str(t)[7:].strip() for t in (tags or [])
                  if str(t).startswith('design:') and str(t)[7:].strip()}
        if labels:
            for m in labels:
                methods[m] = methods.get(m, 0) + 1
        else:
            unlabeled += 1
    return {'total': len(case_ids), 'methods': methods, 'unlabeled': unlabeled}


def generate_final_report(flow, user, comment=''):
    """B4：终版报告 v2 = v1 基础 + 缺陷确认统计 + 实时执行复核（幂等覆盖）。"""
    from apps.defects.models import Defect

    if flow.status != AutomationFlowRun.STATUS_AWAITING_CONFIRMATION:
        raise ValueError('仅待确认状态可生成终版报告')

    from .models import AutomationReport
    v1 = AutomationReport.objects.filter(flow=flow, version=1).first()
    artifacts = flow.artifacts or {}
    defect_ids = artifacts.get('defect_ids') or []
    defect_map = artifacts.get('defect_map') or {}

    # 未决（pending）缺陷视为放弃：删除；已确认（open）保留
    pending_qs = Defect.objects.filter(id__in=defect_ids, status='pending',
                                       is_auto_generated=True)
    pending_qs.delete()
    confirmed = Defect.objects.filter(id__in=defect_ids, status='open',
                                      is_auto_generated=True).order_by('id')
    confirmed_rows = [{
        'id': d.id,
        'title': d.title,
        'severity': d.severity,
        'status': d.status,
        'source_case_id': (defect_map.get(str(d.id)) or {}).get('source_case_id'),
        'name': (defect_map.get(str(d.id)) or {}).get('name'),
    } for d in confirmed]

    summary = dict((v1.summary or {}) if v1 else {})
    summary['final'] = True
    summary['defect_stats'] = {
        'auto_total': len(defect_ids),
        'confirmed': len(confirmed_rows),
        'dismissed': len(defect_ids) - len(confirmed_rows),
        'undecided': 0,  # 终版时刻不应再有未决项
    }
    executions = _collect_execution_summaries(flow)
    summary['executions'] = executions
    summary['failure_breakdown'] = _merge_failure_breakdown(executions)
    summary['design_method_coverage'] = _design_method_coverage(flow)
    summary['inferred_manual_skipped'] = artifacts.get('inferred_manual_skipped', 0)

    AutomationReport.objects.update_or_create(
        flow=flow, version=2,
        defaults={
            'summary': summary,
            'content': {
                'base': 'final',
                'v1_content': (v1.content or {}) if v1 else {},
                'generated_at': timezone.now().isoformat(),
                'executions': executions,
                'defects': confirmed_rows,
                'defect_stats': summary['defect_stats'],
                'confirm_comment': comment or '',
                'confirmed_by': user.username,
                'case_map': artifacts.get('case_map') or {},
            },
            'generated_by': user,
        },
    )
    (artifacts.setdefault('report_ids', [])).append('v2')
    flow.artifacts = artifacts
    flow.save(update_fields=['artifacts'])
    flow.status = AutomationFlowRun.STATUS_COMPLETED
    flow.completed_at = timezone.now()
    flow.save(update_fields=['status', 'completed_at'])
    _log(flow, f'终版报告已生成（{user.username} 确认：有效缺陷 {len(confirmed_rows)} / '
               f'放弃 {len(defect_ids) - len(confirmed_rows)}'
               + (f'，备注: {comment[:100]}' if comment else '') + '）')
    return flow


def confirm_defects(flow, user, defect_ids=None, comment=''):
    """B4：缺陷确认。勾选 → open+confirmed_by/at+DefectComment；未勾选 → 删除；流程留在待确认。"""
    from apps.defects.models import Defect, DefectComment

    if flow.status != AutomationFlowRun.STATUS_AWAITING_CONFIRMATION:
        raise ValueError('仅待确认状态可操作缺陷')
    artifacts = flow.artifacts or {}
    auto_ids = artifacts.get('defect_ids') or []
    if not auto_ids:
        raise ValueError('本编排没有待确认缺陷')
    defect_ids = [int(i) for i in (defect_ids or [])]
    unknown = [i for i in defect_ids if i not in auto_ids]
    if unknown:
        raise ValueError(f'缺陷不属于本编排: {unknown}')

    defects = list(Defect.objects.filter(id__in=auto_ids, is_auto_generated=True))
    confirmed_ids, dismissed_ids = [], []
    with transaction.atomic():
        for d in defects:
            if d.id in defect_ids:
                d.status = 'open'
                d.confirmed_by = user
                d.confirmed_at = timezone.now()
                d.save(update_fields=['status', 'confirmed_by', 'confirmed_at'])
                if comment:
                    DefectComment.objects.create(defect=d, author=user, content=comment)
                confirmed_ids.append(d.id)
            else:
                d.delete()
                dismissed_ids.append(d.id)
    _log(flow, f'缺陷确认：有效 {len(confirmed_ids)} {confirmed_ids}，'
               f'放弃 {len(dismissed_ids)} {dismissed_ids}')
    return {'confirmed': len(confirmed_ids), 'defect_ids': confirmed_ids,
            'dismissed_ids': dismissed_ids, 'comment': comment}


def list_flow_defects(flow):
    """B4：待确认缺陷清单（供详情页确认面板）。"""
    from apps.defects.models import Defect
    artifacts = flow.artifacts or {}
    auto_ids = artifacts.get('defect_ids') or []
    defect_map = artifacts.get('defect_map') or {}
    rows = []
    for d in Defect.objects.filter(id__in=auto_ids, is_auto_generated=True).order_by('id'):
        meta = defect_map.get(str(d.id)) or {}
        rows.append({
            'id': d.id,
            'title': d.title,
            'status': d.status,
            'severity': d.severity,
            'kind': meta.get('kind', ''),
            'source_case_id': meta.get('source_case_id'),
            'name': meta.get('name'),
            'message': meta.get('message'),
            'environment': d.environment,
            'created_at': d.created_at.isoformat() if d.created_at else None,
        })
    return rows


def list_binding_items(flow):
    """人工绑定面板：待绑定 UI 步骤清单 + 项目元素候选（含推荐）。"""
    from apps.ui_automation.models import Element, TestCaseStep
    ui_case_ids = (flow.artifacts or {}).get('ui_case_ids') or []
    if not ui_case_ids:
        return {'items': [], 'elements': [], 'needs_manual_binding': 0}
    cm = (flow.artifacts or {}).get('case_map') or {}
    title_by_case = {}
    for info in cm.values():
        ucid = info.get('ui_case_id')
        if ucid:
            title_by_case[ucid] = info.get('title') or ''
    items = []
    steps = (TestCaseStep.objects
             .filter(test_case_id__in=ui_case_ids,
                     description__startswith='[需人工绑定] ')
             .select_related('test_case').order_by('test_case_id', 'step_number'))
    for s in steps:
        raw = (s.description or '').replace('[需人工绑定] ', '', 1)
        suggestion, confidence = match_element_by_description(flow.project, raw)
        items.append({
            'step_id': s.id,
            'case_id': s.test_case_id,
            'case_title': title_by_case.get(s.test_case_id) or s.test_case.name,
            'step_number': s.step_number,
            'description': raw,
            'action_type': s.action_type,
            'suggested_element_id': suggestion.id if suggestion else None,
            'confidence': round(confidence, 2),
        })
    elements = [{
        'id': e.id, 'name': e.name, 'page': e.page or '',
        'element_type': e.element_type,
        'locator': (f'{e.locator_strategy.name}:{e.locator_value}'
                    if e.locator_strategy_id else (e.locator_value or '')),
    } for e in Element.objects.filter(project=flow.project).order_by('page', 'name')]
    return {
        'items': items,
        'elements': elements,
        'needs_manual_binding': (flow.artifacts or {}).get('needs_manual_binding', 0),
    }


def bind_manual_elements(flow, bindings):
    """人工绑定：批量把元素绑到编排生成的 UI 步骤，清除 [需人工绑定] 标记。

    bindings: [{'step_id': int, 'element_id': int}, ...]
    返回 {'bound', 'errors', 'needs_manual_binding'}；同步刷新 artifacts 计数。
    """
    from apps.ui_automation.models import Element, TestCaseStep
    if not isinstance(bindings, list) or not bindings:
        raise ValueError('bindings 不能为空')
    ui_case_ids = set((flow.artifacts or {}).get('ui_case_ids') or [])
    if not ui_case_ids:
        raise ValueError('该编排没有 UI 产物，无需绑定')
    element_ids = [b.get('element_id') for b in bindings if b.get('element_id')]
    element_map = {e.id: e for e in
                   Element.objects.filter(id__in=element_ids, project=flow.project)}
    bound, errors = 0, []
    with transaction.atomic():
        for b in bindings:
            sid, eid = b.get('step_id'), b.get('element_id')
            step = (TestCaseStep.objects.select_related('test_case')
                    .filter(id=sid).first())
            if not step or step.test_case_id not in ui_case_ids:
                errors.append({'step_id': sid, 'detail': '步骤不存在或不属于该编排'})
                continue
            el = element_map.get(eid)
            if not el:
                errors.append({'step_id': sid, 'detail': '元素不存在或不属于该项目'})
                continue
            desc = step.description or ''
            if desc.startswith('[需人工绑定] '):
                desc = desc[len('[需人工绑定] '):]
            step.element = el
            step.description = desc
            step.save(update_fields=['element', 'description'])
            bound += 1
    if bound:
        arts = flow.artifacts or {}
        arts['needs_manual_binding'] = TestCaseStep.objects.filter(
            test_case_id__in=ui_case_ids,
            description__startswith='[需人工绑定] ').count()
        cm = arts.get('case_map') or {}
        for info in cm.values():
            ucid = info.get('ui_case_id')
            if ucid:
                info['needs_binding'] = TestCaseStep.objects.filter(
                    test_case_id=ucid,
                    description__startswith='[需人工绑定] ').count()
        flow.artifacts = arts
        flow.save(update_fields=['artifacts'])
        _log(flow, f'人工绑定完成：{bound} 个步骤已绑定元素，'
                   f'剩余待绑定 {arts.get("needs_manual_binding", 0)} 个')
    return {'bound': bound, 'errors': errors,
            'needs_manual_binding': (flow.artifacts or {}).get('needs_manual_binding', 0)}


def revert_self_heal_audit(flow, audit_id):
    """WP4：回滚一条自愈回写审计。

    create：删除登记的元素（仍存在时）并把步骤还原为「[需人工绑定] 原描述」；
    reuse：仅把步骤还原（元素保留，可能被其他步骤引用）。
    返回 {'detail', 'needs_manual_binding'}；同步刷新 artifacts 计数。
    """
    from apps.ui_automation.models import TestCaseStep

    audit = flow.self_heal_audits.filter(id=audit_id).first()
    if not audit:
        raise ValueError('审计记录不存在或不属于该编排')
    if audit.reverted:
        raise ValueError('该记录已回滚，不能重复回滚')

    step = audit.step
    if step is None:
        raise ValueError('原步骤已被删除，无法回滚')

    with transaction.atomic():
        step.element = None
        step.description = f'[需人工绑定] {audit.step_desc}'
        step.save(update_fields=['element', 'description'])
        if audit.action == 'create' and audit.element_id:
            # 元素是本次自愈新建的：无其他步骤引用才删除，引用则仅解绑保留
            still_used = TestCaseStep.objects.filter(
                element_id=audit.element_id).exclude(id=step.id).exists()
            if not still_used:
                element_to_delete = audit.element
                # 先断开 FK 落库：delete() 会把实例 pk 置 None，
                # 之后再 save(audit) 会被 Django 视作「未保存的关联对象」而拒绝
                audit.element = None
                audit.reverted = True
                audit.reverted_at = timezone.now()
                audit.save(update_fields=['element', 'reverted', 'reverted_at'])
                element_to_delete.delete()
                deleted = True
            else:
                audit.reverted = True
                audit.reverted_at = timezone.now()
                audit.save(update_fields=['reverted', 'reverted_at'])
                deleted = False
        else:
            audit.reverted = True
            audit.reverted_at = timezone.now()
            audit.save(update_fields=['reverted', 'reverted_at'])
            deleted = False

    # 刷新待绑定计数（与 bind_manual_elements 同口径）
    arts = flow.artifacts or {}
    ui_case_ids = arts.get('ui_case_ids') or []
    if ui_case_ids:
        arts['needs_manual_binding'] = TestCaseStep.objects.filter(
            test_case_id__in=ui_case_ids,
            description__startswith='[需人工绑定] ').count()
        cm = arts.get('case_map') or {}
        for info in cm.values():
            ucid = info.get('ui_case_id')
            if ucid:
                info['needs_binding'] = TestCaseStep.objects.filter(
                    test_case_id=ucid,
                    description__startswith='[需人工绑定] ').count()
        flow.artifacts = arts
        flow.save(update_fields=['artifacts'])
    _log(flow, f'自愈回滚：步骤 #{step.id}「{audit.step_desc[:50]}」已还原为待绑定'
               f'（{"元素已删除" if deleted else "元素保留"}）')
    return {'detail': '已回滚',
            'needs_manual_binding': arts.get('needs_manual_binding', 0)}
