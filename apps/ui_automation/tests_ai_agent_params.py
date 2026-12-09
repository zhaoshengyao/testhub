"""
回归测试：AI 智能模式执行链路的参数透传与浏览器配置构建

背景（2026-10-12 修复）：
1. `ai_base.py::BaseBrowserAgent.run_task()` 构造 Agent 时引用了从未赋值的
   `browser_profile`（类里 `_create_browser_profile()` 存在但无调用点）
   → AI 智能模式在"分析完成、开始执行"时抛
   `NameError: name 'browser_profile' is not defined`。
2. `ai_agent.py::BrowserAgent.__init__` 先给 self 赋值、再调 `super().__init__()`，
   被基类默认值 `enable_gif=True` / `case_name=None` 静默覆盖
   → 前端"GIF 录制"开关实际失效（永远录制），case_name 永远被重置为 "Adhoc Task"。

这两个缺口都不会让别的测试变红，只会让 AI 智能模式在真实运行时失败，
因此这里做**定向回归**（不落库、不联网）。
"""

import os as _os

# 环境适配（2026-12-08）：代理工具（Clash 等）会把 `[::1]` 写进 NO_PROXY，
# httpx 构造 URLPattern 时解析 `*[::1]` 报 InvalidURL: ':1]'，
# 导致 BrowserAgent→ChatOpenAI 的 httpx client 构造失败。
# 代理工具注入的值无法在宿主层面修改，这里在进程内清理非法项。
for _key in ("NO_PROXY", "no_proxy"):
    _val = _os.environ.get(_key, "")
    if "[::1]" in _val:
        _os.environ[_key] = ",".join(x for x in _val.split(",") if x != "[::1]")

from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.requirement_analysis.models import AIModelConfig


def _fake_model_config():
    return SimpleNamespace(
        api_key='dummy-key',
        base_url='http://127.0.0.1:9/v1',
        model_name='glm-4-flash',
        model_type='openai',
        temperature=0.0,
    )


class BrowserAgentParamPassthroughTests(SimpleTestCase):
    """BrowserAgent 必须把 enable_gif / case_name 透传给基类，不得被基类默认值覆盖。"""

    def _build(self, **kwargs):
        from apps.ui_automation.ai_agent import BrowserAgent

        with patch.object(AIModelConfig, 'objects') as mgr:
            mgr.filter.return_value.first.return_value = _fake_model_config()
            return BrowserAgent(**kwargs)

    def test_enable_gif_false_is_preserved(self):
        agent = self._build(enable_gif=False, case_name='关闭录制')
        self.assertFalse(agent.enable_gif)
        self.assertEqual(agent.case_name, '关闭录制')

    def test_enable_gif_true_is_preserved(self):
        agent = self._build(enable_gif=True, case_name='开启录制')
        self.assertTrue(agent.enable_gif)
        self.assertEqual(agent.case_name, '开启录制')

    def test_defaults_unchanged(self):
        agent = self._build()
        self.assertTrue(agent.enable_gif)
        self.assertEqual(agent.case_name, 'Adhoc Task')

    def test_generate_gif_follows_switch(self):
        """run_task 里 Agent(generate_gif=self.enable_gif)，开关必须真的传下去。"""
        import inspect

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        self.assertIn('generate_gif=self.enable_gif', src)

    def test_run_task_builds_browser_profile_before_agent(self):
        """源码级断言：构造 Agent 之前必须先构建 browser_profile（防 NameError 回归）。"""
        import inspect

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        create_pos = src.index('browser_profile = self._create_browser_profile()')
        use_pos = src.index('browser_profile=browser_profile')
        self.assertLess(create_pos, use_pos)


class ProcessGifRecordingTests(SimpleTestCase):
    """enable_gif=False 时不得去磁盘找 GIF，也不得保留旧的 gif_path。"""

    def test_skips_and_clears_when_disabled(self):
        from apps.ui_automation.ai_execution_helpers import process_gif_recording

        record = SimpleNamespace(gif_path='media/ai_recording/stale.gif')
        process_gif_recording(record, enable_gif=False)
        self.assertIsNone(record.gif_path)

    def test_accepts_positional_call_compat(self):
        """保持单参数调用兼容（enable_gif 默认 True）。"""
        import inspect

        from apps.ui_automation.ai_execution_helpers import process_gif_recording

        params = inspect.signature(process_gif_recording).parameters
        self.assertEqual(list(params)[0], 'execution_record')
        self.assertTrue(params['enable_gif'].default)


def _build_agent():
    from apps.ui_automation.ai_agent import BrowserAgent

    with patch.object(AIModelConfig, 'objects') as mgr:
        mgr.filter.return_value.first.return_value = _fake_model_config()
        return BrowserAgent()


class AnalyzeTaskGranularityTests(SimpleTestCase):
    """
    任务拆分粒度回归：模型把多行编号步骤合并成一个元素时，必须二次拆分。

    事故（2026-10-12）：用户输入 4 个编号步骤，模型返回 1 个合并元素
    → 任务明细只有 1 条，一次 goto + auto-mark 就全绿，"实际没做却打勾"。
    """

    MERGED = '["1.访问http://192.168.2.68:6089/\\n2.输入用户名admin\\n3.输入密码admin123\\n4.点击登录"]'

    def _run_analyze(self, content, task_description):
        import asyncio
        from unittest.mock import AsyncMock

        agent = _build_agent()
        agent.llm.ainvoke = AsyncMock(return_value=SimpleNamespace(content=content))
        return asyncio.run(agent.analyze_task(task_description))

    def test_merged_multiline_element_is_split(self):
        tasks = self._run_analyze(self.MERGED, '1.访问http://x\n2.输入用户名admin\n3.输入密码admin123\n4.点击登录')
        self.assertEqual(len(tasks), 4)
        self.assertEqual([t['id'] for t in tasks], [1, 2, 3, 4])
        self.assertTrue(all(t['status'] == 'pending' for t in tasks))
        self.assertEqual(tasks[1]['description'], '输入用户名admin')

    def test_fallback_fewer_steps_than_numbered_input(self):
        """模型丢步骤只返回 1 条时，回退为按用户输入的编号行逐条拆分。"""
        tasks = self._run_analyze(
            '["访问目标网站并登录"]',
            '1.访问http://x\n2.输入用户名admin\n3.输入密码admin123\n4.点击登录')
        self.assertEqual(len(tasks), 4)
        self.assertEqual(tasks[3]['description'], '点击登录')

    def test_json_parse_failure_falls_back_to_input_lines(self):
        tasks = self._run_analyze('不是JSON', '1.访问http://x\n2.点击登录')
        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[0]['description'], '访问http://x')
        self.assertEqual(tasks[1]['description'], '点击登录')


class FormatActionVisibilityTests(SimpleTestCase):
    """mark_task_complete / done 必须在执行日志里可见，不得出现空 "执行: " 行。"""

    def test_mark_task_complete_is_visible(self):
        agent = _build_agent()

        class _P:
            def model_dump(self):
                return {'mark_task_complete': {'task_id': 2, 'status': 'completed'}}

        text = agent._format_action(_P())
        self.assertIn('任务2', text)
        self.assertTrue(text.strip())

    def test_done_with_text_is_visible(self):
        agent = _build_agent()

        class _P:
            def model_dump(self):
                return {'done': {'success': True, 'text': 'Finished'}}

        text = agent._format_action(_P())
        self.assertIn('结束', text)
        self.assertIn('Finished', text)


class FinalStatusHonestyTests(SimpleTestCase):
    """
    收尾判定回归（2026-11-16 id=7 事故）。

    旧逻辑：planned 全 completed（可能来自自动补标）→ passed。
    新逻辑：必须同时有真实步骤 + 显式 mark_task_complete 或 done(success=True)。
    """

    def _decide(self, planned, *, steps=1, explicit=(), done=None):
        from apps.ui_automation.ai_execution_helpers import decide_execution_status
        return decide_execution_status(planned, step_count=steps,
                                       explicit_task_ids=explicit, done_success=done)

    def test_auto_marked_only_task_cannot_pass(self):
        """事故复现：1 个合并任务被自动补标 + 13 步真实操作，仍必须判失败。"""
        status, reason = self._decide(
            [{'id': 1, 'description': '登录并建项目并提交申请', 'status': 'completed'}],
            steps=13)
        self.assertEqual(status, 'failed')
        self.assertIn('自动补标', reason)

    def test_pending_task_fails_with_detail(self):
        status, reason = self._decide([
            {'id': 1, 'description': '打开首页', 'status': 'completed'},
            {'id': 2, 'description': '提交申请', 'status': 'pending'},
        ], steps=6)
        self.assertEqual(status, 'failed')
        self.assertIn('个规划任务未完成', reason)
        self.assertIn('判定为失败', reason)
        self.assertIn('提交申请', reason)

    def test_explicit_completion_passes(self):
        status, _ = self._decide(
            [{'id': 1, 'description': '打开首页', 'status': 'completed'}],
            steps=3, explicit=[1])
        self.assertEqual(status, 'passed')

    def test_done_success_covers_auto_marked_tasks(self):
        status, _ = self._decide(
            [{'id': 1, 'description': '打开首页', 'status': 'completed'}],
            steps=3, done=True)
        self.assertEqual(status, 'passed')

    def test_done_failure_always_fails(self):
        status, reason = self._decide(
            [{'id': 1, 'description': '打开首页', 'status': 'completed'}],
            steps=3, explicit=[1], done=False)
        self.assertEqual(status, 'failed')
        self.assertIn('done success=False', reason)

    def test_merged_big_task_never_passes(self):
        """2026-11-16 id=7 真实形态：合并任务 + 一次显式勾选，也判失败。"""
        status, reason = self._decide(
            [{'id': 1, 'description': (
                '登录并建项目\n建议步骤：\n1. 打开首页\n2. 登录\n3. 进入项目列表\n'
                '4. 创建项目\n5. 提交申请'), 'status': 'completed'}],
            steps=13, explicit=[1])
        self.assertEqual(status, 'failed')
        self.assertIn('合并大任务', reason)

    def test_zero_steps_never_passes(self):
        status, reason = self._decide(
            [{'id': 1, 'description': '打开首页', 'status': 'completed'}],
            steps=0, explicit=[1], done=True)
        self.assertEqual(status, 'failed')
        self.assertIn('未产生任何真实执行步骤', reason)

    def test_stopped_is_reported_as_stopped(self):
        from apps.ui_automation.ai_execution_helpers import decide_execution_status
        status, _ = decide_execution_status([], step_count=3, stopped=True)
        self.assertEqual(status, 'stopped')

    def test_finalizer_uses_decision_helper_and_no_auto_mark(self):
        import inspect
        from apps.ui_automation import ai_execution_helpers

        src = inspect.getsource(ai_execution_helpers.run_ai_execution_task)
        self.assertIn('decide_execution_status(', src)
        self.assertNotIn('auto_mark_completed_tasks(', src,
                         '收尾不得再把 pending 补标为 completed')
        self.assertIn('history_items(history)', src)


class HistoryEvidenceTests(SimpleTestCase):
    """browser-use 0.10.1 的历史结构与步骤落库回归。"""

    def _action(self, payload):
        class _A:
            def model_dump(self):
                return payload
        return _A()

    def _history(self):
        from types import SimpleNamespace

        step1 = SimpleNamespace(
            model_output=SimpleNamespace(
                action=[self._action({'go_to_url': {'url': 'https://example.com/'}})],
                thinking='打开首页'),
            result=[SimpleNamespace(error=None, extracted_content='ok')],
            state=SimpleNamespace(url='https://example.com/', title='Home'),
        )
        step2 = SimpleNamespace(
            model_output=SimpleNamespace(
                action=[self._action({'mark_task_complete': {'task_id': 2}}),
                        self._action({'done': {'success': False, 'text': '未完成'}})],
                thinking=''),
            result=[],
            state=None,
        )

        class _H:
            history = [step1, step2]
        return _H()

    def test_history_items_reads_history_not_steps(self):
        from apps.ui_automation.ai_execution_helpers import history_items
        self.assertEqual(len(history_items(self._history())), 2)

    def test_inspect_history_signals(self):
        from apps.ui_automation.ai_execution_helpers import inspect_history_signals
        signals = inspect_history_signals(self._history())
        self.assertEqual(signals['explicit_task_ids'], {2})
        self.assertIs(signals['done_success'], False)
        self.assertTrue(signals['done_seen'])
        self.assertEqual(signals['step_count'], 2)

    def test_extract_step_info_is_readable(self):
        from apps.ui_automation.views import extract_step_info
        first = extract_step_info(self._history().history[0], 1)
        self.assertEqual(first['step_number'], 1)
        self.assertIn('访问: https://example.com/', first['action'])
        self.assertEqual(first['thinking'], '打开首页')
        self.assertEqual(first['url'], 'https://example.com/')
        second = extract_step_info(self._history().history[1], 2)
        self.assertIn('标记任务2完成', second['action'])
        self.assertIn('结束[失败]', second['action'])


class PlanGranularityFromP2Tests(SimpleTestCase):
    """自然语言入口生成的"计划大段文本"也必须拆成逐条编号任务。"""

    PLAN = (
        '测试登录系统后，在项目列表中创建项目并发起提交申请。\n'
        '起始 URL：https://example.com/\n'
        '关注点：\n- 登录功能\n- 提交申请\n'
        '建议步骤：\n'
        '1. 打开系统首页 https://example.com/\n'
        '2. 使用账号 wangfang 登录系统\n'
        '3. 进入项目列表页面\n'
        '4. 点击创建项目按钮并保存\n'
        '5. 在新建的项目中发起提交申请'
    )

    def test_llm_merged_blob_yields_numbered_tasks(self):
        import asyncio
        from unittest.mock import AsyncMock
        import json

        agent = _build_agent()
        agent.llm.ainvoke = AsyncMock(return_value=SimpleNamespace(
            content=json.dumps([self.PLAN], ensure_ascii=False)))
        tasks = asyncio.run(agent.analyze_task(self.PLAN))
        self.assertEqual(len(tasks), 5)
        self.assertEqual([t['id'] for t in tasks], [1, 2, 3, 4, 5])
        self.assertEqual(tasks[4]['description'], '在新建的项目中发起提交申请')

    def test_llm_exception_still_splits_numbered_tasks(self):
        import asyncio
        from unittest.mock import AsyncMock

        agent = _build_agent()
        agent.llm.ainvoke = AsyncMock(side_effect=RuntimeError('gateway down'))
        tasks = asyncio.run(agent.analyze_task(self.PLAN))
        self.assertEqual(len(tasks), 5)
        self.assertTrue(all(t['status'] == 'pending' for t in tasks))


class TruncatedJsonSalvageTests(SimpleTestCase):
    """网关截断响应的 JSON 抢救（2026-10-14：24 次截断 / 11 次 NoneType 错误）。"""

    def test_complete_json_passes_through(self):
        from apps.ui_automation.ai_base import _salvage_truncated_json
        raw = '{"thinking": "ok", "action": [{"click": {"index": 5}}]}'
        self.assertEqual(_salvage_truncated_json(raw)['thinking'], 'ok')

    def test_truncated_string_is_dropped(self):
        """字符串中途被切断：丢弃残尾，保留其前已完整的字段。"""
        from apps.ui_automation.ai_base import _salvage_truncated_json
        raw = '{"thinking": "done", "memory": "用户要求探索页面，当前页面包含'
        out = _salvage_truncated_json(raw)
        self.assertIsNotNone(out)
        self.assertEqual(out.get('thinking'), 'done')
        self.assertNotIn('memory', out, '未完成字段应被丢弃')

    def test_truncated_after_full_field_keeps_it(self):
        from apps.ui_automation.ai_base import _salvage_truncated_json
        raw = '{"thinking": "done", "next_goal": "click butt'
        out = _salvage_truncated_json(raw)
        self.assertEqual(out['thinking'], 'done')

    def test_nested_brackets_closed(self):
        from apps.ui_automation.ai_base import _salvage_truncated_json
        raw = '{"thinking": "x", "action": [{"click": {"index": 3}'
        out = _salvage_truncated_json(raw)
        self.assertIsInstance(out.get('action'), list)

    def test_code_fence_stripped(self):
        from apps.ui_automation.ai_base import _strip_code_fence
        self.assertEqual(_strip_code_fence('```json\n{"a": 1}\n```'), '{"a": 1}')

    def test_unrecoverable_returns_none(self):
        from apps.ui_automation.ai_base import _salvage_truncated_json
        self.assertIsNone(_salvage_truncated_json('没有 JSON'))
        self.assertIsNone(_salvage_truncated_json(''))


class GatewayDegradedResponseTests(SimpleTestCase):
    """
    网关降级响应的兜底（2026-10-14 流水线连续第三次失败）。

    内网共享网关（new-api + Qwen3.8-27B-FP8）在高压/限流时段会返回：
    a) completion_tokens>0 但 content 为空（秒回）；b) HTTP 429；
    c) 长字符串中途截断。三者都**不是**模型 thinking 模式所致（实测 <arg_key:6124c78e>
    与 chat_template_kwargs 均无效，网关空闲时连续请求 5/5 正常）。
    代码侧只能兜底：空响应与 429 退避重试，截断则抢救。
    """

    def _make_self(self, ainvoke):
        from apps.ui_automation import ai_base
        return SimpleNamespace(
            llm=SimpleNamespace(ainvoke=ainvoke),
            AgentOutput=ai_base.AgentOutput,
            settings=SimpleNamespace(max_actions_per_step=10),
            _task_was_done=False,
        )

    def test_empty_content_is_retried_until_non_empty(self):
        import asyncio
        from unittest.mock import AsyncMock
        from apps.ui_automation import ai_base

        calls = {'n': 0}

        async def fake_ainvoke(messages, **kwargs):
            calls['n'] += 1
            if calls['n'] < 3:
                return SimpleNamespace(content='')  # Qwen3 thinking 丢弃内容
            return SimpleNamespace(content='{"thinking": "ok", "action": []}')

        with patch.object(ai_base.asyncio, 'sleep', new=AsyncMock()):
            result = asyncio.run(
                ai_base._patched_get_model_output(self._make_self(fake_ainvoke), [])
            )
        self.assertEqual(calls['n'], 3, '空 content 必须重试，不得让整步作废')
        self.assertIsNotNone(result)

    def test_timeout_is_not_retried(self):
        """超时不重试：底层请求不取消，重试=请求堆积（2026-10-13 事故）。"""
        import asyncio
        from apps.ui_automation import ai_base

        calls = {'n': 0}

        async def timeout_ainvoke(messages, **kwargs):
            calls['n'] += 1
            raise asyncio.TimeoutError()

        with self.assertRaises(asyncio.TimeoutError):
            asyncio.run(
                ai_base._patched_get_model_output(self._make_self(timeout_ainvoke), [])
            )
        self.assertEqual(calls['n'], 1, '超时后不得重试（避免未取消请求堆积打满网关）')

    def test_rate_limit_429_is_retried(self):
        """429 是可恢复的限流：必须退避重试，不得直接判死整步。"""
        import asyncio
        from unittest.mock import AsyncMock
        from apps.ui_automation import ai_base

        calls = {'n': 0}

        async def limited_ainvoke(messages, **kwargs):
            calls['n'] += 1
            if calls['n'] == 1:
                raise RuntimeError('HTTP 429 Too Many Requests')
            return SimpleNamespace(content='{"thinking": "ok", "action": []}')

        with patch.object(ai_base.asyncio, 'sleep', new=AsyncMock()):
            result = asyncio.run(
                ai_base._patched_get_model_output(self._make_self(limited_ainvoke), [])
            )
        self.assertEqual(calls['n'], 2, '429 必须退避重试')
        self.assertIsNotNone(result)

    def test_rate_limit_detection(self):
        from apps.ui_automation.ai_base import _is_rate_limit_error
        self.assertTrue(_is_rate_limit_error(RuntimeError('HTTP 429 Too Many Requests')))
        self.assertTrue(_is_rate_limit_error(RuntimeError('Rate limit exceeded')))
        self.assertFalse(_is_rate_limit_error(RuntimeError('HTTP 500 internal')))


class LlmTimeoutBudgetTests(SimpleTestCase):
    """
    AI 流水线 LLM 超时预算回归（2026-10-13 两次流水线连续失败的根因修复）。

    锁死五件事，防止被"优化"回去：
    1. Agent 的 llm_timeout / step_timeout / max_failures 必须留足余量——
       内网共享网关（new-api + Qwen3.8-27B-FP8）实测生成仅 ~16 tok/s、
       正常步已 13~23s，60s 预算下一次服务端波动就连续穿底，2 连败即判死整个 run；
    2. step_timeout 必须大于 llm_timeout（一步 = LLM 调用 + 动作执行），
       否则慢步会被 step 超时误杀，报出与 LLM 无关的错；
    3. ChatOpenAI 必须带 max_tokens 输出上限（防模型写超长 memory 拖爆单次生成）；
    4. access_and_analyze_page 必须把 should_stop 传给 run_full_process_sync，
       且不得回退到 with ThreadPoolExecutor()——其 __exit__ 的 shutdown(wait=True)
       会无限期等待代理线程自然结束，外层 wait_for 到点后代理仍继续跑并继续烧
       LLM 调用（"盖子刹不停车"）；pipeline 外层 wait_for 必须引用同一预算常量；
    5. auto-fix 分支调用 callback 前必须判空（callback=None 时
       'NoneType' object is not callable，自动补标全部静默丢失）。
    """

    def test_agent_timeout_budget_is_generous(self):
        import inspect

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        self.assertIn('llm_timeout=240', src)
        self.assertIn('max_failures=5', src)

    def test_step_timeout_exceeds_llm_timeout(self):
        import inspect
        import re

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        llm_t = int(re.search(r'llm_timeout=(\d+)', src).group(1))
        step_t = int(re.search(r'step_timeout=(\d+)', src).group(1))
        self.assertGreater(step_t, llm_t,
                           'step_timeout 必须大于 llm_timeout，否则慢步被 step 超时误杀')

    def test_chatopenai_max_tokens_must_not_truncate_real_output(self):
        """max_tokens 不得小于模型真实输出量，否则每一步都被 finish_reason=length 整齐切断。

        2026-10-14 事故：设为 1536，而模型真实需要 ~1729 token（实测 finish_reason=stop
        时 completion_tokens=1729），导致 Step12 起连续 5 步全部 JSON 语法残缺、整步作废，
        最终外层 960s 预算耗尽。这里锁死下限，防止再被"为了防长输出"调小。
        """
        import inspect
        import re

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base.BaseBrowserAgent.__init__)
        m = re.search(r'max_tokens=(\d+)', src)
        self.assertIsNotNone(m, 'ChatOpenAI 必须显式设置 max_tokens')
        cap = int(m.group(1))
        self.assertGreaterEqual(cap, 3072,
                                f'max_tokens={cap} 过小：模型实测真实输出 1729 token，'
                                '调小会稳定触发 finish_reason=length 截断')

    def test_truncation_by_max_tokens_is_detected(self):
        """被 max_tokens 切断时必须能识别出来（否则会被误判成『模型乱输出』）。"""
        from apps.ui_automation.ai_base import _is_truncated_by_max_tokens

        class _Resp:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        self.assertTrue(_is_truncated_by_max_tokens(
            _Resp(response_metadata={'finish_reason': 'length'})))
        self.assertTrue(_is_truncated_by_max_tokens(
            _Resp(additional_kwargs={'finish_reason': 'length'})))
        self.assertFalse(_is_truncated_by_max_tokens(
            _Resp(response_metadata={'finish_reason': 'stop'})))
        self.assertFalse(_is_truncated_by_max_tokens(_Resp()))

    def test_truncation_logs_explicit_error(self):
        """补丁必须在解析前检测截断并打明确日志，别让后人往错误方向排查。"""
        import inspect

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base._patched_get_model_output)
        self.assertIn('_is_truncated_by_max_tokens(response)', src)
        self.assertIn('finish_reason=length', src)

    def test_exploration_budget_shared_with_pipeline(self):
        import inspect

        from apps.requirement_analysis import services as ra_services
        from apps.pipeline import services as pipe_services

        ra_src = inspect.getsource(ra_services)
        pipe_src = inspect.getsource(pipe_services._run_generation)
        self.assertIn('BROWSER_EXPLORATION_TIME_BUDGET_SECONDS = 900', ra_src)
        self.assertIn('timeout=BROWSER_EXPLORATION_TIME_BUDGET_SECONDS + 60', pipe_src,
                      'pipeline 外层 wait_for 必须引用同一预算常量，不得各写各的')

    def test_access_and_analyze_page_wires_should_stop(self):
        import inspect

        from apps.requirement_analysis import services as ra_services

        src = inspect.getsource(ra_services.AIService.access_and_analyze_page)
        self.assertIn('should_stop=lambda: time.monotonic() >= deadline', src)
        self.assertIn('executor.shutdown(wait=True)', src)
        self.assertNotIn('with concurrent.futures.ThreadPoolExecutor()', src,
                         'with 块的 __exit__ 会无限等待代理线程，使外层取消失效')

    def test_autofix_callback_guarded(self):
        import inspect

        from apps.ui_automation import ai_base

        src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        self.assertNotIn('Auto-marking task', src,
                         '自动补标已在 2026-11-16 移除，不得再污染任务明细')
        self.assertIn("'source': 'explicit'", src)
        explicit_pos = src.index("'source': 'explicit'")
        guard_pos = src.rindex('if callback:', 0, explicit_pos)
        call_pos = src.index('callback(data)', explicit_pos)
        self.assertLess(guard_pos, explicit_pos)
        self.assertLess(explicit_pos, call_pos, '显式完成回调必须先判空再调用')

    def test_llm_patch_timeout_matches_agent_budget(self):
        """补丁内层 wait_for 的 timeout 必须与 Agent llm_timeout 对齐。

        2026-10-13 第二次失败（放到 240s 后仍然失败）的根因：Agent 构造参数
        放宽到 240s，但 _patched_get_model_output 里还写死 timeout=60.0 +
        max_retries=2——每次调用被切成 2×60s，且 wait_for 超时后底层 httpx
        请求不会取消（迟到 12s 的响应仍会触发 RawResponseLogger），重试又发
        新请求 → 未取消请求堆积打满内网网关，Step10 起彻底无响应。
        """
        import inspect
        import re

        from apps.ui_automation import ai_base

        patch_src = inspect.getsource(ai_base._patched_get_model_output)
        agent_src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        patch_t = int(re.search(r'timeout=(\d+)', patch_src).group(1))
        agent_t = int(re.search(r'llm_timeout=(\d+)', agent_src).group(1))
        self.assertEqual(patch_t, agent_t,
                         '补丁内层 timeout 必须与 Agent llm_timeout 一致，不得各写各的')
        # 超时不得重试（旧请求不取消，重试等于请求堆积），但空 content 必须重试
        timeout_pos = patch_src.index('TimeoutError')
        self.assertIn('break', patch_src[timeout_pos:timeout_pos + 400],
                      '超时分支必须 break，不得重试')
        self.assertIn('_MAX_LLM_ATTEMPTS', patch_src,
                      '空 content 必须有重试上限常量')


class StructuredPageContentTests(SimpleTestCase):
    """结构化页面内容回传回归（2026-11-23 业务深度优化 P0-1）。

    锁死：主路径抽 extracted_content（页面文本），兜底才是 str(history) 动作日志；
    且 run_full_process_sync 必须支持 return_structured 开关而不破坏旧调用方。
    """

    def test_extract_prefers_extracted_content(self):
        from apps.ui_automation.ai_agent import extract_structured_page_content

        history = SimpleNamespace(
            extracted_content=['单据编号：FK-001', '状态：待审批', ''],
            model_thoughts=[SimpleNamespace(memory='不该被用', next_goal='也不该被用')],
            final_result='状态：待审批',
        )
        out = extract_structured_page_content(history)
        self.assertIn('单据编号：FK-001', out['page_content'])
        self.assertIn('状态：待审批', out['page_content'])
        self.assertNotIn('不该被用', out['page_content'])
        self.assertEqual(out['extracted_count'], 3)
        self.assertEqual(out['summary'], '状态：待审批')

    def test_extract_falls_back_to_model_thoughts(self):
        from apps.ui_automation.ai_agent import extract_structured_page_content

        history = SimpleNamespace(
            extracted_content=[],
            model_thoughts=[SimpleNamespace(memory='当前页面是审批列表', next_goal='查看待审单据')],
            final_result=None,
        )
        out = extract_structured_page_content(history)
        self.assertIn('memory: 当前页面是审批列表', out['page_content'])
        self.assertIn('next_goal: 查看待审单据', out['page_content'])
        self.assertEqual(out['thought_count'], 1)

    def test_extract_tolerates_missing_fields_and_none(self):
        from apps.ui_automation.ai_agent import extract_structured_page_content

        self.assertEqual(extract_structured_page_content(None)['page_content'], '')
        out = extract_structured_page_content(SimpleNamespace())
        self.assertEqual(out['page_content'], '')

    def test_extract_supports_method_style_fields(self):
        """回归 2026-11-23 事故：真实 browser-use AgentHistoryList 的
        extracted_content/final_result/model_thoughts 是**方法**不是属性。
        此前实现直接 list(history.extracted_content) 抛
        'method' object is not iterable → 静默降级到动作日志，
        导致业务模型提取拿到的是导航日志。这里锁死方法形态可用。
        """
        from apps.ui_automation.ai_agent import extract_structured_page_content

        class _MethodStyleHistory:
            def extracted_content(self):
                return ['单据编号：FK-001', '状态：待审批']

            def model_thoughts(self):
                return []

            def final_result(self):
                return '状态：待审批'

        out = extract_structured_page_content(_MethodStyleHistory())
        self.assertIn('单据编号：FK-001', out['page_content'])
        self.assertIn('状态：待审批', out['page_content'])
        self.assertEqual(out['extracted_count'], 2)
        self.assertEqual(out['summary'], '状态：待审批')

    def test_real_browser_use_history_fields_are_methods(self):
        """钉死 browser-use 版本契约：字段确为方法（若升级为属性，本测试提示需复核 helper）。"""
        from browser_use.agent.views import AgentHistoryList

        h = AgentHistoryList(history=[], usage=None)
        for name in ('extracted_content', 'final_result', 'model_thoughts'):
            self.assertTrue(callable(getattr(h, name, None)),
                            f'{name} 应可调用；若版本变更请复核 _history_field')

    def test_run_full_process_sync_wires_return_structured(self):
        import inspect

        from apps.ui_automation import ai_agent

        src = inspect.getsource(ai_agent.run_full_process_sync)
        self.assertIn('return_structured=False', src, '必须保持向后兼容（默认不结构化）')
        self.assertIn('extract_structured_page_content(history', src)
        self.assertIn("page_texts=getattr(agent, 'page_texts', None)", src,
                      '批次5：必须把钩子采集的 page_texts 传给抽取函数')
        self.assertIn("structured['history'] = history", src, '必须保留原始 history 供兜底')

    def test_access_page_uses_structured_and_configurable_limit(self):
        import inspect

        from apps.requirement_analysis import services as ra_services

        src = inspect.getsource(ra_services.AIService.access_and_analyze_page)
        self.assertIn('return_structured=True', src)
        self.assertIn("AI_PAGE_CONTENT_LIMIT", src)
        self.assertIn('collect_page_text=True', src, '批次5：access_and_analyze_page 必须开启确定性正文采集')
        self.assertNotIn("result_str[:1000]", src, '不得再写死 1000 字动作日志截断')


class PageTextCaptureTests(SimpleTestCase):
    """批次5（2026-12-01）修法 A：确定性采集页面正文。

    根因：AgentHistory.state 没有 DOM 文本，extracted_content 只在 LLM 主动调 extract_content
    时才有，真实跑时几乎必然为空 → Stage 1.5 拿到的是 model_thoughts 的「Navigated/Typed/Clicked」
    动作日志 → business_model 0 规则/0 状态机。
    这里锁死：page_texts 优先于 extracted/thoughts；去重与单页截断；capture_page_text 对
    browser-use 的箭头函数契约与容错；collect_page_text 开关在整条链上透传。
    """

    def test_page_texts_take_precedence(self):
        from apps.ui_automation.ai_agent import extract_structured_page_content

        history = SimpleNamespace(
            extracted_content=['这是 extract_content 的旧文本'],
            model_thoughts=[SimpleNamespace(memory='Navigated to /login', next_goal='')],
            final_result=None,
        )
        page_texts = [
            {'url': 'http://fin/list', 'title': '合同台账', 'text': '合同编号\n状态：待审批'},
            {'url': 'http://fin/detail', 'title': '合同详情', 'text': '审批人：张三'},
        ]
        out = extract_structured_page_content(history, page_texts=page_texts)
        self.assertEqual(out['source'], 'page_texts')
        self.assertEqual(out['page_text_count'], 2)
        self.assertIn('【页面 http://fin/list】 合同台账', out['page_content'])
        self.assertIn('状态：待审批', out['page_content'])
        self.assertIn('【页面 http://fin/detail】 合同详情', out['page_content'])
        self.assertNotIn('extract_content 的旧文本', out['page_content'])
        self.assertNotIn('Navigated', out['page_content'])

    def test_page_texts_dedupe_and_cap(self):
        from apps.ui_automation.ai_agent import (
            AI_PAGE_TEXT_PER_PAGE_LIMIT, extract_structured_page_content,
        )

        long_text = '甲' * (AI_PAGE_TEXT_PER_PAGE_LIMIT + 500)
        page_texts = [
            {'url': 'u1', 'title': 't', 'text': '重复正文'},
            {'url': 'u1', 'title': 't', 'text': '重复正文'},
            {'url': 'u2', 'title': '', 'text': long_text},
            {'url': 'u3', 'title': '空文本', 'text': '   '},
            'not-a-dict',
        ]
        out = extract_structured_page_content(None, page_texts=page_texts)
        self.assertEqual(out['source'], 'page_texts')
        self.assertEqual(out['page_content'].count('重复正文'), 1, '同 URL 同文本应去重')
        self.assertIn('…（本页正文超长已截断）', out['page_content'])
        self.assertNotIn('空文本', out['page_content'])
        self.assertEqual(out['page_text_count'], 3, '空白文本与非法项不计入')

    def test_empty_page_texts_fall_back_to_extracted(self):
        from apps.ui_automation.ai_agent import extract_structured_page_content

        history = SimpleNamespace(
            extracted_content=['单据编号：FK-001'],
            model_thoughts=[SimpleNamespace(memory='不该被用', next_goal='')],
            final_result=None,
        )
        out = extract_structured_page_content(history, page_texts=[])
        self.assertEqual(out['source'], 'extracted')
        self.assertIn('单据编号：FK-001', out['page_content'])
        self.assertEqual(out['page_text_count'], 0)

    def test_source_field_for_thoughts_and_empty(self):
        from apps.ui_automation.ai_agent import extract_structured_page_content

        thoughts = SimpleNamespace(
            extracted_content=[],
            model_thoughts=[SimpleNamespace(memory='当前页面是审批列表', next_goal='查看待审单据')],
            final_result=None,
        )
        self.assertEqual(extract_structured_page_content(thoughts)['source'], 'thoughts')
        empty = extract_structured_page_content(SimpleNamespace())
        self.assertEqual(empty['source'], '')
        self.assertEqual(empty['page_content'], '')
        # history 为 None 且 page_texts 为空：早退，但仍带新字段
        self.assertEqual(extract_structured_page_content(None)['source'], '')

    def test_capture_page_text_helper(self):
        import asyncio

        from apps.ui_automation.ai_base import capture_page_text

        seen_js = []

        class _Page:
            async def get_url(self):
                return 'http://fin/list'

            async def get_title(self):
                return '合同台账'

            async def evaluate(self, js):
                seen_js.append(js)
                return '  合同编号\n状态：待审批  '

        class _Session:
            async def get_current_page(self):
                return _Page()

        agent = SimpleNamespace(browser_session=_Session())
        out = asyncio.run(capture_page_text(agent))
        self.assertEqual(out, {'url': 'http://fin/list', 'title': '合同台账',
                               'text': '合同编号\n状态：待审批'})
        self.assertEqual(len(seen_js), 1)
        # browser-use actor Page.evaluate 契约：必须是箭头函数字符串
        self.assertTrue(seen_js[0].strip().startswith('('), seen_js[0])
        self.assertIn('=>', seen_js[0])
        self.assertIn('innerText', seen_js[0])

    def test_capture_page_text_tolerates_failures(self):
        import asyncio

        from apps.ui_automation.ai_base import capture_page_text

        class _NoPageSession:
            async def get_current_page(self):
                return None

        class _BoomSession:
            async def get_current_page(self):
                raise RuntimeError('Target closed')

        class _EmptyPage:
            async def get_url(self):
                raise RuntimeError('navigating')

            async def get_title(self):
                return None

            async def evaluate(self, js):
                return ''

        class _EmptySession:
            async def get_current_page(self):
                return _EmptyPage()

        self.assertIsNone(asyncio.run(capture_page_text(SimpleNamespace())))
        self.assertIsNone(asyncio.run(capture_page_text(SimpleNamespace(browser_session=None))))
        self.assertIsNone(asyncio.run(capture_page_text(SimpleNamespace(browser_session=_NoPageSession()))))
        self.assertIsNone(asyncio.run(capture_page_text(SimpleNamespace(browser_session=_BoomSession()))))
        self.assertIsNone(asyncio.run(capture_page_text(SimpleNamespace(browser_session=_EmptySession()))),
                         '正文为空时返回 None，不产生空页头')

    def test_run_task_wires_collect_page_text(self):
        import inspect

        from apps.ui_automation import ai_base

        run_task_src = inspect.getsource(ai_base.BaseBrowserAgent.run_task)
        self.assertIn('collect_page_text=False', run_task_src, '默认关闭，旧调用方不受影响')
        self.assertIn('await capture_page_text(agent_instance)', run_task_src)
        self.assertIn('self.page_texts.append(captured)', run_task_src)
        # 采集必须在 should_stop / done 的 raise 之前，否则最后一步页面丢失
        capture_pos = run_task_src.index('await capture_page_text(agent_instance)')
        self.assertLess(capture_pos, run_task_src.index('raise KeyboardInterrupt("User requested stop")'))
        self.assertLess(capture_pos, run_task_src.index('raise KeyboardInterrupt("Done")'))

        full_src = inspect.getsource(ai_base.BaseBrowserAgent.run_full_process)
        self.assertIn('collect_page_text=collect_page_text', full_src, 'run_full_process 必须透传')

        init_src = inspect.getsource(ai_base.BaseBrowserAgent.__init__)
        self.assertIn('self.page_texts = []', init_src, '实例属性必须初始化，测试替身/子类可读')

    def test_run_full_process_sync_wires_collect_page_text(self):
        import inspect

        from apps.ui_automation import ai_agent

        src = inspect.getsource(ai_agent.run_full_process_sync)
        self.assertIn('collect_page_text=False', src, '默认关闭，旧调用方不受影响')
        self.assertIn('collect_page_text=collect_page_text', src, '必须透传到 run_full_process')
        self.assertIn("page_texts=getattr(agent, 'page_texts', None)", src)


class AccessPageCredentialInjectionTests(SimpleTestCase):
    """2026-11-23：页面识别模式下的登录凭据必须注入 agent 任务描述。

    现场问题：财务系统流水线 source=ai_recognition、requirement_text 为空，
    目标 URL 一打开就跳 /login；凭据只配在 api_scan.credentials_enc（Stage2 用），
    Stage1 的 browser agent 没拿到 → 只分析登录表单 → 29 条用例全是表层校验。
    这里锁死：有凭据时注入登录指令，无凭据时保持原任务描述，且账密不落产物。
    """

    def _run_access(self, credentials=None):
        """调用 access_and_analyze_page，捕获传给 run_full_process_sync 的任务描述。"""
        import asyncio

        from apps.requirement_analysis.services import AIService

        captured = {}

        def fake_sync(task_description, **kwargs):
            captured['task_description'] = task_description
            return {'page_content': '登录后读到的业务页面', 'summary': 'ok', 'extracted_count': 1}

        with patch('apps.ui_automation.ai_agent.run_full_process_sync', side_effect=fake_sync):
            result = asyncio.run(AIService.access_and_analyze_page(
                'https://example.test/', '请根据页面生成用例', credentials=credentials,
            ))
        return captured['task_description'], result

    def test_credentials_injected_into_task_description(self):
        desc, result = self._run_access({'account': 'fin_user', 'password': 'S3cr3t!'})
        self.assertIn('https://example.test/', desc)
        self.assertIn('fin_user', desc)
        self.assertIn('S3cr3t!', desc)
        self.assertIn('站点登录凭据', desc)
        self.assertIn('登录成功后继续访问', desc)

    def test_no_credentials_keeps_original_description(self):
        desc, _ = self._run_access(None)
        self.assertIn('https://example.test/', desc)
        self.assertNotIn('站点登录凭据', desc)
        self.assertNotIn('登录密码', desc)

    def test_credentials_not_leaked_into_result(self):
        """产物里只能回 instruction 原值，不得回含账密的 task_description。"""
        _, result = self._run_access({'account': 'fin_user', 'password': 'S3cr3t!'})
        blob = str(result)
        self.assertNotIn('S3cr3t!', blob)
        self.assertNotIn('站点登录凭据', blob)
        self.assertEqual(result['instruction'], '请根据页面生成用例')


class _NativeLikeLlm:
    """伪装成 browser_use.llm.OpenAIChat 的桩：__module__ 决定原生判定。"""

    __module__ = 'browser_use.llm.openai.chat'

    def __init__(self, ainvoke=None):
        self.model = 'fake-native-model'
        self.calls = []
        self._ainvoke = ainvoke

    async def ainvoke(self, messages, output_format=None, **kwargs):
        self.calls.append({'messages': messages, 'output_format': output_format,
                           'kwargs': kwargs})
        if self._ainvoke is not None:
            return await self._ainvoke(messages, output_format=output_format, **kwargs)
        return SimpleNamespace(completion='{"thinking": "ok", "action": []}', usage=None)


class _LangchainLikeLlm:
    """伪装成 langchain_openai.ChatOpenAI 的桩。"""

    __module__ = 'langchain_openai.chat_models'

    def __init__(self):
        self.model = 'fake-langchain-model'
        self.calls = []

    async def ainvoke(self, messages, **kwargs):
        self.calls.append({'messages': messages, 'kwargs': kwargs})
        return SimpleNamespace(content='{"thinking": "ok", "action": []}')


class _FakeNativeSystemMessage:
    """伪装 browser_use 原生 SystemMessage：类名字面量必须是 SystemMessage——
    ai_base 的消息消毒按 ``type(msg).__name__`` 逐字匹配，差一个字符都不归一。"""

    def __init__(self, content):
        self.content = content


_FakeNativeSystemMessage.__name__ = 'SystemMessage'


class NativeBrowserUseLlmCompatTests(SimpleTestCase):
    """
    browser-use 原生 LLM 与 langchain LLM 的协议差异（2026-10-14 Phase 2 探索事故）。

    Phase 2 浏览器探索用 browser_use.llm.ChatOpenAI（原生），Phase 1 用
    langchain_openai.ChatOpenAI。两者消息类型、返回结构、output_format 语义
    全都不同，而 ai_base 的补丁原先无条件按 langchain 协议处理，导致：
    - register_llm 把原生消息转成 langchain 类型 → 序列化器抛
      "Unknown message type: langchain_core.messages.system.SystemMessage"；
    - get_model_output 读 .content，而原生响应内容在 .completion。

    结果：探索 17 秒内 6 连败、采集 0 请求。这里锁死两条路径各自的行为。
    """

    def _make_self(self, ainvoke):
        from apps.ui_automation import ai_base
        return SimpleNamespace(
            llm=SimpleNamespace(ainvoke=ainvoke),
            AgentOutput=ai_base.AgentOutput,
            settings=SimpleNamespace(max_actions_per_step=10),
            _task_was_done=False,
        )

    def test_native_detection(self):
        from apps.ui_automation.ai_base import _is_native_browser_use_llm
        self.assertTrue(_is_native_browser_use_llm(_NativeLikeLlm()))
        self.assertFalse(_is_native_browser_use_llm(_LangchainLikeLlm()))

    def test_native_detection_covers_project_local_subclass(self):
        """_ResilientChatOpenAI 定义在 apps.* 模块，基类却是 browser-use 原生。

        2026-11-20：只看 type(llm).__module__ 会把它误判成 langchain →
        register_llm 注入 langchain SystemMessage → ai_explore 六步全败。
        """
        from apps.ui_automation.ai_base import _is_native_browser_use_llm

        class _BrowserUseBaseStub:
            __module__ = 'browser_use.llm.openai.chat'

        class _ResilientStub(_BrowserUseBaseStub):
            pass

        self.assertTrue(_is_native_browser_use_llm(_ResilientStub()),
                        '项目模块内的 browser-use 子类必须判为原生')
        self.assertFalse(_is_native_browser_use_llm(_LangchainLikeLlm()),
                         'MRO 回溯不得把 langchain 桩误判为原生')

    def test_extract_content_handles_both_response_shapes(self):
        from apps.ui_automation.ai_base import _extract_llm_content
        # langchain：内容在 .content
        self.assertEqual(_extract_llm_content(SimpleNamespace(content='abc')), 'abc')
        # browser-use 原生字符串模式：内容在 .completion
        self.assertEqual(_extract_llm_content(SimpleNamespace(completion='xyz')), 'xyz')
        # 原生结构化模式：completion 是已解析对象，没有可提取文本
        self.assertIsNone(_extract_llm_content(
            SimpleNamespace(completion=SimpleNamespace(action=[]))))
        # 两者都没有
        self.assertIsNone(_extract_llm_content(SimpleNamespace()))

    def test_truncation_detects_native_stop_reason(self):
        from apps.ui_automation.ai_base import _is_truncated_by_max_tokens
        self.assertTrue(_is_truncated_by_max_tokens(
            SimpleNamespace(stop_reason='length')))
        self.assertFalse(_is_truncated_by_max_tokens(
            SimpleNamespace(stop_reason='stop')))

    def test_register_llm_passes_native_messages_through_unchanged(self):
        """原生模型：消息必须原样透传，不得转成 langchain 类型。"""
        import asyncio
        from apps.ui_automation import ai_base

        llm = _NativeLikeLlm()
        sentinel = [SimpleNamespace(content='sys'), SimpleNamespace(content='user')]
        token_cost = SimpleNamespace(registered_llms={})
        ai_base._patched_register_llm(token_cost, llm)
        asyncio.run(llm.ainvoke(sentinel, output_format=None))
        self.assertIs(llm.calls[0]['messages'][0], sentinel[0],
                      '原生消息对象必须原样透传（identify 相等），不得被转换类型')
        self.assertIs(llm.calls[0]['messages'][1], sentinel[1])
        self.assertIsNone(llm.calls[0]['output_format'])

    def test_register_llm_native_usage_error_does_not_break_call(self):
        """token 统计失败（已知 TokenUsageEntry 校验问题）不能影响主流程。"""
        import asyncio
        from apps.ui_automation import ai_base

        async def ainvoke(messages, output_format=None, **kwargs):
            return SimpleNamespace(completion='ok', usage={'bad': 'shape'})

        llm = _NativeLikeLlm(ainvoke=ainvoke)

        def _boom(*a, **k):
            raise ValueError('3 validation errors for TokenUsageEntry')

        token_cost = SimpleNamespace(registered_llms={}, add_usage=_boom)
        ai_base._patched_register_llm(token_cost, llm)
        result = asyncio.run(llm.ainvoke([], output_format=None))
        self.assertEqual(result.completion, 'ok',
                         'add_usage 抛错时必须被吞掉，调用照常返回')

    def test_usage_normalized_before_add_usage(self):
        """P0-6：网关返回的 usage 缺 3 个可选字段时，归一化后仍成功统计。"""
        import asyncio
        from apps.ui_automation import ai_base
        from browser_use.llm.views import ChatInvokeUsage

        async def ainvoke(messages, output_format=None, **kwargs):
            # 自建网关典型返回：只有 prompt/completion/total，缺 cached 三字段
            return SimpleNamespace(completion='ok', usage={
                'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30,
            })

        llm = _NativeLikeLlm(ainvoke=ainvoke)
        captured = {}

        def _capture(model, usage):
            captured['model'] = model
            captured['usage'] = usage

        token_cost = SimpleNamespace(registered_llms={}, add_usage=_capture)
        ai_base._patched_register_llm(token_cost, llm)
        result = asyncio.run(llm.ainvoke([], output_format=None))
        self.assertEqual(result.completion, 'ok')
        self.assertIn('usage', captured, '归一化后 add_usage 必须被调用')
        self.assertIsInstance(captured['usage'], ChatInvokeUsage)
        self.assertEqual(captured['usage'].total_tokens, 30)
        self.assertEqual(captured['usage'].prompt_cached_tokens, 0)

    def test_register_llm_langchain_path_still_converts(self):
        """langchain 模型：适配层必须仍在（不能把原生修复做成一刀切绕过）。"""
        import asyncio
        from langchain_core.messages import HumanMessage
        from apps.ui_automation import ai_base

        llm = _LangchainLikeLlm()
        token_cost = SimpleNamespace(registered_llms={})
        ai_base._patched_register_llm(token_cost, llm)
        asyncio.run(llm.ainvoke([SimpleNamespace(content='hi')]))
        self.assertIsInstance(llm.calls[0]['messages'][0], HumanMessage,
                              'langchain 路径必须继续把消息归一成 langchain 类型')

    def test_langchain_with_provider_attr_is_not_native(self):
        """langchain 模型挂 provider 属性也必须判否（2026-10-15 Stage 1 事故回归）。

        BaseBrowserAgent.__init__（ai_base.py ~1041）亲自给 langchain ChatOpenAI
        设了 provider 属性（browser-use 要求）。旧判定 hasattr(llm,'provider')
        把它误判成原生 → 消息消毒被跳过 → 原生消息直进 langchain ainvoke 报
        "Unsupported message type: SystemMessage" → 需求分析浏览器代理 13 秒 6 连败。
        """
        from apps.ui_automation.ai_base import _is_native_browser_use_llm

        llm = _LangchainLikeLlm()
        llm.provider = 'other'  # 复刻 BaseBrowserAgent 的人工属性
        llm.__pydantic_extra__ = {'provider': 'other', 'model': 'fake'}
        self.assertFalse(_is_native_browser_use_llm(llm),
                         '带 provider 属性的 langchain 模型不得判成原生')

    def test_register_llm_sanitizes_langchain_with_provider_attr(self):
        """带 provider 属性的 langchain 模型：消毒必须仍然生效（Stage 1 回归）。"""
        import asyncio
        from langchain_core.messages import SystemMessage as LCSystemMessage
        from apps.ui_automation import ai_base

        llm = _LangchainLikeLlm()
        llm.provider = 'other'
        token_cost = SimpleNamespace(registered_llms={})
        ai_base._patched_register_llm(token_cost, llm)
        # browser_use 原生消息：类名与 langchain 相同但类型不同，消毒按类型名归一
        native_msgs = [_FakeNativeSystemMessage('sys'),
                       SimpleNamespace(content='user')]
        asyncio.run(llm.ainvoke(native_msgs))
        self.assertIsInstance(llm.calls[0]['messages'][0], LCSystemMessage,
                              'langchain 模型（即使带 provider）必须继续做消息消毒')

    def test_get_model_output_langchain_uses_structured_output(self):
        """langchain 模型（含带 provider 属性）：必须走结构化 output_format。"""
        import asyncio
        from apps.ui_automation import ai_base

        captured = {}

        async def ainvoke(messages, **kwargs):
            captured['kwargs'] = kwargs
            return SimpleNamespace(
                content='{"thinking": "t", "memory": "m", "next_goal": "g", "action": []}')

        llm = _LangchainLikeLlm()
        llm.provider = 'other'
        llm.ainvoke = ainvoke
        agent_self = SimpleNamespace(
            llm=llm,
            AgentOutput=ai_base.AgentOutput,
            settings=SimpleNamespace(max_actions_per_step=10),
            _task_was_done=False,
        )
        result = asyncio.run(ai_base._patched_get_model_output(agent_self, []))
        self.assertIs(captured['kwargs'].get('output_format'), ai_base.AgentOutput,
                      'langchain 模型必须走结构化 output_format（旧行为）')
        self.assertIsNotNone(result)

    def test_get_model_output_native_uses_string_mode(self):
        """原生模型必须走 output_format=None 字符串模式，并从 .completion 取内容。"""
        import asyncio
        from apps.ui_automation import ai_base

        captured = {}

        async def ainvoke(messages, output_format=None, **kwargs):
            captured['output_format'] = output_format
            return SimpleNamespace(
                completion='{"thinking": "t", "memory": "m", "next_goal": "g", "action": []}',
                usage=None)

        llm = _NativeLikeLlm(ainvoke=ainvoke)
        agent_self = SimpleNamespace(
            llm=llm,
            AgentOutput=ai_base.AgentOutput,
            settings=SimpleNamespace(max_actions_per_step=10),
            _task_was_done=False,
        )
        result = asyncio.run(ai_base._patched_get_model_output(agent_self, []))
        self.assertIsNone(captured['output_format'],
                          '原生模型不得走结构化输出（网关可能不支持 json_schema）')
        self.assertIsNotNone(result, '必须从 .completion 解析出 AgentOutput')


class ActionShapeNormalizationTests(SimpleTestCase):
    """
    模型 action 畸形形状归一化（2026-10-14 Phase 2 字符串模式实测复现）。

    字符串模式（output_format=None）下没有 schema 强约束，Qwen3.8-27B 实测会返回
    {"type": "click", "target_ids": [100]}（action 是对象不是数组、字段名也不同），
    旧的归一化直接 'str' object has no attribute 'items' 炸掉，然后回退到结构化输出
    （网关可能不支持 json_schema）。_normalize_action_entries 必须把这些形状全部救活。
    """

    def test_single_object_action_is_wrapped_and_converted(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        out = _normalize_action_entries({'type': 'click', 'target_ids': [100]})
        self.assertEqual(out, [{'click': {'index': 100}}])

    def test_target_variants_map_to_index(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        self.assertEqual(
            _normalize_action_entries([{'type': 'click', 'target_id': 7}]),
            [{'click': {'index': 7}}])
        self.assertEqual(
            _normalize_action_entries([{'type': 'click', 'target': 9}]),
            [{'click': {'index': 9}}])

    def test_action_field_name_also_recognized(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        out = _normalize_action_entries([{'action': 'click', 'index': 3}])
        self.assertEqual(out, [{'click': {'index': 3}}])

    def test_normal_shape_passthrough(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        out = _normalize_action_entries(
            [{'click': {'index': 100}}, {'input_text': {'index': 5, 'text': 'hi'}}])
        self.assertEqual(out, [{'click': {'index': 100}},
                               {'input_text': {'index': 5, 'text': 'hi'}}])

    def test_int_param_becomes_index_dict(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        self.assertEqual(_normalize_action_entries([{'click': 100}]),
                         [{'click': {'index': 100}}])

    def test_switch_tab_string_param(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        self.assertEqual(_normalize_action_entries([{'switch_tab': 'tab-1'}]),
                         [{'switch_tab': {'tab_id': 'tab-1'}}])

    def test_element_index_renamed_to_index(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        self.assertEqual(_normalize_action_entries([{'click': {'element_index': 3}}]),
                         [{'click': {'index': 3}}])

    def test_string_entry_is_json_parsed(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        out = _normalize_action_entries(['{"click": {"index": 4}}'])
        self.assertEqual(out, [{'click': {'index': 4}}])

    def test_garbage_entries_are_skipped(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        out = _normalize_action_entries([{'click': {'index': 1}}, 'not-json', 42, None])
        self.assertEqual(out, [{'click': {'index': 1}}])

    def test_non_list_returns_empty(self):
        from apps.ui_automation.ai_base import _normalize_action_entries
        self.assertEqual(_normalize_action_entries('nonsense'), [])
        self.assertEqual(_normalize_action_entries(None), [])
        self.assertEqual(_normalize_action_entries(42), [])
        self.assertEqual(_normalize_action_entries([]), [])

    def test_get_model_output_survives_type_target_ids_shape(self):
        """端到端：模型返回 {"type": "click", "target_ids": [100]} 也必须产出可用 AgentOutput。"""
        import asyncio
        import json as _json
        from apps.ui_automation import ai_base

        async def ainvoke(messages, output_format=None, **kwargs):
            return SimpleNamespace(completion=_json.dumps({
                'thinking': 't', 'memory': 'm', 'next_goal': 'g',
                'action': {'type': 'click', 'target_ids': [100]},
            }), usage=None)

        llm = _NativeLikeLlm(ainvoke=ainvoke)
        agent_self = SimpleNamespace(
            llm=llm, AgentOutput=ai_base.AgentOutput,
            settings=SimpleNamespace(max_actions_per_step=10),
            _task_was_done=False,
        )
        out = asyncio.run(ai_base._patched_get_model_output(agent_self, []))
        self.assertEqual(out.action[0].model_dump(), {'click': {'index': 100}})

    def test_get_model_output_survives_fenced_json(self):
        """端到端：```json 围栏响应也必须可解析。"""
        import asyncio
        from apps.ui_automation import ai_base

        async def ainvoke(messages, output_format=None, **kwargs):
            return SimpleNamespace(
                completion='```json\n{"thinking": "t", "action": [{"click": {"index": 1}}]}\n```',
                usage=None)

        llm = _NativeLikeLlm(ainvoke=ainvoke)
        agent_self = SimpleNamespace(
            llm=llm, AgentOutput=ai_base.AgentOutput,
            settings=SimpleNamespace(max_actions_per_step=10),
            _task_was_done=False,
        )
        out = asyncio.run(ai_base._patched_get_model_output(agent_self, []))
        self.assertEqual(out.action[0].model_dump(), {'click': {'index': 1}})
