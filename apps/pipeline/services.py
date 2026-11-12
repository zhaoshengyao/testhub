"""AI 测试流水线 - Phase 1 服务层

纯函数实现，便于单测。Celery task 调用本模块函数。
"""

import asyncio
import json
import logging
import re
import time
import uuid
from django.utils import timezone
from django.db import transaction

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# storage_state 加密持久化与免密重跑（P3-1 闭环）
# ──────────────────────────────────────────────
def _encrypt_storage_state(storage_state: dict) -> str:
    """将浏览器登录态（cookies/localStorage）加密为可持久化字符串。"""
    from apps.api_testing.crypto import VariableCrypto
    return VariableCrypto().encrypt(json.dumps(storage_state, ensure_ascii=False))


def _decrypt_storage_state(blob: str) -> dict:
    """解密还原 storage_state；失败返回 None（不阻断）。"""
    from apps.api_testing.crypto import VariableCrypto
    try:
        return json.loads(VariableCrypto().decrypt(blob))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f'storage_state 解密失败: {exc}')
        return None


def _decrypt_credentials(enc: str) -> dict:
    """解密还原接口扫描凭据 {account, password}；失败返回空 dict（不阻断）。"""
    from apps.api_testing.crypto import VariableCrypto
    try:
        return json.loads(VariableCrypto().decrypt(enc))
    except Exception as exc:  # noqa: BLE001
        logger.warning(f'api_scan 凭据解密失败: {exc}')
        return {}


def _load_reusable_storage_state(run, target_url: str = '') -> dict:
    """免密重跑：从同项目、同 target_url、最近一次已完成运行解密加载 storage_state。"""
    candidates = (run.__class__.objects
                  .filter(project=run.project, created_by=run.created_by, status='completed')
                  .exclude(id=run.id)
                  .order_by('-created_at'))
    for r in candidates:
        enc = (r.artifacts or {}).get('api_scan_storage_state_enc')
        if not enc:
            continue
        r_api_scan = (r.input_config or {}).get('api_scan') or {}
        r_target = r_api_scan.get('target_url') or (r.input_config or {}).get('target_url', '')
        if target_url and r_target and r_target != target_url:
            continue
        ss = _decrypt_storage_state(enc)
        if ss:
            return ss
    return None


# ──────────────────────────────────────────────
# 辅助函数
# ──────────────────────────────────────────────

def _resolve_writer_configs():
    """查找激活的 writer 模型配置 + writer 提示词配置。

    generate_test_cases_stream / generate_test_cases_from_page_content
    内部直接解引用 task.writer_prompt_config.content / task.writer_model_config，
    二者默认 null 且创建时不自动填充，必须手动注入。

    Returns: (writer_model_config, writer_prompt_config) 或抛 RuntimeError
    """
    from apps.requirement_analysis.models import AIModelConfig, PromptConfig

    writer_model = AIModelConfig.objects.filter(
        role='writer',
        is_active=True,
    ).order_by('id').first()

    writer_prompt = PromptConfig.get_active_config('writer')

    if not writer_model:
        raise RuntimeError(
            '流水线前置条件缺失：没有激活的 writer 模型配置。'
            '请在「配置中心 → AI用例生成配置 → 用例模型配置」中创建并激活一个 writer 角色。'
        )
    if not writer_prompt:
        raise RuntimeError(
            '流水线前置条件缺失：没有激活的 writer 提示词配置。'
            '请在「配置中心 → AI用例生成配置 → 提示词配置」中创建并激活一个 writer 类型。'
        )

    return writer_model, writer_prompt


def _run_generation(task, usage_holder=None):
    """同步触发异步生成，阻塞直到完成。

    按 task_type 分流：
    - 'text' → generate_test_cases_stream
    - 'ai_recognition' → AIService.access_and_analyze_page + generate_test_cases_from_page_content

    生成完成后手动持久化（模型方法只 return 文本，不落库）。
    usage_holder: 可选可变字典，用于累积本次 writer 模型生成的 token 用量。
    """
    from apps.requirement_analysis.services import AIService, BROWSER_EXPLORATION_TIME_BUDGET_SECONDS
    from apps.requirement_analysis.models import AIModelService

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        if task.task_type == 'ai_recognition' and task.target_url:
            # ai_recognition 模式：先访问页面，再从内容生成
            # wait_for 仅作兜底，防止浏览器代理无限阻塞 worker 线程。
            # 超时值 = 代理自停预算 + 60s 收尾余量：代理到点后经 should_stop 自行中止，
            # 余量保证其正常收尾、局部结果可用，而不是被硬取消成 failed。
            # 历史教训（2026-10-13）：原先 120s 硬顶把一次已自行恢复的探索判了死刑，
            # 且 with ThreadPoolExecutor 导致超时后代理仍继续跑数分钟。
            page_content = loop.run_until_complete(
                asyncio.wait_for(
                    AIService.access_and_analyze_page(
                        task.target_url,
                        task.ai_instruction or '',
                    ),
                    timeout=BROWSER_EXPLORATION_TIME_BUDGET_SECONDS + 60,
                )
            )
            full_content = loop.run_until_complete(
                AIModelService.generate_test_cases_from_page_content(
                    task,
                    page_content=page_content,
                    instruction=task.ai_instruction or '',
                    usage_holder=usage_holder,
                )
            )
        else:
            # text 模式：直接从 requirement_text 生成
            full_content = loop.run_until_complete(
                AIModelService.generate_test_cases_stream(
                    task, callback=None, usage_holder=usage_holder
                )
            )
    finally:
        loop.close()

    # 持久化（模型方法不做这步，必须手动补）
    task.final_test_cases = full_content
    task.generated_test_cases = full_content
    task.status = 'completed'
    task.progress = 100
    task.completed_at = timezone.now()
    task.save()

    return task


def _adopt_to_testcases_with_steps(task, project, user):
    """从生成任务的 final_test_cases 解析用例，写 TestCase + TestCaseStep。

    Returns: [testcase_id, ...]
    """
    from apps.testcases.models import TestCase, TestCaseStep
    from apps.requirement_analysis.case_parser import (
        parse_test_cases_content, map_priority, split_steps_text,
    )

    test_cases = parse_test_cases_content(task.final_test_cases)
    if not test_cases:
        logger.warning(f'任务 {task.task_id} 解析出 0 条用例，跳过采纳')
        return []

    testcase_ids = []
    for tc_data in test_cases:
        tc = TestCase.objects.create(
            project=project,
            author=user,
            title=tc_data.get('scenario', '测试用例'),
            description=tc_data.get('scenario', ''),
            preconditions=tc_data.get('precondition', ''),
            steps=tc_data.get('steps', ''),
            expected_result=tc_data.get('expected', ''),
            priority=map_priority(tc_data.get('priority', '中')),
            test_type='functional',
            status='draft',
        )
        # 写结构化步骤
        steps_text = tc_data.get('steps', '')
        if steps_text:
            parsed_steps = split_steps_text(steps_text)
            for step_data in parsed_steps:
                TestCaseStep.objects.create(
                    testcase=tc,
                    step_number=step_data['step_number'],
                    action=step_data['action'],
                    expected=step_data.get('expected', ''),
                )
        testcase_ids.append(tc.id)

    logger.info(f'任务 {task.task_id} 采纳 {len(testcase_ids)} 条用例（含步骤）')
    return testcase_ids


def _adopt_to_ui_cases(task, project, user):
    """[已弃用] 方案A：把生成任务 final_test_cases 轻量映射为 ui_automation.TestCase。

    第一批改造已移除盲映射调用（run_phase1 不再调用此函数）。
    第二批将基于浏览器探索产出的 page_snapshots 生成真实 UI 用例。
    保留此函数供 clear_pipeline_artifacts 清理旧产物时参考。

    Returns: [ui_testcase_id, ...]
    """
    from apps.ui_automation.models import (
        TestCase as UiTestCase,
        TestCaseStep as UiTestCaseStep,
    )
    from apps.requirement_analysis.case_parser import (
        parse_test_cases_content, map_priority, split_steps_text,
    )

    test_cases = parse_test_cases_content(task.final_test_cases)
    if not test_cases:
        logger.warning(f'任务 {task.task_id} 解析出 0 条用例，跳过 UI 映射')
        return []

    # critical -> high（UI 模型 PRIORITY_CHOICES 不含 critical）
    def _ui_priority(p):
        mapped = map_priority(p)
        return 'high' if mapped == 'critical' else mapped

    def _infer_action_type(text):
        t = (text or '').lower()
        if any(k in t for k in ['输入', '填写', '录入', '填入', '输入文本']):
            return 'fill'
        if any(k in t for k in ['验证', '校验', '检查', '断言', '确认', '期望', '应该', '是否']):
            return 'assert'
        if any(k in t for k in ['等待', '延时', 'wait']):
            return 'wait'
        if any(k in t for k in ['悬停', 'hover']):
            return 'hover'
        if any(k in t for k in ['滚动', 'scroll']):
            return 'scroll'
        if any(k in t for k in ['截图', 'screenshot']):
            return 'screenshot'
        if any(k in t for k in ['切换标签', '新窗口', 'switchtab', '切换页']):
            return 'switchTab'
        if any(k in t for k in ['按键', 'enter', 'esc', '回车', '键盘']):
            return 'keyPress'
        if any(k in t for k in ['获取文本', '读取文本', 'gettext', '得到文本']):
            return 'getText'
        if any(k in t for k in ['等待元素', 'waitfor']):
            return 'waitFor'
        if any(k in t for k in ['点击', '单击', '按下', 'click']):
            return 'click'
        return 'click'

    ui_ids = []
    for tc_data in test_cases:
        ui_tc = UiTestCase.objects.create(
            name=tc_data.get('scenario', 'UI 测试用例'),
            description=tc_data.get('scenario', ''),
            project=project,
            status='draft',
            priority=_ui_priority(tc_data.get('priority', '中')),
            created_by=user,
        )
        steps_text = tc_data.get('steps', '')
        if steps_text:
            parsed_steps = split_steps_text(steps_text)
            for step_data in parsed_steps:
                action_text = step_data.get('action', '')
                act_type = _infer_action_type(action_text)
                is_assert = act_type == 'assert'
                UiTestCaseStep.objects.create(
                    test_case=ui_tc,
                    step_number=step_data['step_number'],
                    action_type=act_type,
                    description=action_text,
                    input_value=step_data.get('expected', '') if act_type == 'fill' else '',
                    assert_type='textContains' if is_assert else '',
                    assert_value=step_data.get('expected', '') if is_assert else '',
                )
        ui_ids.append(ui_tc.id)

    logger.info(f'任务 {task.task_id} 映射 {len(ui_ids)} 条 UI 自动化用例（草稿）')
    return ui_ids


def _auto_review(testcase_ids, pipeline_run):
    """创建 TestCaseReview 并自动通过。

    注意：reviewers 是 M2M through ReviewAssignment，
    调用 review.reviewers.add(creator) 会自动创建 ReviewAssignment 行。
    所以只需 add → update 为 approved → 整体 approved。

    Returns: TestCaseReview instance
    """
    from apps.reviews.models import TestCaseReview, ReviewAssignment
    from apps.testcases.models import TestCase

    testcases = TestCase.objects.filter(id__in=testcase_ids)
    creator = pipeline_run.created_by
    project = pipeline_run.project

    review = TestCaseReview.objects.create(
        title=f'Pipeline 自动评审 - {pipeline_run.name}',
        status='pending',  # 先创建为 pending
        creator=creator,
    )
    # M2M 字段需用 .add()
    review.projects.add(project)
    review.testcases.add(*testcase_ids)
    # reviewers.add 会自动创建 ReviewAssignment（through model）
    review.reviewers.add(creator)

    # 将所有 ReviewAssignment 标记为 approved
    ReviewAssignment.objects.filter(review=review).update(
        status='approved',
        comment='Pipeline 自动通过',
        reviewed_at=timezone.now(),
    )

    # 整体 approved
    review.status = 'approved'
    review.completed_at = timezone.now()
    review.save()

    logger.info(f'Pipeline 自动评审 ID={review.id}，状态=approved')
    return review


# ──────────────────────────────────────────────
# Phase 1 主流程
# ──────────────────────────────────────────────

def _get_or_create_generation_task(run, cfg, writer_model, writer_prompt):
    """查找已有的生成任务（同项目 + 标题 + 创建人），避免重试时重复创建。

    若找到则直接复用（即使未完成，也由调用方决定是否重跑生成）。
    """
    from apps.requirement_analysis.models import TestCaseGenerationTask

    existing = (TestCaseGenerationTask.objects
                .filter(project=run.project, title=run.name, created_by=run.created_by)
                .order_by('-created_at').first())
    if existing is not None:
        logger.info(f'复用已有生成任务 {existing.task_id}')
        return existing
    return TestCaseGenerationTask.objects.create(
        task_id=f"PL-{uuid.uuid4().hex[:12]}",
        title=run.name,
        task_type=cfg.get('source', 'text'),
        requirement_text=cfg.get('requirement_text', ''),
        target_url=cfg.get('target_url', ''),
        ai_instruction=cfg.get('ai_instruction', ''),
        project=run.project,
        created_by=run.created_by,
        # 注入 writer 配置（否则 generate 方法内部解引用会崩）
        writer_model_config=writer_model,
        writer_prompt_config=writer_prompt,
    )


def append_stage_log(run, msg, level='info'):
    """向 PipelineRun.stage_logs 追加一条日志（仅改内存，由调用方后续的 run.save() 落库）。

    设计要点：
    - 不在此函数内 save()，避免与 services.run_phase1 各阶段既有的 run.save() 双写/覆盖；
      run_phase1 每个阶段切换点都已存在 run.save()，本函数只需改内存列表即可随其落库。
    - 上限 200 条，超出丢弃最早一条，防止日志无限膨胀。
    """
    logs = run.stage_logs or []
    if not isinstance(logs, list):
        logs = []
    from django.utils import timezone
    # 注意：timezone.now() 在 USE_TZ=True 时返回的是 UTC，直接 strftime 会让日志时间
    # 比北京时间偏 8 小时。这里用 localtime() 转成服务器本地时区(Asia/Shanghai)再格式化，
    # 与详情页 started_at/completed_at（DRF 发 UTC、前端 toLocaleString 转本地）显示一致。
    logs.append({
        'ts': timezone.localtime(timezone.now()).strftime('%H:%M:%S'),
        'level': level,
        'msg': str(msg),
    })
    if len(logs) > 200:
        logs = logs[-200:]
    run.stage_logs = logs


def clear_pipeline_artifacts(artifacts):
    """清空流水线上一轮产生的真实产物（DB 记录），按 artifacts 记录的 ID 精准删除。

    用于「已完成」运行重新运行（选项 C：显示且清空产物重跑）——
    删除上一轮写入的功能用例、UI 用例、自动评审、接口集合、需求生成任务，
    让流水线从零重新生成，避免新旧产物在库里叠加。

    设计要点（与铁律一致，绝不误删）：
    - 仅按 run.artifacts 里记录的 ID 删除，绝不使用 Model.objects.all() 之类的全量删除。
    - 每个删除独立容错：缺字段 / 记录已不存在 / 模型 import 失败均静默跳过，保证幂等。
    - 删除范围严格限定为本运行创造的产物：功能用例及其步骤、UI 用例及其步骤、
      自动评审（级联删 ReviewAssignment 与 testcases M2M 中间表）、
      接口集合（级联删 ApiRequest / RequestHistory / TestSuiteRequest 等）、需求生成任务。
    """
    from apps.testcases.models import TestCase, TestCaseStep
    from apps.ui_automation.models import TestCase as UiTestCase, TestCaseStep as UiTestCaseStep
    from apps.reviews.models import TestCaseReview
    from apps.requirement_analysis.models import TestCaseGenerationTask
    from apps.api_testing.models import ApiCollection

    a = artifacts or {}

    # 1) 功能用例 + 步骤
    tc_ids = [i for i in (a.get('testcase_ids') or []) if i]
    if tc_ids:
        TestCaseStep.objects.filter(testcase_id__in=tc_ids).delete()
        TestCase.objects.filter(id__in=tc_ids).delete()

    # 2) UI 自动化用例 + 步骤
    ui_ids = [i for i in (a.get('ui_case_ids') or []) if i]
    if ui_ids:
        UiTestCaseStep.objects.filter(test_case_id__in=ui_ids).delete()
        UiTestCase.objects.filter(id__in=ui_ids).delete()

    # 2.5) 流水线自动采集的 UI 元素（绑定在本轮生成的用例步骤上）
    # 在 UI 步骤删除之后再清元素，并仅删除已无步骤引用的孤儿元素，
    # 避免误删被其他（非本轮）用例复用的元素。
    elem_ids = [i for i in (a.get('ui_element_ids') or []) if i]
    if elem_ids:
        referenced = set(
            UiTestCaseStep.objects.filter(element_id__in=elem_ids)
            .values_list('element_id', flat=True)
        )
        orphan_ids = [eid for eid in elem_ids if eid not in referenced]
        if orphan_ids:
            from apps.ui_automation.models import Element
            Element.objects.filter(id__in=orphan_ids).delete()

    # 3) 自动评审（级联删 ReviewAssignment 与 testcases M2M 中间表）
    review_id = a.get('review_id')
    if review_id:
        TestCaseReview.objects.filter(id=review_id).delete()

    # 4) 接口集合（级联删 ApiRequest / RequestHistory / TestSuiteRequest 等）
    collection_id = a.get('api_collection_id')
    if collection_id:
        ApiCollection.objects.filter(id=collection_id).delete()

    # 5) 需求生成任务（删除后 run_phase1 会重建，确保重新生成而非复用旧结果）
    task_id = a.get('requirement_task_id')
    if task_id:
        TestCaseGenerationTask.objects.filter(task_id=task_id).delete()


def _assert_explore_yielded(run, strategy, request_count, page_snapshot_count,
                            site_reports=None, api_request_count=None):
    """探索产出校验：0 请求 + 0 快照 = 采集链路实际失败，必须 fail-hard。

    2026-10-15 事故：ai_explore 的 HAR 录制（BrowserProfile.record_har_path）
    在 browser_use 0.10.1 里是死代码，Agent 真实探索 13 分钟、踩到 25+ 接口，
    最终采集 0 请求、0 快照，流水线却一路走到 completed——"失败不降级"
    铁律只挡住了异常，没挡住空结果。

    api_request_count（2026-10-19）：**接口只认测试环境**。用户明确
    「原型站你去采集什么请求，接口肯定是要在测试环境去采集」——
    target_url（原型站）是页面站点，只出页面快照；domains 里的测试环境才是
    接口站点。因此当本次存在接口站点时，以**接口站点的请求数**为准，
    原型站没有接口不再算失败。

    放行规则：
    - （有接口站点时）api_request_count > 0：正常；
      （无接口站点时）request_count > 0：正常；
    - 接口为 0 但有页面快照（manual 遍历正常、站点本身无 XHR/Fetch 接口）：
      仅告警放行，UI 用例阶段仍有产出；
    - 两者皆 0：_fail_run + RuntimeError（调用方负责中断流水线）。
    """
    # 有接口站点时以接口站点为准，否则回退到总数（向后兼容）
    effective = request_count if api_request_count is None else api_request_count
    if effective > 0:
        return
    if page_snapshot_count > 0:
        logger.warning(
            '策略 %s 未采集到接口请求（接口站点 %s），但遍历到 %d 个页面快照'
            '（站点可能无 XHR/Fetch 接口，继续生成 UI 用例）',
            strategy, effective, page_snapshot_count,
        )
        return
    if strategy == 'swagger':
        msg = ('Swagger 规范解析出 0 个接口：规范为空、URL 不可达或格式不符。'
               '请检查 swagger_url 后重试。')
    else:
        msg = ('浏览器探索未采集到任何接口请求或页面快照'
               f'（策略 {strategy}）。可能原因：采集链路异常、登录态失效'
               '只采到登录页、或目标站点不可达。请检查目标站点与登录配置后重试。')
        # 多站点时给出逐站明细——否则「明明配了测试环境却 0 接口」无从下手
        if site_reports:
            def _one(r):
                # 角色要说清：接口站点没采到 = 真失败；页面站点没采到是预期的
                role = '接口站' if r.get('role') == 'api' else '页面站'
                s = (f'{r.get("url")}[{role}]: {r.get("request_count", 0)} 请求/'
                     f'{r.get("snapshot_count", 0)} 快照')
                # 预算也要写出来：接口站分到的秒数太少同样会"0 请求"，
                # 不写清楚就会被误判成站点没接口/登录失败。
                if r.get('budget'):
                    s += f'（预算 {r["budget"]}s）'
                if r.get('error'):
                    s += f'[失败 {r["error"][:60]}]'
                # 浏览器进程崩溃要单独点名：它和「站点没接口」是两回事，
                # 混在一起会把人引去查站点/登录（教训 #0）。
                if r.get('cdp_disconnected'):
                    s += '[浏览器崩溃: CDP 连接中断]'
                return s

            detail = '；'.join(_one(r) for r in site_reports)
            msg += f' 逐站明细：{detail}'
            # 接口站点一个请求都没有 → 大概率没登录进去，直接指向凭据/选择器
            if any(r.get('role') == 'api' and not r.get('request_count')
                   for r in site_reports):
                msg += ('。测试环境（接口站点）0 请求：请确认该站点的账号密码正确、'
                        '且能真正登录进去——登录失败时请查看上方服务端返回的原因。')
            if any(r.get('cdp_disconnected') for r in site_reports):
                msg += ('。其中至少一站的浏览器进程中途崩溃（CDP 连接中断），'
                        '本轮剩余步数不会再产出数据，建议直接重跑；'
                        '若反复发生请改用「手动指令探索（Playwright）」模式。')
    _fail_run(run, 'browser_exploring', msg)
    raise RuntimeError(msg)


def _fail_run(run, stage_key, msg):
    """统一失败收尾：标记 failed + 记录失败阶段 key（供前端步骤条定位错误步骤）。

    - stage_key 必须是 PipelineRun.STATUS_CHOICES 中的阶段 key（如 'browser_exploring'），
      前端 PipelineDetail 的 stepStatusOf 依据 artifacts.failed_stage 定位错误步骤。
    - 失败不降级（用户铁律）：调用方随后应 raise RuntimeError 中断流水线。
    """
    run.status = 'failed'
    run.current_stage = f'{_STAGE_LABELS.get(stage_key, stage_key)}失败'
    run.error_message = msg[:2000]
    run.completed_at = timezone.now()
    arts = run.artifacts or {}
    arts['failed_stage'] = stage_key
    run.artifacts = arts
    append_stage_log(run, msg, 'error')
    run.save()


# 阶段 key → 中文标签（_fail_run 用）
_STAGE_LABELS = {
    'analyzing': '需求分析',
    'writing_cases': '写入用例',
    'browser_exploring': '浏览器探索',
    'generating_ui_cases': 'UI用例生成',
    'api_analyzing': '接口分析',
    'reviewing': '评审',
}


# ──────────────────────────────────────────────
# 第二批：基于浏览器探索页面快照生成 UI 自动化用例
# ──────────────────────────────────────────────

_UI_CASE_SYSTEM_PROMPT = (
    "你是一名资深 UI 自动化测试工程师。下面是被浏览器真实探索采集到的"
    "【单一】后台管理系统（SPA）页面快照，包含页面 URL、标题、可交互元素"
    "（按钮及其文本、输入框及其 placeholder、链接），以及【对话框表单】区块"
    "（点击『新增/新建/创建』按钮后弹窗里才出现的表单字段）。\n\n"
    "请【仅为这一个页面】生成 3~5 条可直接落地的 UI 自动化测试用例，"
    "必须覆盖该页面的核心业务操作：新增、查询、查看、编辑、删除。\n\n"
    "★★★ 最高优先级铁律：每条用例必须是一个【完整、可执行的业务事务】，"
    "禁止停留在『点开弹窗→断言弹窗可见』这种无业务价值的浅用例。★★★\n\n"
    "各类用例的标准写法（步骤必须连贯成完整流）：\n"
    "1) 新增类（最重要，必须有完整填表）：\n"
    "   click 新增按钮 → waitFor 等待弹窗 → "
    "fill 对话框里【每一个必填字段】到合理测试数据(引用对话框字段的 element_ref) → "
    "click 保存/提交按钮 → waitFor 等待 → "
    "assert 成功提示（assert_type=textContains, assert_value='成功' 或 '新增成功'）"
    "或断言列表出现刚新增的数据。\n"
    "   ❌ 错误示例：click 新增 → wait → assert 弹窗可见（到此为止，没填表没提交）。\n"
    "   ✅ 正确示例：click 新增 → wait → fill 项目编号 → fill 项目名称 → click 保存 → wait → assert '成功'。\n"
    "2) 查询类：fill 查询输入框（用 placeholder 定位）→ click 查询/筛选 → waitFor → "
    "assert 结果区变化（textContains 查询条件）。\n"
    "3) 查看类：click 列表第一行【查看】(引用重复按钮说明里的编号) → waitFor → "
    "assert 详情/弹窗可见，并尽量 assert 详情中含某已知文本。\n"
    "4) 编辑类：click 列表第一行【编辑】→ waitFor 弹窗 → fill 修改某字段 → click 保存 → waitFor → assert 成功。\n"
    "5) 删除类：click 列表第一行【删除】→ 若出现确认弹窗则 click 确认 → waitFor → "
    "assert 成功提示或列表该项消失。\n\n"
    "步骤 action_type 仅取枚举：click / fill / getText / waitFor / hover / scroll / "
    "screenshot / assert / wait / switchTab / keyPress。\n"
    "   - fill 必须带 input_value（合理中文测试数据，如『自动化测试项目』『测试』）。\n"
    "   - assert 必须带 assert_type(textContains/textEquals/isVisible/exists/urlContains/urlEquals 之一)"
    " 与 assert_value。\n"
    "   - 涉及具体元素的步骤（click / fill / hover / getText / keyPress）【必须】带 'element_ref'（整数），"
    "值为上方【可交互元素】里该元素的 [编号]；【对话框表单】里的字段也要用其编号引用。"
    "系统据此自动绑定真实 DOM 定位器，缺少 element_ref 的步骤将无法执行。\n"
    "   - assert / waitFor / wait / screenshot / scroll / switchTab 不对准具体元素，请勿填 element_ref。\n"
    "   - 若某用例确实无需填表（如纯查看），也要保证 click 引用了真实存在的按钮编号。\n\n"
    "只输出严格 JSON 数组，不要 markdown 代码块，不要任何解释文字。\n"
    "每条用例格式：\n"
    '{"name":"用例名称","priority":"high|medium|low","description":"用例描述",'
    '"steps":[{"action_type":"click","element_ref":1,"description":"点击【新增项目】按钮"},'
    '{"action_type":"waitFor","description":"等待新增弹窗出现"},'
    '{"action_type":"fill","element_ref":12,"description":"填写项目编号","input_value":"AUTO001"},'
    '{"action_type":"fill","element_ref":13,"description":"填写项目名称","input_value":"自动化测试项目"},'
    '{"action_type":"click","element_ref":14,"description":"点击保存"},'
    '{"action_type":"waitFor","description":"等待提交完成"},'
    '{"action_type":"assert","description":"断言新增成功","assert_type":"textContains","assert_value":"成功"}]}'
)


def _iter_numbered_elements(snap):
    """生成 (seq, element) 序列：先整页元素，后各对话框表单元素（连续编号）。

    供 prompt 展示与 element_ref 解析【共用】，保证编号完全一致：
    LLM 在步骤里返回的 element_ref 即此 seq，生成阶段据此定位真实元素。
    """
    seq = 0
    for e in (snap.get('elements') or []):
        seq += 1
        yield seq, e
    for dlg in (snap.get('dialogs') or []):
        for e in (dlg.get('elements') or []):
            seq += 1
            yield seq, e


def _build_ui_prompt_for_page(snap, max_elements=160):
    """把【单个】页面快照拼成给 LLM 的结构化文本。

    关键改进（解决"用例少且不可用"）：
    1. 用 _iter_numbered_elements 给【整页元素 + 对话框表单元素】连续编号，
       对话框里的输入框/保存按钮因此可被 element_ref 精确引用 —— 这是生成
       "打开弹窗→填表→提交→校验"完整 CRUD 流的前提（表单字段此前从未被采集）。
    2. 去噪：列表页每行重复的『查看/编辑/删除』折叠为单条并注明"对每行重复"，
       避免 69 个按钮淹没模型；只突出工具栏按钮 + 查询框 + 对话框表单字段。
    """
    from collections import Counter

    url = snap.get('url', '') or ''
    title = snap.get('title', '') or '(无标题)'
    lines = ['页面：', f'  URL: {url}', f'  标题: {title}']

    numbered = list(_iter_numbered_elements(snap))
    if not numbered:
        lines.append('  可交互元素：(无)')
        return '\n'.join(lines)

    # 按钮文本频次（用于去重展示）
    button_texts = [e.get('text', '') for (_, e) in numbered
                    if e.get('tag') == 'button' and e.get('text')]
    freq = Counter(button_texts)
    rendered_button_texts = set()
    dup_notes = []

    # 对话框字段的编号区间（用于在合适位置插入区块标题）
    page_count = len(snap.get('elements') or [])
    dialog_ranges = []
    cur = page_count
    for dlg in (snap.get('dialogs') or []):
        n = len(dlg.get('elements') or [])
        if n:
            dialog_ranges.append({'start': cur + 1, 'end': cur + n, 'name': dlg.get('name', '')})
            cur += n
    printed_dialogs = set()

    lines.append('  可交互元素（用 [编号] 引用，生成步骤时填 element_ref=该编号）：')
    for seq, e in numbered:
        # 进入对话框区块时打印标题
        for d in dialog_ranges:
            if d['start'] <= seq <= d['end'] and d['start'] not in printed_dialogs:
                printed_dialogs.add(d['start'])
                lines.append(
                    f'  【对话框表单】点击『{d["name"]}』按钮后弹窗中出现的字段'
                    f'（新增/编辑用例必须 fill 这些字段并点击保存/提交，'
                    f'禁止止于"断言弹窗可见"）：'
                )
        tag = e.get('tag')
        loc = e.get('locator') or {}
        loc_desc = f' | 定位器: {loc.get("strategy")}={loc.get("value")}' if loc.get('value') else ''
        if tag == 'button':
            t = e.get('text', '')
            if t in rendered_button_texts:
                continue
            rendered_button_texts.add(t)
            lines.append(f'    - [{seq}] 按钮：{t}{loc_desc}')
            if freq.get(t, 0) > 1:
                dup_notes.append((t, seq, freq[t]))
        elif tag == 'input':
            bits = []
            if e.get('placeholder'):
                bits.append(f'placeholder={e["placeholder"]}')
            if e.get('name'):
                bits.append(f'name={e["name"]}')
            if e.get('type'):
                bits.append(f'type={e["type"]}')
            lines.append(f'    - [{seq}] 输入框：{e.get("placeholder", "")} ({" ".join(bits)}){loc_desc}')
        elif tag == 'link':
            lines.append(f'    - [{seq}] 链接：{e.get("text", "")} -> {e.get("href", "")}{loc_desc}')
        else:
            lines.append(f'    - [{seq}] {tag}：{e.get("text", "")}{loc_desc}')

    # 重复按钮汇总说明
    for t, seq, count in dup_notes:
        lines.append(
            f'    （注：按钮『{t}』在列表中出现 {count} 次，每行一个、操作逻辑相同；'
            f'引用 [{seq}] 即代表"列表任意行的{t}"）'
        )

    if len(numbered) > max_elements:
        lines.append(f'    ...（另有 {len(numbered) - max_elements} 个元素未列出）')
    return '\n'.join(lines)


def _parse_ui_cases_json(content):
    """从模型输出中稳健提取 JSON 数组。

    兼容：```json 代码块包裹、数组前/后附带说明文字、整体为对象且含列表字段
    （如 {"cases": [...]}）。任一可解析出 list 即返回，否则返回 []。
    """
    if not content:
        return []
    text = content.strip()
    m = re.search(r'```(?:json)?\s*(.*?)```', text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    # 优先：直接定位最外层数组 [ ... ]
    start = text.find('[')
    end = text.rfind(']')
    if start != -1 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            if isinstance(data, list):
                return data
        except Exception:
            pass
    # 兜底：整体是 JSON 对象，尝试取其列表类型字段（如 {"cases": [...]}）
    try:
        obj = json.loads(text)
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            for v in obj.values():
                if isinstance(v, list):
                    return v
    except Exception:
        pass
    return []


_VALID_UI_ACTIONS = {
    'click', 'fill', 'getText', 'waitFor', 'hover', 'scroll',
    'screenshot', 'assert', 'wait', 'switchTab', 'keyPress',
}

_ACTION_ALIASES = {
    '点击': 'click', '单击': 'click', '按下': 'click',
    '输入': 'fill', '填写': 'fill', '录入': 'fill', '填入': 'fill',
    '获取文本': 'getText', '读取文本': 'getText',
    '等待元素': 'waitFor',
    '悬停': 'hover',
    '滚动': 'scroll',
    '截图': 'screenshot',
    '验证': 'assert', '校验': 'assert', '检查': 'assert', '断言': 'assert',
    '等待': 'wait',
    '切换标签': 'switchTab', '切换页': 'switchTab',
    '按键': 'keyPress', '回车': 'keyPress',
}


def _ui_action_type(raw):
    if not raw:
        return 'click'
    r = str(raw).strip().lower()
    if r in _VALID_UI_ACTIONS:
        return r
    return _ACTION_ALIASES.get(raw.strip(), 'click')


def _ui_priority(raw):
    p = str(raw or '').strip().lower()
    if p in ('high', '高', 'critical', '严重', 'p0', 'p1'):
        return 'high'
    if p in ('low', '低', 'p3'):
        return 'low'
    return 'medium'


def _ensure_element(project, user, elem, page_url):
    """按快照元素创建/复用 Element，并返回其对象。

    将浏览器探索阶段采集的稳定定位器（strategy/value/backups）落到 Element
    模型，供后续执行引擎（playwright_engine）按 locator 真实定位 DOM 元素。

    - 定位策略 LocatorStrategy 按需 get_or_create（按 name 复用已有策略行）。
    - 元素按 (project, page, name) 去重，重跑同一页面时复用而非重复建库。
    - 若快照元素无可用定位器（value 为空），返回 None，调用方令步骤 element=None
      （该步骤执行将失败，但不污染元素库）。

    Returns: Element | None
    """
    from apps.ui_automation.models import Element, LocatorStrategy

    loc = elem.get('locator') or {}
    strategy_name = (loc.get('strategy') or 'css')
    value = (loc.get('value') or '').strip()
    backups = loc.get('backups') or []
    if not value:
        return None

    ls, _ = LocatorStrategy.objects.get_or_create(
        name=strategy_name, defaults={'description': strategy_name})

    tag = elem.get('tag')
    type_map = {'input': 'INPUT', 'button': 'BUTTON', 'link': 'LINK'}
    elem_type = type_map.get(tag, 'BUTTON')
    label = (elem.get('text') or elem.get('name') or elem.get('placeholder') or tag or '元素')[:80]
    name = f'{label}@{page_url}'

    el, _created = Element.objects.get_or_create(
        project=project, page=page_url or '', name=name,
        defaults={
            'element_type': elem_type,
            'locator_strategy': ls,
            'locator_value': value,
            'backup_locators': backups or None,
            'created_by': user,
            'description': f'流水线自动采集：{tag} {label}',
        },
    )
    return el


# UI 用例生成：逐页单独生成，保证每个核心业务页都产出用例（避免模型在批处理中挑页跳过）
# 8192：一条完整 CRUD 流含多字段 fill，4096 易截断导致用例"半成品"。
UI_CASE_MAX_TOKENS = 8192
# 逐页生成时每页之间的请求间隔（秒），避免 12 页连续快速打智谱触发限流
UI_PAGE_INTERVAL = 1.5


def _looks_like_rate_limit(exc):
    """判断异常是否由 LLM 供应商限流（HTTP 429）引起。"""
    msg = str(exc)
    return any(k in msg for k in (
        '429', '速率限制', '限流', 'Too Many Requests',
        '1302', 'RESOURCE_EXHAUSTED', 'rate limit', 'rate_limit',
    ))


def _generate_ui_cases_from_snapshots(page_snapshots, project, user,
                                       writer_model, usage_holder=None, run=None):
    """基于浏览器探索采集的页面快照，逐页调用 writer 模型生成 UI 自动化用例。

    采用【逐页生成】策略：每个快照单独一次 LLM 调用，强制模型为该页面产出
    2~4 条用例。这解决了此前"分批生成时模型挑容易的页面出、核心业务 CRUD 页
    被跳过"的缺陷（如 /idmp/project 有 87 个可交互元素却 0 条用例）。

    落库 ui_automation.TestCase（真实 UI 步骤：click/fill/assert/waitFor...）
    + TestCaseStep，并为每个对准具体元素的步骤绑定真实 Element（定位器来自
    浏览器探索快照）。

    Returns: ([ui_testcase_id, ...], [ui_element_id, ...])
    Raises: RuntimeError（快照为空 / 全部页面生成失败 —— 符合铁律：不降级）
    """
    from apps.ui_automation.models import (
        TestCase as UiTestCase,
        TestCaseStep as UiTestCaseStep,
    )
    from apps.requirement_analysis.models import AIModelService

    if not page_snapshots:
        raise RuntimeError(
            'UI 用例生成失败：浏览器探索未采集到任何页面快照（page_snapshots 为空），'
            '无法生成真实 UI 用例。请检查目标系统是否成功登录并能渲染菜单。'
        )

    total = len(page_snapshots)
    logger.info('UI 用例生成：逐页生成，共 %d 个页面快照', total)
    all_ui_ids = []
    all_element_ids = []
    first_error = None
    skipped_pages = 0
    for idx, snap in enumerate(page_snapshots, 1):
        # 页面间间隔，避免连续快速请求触发智谱限流（首页不打，避免无谓延迟）
        if idx > 1:
            time.sleep(UI_PAGE_INTERVAL)
        url = snap.get('url', '')
        try:
            ids, elem_ids = _generate_ui_cases_for_page(snap, project, user, writer_model, usage_holder)
            if ids:
                logger.info('UI 用例(页 %d/%d %s)：生成 %d 条', idx, total, url, len(ids))
                all_ui_ids.extend(ids)
                all_element_ids.extend(elem_ids)
            else:
                skipped_pages += 1
                logger.warning('UI 用例(页 %d/%d %s)：模型返回 0 条（页面可能无可交互元素）',
                               idx, total, url)
        except Exception as exc:
            logger.warning('UI 用例(页 %d/%d %s)生成失败（跳过该页）：%s', idx, total, url, exc)
            # 限流（429）跳过的页面记入 stage_log，让用户能在详情页看到影响
            if run is not None and _looks_like_rate_limit(exc):
                append_stage_log(
                    run,
                    f'第 {idx}/{total} 页（{url}）因智谱限流跳过，'
                    f'重跑时将自动重试',
                    'warning',
                )
                try:
                    run.save()
                except Exception:
                    pass
            if first_error is None:
                first_error = exc

    if not all_ui_ids:
        detail = f'（根因：{first_error}）' if first_error else ''
        raise RuntimeError(
            'UI 用例生成失败：所有页面均未生成有效用例。'
            f'建议检查 writer 模型可用性/配置。{detail}'
        )
    logger.info('基于 %d 个页面快照逐页共生成 %d 条 UI 自动化用例（跳过 %d 个空页）',
                total, len(all_ui_ids), skipped_pages)
    return all_ui_ids, all_element_ids


def _generate_ui_cases_for_page(snap, project, user, writer_model, usage_holder=None):
    """单页快照的 UI 用例生成（构建 prompt → 调模型 → 解析 → 落库 + 绑定 Element）。

    Returns: ([ui_testcase_id, ...], [ui_element_id, ...])
    """
    from apps.ui_automation.models import (
        TestCase as UiTestCase,
        TestCaseStep as UiTestCaseStep,
    )
    from apps.requirement_analysis.models import AIModelService

    page_text = _build_ui_prompt_for_page(snap)
    if not page_text.strip() or '可交互元素：(无)' in page_text:
        logger.warning('UI 用例单页：无可交互元素，跳过 %s', snap.get('url'))
        return [], []

    # 建立 连续编号(seq) → 元素快照 映射（与 prompt 共用 _iter_numbered_elements），
    # 覆盖整页元素 + 对话框表单元素，供解析 element_ref 时定位
    index_map = {}
    for seq, e in _iter_numbered_elements(snap):
        index_map[seq] = e

    messages = [
        {'role': 'system', 'content': _UI_CASE_SYSTEM_PROMPT},
        {'role': 'user', 'content': page_text},
    ]

    # 同步触发 LLM（在 Celery 同步上下文新建事件循环）
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        try:
            resp = loop.run_until_complete(
                asyncio.wait_for(
                    AIModelService.call_openai_compatible_api(
                        writer_model, messages, max_tokens=UI_CASE_MAX_TOKENS),
                    timeout=600,
                )
            )
        except asyncio.TimeoutError:
            raise RuntimeError('UI 用例生成超时（>600s），请稍后重试或检查 writer 模型可用性。')
    finally:
        loop.close()

    content = (resp.get('choices', [{}])[0].get('message', {}).get('content', '') or '')

    # 累积 token 用量（位点 C：UI 用例生成）
    if usage_holder is not None:
        u = resp.get('usage', {}) or {}
        usage_holder['prompt_tokens'] = usage_holder.get('prompt_tokens', 0) + u.get('prompt_tokens', 0)
        usage_holder['completion_tokens'] = usage_holder.get('completion_tokens', 0) + u.get('completion_tokens', 0)
        usage_holder['total_tokens'] = usage_holder.get('total_tokens', 0) + u.get('total_tokens', 0)

    cases = _parse_ui_cases_json(content)
    if not cases:
        logger.warning('UI 用例单页(%s)解析为空；模型原始输出首尾(各200字)：%s ... %s',
                       snap.get('url'), content[:200], content[-200:])
        return [], []

    ui_ids = []
    element_ids = []
    for c in cases:
        name = (c.get('name') or 'UI 测试用例').strip() or 'UI 测试用例'
        ui_tc = UiTestCase.objects.create(
            name=name,
            description=(c.get('description') or name),
            project=project,
            status='draft',
            priority=_ui_priority(c.get('priority', '中')),
            created_by=user,
        )
        steps = c.get('steps') or []
        for i, s in enumerate(steps, 1):
            act = _ui_action_type(s.get('action_type'))

            # 解析 element_ref → 快照元素 → 真实 Element，绑定到步骤
            step_element = None
            ref = s.get('element_ref')
            if ref is not None:
                try:
                    target = index_map.get(int(ref))
                except (TypeError, ValueError):
                    target = None
                if target is not None:
                    el = _ensure_element(project, user, target, snap.get('url', ''))
                    if el is not None:
                        step_element = el
                        if el.id not in element_ids:
                            element_ids.append(el.id)

            is_assert = act == 'assert'
            UiTestCaseStep.objects.create(
                test_case=ui_tc,
                step_number=i,
                action_type=act,
                element=step_element,
                description=(s.get('description') or ''),
                input_value=(s.get('input_value') or ''),
                assert_type=(s.get('assert_type') or ('textContains' if is_assert else '')),
                assert_value=(s.get('assert_value') or ''),
            )
        ui_ids.append(ui_tc.id)

    return ui_ids, element_ids


def run_phase1(pipeline_run_id, api_credentials=None):
    """主流程：需求分析 → 写用例 → 浏览器探索 → 接口分析 → 自动评审。

    新编排（第一批改造）：
    - 移除旧的 Stage 2.5 盲映射 UI 用例（第二批将基于浏览器探索产出的
      page_snapshots 生成真实 UI 用例）
    - 浏览器探索前置于接口分析，确保 API 采集质量
    - 探索失败不降级（用户铁律：宁愿不生产用例都不要降级）
    - 评审移至最后，统一收尾

    幂等保证：重复调用（含 Celery 重试）不会重复写入用例 / 评审。
    - 已完成：直接返回
    - 失败但已有产物：跳过重复执行
    - 各 Stage 用 artifacts 记录判断是否需要重做，且建对象包在事务内

    Args:
        pipeline_run_id: PipelineRun 的 UUID
        api_credentials: 接口扫描运行时凭据 {'account':..., 'password':...}，
                         仅运行时透传，不持久化（见 §六）

    Raises:
        RuntimeError: 前置配置缺失、生成失败等
    """
    from .models import PipelineRun
    from apps.requirement_analysis.models import TestCaseGenerationTask

    run = PipelineRun.objects.get(id=pipeline_run_id)

    # token 用量采集 holder（位点 A 在 Stage1，位点 B 在 Stage6 接口分析，位点 C 在 UI 用例生成）
    usage_b = None
    usage_c = None

    # 幂等保护
    if run.status == 'completed':
        logger.info(f'Pipeline {run.id} 已完成，跳过重复执行')
        return run
    if run.status == 'failed' and run.artifacts.get('testcase_ids'):
        logger.warning(f'Pipeline {run.id} 已存在产物，跳过重复执行')
        return run

    cfg = run.input_config
    # 提前初始化，避免 auto_review=False 时下方 logger 引用未赋值变量
    api_scan_cfg = (run.input_config or {}).get('api_scan') or {}
    run.started_at = timezone.now()

    # 运行启动日志（重跑时 stage_logs 已被清空，故空才记，避免重复"启动"）
    if not run.stage_logs:
        append_stage_log(run, f'流水线启动：{run.name}', 'info')

    # ── Stage 0: 前置检查 ──
    writer_model, writer_prompt = _resolve_writer_configs()
    append_stage_log(run, '前置检查通过：已加载 writer 模型与提示词配置', 'info')

    # ── Stage 1: 需求分析（幂等复用 task） ──
    run.status = 'analyzing'
    run.current_stage = '需求分析中'
    run.progress = 10
    append_stage_log(run, '开始需求分析（调用大模型生成需求）', 'info')
    run.save()

    task = _get_or_create_generation_task(run, cfg, writer_model, writer_prompt)
    # 关键修复：预加载 LLM 外键（writer_model_config / writer_prompt_config）。
    # 否则在 _run_generation 的 async 生成函数内部访问未加载外键时会触发同步 ORM 查询，
    # Django 在 async 上下文禁止同步查库，会抛 "You cannot call this from an async context"。
    task = TestCaseGenerationTask.objects.select_related(
        'writer_model_config', 'writer_prompt_config',
    ).get(id=task.id)
    # token 用量采集（位点 A：writer 模型需求生成）
    usage_a = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
    if task.status != 'completed':
        _run_generation(task, usage_holder=usage_a)
    if task.status != 'completed':
        raise RuntimeError(task.error_message or '需求生成未完成')
    usage_a['model'] = writer_model.model_name

    run.artifacts['requirement_task_id'] = task.task_id
    run.progress = 30
    append_stage_log(run, '需求分析完成', 'success')
    run.save()

    # ── Stage 2: 写用例（含步骤，幂等 + 事务） ──
    run.status = 'writing_cases'
    run.current_stage = '写入用例中'
    run.save()

    testcase_ids = run.artifacts.get('testcase_ids')
    if not testcase_ids:
        with transaction.atomic():
            testcase_ids = _adopt_to_testcases_with_steps(task, run.project, run.created_by)
            if not testcase_ids:
                raise RuntimeError('需求生成完成但解析出 0 条用例')
            run.artifacts['testcase_ids'] = testcase_ids
    run.progress = 50
    append_stage_log(run, f'已写入 {len(testcase_ids)} 条功能用例（含步骤）', 'success')
    run.save()

    # ── Stage 3: 浏览器探索（新编排：在用例生成后、评审前执行）──
    # 第一批：浏览器引擎 + 流水线编排，让 API 扫描质量先提升
    # UI 用例基于真实页面生成作为第二批（此阶段产出 page_snapshots 供第二批使用）
    if api_scan_cfg.get('enabled'):
        from apps.projects.models import Project

        api_project = Project.objects.get(id=api_scan_cfg['api_project_id'])

        # 采集策略：swagger（规范抓取）/ manual / ai_explore（浏览器探索）
        strategy = (
            api_scan_cfg.get('strategy')
            or (api_scan_cfg.get('explore_mode') or 'manual')
        ).lower()

        run.status = 'browser_exploring'
        run.current_stage = '浏览器探索中'
        run.progress = 55
        append_stage_log(run, f'开始浏览器探索（策略：{strategy}）', 'info')
        run.save()

        creds = api_credentials or {}
        # 凭据优先取运行时入参，否则从加密落库的 input_config 解密
        if not creds and api_scan_cfg:
            _enc = api_scan_cfg.get('credentials_enc')
            if _enc:
                creds = _decrypt_credentials(_enc) or {}

        api_ids = []
        collection = None
        request_count = 0
        login_detected = False
        page_snapshot_count = 0
        # 浏览器探索的返回体（仅 browser 策略有值；swagger 策略下保持 None）。
        # 必须在此显式初始化：0 产出校验在两种策略共用的分支里读它，
        # 否则 swagger 路径会 UnboundLocalError（2026-10-19 回归新增错误）。
        traffic = None

        if strategy == 'swagger':
            # ── Swagger/OpenAPI 规范抓取 ──
            swagger_url = api_scan_cfg.get('swagger_url', '')
            if not swagger_url:
                _fail_run(run, 'browser_exploring', 'swagger 策略缺少 swagger_url')
                raise RuntimeError('swagger 策略缺少 swagger_url')

            # SSRF 防护：swagger_url 仅允许 http/https
            try:
                from apps.core.security import validate_url_scheme
                validate_url_scheme(swagger_url)
            except Exception as exc:
                _fail_run(run, 'browser_exploring', f'SSRF 防护：swagger_url 协议不被允许 - {exc}')
                raise RuntimeError(f'SSRF 防护：swagger_url 协议不被允许 - {exc}') from exc

            from apps.api_testing.openapi_fetch import fetch_openapi_spec
            try:
                spec = fetch_openapi_spec(swagger_url)
            except Exception as exc:
                # 失败不降级：直接标记 failed
                _fail_run(run, 'browser_exploring', f'Swagger 规范抓取失败：{exc}')
                raise RuntimeError(f'Swagger 规范抓取失败：{exc}') from exc

            # 落库（SwaggerImporter 解析 spec → ApiRequest；事务 + 去重幂等）
            run.progress = 70
            append_stage_log(run, '接口规范导入中（Swagger → 接口集合）', 'info')
            run.save()
            from apps.api_testing.importers import get_importer
            ImporterCls = get_importer('swagger')
            importer = ImporterCls(
                project=api_project,
                collection=None,
                created_by=run.created_by,
                import_mode='skip_existing',
                options={'default_collection_name': f'Swagger导入-{run.id}'},
            )
            with transaction.atomic():
                result = importer.import_data(spec)
            api_ids = [it['id'] for it in result.items]
            collection = importer.collection
            request_count = result.total
        else:
            # ── 浏览器探索（manual / ai_explore）──
            target = api_scan_cfg.get('target_url') or (run.input_config or {}).get('target_url', '')

            # SSRF 防护：target_url 仅允许 http/https
            if target:
                try:
                    from apps.core.security import validate_url_scheme
                    validate_url_scheme(target)
                except Exception as exc:
                    _fail_run(run, 'browser_exploring', f'SSRF 防护：target_url 协议不被允许 - {exc}')
                    raise RuntimeError(f'SSRF 防护：target_url 协议不被允许 - {exc}') from exc

            # 免密重跑：复用同项目同 target_url 最近一次已完成运行的登录态
            reuse_storage_state = api_scan_cfg.get('reuse_storage_state')
            storage_state = None
            if reuse_storage_state and not (creds.get('account') or creds.get('password')):
                storage_state = _load_reusable_storage_state(run, target)
                if storage_state:
                    append_stage_log(run, '复用上次登录态，跳过登录', 'info')

            # 调用统一浏览器探索引擎（失败不降级，直接抛错）
            from apps.ui_automation.site_explorer import explore_site_sync
            try:
                explore_config = dict(api_scan_cfg)
                # 注入 login_selectors（前端提供的三组 CSS 选择器）
                login_selectors = {}
                for k in ('username_sel', 'password_sel', 'submit_sel'):
                    v = api_scan_cfg.get(k)
                    if v:
                        login_selectors[k] = v
                if login_selectors:
                    explore_config['login_selectors'] = login_selectors

                traffic = explore_site_sync(
                    target, creds.get('account', ''), creds.get('password', ''),
                    explore_config, storage_state=storage_state,
                )
            except Exception as exc:
                # 失败不降级（用户铁律：宁愿不生产用例都不要降级）
                _fail_run(run, 'browser_exploring', f'浏览器探索失败：{exc}')
                raise RuntimeError(f'浏览器探索失败：{exc}') from exc

            har = traffic['har']
            # 集合名用 run.id 保证每次运行独立集合
            har.setdefault('log', {}).setdefault('pages', [{'title': f"接口扫描-{run.id}"}])

            # 持久化登录态（加密），供后续免密重跑复用
            _ss = traffic.get('storage_state')
            if _ss:
                run.artifacts['api_scan_storage_state_enc'] = _encrypt_storage_state(_ss)

            # 保存页面快照（供第二批 UI 用例生成）
            page_snapshots = traffic.get('page_snapshots', [])
            page_snapshot_count = len(page_snapshots)
            run.artifacts['page_snapshots'] = page_snapshots
            run.artifacts['explorer_patch'] = traffic.get('explorer_patch')

            # 落库（HAR → 接口集合；事务包裹 + 去重幂等）
            run.progress = 70
            append_stage_log(run, '接口流量导入中（HAR → 接口集合）', 'info')
            run.save()
            from apps.api_testing.importers import get_importer
            ImporterCls = get_importer('har')
            importer = ImporterCls(
                project=api_project,
                collection=None,
                created_by=run.created_by,
                import_mode='skip_existing',
                options={},
            )
            with transaction.atomic():
                result = importer.import_data(har)
            api_ids = [it['id'] for it in result.items]
            collection = importer.collection
            request_count = traffic.get('request_count', 0)
            login_detected = traffic.get('login_detected', False)

            append_stage_log(
                run,
                f'浏览器探索完成：采集 {request_count} 个请求，'
                f'{page_snapshot_count} 个页面快照',
                'success',
            )

        # ── 探索产出校验（0 请求 + 0 快照 = 实际失败，fail-hard）──
        _assert_explore_yielded(run, strategy, request_count, page_snapshot_count,
                                (traffic or {}).get('site_reports'),
                                (traffic or {}).get('api_request_count'))

        # ── Stage 3.5: UI 用例生成（基于浏览器探索的页面快照，第二批）──
        # 仅当浏览器探索真正采集到页面快照时才生成；swagger 策略无页面快照则跳过。
        # 幂等：已存在 ui_case_ids（重跑且已生成过）则跳过，避免重复落库。
        ui_case_ids = run.artifacts.get('ui_case_ids') or []
        if page_snapshot_count > 0 and not ui_case_ids:
            run.status = 'generating_ui_cases'
            run.current_stage = 'UI用例生成中'
            run.progress = 72
            append_stage_log(
                run,
                f'开始基于 {page_snapshot_count} 个页面快照生成 UI 自动化用例',
                'info',
            )
            run.save()
            usage_c = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
            try:
                with transaction.atomic():
                    ui_case_ids, ui_element_ids = _generate_ui_cases_from_snapshots(
                        page_snapshots, run.project, run.created_by,
                        writer_model, usage_holder=usage_c, run=run,
                    )
            except Exception as exc:
                # 失败不降级（用户铁律：宁愿不生产用例都不要降级）
                _fail_run(run, 'generating_ui_cases', f'UI 用例生成失败：{exc}')
                raise RuntimeError(f'UI 用例生成失败：{exc}') from exc
            if not ui_case_ids:
                _fail_run(run, 'generating_ui_cases',
                          'UI 用例生成完成但解析出 0 条用例（疑似模型输出被截断或格式不符）')
                raise RuntimeError('UI 用例生成完成但解析出 0 条用例')
            run.artifacts['ui_case_ids'] = ui_case_ids
            run.artifacts['ui_element_ids'] = ui_element_ids
            append_stage_log(
                run,
                f'已生成 {len(ui_case_ids)} 条 UI 自动化用例，'
                f'绑定 {len(ui_element_ids)} 个真实元素定位器',
                'success',
            )
            run.save()

        # ── Stage 4: AI 接口分析 ──
        if api_ids:
            run.status = 'api_analyzing'
            run.current_stage = '接口分析中'
            run.progress = 75
            append_stage_log(run, f'开始 AI 接口分析（{len(api_ids)} 个接口）', 'info')
            run.save()
            from apps.api_testing.services import analyze_api_requests
            usage_b = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
            analyze_api_requests(api_ids, api_scan_cfg.get('instruction', ''), usage_holder=usage_b)

        run.artifacts.update({
            'api_request_count': request_count,
            'login_detected': login_detected,
            'api_collection_id': collection.id if collection else None,
            'api_analyzed_count': len(api_ids),
            'api_scan_strategy': strategy,
            'page_snapshot_count': page_snapshot_count,
        })

    # ── Stage 5: 评审自动通过（移至浏览器探索 + 接口分析之后）──
    auto_review = run.options.get('auto_review', True)
    if auto_review:
        run.status = 'reviewing'
        run.current_stage = '评审中'
        run.progress = 90
        append_stage_log(run, '开始自动评审', 'info')
        run.save()

        if not run.artifacts.get('review_id'):
            with transaction.atomic():
                review = _auto_review(testcase_ids, run)
                run.artifacts['review_id'] = review.id

    # ── Token 用量归集（位点 A 需求生成 + 位点 B 接口分析）──
    token_segments = []
    if usage_a and (usage_a.get('total_tokens') or 0) > 0:
        token_segments.append({
            'stage': 'requirement_generation',
            'label': '需求生成 (writer)',
            'model': usage_a.get('model'),
            'prompt_tokens': usage_a.get('prompt_tokens', 0),
            'completion_tokens': usage_a.get('completion_tokens', 0),
            'total_tokens': usage_a.get('total_tokens', 0),
        })
    # 接口分析只要"确实跑了"（api 启用且抓到请求并调用了 LLM）就展示该段
    if api_scan_cfg.get('enabled') and usage_b is not None:
        token_segments.append({
            'stage': 'api_analysis',
            'label': '接口分析 (description)',
            'model': usage_b.get('model'),
            'prompt_tokens': usage_b.get('prompt_tokens', 0),
            'completion_tokens': usage_b.get('completion_tokens', 0),
            'total_tokens': usage_b.get('total_tokens', 0),
        })
    # UI 用例生成（位点 C）：仅在确实运行且产出 token 时展示
    if api_scan_cfg.get('enabled') and usage_c is not None and (usage_c.get('total_tokens') or 0) > 0:
        token_segments.append({
            'stage': 'ui_case_generation',
            'label': 'UI用例生成 (writer)',
            'model': writer_model.model_name,
            'prompt_tokens': usage_c.get('prompt_tokens', 0),
            'completion_tokens': usage_c.get('completion_tokens', 0),
            'total_tokens': usage_c.get('total_tokens', 0),
        })
    if token_segments:
        run.artifacts['token_usage'] = {
            'segments': token_segments,
            'totals': {
                'prompt_tokens': sum(s['prompt_tokens'] for s in token_segments),
                'completion_tokens': sum(s['completion_tokens'] for s in token_segments),
                'total_tokens': sum(s['total_tokens'] for s in token_segments),
            },
        }
    else:
        run.artifacts['token_usage'] = {'segments': [], 'totals': None, 'collected': False}

    # ── 统一收尾 ──
    run.status = 'completed'
    run.current_stage = '已完成'
    run.progress = 100
    run.completed_at = timezone.now()
    append_stage_log(
        run,
        f"流水线完成：功能用例 {len(testcase_ids) if testcase_ids else 0} 条"
        + (f"，接口 {run.artifacts.get('api_request_count', 0)} 条" if api_scan_cfg.get('enabled') else '')
        + (f"，页面快照 {run.artifacts.get('page_snapshot_count', 0)} 个" if api_scan_cfg.get('enabled') else '')
        + (f"，UI用例 {len(ui_case_ids)} 条" if ui_case_ids else ''),
        'success',
    )
    run.save()

    logger.info(
        f'Pipeline 完成: {run.name}, 用例 {len(testcase_ids) if testcase_ids else 0} 条'
        + (f', 接口 {run.artifacts.get("api_request_count", 0)} 条' if api_scan_cfg.get('enabled') else '')
        + (f', UI用例 {len(ui_case_ids)} 条' if ui_case_ids else '')
    )
    return run
