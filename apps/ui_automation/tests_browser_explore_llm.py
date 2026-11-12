"""browser_explore._build_agent_llm 的 async 修复单测（纯 mock，不触网不连 DB）。

回归背景：ai_explore 路径原本在 async event loop 中同步调用
AIServiceConfig.objects...first()，触发 Django 的 SynchronousOnlyOperation。
修复后 _build_agent_llm 改为 async，并用 sync_to_async 包裹该查询。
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

    def test_async_returns_chatopenai(self):
        """await _build_agent_llm() 应通过 sync_to_async 查到配置并构造 ChatOpenAI。"""
        cfg = self._mock_cfg()
        chat = MagicMock()
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('browser_use.llm.ChatOpenAI', chat):
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = cfg
            result = asyncio.run(_build_agent_llm())

        self.assertIs(result, chat.return_value)
        chat.assert_called_once_with(
            model='m', api_key='k', base_url='http://x', temperature=0.2,
        )
        # 确认查询条件正确
        MockCfg.objects.filter.assert_called_once_with(
            is_active=True, role__in=('explore', 'description'),
        )

    def test_no_config_raises_browseruse_unavailable(self):
        """配置缺失/无 key 时应抛 BrowserUseUnavailable，而非静默返回。"""
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg:
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = None
            with self.assertRaises(BrowserUseUnavailable):
                asyncio.run(_build_agent_llm())

    def test_config_without_key_raises(self):
        """有配置但 api_key 为空时也应抛 BrowserUseUnavailable。"""
        cfg = self._mock_cfg(api_key='')
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('apps.requirement_analysis.models.AIModelConfig') as MockModel:
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = cfg
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = None
            with self.assertRaises(BrowserUseUnavailable):
                asyncio.run(_build_agent_llm())

    # ── 回退到 AI 配置中心（2026-10-14 事故修复） ──
    # 项目里两套 AI 配置并存，而 AIServiceConfig.ROLE_CHOICES 根本没有 'explore'。
    # 用户在 AI 配置中心配了 browser_use_text，若这里只认第一套，就会报
    # 「缺少可用配置」——明明配过 AI 却跑不起来。

    def test_falls_back_to_aimodelconfig_when_service_config_missing(self):
        chat = MagicMock()
        fb = self._mock_cfg(api_key='fb-key', model='fb-model', base='http://fb/v1')
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('apps.requirement_analysis.models.AIModelConfig') as MockModel, \
                patch('browser_use.llm.ChatOpenAI', chat):
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = None
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = fb
            result = asyncio.run(_build_agent_llm())

        self.assertIs(result, chat.return_value)
        chat.assert_called_once_with(
            model='fb-model', api_key='fb-key', base_url='http://fb/v1', temperature=0.2,
        )
        MockModel.objects.filter.assert_called_once_with(is_active=True, role='browser_use_text')

    def test_service_config_takes_priority_over_fallback(self):
        """第一套可用时不查第二套（避免配置来源漂移）。"""
        chat = MagicMock()
        cfg = self._mock_cfg(api_key='k')
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('apps.requirement_analysis.models.AIModelConfig') as MockModel, \
                patch('browser_use.llm.ChatOpenAI', chat):
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = cfg
            asyncio.run(_build_agent_llm())
            MockModel.objects.filter.assert_not_called()

    def test_error_message_mentions_both_config_sources(self):
        """报错必须说清两套配置都查过，否则用户不知道该去哪儿配。"""
        with patch('apps.api_testing.models.AIServiceConfig') as MockCfg, \
                patch('apps.requirement_analysis.models.AIModelConfig') as MockModel:
            MockCfg.objects.filter.return_value.order_by.return_value.first.return_value = None
            MockModel.objects.filter.return_value.order_by.return_value.first.return_value = None
            with self.assertRaises(BrowserUseUnavailable) as ctx:
                asyncio.run(_build_agent_llm())
        msg = str(ctx.exception)
        self.assertIn('AIServiceConfig', msg)
        self.assertIn('AIModelConfig', msg)
        self.assertIn('browser_use_text', msg)
