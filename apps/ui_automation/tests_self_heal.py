"""
回归测试：动态自愈定位（self_heal.py）与执行引擎接入点

覆盖：
1. self_heal_locator 主入口：成功 / 非法 JSON / 越界 index / index=null / JSON 被包裹
2. 页面快照硬上限 60（与 site_explorer._MAX_AI_SNAPSHOTS 对齐）
3. Playwright 与 Selenium 两条快照路径
4. _element_to_locator 属性优先级（id > name > aria > text > placeholder）
5. _call_llm_sync 的 URL 归一化与 Ollama 空 key 处理（不联网，monkeypatch httpx）
6. SeleniumTestEngine._can_self_heal 节流（每用例上限、超限后关闭）

不依赖真实浏览器、不依赖真实 LLM（llm_caller 可注入）。
"""

from types import SimpleNamespace
from unittest.mock import patch

import httpx
from django.test import SimpleTestCase

from apps.ui_automation import self_heal
from apps.ui_automation.selenium_engine import SeleniumTestEngine


# ---------------------------------------------------------------------------
# 假对象：模拟 Playwright Page / Locator 元素
# ---------------------------------------------------------------------------
class _FakePWEl:
    def __init__(self, tag='button', text='', eid='', name='', ph='', aria='',
                 role='', visible=True):
        self._tag = tag
        self._text = text
        self._id = eid
        self._name = name
        self._ph = ph
        self._aria = aria
        self._role = role
        self._visible = visible

    def is_visible(self):
        return self._visible

    def inner_text(self):
        return self._text

    def get_attribute(self, key):
        return {
            'id': self._id, 'name': self._name, 'placeholder': self._ph,
            'aria-label': self._aria, 'role': self._role,
        }.get(key, None)

    def evaluate(self, _expr):
        return self._tag


class _FakePWPage:
    """模拟 Playwright Page：有 query_selector_all + evaluate 即被判定为 Playwright。"""

    def __init__(self, els):
        self._els = els

    def query_selector_all(self, _selector):
        return self._els

    def evaluate(self, _expr):
        return 'page'


# ---------------------------------------------------------------------------
# 假对象：模拟 Selenium WebDriver / WebElement
# ---------------------------------------------------------------------------
class _FakeSEl:
    def __init__(self, tag='button', text='', eid='', name='', ph='', aria='',
                 role='', displayed=True):
        self.tag_name = tag
        self.text = text
        self._id = eid
        self._name = name
        self._ph = ph
        self._aria = aria
        self._role = role
        self._displayed = displayed

    def is_displayed(self):
        return self._displayed

    def get_attribute(self, key):
        return {
            'id': self._id, 'name': self._name, 'placeholder': self._ph,
            'aria-label': self._aria, 'role': self._role,
        }.get(key, None)


class _FakeSEDriver:
    def __init__(self, els):
        self._els = els

    def find_elements(self, _by, _value):
        return self._els


def _cfg(base_url='http://127.0.0.1:9/v1', model_name='m', api_key='k'):
    return SimpleNamespace(base_url=base_url, model_name=model_name, api_key=api_key)


class SelfHealUnitTests(SimpleTestCase):
    # ---- 主入口 ----
    def test_self_heal_success(self):
        page = _FakePWPage([
            _FakePWEl(tag='div'),                                       # 无任何交互属性，被过滤
            _FakePWEl(tag='button', text='登录'),                       # 编号 1
            _FakePWEl(tag='a', text='注册', eid='reg'),                 # 编号 2
        ])

        def caller(config, messages):
            return '{"index": 2}'

        result = self_heal.self_heal_locator(page, '注册链接', 'click', [], _cfg(), llm_caller=caller)
        self.assertEqual(result, ('id', 'reg'))

    def test_self_heal_invalid_json(self):
        page = _FakePWPage([_FakePWEl(text='登录')])

        def caller(config, messages):
            return '模型胡言乱语没有 JSON'

        self.assertIsNone(self_heal.self_heal_locator(page, '登录', 'click', [], _cfg(), llm_caller=caller))

    def test_self_heal_out_of_range_index(self):
        page = _FakePWPage([_FakePWEl(text='登录'), _FakePWEl(text='注册')])

        def caller(config, messages):
            return '{"index": 99}'

        self.assertIsNone(self_heal.self_heal_locator(page, '登录', 'click', [], _cfg(), llm_caller=caller))

    def test_self_heal_index_null(self):
        page = _FakePWPage([_FakePWEl(text='登录')])

        def caller(config, messages):
            return '{"index": null}'

        self.assertIsNone(self_heal.self_heal_locator(page, '登录', 'click', [], _cfg(), llm_caller=caller))

    def test_self_heal_json_wrapped(self):
        page = _FakePWPage([_FakePWEl(tag='a', text='注册', eid='reg')])

        def caller(config, messages):
            return '好的，结果为：{"index": 1} 已选好'

        self.assertEqual(self_heal.self_heal_locator(page, '注册', 'click', [], _cfg(), llm_caller=caller),
                         ('id', 'reg'))

    def test_self_heal_empty_snapshot(self):
        page = _FakePWPage([])

        def caller(config, messages):
            self.fail('空快照不应调用 LLM')

        self.assertIsNone(self_heal.self_heal_locator(page, 'x', 'click', [], _cfg(), llm_caller=caller))

    # ---- 快照硬上限 60 ----
    def test_snapshot_cap_60(self):
        # 70 个元素，全部可见可交互，只有前 60 个进入快照
        els = [_FakePWEl(tag='button', text=f'btn{i}') for i in range(70)]
        page = _FakePWPage(els)

        captured = []
        import apps.ui_automation.self_heal as sh
        orig = sh._snapshot_playwright

        def spy(p):
            elems = orig(p)
            captured.append(len(elems))
            return elems

        with patch.object(sh, '_snapshot_playwright', spy):
            def caller(config, messages):
                return '{"index": 61}'  # 越过上界（编号仅 1..60）被拒

            result = self_heal.self_heal_locator(page, 'btn', 'click', [], _cfg(), llm_caller=caller)
        self.assertEqual(captured[0], 60)
        self.assertIsNone(result)  # index 61 越界（编号 1..60）

    # ---- Selenium 快照路径 ----
    def test_selenium_snapshot_and_heal(self):
        driver = _FakeSEDriver([
            _FakeSEl(tag='input', ph='搜索', name='q'),
            _FakeSEl(tag='button', text='提交', eid='submit'),
        ])

        def caller(config, messages):
            return '{"index": 2}'

        result = self_heal.self_heal_locator(driver, '提交按钮', 'click', [], _cfg(), llm_caller=caller)
        self.assertEqual(result, ('id', 'submit'))

    # ---- 定位器属性优先级 ----
    def test_element_to_locator_priority(self):
        # id 优先
        self.assertEqual(self_heal._element_to_locator(
            {'id': 'a', 'name': 'n', 'aria_label': 'x', 'text': 't', 'placeholder': 'p'}), ('id', 'a'))
        # 无 id 时 name
        self.assertEqual(self_heal._element_to_locator(
            {'name': 'n', 'aria_label': 'x', 'text': 't'}), ('name', 'n'))
        # 无 id/name 时 aria
        self.assertEqual(self_heal._element_to_locator(
            {'aria_label': 'x', 'text': 't'}), ('css', '[aria-label="x"]'))
        # 仅 text（无 tag）→ 默认 '*'，xpath+contains 兼容 40 字截断
        self.assertEqual(
            self_heal._element_to_locator({'text': '登录'}),
            ('xpath', "//*[contains(normalize-space(.), '登录')]"))
        # 仅 text（带 tag）→ 用 tag 收窄
        self.assertEqual(
            self_heal._element_to_locator({'tag': 'button', 'text': '登录'}),
            ('xpath', "//button[contains(normalize-space(.), '登录')]"))
        # 仅 text 且含单引号 → XPath 字面量用双引号包裹（P0 修复后 Selenium 不再失效）
        self.assertEqual(
            self_heal._element_to_locator({'tag': 'a', 'text': "O'Reilly"}),
            ('xpath', "//a[contains(normalize-space(.), \"O'Reilly\")]"))
        # 仅 placeholder
        self.assertEqual(self_heal._element_to_locator({'placeholder': '搜索'}),
                         ('css', '[placeholder="搜索"]'))
        # 全无 → None
        self.assertIsNone(self_heal._element_to_locator({}))

    # ---- _call_llm_sync 不联网验证：URL 归一化 + Ollama 空 key ----
    def test_call_llm_sync_url_and_ollama_key(self):
        captured = {}

        class _Resp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {'choices': [{'message': {'content': '{"index": 1}'}}]}

        class _Client:
            def __init__(self, timeout=None, **kwargs):  # 兼容 trust_env=False 等生产参数
                self._timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, headers=None, json=None):
                captured['url'] = url
                captured['auth'] = headers.get('Authorization')
                return _Resp()

        with patch.object(self_heal.httpx, 'Client', _Client):
            # 标准 OpenAI 兼容端点
            cfg = _cfg(base_url='http://llm/v1', api_key='sk-x')
            out = self_heal._call_llm_sync(cfg, [{'role': 'user', 'content': 'x'}])
            self.assertEqual(out, '{"index": 1}')
            self.assertEqual(captured['url'], 'http://llm/v1/chat/completions')
            self.assertEqual(captured['auth'], 'Bearer sk-x')

            # Ollama：空 api_key 应传 'ollama'，base_url 自动补 /v1/chat/completions
            cfg2 = _cfg(base_url='http://localhost:11434', api_key='')
            out2 = self_heal._call_llm_sync(cfg2, [{'role': 'user', 'content': 'x'}])
            self.assertEqual(out2, '{"index": 1}')
            self.assertEqual(captured['url'], 'http://localhost:11434/v1/chat/completions')
            self.assertEqual(captured['auth'], 'Bearer ollama')

    def test_call_llm_sync_empty_base_url_returns_none(self):
        self.assertIsNone(self_heal._call_llm_sync(_cfg(base_url=''), [{'role': 'u', 'content': 'x'}]))


class SelfHealEngineThrottleTests(SimpleTestCase):
    """SeleniumTestEngine 自愈节流：每用例上限、超限关闭。"""

    def test_can_self_heal_throttle(self):
        engine = SeleniumTestEngine(enable_self_heal=True, max_self_heal=3, heal_config=_cfg())
        self.assertTrue(engine._can_self_heal())
        engine._self_heal_count = 3
        self.assertFalse(engine._can_self_heal())  # 已达上限

    def test_can_self_heal_disabled_without_config(self):
        # 未传 config 且懒加载解析不到（无 DB 配置）→ 关闭
        engine = SeleniumTestEngine(enable_self_heal=True, max_self_heal=3, heal_config=None)
        with patch.object(engine, '_resolve_heal_config', return_value=None):
            self.assertFalse(engine._can_self_heal())

    def test_can_self_heal_disabled_flag(self):
        engine = SeleniumTestEngine(enable_self_heal=False, max_self_heal=3, heal_config=_cfg())
        self.assertFalse(engine._can_self_heal())

    def test_heal_via_llm_success_counts_and_writes_back(self):
        """D6-④ Mixin 统一包装：成功时 attempts/count/successes 计数并回写（D2）。"""

        class _FakeEl:
            def __init__(self):
                self.id = 42
                self.backup_locators = []
                self.saved = False

            def save(self, update_fields=None):
                self.saved = True

        el = _FakeEl()
        engine = SeleniumTestEngine(enable_self_heal=True, max_self_heal=3, heal_config=_cfg())
        with patch.object(self_heal, 'self_heal_locator', return_value=('css', '.new-btn')):
            result = engine._heal_via_llm(object(), '登录按钮', 'click', 'css', '.old-btn', [], element_ref=el)
        self.assertEqual(result, ('css', '.new-btn'))
        self.assertEqual(engine._self_heal_attempts, 1)
        self.assertEqual(engine._self_heal_count, 1)
        self.assertEqual(engine._self_heal_successes, 1)
        self.assertEqual(el.backup_locators, [{'strategy': 'css', 'value': '.new-btn'}])
        self.assertTrue(el.saved)

    def test_heal_via_llm_exception_returns_none(self):
        """D6-④ Mixin 统一包装：self_heal_locator 抛异常时吞掉异常返回 None（不阻断执行）。"""
        engine = SeleniumTestEngine(enable_self_heal=True, max_self_heal=3, heal_config=_cfg())
        with patch.object(self_heal, 'self_heal_locator', side_effect=RuntimeError('boom')):
            result = engine._heal_via_llm(object(), '登录按钮', 'click', 'css', '.x', [])
        self.assertIsNone(result)
        self.assertEqual(engine._self_heal_attempts, 1)
        self.assertEqual(engine._self_heal_count, 0)


# ---------------------------------------------------------------------------
# 自愈 LLM 配置解析回退链：ui_self_heal -> browser_use_text
# ---------------------------------------------------------------------------
class _FakeAIModelConfig:
    """模拟 AIModelConfig：按 role -> 配置 的映射返回 .first() 结果。"""

    class _Objects:
        def __init__(self, mapping):
            self._mapping = mapping
            self._kw = {}

        def filter(self, **kwargs):
            self._kw = kwargs
            return self

        def first(self):
            return self._mapping.get(self._kw.get('role'))

    def __init__(self, mapping):
        self.objects = self._Objects(mapping)


class SelfHealConfigFallbackTests(SimpleTestCase):
    """自愈配置解析回退链（解决"换 LLM 后自愈仍指向旧配置"的维护痛点）。"""

    def _patch_models(self, mapping):
        import apps.requirement_analysis.models as m
        return patch.object(m, 'AIModelConfig', _FakeAIModelConfig(mapping))

    def test_selenium_engine_falls_back_to_browser_use_text(self):
        # 没有 ui_self_heal，应自动跟随 browser_use_text
        heal = _cfg(base_url='http://browser/v1', model_name='b-model')
        with self._patch_models({'browser_use_text': heal}):
            engine = SeleniumTestEngine(enable_self_heal=True, heal_config=None)
            self.assertIs(engine._resolve_heal_config(), heal)

    def test_selenium_engine_prefers_ui_self_heal(self):
        # 两者都在时，专用 ui_self_heal 优先
        heal = _cfg(base_url='http://browser/v1')
        dedicated = _cfg(base_url='http://dedicated/v1')
        with self._patch_models({'browser_use_text': heal, 'ui_self_heal': dedicated}):
            engine = SeleniumTestEngine(enable_self_heal=True, heal_config=None)
            self.assertIs(engine._resolve_heal_config(), dedicated)

    def test_selenium_engine_none_when_absent(self):
        # 两者都无 -> 自愈关闭（None）
        with self._patch_models({}):
            engine = SeleniumTestEngine(enable_self_heal=True, heal_config=None)
            self.assertIsNone(engine._resolve_heal_config())

    def test_test_executor_fallback_chain(self):
        from apps.ui_automation.test_executor import (
            TestExecutor, _SELF_HEAL_ROLE_FALLBACK,
        )
        # 常量与引擎保持一致
        self.assertEqual(_SELF_HEAL_ROLE_FALLBACK, ['ui_self_heal', 'browser_use_text'])
        heal = _cfg(base_url='http://browser/v1')
        te = TestExecutor(
            SimpleNamespace(project=SimpleNamespace()),
            heal_config=None, enable_self_heal=True,
        )
        with self._patch_models({'browser_use_text': heal}):
            self.assertIs(te._resolve_heal_config(), heal)


# ---------------------------------------------------------------------------
# 自愈 LLM 重试 / 指数退避（配置中心 UiSelfHealConfig 接入后，参数来自 get_effective）
# ---------------------------------------------------------------------------
def _fake_resp(status_code, content=None):
    """构造一个 httpx 兼容的假响应；>=400 时 raise_for_status 抛 HTTPStatusError。"""
    req = httpx.Request('POST', 'http://fake.local/v1/chat/completions')

    class _R:
        def __init__(self, status, c):
            self.status_code = status
            self._c = c

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"status {self.status_code}", request=req,
                    response=httpx.Response(self.status_code, request=req),
                )

        def json(self):
            return self._c

    return _R(status_code, content)


class SelfHealLlmRetryTests(SimpleTestCase):
    """_call_llm_sync 重试策略：仅对 429/超时/连接错误重试，业务 4xx 不重试。"""

    def _patch_effective(self, retries=2, backoff_base=0, timeout=5):
        from apps.requirement_analysis.models import UiSelfHealConfig
        eff = SimpleNamespace(
            enable_self_heal=True, max_self_heal_per_case=3,
            llm_timeout=timeout, llm_max_retries=retries, llm_backoff_base=backoff_base,
        )
        return patch.object(UiSelfHealConfig, 'get_effective', return_value=eff)

    def test_retry_on_429_then_success(self):
        captured = {'calls': 0}
        sleep_calls = []
        responses = [
            _fake_resp(429),
            _fake_resp(200, {'choices': [{'message': {'content': '{"index": 1}'}}]}),
        ]

        class _Client:
            def __init__(self, timeout=None, **kwargs):  # 兼容 trust_env=False 等生产参数
                self._timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, headers=None, json=None):
                captured['calls'] += 1
                return responses.pop(0)

        with self._patch_effective(retries=2, backoff_base=0), \
                patch.object(self_heal.httpx, 'Client', _Client), \
                patch.object(self_heal.time, 'sleep', side_effect=lambda s: sleep_calls.append(s)):
            out = self_heal._call_llm_sync(_cfg(), [{'role': 'user', 'content': 'x'}])

        self.assertEqual(out, '{"index": 1}')
        self.assertEqual(captured['calls'], 2)  # 第 1 次 429，第 2 次成功

    def test_all_retries_exhausted_returns_none(self):
        captured = {'calls': 0}
        sleep_calls = []
        responses = [_fake_resp(429), _fake_resp(429), _fake_resp(429)]

        class _Client:
            def __init__(self, timeout=None, **kwargs):  # 兼容 trust_env=False 等生产参数
                self._timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, headers=None, json=None):
                captured['calls'] += 1
                return responses.pop(0)

        with self._patch_effective(retries=2, backoff_base=2), \
                patch.object(self_heal.httpx, 'Client', _Client), \
                patch.object(self_heal.time, 'sleep', side_effect=lambda s: sleep_calls.append(s)):
            out = self_heal._call_llm_sync(_cfg(), [{'role': 'user', 'content': 'x'}])

        self.assertIsNone(out)
        self.assertEqual(captured['calls'], 3)  # 共 2+1 次尝试
        # 指数退避：backoff * 2**attempt → 2, 4（末次不等待）
        self.assertEqual(sleep_calls, [2, 4])

    def test_business_4xx_no_retry(self):
        captured = {'calls': 0}

        class _Client:
            def __init__(self, timeout=None, **kwargs):  # 兼容 trust_env=False 等生产参数
                self._timeout = timeout

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, headers=None, json=None):
                captured['calls'] += 1
                return _fake_resp(401)  # 鉴权失败，业务错误，不应重试

        with self._patch_effective(retries=2, backoff_base=0), \
                patch.object(self_heal.httpx, 'Client', _Client):
            out = self_heal._call_llm_sync(_cfg(), [{'role': 'user', 'content': 'x'}])

        self.assertIsNone(out)
        self.assertEqual(captured['calls'], 1)  # 不重试，直接返回 None


# ---------------------------------------------------------------------------
# 执行引擎读取配置中心「UI 自愈定位配置」全局策略（B2 修订：默认 None 时才读）
# ---------------------------------------------------------------------------
class SelfHealGlobalConfigTests(SimpleTestCase):
    """TestExecutor / SeleniumTestEngine 在 enable_self_heal=None 时跟随全局配置。"""

    def _patch_effective(self, enable=True, max_per_case=7):
        from apps.requirement_analysis.models import UiSelfHealConfig
        eff = SimpleNamespace(
            enable_self_heal=enable, max_self_heal_per_case=max_per_case,
            llm_timeout=120, llm_max_retries=2, llm_backoff_base=1,
        )
        return patch.object(UiSelfHealConfig, 'get_effective', return_value=eff)

    def test_selenium_engine_reads_global_when_none(self):
        with self._patch_effective(enable=False, max_per_case=7):
            engine = SeleniumTestEngine(enable_self_heal=None, max_self_heal=None, heal_config=None)
        self.assertFalse(engine.enable_self_heal)
        self.assertEqual(engine.max_self_heal, 7)

    def test_test_executor_reads_global_when_none(self):
        from apps.ui_automation.test_executor import TestExecutor
        with self._patch_effective(enable=True, max_per_case=9):
            te = TestExecutor(
                SimpleNamespace(project=SimpleNamespace()),
                enable_self_heal=None, max_self_heal=None, heal_config=None,
            )
        self.assertTrue(te.enable_self_heal)
        self.assertEqual(te.max_self_heal, 9)

    def test_explicit_args_override_global(self):
        # 显式传值优先于全局配置（运行弹窗可覆盖）
        with self._patch_effective(enable=False, max_per_case=7):
            engine = SeleniumTestEngine(enable_self_heal=True, max_self_heal=2, heal_config=None)
        self.assertTrue(engine.enable_self_heal)
        self.assertEqual(engine.max_self_heal, 2)


class SelfHealD2WritebackTests(SimpleTestCase):
    """D2：自愈成功后把新定位器沉淀回 Element.backup_locators（去重、不阻断）。

    用假 Element 对象（自建、内存），不访问真实 DB，避免污染 dev 库。
    """

    def _fake_element(self, backups):
        el = SimpleNamespace(id=99001, backup_locators=backups)
        el.save = lambda **kwargs: None
        return el

    def test_selenium_writeback_appends_and_dedups(self):
        el = self._fake_element([{'strategy': 'id', 'value': 'old'}])
        engine = SeleniumTestEngine.__new__(SeleniumTestEngine)
        engine._writeback_healed_locator(el, ('css', '.new'))
        engine._writeback_healed_locator(el, ('css', '.new'))  # 重复，应忽略
        engine._writeback_healed_locator(el, ('id', 'old'))    # 已存在，应忽略
        self.assertEqual(el.backup_locators, [
            {'strategy': 'id', 'value': 'old'},
            {'strategy': 'css', 'value': '.new'},
        ])

    def test_writeback_none_element_is_noop(self):
        engine = SeleniumTestEngine.__new__(SeleniumTestEngine)
        engine._writeback_healed_locator(None, ('css', '.x'))  # 不应抛异常

    def test_test_executor_writeback_via_mock_orm(self):
        from apps.ui_automation import test_executor as te_mod
        from apps.ui_automation.test_executor import TestExecutor
        el = self._fake_element([])
        te = TestExecutor.__new__(TestExecutor)
        # 函数内 import：需 patch 定义处，而非引用处模块属性
        with patch('apps.ui_automation.models.Element') as mock_element:
            mock_element.objects.get.return_value = el
            te._writeback_healed_locator(99001, ('xpath', '//div'))
            te._writeback_healed_locator(99001, ('xpath', '//div'))
        self.assertEqual(el.backup_locators, [{'strategy': 'xpath', 'value': '//div'}])


class SelfHealD3StatsTests(SimpleTestCase):
    """D3：自愈触发次数/成功率汇总进执行结果 result_data。"""

    def _executor(self, attempts, successes):
        from apps.ui_automation.test_executor import TestExecutor
        te = TestExecutor.__new__(TestExecutor)
        te.execution = SimpleNamespace(save=lambda: None)
        te.test_suite = SimpleNamespace(save=lambda: None)
        te.results = []
        te.enable_self_heal = True
        te._self_heal_attempts = attempts
        te._self_heal_successes = successes
        return te

    def test_stats_written_into_result_data(self):
        te = self._executor(attempts=4, successes=3)
        te.update_execution_result('SUCCESS', passed=2, failed=0, skipped=0, duration=1.5)
        stats = te.execution.result_data['self_heal']
        self.assertEqual(stats['attempts'], 4)
        self.assertEqual(stats['successes'], 3)
        self.assertEqual(stats['success_rate'], 75.0)
        self.assertTrue(stats['enabled'])
        self.assertEqual(te.execution.result_data['summary']['self_heal'], stats)

    def test_zero_attempts_safe(self):
        te = self._executor(attempts=0, successes=0)
        te.update_execution_result('SUCCESS', passed=1)
        self.assertEqual(te.execution.result_data['self_heal']['success_rate'], 0.0)

    def test_selenium_engine_get_stats(self):
        engine = SeleniumTestEngine.__new__(SeleniumTestEngine)
        engine.enable_self_heal = True
        engine._self_heal_attempts = 2
        engine._self_heal_count = 1
        stats = engine.get_self_heal_stats()
        self.assertEqual(stats['attempts'], 2)
        self.assertEqual(stats['successes'], 1)
        self.assertEqual(stats['success_rate'], 50.0)


class NLToPlanTests(SimpleTestCase):
    """P2：自然语言转结构化探索计划（不联网、不访问 DB）。"""

    def test_empty_text_degrades(self):
        from apps.ui_automation.browser_explore import nl_to_plan
        r = nl_to_plan('   ')
        self.assertEqual(r['goal'], '')
        self.assertEqual(r['task_description'], '')

    def test_no_llm_config_degrades_to_original(self):
        from apps.ui_automation import browser_explore as be
        with patch.object(be, '_resolve_explore_llm_config_sync', return_value=None):
            r = be.nl_to_plan('测试登录页')
        self.assertEqual(r['goal'], '测试登录页')
        self.assertEqual(r['task_description'], '测试登录页')

    def test_success_parses_and_composes(self):
        from apps.ui_automation import browser_explore as be
        fake_cfg = SimpleNamespace()
        llm_json = ('{"goal":"验证登录流程","focus_areas":["错误密码提示"],'
                    '"suggested_steps":["输入错误密码","点击登录"],'
                    '"target_url_hint":"http://example.com/login"}')
        with patch.object(be, '_resolve_explore_llm_config_sync', return_value=fake_cfg), \
                patch('apps.ui_automation.self_heal._call_llm_sync', return_value=llm_json):
            r = be.nl_to_plan('帮我测登录')
        self.assertEqual(r['goal'], '验证登录流程')
        self.assertEqual(r['focus_areas'], ['错误密码提示'])
        self.assertIn('http://example.com/login', r['task_description'])
        self.assertIn('1. 输入错误密码', r['task_description'])

    def test_invalid_llm_json_degrades(self):
        from apps.ui_automation import browser_explore as be
        fake_cfg = SimpleNamespace()
        with patch.object(be, '_resolve_explore_llm_config_sync', return_value=fake_cfg), \
                patch('apps.ui_automation.self_heal._call_llm_sync', return_value='not json'):
            r = be.nl_to_plan('原始描述')
        self.assertEqual(r['goal'], '原始描述')
        self.assertEqual(r['task_description'], '原始描述')

    def test_endpoint_returns_400_on_empty(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from apps.ui_automation.views import AIExecutionRecordViewSet
        factory = APIRequestFactory()
        req = factory.post('/api/ui-automation/ai-execution-records/nl_to_plan/', {}, format='json')
        force_authenticate(req, user=SimpleNamespace(is_authenticated=True, pk=1))
        view = AIExecutionRecordViewSet.as_view({'post': 'nl_to_plan'})
        resp = view(req)
        self.assertEqual(resp.status_code, 400)

    def test_endpoint_returns_plan(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        from apps.ui_automation import browser_explore as be
        from apps.ui_automation.views import AIExecutionRecordViewSet
        factory = APIRequestFactory()
        req = factory.post(
            '/api/ui-automation/ai-execution-records/nl_to_plan/',
            {'task_description': '测试登录页'}, format='json',
        )
        force_authenticate(req, user=SimpleNamespace(is_authenticated=True, pk=1))
        view = AIExecutionRecordViewSet.as_view({'post': 'nl_to_plan'})
        with patch.object(be, '_resolve_explore_llm_config_sync', return_value=None):
            resp = view(req)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['task_description'], '测试登录页')
        self.assertEqual(resp.data['goal'], '测试登录页')
