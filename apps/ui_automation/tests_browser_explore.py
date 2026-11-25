"""browser-use AI 探索采集测试（不依赖真实浏览器 / LLM，全部 mock）。

2026-10-15 起流量采集改 CDP Network 域自采集（record_har_path 在
browser_use 0.10.1 里是死代码，录出的 HAR 恒空），测试同步改为
「模拟 CDP 事件」：从 session mock 的 cdp_client.register.* 上取回
注册的 handler，直接喂 synthetic 事件 params。
"""

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

from django.test import TestCase, SimpleTestCase

from apps.ui_automation import browser_explore
from apps.ui_automation.browser_explore import (
    BrowserUseUnavailable,
    _agent_llm_failure_hint,
    _build_agent_llm,
    _CdpTrafficRecorder,
    _force_same_tab_navigation,
    _preflight_llm,
    capture_traffic_ai,
)


class _HistoryStub:
    """AgentHistoryList 替身：只实现本模块用到的 errors()/__len__。"""

    def __init__(self, errors, steps=5):
        self._errors = errors
        self._steps = steps

    def errors(self):
        return self._errors

    def __len__(self):
        return self._steps


def _fake_llm(ainvoke=None):
    """构造一个可被 _preflight_llm 使用的假 LLM。

    2026-10-16 起 capture_traffic_ai 在建 Agent 前会调 _preflight_llm，
    而预检必须能 await llm.ainvoke(...)——纯 MagicMock 不可 await，
    会让预检走满 4 次退避再误报「网关不可用」。
    """
    llm = MagicMock()
    llm.base_url = 'http://llm.local/v1'
    llm.model = 'fake-model'
    llm.ainvoke = ainvoke or AsyncMock(return_value=MagicMock())
    return llm


def _cdp_request_event(request_id, url, method='GET', resource_type='xhr',
                       headers=None, post_data=None, redirect=False):
    """构造 Network.requestWillBeSent 事件 params。"""
    req = {'url': url, 'method': method, 'headers': headers or []}
    if post_data is not None:
        req['postData'] = post_data
    params = {
        'requestId': request_id,
        'request': req,
        'type': resource_type,
    }
    if redirect:
        params['redirectResponse'] = {'status': 302}
    return params


def _cdp_response_event(request_id, status=200):
    """构造 Network.responseReceived 事件 params。"""
    return {
        'requestId': request_id,
        'response': {'status': status, 'url': 'https://api.shop.com/x'},
    }


class _FakeBrowserUsePage:
    """browser-use Page 替身：只实现快照采集用到的 evaluate/get_url/get_title。

    注意 evaluate 返回 **JSON 字符串**（browser-use 语义），与 Playwright
    直接返回 list 的语义不同——两套都要能解析。
    """

    def __init__(self, url, elements, title='Fake', evaluate_error=None):
        self._url = url
        self._elements = elements
        self._title = title
        self._evaluate_error = evaluate_error

    async def evaluate(self, _js, *_args):
        if self._evaluate_error is not None:
            raise self._evaluate_error
        return json.dumps(self._elements)

    async def get_url(self):
        return self._url

    async def get_title(self):
        return self._title


_BUTTON_ELEMENT = {'tag': 'button', 'text': '新建项目', 'id': 'btn-new'}
_LINK_ELEMENT = {'tag': 'link', 'text': '项目列表', 'href': '/projects/list', 'id': ''}


class CdpTrafficRecorderTests(SimpleTestCase):
    """CDP 采集器单测：过滤契约、HAR 结构、重定向去重、状态回填。"""

    def _recorder_with_events(self, allow_domains, events):
        recorder = _CdpTrafficRecorder(allow_domains)
        cdp = MagicMock()
        recorder.attach(cdp)
        handlers = {
            'request': cdp.register.Network.requestWillBeSent.call_args[0][0],
            'response': cdp.register.Network.responseReceived.call_args[0][0],
        }
        for kind, payload in events:
            handlers[kind](payload, 'sess-1')
        return recorder

    def test_filters_by_allow_domains(self):
        rec = self._recorder_with_events(
            {'api.shop.com'},
            [
                ('request', _cdp_request_event('1', 'https://api.shop.com/api/login', 'POST')),
                ('request', _cdp_request_event('2', 'https://api.shop.com/api/users')),
                ('request', _cdp_request_event('3', 'https://google-analytics.com/collect')),
                ('request', _cdp_request_event('4', 'https://cdn.jsdelivr.net/lib.js', resource_type='Script')),
            ],
        )
        self.assertEqual(rec.request_count, 2)
        urls = [e['request']['url'] for e in rec.to_har()['log']['entries']]
        self.assertIn('https://api.shop.com/api/login', urls)
        self.assertIn('https://api.shop.com/api/users', urls)
        self.assertNotIn('https://google-analytics.com/collect', urls)

    def test_target_registrable_domain_fallback(self):
        # domains 为空时白名单 = target_url 注册域（_build_allow_domains 负责），
        # 这里直接验证 recorder 对白名单集合的过滤语义
        rec = self._recorder_with_events(
            {'shop.com'},
            [
                ('request', _cdp_request_event('1', 'https://www.shop.com/api/a')),
                ('request', _cdp_request_event('2', 'https://api.shop.com/api/b')),
                ('request', _cdp_request_event('3', 'https://cdn.jsdelivr.net/c', resource_type='Script')),
            ],
        )
        urls = [e['request']['url'] for e in rec.to_har()['log']['entries']]
        self.assertEqual(len(urls), 2)
        self.assertNotIn('https://cdn.jsdelivr.net/c', urls)

    def test_resource_type_filter_keeps_only_api_like(self):
        rec = self._recorder_with_events(
            {'shop.com'},
            [
                ('request', _cdp_request_event('1', 'https://www.shop.com/api/x', resource_type='Fetch')),
                ('request', _cdp_request_event('2', 'https://www.shop.com/app.js', resource_type='Script')),
                ('request', _cdp_request_event('3', 'https://www.shop.com/logo.png', resource_type='Image')),
                ('request', _cdp_request_event('4', 'https://www.shop.com/style.css', resource_type='Stylesheet')),
                # websocket 且 URL 像 API 才留（_looks_like_api：路径含 /api/ 等标记）
                ('request', _cdp_request_event('5', 'wss://www.shop.com/api/ws', resource_type='WebSocket')),
                # websocket 但不像 API 丢弃
                ('request', _cdp_request_event('6', 'wss://www.shop.com/', resource_type='WebSocket')),
            ],
        )
        urls = [e['request']['url'] for e in rec.to_har()['log']['entries']]
        self.assertEqual(urls, ['https://www.shop.com/api/x', 'wss://www.shop.com/api/ws'])

    def test_redirect_same_request_id_recorded_once(self):
        rec = self._recorder_with_events(
            {'shop.com'},
            [
                ('request', _cdp_request_event('1', 'https://www.shop.com/api/old')),
                ('request', _cdp_request_event('1', 'https://www.shop.com/api/new', redirect=True)),
            ],
        )
        self.assertEqual(rec.request_count, 1, '同一 requestId 只能记一次（保留原始 URL）')
        url = rec.to_har()['log']['entries'][0]['request']['url']
        self.assertEqual(url, 'https://www.shop.com/api/old')

    def test_response_status_backfills_entry(self):
        rec = self._recorder_with_events(
            {'shop.com'},
            [
                ('request', _cdp_request_event('1', 'https://www.shop.com/api/a')),
                ('response', _cdp_response_event('1', 201)),
                ('response', _cdp_response_event('999', 500)),  # 未知 requestId 忽略
            ],
        )
        entry = rec.to_har()['log']['entries'][0]
        self.assertEqual(entry['response']['status'], 201)

    def test_har_entry_shape_matches_importer_contract(self):
        rec = self._recorder_with_events(
            {'shop.com'},
            [
                ('request', _cdp_request_event(
                    '1', 'https://www.shop.com/api/login?from=pc', 'POST',
                    headers=[{'name': 'content-type', 'value': 'application/json'},
                             {'name': ':authority', 'value': 'www.shop.com'}],
                    post_data='{"user": "admin"}')),
            ],
        )
        entry = rec.to_har()['log']['entries'][0]
        req = entry['request']
        self.assertEqual(req['method'], 'POST')
        self.assertEqual(req['queryString'], [{'name': 'from', 'value': 'pc'}])
        self.assertEqual(req['postData']['mimeType'], 'application/json')
        self.assertEqual(req['postData']['text'], '{"user": "admin"}')
        header_names = {h['name'] for h in req['headers']}
        self.assertIn('content-type', header_names)
        self.assertNotIn(':authority', header_names, 'HTTP/2 伪头必须剔除')

    def test_attach_must_not_register_target_attached_handler(self):
        """回归（2026-10-16 事故）：采集器**不得**注册 Target.attachedToTarget。

        曾用它给 agent 新开的标签页补开 Network 域。但该注册会让新 target 在
        ``Target.createTarget`` 返回后**立即从 browser-use 的 SessionManager 里消失**
        （Failed to set viewport for new tab / Target not found），导致
        ``on_SwitchTabEvent`` 抛错、``on_NavigateToUrlEvent`` 断言
        ``agent_focus_target_id == target_id`` 失败 ⇒ **一切 new_tab 导航被整条否决**。
        流水线因此从未打开 domains 里配置的测试环境，接口采集恒为 0。

        二分复现（debug_scripts/smoke_new_tab_repro.py）：
        裸 session ✅ ／ 仅挂 Network ✅ ／ 仅挂 Target.attachedToTarget ❌
        """
        rec = _CdpTrafficRecorder({'shop.com'})
        cdp = MagicMock()
        rec.attach(cdp)
        cdp.register.Target.attachedToTarget.assert_not_called()
        # Network 三件套必须照常注册——它们是流量的唯一来源
        cdp.register.Network.requestWillBeSent.assert_called_once()
        cdp.register.Network.responseReceived.assert_called_once()
        cdp.register.Network.loadingFailed.assert_called_once()

    def test_force_same_tab_navigation_forces_and_restores(self):
        """强制同标签页导航：patch 期间 new_tab 置 False，退出后类属性还原。"""
        from browser_use.browser.session import BrowserSession

        real = BrowserSession.on_NavigateToUrlEvent
        seen = []

        async def _fake(self, event):
            seen.append(event.new_tab)

        class _Evt:
            def __init__(self):
                self.new_tab = True
                self.url = 'http://b.example/'

        BrowserSession.on_NavigateToUrlEvent = _fake
        try:
            with _force_same_tab_navigation():
                patched = BrowserSession.on_NavigateToUrlEvent
                self.assertEqual(
                    patched.__name__, 'on_NavigateToUrlEvent',
                    '补丁函数名必须以 on_ 开头、以事件名结尾，'
                    '否则 browser-use 注册时会断言失败（Handler ... must start with "on_"）')
                evt = _Evt()
                asyncio.run(patched(object(), evt))
                self.assertFalse(evt.new_tab, 'patch 必须把 new_tab 强制为 False')
            self.assertIs(BrowserSession.on_NavigateToUrlEvent, _fake,
                          '退出后必须还原类属性，不能污染同进程其它 browser-use 用法')
        finally:
            BrowserSession.on_NavigateToUrlEvent = real
        self.assertEqual(seen, [False],
                         '必须把改写后的事件交给原处理器继续处理')

    def test_empty_recorder_produces_empty_har(self):
        rec = _CdpTrafficRecorder({'shop.com'})
        self.assertEqual(rec.to_har(), {'log': {'entries': []}})
        self.assertEqual(rec.request_count, 0)


class BrowserExploreUnitTests(TestCase):
    """capture_traffic_ai 集成行为（mock browser-use 三件套 + CDP 事件）。"""

    def _patch_browser_use(self, on_run=None, run_return=None, steps=0):
        """mock Agent / BrowserProfile / BrowserSession，返回可注入 CDP 事件的夹具。

        on_run: 可选回调，在 agent.run() 执行期间调用（模拟"浏览过程中产生流量"），
        签名 ``on_run(fixture)``——CDP 采集是全程独立录制的，注入时机不影响结果。
        run_return: agent.run() 的返回值（AgentHistoryList 替身）；默认 MagicMock。
        steps: 模拟 Agent 执行步数——真 browser-use 每步结束都会 await
        ``on_step_end(agent)``；这里照做，用于验证页面快照钩子。
        """
        agent_patch = patch('browser_use.agent.service.Agent')
        profile_patch = patch('browser_use.browser.profile.BrowserProfile')
        session_patch = patch('browser_use.browser.session.BrowserSession')
        agent_mock = agent_patch.start()
        profile_mock = profile_patch.start()
        session_mock = session_patch.start()
        self.addCleanup(agent_patch.stop)
        self.addCleanup(profile_patch.stop)
        self.addCleanup(session_patch.stop)

        agent_inst = MagicMock()
        run_calls = []

        async def _run(*args, **kwargs):
            run_calls.append(kwargs)
            if on_run is not None:
                on_run({'agent': agent_inst, 'session': session_inst})
            on_step_end = kwargs.get('on_step_end')
            if on_step_end is not None:
                # 对齐 browser-use 语义：每步结束 await on_step_end(agent)
                for _ in range(steps):
                    await on_step_end(agent_inst)
            return run_return if run_return is not None else MagicMock()

        agent_inst.run = AsyncMock(side_effect=_run)
        agent_mock.return_value = agent_inst

        profile_mock.return_value = MagicMock()
        self.profile_mock = profile_mock

        session_inst = MagicMock()
        session_inst.start = AsyncMock()
        session_inst.kill = AsyncMock()
        session_inst.get_current_page = AsyncMock(return_value=MagicMock())
        session_inst.export_storage_state = AsyncMock(return_value={'cookies': []})
        # cdp_client 是 MagicMock：register.* 记录调用，测试可取其 handler
        session_inst.cdp_client = MagicMock()
        session_mock.return_value = session_inst

        return {'agent': agent_inst, 'session': session_inst,
                'agent_mock': agent_mock, 'agent_run_calls': run_calls}

    def _fire(self, fixture, kind, params):
        """向已注册的 CDP handler 注入事件。"""
        cdp = fixture['session'].cdp_client
        if kind == 'request':
            handler = cdp.register.Network.requestWillBeSent.call_args[0][0]
        elif kind == 'response':
            handler = cdp.register.Network.responseReceived.call_args[0][0]
        else:  # pragma: no cover - 测试辅助
            raise ValueError(kind)
        handler(params, 'sess-1')

    def test_capture_traffic_ai_filters_by_domain(self):
        def _during_run(fx):
            self._fire(fx, 'request', _cdp_request_event(
                '1', 'https://api.shop.com/api/login', 'POST',
                post_data='{"u": 1}'))
            self._fire(fx, 'response', _cdp_response_event('1', 200))
            self._fire(fx, 'request', _cdp_request_event(
                '2', 'https://api.shop.com/api/users'))
            self._fire(fx, 'request', _cdp_request_event(
                '3', 'https://google-analytics.com/collect'))

        fixture = self._patch_browser_use(on_run=_during_run)
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', account='u', password='p',
                goal='explore', options={'max_steps': 5}, domains=['api.shop.com']))
        self.assertEqual(result['request_count'], 2,
                         '白名单内 2 个请求入库，第三方 analytics 必须被滤掉')
        urls = [e['request']['url'] for e in result['har']['log']['entries']]
        self.assertIn('https://api.shop.com/api/login', urls)
        self.assertIn('https://api.shop.com/api/users', urls)
        self.assertNotIn('https://google-analytics.com/collect', urls)
        self.assertTrue(fixture['session'].kill.called,
                        'finally 必须 kill() 真正关闭浏览器（stop 在 keep_alive 下不杀）')
        self.assertEqual(
            self.profile_mock.call_args.kwargs.get('keep_alive'), True,
            'keep_alive=True 是 export_storage_state 的前提')

    def test_multi_site_runs_one_agent_per_site(self):
        """多站点时**逐站独立跑 Agent**，每站各得一份完整预算（回归 2026-10-16 事故）。

        早期是"一个 Agent + 放大后的总预算"，靠提示词让它自己去第二个站。
        实测 **30 步里 29 步耗在原型站**，第 30 步才想起去测试环境 ⇒
        放大预算只是把更多步数喂给第一个站，接口采集依然接近 0。
        LLM 的注意力不会自动均分 ⇒ 必须按站点拆轮，遍历才是确定的。
        """
        fixture = self._patch_browser_use()
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', goal='explore',
                options={'max_steps': 7},
                domains=['https://test.shop.com/']))

        # 构造了 2 个 Agent（每站一个），各拿 7 步，而不是一个 Agent 拿 14 步
        self.assertEqual(fixture['agent_mock'].call_count, 2,
                         '2 个站点 ⇒ 2 轮独立 Agent')
        runs = fixture['agent_run_calls']
        self.assertEqual(len(runs), 2)
        for kw in runs:
            self.assertEqual(kw.get('max_steps'), 7,
                             '每站各得完整预算，不再累加放大')

        # 逐站明细必须留下，便于 0 产出时归因
        reports = result.get('site_reports') or []
        self.assertEqual(len(reports), 2)
        self.assertEqual([r['url'] for r in reports],
                         ['https://www.shop.com', 'https://test.shop.com/'])
        for r in reports:
            self.assertIn('request_count', r)
            self.assertIn('snapshot_count', r)

    def test_single_site_keeps_step_budget(self):
        """纯 hostname 的 domains 只做白名单，不算站点 → 预算不放大（向后兼容）。"""
        fixture = self._patch_browser_use()
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            asyncio.run(capture_traffic_ai(
                'https://www.shop.com', goal='explore',
                options={'max_steps': 7}, domains=['api.shop.com']))
        self.assertEqual(fixture['agent'].run.call_args.kwargs['max_steps'], 7)

    def test_hung_agent_cannot_block_the_run(self):
        """Agent 卡死且不响应取消时，总预算仍必须能收口（回归 2026-10-16 悬挂事故）。

        裸 `await asyncio.wait_for(agent.run(...))` 超时后会 **cancel 再 await 该
        协程真正结束**；协程若卡在不响应取消的地方（实测：CDP websocket 中途
        死亡，cdp_use 的 send_raw future 永不兑现），wait_for 就一起被拖住——
        真实环境挂了 **9.6 小时**，整条流水线被拖死。

        正确姿势：shield + 自己 cancel + 宽限期后**放弃等待**。本测试把
        deadline/宽限都压到 1s，确认函数必然返回且不抛异常。
        """
        fixture = self._patch_browser_use()

        async def _hanging_run(*args, **kwargs):
            # 模拟「不响应取消」：吞掉第一次 CancelledError 后继续等
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                await asyncio.sleep(60)

        fixture['agent'].run = AsyncMock(side_effect=_hanging_run)

        started = time.monotonic()
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()), \
                patch.object(browser_explore, '_CANCEL_GRACE', 1.0):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', goal='explore',
                options={'explore_deadline': 1}))
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 30,
                        f'卡死的 Agent 必须被预算收口，实测耗时 {elapsed:.1f}s')
        self.assertEqual(result['request_count'], 0,
                         '收口后仍要返回同构结果（已采集流量不丢，本例为 0）')
        self.assertEqual(result['har'], {'log': {'entries': []}})
        fixture['agent'].stop.assert_called_once()

    def test_cdp_death_is_reported_explicitly(self):
        """CDP 断连必须与「站点没接口」区分开（教训 #0：归因不能靠猜）。"""
        self.assertTrue(browser_explore._is_cdp_connection_dead(
            Exception('no close frame received or sent')))
        self.assertTrue(browser_explore._is_cdp_connection_dead(
            Exception('browser has been closed')))
        self.assertFalse(browser_explore._is_cdp_connection_dead(
            Exception('该站点没有接口')))

    def test_site_role_splits_page_and_api(self):
        """接口只认测试环境，原型站只出页面快照（用户 2026-10-19 明确要求）。

        target_url（原型/展示站）= 页面站点，遍历出 UI 用例快照即可，
        它没有后端接口，拿它当接口采集目标是白费预算；domains 里填的完整
        URL（测试环境）才是接口站点。
        """
        from apps.ui_automation.site_explorer import _site_role
        self.assertEqual(_site_role('http://proto/', 'http://proto/'), 'page')
        self.assertEqual(_site_role('http://proto', 'http://proto/'), 'page',
                         '末尾斜杠差异不应影响角色判定')
        self.assertEqual(_site_role('http://test-env/', 'http://proto/'), 'api')

        fixture = self._patch_browser_use()
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', goal='explore',
                domains=['https://test.shop.com/']))
        reports = {r['url']: r for r in result['site_reports']}
        self.assertEqual(reports['https://www.shop.com']['role'], 'page')
        self.assertEqual(reports['https://test.shop.com/']['role'], 'api')
        # api_request_count 只统计接口站点
        self.assertIn('api_request_count', result)

    def test_site_budget_weighted_by_role(self):
        """预算按角色加权：接口站点拿大头，页面站点只拿够遍历的一份。

        均分时原型站白吃一半预算——2026-10-19 实测两站均分 420s，测试环境
        只采到 34 个业务接口，单跑给满预算时是 62 个。
        """
        from apps.ui_automation.site_explorer import _site_budget_share

        # 两站、420s：page(权重1) 得 105，剩余 315 全给 api(权重3)
        self.assertEqual(_site_budget_share(420, ['page', 'api'], 0), 105)
        self.assertEqual(_site_budget_share(315, ['page', 'api'], 1), 315,
                         '前面的站没花完的时间要回流给后面的接口站')
        # 站点顺序反过来结论一致（首个接口站得 315，页面站拿剩余的 105）
        self.assertEqual(_site_budget_share(420, ['api', 'page'], 0), 315)
        self.assertEqual(_site_budget_share(105, ['api', 'page'], 1), 105)
        # 单站 = 吃满预算
        self.assertEqual(_site_budget_share(420, ['api'], 0), 420)
        # 保底：剩余时间再少也不能给"几秒钟"（等于没跑）
        self.assertEqual(_site_budget_share(10, ['page', 'api'], 0), 60)
        # 未知角色按权重 1 处理，不抛异常
        self.assertEqual(_site_budget_share(200, ['other'], 0), 200)

    def test_task_text_forbids_new_tab(self):
        """任务文本必须声明「同一标签页导航」（2026-10-16 事故）。"""
        text = browser_explore._build_ai_explore_task(
            'https://www.shop.com', 'goal', 'admin',
            ['https://test.shop.com/'])
        self.assertIn('当前标签页', text)
        self.assertIn('new_tab', text)
        self.assertIn('https://test.shop.com/', text)
        self.assertIn('不要打开新标签页', text)

    def test_capture_traffic_ai_domain_fallback_etld(self):
        def _during_run(fx):
            self._fire(fx, 'request', _cdp_request_event(
                '1', 'https://www.shop.com/api/a'))
            self._fire(fx, 'request', _cdp_request_event(
                '2', 'https://api.shop.com/api/b'))
            self._fire(fx, 'request', _cdp_request_event(
                '3', 'https://cdn.jsdelivr.net/c', resource_type='Script'))

        fixture = self._patch_browser_use(on_run=_during_run)
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', options={}, domains=None))
        urls = [e['request']['url'] for e in result['har']['log']['entries']]
        self.assertEqual(len(urls), 2,
                         'domains 空 → 回落 target 注册域 shop.com，保留子域接口、丢弃 CDN')
        self.assertNotIn('https://cdn.jsdelivr.net/c', urls)

    def test_capture_traffic_ai_restores_storage_state(self):
        """传入 storage_state 时经 BrowserProfile 恢复会话，并跳过 best-effort 登录（免密重跑）。"""
        fixture = self._patch_browser_use()
        fake_ss = {'cookies': [{'name': 'sid', 'value': 'x'}]}
        with patch.object(browser_explore, '_do_login_browser_use', new_callable=AsyncMock) as mock_login, \
                patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                             return_value=_fake_llm()):
            asyncio.run(capture_traffic_ai(
                'https://www.shop.com', account='u', password='p',
                storage_state=fake_ss))
        self.assertFalse(mock_login.called, '有 storage_state 必须跳过登录注入')
        self.assertEqual(
            self.profile_mock.call_args.kwargs.get('storage_state'), fake_ss)

    def test_capture_traffic_ai_cdp_attach_failure_fails_hard(self):
        """采集器挂不上必须硬错——不能再出现"逛了 13 分钟、接口 0 条"的静默空跑。"""
        fixture = self._patch_browser_use()
        fixture['session'].cdp_client.register.Network.requestWillBeSent.side_effect = \
            RuntimeError('ws closed')
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(capture_traffic_ai('https://www.shop.com'))
        self.assertIn('CDP 流量采集挂载失败', str(ctx.exception))

    def test_page_snapshots_collected_per_step_and_deduped(self):
        """ai_explore 必须随 Agent 步进产出页面快照。

        2026-10-16 前 site_explorer._explore_with_ai 硬编码 page_snapshots=[]，
        导致 Stage3.5（UI 用例生成）永不触发、UI 用例恒为 0。
        """
        fixture = self._patch_browser_use(steps=3)
        page_a = _FakeBrowserUsePage('https://www.shop.com/console', [_BUTTON_ELEMENT])
        # 同一页的 # 锚点差异算同一页（SPA 常见）
        page_a2 = _FakeBrowserUsePage('https://www.shop.com/console#tab', [_BUTTON_ELEMENT])
        page_b = _FakeBrowserUsePage(
            'https://www.shop.com/projects/list', [_LINK_ELEMENT])
        fixture['session'].get_current_page = AsyncMock(
            side_effect=[page_a, page_a2, page_b])
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', options={}, domains=['shop.com']))

        snaps = result['page_snapshots']
        self.assertEqual(len(snaps), 2, '同 URL（含 # 锚点差异）只能采一次')
        self.assertEqual([s['url'] for s in snaps],
                         ['https://www.shop.com/console',
                          'https://www.shop.com/projects/list'])
        self.assertEqual(snaps[0]['title'], 'Fake')
        # 元素必须带 index + locator（Stage3.5 生成 UI 用例依赖这两个字段）
        el = snaps[0]['elements'][0]
        self.assertEqual(el['index'], 1)
        self.assertEqual(el['locator']['strategy'], 'css')
        self.assertIn('新建项目', el['locator']['value'])

    def test_snapshot_hook_skips_elementless_pages(self):
        """无可交互元素的页面不登记：登记只会让 Stage3.5 白跑一次 LLM 调用。"""
        fixture = self._patch_browser_use(steps=2)
        fixture['session'].get_current_page = AsyncMock(return_value=_FakeBrowserUsePage(
            'https://www.shop.com/blank', []))
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', options={}, domains=['shop.com']))
        self.assertEqual(result['page_snapshots'], [])

    def test_snapshot_hook_never_breaks_agent(self):
        """钩子必须自吞全部异常：browser-use 的 _execute_step 直接 await 它。

        get_current_page 抛错 / evaluate 抛错 都不能让 Agent 主循环炸掉。
        """
        fixture = self._patch_browser_use(steps=2)
        fixture['session'].get_current_page = AsyncMock(
            side_effect=RuntimeError('CDP gone'))
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', options={}, domains=['shop.com']))
        self.assertEqual(result['page_snapshots'], [])
        self.assertTrue(fixture['agent'].run.called, 'Agent 必须照常跑完')

        # 采集本身抛错同样不能外溢
        fixture2 = self._patch_browser_use(steps=1)
        fixture2['session'].get_current_page = AsyncMock(
            return_value=_FakeBrowserUsePage(
                'https://www.shop.com/x', [], evaluate_error=RuntimeError('js boom')))
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result2 = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', options={}, domains=['shop.com']))
        self.assertEqual(result2['page_snapshots'], [])

    def test_build_agent_llm_ok(self):
        from apps.api_testing.models import AIServiceConfig
        cfg = MagicMock()
        cfg.api_key = 'k'
        cfg.model_name = 'm'
        cfg.base_url = 'http://llm'
        with patch('browser_use.llm.ChatOpenAI') as mock_chat, \
                patch('apps.api_testing.models.AIServiceConfig.objects.filter') as f:
            f.return_value.order_by.return_value.first.return_value = cfg
            # 预检路径要的是原生客户端（resilient=False），构造参数必须原样透传
            llm = asyncio.run(_build_agent_llm(resilient=False))
        self.assertIs(llm, mock_chat.return_value)
        mock_chat.assert_called_once_with(
            model='m', api_key='k', base_url='http://llm', temperature=0.2)

    def test_build_agent_llm_default_is_resilient(self):
        """Agent 用的客户端必须是「带长退避重试」的子类（2026-11-19 网关饱和回归）。

        只在建 Agent 前预检一次是不够的：预检过了，第 3 步照样会被饱和打断，
        agent 连败 max_failures 次后放弃，上层只看到「0 请求」。
        """
        import browser_use.llm as bu_llm

        class _FakeChatOpenAI:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        cfg = MagicMock()
        cfg.api_key = 'k'
        cfg.model_name = 'm'
        cfg.base_url = 'http://llm'
        with patch.object(bu_llm, 'ChatOpenAI', _FakeChatOpenAI), \
                patch('apps.api_testing.models.AIServiceConfig.objects.filter') as f:
            f.return_value.order_by.return_value.first.return_value = cfg
            llm = asyncio.run(_build_agent_llm())
        self.assertIsInstance(llm, _FakeChatOpenAI)
        self.assertIsNot(type(llm), _FakeChatOpenAI,
                         '默认必须返回重试子类，而不是原生 ChatOpenAI')
        self.assertEqual(llm.kwargs['model'], 'm')

    def test_build_agent_llm_missing_config(self):
        with patch('apps.api_testing.models.AIServiceConfig.objects.filter') as f:
            f.return_value.order_by.return_value.first.return_value = None
            with patch('apps.requirement_analysis.models.AIModelConfig.objects.filter') as f2:
                f2.return_value.order_by.return_value.first.return_value = None
                with self.assertRaises(BrowserUseUnavailable):
                    asyncio.run(_build_agent_llm())

    def test_zero_yield_due_to_llm_failure_raises_root_cause(self):
        """Agent 因 LLM 连败被中止 → 0 请求时必须报「LLM 失败」，不能报「站点不可达」。

        2026-10-16 事故：网关上游饱和回 403，browser-use 重试窗口（~13s）越不过去，
        agent 在 Step 1 被判死、从未导航，run() 却**正常返回**一个失败的 history；
        旧代码只报 0 请求，上层 fail-hard 把责任推给"登录态失效/站点不可达"，误导定位。
        """
        hist = _HistoryStub(
            ['Failed to get model output after 6 attempts: Connection error.'], steps=1)
        self._patch_browser_use(run_return=hist)
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            with self.assertRaises(BrowserUseUnavailable) as ctx:
                asyncio.run(capture_traffic_ai('https://www.shop.com'))
        msg = str(ctx.exception)
        self.assertIn('LLM 调用失败', msg)
        self.assertIn('Connection error', msg)
        self.assertIn('403', msg, '错误信息要提示网关饱和/限流这两类真因')

    def test_zero_yield_without_llm_hint_returns_normally(self):
        """LLM 正常但没采到东西时**不越权归因**：交回上层 fail-hard 的通用提示。"""
        hist = _HistoryStub([None, 'el.click failed'], steps=3)
        self._patch_browser_use(run_return=hist)
        with patch.object(browser_explore, '_build_agent_llm', new_callable=AsyncMock,
                          return_value=_fake_llm()):
            result = asyncio.run(capture_traffic_ai('https://www.shop.com'))
        self.assertEqual(result['request_count'], 0)

    def test_missing_browser_use_raises_unavailable(self):
        """browser-use 未安装时给出清晰错误，便于 pipeline best-effort 跳过。"""
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name.startswith('browser_use'):
                raise ImportError('No module named browser_use')
            return real_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=fake_import):
            with self.assertRaises(BrowserUseUnavailable):
                asyncio.run(capture_traffic_ai('https://www.shop.com'))


class LlmPreflightTests(SimpleTestCase):
    """LLM 网关预检与 0 产出归因（2026-10-16 事故回归）。

    背景：共享网关 192.168.2.10:3000 上游饱和时回 403、限流时回 429，
    饱和窗口远超 browser-use 自带重试窗口（~13s）。修复前该失败被伪装成
    「站点不可达 / 登录态失效」，排查成本极高。
    """

    def test_preflight_ok_on_first_attempt(self):
        llm = _fake_llm()
        asyncio.run(_preflight_llm(llm))
        self.assertEqual(llm.ainvoke.call_count, 1,
                         '端点可用时只允许发一次预检请求')

    def test_preflight_retries_with_backoff_then_succeeds(self):
        """首次 403、第二次成功 → 必须用长退避扛过抖动，而不是直接判死。"""
        llm = _fake_llm(ainvoke=AsyncMock(
            side_effect=[RuntimeError('HTTP 403 Forbidden'), MagicMock()]))
        with patch('asyncio.sleep', new_callable=AsyncMock) as mock_sleep:
            asyncio.run(_preflight_llm(llm))
        self.assertEqual(llm.ainvoke.call_count, 2)
        mock_sleep.assert_awaited_once_with(browser_explore._LLM_PREFLIGHT_BACKOFF[0])
        self.assertGreaterEqual(browser_explore._LLM_PREFLIGHT_BACKOFF[0], 5.0,
                                '退避必须显著长于 browser-use 的 13s 重试窗口')

    def test_preflight_exhausted_fails_fast_with_root_cause(self):
        llm = _fake_llm(ainvoke=AsyncMock(side_effect=RuntimeError('HTTP 403 Forbidden')))
        with patch('asyncio.sleep', new_callable=AsyncMock):
            with self.assertRaises(BrowserUseUnavailable) as ctx:
                asyncio.run(_preflight_llm(llm))
        msg = str(ctx.exception)
        self.assertIn('LLM 网关不可用', msg)
        self.assertIn('http://llm.local/v1', msg, '错误信息必须带端点，便于定位')
        self.assertIn('403', msg, '必须回显真实失败原因，不能只说"探索失败"')
        self.assertEqual(llm.ainvoke.call_count,
                         browser_explore._LLM_PREFLIGHT_ATTEMPTS)

    def test_agent_llm_failure_hint_detects_llm_error(self):
        hist = _HistoryStub(['Failed to get model output: Connection error.'])
        self.assertIn('Connection error', _agent_llm_failure_hint(hist))

    def test_agent_llm_failure_hint_ignores_unrelated_errors(self):
        hist = _HistoryStub(['Element not found: #submit'])
        self.assertEqual(_agent_llm_failure_hint(hist), '',
                         '普通操作失败不能被误判成 LLM 故障')

    def test_agent_llm_failure_hint_tolerates_missing_history(self):
        self.assertEqual(_agent_llm_failure_hint(None), '')
        self.assertEqual(_agent_llm_failure_hint(MagicMock()), '')


class LlmSaturationResilienceTests(SimpleTestCase):
    """网关饱和/限流的分类与"必须扛住"的回归（2026-11-19 事故）。

    实测：17:41:55→17:45:28 连续 16 次全 403，饱和窗口 3.5 分钟；旧实现总等待
    仅约 95s，两条站点全部在预检阶段失败。另有 16 次里 15 次被 browser-use 包成
    `ModelProviderError: Connection error.`，把真实 403 吞掉。
    """

    def test_error_classification(self):
        from browser_use.llm.exceptions import ModelProviderError, ModelRateLimitError
        f = browser_explore._is_retryable_llm_error
        self.assertTrue(f(ModelRateLimitError('Error code: 429')), '限流必须重试')
        self.assertTrue(f(ModelProviderError('Error code: 403', status_code=403)),
                        '上游饱和 403 必须重试')
        self.assertTrue(f(ModelProviderError('Error code: 503', status_code=503)))
        self.assertTrue(f(RuntimeError('Connection error.')),
                        '连接被中断（饱和期典型表现）必须重试')
        self.assertFalse(f(ModelProviderError('Error code: 401', status_code=401)),
                         '密钥无效重试无意义')
        self.assertFalse(f(ModelProviderError('Error code: 404', status_code=404)),
                         '模型名/base_url 错重试无意义')
        self.assertFalse(f(RuntimeError('Failed to parse structured output from model response')))

    def test_describe_surfaces_real_status(self):
        from browser_use.llm.exceptions import ModelProviderError
        self.assertIn('403', browser_explore._describe_llm_error(
            ModelProviderError('x', status_code=403)))
        self.assertIn('饱和', browser_explore._describe_llm_error(
            ModelProviderError('x', status_code=403)))
        # 包装层丢掉状态码时，仍要从 message 里抠出 403
        self.assertIn('403', browser_explore._describe_llm_error(
            RuntimeError('HTTP 403 Forbidden')))

    def test_preflight_fails_fast_on_invalid_key(self):
        """401/404 这类配置错必须一次就报，不能耗满 6 分钟退避。"""
        from browser_use.llm.exceptions import ModelProviderError
        llm = _fake_llm(ainvoke=AsyncMock(
            side_effect=ModelProviderError('Error code: 401', status_code=401)))
        with patch('asyncio.sleep', new_callable=AsyncMock) as mock_sleep:
            with self.assertRaises(BrowserUseUnavailable) as ctx:
                asyncio.run(_preflight_llm(llm))
        self.assertEqual(llm.ainvoke.call_count, 1)
        mock_sleep.assert_not_awaited()
        self.assertIn('401', str(ctx.exception))
        self.assertIn('配置', str(ctx.exception))

    def test_resilient_llm_retries_rate_limit_then_succeeds(self):
        import browser_use.llm as bu_llm
        from browser_use.llm.exceptions import ModelRateLimitError

        calls = {'n': 0}

        class _FakeBase:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            async def ainvoke(self, messages, output_format=None, **kwargs):
                calls['n'] += 1
                if calls['n'] == 1:
                    raise ModelRateLimitError('Error code: 429')
                return 'ok'

        with patch.object(bu_llm, 'ChatOpenAI', _FakeBase):
            cls = browser_explore._resilient_chat_openai_cls()
        llm = cls(model='m')
        with patch('asyncio.sleep', new_callable=AsyncMock) as mock_sleep:
            out = asyncio.run(llm.ainvoke([]))
        self.assertEqual(out, 'ok')
        self.assertEqual(calls['n'], 2)
        mock_sleep.assert_awaited_once_with(browser_explore._LLM_CALL_BACKOFF[0])

    def test_resilient_llm_does_not_retry_config_error(self):
        import browser_use.llm as bu_llm
        from browser_use.llm.exceptions import ModelProviderError

        calls = {'n': 0}

        class _FakeBase:
            def __init__(self, **kwargs):
                pass

            async def ainvoke(self, messages, output_format=None, **kwargs):
                calls['n'] += 1
                raise ModelProviderError('Error code: 400', status_code=400)

        with patch.object(bu_llm, 'ChatOpenAI', _FakeBase):
            cls = browser_explore._resilient_chat_openai_cls()
        llm = cls(model='m')
        with self.assertRaises(ModelProviderError):
            asyncio.run(llm.ainvoke([]))
        self.assertEqual(calls['n'], 1)
