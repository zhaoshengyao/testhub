"""探索产出 fail-hard 校验单测（2026-10-15）。

背景：ai_explore 的 HAR 录制在 browser_use 0.10.1 里是死代码，
Agent 真实探索 13 分钟、踩到 25+ 接口，最终采集 0 请求、0 快照，
流水线却一路走到 completed。"失败不降级"铁律必须同时挡住
**异常**与**空结果**。
"""

from unittest.mock import MagicMock

from django.test import SimpleTestCase

from apps.pipeline.services import _assert_explore_yielded


def _fake_run():
    run = MagicMock()
    run.status = 'browser_exploring'
    run.artifacts = {}
    run.stage_logs = []
    return run


class ExploreYieldAssertTests(SimpleTestCase):

    def test_positive_yield_passes(self):
        run = _fake_run()
        _assert_explore_yielded(run, 'manual', 12, 5)
        self.assertNotEqual(run.status, 'failed')

    def test_zero_requests_with_snapshots_warns_but_passes(self):
        """manual 遍历正常、站点本身无 XHR 接口：放行（UI 用例仍有产出）。"""
        run = _fake_run()
        _assert_explore_yielded(run, 'manual', 0, 7)
        self.assertNotEqual(run.status, 'failed')

    def test_zero_everything_fails_hard(self):
        run = _fake_run()
        with self.assertRaises(RuntimeError):
            _assert_explore_yielded(run, 'ai_explore', 0, 0)
        self.assertEqual(run.status, 'failed')
        self.assertEqual(run.artifacts.get('failed_stage'), 'browser_exploring')

    def test_swagger_zero_endpoints_fails_hard(self):
        run = _fake_run()
        with self.assertRaises(RuntimeError) as ctx:
            _assert_explore_yielded(run, 'swagger', 0, 0)
        self.assertIn('Swagger', str(ctx.exception))
        self.assertEqual(run.status, 'failed')
