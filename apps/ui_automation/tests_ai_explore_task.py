"""AI 探索任务文本 / 域名白名单 / browser-use 登录注入 — 回归测试

回归背景（2026-10-14「跑完了但只有登录相关用例」事故）：
AI 探索跑了 2.5 分钟，采集 **0 个请求、0 个接口**，整条流水线只剩需求阶段的功能用例。
根因有三：
1. `Agent(task=goal or DEFAULT_GOAL)` —— goal 为空时任务文案是「自主探索该网站」，
   **没有任何具体网址**，模型自己猜目标（实测依次访问知乎/Reddit/GitHub/百度/维基），
   全被 `allowed_domains` 拦下；
2. `_build_allow_domains` 用显式 domains 优先且**不含 target host** —— 用户把 domains
   填成别的站点时，目标站自己的请求会被整体过滤掉；
3. `_do_login` 是 Playwright API（`page.goto(url, wait_until=...)`），而 browser-use 0.10.x
   的 `Page.goto()` 只接受一个参数 —— 登录注入第一步就 TypeError，从未成功过。
"""
import asyncio
import json
import os
import tempfile
from unittest.mock import patch, MagicMock, AsyncMock

from django.test import TestCase

from apps.ui_automation import browser_explore
from apps.ui_automation.browser_explore import (
    capture_traffic_ai,
    _build_ai_explore_task,
    _do_login_browser_use,
)
from apps.ui_automation.traffic_capture import _build_allow_domains, _host_allowed


def _fake_llm():
    """可 await 的假 LLM：capture_traffic_ai 建 Agent 前会做 _preflight_llm 预检，
    纯 MagicMock 的 ainvoke 不可 await，会让预检走满 4 次退避并误报「网关不可用」。"""
    llm = MagicMock()
    llm.base_url = 'http://llm.local/v1'
    llm.model = 'fake-model'
    llm.ainvoke = AsyncMock(return_value=MagicMock())
    return llm


class AiExploreTaskTextTests(TestCase):
    """任务文本必须带目标网址——否则模型会自己猜站点。"""

    def test_task_contains_target_url_when_goal_empty(self):
        task = _build_ai_explore_task('http://192.168.2.33:1236/', '', '')
        self.assertIn('http://192.168.2.33:1236/', task)

    def test_task_contains_target_url_with_custom_goal(self):
        task = _build_ai_explore_task('https://shop.example.com/list', '重点看订单', '')
        self.assertIn('https://shop.example.com/list', task)
        self.assertIn('重点看订单', task, '用户自定义 goal 不应被丢弃')

    def test_task_never_contains_password(self):
        """browser-use 会把 task 原文打进日志，密码绝不能进 task。"""
        task = _build_ai_explore_task('http://x/', '', 'admin')
        self.assertNotIn('password', task.lower())
        self.assertNotIn('密码：', task)
        # 账号可以带（帮助 Agent 识别登录身份），但密码不行
        self.assertIn('admin', task)

    def test_task_forbids_leaving_target_site(self):
        """未配置 domains 时，任务文本必须把探索范围限制在目标站内。"""
        task = _build_ai_explore_task('http://x/', '', '')
        self.assertIn('仅限该站及其子域', task)
        self.assertIn('不要访问无关网站', task)

    def test_task_lists_extra_domains_as_exploration_scope(self):
        """用户显式配置的域名（如测试环境地址）必须进任务文本。

        2026-10-14 用户反馈：domains 填的测试地址与原型地址「都是有用的」。
        只写进白名单不告诉模型，模型永远不会主动访问，domains 等于白填。
        """
        task = _build_ai_explore_task(
            'http://192.168.2.33:1236/', '', 'admin', ['http://192.168.2.68:6089/'])
        self.assertIn('192.168.2.33:1236', task)
        self.assertIn('192.168.2.68:6089', task)
        self.assertIn('同样在采集范围内', task)

    def test_extra_domains_without_scheme_get_http_prefix(self):
        task = _build_ai_explore_task('http://x/', '', '', ['api.shop.com'])
        self.assertIn('http://api.shop.com', task)

    def test_extra_domains_accepts_comma_string(self):
        """容错：domains 可能误传为逗号分隔字符串。"""
        task = _build_ai_explore_task('http://x/', '', '', 'api.shop.com, cdn.shop.com')
        self.assertIn('http://api.shop.com', task)
        self.assertIn('http://cdn.shop.com', task)


class AllowDomainsTests(TestCase):
    """域名白名单：target host 必须始终在集合内，domains 需归一化。"""

    def test_target_host_always_allowed_even_when_domains_points_elsewhere(self):
        """事故现场：domains 填 192.168.2.68，target 是 192.168.2.33。"""
        allow = _build_allow_domains(['http://192.168.2.68:6089/'],
                                     'http://192.168.2.33:1236/')
        self.assertTrue(_host_allowed('192.168.2.33', allow))
        self.assertTrue(_host_allowed('192.168.2.68', allow))

    def test_url_form_domains_are_normalized(self):
        """完整 URL 形式的 domains 必须提取 hostname，否则永远匹配不上。"""
        allow = _build_allow_domains(['https://api.Shop.com/v1/'], 'https://www.shop.com')
        self.assertIn('shop.com', allow)
        self.assertTrue(_host_allowed('api.shop.com', allow))

    def test_third_party_still_blocked(self):
        allow = _build_allow_domains(['192.168.2.68'], '192.168.2.33')
        self.assertFalse(_host_allowed('www.baidu.com', allow))
        self.assertFalse(_host_allowed('cdn.jsdelivr.net', allow))

    def test_empty_domains_falls_back_to_target_registrable_domain(self):
        allow = _build_allow_domains(None, 'https://shop.example.com/list')
        self.assertEqual(allow, {'example.com'})
        self.assertTrue(_host_allowed('api.shop.example.com', allow))


class BrowserUseLoginTests(TestCase):
    """登录注入必须用 browser-use 的 API，不能拿 Playwright 版直接用。"""

    def _make_page(self):
        page = MagicMock()
        page.goto = AsyncMock()
        page.get_elements_by_css_selector = AsyncMock(return_value=[])
        page.press = AsyncMock()
        return page

    def test_goto_called_with_single_url_argument(self):
        """Page.goto(url) 不接受 wait_until/timeout——Playwright 版就是死在这。"""
        page = self._make_page()
        asyncio.run(_do_login_browser_use(
            page, 'admin', 'pwd', instruction='', target_url='http://192.168.2.33:1236/'))
        page.goto.assert_awaited_once()
        args, kwargs = page.goto.call_args
        self.assertEqual(args, ('http://192.168.2.33:1236/',))
        self.assertEqual(kwargs, {}, 'goto 不得传 wait_until/timeout 等 Playwright 专有参数')

    def test_no_credentials_returns_false_without_navigating(self):
        page = self._make_page()
        result = asyncio.run(_do_login_browser_use(page, '', '', '', 'http://x/'))
        self.assertFalse(result)
        page.goto.assert_not_awaited()

    def test_fills_username_and_password_then_submits(self):
        page = self._make_page()
        el_user = MagicMock()
        el_user.fill = AsyncMock()
        el_pwd = MagicMock()
        el_pwd.fill = AsyncMock()
        el_btn = MagicMock()
        el_btn.click = AsyncMock()

        async def _get(selector):
            if selector == 'input[placeholder*="用户"]':
                return [el_user]
            if selector == 'input[type="password"]':
                return [el_pwd]
            if selector == 'button[type="submit"]':
                return [el_btn]
            return []

        page.get_elements_by_css_selector = AsyncMock(side_effect=_get)
        result = asyncio.run(_do_login_browser_use(
            page, 'admin', 'pwd', instruction='', target_url='http://x/'))
        self.assertTrue(result)
        el_user.fill.assert_awaited_once_with('admin')
        el_pwd.fill.assert_awaited_once_with('pwd')
        el_btn.click.assert_awaited_once()

    def test_instruction_hints_take_priority(self):
        page = self._make_page()
        el = MagicMock()
        el.fill = AsyncMock()
        page.get_elements_by_css_selector = AsyncMock(return_value=[el])
        hints = json.dumps({'username_sel': '#my-user', 'password_sel': '#my-pwd'})
        asyncio.run(_do_login_browser_use(
            page, 'u', 'p', instruction=hints, target_url='http://x/'))
        sels = [c.args[0] for c in page.get_elements_by_css_selector.await_args_list]
        self.assertEqual(sels[0], '#my-user', 'instruction 提供的选择器应优先于启发式')


class ExploreAgentReceivesTargetUrlTests(TestCase):
    """端到端：Agent 构造时 task 必须含 target_url（事故的直接断点）。"""

    def _patch_browser_use(self, fake_har_path):
        """Patch browser-use 三个类，返回 (Agent 类 mock, session 实例)。"""
        page = MagicMock()
        page.goto = AsyncMock()
        page.get_elements_by_css_selector = AsyncMock(return_value=[])
        page.press = AsyncMock()

        agent_cls = MagicMock()
        agent_inst = MagicMock()
        agent_inst.run = AsyncMock()
        agent_cls.return_value = agent_inst

        session_cls = MagicMock()
        session_inst = MagicMock()
        session_inst.start = AsyncMock()
        session_inst.stop = AsyncMock()
        session_inst.get_current_page = AsyncMock(return_value=page)
        session_inst.export_storage_state = AsyncMock(return_value={'cookies': []})
        session_cls.return_value = session_inst

        patches = [
            patch('browser_use.agent.service.Agent', agent_cls),
            patch('browser_use.browser.profile.BrowserProfile', MagicMock()),
            patch('browser_use.browser.session.BrowserSession', session_cls),
            patch('tempfile.mkstemp', return_value=(3, fake_har_path)),
            patch('os.close', lambda fd: None),
            patch.object(browser_explore, '_build_agent_llm',
                         new_callable=AsyncMock, return_value=_fake_llm()),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return agent_cls

    def _write_har(self, path, entries):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'log': {'entries': entries, 'pages': [{'title': 'x'}]}}, f)

    def test_agent_task_includes_target_url(self):
        fd, path = tempfile.mkstemp(suffix='.har')
        os.close(fd)
        self._write_har(path, [{'request': {'url': 'http://192.168.2.33:1236/api/x'},
                                'response': {'status': 200}}])
        agent_cls = self._patch_browser_use(path)

        asyncio.run(capture_traffic_ai(
            'http://192.168.2.33:1236/', account='admin', password='p',
            options={'max_steps': 3}))

        self.assertTrue(agent_cls.called, 'Agent 必须被构造')
        task = agent_cls.call_args.kwargs['task']
        self.assertIn('http://192.168.2.33:1236/', task,
                      'Agent task 必须包含 target_url，否则模型会自己猜站点（2026-10-14 事故）')
        self.assertNotIn('password', task.lower(), '密码不得进入 task（会打进日志）')

    def test_agent_task_keeps_user_goal(self):
        fd, path = tempfile.mkstemp(suffix='.har')
        os.close(fd)
        self._write_har(path, [])
        agent_cls = self._patch_browser_use(path)

        asyncio.run(capture_traffic_ai(
            'http://192.168.2.33:1236/', goal='重点覆盖项目详情页',
            options={'max_steps': 3}))

        task = agent_cls.call_args.kwargs['task']
        self.assertIn('重点覆盖项目详情页', task)
