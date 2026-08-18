"""AI 接口分析服务（AI 流水线 Phase 2 · 接口补全）

对批量 ApiRequest 自写 prompt，调用 AIServiceConfig 的 LLM 端点补全
语义化命名 / 描述 / 断言。api_testing 没有 AIService 类，须自写 requests 调用，
仿 AIServiceConfigViewSet.complete_parameter_descriptions 的调用模式。

设计要点（对齐 v2.3）：
- 鉴权依赖语义并入 description（附「[需登录态]」标记）/ extractors，不新增字段（无 auth_dep 字段）。
- api_key 非空校验，为空直接跳过。
- LLM 调用 try/except 兜底，失败不阻断主流程，仅留「未分析」标记。
"""

import json
import logging

import requests
from django.conf import settings

from .models import ApiRequest, AIServiceConfig

logger = logging.getLogger(__name__)


def analyze_api_requests(api_request_ids: list, instruction: str = "", usage_holder: dict = None) -> dict:
    """批量读取 ApiRequest → 调 LLM → 写回命名/描述/断言。

    Args:
        api_request_ids: ApiRequest id 列表
        instruction: 可选的补充指令（如「重点分析登录接口」）
        usage_holder: 可选的可变字典，用于累积本次 LLM 调用的 token 用量；
                      形如 {'prompt_tokens':0,'completion_tokens':0,'total_tokens':0}，
                      若 provider 未返回 usage 则跳过（不写入）。

    Returns:
        {"analyzed": int, "failed": bool, "usage": dict|None}
    """
    cfg = AIServiceConfig.objects.filter(role='description', is_active=True).order_by('id').first()
    if not cfg or not cfg.api_key:
        logger.warning('analyze_api_requests: 无可用 AIServiceConfig 或 api_key 为空，跳过 AI 分析')
        return {"analyzed": 0, "failed": False, "skipped": True}

    reqs = list(ApiRequest.objects.filter(id__in=api_request_ids))
    if not reqs:
        return {"analyzed": 0, "failed": False, "usage": None}

    prompt = _build_api_analyze_prompt(reqs, instruction)

    # SSRF 防护：LLM 端点仅放行 http/https
    try:
        from apps.core.security import validate_url_scheme
        validate_url_scheme(cfg.base_url)
    except Exception as exc:  # noqa: BLE001
        logger.warning('analyze_api_requests: LLM 端点协议不被允许，跳过 AI 分析: %s', exc)
        return {"analyzed": 0, "failed": False, "skipped": True}

    try:
        resp = requests.post(
            f"{cfg.base_url.rstrip('/')}/chat/completions",
            headers={
                "Authorization": f"Bearer {cfg.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": cfg.model_name,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": cfg.max_tokens,
                "temperature": cfg.temperature,
            },
            timeout=120,
        )
        resp.raise_for_status()
        resp_json = resp.json()
        content = resp_json['choices'][0]['message']['content']
        # 采集 token 用量（provider 未返回 usage 时跳过）
        usage = None
        if usage_holder is not None:
            raw_usage = resp_json.get('usage')
            if raw_usage:
                usage = {
                    'prompt_tokens': raw_usage.get('prompt_tokens', 0),
                    'completion_tokens': raw_usage.get('completion_tokens', 0),
                    'total_tokens': raw_usage.get('total_tokens', 0),
                }
                usage_holder['prompt_tokens'] = usage_holder.get('prompt_tokens', 0) + usage['prompt_tokens']
                usage_holder['completion_tokens'] = usage_holder.get('completion_tokens', 0) + usage['completion_tokens']
                usage_holder['total_tokens'] = usage_holder.get('total_tokens', 0) + usage['total_tokens']
                usage_holder.setdefault('model', cfg.model_name)
        enriched = _parse_api_analyze_json(content)
        for item in enriched:
            patch = {k: v for k, v in item.get('patch', {}).items() if k != 'auth_dep'}
            if not patch:
                continue
            ApiRequest.objects.filter(id=item['id']).update(**patch)
        return {"analyzed": len(enriched), "failed": False, "usage": usage}
    except Exception as exc:
        logger.error(f'analyze_api_requests LLM 调用失败（不阻断主流程）: {exc}')
        ApiRequest.objects.filter(id__in=api_request_ids).update(
            description="[AI 分析失败，待手动补全]"
        )
        return {"analyzed": 0, "failed": True, "usage": None}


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
