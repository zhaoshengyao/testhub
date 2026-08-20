"""统一浏览器探索引擎 site_explorer — 单元测试（不启动真实浏览器）

覆盖:
- explore_site 的 ai_explore 路由（manual 路由需真实 Playwright，不在单测范围）
- login_selectors 解析（dict 优先 / instruction JSON 向后兼容）
- _explore_with_ai 契约：goal 透传、login_selectors 序列化为 instruction、
  page_snapshots 置空、login_success 派生
- explore_site_sync 同步包装
"""
import asyncio
import json
from unittest.mock import patch, AsyncMock

from django.test import SimpleTestCase


class SiteExplorerRoutingTests(SimpleTestCase):
    def _result(self):
        return {
            'har': {'log': {'entries': []}},
            'login_detected': True, 'request_count': 0,
            'storage_state': {}, 'error': None,
        }

    def test_ai_explore_routes_to_explore_with_ai(self):
        from apps.ui_automation.site_explorer import explore_site

        fake = self._result()
        with patch('apps.ui_automation.site_explorer._explore_with_ai',
                   new=AsyncMock(return_value=fake)) as mock_ai:
            result = asyncio.run(explore_site(
                'https://www.shop.com', 'u', 'p',
                {'explore_mode': 'ai_explore', 'goal': '找订单页'},
            ))

        self.assertEqual(result, fake)
        mock_ai.assert_awaited_once()
        args = mock_ai.await_args.args
        self.assertEqual(args[0], 'https://www.shop.com')
        self.assertEqual(args[1], 'u')
        self.assertEqual(args[2], 'p')

    def test_login_selectors_from_dict_preferred(self):
        from apps.ui_automation.site_explorer import explore_site

        selectors = {'username_sel': 'input[name=u]', 'password_sel': 'input[type=password]'}
        with patch('apps.ui_automation.site_explorer._explore_with_ai',
                   new=AsyncMock(return_value=self._result())) as mock_ai:
            asyncio.run(explore_site(
                'https://www.shop.com', 'u', 'p',
                {'explore_mode': 'ai_explore',
                 'login_selectors': selectors,
                 'instruction': '{"username_sel": "should-be-ignored"}'},
            ))
        # login_selectors 是 _explore_with_ai 的第 7 个位置参数
        self.assertEqual(mock_ai.await_args.args[6], selectors)

    def test_login_selectors_from_instruction_json_compat(self):
        from apps.ui_automation.site_explorer import explore_site

        selectors = {'username_sel': '#user', 'password_sel': '#pass', 'submit_sel': '#btn'}
        with patch('apps.ui_automation.site_explorer._explore_with_ai',
                   new=AsyncMock(return_value=self._result())) as mock_ai:
            asyncio.run(explore_site(
                'https://www.shop.com', 'u', 'p',
                {'explore_mode': 'ai_explore',
                 'instruction': json.dumps(selectors)},
            ))
        self.assertEqual(mock_ai.await_args.args[6], selectors)

    def test_explore_with_ai_contract(self):
        from apps.ui_automation.site_explorer import _explore_with_ai

        captured = {}

        async def _fake_capture(target, account, password, goal, options,
                                domains, storage_state=None, instruction=''):
            captured.update(goal=goal, instruction=instruction, options=options)
            return {'har': {'log': {'entries': []}}, 'login_detected': True,
                    'request_count': 3, 'storage_state': {}}

        selectors = {'username_sel': '#user', 'password_sel': '#pass'}
        with patch('apps.ui_automation.browser_explore.capture_traffic_ai',
                   side_effect=_fake_capture):
            result = asyncio.run(_explore_with_ai(
                'https://www.shop.com', 'u', 'p',
                {'goal': '探索商城', 'max_steps': 10, 'domains': ['shop.com']},
                storage_state={'cookies': []},
                allow_domains=['shop.com'],
                login_selectors=selectors,
            ))

        self.assertEqual(captured['goal'], '探索商城')
        self.assertEqual(json.loads(captured['instruction']), selectors)
        self.assertEqual(captured['options'].get('max_steps'), 10)
        # AI 模式契约：page_snapshots 置空、login_success 派生自 login_detected
        self.assertEqual(result['page_snapshots'], [])
        self.assertTrue(result['login_success'])

    def test_explore_site_sync_wrapper(self):
        from apps.ui_automation import site_explorer

        fake = self._result()
        with patch.object(site_explorer, 'explore_site',
                          new=AsyncMock(return_value=fake)) as mock_async:
            result = site_explorer.explore_site_sync(
                'https://www.shop.com', 'u', 'p', {'explore_mode': 'manual'},
            )

        self.assertEqual(result, fake)
        mock_async.assert_awaited_once_with(
            'https://www.shop.com', 'u', 'p',
            {'explore_mode': 'manual'}, None,
        )

    def test_manual_login_heuristic_fail_raises_runtime_error(self):
        """凭据已提供但启发式登录返回 False → 必须抛 RuntimeError（fail-hard）。"""
        from unittest.mock import MagicMock
        from apps.ui_automation.site_explorer import explore_site

        # 构造 fake playwright 调用链
        fake_page = MagicMock()
        fake_page.url = 'https://www.shop.com/login'
        fake_page.on = MagicMock()
        fake_page.goto = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()

        fake_ctx = MagicMock()
        fake_ctx.new_page = AsyncMock(return_value=fake_page)
        fake_ctx.storage_state = AsyncMock(return_value={})

        fake_browser = MagicMock()
        fake_browser.new_context = AsyncMock(return_value=fake_ctx)
        fake_browser.close = AsyncMock()

        fake_pw = MagicMock()
        fake_pw.chromium = MagicMock()
        fake_pw.chromium.launch = AsyncMock(return_value=fake_browser)

        fake_cm = MagicMock()
        fake_cm.__aenter__ = AsyncMock(return_value=fake_pw)
        fake_cm.__aexit__ = AsyncMock(return_value=None)
        fake_playwright_fn = MagicMock(return_value=fake_cm)

        with patch('playwright.async_api.async_playwright', fake_playwright_fn), \
             patch('apps.ui_automation.site_explorer._login_heuristic',
                   new=AsyncMock(return_value=False)):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(explore_site(
                    'https://www.shop.com', 'user', 'pass',
                    {'explore_mode': 'manual'},
                ))
            self.assertIn('无法定位或操作登录表单', str(ctx.exception))
