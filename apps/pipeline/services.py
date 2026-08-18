"""AI 测试流水线 - Phase 1 服务层

纯函数实现，便于单测。Celery task 调用本模块函数。
"""

import asyncio
import json
import logging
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
    from apps.requirement_analysis.services import AIService
    from apps.requirement_analysis.models import AIModelService

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        if task.task_type == 'ai_recognition' and task.target_url:
            # ai_recognition 模式：先访问页面，再从内容生成
            # wait_for 防止外部 URL 访问无限阻塞 worker 线程
            page_content = loop.run_until_complete(
                asyncio.wait_for(
                    AIService.access_and_analyze_page(
                        task.target_url,
                        task.ai_instruction or '',
                    ),
                    timeout=120,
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
    """方案A：把生成任务 final_test_cases 轻量映射为 ui_automation.TestCase + TestCaseStep。

    best-effort 草稿：无真实元素定位（element=None），仅做启发式 action_type 推断，
    供用户在 UI 自动化模块中进一步编辑。critical 优先级收敛为 high（UI 模型无 critical）。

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


def run_phase1(pipeline_run_id, api_credentials=None):
    """Phase 1 主流程：需求分析 → 写用例（含步骤） → 自动评审 →（可选）接口扫描。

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

    # token 用量采集 holder（位点 A 在 Stage1，位点 B 在 Stage6 接口分析）
    usage_b = None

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
    run.progress = 35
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
    run.progress = 75
    append_stage_log(run, f'已写入 {len(testcase_ids)} 条功能用例（含步骤）', 'success')
    run.save()

    # ── Stage 2.5: UI 自动化用例映射（方案A，best-effort + 幂等）──
    ui_cfg = (run.input_config or {}).get('ui_automation') or {}
    if ui_cfg.get('enabled'):
        from apps.projects.models import Project

        ui_project = Project.objects.get(id=ui_cfg['ui_project_id'])

        run.status = 'generating_ui_cases'
        run.current_stage = '生成 UI 自动化用例中'
        run.progress = 80
        append_stage_log(run, '开始生成 UI 自动化用例（方案A 轻量映射）', 'info')
        run.save()

        ui_case_ids = run.artifacts.get('ui_case_ids')
        if not ui_case_ids:
            with transaction.atomic():
                try:
                    ui_case_ids = _adopt_to_ui_cases(task, ui_project, run.created_by)
                    run.artifacts['ui_case_ids'] = ui_case_ids
                    run.artifacts['ui_case_count'] = len(ui_case_ids)
                    append_stage_log(run, f'Stage 2.5 已生成 {len(ui_case_ids)} 条 UI 自动化用例', 'success')
                except Exception as exc:  # noqa: BLE001
                    # best-effort：主链路（需求/用例/评审）已完成，UI 映射失败不拖垮整体
                    logger.error(f'UI 自动化用例生成失败（best-effort，跳过）: {exc}', exc_info=True)
                    run.artifacts.update({
                        'ui_case_error': str(exc)[:500],
                        'ui_case_skipped': True,
                    })
                    append_stage_log(run, f'UI 自动化用例生成失败（best-effort，跳过）：{exc}', 'error')

    # ── Stage 3: 评审自动通过（幂等 + 事务） ──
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

    # ── Stage 4-6: 接口扫描（Phase 2，依赖 input_config.api_scan.enabled）──
    if api_scan_cfg.get('enabled'):
        from apps.projects.models import Project

        # 存在性 + 可见性已在 serializer 校验；此处取目标 Project
        api_project = Project.objects.get(id=api_scan_cfg['api_project_id'])

        # 采集策略：swagger（规范抓取）/ manual / ai_explore（浏览器全量扫描）。
        # strategy 优先，缺省回退到 explore_mode（向后兼容）。
        strategy = (
            api_scan_cfg.get('strategy')
            or (api_scan_cfg.get('explore_mode') or 'manual')
        ).lower()

        run.status = 'api_scanning'
        run.current_stage = '接口扫描中'
        run.progress = 92
        append_stage_log(run, f'开始接口扫描（策略：{strategy}）', 'info')
        run.save()

        creds = api_credentials or {}
        # 生产路径：凭据优先取运行时入参（测试/兼容），否则从加密落库的
        # input_config 解密（避免凭据经 Celery broker 明文透传）。
        if not creds and api_scan_cfg:
            _enc = api_scan_cfg.get('credentials_enc')
            if _enc:
                creds = _decrypt_credentials(_enc) or {}

        api_ids = []
        collection = None
        request_count = 0
        login_detected = False

        if strategy == 'swagger':
            # ── Swagger/OpenAPI 规范抓取（与浏览器探索并行的第二种采集策略）──
            swagger_url = api_scan_cfg.get('swagger_url', '')
            if not swagger_url:
                run.artifacts.update({
                    'api_scan_error': 'swagger 策略缺少 swagger_url',
                    'api_scan_skipped': True,
                })
                run.status = 'completed'
                run.current_stage = '已完成'
                run.progress = 100
                run.completed_at = timezone.now()
                run.save()
                return run

            # SSRF 防护：swagger_url 仅允许 http/https，拒绝 file:// 等危险协议
            try:
                from apps.core.security import validate_url_scheme
                validate_url_scheme(swagger_url)
            except Exception as exc:  # noqa: BLE001
                logger.error(f'Swagger 抓取 URL 协议不被允许（SSRF 防护，跳过）: {exc}')
                run.artifacts.update({
                    'api_scan_error': f'SSRF 防护：swagger_url 协议不被允许 - {exc}',
                    'api_scan_skipped': True,
                })
                run.status = 'completed'
                run.current_stage = '已完成'
                run.progress = 100
                run.completed_at = timezone.now()
                run.save()
                return run

            from apps.api_testing.openapi_fetch import fetch_openapi_spec
            try:
                spec = fetch_openapi_spec(swagger_url)
            except Exception as exc:  # noqa: BLE001
                # best-effort：需求/用例/评审已完成，不因抓取失败而整体失败
                logger.error(f'Swagger 规范抓取失败（best-effort，跳过入库与分析）: {exc}', exc_info=True)
                run.artifacts.update({
                    'api_scan_error': str(exc)[:500],
                    'api_scan_skipped': True,
                })
                run.status = 'completed'
                run.current_stage = '已完成'
                run.progress = 100
                run.completed_at = timezone.now()
                run.save()
                return run

            # Stage 5: 落库（SwaggerImporter 解析 spec → ApiRequest；事务 + 去重幂等）
            run.status = 'api_importing'
            run.current_stage = '接口入库中'
            run.progress = 95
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
            # 直接用 importer.collection 拿真实集合 id（P3-3）
            collection = importer.collection
            request_count = result.total
        else:
            # ── 浏览器全量扫描（manual / ai_explore）──
            target = api_scan_cfg.get('target_url') or (run.input_config or {}).get('target_url', '')

            # SSRF 防护：target_url 仅允许 http/https，拒绝 file:// / gopher:// 等危险协议
            if target:
                try:
                    from apps.core.security import validate_url_scheme
                    validate_url_scheme(target)
                except Exception as exc:  # noqa: BLE001
                    logger.error(f'接口扫描 target_url 协议不被允许（SSRF 防护，跳过扫描）: {exc}')
                    run.artifacts.update({
                        'api_scan_error': f'SSRF 防护：target_url 协议不被允许 - {exc}',
                        'api_scan_skipped': True,
                    })
                    run.status = 'completed'
                    run.current_stage = '已完成'
                    run.progress = 100
                    run.completed_at = timezone.now()
                    run.save()
                    return run

            # 免密重跑（P3-1 闭环）：开启 reuse_storage_state 且无凭据时，
            # 复用同项目同 target_url 最近一次已完成运行的登录态，避免再次输入密码。
            reuse_storage_state = api_scan_cfg.get('reuse_storage_state')
            storage_state = None
            if reuse_storage_state and not (creds.get('account') or creds.get('password')):
                storage_state = _load_reusable_storage_state(run, target)

            traffic = None
            try:
                if strategy == 'ai_explore':
                    from apps.ui_automation.browser_explore import capture_traffic_ai_sync
                    traffic = capture_traffic_ai_sync(
                        target, creds.get('account', ''), creds.get('password', ''),
                        api_scan_cfg.get('goal', ''), api_scan_cfg, api_scan_cfg.get('domains'),
                        storage_state=storage_state,
                    )
                else:
                    from apps.ui_automation.traffic_capture import capture_traffic_sync
                    traffic = capture_traffic_sync(
                        target, creds.get('account', ''), creds.get('password', ''),
                        api_scan_cfg.get('instruction', ''), api_scan_cfg, api_scan_cfg.get('domains'),
                        storage_state=storage_state,
                    )
            except Exception as exc:
                # best-effort：需求/用例/评审已完成，不因浏览器/LLM 失败而整体失败
                logger.error(f'接口扫描阶段失败（best-effort，跳过入库与分析）: {exc}', exc_info=True)
                run.artifacts.update({
                    'api_scan_error': str(exc)[:500],
                    'api_scan_skipped': True,
                })
                run.status = 'completed'
                run.current_stage = '已完成'
                run.progress = 100
                run.completed_at = timezone.now()
                run.save()
                return run

            har = traffic['har']
            # 集合名用 run.id 保证每次运行独立集合（P3-1）
            har.setdefault('log', {}).setdefault('pages', [{'title': f"接口扫描-{run.id}"}])

            # 持久化登录态（加密），供后续免密重跑复用（P3-1）
            _ss = traffic.get('storage_state')
            if _ss:
                run.artifacts['api_scan_storage_state_enc'] = _encrypt_storage_state(_ss)

            # Stage 5: 落库（只调 import_data，集合自动建；事务包裹 + 去重幂等）
            run.status = 'api_importing'
            run.current_stage = '接口入库中'
            run.progress = 95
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
            # 直接用 importer.collection 拿真实集合 id（P3-3）
            collection = importer.collection
            request_count = traffic.get('request_count', 0)
            login_detected = traffic.get('login_detected', False)

        # Stage 6: AI 分析补全（自写 prompt + requests.post，复用 AIServiceConfig）
        if api_ids:
            run.status = 'api_analyzing'
            run.current_stage = '接口分析中'
            run.progress = 98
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
        })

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
    # P2 修复：接口分析只要"确实跑了"（api 启用且抓到请求并调用了 LLM）就展示该段，
    # 即使 provider 未返回 usage（total=0），前端也会显示"（未返回用量）"，
    # 从而区分"跑了但无用量"与"根本没跑（api 未启用）"两种情形。
    if api_scan_cfg.get('enabled') and usage_b is not None:
        token_segments.append({
            'stage': 'api_analysis',
            'label': '接口分析 (description)',
            'model': usage_b.get('model'),
            'prompt_tokens': usage_b.get('prompt_tokens', 0),
            'completion_tokens': usage_b.get('completion_tokens', 0),
            'total_tokens': usage_b.get('total_tokens', 0),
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
        # 明确标记：本次运行未产生可采集的 LLM 用量（如重跑复用已完成生成、provider 未返回 usage）
        run.artifacts['token_usage'] = {'segments': [], 'totals': None, 'collected': False}

    # ── 统一收尾（P1-2：放在 api 阶段之后；原 reviewing 处的 completed 已下移至此）──
    run.status = 'completed'
    run.current_stage = '已完成'
    run.progress = 100
    run.completed_at = timezone.now()
    append_stage_log(
        run,
        f"流水线完成：功能用例 {len(testcase_ids) if testcase_ids else 0} 条"
        + (f"，UI 用例 {run.artifacts.get('ui_case_count', 0)} 条" if ui_cfg.get('enabled') else '')
        + (f"，接口 {run.artifacts.get('api_request_count', 0)} 条" if api_scan_cfg.get('enabled') else ''),
        'success',
    )
    run.save()

    logger.info(
        f'Pipeline 完成: {run.name}, 用例 {len(testcase_ids) if testcase_ids else 0} 条'
        + (f', 接口 {run.artifacts.get("api_request_count", 0)} 条' if api_scan_cfg.get('enabled') else '')
        + (f', UI 用例 {run.artifacts.get("ui_case_count", 0)} 条' if ui_cfg.get('enabled') else '')
    )
    return run
