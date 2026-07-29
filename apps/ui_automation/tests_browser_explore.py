"""browser-use AI 智能探索采集 — 单元测试

重点验证：
- capture_traffic_ai 录制 HAR 后按 hybrid 域名过滤（第三方噪声丢弃）
- _build_agent_llm 从 AIServiceConfig 构造 LLM；缺少配置时抛 BrowserUseUnavailable
- browser-use 缺失时抛 BrowserUseUnavailable（由 pipeline best-effort 捕获）
不依赖真实浏览器 / LLM（全部 mock）。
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
    BrowserUseUnavailable,
    _build_agent_llm,
)


class BrowserExploreUnitTests(TestCase):
    def _patch_browser_use(self, fake_har_path):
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
        agent_inst.run = AsyncMock()
        agent_mock.return_value = agent_inst

        profile_mock.return_value = MagicMock()
        self.profile_mock = profile_mock

        session_inst = MagicMock()
        session_inst.start = AsyncMock()
        session_inst.stop = AsyncMock()
        session_inst.get_current_page = AsyncMock(return_value=MagicMock())
        session_inst.export_storage_state = AsyncMock(return_value={'cookies': []})
        session_mock.return_value = session_inst

        # 受控 HAR 路径；os.close 打桩避免假 fd 报错
        mkstemp_patch = patch('tempfile.mkstemp', return_value=(3, fake_har_path))
        mkstemp_patch.start()
        self.addCleanup(mkstemp_patch.stop)
        close_patch = patch('os.close', lambda fd: None)
        close_patch.start()
        self.addCleanup(close_patch.stop)
        return agent_inst, session_inst

    @staticmethod
    def _write_har(path, entries):
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'log': {'entries': entries, 'pages': [{'title': 'x'}]}}, f)

    def test_capture_traffic_ai_filters_by_domain(self):
        fd, path = tempfile.mkstemp(suffix='.har')
        os.close(fd)
        entries = [
            {'request': {'url': 'https://api.shop.com/api/login', 'method': 'POST',
                         'headers': [{'name': 'authorization', 'value': 'Bearer x'}],
                         'postData': {'mimeType': 'application/json', 'text': '{}'}},
             'response': {'status': 200}},
            {'request': {'url': 'https://google-analytics.com/collect', 'method': 'GET'},
             'response': {'status': 200}},
            {'request': {'url': 'https://api.shop.com/api/users', 'method': 'GET'},
             'response': {'status': 200}},
        ]
        self._write_har(path, entries)
        self._patch_browser_use(path)
        with patch.object(browser_explore, '_build_agent_llm', return_value=MagicMock()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', account='u', password='p',
                goal='explore', options={'max_steps': 5}, domains=['api.shop.com']))

        self.assertEqual(result['request_count'], 2)
        urls = [e['request']['url'] for e in result['har']['log']['entries']]
        self.assertIn('https://api.shop.com/api/login', urls)
        self.assertIn('https://api.shop.com/api/users', urls)
        self.assertNotIn('https://google-analytics.com/collect', urls)
        self.assertIn('authorization', result['auth_headers'])
        self.assertEqual(result['explore_mode'], 'ai_explore')
        self.assertIsInstance(result['login_detected'], bool)

    def test_capture_traffic_ai_domain_fallback_etld(self):
        """domains 为空时回退 target_url 注册域 eTLD+1，保留跨子域真实接口。"""
        fd, path = tempfile.mkstemp(suffix='.har')
        os.close(fd)
        entries = [
            {'request': {'url': 'https://api.shop.com/a'}, 'response': {'status': 200}},
            {'request': {'url': 'https://www.shop.com/b'}, 'response': {'status': 200}},
            {'request': {'url': 'https://cdn.jsdelivr.net/c'}, 'response': {'status': 200}},
        ]
        self._write_har(path, entries)
        self._patch_browser_use(path)
        with patch.object(browser_explore, '_build_agent_llm', return_value=MagicMock()):
            result = asyncio.run(capture_traffic_ai(
                'https://www.shop.com', options={}, domains=None))
        urls = [e['request']['url'] for e in result['har']['log']['entries']]
        self.assertEqual(len(urls), 2)
        self.assertNotIn('https://cdn.jsdelivr.net/c', urls)

    def test_build_agent_llm_ok(self):
        cfg = MagicMock()
        cfg.api_key = 'k'
        cfg.base_url = 'http://llm'
        cfg.model_name = 'm'
        with patch('browser_use.llm.ChatOpenAI') as mock_chat, \
                patch('apps.api_testing.models.AIServiceConfig.objects.filter') as f:
            f.return_value.order_by.return_value.first.return_value = cfg
            llm = _build_agent_llm()
        self.assertIs(llm, mock_chat.return_value)
        mock_chat.assert_called_once_with(
            model='m', api_key='k', base_url='http://llm', temperature=0.2)

    def test_build_agent_llm_missing_config(self):
        with patch('apps.api_testing.models.AIServiceConfig.objects.filter') as f:
            f.return_value.order_by.return_value.first.return_value = None
            with self.assertRaises(BrowserUseUnavailable):
                _build_agent_llm()

    def test_missing_browser_use_raises_unavailable(self):
        """browser-use 未安装时给出清晰错误，便于 pipeline best-effort 跳过。"""
        with patch.dict('sys.modules', {'browser_use.agent.service': None}):
            with self.assertRaises(BrowserUseUnavailable):
                asyncio.run(capture_traffic_ai('https://example.com'))

    def test_capture_traffic_ai_restores_storage_state(self):
        """传入 storage_state 时经 BrowserProfile 恢复会话，并跳过 best-effort 登录（免密重跑）。"""
        fd, path = tempfile.mkstemp(suffix='.har')
        os.close(fd)
        entries = [{'request': {'url': 'https://api.shop.com/a'}, 'response': {'status': 200}}]
        self._write_har(path, entries)
        fake_ss = {'cookies': [{'name': 'sid', 'value': 'x'}]}
        self._patch_browser_use(path)
        with patch.object(browser_explore, '_do_login') as mock_login, \
             patch.object(browser_explore, '_build_agent_llm', return_value=MagicMock()):
            asyncio.run(capture_traffic_ai(
                'https://www.shop.com', account='u', password='p',
                storage_state=fake_ss))
        self.profile_mock.assert_called_once()
        self.assertEqual(
            self.profile_mock.call_args.kwargs.get('storage_state'), fake_ss)
        self.assertFalse(mock_login.called)
