"""
S0 共享基建 `apps/core/ws_protocol.py` 的单元测试。

约束：不联网、不起服务 —— channel_layer 一律 mock，不真连 Redis。
"""

import unittest
from unittest import mock

from django.test import SimpleTestCase

from apps.core.ws_protocol import (
    TASK_EVENT_HANDLER,
    build_websocket_patterns,
    push_done,
    push_log,
    push_progress,
    push_sample,
    push_status,
    push_task_event,
    task_group,
)
from apps.core.ws_protocol import TaskRunConsumer
from apps.core.ws_protocol import _cookie_value


class GroupNamingTests(SimpleTestCase):
    def test_group_name_convention(self):
        """group 命名必须统一：`<module>_run_<run_id>`（方案 §4.2）。"""
        self.assertEqual(task_group('perf', 42), 'perf_run_42')
        self.assertEqual(task_group('security', 7), 'security_run_7')
        self.assertEqual(task_group('mqtt', 13), 'mqtt_run_13')


class CookieParseTests(SimpleTestCase):
    """JWTCookieAuthMiddleware 的 Cookie 头解析（P3 鉴权基础）。"""

    def test_parse_access_token_from_cookie_header(self):
        scope = {'headers': [(b'cookie', b'csrftoken=abc; access_token=xyz123; other=1')]}
        self.assertEqual(_cookie_value(scope, 'access_token'), 'xyz123')

    def test_cookie_value_may_contain_equals(self):
        # JWT 里含 '=' padding，partition 只按第一个 '=' 切，值里剩余的 '=' 要保留
        scope = {'headers': [(b'cookie', b'access_token=abc.def==')]}
        self.assertEqual(_cookie_value(scope, 'access_token'), 'abc.def==')

    def test_no_cookie_header_returns_none(self):
        self.assertIsNone(_cookie_value({'headers': []}, 'access_token'))

    def test_missing_key_returns_none(self):
        scope = {'headers': [(b'cookie', b'other=1')]}
        self.assertIsNone(_cookie_value(scope, 'access_token'))

    def test_scope_without_headers_key(self):
        self.assertIsNone(_cookie_value({}, 'access_token'))


class PushTests(SimpleTestCase):
    """推送必须「失败不崩」—— Redis 挂了任务也要能跑完。"""

    def _mock_layer(self):
        """channel_layer.group_send 是协程，必须用 AsyncMock 才能被 async_to_sync 调用。"""
        layer = mock.MagicMock()
        layer.group_send = mock.AsyncMock()
        return layer

    def test_payload_is_nested(self):
        """channels 的 type 与业务 type 冲突，业务事件必须放在内层 event 里。"""
        layer = self._mock_layer()
        with mock.patch('channels.layers.get_channel_layer', return_value=layer):
            ok = push_task_event('perf', 42, {'type': 'log', 'message': 'hello'})

        self.assertTrue(ok)
        group, payload = layer.group_send.call_args[0]
        self.assertEqual(group, 'perf_run_42')
        self.assertEqual(payload['type'], TASK_EVENT_HANDLER)
        # 内层保留业务 type
        self.assertEqual(payload['event']['type'], 'log')
        self.assertEqual(payload['event']['message'], 'hello')
        # 附带上下文，前端不必自己猜
        self.assertEqual(payload['event']['run_id'], 42)
        self.assertEqual(payload['event']['module'], 'perf')

    def test_no_channel_layer_returns_false(self):
        """未配置 CHANNEL_LAYERS 时静默跳过，不能抛异常。"""
        with mock.patch('channels.layers.get_channel_layer', return_value=None):
            self.assertFalse(push_task_event('perf', 1, {'type': 'log'}))

    def test_redis_error_is_swallowed(self):
        """Redis 不可用是常见故障，绝不能让正在跑的压测/扫描崩掉。"""
        with mock.patch('channels.layers.get_channel_layer', side_effect=RuntimeError('redis down')):
            self.assertFalse(push_task_event('security', 2, {'type': 'log'}))

    def test_group_send_exception_is_swallowed(self):
        layer = self._mock_layer()
        layer.group_send.side_effect = OSError('connection reset')
        with mock.patch('channels.layers.get_channel_layer', return_value=layer):
            self.assertFalse(push_task_event('mqtt', 3, {'type': 'log'}))
        layer.group_send.assert_awaited_once()  # 确实尝试推送过，只是失败被吞掉

    def test_helper_event_shapes(self):
        layer = self._mock_layer()
        with mock.patch('channels.layers.get_channel_layer', return_value=layer):
            push_log('perf', 1, '中文日志', level='warn')
            push_status('perf', 1, 'running')
            push_progress('perf', 1, 55.5, stage='ramping')
            push_sample('perf', 1, {'rps': 12.5})
            push_done('perf', 1, {'total': 10})

        types = [c[0][1]['event']['type'] for c in layer.group_send.call_args_list]
        self.assertEqual(types, ['log', 'status', 'progress', 'sample', 'done'])
        events = [c[0][1]['event'] for c in layer.group_send.call_args_list]
        self.assertEqual(events[0]['message'], '中文日志')
        self.assertEqual(events[0]['level'], 'warn')
        self.assertEqual(events[2]['percent'], 55.5)
        self.assertEqual(events[2]['stage'], 'ramping')
        self.assertEqual(events[3]['data']['rps'], 12.5)
        self.assertEqual(events[4]['summary'], {'total': 10})


class ConsumerTests(SimpleTestCase):
    """Consumer 基类的契约。"""

    def test_subclass_declares_group_prefix(self):
        class PerfRunConsumer(TaskRunConsumer):
            group_prefix = 'perf'

        self.assertEqual(PerfRunConsumer.group_prefix, 'perf')
        self.assertEqual(PerfRunConsumer.url_kwarg, 'run_id')
        # 默认不鉴权（与现有 AppExecutionConsumer 一致，避免 Channels 无 JWT 中间件时全断）
        self.assertFalse(PerfRunConsumer.require_auth)
        self.assertTrue(hasattr(PerfRunConsumer, 'task_event'))

    def test_build_websocket_patterns(self):
        class PerfRunConsumer(TaskRunConsumer):
            group_prefix = 'perf'

        patterns = build_websocket_patterns('perf-testing', PerfRunConsumer)
        self.assertEqual(len(patterns), 1)
        pattern = patterns[0].pattern._regex if hasattr(patterns[0].pattern, '_regex') else str(patterns[0].pattern)
        self.assertIn('ws/perf-testing/runs/', pattern)
        self.assertIn('run_id', pattern)


if __name__ == '__main__':
    unittest.main()
