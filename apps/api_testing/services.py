"""AI 接口分析服务（AI 流水线 Phase 2 · 接口补全）

对批量 ApiRequest 自写 prompt，调用 AIServiceConfig 的 LLM 端点补全
语义化命名 / 描述 / 断言。api_testing 没有 AIService 类，须自写 requests 调用，
仿 AIServiceConfigViewSet.complete_parameter_descriptions 的调用模式。

设计要点（对齐 v2.3）：
- 鉴权依赖语义并入 description（附「[需登录态]」标记）/ extractors，不新增字段（无 auth_dep 字段）。
- api_key 非空校验，为空直接跳过。
- 调用共享网关失败时重试（403/429/5xx + 指数退避 + Retry-After），与 requirement_analysis
  的非流式客户端判定逐字对齐（PITFALLS #36：网关饱和回 403，不是密钥问题）。
- 失败绝不覆盖 HAR 导入的原始 description——只通过返回值把失败上抛给 pipeline 判 fail-hard。
"""

import json
import logging
import time

import requests
from django.conf import settings

from .models import ApiRequest, AIServiceConfig

logger = logging.getLogger(__name__)

# 与 requirement_analysis.AIModelService.call_openai_compatible_api 对齐
_LLM_MAX_RETRIES = 5

# 单批接口数上限。一次把全部接口塞进一个 prompt 时，模型返回的 JSON 会轻松超过
# 配置里的 max_tokens（默认 4096）被截断，解析必然失败 → fail-hard，整条流水线
# 在最后一阶段白挂。按 20 个/批切分（输出约 2000 tokens，留足余量）。
_API_ANALYZE_BATCH_SIZE = 20


def _post_chat_completions(cfg, prompt: str) -> dict:
    """同步调用 OpenAI 兼容 chat/completions，带网关瞬时失败重试。

    403/429/5xx 走指数退避（尊重 Retry-After）；401/400 等业务 4xx 立即抛出。
    返回解析后的 JSON dict；全部重试耗尽后抛最后一个异常。
    """
    url = f"{cfg.base_url.rstrip('/')}/chat/completions"
    headers = {
        'Authorization': f'Bearer {cfg.api_key}',
        'Content-Type': 'application/json',
    }
    payload = {
        'model': cfg.model_name,
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': cfg.max_tokens,
        'temperature': cfg.temperature,
    }
    for attempt in range(_LLM_MAX_RETRIES + 1):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=120)
            status = getattr(resp, 'status_code', None)
            if status is not None and (status in (429, 403) or 500 <= status < 600):
                if attempt < _LLM_MAX_RETRIES:
                    retry_after = resp.headers.get('Retry-After')
                    try:
                        backoff = float(retry_after) if retry_after else 2.0 * (2 ** attempt)
                    except (TypeError, ValueError):
                        backoff = 2.0 * (2 ** attempt)
                    logger.warning(
                        'analyze_api_requests: LLM 网关返回 %s，第 %s/%s 次退避 %.1fs',
                        status, attempt + 1, _LLM_MAX_RETRIES, backoff,
                    )
                    time.sleep(backoff)
                    continue
            resp.raise_for_status()
            return resp.json()
        except requests.HTTPError as exc:
            # raise_for_status 抛出的非重试类错误（如 401/400）：不重试，直接上抛
            status = getattr(getattr(exc, 'response', None), 'status_code', None)
            if status is not None and (status in (429, 403) or 500 <= status < 600) \
                    and attempt < _LLM_MAX_RETRIES:
                retry_after = getattr(exc.response, 'headers', {}).get('Retry-After')
                try:
                    backoff = float(retry_after) if retry_after else 2.0 * (2 ** attempt)
                except (TypeError, ValueError):
                    backoff = 2.0 * (2 ** attempt)
                logger.warning(
                    'analyze_api_requests: LLM 网关 HTTP %s，第 %s/%s 次退避 %.1fs',
                    status, attempt + 1, _LLM_MAX_RETRIES, backoff,
                )
                time.sleep(backoff)
                continue
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt < _LLM_MAX_RETRIES:
                backoff = 2.0 * (2 ** attempt)
                logger.warning(
                    'analyze_api_requests: LLM 连接失败，第 %s/%s 次退避 %.1fs: %s',
                    attempt + 1, _LLM_MAX_RETRIES, backoff, exc,
                )
                time.sleep(backoff)
                continue
            raise
    raise RuntimeError('analyze_api_requests: LLM 重试次数耗尽')


def _resolve_api_analysis_config():
    """解析接口分析用 LLM 配置——优先级与 ui_automation 探索侧保持一致。

    优先级（2026-11-19 回归修复）：
      1. AIModelConfig(role='writer')：平台主配置入口（「AI 配置中心」）。接口的语义
         命名 / 描述补全 / 断言推断属生成类任务，与用例编写能力同源；
      2. AIModelConfig(role='reviewer')：writer 未配时回退；
      3. AIServiceConfig(role in ('description', 'explore'))：api_testing 旧配置，
         兼容历史库。

    历史问题：此前只认 AIServiceConfig(role='description')，而现网所有 LLM 配置都在
    AIModelConfig（AIServiceConfig 表为空），导致 Stage 4 必然 skipped →
    依「失败不降级」铁律整条 fail-hard。

    两张表的 base_url / api_key / model_name / max_tokens / temperature 字段同构，
    可被 _post_chat_completions 无差别消费。

    Returns: 配置对象，无可用配置时返回 None。
    """
    try:
        from apps.requirement_analysis.models import AIModelConfig
        for role in ('writer', 'reviewer'):
            cfg = (AIModelConfig.objects
                   .filter(is_active=True, role=role)
                   .order_by('id').first())
            if cfg and cfg.api_key:
                return cfg
    except Exception as exc:  # noqa: BLE001
        logger.warning('analyze_api_requests: 解析 AIModelConfig 失败: %s', exc)

    try:
        cfg = (AIServiceConfig.objects
               .filter(is_active=True, role__in=('description', 'explore'))
               .order_by('id').first())
        if cfg and cfg.api_key:
            return cfg
    except Exception as exc:  # noqa: BLE001
        logger.warning('analyze_api_requests: 解析 AIServiceConfig 失败: %s', exc)

    return None


def analyze_api_requests(api_request_ids: list, instruction: str = "", usage_holder: dict = None) -> dict:
    """批量读取 ApiRequest → 调 LLM → 写回命名/描述/断言。

    Args:
        api_request_ids: ApiRequest id 列表
        instruction: 可选的补充指令（如「重点分析登录接口」）
        usage_holder: 可选的可变字典，用于累积本次 LLM 调用的 token 用量；
                      形如 {'prompt_tokens':0,'completion_tokens':0,'total_tokens':0}，
                      若 provider 未返回 usage 则跳过（不写入）。

    Returns:
        {"analyzed": int, "failed": bool, "skipped": bool, "reason": str,
         "usage": dict|None}
      - failed=True 表示 LLM 调用/解析失败（重试已耗尽），由调用方决定 fail-hard；
        本函数绝不覆盖原始 description。
      - skipped=True 表示配置缺失/端点协议不允许（无法调用）。
    """
    cfg = _resolve_api_analysis_config()
    if not cfg:
        reason = ('无可用接口分析模型配置：AIModelConfig(writer/reviewer) 与 '
                  'AIServiceConfig(description/explore) 均无激活记录或 api_key 为空')
        logger.warning('analyze_api_requests: %s，跳过 AI 分析', reason)
        return {"analyzed": 0, "failed": False, "skipped": True,
                "reason": reason, "usage": None}

    reqs = list(ApiRequest.objects.filter(id__in=api_request_ids))
    if not reqs:
        return {"analyzed": 0, "failed": False, "skipped": False,
                "reason": '', "usage": None}

    # SSRF 防护：LLM 端点仅放行 http/https（批次循环外校验一次即可）
    try:
        from apps.core.security import validate_url_scheme
        validate_url_scheme(cfg.base_url)
    except Exception as exc:  # noqa: BLE001
        reason = f'LLM 端点协议不被允许: {exc}'
        logger.warning('analyze_api_requests: %s，跳过 AI 分析', reason)
        return {"analyzed": 0, "failed": False, "skipped": True,
                "reason": reason, "usage": None}

    total_analyzed = 0
    usage_acc = None
    batch_total = (len(reqs) + _API_ANALYZE_BATCH_SIZE - 1) // _API_ANALYZE_BATCH_SIZE

    for start in range(0, len(reqs), _API_ANALYZE_BATCH_SIZE):
        chunk = reqs[start:start + _API_ANALYZE_BATCH_SIZE]
        batch_no = start // _API_ANALYZE_BATCH_SIZE + 1
        prompt = _build_api_analyze_prompt(chunk, instruction)
        try:
            resp_json = _post_chat_completions(cfg, prompt)
            content = resp_json['choices'][0]['message']['content']

            # token 用量累加（provider 未返回 usage 时跳过）；model 无条件写入，
            # 便于 pipeline 的 token 段展示真实模型名（P0-6 口径统一）
            if usage_holder is not None:
                usage_holder['model'] = cfg.model_name
                raw_usage = resp_json.get('usage')
                if raw_usage:
                    for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                        val = raw_usage.get(k, 0) or 0
                        usage_holder[k] = usage_holder.get(k, 0) + val
                    usage_acc = usage_acc or {}
                    for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                        usage_acc[k] = usage_acc.get(k, 0) + (raw_usage.get(k, 0) or 0)

            enriched = _parse_api_analyze_json(content)
            if not enriched:
                # 空数组/非 JSON：视为本批失败。模型输出被截断时往往返回半截 JSON，
                # 静默当"成功但 0 条"会掩盖问题（用户铁律：失败不降级）。
                raise ValueError('模型返回无法解析为 JSON 数组（疑似输出被截断）')

            for item in enriched:
                patch = {k: v for k, v in item.get('patch', {}).items() if k != 'auth_dep'}
                if not patch:
                    continue
                ApiRequest.objects.filter(id=item['id']).update(**patch)
            total_analyzed += len(enriched)
            logger.info(
                'analyze_api_requests: 第 %s/%s 批完成，返回 %s 条',
                batch_no, batch_total, len(enriched),
            )
        except Exception as exc:
            reason = (
                f'LLM 调用失败（第 {batch_no}/{batch_total} 批，重试已耗尽）: {exc}'
                if batch_total > 1 else f'LLM 调用失败（重试已耗尽）: {exc}'
            )
            logger.error('analyze_api_requests: %s；保留原始 description 不覆盖', reason)
            return {"analyzed": total_analyzed, "failed": True, "skipped": False,
                    "reason": reason, "usage": None}

    return {"analyzed": total_analyzed, "failed": False, "skipped": False,
            "reason": '', "usage": usage_acc}


def _build_api_analyze_prompt(reqs, instruction: str) -> str:
    lines = []
    for r in reqs:
        lines.append(
            f"- id={r.id} | method={r.method} | url={r.url} | "
            f"当前名称={r.name} | 当前描述={r.description or '无'}"
        )
    req_block = "\n".join(lines)

    instruction_block = f"\n补充指令：{instruction}\n" if instruction else ""

    return f"""你是一个 API 测试专家。请分析以下接口请求，给出语义化命名、用途描述和业务断言。

{req_block}
{instruction_block}
请对每个接口返回：
1. name: 语义化中文命名（如「用户登录」「获取宠物列表」），简洁准确
2. description: 接口用途说明；若该接口依赖登录态，请在末尾追加标记「[需登录态]」
3. assertions: 业务断言列表（每项 {{"type":"status_code"|"contains"|"json_path","expected":...,"enabled":true}}），如响应含 token 字段则补充 json_path 断言

请严格返回 JSON 数组，格式如下（不要包含其他文字）：
[
  {{
    "id": 123,
    "patch": {{
      "name": "用户登录",
      "description": "用户使用账号密码登录，返回 token [需登录态]",
      "assertions": [{{"type":"status_code","expected":200,"enabled":true}}]
    }}
  }}
]"""


def _parse_api_analyze_json(content: str) -> list:
    """容错解析 LLM 返回的 JSON 数组。"""
    if not content:
        return []
    content = content.strip()
    # 去除可能的 ```json ``` 包裹
    if content.startswith("```"):
        content = content.strip("`")
        if content.lower().startswith("json"):
            content = content[4:]
        content = content.strip()
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        # 退而求其次：截取首个 [ 到末个 ]
        start = content.find("[")
        end = content.rfind("]")
        if start == -1 or end == -1 or end <= start:
            logger.warning("analyze_api_requests: 无法解析 LLM 返回 JSON")
            return []
        try:
            data = json.loads(content[start:end + 1])
        except json.JSONDecodeError:
            return []
    if not isinstance(data, list):
        return []
    valid = []
    for item in data:
        if isinstance(item, dict) and item.get("id") is not None and item.get("patch"):
            valid.append(item)
    return valid
