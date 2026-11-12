"""traffic_capture 纯函数（无需浏览器）测试

验证 _looks_like_api 启发式与 _to_har_entry HAR 结构转换，
这两者是采集器最核心、可单测的逻辑。浏览器驱动部分由 run_phase1 集成测试 mock。
"""

from django.test import TestCase


class TrafficCaptureHelperTests(TestCase):

    def test_looks_like_api(self):
        from apps.ui_automation.traffic_capture import _looks_like_api
        self.assertTrue(_looks_like_api('https://x.com/api/login'))
        self.assertTrue(_looks_like_api('https://x.com/rest/users'))
        self.assertTrue(_looks_like_api('https://x.com/v1/orders'))
        self.assertTrue(_looks_like_api('https://x.com/v2/orders'))
        self.assertTrue(_looks_like_api('https://x.com/v3/orders'))
        self.assertTrue(_looks_like_api('https://x.com/graphql'))
        self.assertFalse(_looks_like_api('https://x.com/static/app.js'))
        self.assertFalse(_looks_like_api('https://x.com/login'))
        self.assertFalse(_looks_like_api('https://x.com/favicon.ico'))

    def test_to_har_entry_json(self):
        from apps.ui_automation.traffic_capture import _to_har_entry
        snap = {
            'method': 'POST', 'url': 'https://x/api/login',
            'headers': {'Content-Type': 'application/json'},
            'post_data': '{"u":"x"}', 'query': [], 'status': 200, 'resource_type': 'xhr',
        }
        entry = _to_har_entry(snap)
        self.assertEqual(entry['request']['method'], 'POST')
        self.assertEqual(entry['response']['status'], 200)
        self.assertEqual(entry['request']['postData']['mimeType'], 'application/json')
        self.assertEqual(entry['request']['postData']['text'], '{"u":"x"}')
        self.assertEqual(
            entry['request']['headers'],
            [{'name': 'Content-Type', 'value': 'application/json'}])

    def test_to_har_entry_form(self):
        from apps.ui_automation.traffic_capture import _to_har_entry
        snap = {
            'method': 'POST', 'url': 'https://x/api/login',
            'headers': {}, 'post_data': 'a=1&b=2', 'query': [], 'status': 200,
            'resource_type': 'fetch',
        }
        entry = _to_har_entry(snap)
        self.assertEqual(
            entry['request']['postData']['mimeType'],
            'application/x-www-form-urlencoded')
        self.assertEqual(
            entry['request']['postData']['params'],
            [{'name': 'a', 'value': '1'}, {'name': 'b', 'value': '2'}])

    def test_to_har_entry_no_body(self):
        from apps.ui_automation.traffic_capture import _to_har_entry
        snap = {
            'method': 'GET', 'url': 'https://x/api/users',
            'headers': {}, 'post_data': None, 'query': [('page', '1')],
            'status': 200, 'resource_type': 'xhr',
        }
        entry = _to_har_entry(snap)
        self.assertIsNone(entry['request']['postData'])
        self.assertEqual(
            entry['request']['queryString'], [{'name': 'page', 'value': '1'}])

    def test_safe_post_data_reads_property(self):
        """回归：Playwright Request.post_data 是 property，必须当属性读。

        此前误写成 req.post_data()（当 method 调用），会抛 TypeError 被
        _safe_post_data 的 try/except 吞掉，导致所有请求体在真实浏览器下静默丢失。
        """
        from apps.ui_automation.traffic_capture import _safe_post_data

        class FakeReq:
            @property
            def post_data(self):
                return '{"u":"x"}'

        self.assertEqual(_safe_post_data(FakeReq()), '{"u":"x"}')

        class FakeReqNone:
            @property
            def post_data(self):
                return None

        self.assertEqual(_safe_post_data(FakeReqNone()), '')

        class FakeReqRaise:
            @property
            def post_data(self):
                raise RuntimeError('boom')

        self.assertEqual(_safe_post_data(FakeReqRaise()), '')


class DomainFilterTests(TestCase):
    """hybrid 域名过滤：显式 domains 优先，否则回退 target_url 注册域 eTLD+1。"""

    def test_registrable_domain_basic(self):
        from apps.ui_automation.traffic_capture import _registrable_domain
        self.assertEqual(_registrable_domain('api.shop.com'), 'shop.com')
        self.assertEqual(_registrable_domain('www.a.b.com.cn'), 'b.com.cn')
        self.assertEqual(_registrable_domain('shop.co.uk'), 'shop.co.uk')
        self.assertEqual(_registrable_domain('single.dev'), 'single.dev')
        self.assertEqual(_registrable_domain('127.0.0.1'), '127.0.0.1')
        self.assertEqual(_registrable_domain(''), '')

    def test_host_allowed_subdomain_match(self):
        from apps.ui_automation.traffic_capture import _host_allowed
        self.assertTrue(_host_allowed('api.shop.com', {'shop.com'}))
        self.assertTrue(_host_allowed('shop.com', {'shop.com'}))
        self.assertFalse(_host_allowed('evil.com', {'shop.com'}))
        self.assertFalse(_host_allowed('notshop.com', {'shop.com'}))
        self.assertTrue(_host_allowed('cdn.api.shop.com', {'api.shop.com'}))

    def test_build_allow_domains_explicit_priority(self):
        from apps.ui_automation.traffic_capture import _build_allow_domains
        # 显式 domains 优先，保留跨子域真实接口（**且不做 eTLD+1 降级**：
        # 用户列出 api.shop.com 就是只放行该子域，不擅自放宽到 shop.com）
        # target 注册域始终并入（2026-10-14 修复：否则用户把 domains
        # 填成别的站点时，目标站自己的请求会被整体过滤掉，采集 0 个请求）
        res = _build_allow_domains(['api.shop.com', 'cdn.shop.com'], 'https://other.com')
        self.assertEqual(res, {'api.shop.com', 'cdn.shop.com', 'other.com'})

    def test_build_allow_domains_fallback_to_etld(self):
        from apps.ui_automation.traffic_capture import _build_allow_domains
        # 未提供 domains 时回退到 target_url 注册域，丢弃第三方
        res = _build_allow_domains(None, 'https://www.shop.com/login')
        self.assertEqual(res, {'shop.com'})

    def test_build_allow_domains_string_input_no_char_explosion(self):
        """回归：domains 误传为字符串时，不能按字符拆成破碎 allowlist（否则全部请求被丢弃）。

        _build_allow_domains 须容错地把逗号/空格分隔字符串拆成域名列表。
        """
        from apps.ui_automation.traffic_capture import (
            _build_allow_domains, _host_allowed,
        )
        from urllib.parse import urlparse
        allow = _build_allow_domains('api.shop.com, cdn.shop.com', 'https://www.shop.com')
        # 显式子域原样保留 + target 注册域 shop.com 并入
        self.assertEqual(allow, {'api.shop.com', 'cdn.shop.com', 'shop.com'})
        # 真实过滤行为：目标域子域被保留，第三方被丢弃
        captured = []
        for url in ['https://api.shop.com/v1/x', 'https://evil.com/y']:
            host = urlparse(url).hostname or ''
            if _host_allowed(host, allow):
                captured.append(url)
        self.assertEqual(captured, ['https://api.shop.com/v1/x'])

    def test_on_request_filters_third_party(self):
        """集成纯函数：allow_domains 命中第三方 host 被丢弃。"""
        from apps.ui_automation.traffic_capture import (
            _build_allow_domains, _host_allowed,
        )
        allow = _build_allow_domains(['shop.com'], 'https://www.shop.com')
        captured = []
        # 模拟 _on_request 的域名过滤分支
        for url in [
            'https://api.shop.com/v1/orders',
            'https://www.shop.com/api/user',
            'https://www.google-analytics.com/collect',
            'https://cdn.jsdelivr.net/npm/x.js',
        ]:
            from urllib.parse import urlparse
            host = urlparse(url).hostname or ''
            if _host_allowed(host, allow):
                captured.append(url)
        self.assertEqual(len(captured), 2)
        self.assertIn('https://api.shop.com/v1/orders', captured)
        self.assertIn('https://www.shop.com/api/user', captured)


class StorageStateRestoreTests(TestCase):
    """P3-1 闭环：传入 storage_state 时恢复会话、跳过登录（免密重跑）。"""

    def _fake_playwright(self, browser, context, page):
        from unittest.mock import MagicMock, AsyncMock
        playwright = MagicMock()
        playwright.chromium.launch = AsyncMock(return_value=browser)
        manager = MagicMock()
        manager.__aenter__ = AsyncMock(return_value=playwright)
        manager.__aexit__ = AsyncMock(return_value=False)
        return manager

    def test_capture_traffic_restores_storage_state_and_skips_login(self):
        import asyncio
        from unittest.mock import patch, MagicMock, AsyncMock

        from apps.ui_automation import traffic_capture

        fake_ss = {'cookies': [{'name': 'sid', 'value': 'abc'}], 'origins': []}
        page = MagicMock()
        page.on = MagicMock()
        page.goto = AsyncMock()
        page.eval_on_selector_all = AsyncMock(return_value=[])
        context = MagicMock()
        context.new_page = AsyncMock(return_value=page)
        context.storage_state = AsyncMock(return_value=fake_ss)
        browser = MagicMock()
        browser.new_context = AsyncMock(return_value=context)
        browser.close = AsyncMock()
        manager = self._fake_playwright(browser, context, page)

        with patch('playwright.async_api.async_playwright', return_value=manager), \
             patch.object(traffic_capture, '_do_login') as mock_login:
            result = asyncio.run(traffic_capture.capture_traffic(
                'https://www.shop.com', account='u', password='p',
                storage_state=fake_ss))

        browser.new_context.assert_called_once()
        self.assertEqual(
            browser.new_context.call_args.kwargs.get('storage_state'), fake_ss)
        # 已通过 storage_state 恢复登录态 → 跳过 best-effort 登录
        self.assertFalse(mock_login.called)
        self.assertTrue(result['login_detected'])
        self.assertEqual(result['storage_state'], fake_ss)
