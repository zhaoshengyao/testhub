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
from unittest.mock import patch, AsyncMock, MagicMock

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

        fake_snaps = [{'url': 'https://www.shop.com/console',
                       'title': 'Console', 'elements': []}]

        async def _fake_capture(target, account, password, goal, options,
                                domains, storage_state=None, instruction=''):
            captured.update(goal=goal, instruction=instruction, options=options)
            return {'har': {'log': {'entries': []}}, 'login_detected': True,
                    'request_count': 3, 'storage_state': {},
                    'page_snapshots': fake_snaps}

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
        # AI 模式契约：page_snapshots 由 capture_traffic_ai 的 on_step_end 钩子产出，
        # _explore_with_ai 必须原样透传（2026-10-16：旧实现硬编码 [] → UI 用例恒 0）
        self.assertEqual(result['page_snapshots'], fake_snaps)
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


class _FakeNavPage:
    """模拟 Playwright Page：goto 更新 url，其余方法为 no-op AsyncMock。"""

    def __init__(self, start_url):
        self._url = start_url
        self.on = MagicMock()
        self.context = MagicMock()
        self.context.storage_state = AsyncMock(return_value={})
        self.wait_for_timeout = AsyncMock()
        self.query_selector_all = AsyncMock(return_value=[])
        self.keyboard = MagicMock()
        self.keyboard.press = AsyncMock()

    @property
    def url(self):
        return self._url

    @url.setter
    def url(self, value):
        self._url = value

    async def goto(self, url, **kwargs):
        self._url = url


class SiteExplorerTraversalTests(SimpleTestCase):
    """P0/P1/P2：遍历不回首页、菜单展开、交互跳转纳入快照。"""

    def _run_explore(self, nav_map, start_url='https://x.com/'):
        from apps.ui_automation.site_explorer import explore_site

        page = _FakeNavPage(start_url)

        fake_ctx = MagicMock()
        fake_ctx.new_page = AsyncMock(return_value=page)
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

        async def _fake_extract(page, expand_selectors=None, expand_by_keywords=False):
            items = []
            for entry in nav_map.get(page.url, []):
                items.append({
                    'text': entry['text'], 'href': entry['href'],
                    'index': None, 'selector': None, 'handle': None, 'kind': 'link',
                })
            return items

        async def _fake_snapshot(page):
            return {'url': page.url, 'title': '', 'elements': []}

        async def _fake_interact(page, max_interactions=3, **kwargs):
            return 0

        with patch('playwright.async_api.async_playwright', MagicMock(return_value=fake_cm)), \
             patch('apps.ui_automation.site_explorer._extract_nav_items',
                   side_effect=_fake_extract), \
             patch('apps.ui_automation.site_explorer._capture_page_snapshot',
                   side_effect=_fake_snapshot), \
             patch('apps.ui_automation.site_explorer._interact_page',
                   side_effect=_fake_interact):
            result = asyncio.run(explore_site(
                start_url, '', '',
                {'explore_mode': 'manual', 'max_pages': 20},
                storage_state={'cookies': []},
            ))
        return result['page_snapshots']

    def test_traversal_finds_nested_menu_without_going_home(self):
        """P0：href 导航不回首页，能在业务页发现并覆盖更深层菜单（审批/风险/采购）。"""
        nav_map = {
            'https://x.com/': [
                {'text': '项目列表', 'href': '/idmp/project'},
            ],
            'https://x.com/idmp/project': [
                {'text': '项目列表', 'href': '/idmp/project'},
                {'text': '审批中心', 'href': '/idmp/approval'},
                {'text': '风险预警配置', 'href': '/idmp/riskRule'},
                {'text': '采购管理', 'href': '/idmp/purchaseOrder'},
            ],
            'https://x.com/idmp/approval': [
                {'text': '审批中心', 'href': '/idmp/approval'},
                {'text': '项目列表', 'href': '/idmp/project'},
            ],
            'https://x.com/idmp/riskRule': [
                {'text': '风险预警配置', 'href': '/idmp/riskRule'},
            ],
            'https://x.com/idmp/purchaseOrder': [
                {'text': '采购管理', 'href': '/idmp/purchaseOrder'},
            ],
        }
        snaps = self._run_explore(nav_map)
        urls = [s['url'] for s in snaps]
        # 首页 + 项目列表 + 审批 + 风险 + 采购：旧逻辑（回首页）会永远到不了后 3 页
        self.assertIn('https://x.com/', urls)
        self.assertIn('https://x.com/idmp/project', urls)
        self.assertIn('https://x.com/idmp/approval', urls)
        self.assertIn('https://x.com/idmp/riskRule', urls)
        self.assertIn('https://x.com/idmp/purchaseOrder', urls)

    def test_interact_page_navigation_captured(self):
        """P2：首页交互跳转到新页面时，该页应被纳入 visited + 采集快照。"""
        from apps.ui_automation.site_explorer import explore_site

        page = _FakeNavPage('https://x.com/')

        fake_ctx = MagicMock()
        fake_ctx.new_page = AsyncMock(return_value=page)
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

        async def _fake_interact(p, max_interactions=3, **kwargs):
            p.url = 'https://x.com/dashboard/overview'
            return 1

        async def _fake_extract(page, expand_selectors=None, expand_by_keywords=False):
            return []

        async def _fake_snapshot(page):
            return {'url': page.url, 'title': '', 'elements': []}

        with patch('playwright.async_api.async_playwright', MagicMock(return_value=fake_cm)), \
             patch('apps.ui_automation.site_explorer._extract_nav_items',
                   side_effect=_fake_extract), \
             patch('apps.ui_automation.site_explorer._capture_page_snapshot',
                   side_effect=_fake_snapshot), \
             patch('apps.ui_automation.site_explorer._interact_page',
                   side_effect=_fake_interact):
            result = asyncio.run(explore_site(
                'https://x.com/', '', '',
                {'explore_mode': 'manual', 'max_pages': 20},
                storage_state={'cookies': []},
            ))

        urls = [s['url'] for s in result['page_snapshots']]
        self.assertIn('https://x.com/', urls)
        self.assertIn('https://x.com/dashboard/overview', urls)

    def test_expand_submenus_covers_generic_selectors(self):
        """P1：_expand_submenus 应查询通用折叠菜单选择器并点击可见元素。"""
        from apps.ui_automation.site_explorer import _expand_submenus

        page = MagicMock()
        el = MagicMock()
        el.is_visible = AsyncMock(return_value=True)
        el.click = AsyncMock()
        page.query_selector_all = AsyncMock(return_value=[el])
        page.wait_for_timeout = AsyncMock()

        asyncio.run(_expand_submenus(page, extra_selectors=['.custom-sub']))

        called = [c.args[0] for c in page.query_selector_all.await_args_list]
        self.assertIn('.layui-nav-more', called)
        self.assertIn('.custom-sub', called)
        self.assertTrue(el.click.await_count > 0)

    def test_expand_by_parent_keywords_clicks_parent_not_leaf(self):
        """P1：语义词兜底——父级（语义词 + javascript href）点击，叶子（真实 href）不点击。"""
        from apps.ui_automation.site_explorer import _expand_by_parent_keywords

        page = MagicMock()
        parent = MagicMock()
        parent.is_visible = AsyncMock(return_value=True)
        parent.text_content = AsyncMock(return_value='项目管理')
        parent.get_attribute = AsyncMock(return_value='javascript:;')
        parent.click = AsyncMock()

        leaf = MagicMock()
        leaf.is_visible = AsyncMock(return_value=True)
        leaf.text_content = AsyncMock(return_value='项目列表')
        leaf.get_attribute = AsyncMock(return_value='/idmp/project')
        leaf.click = AsyncMock()

        page.query_selector_all = AsyncMock(return_value=[parent, leaf])
        page.wait_for_timeout = AsyncMock()

        asyncio.run(_expand_by_parent_keywords(page))

        parent.click.assert_awaited()
        leaf.click.assert_not_awaited()


class SiteExplorerOpenOnlyTests(SimpleTestCase):
    """P1 回归：open-only 幂等——已展开子菜单不再点击，避免多轮遍历 toggle 折回。

    根因：旧逻辑每轮无条件 click 所有可见子菜单标题，多轮遍历会把已展开菜单
    反复收起，导致后续只剩顶级无子菜单项可见、页面/用例骤减。修复后仅展开未展开者。
    """

    def _submenu_el(self, aria='false', cls='el-sub-menu__title', text='系统管理'):
        el = MagicMock()
        el.is_visible = AsyncMock(return_value=True)
        el.text_content = AsyncMock(return_value=text)
        el.click = AsyncMock()

        def _get(name):
            if name == 'href':
                return None
            if name == 'class':
                return cls
            if name == 'aria-expanded':
                return aria
            return None

        el.get_attribute = AsyncMock(side_effect=_get)
        return el

    def test_is_submenu_open_reads_aria_expanded(self):
        from apps.ui_automation.site_explorer import _is_submenu_open

        async def _run(el):
            return await _is_submenu_open(el)

        self.assertTrue(asyncio.run(_run(self._submenu_el(aria='true'))))
        self.assertFalse(asyncio.run(_run(self._submenu_el(aria='false'))))

    def test_is_submenu_open_falls_back_to_parent_is_opened(self):
        from apps.ui_automation.site_explorer import _is_submenu_open

        async def _run(el):
            return await _is_submenu_open(el)

        # 国内阉割版：元素自身无 aria-expanded，由最近 submenu 容器 li 的 is-opened 判定
        opened = self._submenu_el(aria=None)
        opened.evaluate = AsyncMock(return_value='el-sub-menu is-opened')
        self.assertTrue(asyncio.run(_run(opened)))

        closed = self._submenu_el(aria=None)
        closed.evaluate = AsyncMock(return_value='el-sub-menu')
        self.assertFalse(asyncio.run(_run(closed)))

    def test_is_submenu_open_returns_false_on_error(self):
        from apps.ui_automation.site_explorer import _is_submenu_open

        el = MagicMock()
        el.get_attribute = AsyncMock(side_effect=RuntimeError('detached'))
        async def _run():
            return await _is_submenu_open(el)
        self.assertFalse(asyncio.run(_run()))

    def test_expand_submenus_skips_already_open(self):
        """核心回归：已展开标题不被点击，未展开标题被点击（open-only）。"""
        from apps.ui_automation.site_explorer import _expand_submenus

        open_el = self._submenu_el(aria='true')
        closed_el = self._submenu_el(aria='false')
        page = MagicMock()
        page.query_selector_all = AsyncMock(return_value=[open_el, closed_el])
        page.wait_for_timeout = AsyncMock()

        asyncio.run(_expand_submenus(page))

        open_el.click.assert_not_awaited()   # 已展开，跳过点击，避免 toggle 折回
        closed_el.click.assert_awaited()      # 未展开，需点击展开

    def test_expand_by_parent_keywords_open_only(self):
        """P1 回归：open-only 仅跳过「子菜单标题且已展开」，不误伤命中关键字的叶子。"""
        from apps.ui_automation.site_explorer import _expand_by_parent_keywords

        open_title = self._submenu_el(aria='true', text='系统管理')     # 已展开父菜单
        closed_title = self._submenu_el(aria='false', text='权限管理')  # 未展开父菜单
        leaf = MagicMock()                                              # 命中关键字的真实叶子
        leaf.is_visible = AsyncMock(return_value=True)
        leaf.text_content = AsyncMock(return_value='权限配置')
        leaf.click = AsyncMock()
        leaf.get_attribute = AsyncMock(side_effect=lambda name: (
            '/x' if name == 'href' else ('el-menu-item' if name == 'class' else None)
        ))
        plain = MagicMock()                                             # 命中关键字的普通元素（非标题）
        plain.is_visible = AsyncMock(return_value=True)
        plain.text_content = AsyncMock(return_value='日志中心')
        plain.click = AsyncMock()
        plain.get_attribute = AsyncMock(side_effect=lambda name: (
            None if name == 'href' else ('plain-div' if name == 'class' else 'false')
        ))

        page = MagicMock()
        page.query_selector_all = AsyncMock(
            return_value=[open_title, closed_title, leaf, plain])
        page.wait_for_timeout = AsyncMock()

        asyncio.run(_expand_by_parent_keywords(page))

        open_title.click.assert_not_awaited()   # 仅「标题且已展开」才跳过
        closed_title.click.assert_awaited()      # 未展开父菜单仍点击展开
        leaf.click.assert_not_awaited()          # 真实链接叶子不点击
        plain.click.assert_awaited()             # 非标题元素不被 open-only 误伤

    def test_is_submenu_open_via_aria_opened(self):
        """明确覆盖：元素自身 aria-expanded='true' 即判定已展开（标准 a11y 路径）。"""
        from apps.ui_automation.site_explorer import _is_submenu_open

        async def _run(el):
            return await _is_submenu_open(el)

        el = self._submenu_el(aria='true')
        # 走 aria 分支，不应回退到 evaluate；明确断言返回 True
        self.assertTrue(asyncio.run(_run(el)))


class SiteExplorerExtractResilienceTests(SimpleTestCase):
    """§3.1.3 主循环健壮性支撑：_extract_nav_items 对菜单缺失/异常 resilient，
    返回空列表而非抛异常 —— 使主循环进入「空 items 重试」分支而非崩溃退出。"""

    def _make_page(self, wait_side_effect, query_side_effect=None):
        page = MagicMock()
        page.wait_for_selector = AsyncMock(side_effect=wait_side_effect)
        page.query_selector_all = AsyncMock(
            side_effect=query_side_effect if query_side_effect is not None
            else [])
        page.wait_for_timeout = AsyncMock()
        page.evaluate = AsyncMock(return_value='')
        return page

    def test_extract_nav_items_empty_when_no_menu(self):
        """菜单容器未挂载（wait_for_selector 超时）时返回 [] 不抛异常。"""
        from apps.ui_automation.site_explorer import _extract_nav_items
        page = self._make_page(wait_side_effect=TimeoutError('menu not ready'))
        items = asyncio.run(_extract_nav_items(page))
        self.assertEqual(items, [])

    def test_extract_nav_items_resilient_to_query_errors(self):
        """菜单组件未挂载导致 query_selector_all 抛异常时，仍返回 [] 不崩溃。"""
        from apps.ui_automation.site_explorer import _extract_nav_items
        page = self._make_page(
            wait_side_effect=Exception('timeout'),
            query_side_effect=Exception('detached'),
        )
        items = asyncio.run(_extract_nav_items(page))
        self.assertEqual(items, [])


class SiteExplorerAccordionTests(SimpleTestCase):
    """§3.1.4：手风琴(unique-opened)菜单支持 + P0 子菜单容器过滤。

    根因（治为 CRM 实测）：el-menu 启用 unique-opened，同时只允许展开一个子菜单，
    "先全展开再统一采集"结构性失效（点第 N 个必折回第 N-1 个）；叠加 li.el-sub-menu
    容器被 [role=menuitem] 误选为导航项（其 class 无 __title，旧判断漏网）→
    11 个伪叶子空耗轮次 → 探索仅采到 3 页。
    """

    # ── P0：子菜单容器过滤 ──

    def test_container_class_is_recognized_as_submenu(self):
        """li.el-sub-menu 容器（class 无 __title）必须被识别，否则会被当成导航项点击。"""
        from apps.ui_automation.site_explorer import _is_submenu_title_or_container

        for cls in ('el-sub-menu', 'el-sub-menu is-opened', 'el-submenu',
                    'ant-menu-submenu', 'el-sub-menu__title', 'ant-menu-submenu-title'):
            with self.subTest(cls=cls):
                self.assertTrue(_is_submenu_title_or_container(cls))

    def test_plain_menu_item_is_not_treated_as_submenu(self):
        """真正的叶子 .el-menu-item 不能被误判为子菜单而遭排除。"""
        from apps.ui_automation.site_explorer import _is_submenu_title_or_container

        for cls in ('el-menu-item', 'el-menu-item is-active', 'ant-menu-item', ''):
            with self.subTest(cls=cls):
                self.assertFalse(_is_submenu_title_or_container(cls))

    # ── 手风琴探测 ──

    def _accordion_page(self, accordion):
        """模拟页面：accordion=True 时，点第 N 个子菜单会折叠第 N-1 个。"""
        opened = set()

        def _mk(idx):
            el = MagicMock()

            async def _click(*a, **k):
                if accordion:
                    opened.clear()
                opened.add(idx)

            async def _get(name):
                if name == 'aria-expanded':
                    return 'true' if idx in opened else 'false'
                return None

            el.click = AsyncMock(side_effect=_click)
            el.get_attribute = AsyncMock(side_effect=_get)
            return el

        els = [_mk(0), _mk(1)]
        page = MagicMock()
        page.query_selector_all = AsyncMock(return_value=els)
        page.wait_for_timeout = AsyncMock()
        return page

    def test_detect_accordion_true_when_previous_folds(self):
        """点第二个后第一个被折回 → 判定为手风琴。"""
        from apps.ui_automation.site_explorer import _detect_accordion
        page = self._accordion_page(accordion=True)
        self.assertTrue(asyncio.run(_detect_accordion(page)))

    def test_detect_accordion_false_when_multi_open(self):
        """多个子菜单可同时展开 → 非手风琴，应走原遍历路径。"""
        from apps.ui_automation.site_explorer import _detect_accordion
        page = self._accordion_page(accordion=False)
        self.assertFalse(asyncio.run(_detect_accordion(page)))

    # ── 两阶段遍历之阶段 1：菜单枚举 ──

    def _tree_page(self):
        """DOM 祖先链枚举的桩：1 个顶级叶子 + 1 个子菜单（含 2 个叶子）。

        2026-10-15：枚举改为直接读 DOM 结构（page.evaluate），不再点击展开。
        夹具因此返回结构化数据，并额外放入一条危险项与一条重复项，
        用于锁定"危险关键词过滤 + (祖先链, 文本) 去重"契约。
        """
        raw = [
            {'dom_index': 0, 'text': '工作台', 'parent_chain': [], 'parent_index': None},
            {'dom_index': 1, 'text': '线索分配', 'parent_chain': [0], 'parent_index': 0},
            {'dom_index': 2, 'text': '我的线索', 'parent_chain': [0], 'parent_index': 0},
            {'dom_index': 3, 'text': '删除线索', 'parent_chain': [0], 'parent_index': 0},
            {'dom_index': 1, 'text': '线索分配', 'parent_chain': [0], 'parent_index': 0},
        ]
        page = MagicMock()
        page.evaluate = AsyncMock(return_value=raw)
        return page

    def test_enumerate_menu_tree_collects_top_and_nested(self):
        """顶级叶子 parent_index=None，子菜单下叶子记录其父菜单序号。"""
        from apps.ui_automation.site_explorer import _enumerate_menu_tree
        queue = asyncio.run(_enumerate_menu_tree(self._tree_page()))

        self.assertEqual(len(queue), 3)
        by_text = {q['text']: q for q in queue}
        self.assertIsNone(by_text['工作台']['parent_index'])
        self.assertEqual(by_text['线索分配']['parent_index'], 0)
        self.assertEqual(by_text['我的线索']['parent_index'], 0)
        # 2026-10-15 新契约：多级祖先链 + 危险项过滤 + 去重
        self.assertEqual(by_text['工作台']['parent_chain'], [])
        self.assertEqual(by_text['线索分配']['parent_chain'], [0])
        self.assertNotIn('删除线索', by_text, '危险关键词叶子必须被过滤')

    def test_enumerate_menu_tree_has_unique_dom_index(self):
        """同一叶子在多个父菜单展开轮次中不应被重复登记。"""
        from apps.ui_automation.site_explorer import _enumerate_menu_tree
        queue = asyncio.run(_enumerate_menu_tree(self._tree_page()))
        idxs = [q['dom_index'] for q in queue]
        self.assertEqual(len(idxs), len(set(idxs)))

    # ── 两阶段遍历之阶段 2：open-only 展开 ──

    def test_traverse_skips_expand_when_parent_already_open(self):
        """关键回归：SPA 跳转后路由激活的父菜单已被自动展开，再点击反而是折叠。

        实测根因：expand 无条件点击 → "成功跳转/失败"交替出现 → no_progress_rounds
        累积到 5 → 提前终止 → 只采 2 页。必须先判已展开、仅对折叠态点击。
        """
        from apps.ui_automation.site_explorer import _traverse_accordion_menu

        title = MagicMock()

        async def _tget(name):
            if name == 'aria-expanded':
                return 'true'          # 父菜单已被路由激活自动展开
            if name == 'class':
                return 'el-sub-menu__title'
            return None

        title.get_attribute = AsyncMock(side_effect=_tget)
        title.click = AsyncMock()

        leaf = MagicMock()

        async def _lget(name):
            return 'el-menu-item' if name == 'class' else None

        leaf.get_attribute = AsyncMock(side_effect=_lget)
        leaf.is_visible = AsyncMock(return_value=True)
        leaf.text_content = AsyncMock(return_value='我的线索')
        leaf.click = AsyncMock()

        page = MagicMock()
        page.url = 'http://x/lead/assign'

        async def _qsa(sel):
            if sel == '.el-sub-menu__title':
                return [title]
            if sel == '.el-menu-item':
                return [leaf]
            return []

        page.query_selector_all = AsyncMock(side_effect=_qsa)
        page.wait_for_timeout = AsyncMock()

        queue = [{'text': '我的线索', 'dom_index': 2, 'parent_index': 0}]
        ctx = {
            'target_url': 'http://x/',
            'visited_urls': set(),
            'visited_keys': set(),
            'page_snapshots': [],
            'max_pages': 5,
            'max_interactions': 1,
            'explore_start': 0.0,
            'explore_deadline': 10 ** 9,
        }
        with patch('apps.ui_automation.site_explorer._capture_page_snapshot', return_value={}):
            with patch('apps.ui_automation.site_explorer._interact_page', return_value=0):
                visited_n = asyncio.run(_traverse_accordion_menu(page, queue, ctx))

        title.click.assert_not_awaited()   # 已展开 → 绝不能再点（点了=折叠）
        leaf.click.assert_awaited()        # 叶子仍应被点击
        self.assertEqual(visited_n, 1)     # 正常计入新页面

    # ── 模态弹窗清理（"新建目标"类弹窗遮死全页的根因）──

    def _modal_page(self, has_modal, close_visible=False):
        page = MagicMock()
        page.evaluate = AsyncMock(return_value=has_modal)
        page.wait_for_timeout = AsyncMock()
        page.keyboard.press = AsyncMock()
        loc = MagicMock()
        loc.first = loc
        loc.is_visible = AsyncMock(return_value=close_visible)
        loc.click = AsyncMock()
        page.locator = MagicMock(return_value=loc)
        return page

    def test_dismiss_modals_noop_when_no_modal(self):
        """无可见弹窗时不做任何按键/点击，避免误伤正常页面。"""
        from apps.ui_automation.site_explorer import _dismiss_modals
        page = self._modal_page(has_modal=False)
        self.assertFalse(asyncio.run(_dismiss_modals(page)))
        page.keyboard.press.assert_not_awaited()

    def test_dismiss_modals_escapes_when_no_close_button(self):
        """有弹窗但找不到关闭按钮时，按 ESC 兜底关闭。"""
        from apps.ui_automation.site_explorer import _dismiss_modals
        page = self._modal_page(has_modal=True, close_visible=False)
        self.assertTrue(asyncio.run(_dismiss_modals(page)))
        page.keyboard.press.assert_awaited_once_with('Escape')


class SiteExplorerMultiSiteTests(SimpleTestCase):
    """多站点遍历（2026-10-15）：domains 里的完整 URL 也是遍历目标。

    背景：用户把测试环境 http://192.168.2.68:6089/ 填进 domains，
    「两个都是有用的」——只采流量不遍历等于白填。
    """

    def test_resolve_sites_includes_full_urls_from_domains(self):
        from apps.ui_automation.site_explorer import _resolve_explore_sites
        sites = _resolve_explore_sites(
            'http://192.168.2.33:1236/',
            {'domains': ['http://192.168.2.68:6089/']},
        )
        self.assertEqual(
            sites,
            ['http://192.168.2.33:1236/', 'http://192.168.2.68:6089/'])

    def test_resolve_sites_dedupes_target_with_and_without_slash(self):
        from apps.ui_automation.site_explorer import _resolve_explore_sites
        sites = _resolve_explore_sites(
            'http://a.com/',
            {'domains': ['http://a.com', 'http://a.com/']},
        )
        self.assertEqual(sites, ['http://a.com/'])

    def test_resolve_sites_ignores_bare_hostnames(self):
        """纯 hostname 只做流量白名单，不当遍历站点。"""
        from apps.ui_automation.site_explorer import _resolve_explore_sites
        sites = _resolve_explore_sites(
            'http://a.com', {'domains': ['api.a.com', 'cdn.a.com']})
        self.assertEqual(sites, ['http://a.com'])

    def test_resolve_sites_string_domains_tolerated(self):
        """domains 误传逗号/空格分隔字符串也要容错（序列化器未强制 list）。"""
        from apps.ui_automation.site_explorer import _resolve_explore_sites
        sites = _resolve_explore_sites(
            'http://a.com', {'domains': 'http://b.com, http://c.com'})
        self.assertEqual(sites, ['http://a.com', 'http://b.com', 'http://c.com'])

    def test_resolve_sites_empty_domains(self):
        from apps.ui_automation.site_explorer import _resolve_explore_sites
        self.assertEqual(_resolve_explore_sites('http://a.com', {}), ['http://a.com'])
        self.assertEqual(_resolve_explore_sites('http://a.com', None), ['http://a.com'])

    def _run_traverse(self, ctx_overrides=None):
        import time as _time
        from unittest.mock import AsyncMock, patch
        from apps.ui_automation import site_explorer

        page = MagicMock()
        page.goto = AsyncMock()
        page.url = 'http://site-a/'
        page.wait_for_timeout = AsyncMock()
        with patch.object(site_explorer, '_capture_page_snapshot',
                          new_callable=AsyncMock,
                          return_value={'url': 'http://site-a/'}), \
             patch.object(site_explorer, '_interact_page',
                          new_callable=AsyncMock, return_value=0), \
             patch.object(site_explorer, '_detect_accordion',
                          new_callable=AsyncMock, return_value=False), \
             patch.object(site_explorer, '_extract_nav_items',
                          new_callable=AsyncMock, return_value=[]):
            ctx = {
                'target_url': 'http://site-a/',
                'visited_urls': set(),
                'visited_keys': set(),
                'page_snapshots': [],
                'max_pages': 20,
                'max_interactions': 3,
                'max_depth': 5,
                'explore_start': _time.monotonic(),
                'explore_deadline': 900,
                'menu_expand_selectors': [],
                'menu_expand_by_keywords': False,
                'accordion_override': None,
            }
            ctx.update(ctx_overrides or {})
            pages = asyncio.run(
                site_explorer._traverse_site_pages(page, 'http://site-a/', ctx))
        return pages, ctx

    def test_traverse_site_pages_snapshots_home(self):
        pages, ctx = self._run_traverse()
        self.assertEqual(len(ctx['page_snapshots']), 1, '首页必须采集快照')
        self.assertEqual(pages, 1)

    def test_traverse_site_pages_respects_site_deadline(self):
        """站点级预算耗尽必须立即停止（不能挤占后续站点）。"""
        import time as _time
        pages, ctx = self._run_traverse({
            'explore_start': _time.monotonic() - 10,
            'explore_deadline': 1,
        })
        self.assertEqual(pages, 1, '预算耗尽仍应保留首页快照并安全返回')


class SiteExplorerSiteNavigationTests(SimpleTestCase):
    """登录后的 SPA 落地页必须保留（2026-10-15 原型站事故）。

    实测：原型站登录态纯内存（localStorage/sessionStorage 全空），登录后落在
    /console；一旦 page.goto(target_url) 整页刷新，路由守卫打回 /login，
    遍历器连续 20 轮提取不到菜单、预算全废（表现为"打开原型登录后就关闭浏览器"）。
    """

    def _page(self, url, has_pwd=False):
        page = MagicMock()
        page.url = url
        pwd = MagicMock()
        pwd.is_visible = AsyncMock(return_value=True)

        async def _qs(sel):
            if sel == 'input[type=password]' and has_pwd:
                return pwd
            return None

        page.query_selector = AsyncMock(side_effect=_qs)
        return page

    def test_keeps_login_landing_page(self):
        from apps.ui_automation.site_explorer import _need_site_navigation
        page = self._page('http://site-a/console')
        self.assertFalse(
            asyncio.run(_need_site_navigation(page, 'http://site-a/')),
            '登录后的业务落地页必须保留，不得整页刷新')

    def test_navigates_when_still_on_login_path(self):
        from apps.ui_automation.site_explorer import _need_site_navigation
        page = self._page('http://site-a/login')
        self.assertTrue(asyncio.run(_need_site_navigation(page, 'http://site-a/')))

    def test_navigates_when_password_box_visible(self):
        from apps.ui_automation.site_explorer import _need_site_navigation
        page = self._page('http://site-a/', has_pwd=True)
        self.assertTrue(
            asyncio.run(_need_site_navigation(page, 'http://site-a/')),
            '仍能看到密码框 = 还在登录页，必须导航')

    def test_navigates_on_host_change(self):
        from apps.ui_automation.site_explorer import _need_site_navigation
        page = self._page('http://other-host/index')
        self.assertTrue(asyncio.run(_need_site_navigation(page, 'http://site-a/')))


class SiteExplorerNavEntryTests(SimpleTestCase):
    """无侧边栏 SPA 的导航入口识别（2026-10-15 原型站 /console）。

    原型站没有任何侧边栏菜单（a[href]=0，[role=menuitem] 全是隐藏下拉项），
    唯一可见入口是 el-button「全部项目 →」「查看全部 →」。旧提取器 0 项 →
    遍历器原地空转。此处同时锁定"按钮导航只收页面级入口"的保守边界。
    """

    def _page_with_buttons(self, specs):
        """specs: [(text, visible, inside_dialog)]"""
        btns = []
        for text, visible, in_dialog in specs:
            el = MagicMock()
            el.is_visible = AsyncMock(return_value=visible)
            el.text_content = AsyncMock(return_value=text)
            el.evaluate = AsyncMock(return_value=in_dialog)
            btns.append(el)

        page = MagicMock()

        async def _qsa(sel):
            if sel == 'button':
                return btns
            return []

        page.query_selector_all = AsyncMock(side_effect=_qsa)
        page.wait_for_selector = AsyncMock()
        return page

    def test_extract_nav_items_picks_page_level_buttons(self):
        from apps.ui_automation import site_explorer
        page = self._page_with_buttons([
            ('全部项目 →', True, False),
            ('查看全部 →', True, False),
            ('保存', True, False),          # 数据变更动词 → 排除
            ('删除', True, False),          # 危险关键词 → 排除
            ('确认提交', True, False),
            ('新建项目', True, False),
            ('供应商详情', True, True),      # 弹窗内 → 排除
            ('隐藏入口', False, False),      # 不可见 → 排除
        ])
        with patch.object(site_explorer, '_expand_submenus',
                          new_callable=AsyncMock):
            items = asyncio.run(site_explorer._extract_nav_items(page))
        self.assertEqual([i['text'] for i in items], ['全部项目 →', '查看全部 →'])
        self.assertTrue(all(i['kind'] == 'button' for i in items))
        self.assertTrue(all(i['href'] is None for i in items))


class _FakeEvaluatePage:
    """页面替身：只实现 capture_page_snapshot_js 用到的接口。

    通过 api 参数切换 Page 语义：
    - 'browser_use'：evaluate 返回 JSON 字符串，identity 走 get_url()/get_title()
    - 'playwright'：evaluate 直接返回 list，identity 走 .url / title()
    """

    def __init__(self, elements, url='https://x.com/a', title='A', api='browser_use',
                 raw=None):
        self._elements = elements
        self._url = url
        self._title = title
        self._api = api
        self._raw = raw
        self.evaluate_calls = 0

    async def evaluate(self, _js, *_args):
        self.evaluate_calls += 1
        if self._raw is not None:
            return self._raw
        return json.dumps(self._elements) if self._api == 'browser_use' else self._elements

    # browser-use 风格
    async def get_url(self):
        return self._url

    async def get_title(self):
        return self._title

    # playwright 风格
    @property
    def url(self):
        return self._url

    async def title(self):
        return self._title


class CapturePageSnapshotJsTests(SimpleTestCase):
    """AI 探索模式的页面快照采集（纯 evaluate 版）。

    与 manual 版 _capture_page_snapshot 的契约必须一致：产出 {url, title,
    elements:[{..., index, locator}]}，因为 Stage3.5 UI 用例生成只认这一种结构。
    """

    def test_browser_use_page_json_string_result(self):
        from apps.ui_automation.site_explorer import capture_page_snapshot_js

        page = _FakeEvaluatePage([
            {'tag': 'button', 'text': '新建项目', 'id': 'btn-new'},
            {'tag': 'link', 'text': '项目列表', 'href': '/projects/list', 'id': ''},
            {'tag': 'input', 'type': 'text', 'placeholder': '请输入名称',
             'name': 'name', 'id': ''},
        ], url='https://x.com/console', title='控制台')
        snap = asyncio.run(capture_page_snapshot_js(page))

        self.assertEqual(snap['url'], 'https://x.com/console')
        self.assertEqual(snap['title'], '控制台')
        self.assertEqual(len(snap['elements']), 3)
        self.assertEqual([e['index'] for e in snap['elements']], [1, 2, 3])
        self.assertEqual(snap['elements'][0]['locator']['strategy'], 'css')
        self.assertIn('新建项目', snap['elements'][0]['locator']['value'])
        # 链接用 href 定位，输入框用 id → name → placeholder
        self.assertEqual(snap['elements'][1]['locator']['value'],
                         'a[href="/projects/list"]')
        # 输入框优先级：id → name → placeholder（此处无 id，回落 name）
        self.assertEqual(snap['elements'][2]['locator']['strategy'], 'name')
        self.assertEqual(snap['elements'][2]['locator']['backups'][0]['strategy'],
                         'placeholder')
        self.assertEqual(page.evaluate_calls, 1, '只允许一次 evaluate（AI 模式每步都采）')

    def test_playwright_page_list_result(self):
        from apps.ui_automation.site_explorer import capture_page_snapshot_js

        page = _FakeEvaluatePage(
            [{'tag': 'button', 'text': '登录', 'id': 'submit'}], api='playwright')
        snap = asyncio.run(capture_page_snapshot_js(page))
        self.assertEqual(len(snap['elements']), 1)
        self.assertEqual(snap['url'], 'https://x.com/a')
        self.assertEqual(snap['title'], 'A')

    def test_malformed_result_yields_empty_elements_not_crash(self):
        """evaluate 返回非 JSON / 非 list（如 None、裸字符串）时必须降级为空，
        不能抛错——钩子跑在 Agent 主循环里，抛错会打断探索。"""
        from apps.ui_automation.site_explorer import capture_page_snapshot_js

        for raw in (None, 'not-json', '{"a": 1}', 42):
            page = _FakeEvaluatePage([], raw=raw)
            snap = asyncio.run(capture_page_snapshot_js(page))
            self.assertEqual(snap['elements'], [], f'raw={raw!r} 应降级为空元素')

    def test_max_elements_caps_collection(self):
        from apps.ui_automation.site_explorer import capture_page_snapshot_js

        page = _FakeEvaluatePage(
            [{'tag': 'button', 'text': f'b{i}', 'id': ''} for i in range(500)])
        snap = asyncio.run(capture_page_snapshot_js(page, max_elements=10))
        self.assertEqual(len(snap['elements']), 10)

    def test_snapshot_has_business_extension_fields(self):
        """回归 2026-11-23 事故：AI 探索快照此前缺 page_id/form_fields/outbound_links，
        导致页面图 0 边。两条链路（manual / AI）快照字段必须同构。"""
        from apps.ui_automation.site_explorer import capture_page_snapshot_js

        page = _FakeEvaluatePage([
            {'tag': 'link', 'text': '项目资金台账', 'href': '/finance/ledger', 'id': ''},
            {'tag': 'input', 'type': 'text', 'placeholder': '请输入单号',
             'name': 'billNo', 'id': ''},
        ], url='https://x.com/finance/dashboard?status=pending', title='资金驾驶舱')
        snap = asyncio.run(capture_page_snapshot_js(page))

        # page_id 保留业务 query（状态是流转证据）
        self.assertEqual(snap['page_id'], '/finance/dashboard?status=pending')
        # form_fields 只留业务属性
        self.assertEqual(len(snap['form_fields']), 1)
        self.assertEqual(snap['form_fields'][0]['name'], 'billNo')
        # 静态出边：从 href 派生，目标规范化
        self.assertEqual(len(snap['outbound_links']), 1)
        edge = snap['outbound_links'][0]
        self.assertEqual(edge['from'], '/finance/dashboard?status=pending')
        self.assertEqual(edge['to'], '/finance/ledger')
        self.assertIn('项目资金台账', edge['trigger'])
        self.assertFalse(edge['observed_url_change'])

    def test_static_outbound_skips_self_and_non_navigation(self):
        from apps.ui_automation.site_explorer import _static_outbound_links

        edges = _static_outbound_links('https://x.com/finance/ledger', [
            {'tag': 'link', 'text': '当前页', 'href': '/finance/ledger', 'index': 1},
            {'tag': 'link', 'text': '锚点', 'href': '#top', 'index': 2},
            {'tag': 'link', 'text': '脚本', 'href': 'javascript:void(0)', 'index': 3},
            {'tag': 'button', 'text': '详情', 'index': 4},
        ])
        self.assertEqual(edges, [], '自环/锚点/JS/按钮都不应产出边')


class PageIdNormalizationTests(SimpleTestCase):
    """page_id 规范化回归（2026-11-23）：业务 query 必须保留，纯数字 ID 脱敏。"""

    def test_business_query_preserved(self):
        from apps.ui_automation.site_explorer import _normalize_page_id

        out = _normalize_page_id('https://x.com/finance/ledger?status=pending&tab=detail')
        self.assertEqual(out, '/finance/ledger?status=pending&tab=detail')

    def test_numeric_path_and_tracking_query_scrubbed(self):
        from apps.ui_automation.site_explorer import _normalize_page_id

        out = _normalize_page_id('https://x.com/finance/ledger/12345?status=pending&t=99999')
        self.assertEqual(out, '/finance/ledger/{id}?status=pending')

    def test_plain_path_unchanged(self):
        from apps.ui_automation.site_explorer import _normalize_page_id

        self.assertEqual(_normalize_page_id('https://x.com/index'), '/index')


class SnapshotEnrichedFieldsTests(SimpleTestCase):
    """快照新增 page_id / form_fields / outbound_links，且旧字段不变。"""

    def test_capture_snapshot_includes_enriched_fields(self):
        from apps.ui_automation.site_explorer import _capture_page_snapshot

        class _El:
            def __init__(self, tag, attrs, text=''):
                self.tag, self.attrs, self._text = tag, attrs, text

            async def is_visible(self):
                return True

            async def text_content(self):
                return self._text

            async def get_attribute(self, name):
                return self.attrs.get(name)

        class _Page:
            url = 'https://x.com/finance/ledger?status=pending'

            async def title(self):
                return '台账'

            async def query_selector_all(self, sel):
                if sel == 'button':
                    return [_El('button', {'id': 'btn-add'}, '新增')]
                if sel == 'input:not([type=hidden])':
                    return [_El('input', {'name': 'amount', 'placeholder': '金额'})]
                return []

        snap = asyncio.run(_capture_page_snapshot(_Page()))
        self.assertEqual(snap['page_id'], '/finance/ledger?status=pending')
        self.assertEqual(snap['title'], '台账')
        self.assertEqual(len(snap['elements']), 2)
        self.assertEqual(snap['outbound_links'], [])
        self.assertEqual(len(snap['form_fields']), 1)
        self.assertEqual(snap['form_fields'][0]['name'], 'amount')


class InteractionOutboundTests(SimpleTestCase):
    """按钮点击前后 URL 变化必须被记为出边（JS 跳转无 href 时的唯一证据）。"""

    def test_url_change_records_outbound(self):
        from apps.ui_automation.site_explorer import _interact_page

        class _El:
            async def text_content(self):
                return '查看'

            async def click(self, timeout=0):
                page.url = 'https://x.com/finance/ledger/detail?id=88231'

        class _Page:
            url = 'https://x.com/finance/ledger?status=pending'

            async def query_selector_all(self, sel):
                return [_El()] if sel == 'button:not([disabled])' else []

            async def wait_for_timeout(self, ms):
                pass

        page = _Page()
        links = []
        clicked = asyncio.run(_interact_page(page, max_interactions=1, outbound_links=links))
        self.assertEqual(clicked, 1)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]['from'], '/finance/ledger?status=pending')
        self.assertEqual(links[0]['to'], '/finance/ledger/detail?id={id}')
        self.assertIn('查看', links[0]['trigger'])
        self.assertTrue(links[0]['observed_url_change'])
