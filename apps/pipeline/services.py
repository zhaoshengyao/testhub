"""AI 测试流水线 - Phase 1 服务层

纯函数实现，便于单测。Celery task 调用本模块函数。
"""

import asyncio
import json
import logging
import re
import threading
import time
import uuid
from django.utils import timezone
from django.db import transaction

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────
# 结构化页面内容在 generation_log 中的定界符（批次5，2026-12-01）
# ──────────────────────────────────────────────
# 起始标记与历史格式完全一致，保证旧 task 的日志仍能被识别；
# 结束标记是新增的：_extract_structured_page_text 靠它取回含空行的完整正文，
# 而不是只取第一个空行前的首段。
STRUCTURED_PAGE_START = '[STRUCTURED_PAGE_CONTENT]\n'
STRUCTURED_PAGE_END = '\n[/STRUCTURED_PAGE_CONTENT]\n'
# 与 requirement_analysis.services.access_and_analyze_page 同源（settings.AI_PAGE_CONTENT_LIMIT，默认 12000）
AI_PAGE_CONTENT_LIMIT = 12000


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


def _run_generation(task, usage_holder=None, credentials=None):
    """同步触发异步生成，阻塞直到完成。

    按 task_type 分流：
    - 'text' → generate_test_cases_stream
    - 'ai_recognition' → AIService.access_and_analyze_page + generate_test_cases_from_page_content

    生成完成后手动持久化（模型方法只 return 文本，不落库）。
    usage_holder: 可选可变字典，用于累积本次 writer 模型生成的 token 用量。
    credentials: 可选登录凭据 {'account', 'password'}，仅 ai_recognition 分支使用；
        由 run_phase1 从加密落库的 api_scan.credentials_enc 解密后传入（内存中，不落库/不打日志）。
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
                        credentials=credentials,
                    ),
                    timeout=BROWSER_EXPLORATION_TIME_BUDGET_SECONDS + 60,
                )
            )
            # 2026-11-23：结构化页面内容暂存到 generation_log（带标记），
            # 供 Stage 1 后 extract_business_model 使用——ai_recognition 模式
            # requirement_text 恒为 0，这里是其唯一的业务文本输入来源。
            # 只在头部插入一次，避免与原有日志内容混写。
            page_text = ''
            if isinstance(page_content, dict):
                page_text = page_content.get('page_content') or ''
            if page_text:
                from django.conf import settings as _settings
                content_limit = int(getattr(_settings, 'AI_PAGE_CONTENT_LIMIT', AI_PAGE_CONTENT_LIMIT))
                marker = STRUCTURED_PAGE_START
                old_log = task.generation_log or ''
                if marker not in old_log:
                    # 批次5：补结束标记，_extract_structured_page_text 才能取回含空行的完整正文
                    task.generation_log = (
                        marker + page_text[:content_limit]
                        + STRUCTURED_PAGE_END + '\n\n' + old_log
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
        # 先清空当前线程的 loop 引用再 close：否则线程后续 asyncio.get_event_loop()
        # 会拿到已关闭的 loop 抛 "Event loop is closed"（Celery worker 复用线程）。
        asyncio.set_event_loop(None)
        loop.close()

    # 持久化（模型方法不做这步，必须手动补）
    task.final_test_cases = full_content
    task.generated_test_cases = full_content
    task.status = 'completed'
    task.progress = 100
    task.completed_at = timezone.now()
    task.save()

    return task


def _extract_structured_page_text(log: str) -> str:
    """从 generation_log 中取回 _run_generation 暂存的结构化页面正文。

    批次5（2026-12-01）修复：
    - 新格式（带结束标记）：取两标记之间的**全部**文本。旧逻辑 `.split('\\n\\n', 1)[0]`
      只取第一个空行前的首段，而真实页面正文几乎必含段落空行，Stage 1.5 于是只拿到一小截，
      规则/状态机提取接近 0。
    - 旧格式（只有起始标记，历史 task）：保持首段行为，不改变已跑过流水线的幂等结果。
    - 无标记：返回空串，由调用方跳过 Stage 1.5。
    """
    log = log or ''
    if STRUCTURED_PAGE_START not in log:
        return ''
    body = log.split(STRUCTURED_PAGE_START, 1)[1]
    if STRUCTURED_PAGE_END in body:
        return body.split(STRUCTURED_PAGE_END, 1)[0].strip()
    # 兼容旧格式：只有起始标记，没有结束标记
    return body.split('\n\n', 1)[0].strip()


def _extract_and_store_business_model(run, task, extra_model=None):
    """Stage 1.5：从需求/页面文本提取业务模型，写入 run.artifacts。

    幂等键：已有 business_model 且 source_version 匹配则跳过。
    失败只 warning，不 fail-hard——首批用例已能正常产出，补充阶段不得阻断主链路。
    """
    from apps.requirement_analysis.business_model import (
        extract_business_model_from_text, merge_business_models,
    )

    existing = run.artifacts.get('business_model') or {}
    if existing.get('source_version') and existing.get('_extracted_stage1'):
        logger.info('业务模型已存在，跳过 Stage 1.5 提取（幂等）')
        return existing

    # 输入优先级：需求文档 > ai_recognition 暂存的结构化页面内容
    source_label = '需求文档'
    text = task.requirement_text or ''
    if not text.strip():
        text = _extract_structured_page_text(task.generation_log or '')
        if text.strip():
            source_label = 'AI 识别页面内容'

    if not text.strip():
        logger.info('无需求文本/页面内容可提取业务模型，跳过（ai_recognition 靠 Stage 3 页面图补充）')
        return existing

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        model = loop.run_until_complete(
            extract_business_model_from_text(text, task.writer_model_config, source_label)
        )
    except Exception as exc:
        logger.warning('Stage 1.5 业务模型提取异常（跳过）: %s', exc)
        model = {}
    finally:
        asyncio.set_event_loop(None)
        loop.close()

    merged = merge_business_models(existing, model, extra_model)
    merged['_extracted_stage1'] = True
    run.artifacts['business_model'] = merged
    run.save(update_fields=['artifacts'])
    append_stage_log(
        run,
        f"业务素材提取：规则 {len(merged.get('business_rules', []))} 条、"
        f"状态机 {len(merged.get('state_machines', []))} 个",
        'info',
    )
    return merged


def _merge_page_graph_into_business_model(run, page_snapshots):
    """Stage 3.2：把页面快照聚合成页面图，合并进业务模型。零 LLM 调用。"""
    from apps.requirement_analysis.business_model import (
        build_business_model_from_snapshots, merge_business_models,
    )

    page_model = build_business_model_from_snapshots(page_snapshots)
    if not page_model['pages'] and not page_model['page_graph']:
        logger.info('页面快照无可聚合信息（无页面图），跳过 Stage 3.2')
        return

    existing = run.artifacts.get('business_model') or {}
    merged = merge_business_models(existing, page_model)
    run.artifacts['business_model'] = merged
    run.save(update_fields=['artifacts'])
    append_stage_log(
        run,
        f"页面图聚合：{len(merged.get('pages', []))} 个页面、"
        f"{len(merged.get('page_graph', []))} 条流转边",
        'info',
    )
    return merged


def _extract_business_model_from_snapshots_stage(run, task):
    """Stage 3.25：快照产生后，从页面业务语义补提取实体/规则/状态机。

    为何不在 Stage 1.5 一次做完：浏览器探索属于 Stage 3，Stage 1.5 时
    ai_recognition 模式手上只有登录页初始内容，提不出真实业务规则（实测
    财务系统 14 条全是登录校验）。本阶段用快照的 title/按钮/导航链接补提，
    幂等键 `_snapshot_extracted`，失败只 warning 不阻断。

    2026-12-16 追加竞品推断层：提取完成后依次跑
    ① 系统画像（system_type/子域/实体 CRUD 映射）；
    ② 画像命中域白名单时，推断同类系统惯例规则（IN-xxx，带 confidence 与
    executable 分级）。两步失败都不阻断主流程。
    """
    from apps.requirement_analysis.business_model import (
        extract_business_model_from_snapshots, merge_business_models,
        build_snapshot_business_material,
        infer_system_profile, infer_business_rules_from_profile,
    )

    existing = run.artifacts.get('business_model') or {}
    if existing.get('_snapshot_extracted'):
        logger.info('快照业务语义已提取（幂等），跳过 Stage 3.25')
        return existing

    snaps = run.artifacts.get('page_snapshots') or []
    if not snaps or not build_snapshot_business_material(snaps):
        logger.info('无页面快照业务语义，跳过 Stage 3.25')
        return existing

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        model = loop.run_until_complete(
            extract_business_model_from_snapshots(
                snaps, task.writer_model_config, '页面快照业务语义',
            )
        )
        # ── 2026-12-16 竞品推断层：画像 + 惯例规则（失败不阻断）──
        profile = loop.run_until_complete(
            infer_system_profile(snaps, task.writer_model_config))
        inferred_rules = []
        if profile:
            model['system_profile'] = profile
            if profile.get('infer_enabled'):
                inferred_rules = loop.run_until_complete(
                    infer_business_rules_from_profile(
                        profile, snaps, task.writer_model_config))
                if inferred_rules:
                    model['inferred_rules'] = inferred_rules
    except Exception as exc:
        logger.warning('Stage 3.25 快照业务语义提取异常（跳过）: %s', exc)
        model = {}
    finally:
        asyncio.set_event_loop(None)
        loop.close()

    merged = merge_business_models(existing, model)
    merged['_snapshot_extracted'] = True
    run.artifacts['business_model'] = merged
    run.save(update_fields=['artifacts'])
    profile = merged.get('system_profile') or {}
    append_stage_log(
        run,
        f"快照业务语义提取：规则 {len(merged.get('business_rules', []))} 条、"
        f"状态机 {len(merged.get('state_machines', []))} 个"
        + (f"；系统画像 {profile.get('system_type')}（推断规则 "
           f"{len(merged.get('inferred_rules', []))} 条）" if profile else ''),
        'info',
    )
    return merged


def _generate_business_cases_from_model(run, task):
    """Stage 2.5（2026-11-23）：基于 business_model 生成第二批业务深度用例。

    与首批用例的关系：
    - 首批在 Stage 2 已落库（testcase_ids），本函数只补充「首批未覆盖的业务规则/状态流转」
    - 幂等键：run.artifacts['business_case_ids'] 已存在则跳过
    - 失败不 fail-hard：只记 warning，不影响首批用例与后续评审
    - tags 承载溯源：['business_deep', 'rule:BR-001', 'source:...']（零迁移）
    """
    from apps.requirement_analysis.business_model import (
        format_business_model_for_prompt,
    )
    from apps.requirement_analysis.models import AIModelService
    from apps.testcases.models import TestCase
    from apps.requirement_analysis.case_parser import (
        parse_test_cases_content, map_priority, split_steps_text,
    )

    model = run.artifacts.get('business_model') or {}
    rules = model.get('business_rules') or []
    state_machines = model.get('state_machines') or []
    edges = model.get('page_graph') or []
    if not rules and not state_machines and not edges:
        logger.info('业务模型为空，跳过第二批业务用例生成')
        return []

    existing_ids = run.artifacts.get('business_case_ids') or []
    if existing_ids:
        logger.info('第二批业务用例已生成（幂等），跳过')
        return existing_ids

    # 首批已覆盖的 rule id（通过 tags 反查），避免重复生成
    covered_rules = set()
    first_ids = run.artifacts.get('testcase_ids') or []
    for tc in TestCase.objects.filter(id__in=first_ids).only('tags'):
        for tag in (tc.tags or []):
            if isinstance(tag, str) and tag.startswith('rule:'):
                covered_rules.add(tag[5:])

    prompt_text = format_business_model_for_prompt(model, max_chars=12000)
    user_message = (
        "请基于下面的【业务模型】生成测试用例，只生成模型里明确给出的业务规则、状态流转、页面流转对应的用例。\n\n"
        "【生成要求】\n"
        "1. 每条 business_rule 至少 1 条正向用例 + 1 条逆向/边界用例；规则编号写在用例标题末尾，如 [BR-001]。\n"
        "2. 每个 state_machine 的每条 transition 至少 1 条合法流转用例；illegal_transitions_hint 里每条至少 1 条非法流转用例。\n"
        "3. page_graph 中每条流转边生成 1 条端到端用例（列表→详情→返回 等）。\n"
        "4. 严禁编造业务模型里没有写出的规则、状态、字段。\n"
        "5. 输出格式与常规测试用例一致：用例编号、标题、前置条件、测试步骤、预期结果、优先级。\n"
        "6. 必须按编号连续顺序输出，一次性完整输出。管道符用 &#124; 代替。\n\n"
        f"【已覆盖的规则编号（不要重复生成）】\n{', '.join(sorted(covered_rules)) or '无'}\n\n"
        f"【业务模型】\n{prompt_text}"
    )
    messages = [
        {'role': 'system', 'content': task.writer_prompt_config.content},
        {'role': 'user', 'content': user_message},
    ]

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        content = loop.run_until_complete(
            AIModelService.call_openai_compatible_api(
                task.writer_model_config, messages, max_tokens=16000,
            )
        )
    except Exception as exc:
        logger.warning('第二批业务用例生成失败（不影响首批）: %s', exc)
        return []
    finally:
        asyncio.set_event_loop(None)
        loop.close()

    choices = content.get('choices') or []
    raw = (choices[0].get('message') or {}).get('content') or '' if choices else ''
    cases = parse_test_cases_content(raw)
    if not cases:
        logger.warning('第二批业务用例解析出 0 条，跳过')
        return []

    # 落库：tags 带 rule 映射 + 溯源；按 rule 查重（已有则跳过）
    ids = []
    for tc_data in cases:
        title = tc_data.get('scenario', '业务深度用例')
        matched_rules = sorted(set(re.findall(r'BR-\d+', title)))  # 标题里的 [BR-001]
        # SQLite 不支持 JSONField 的 contains lookup，故用 Python 侧集合查重。
        # covered_rules 来自首批用例 tags，语义也正是「首批未覆盖的才生成」。
        if matched_rules and all(r in covered_rules for r in matched_rules):
            logger.info('规则已在首批覆盖，跳过重复用例：%s', title)
            continue

        tags = ['business_deep'] + [f'rule:{r}' for r in matched_rules]
        if edges:
            tags.append('cross_page_candidate')
        # 2026-12-16 设计方法溯源（等价类/边界值/场景法…），供报告覆盖统计
        dm = (tc_data.get('design_method') or '').strip()
        if dm:
            tags.append(f'design:{dm[:30]}')
        tc = TestCase.objects.create(
            project=run.project,
            author=run.created_by,
            title=title,
            description=tc_data.get('scenario', ''),
            preconditions=tc_data.get('precondition', ''),
            steps=tc_data.get('steps', ''),
            expected_result=tc_data.get('expected', ''),
            priority=map_priority(tc_data.get('priority', '中')),
            test_type='functional',
            status='draft',
            tags=tags,
        )
        steps_text = tc_data.get('steps', '')
        if steps_text:
            from apps.testcases.models import TestCaseStep
            for step_data in split_steps_text(steps_text):
                TestCaseStep.objects.create(
                    testcase=tc,
                    step_number=step_data['step_number'],
                    action=step_data['action'],
                    expected=step_data.get('expected', ''),
                )
        ids.append(tc.id)

    run.artifacts['business_case_ids'] = ids
    run.save(update_fields=['artifacts'])
    append_stage_log(run, f'第二批业务深度用例：{len(ids)} 条（tags 已标记溯源）', 'success')
    logger.info('第二批业务用例生成完成：%d 条', len(ids))
    return ids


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
        # 2026-12-16 设计方法溯源 tags（等价类/边界值/场景法…）
        _dm = (tc_data.get('design_method') or '').strip()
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
            tags=[f'design:{_dm[:30]}'] if _dm else [],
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
        # P1-3：复用时回写最新 writer 配置，避免"改了配置但重跑仍用旧模型"，
        # 同时保证 token 段显示的 model 与实际调用一致。
        updated = False
        if existing.writer_model_config_id != (writer_model.id if writer_model else None):
            existing.writer_model_config = writer_model
            updated = True
        if existing.writer_prompt_config_id != (writer_prompt.id if writer_prompt else None):
            existing.writer_prompt_config = writer_prompt
            updated = True
        if updated:
            existing.save(update_fields=['writer_model_config', 'writer_prompt_config', 'updated_at'])
            logger.info(f'复用已有生成任务 {existing.task_id}（已同步最新 writer 配置）')
        else:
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
    a = artifacts or {}
    failures = []

    def _safe_delete(label, fn):
        """每段删除独立容错：单段失败记录后继续，不让一处失败毁掉整个重跑。"""
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures.append(f'{label}: {exc}')
            logger.warning(f'clear_pipeline_artifacts: {label} 清理失败（继续）: {exc}')

    def _delete_functional():
        from apps.testcases.models import TestCase, TestCaseStep
        tc_ids = [i for i in (a.get('testcase_ids') or []) if i]
        if tc_ids:
            TestCaseStep.objects.filter(testcase_id__in=tc_ids).delete()
            TestCase.objects.filter(id__in=tc_ids).delete()

    def _delete_ui_cases():
        from apps.ui_automation.models import TestCase as UiTestCase, TestCaseStep as UiTestCaseStep
        ui_ids = [i for i in (a.get('ui_case_ids') or []) if i]
        if ui_ids:
            UiTestCaseStep.objects.filter(test_case_id__in=ui_ids).delete()
            UiTestCase.objects.filter(id__in=ui_ids).delete()

    def _delete_ui_elements():
        # 严格按 artifacts 记录的 ID 删除（用户铁律：不捞现存记录再决定删什么）。
        # 元素由 _ensure_element 按 (project, page, name) get_or_create，删除后可自动重建。
        elem_ids = [i for i in (a.get('ui_element_ids') or []) if i]
        if elem_ids:
            from apps.ui_automation.models import Element
            Element.objects.filter(id__in=elem_ids).delete()

    def _delete_review():
        from apps.reviews.models import TestCaseReview
        review_id = a.get('review_id')
        if review_id:
            TestCaseReview.objects.filter(id=review_id).delete()

    def _delete_collection():
        from apps.api_testing.models import ApiCollection
        collection_id = a.get('api_collection_id')
        if collection_id:
            ApiCollection.objects.filter(id=collection_id).delete()

    def _delete_generation_task():
        from apps.requirement_analysis.models import TestCaseGenerationTask
        task_id = a.get('requirement_task_id')
        if task_id:
            TestCaseGenerationTask.objects.filter(task_id=task_id).delete()

    # UI 步骤先于元素删除（避免步骤残留引用），其余顺序无关
    _safe_delete('功能用例', _delete_functional)
    _safe_delete('UI用例', _delete_ui_cases)
    _safe_delete('UI元素', _delete_ui_elements)
    _safe_delete('自动评审', _delete_review)
    _safe_delete('接口集合', _delete_collection)
    _safe_delete('需求生成任务', _delete_generation_task)

    if failures:
        logger.warning(
            f'clear_pipeline_artifacts: {len(failures)}/{6} 段清理失败: {"; ".join(failures)}')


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

    # P1-2：接口站点 0 请求不得被页面快照豁免。此前只要有任何页面快照就放行，
    # 导致「配了测试环境却 0 接口」仍走到 completed、接口集合为空。
    has_api_site = (api_request_count is not None) or any(
        (r or {}).get('role') == 'api' for r in (site_reports or []))
    if page_snapshot_count > 0 and not has_api_site:
        logger.warning(
            '策略 %s 未采集到接口请求，但遍历到 %d 个页面快照'
            '（无接口站点、站点可能无 XHR/Fetch 接口，继续生成 UI 用例）',
            strategy, page_snapshot_count,
        )
        return
    if page_snapshot_count > 0 and has_api_site:
        logger.warning(
            '策略 %s：存在接口站点但采集到 0 个接口请求（页面快照 %d 个），'
            '按 fail-hard 判定为失败（P1-2）', strategy, page_snapshot_count)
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
            # 全部站点同因「LLM 侧」失败 → 头号原因必须写成网关，不能是「登录失效 /
            # 站点不可达」（PITFALLS #36：报错归因错比不报错更难查）。
            # 2026-11-19 实测即是此场景：网关饱和 3.5 分钟，两站全挂在预检上。
            _site_errs = [str(r.get('error') or '') for r in site_reports]
            if _site_errs and all(_site_errs) and all(
                    ('LLM 网关' in e or 'LLM 端点' in e) for e in _site_errs):
                msg = ('浏览器探索在全部站点上都因 LLM 侧失败，与目标站点/登录配置无关：'
                       f'{_site_errs[0][:220]} 逐站明细：{detail}')
    _fail_run(run, 'browser_exploring', msg)
    raise RuntimeError(msg)

class PipelineCancelled(RuntimeError):
    """用户强制终止流水线：阶段边界检查命中时抛出，停止后续阶段。"""


def _beat(run):
    """刷新 ``last_heartbeat``——mark_zombie_runs 判定僵尸的唯一依据。

    调用点：① 每个阶段边界的 _check_cancelled；② UI 用例逐页生成的循环内
    （该阶段按页串行调 LLM，多页面站点可能远超 30 分钟）。
    心跳写失败绝不影响主流程：误判僵尸的代价远小于中断正常流水线。
    """
    try:
        from .models import PipelineRun
        PipelineRun.objects.filter(pk=run.pk).update(last_heartbeat=timezone.now())
    except Exception as e:  # noqa: BLE001
        logger.warning(f'刷新心跳失败（忽略）: {e}')


def _heartbeat_tick(run) -> bool:
    """执行期后台心跳的单次节拍。

    DB 状态仍处运行态 → 刷新心跳并返回 True（线程继续）；
    已进入终态（completed/failed/cancelled…）或记录消失 → 返回 False（线程退出）。
    以 DB 终态为退出条件，意味着 execute_pipeline 无论从哪条路径收尾
    （正常完成 / _fail_run / Celery 兕底 / 外部改判），线程都会自行结束，
    不需要在中途的每个 raise 点显式清理。
    """
    try:
        from .models import PipelineRun
        status = (PipelineRun.objects.filter(pk=run.pk)
                  .values_list('status', flat=True).first())
    except Exception as e:  # noqa: BLE001
        logger.warning(f'心跳线程读取状态失败（退出）: {e}')
        return False
    if status not in PipelineRun.STATUS_RUNNING:
        return False
    _beat(run)
    return True


def _beat_loop(run, interval: float = 60):
    """执行期后台心跳线程入口。

    2026-12-02 财务系统事故：ai_recognition 的 Stage1（浏览器探索 + writer 生成）
    全程无阶段边界，30+ 分钟不刷心跳，被 mark_zombie_runs 误判为僵尸改判 failed，
    而当时 worker 明明还在正常调 LLM。此线程保证只要 worker 进程活着，
    心跳就一直新鲜；进程死亡 → daemon 线程随之消失 → 心跳停 → 僵尸判定按原设计回收。
    """
    while _heartbeat_tick(run):
        time.sleep(interval)


def _check_cancelled(run):
    """阶段边界检查强制终止标志 + 刷新心跳。

    cancel action 在另一进程写 artifacts.cancel_requested=True，worker 持有的
    run 是旧对象，因此这里单独查库（不 refresh_from_db，避免覆盖 worker 内存里
    尚未 save 的 stage_logs/artifacts）。命中即抛 PipelineCancelled。
    """
    _beat(run)
    try:
        from .models import PipelineRun
        latest = (PipelineRun.objects.filter(pk=run.pk)
                  .values_list('artifacts', flat=True).first())
        if latest and latest.get('cancel_requested'):
            raise PipelineCancelled(f'流水线 {run.id} 已被用户终止')
    except PipelineCancelled:
        raise
    except Exception as e:
        logger.warning(f'检查取消标志失败（继续运行）: {e}')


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
    "请【仅为这一个页面】生成 6~8 条可直接落地的 UI 自动化测试用例，"
    "按下面的 CRUD 矩阵抽样覆盖（该页面没有对应入口的类型跳过，不要硬造）：\n\n"
    "【优先级与数量约定】priority 取值含义：\n"
    "  - high（P0，无人值守跑批必跑）：新增 1 条完整正向、查询 1 条、编辑 1 条、删除 1 条。\n"
    "  - medium（P1）：必填校验 1 条（必填字段留空提交）+ 边界输入 1 条（按字段类型取对抗数据）。\n"
    "  - low（P2）：其余低频组合，宁缺毋滥。\n\n"
    "【对抗性测试数据】fill 的 input_value 不再是『随便填个合理值』，按字段语义设计：\n"
    "  - 正向用例：真实合理的业务数据（如项目名称『自动化测试项目』）；\n"
    "  - 必填校验用例：目标必填字段留空（跳过该字段不 fill），其余字段正常填写；\n"
    "  - 边界用例：手机号填 10 位数字、金额填负数（如 -100）、日期填 2024-02-30、"
    "名称类填超长文本（30 个『测』字）、文本框填特殊字符 !@#￥%；\n"
    "  - 每个对抗性步骤的 description 必须写明设计意图，"
    "如『填写手机号字段为10位数字，验证格式校验』。\n\n"
    "【校验类用例的断言约定】拦截提示的具体文案不可预知：assert_value 填宽泛关键词"
    "（如『不能』『请输入』『失败』『错误』中最可能出现的一个）；"
    "若无法判断，改用 waitFor 步骤等待提示/弹窗出现，不强断言具体文案。\n\n"
    "【删除类用例的状态保护】若页面列表有状态列（如『已审批』『已禁用』『草稿』），"
    "删除操作必须选『草稿』『新建』等可安全删除状态的数据行，"
    "并在 description 里写明所选状态，如『删除一条草稿状态的记录』。\n\n"
    "★★★ 最高优先级铁律：每条用例必须是一个【完整、可执行的业务事务】，"
    "禁止停留在『点开弹窗→断言弹窗可见』这种无业务价值的浅用例。★★★\n\n"
    "各类用例的标准写法（步骤必须连贯成完整流）：\n"
    "1) 新增类（最重要，必须有完整填表）：\n"
    "   click 新增按钮 → waitFor 等待弹窗 → "
    "fill 对话框里【每一个必填字段】(引用对话框字段的 element_ref) → "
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
    "assert 成功提示或列表该项消失。\n"
    "6) 校验类（medium）：按【对抗性测试数据】构造步骤，预期系统拦截并出现提示；"
    "若系统未拦截（校验缺失），assert 会失败——这正是测试要暴露的问题。\n\n"
    "【测试数据可清理】新增类用例的业务数据统一加前缀 AUTO_ 或『自动化测试』，便于事后清理。\n\n"
    "步骤 action_type 仅取枚举：click / fill / getText / waitFor / hover / scroll / "
    "screenshot / assert / wait / switchTab / keyPress。\n"
    "   - fill 必须带 input_value（按上面的对抗性数据规范构造）。\n"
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
            # 2026-12-16 输入约束属性透传：LLM 据此设计边界值用例，
            # 执行器据 maxlength/min 校验超限数据是否被前端拦截。
            if e.get('maxlength'):
                bits.append(f'maxlength={e["maxlength"]}')
            if e.get('min') not in (None, ''):
                bits.append(f'min={e["min"]}')
            if e.get('max') not in (None, ''):
                bits.append(f'max={e["max"]}')
            if e.get('required'):
                bits.append('required')
            if e.get('readonly'):
                bits.append('readonly')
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
        # 逐页刷心跳：多页面站点串行调 LLM 可能远超僵尸判定阈值
        if run is not None:
            _beat(run)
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
        if first_error is not None:
            raise RuntimeError(
                'UI 用例生成失败：所有页面的 writer 模型调用均失败。'
                f'根因：{first_error}。请检查 writer 模型可用性/配置。'
            )
        # 模型调用成功、但输出空数组/无可引用元素：不能甩锅模型可用性，
        # 否则会把「探索只采到首页」误诊成「writer 配置坏了」（2026-11-20 事故）。
        raise RuntimeError(
            'UI 用例生成失败：writer 模型调用成功，但所有页面均返回 0 条用例。'
            f'本轮共 {total} 个页面快照、{skipped_pages} 个页面无有效产出；'
            '常见原因是快照只采集到首页/登录页、缺少可引用的业务元素与对话框表单，'
            '或浏览器探索深度不足。建议检查 ai_explore 是否完整遍历页面及 '
            'page_snapshots 内容质量，而非 writer 模型配置。'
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
        asyncio.set_event_loop(None)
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


def _maybe_backfill_ui_base_url(run) -> bool:
    """页面识别流水线自动回填项目 UI 基础 URL（仅项目未配置时）。

    用户路径：ai_recognition 模式下 target_url 就是浏览器实际访问的目标站点；
    若 project.ui_base_url 为空，用例生成后启动「自动化编排」会被
    create_flow 的环境校验拦下且无处可配（配置死路）。这里在流水线
    启动时回填（不覆盖用户已配置的值），非法协议不回填。
    Returns: 是否发生回填
    """
    target = ((run.input_config or {}).get('target_url') or '').strip()
    if not target or not target.startswith(('http://', 'https://')):
        return False
    project = run.project
    if (project.ui_base_url or '').strip():
        return False
    project.ui_base_url = target
    project.save(update_fields=['ui_base_url'])
    append_stage_log(run, f'已自动回填项目 UI 基础 URL：{target}', 'success')
    return True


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
    # api_scan 关闭时 Stage 3/3.5/4 整段不执行，但收尾日志与 token 归集会读它，
    # 必须在此显式初始化，否则 NameError（api_scan.enabled=False 的流水线必然踩到）。
    ui_case_ids = []

    # 幂等保护
    if run.status == 'completed':
        logger.info(f'Pipeline {run.id} 已完成，跳过重复执行')
        return run
    if run.status == 'failed' and run.artifacts.get('testcase_ids'):
        logger.warning(f'Pipeline {run.id} 已存在产物，跳过重复执行')
        return run

    # 页面识别流水线：项目还没配 UI 基础 URL 时，用输入的 target_url 回填，
    # 避免用例生成后「启动自动化编排」被环境校验卡死（配置死路）
    if run.source == 'ai_recognition':
        _maybe_backfill_ui_base_url(run)

    # 执行期后台心跳（见 _beat_loop docstring）：Stage1 浏览器探索 + writer 生成
    # 可达 40 分钟以上且全程无阶段边界，缺心跳会被 mark_zombie_runs 误杀。
    # 线程以 DB 终态为退出条件（_heartbeat_tick），任何收尾路径都无需显式清理。
    threading.Thread(
        target=_beat_loop, args=(run,),
        name=f'pipeline-heartbeat-{run.pk}', daemon=True,
    ).start()

    cfg = run.input_config
    # 提前初始化，避免 auto_review=False 时下方 logger 引用未赋值变量
    api_scan_cfg = (run.input_config or {}).get('api_scan') or {}
    run.started_at = timezone.now()

    # 运行启动日志（重跑时 stage_logs 已被清空，故空才记，避免重复"启动"）
    if not run.stage_logs:
        append_stage_log(run, f'流水线启动：{run.name}', 'info')

    # ── Stage 0: 前置检查 ──
    # 先落一次运行态再检查：tasks.run_pipeline_phase1 的失败兜底只覆盖运行态
    # （analyzing..reviewing），status 仍为 created/queued 时在此抛异常，run 会
    # 静默卡在「已创建」而不会被标 failed。
    run.status = 'analyzing'
    run.current_stage = '前置检查'
    run.save()

    try:
        writer_model, writer_prompt = _resolve_writer_configs()
        append_stage_log(run, '前置检查通过：已加载 writer 模型与提示词配置', 'info')

        # 接口分析阶段的模型配置也必须在前置检查拦住：api_scan 启用时 Stage 4 必然
        # 执行，若拖到那时才发现配置缺失，前面的需求分析 + 浏览器探索 + UI 用例生成
        # （实测单条流水线可达 40 分钟以上）全部白跑。
        if api_scan_cfg.get('enabled'):
            from apps.api_testing.services import _resolve_api_analysis_config
            if not _resolve_api_analysis_config():
                raise RuntimeError(
                    '流水线前置条件缺失：没有可用的接口分析模型配置。'
                    '请在「AI 配置中心」激活 writer（或 reviewer）角色的模型，'
                    '或在「接口自动化 → AI 服务配置」中激活 description 角色。'
                )
            append_stage_log(run, '前置检查通过：已加载接口分析模型配置', 'info')
    except RuntimeError as exc:
        # 前置检查失败在此自行收口，不依赖 Celery 任务的失败兜底——
        # 直接调用路径（测试 / 同步执行）没有外层兜底，run 会卡在运行态。
        # 前端步骤条没有「前置检查」这一格，失败归到第一步「需求分析」。
        _fail_run(run, 'analyzing', str(exc))
        raise

    # ── Stage 1: 需求分析（幂等复用 task） ──
    _check_cancelled(run)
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
        # 2026-11-23：页面识别模式把已加密落库的登录凭据解密后在内存中传给 Stage1，
        # 让需求分析阶段的 browser agent 能先登录再读业务页面，而非只看到登录表单。
        # 探索阶段（Stage2）复用同一份 credentials_enc，这里只是提前到 Stage1 使用。
        stage1_credentials = {}
        if task.task_type == 'ai_recognition':
            # 与 Stage2 同优先级：运行时入参优先，否则用落库密文解密。
            stage1_credentials = api_credentials or {}
            if not stage1_credentials:
                _stage1_api_scan = (run.input_config or {}).get('api_scan') or {}
                _stage1_enc = _stage1_api_scan.get('credentials_enc')
                if _stage1_enc:
                    stage1_credentials = _decrypt_credentials(_stage1_enc) or {}
        _run_generation(task, usage_holder=usage_a, credentials=stage1_credentials)
    if task.status != 'completed':
        raise RuntimeError(task.error_message or '需求生成未完成')
    usage_a['model'] = writer_model.model_name

    run.artifacts['requirement_task_id'] = task.task_id
    run.progress = 30
    append_stage_log(run, '需求分析完成', 'success')
    run.save()

    # ── Stage 1.5: 业务模型提取（2026-11-23，无条件；失败只警告不阻断） ──
    # text 模式从 requirement_text 提取；ai_recognition 模式 requirement_text 恒为 0，
    # 改用 _run_generation 暂存在 generation_log 的结构化页面内容。
    # 产物写 run.artifacts['business_model']，供第二批用例与跨页 UI 用例使用。
    _extract_and_store_business_model(run, task)

    # ── Stage 2: 写用例（含步骤，幂等 + 事务） ──
    _check_cancelled(run)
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

        _check_cancelled(run)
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

        # ── Stage 3.2: 页面图聚合（2026-11-23，仅探索模式）──
        # 纯代码聚合快照出边，零 LLM 调用；合并进 Stage 1.5 的业务模型。
        # 从 artifacts 读而非局部变量：swagger 策略不产生 page_snapshots 局部变量。
        _merge_page_graph_into_business_model(run, run.artifacts.get('page_snapshots') or [])

        # ── Stage 3.25: 基于快照业务语义补提取（2026-11-23 Bug3 修复）──
        # Stage 1.5 时快照尚未产生：ai_recognition 模式（财务系统）当时只有
        # 登录页内容，提取出的全是「登录校验」通用规则。快照出来后 title /
        # 按钮文本 / 导航链接才是真实业务素材（登记实收/去催收/资金台账），
        # 这里补一次 LLM 提取，合并进业务模型供第二批用例使用。
        _extract_business_model_from_snapshots_stage(run, task)

        # ── Stage 3.3: 第二批业务深度用例（基于完整业务模型）──
        # 不重排阶段：首批已落库，这里只补充业务规则/状态流转/跨页流。
        # 提取或生成失败只 warning，不阻断后续 UI 用例与接口分析。
        business_case_ids = run.artifacts.get('business_case_ids') or []
        if not business_case_ids:
            _generate_business_cases_from_model(run, task)

        # ── Stage 3.5: UI 用例生成（基于浏览器探索的页面快照，第二批）──
        # 仅当浏览器探索真正采集到页面快照时才生成；swagger 策略无页面快照则跳过。
        # 幂等：已存在 ui_case_ids（重跑且已生成过）则跳过，避免重复落库。
        ui_case_ids = run.artifacts.get('ui_case_ids') or []
        if page_snapshot_count > 0 and not ui_case_ids:
            _check_cancelled(run)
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
                # 统一前缀：_generate_ui_cases_* 抛出的异常自带前缀，其他异常
                # （事务/取消等）不带，两路归一，避免「失败：失败：」双前缀。
                msg = str(exc)
                if not msg.startswith('UI 用例生成失败'):
                    msg = f'UI 用例生成失败：{msg}'
                _fail_run(run, 'generating_ui_cases', msg)
                raise RuntimeError(msg) from exc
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
            _check_cancelled(run)
            run.status = 'api_analyzing'
            run.current_stage = '接口分析中'
            run.progress = 75
            append_stage_log(run, f'开始 AI 接口分析（{len(api_ids)} 个接口）', 'info')
            run.save()
            from apps.api_testing.services import analyze_api_requests
            usage_b = {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}
            # 兜底：analyze_api_requests 正常路径内部已捕获异常并返回 failed=True，
            # 但配置解析/DB 写入等意外异常仍可能冒出。若不接住，run 会停在
            # api_analyzing 且无 error_message（其他阶段都有同类兜底）。
            try:
                api_res = analyze_api_requests(
                    api_ids, api_scan_cfg.get('instruction', ''), usage_holder=usage_b)
            except Exception as exc:
                _fail_run(run, 'api_analyzing', f'AI 接口分析异常：{exc}')
                raise RuntimeError(f'AI 接口分析异常：{exc}') from exc
            # 失败不降级（用户铁律）：LLM 调用失败或配置缺失时整条流水线失败，
            # 不再静默走 completed。analyze_api_requests 保证不覆盖原始 description。
            if api_res.get('failed'):
                _fail_run(run, 'api_analyzing',
                          f'AI 接口分析失败：{api_res.get("reason", "LLM 调用失败")}')
                raise RuntimeError(run.error_message)
            if api_res.get('skipped'):
                _fail_run(run, 'api_analyzing',
                          f'AI 接口分析未执行：{api_res.get("reason", "配置缺失")}')
                raise RuntimeError(run.error_message)

        run.artifacts.update({
            'api_request_count': request_count,
            'login_detected': login_detected,
            'api_collection_id': collection.id if collection else None,
            'api_analyzed_count': len(api_ids),
            'api_scan_strategy': strategy,
            'page_snapshot_count': page_snapshot_count,
        })

    # ── Stage 4.5: 第二批业务用例兜底（纯 text 模式走这里；探索模式已在 Stage 3.3 生成）──
    # 幂等键 business_case_ids 保证两种模式都只生成一次。
    business_case_ids = run.artifacts.get('business_case_ids') or []
    if not business_case_ids:
        _generate_business_cases_from_model(run, task)
        business_case_ids = run.artifacts.get('business_case_ids') or []

    # ── Stage 5: 评审自动通过（移至浏览器探索 + 接口分析之后）──
    auto_review = run.options.get('auto_review', True)
    if auto_review:
        _check_cancelled(run)
        run.status = 'reviewing'
        run.current_stage = '评审中'
        run.progress = 90
        append_stage_log(run, '开始自动评审', 'info')
        run.save()

        if not run.artifacts.get('review_id'):
            # 2026-11-23：第二批业务深度用例并入评审，否则其质量无法被验收指标观测。
            review_case_ids = list(dict.fromkeys(
                list(testcase_ids) + list(business_case_ids)
            ))
            with transaction.atomic():
                review = _auto_review(review_case_ids, run)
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
    # 接口分析：与 A/C 位点口径统一——仅在确实产生 token 时展示该段。
    # 此前 usage_b 无条件初始化为全 0 字典，失败/跳过时仍显示一条 0-token 段。
    if api_scan_cfg.get('enabled') and usage_b and (usage_b.get('total_tokens') or 0) > 0:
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
    # 复活竞态防护：执行期间 run 可能已被外部改判 failed（mark_zombie_runs 回收 /
    # 强制终止兜底落库）。worker 无视外部终态硬写 completed 会把用户已看到的失败
    # “复活”，前端状态来回跳。检测到外部 failed 时保留该状态并停止收尾。
    _external_status = None
    try:
        _external_status = (PipelineRun.objects.filter(pk=run.pk)
                            .values_list('status', flat=True).first())
    except Exception as e:  # noqa: BLE001
        logger.warning(f'收尾前读取外部状态失败（继续正常收尾）: {e}')
    if _external_status == 'failed':
        logger.warning(
            f'Pipeline {run.id} 执行期间已被外部改判 failed（僵尸回收或强制终止），'
            '不覆盖为 completed；已产出的用例保留，详情见 artifacts。')
        return run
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
