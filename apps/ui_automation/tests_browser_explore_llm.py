"""browser_explore._build_agent_llm 的 async 修复 + 配置优先级单测（纯 mock）。

回归背景：
- ai_explore 原本在 async event loop 中同步查库，触发 SynchronousOnlyOperation；
  修复后 _build_agent_llm 为 async，用 sync_to_async 包裹同步解析函数。
- P0-3：探索侧与 nl_to_plan 共用 _resolve_explore_llm_config_sync，
  优先级改为 AIModelConfig(browser_use_text) 优先、AIServiceConfig 回退，
  保证「规划模型 = 执行模型」。
"""
import asyncio
from unittest.mock import patch, MagicMock

from django.test import SimpleTestCase

from apps.ui_automation.browser_explore import _build_agent_llm, BrowserUseUnavailable


class BuildAgentLLMTests(SimpleTestCase):
    def _mock_cfg(self, api_key='k', model='m', base='http://x'):
        cfg = MagicMock()
        cfg.api_key = api_key
        cfg.model_name = model
        cfg.base_url = base
        return cfg

    def test_async_returns_chatopenai_primary(self):
        """browser_use_text 可用时构造 ChatOpenAI，且查询条件正确。"""
        cfg = self._mock_cfg()
        chat = MagicMock()
        with patch('apps.requirement_analysis.models.AIModelConfig') as MockModel, \
                patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('browser_use.llm.ChatOpenAI', chat):
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = cfg
            result = asyncio.run(_build_agent_llm(resilient=False))

        self.assertIs(result, chat.return_value)
        chat.assert_called_once_with(
            model='m', api_key='k', base_url='http://x', temperature=0.2,
        )
        MockModel.objects.filter.assert_called_once_with(is_active=True, role='browser_use_text')
        MockCfg.objects.filter.assert_not_called()

    def test_no_config_raises_browseruse_unavailable(self):
        """两套都无配置时抛 BrowserUseUnavailable，而非静默返回。"""
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('apps.requirement_analysis.models.AIModelConfig') as MockModel:
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = None
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = None
            with self.assertRaises(BrowserUseUnavailable):
                asyncio.run(_build_agent_llm())

    def test_config_without_key_falls_through(self):
        """browser_use_text 有记录但 api_key 为空 → 回退到 AIServiceConfig。"""
        empty = self._mock_cfg(api_key='')
        fb = self._mock_cfg(api_key='fb', model='fb-model', base='http://fb/v1')
        chat = MagicMock()
        with patch('apps.requirement_analysis.models.AIModelConfig') as MockModel, \
                patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('browser_use.llm.ChatOpenAI', chat):
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = empty
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = fb
            result = asyncio.run(_build_agent_llm(resilient=False))

        self.assertIs(result, chat.return_value)
        chat.assert_called_once_with(
            model='fb-model', api_key='fb', base_url='http://fb/v1', temperature=0.2,
        )

    def test_service_config_fallback_when_model_config_missing(self):
        """AIModelConfig 无记录时回退到 AIServiceConfig(explore/description)。"""
        chat = MagicMock()
        cfg = self._mock_cfg(api_key='svc-key', model='svc-model', base='http://svc/v1')
        with patch('apps.requirement_analysis.models.AIModelConfig') as MockModel, \
                patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('browser_use.llm.ChatOpenAI', chat):
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = None
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = cfg
            result = asyncio.run(_build_agent_llm(resilient=False))

        self.assertIs(result, chat.return_value)
        chat.assert_called_once_with(
            model='svc-model', api_key='svc-key', base_url='http://svc/v1', temperature=0.2,
        )
        MockCfg.objects.filter.assert_called_once_with(
            is_active=True, role__in=('explore', 'description'),
        )

    def test_error_message_mentions_both_config_sources(self):
        """报错必须说清两套配置都查过，否则用户不知道该去哪儿配。"""
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('apps.requirement_analysis.models.AIModelConfig') as MockModel:
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = None
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = None
            with self.assertRaises(BrowserUseUnavailable) as ctx:
                asyncio.run(_build_agent_llm())
        msg = str(ctx.exception)
        self.assertIn('AIServiceConfig', msg)
        self.assertIn('AIModelConfig', msg)
        self.assertIn('browser_use_text', msg)
