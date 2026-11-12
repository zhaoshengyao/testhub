"""智谱限流（HTTP 429）退避重试的纯单元测试 —— 全部 mock，不触网。"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from django.test import SimpleTestCase
from httpx import Request, Response

from apps.requirement_analysis.models import AIModelConfig, AIModelService


def _cfg():
    c = MagicMock(spec=AIModelConfig)
    c.model_name = 'glm-4.7'
    c.base_url = 'https://open.bigmodel.cn/api/paas/v4'
    c.api_key = 'x'
    c.max_tokens = 4096
    c.temperature = 0.7
    c.top_p = 0.9
    c.get_model_type_display.return_value = '智谱'
    return c


def _client(post_mock):
    client = MagicMock()
    client.post = post_mock
    cm = AsyncMock()
    cm.__aenter__.return_value = client
    cm.__aexit__.return_value = False
    return cm


def _call(cfg, post_mock):
    """包好所有 patch 跑一次调用，返回 (result_or_None, post_call_count)。"""
    cm = _client(post_mock)
    with patch('apps.requirement_analysis.models.httpx.AsyncClient', return_value=cm), \
         patch('apps.requirement_analysis.models.asyncio.sleep', new=AsyncMock()), \
         patch('apps.requirement_analysis.models.validate_ssrf_url'):
        result = None
        try:
            result = asyncio.run(AIModelService.call_openai_compatible_api(
                cfg, [{'role': 'user', 'content': 'hi'}]))
        except Exception:
            pass
    return result, cm.__aenter__.return_value.post.call_count


class LLMRetryTests(SimpleTestCase):
    """验证 call_openai_compatible_api 的 429/5xx 退避重试行为。"""

    def test_retry_on_429_then_success(self):
        cfg = _cfg()
        req = Request('POST', 'http://x')
        r429 = Response(429, request=req, text='{"error":{"code":"1302"}}')
        r200 = Response(200, request=req,
                        json={'choices': [{'message': {'content': 'ok'}}]})
        result, calls = _call(cfg, AsyncMock(side_effect=[r429, r200]))
        self.assertEqual(calls, 2, '429 后应重试 1 次，共 2 次调用')
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_5xx_is_retried(self):
        cfg = _cfg()
        req = Request('POST', 'http://x')
        r500 = Response(500, request=req, text='internal')
        r200 = Response(200, request=req,
                        json={'choices': [{'message': {'content': 'ok'}}]})
        result, calls = _call(cfg, AsyncMock(side_effect=[r500, r200]))
        self.assertEqual(calls, 2, '5xx 应重试')
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_403_gateway_saturation_is_retried(self):
        """403 = new-api 网关「上游负载已饱和」，是瞬时容量问题，必须重试。

        2026-10-16 事故：把 403 归入不可恢复错误直接抛出，与网关饱和窗口叠加，
        让 ai_explore 与后续 LLM 阶段一起被打死。
        """
        cfg = _cfg()
        req = Request('POST', 'http://x')
        r403 = Response(403, request=req,
                        text='{"error":{"message":"当前分组上游负载已饱和，请稍后重试"}}')
        r200 = Response(200, request=req,
                        json={'choices': [{'message': {'content': 'ok'}}]})
        result, calls = _call(cfg, AsyncMock(side_effect=[r403, r200]))
        self.assertEqual(calls, 2, '403（网关饱和）应重试 1 次，共 2 次调用')
        self.assertEqual(result['choices'][0]['message']['content'], 'ok')

    def test_no_retry_on_401(self):
        cfg = _cfg()
        req = Request('POST', 'http://x')
        r401 = Response(401, request=req, text='unauthorized')
        _, calls = _call(cfg, AsyncMock(side_effect=[r401]))
        self.assertEqual(calls, 1, '401（密钥无效）为不可恢复错误，不应重试')

    def test_retry_exhausted_raises(self):
        cfg = _cfg()
        req = Request('POST', 'http://x')
        r429 = Response(429, request=req, text='rate limit')
        # 持续返回 429（而非 side_effect 列表，避免耗尽后抛 StopAsyncIteration）
        _, calls = _call(cfg, AsyncMock(return_value=r429))
        # 第 1 次尝试 + MAX_RETRIES(5) 次重试 = 6 次
        self.assertEqual(calls, 6)


# ──────────────────────────────────────────────
# 流式路径（call_openai_compatible_api_stream）的 HTTP 层重试
# 2026-10-16：流式版原先对网关抖动零容忍（非流式有 429/403/5xx 退避，流式一个都没有），
# 而流水线的需求分析/用例生成走的正是流式 → 网关饱和会直接打死这些阶段。
# ──────────────────────────────────────────────

class _FakeStreamResponse:
    """httpx 流式响应替身：只实现被测代码用到的接口。"""

    def __init__(self, status, lines=(), headers=None, body=b''):
        self.status_code = status
        self._lines = list(lines)
        self.headers = headers or {}
        self._body = body

    async def aread(self):
        return self._body

    async def aiter_lines(self):
        for line in self._lines:
            yield line


def _stream_ctx(response):
    ctx = AsyncMock()
    ctx.__aenter__.return_value = response
    ctx.__aexit__.return_value = False
    return ctx


def _stream_client(responses):
    """构造 AsyncClient 替身；client.stream(...) 依次返回 responses 对应的上下文。"""
    client = MagicMock()
    if len(responses) == 1:
        client.stream = MagicMock(return_value=_stream_ctx(responses[0]))
    else:
        client.stream = MagicMock(side_effect=[_stream_ctx(r) for r in responses])
    cm = AsyncMock()
    cm.__aenter__.return_value = client
    cm.__aexit__.return_value = False
    return cm, client


_STREAM_OK_LINES = [
    'data: {"choices":[{"delta":{"content":"hello"},"finish_reason":null}]}',
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
    'data: [DONE]',
]


def _call_stream(cfg, cm):
    """驱动 async generator 直到结束；返回 (chunks, exception_or_None)。"""
    async def _drive():
        out = []
        async for chunk in AIModelService.call_openai_compatible_api_stream(
                cfg, [{'role': 'user', 'content': 'hi'}]):
            out.append(chunk)
        return out

    with patch('apps.requirement_analysis.models.httpx.AsyncClient', return_value=cm), \
         patch('apps.requirement_analysis.models.asyncio.sleep', new=AsyncMock()), \
         patch('apps.requirement_analysis.models.validate_ssrf_url'):
        try:
            return asyncio.run(_drive()), None
        except Exception as exc:  # noqa: BLE001 - 被测行为可能抛错
            return [], exc


class StreamLlmRetryTests(SimpleTestCase):
    """流式路径必须与非流式路径共享同一套瞬时错误判定（403/429/5xx）。"""

    def test_stream_retry_on_403_then_success(self):
        """网关饱和 403 后重试成功，且调用方拿到的内容不重复。"""
        cfg = _cfg()
        r403 = _FakeStreamResponse(403, body=b'{"error":"upstream saturated"}')
        r200 = _FakeStreamResponse(200, lines=_STREAM_OK_LINES)
        cm, client = _stream_client([r403, r200])

        chunks, err = _call_stream(cfg, cm)

        self.assertIsNone(err, f'403 后重试应成功，不该抛错：{err}')
        self.assertEqual(client.stream.call_count, 2, '403 应触发 1 次重试')
        self.assertEqual(''.join(chunks), 'hello', '重试后内容必须完整且不重复')

    def test_stream_retry_on_429_then_success(self):
        cfg = _cfg()
        r429 = _FakeStreamResponse(
            429, body=b'rate limited', headers={'Retry-After': '3'})
        r200 = _FakeStreamResponse(200, lines=_STREAM_OK_LINES)
        cm, client = _stream_client([r429, r200])

        chunks, err = _call_stream(cfg, cm)

        self.assertIsNone(err)
        self.assertEqual(client.stream.call_count, 2, '429 应触发重试')
        self.assertEqual(''.join(chunks), 'hello')

    def test_stream_5xx_is_retried(self):
        cfg = _cfg()
        r500 = _FakeStreamResponse(500, body=b'boom')
        r200 = _FakeStreamResponse(200, lines=_STREAM_OK_LINES)
        cm, client = _stream_client([r500, r200])

        _, err = _call_stream(cfg, cm)

        self.assertIsNone(err)
        self.assertEqual(client.stream.call_count, 2, '5xx 应触发重试')

    def test_stream_no_retry_on_401(self):
        """401（密钥无效）是不可恢复错误，必须一次即抛，不能白等 62s 退避。"""
        cfg = _cfg()
        r401 = _FakeStreamResponse(401, body=b'unauthorized')
        cm, client = _stream_client([r401])

        _, err = _call_stream(cfg, cm)

        self.assertIsNotNone(err, '401 必须抛出')
        self.assertIn('401', str(err))
        self.assertEqual(client.stream.call_count, 1, '401 不应重试')

    def test_stream_retry_exhausted_raises(self):
        cfg = _cfg()
        r403 = _FakeStreamResponse(403, body=b'saturated')
        # 单一响应对象重复使用 → 每次 stream() 都返回它
        cm, client = _stream_client([r403])

        _, err = _call_stream(cfg, cm)

        self.assertIsNotNone(err, '持续 403 必须最终抛出（不降级）')
        self.assertIn('403', str(err))
        # 1 次初始 + MAX_RETRIES(5) 次重试
        self.assertEqual(client.stream.call_count, 6)
