"""Swagger / OpenAPI 规范抓取（URL → spec dict）

与浏览器全量扫描（抓包 → HAR）并列的第二种接口采集策略：
用户给出 Swagger/OpenAPI 文档地址，服务端 SSRF 安全抓取并解析为
spec dict，交由 ``apps.api_testing.importers.SwaggerImporter`` 入库。

设计要点：
- 所有出站请求强制走 ``apps.core.security.safe_http_get``（协议白名单，
  拒绝 file:// / gopher:// / ftp:// 等），天然继承全局 SSRF 防护。
- 支持 JSON 与 YAML（YAML 需 PyYAML，缺失时给出明确错误而非静默失败）。
- ``discover_openapi_spec`` 在常见路径探测，提升「只给站点根域名」时的易用性。
"""

import json
import logging
from typing import Any, Dict, Optional, Tuple

from apps.core.security import safe_http_get, validate_ssrf_url

logger = logging.getLogger(__name__)


# 常见 Swagger/OpenAPI 文档路径（探测时使用），顺序即优先级
COMMON_SWAGGER_PATHS = [
    '/v3/api-docs',
    '/v2/api-docs',
    '/swagger/v1/swagger.json',
    '/swagger.json',
    '/swagger-ui/swagger.json',
    '/api-docs',
    '/openapi.json',
    '/.well-known/openapi.json',
    '/swagger/docs/v1',
]


def fetch_openapi_spec(url: str, timeout: int = 30, allow_redirects: bool = True) -> Dict[str, Any]:
    """SSRF 安全抓取单个 Swagger/OpenAPI 规范 URL，返回解析后的 dict。

    Args:
        url: 规范文档完整地址（必须 http/https，否则抛 UnsafeUrlScheme）。
        timeout: 请求超时（秒）。
        allow_redirects: 是否跟随重定向。

    Raises:
        UnsafeUrlScheme: URL 协议不被允许（SSRF 防护）。
        requests.HTTPError: HTTP 状态码非 2xx。
        ValueError: 响应既不是合法 JSON 也无法解析为 YAML。
    """
    # safe_http_get 内部已做协议白名单 + SSRF 主机屏蔽（外部发现类抓取默认屏蔽私网，
    # 并对重定向目标二次校验），天然继承全局 SSRF 防护。
    validate_ssrf_url(url, allow_private=False)
    resp = safe_http_get(url, timeout=timeout, allow_redirects=allow_redirects, allow_private=False)
    resp.raise_for_status()
    content_type = resp.headers.get('Content-Type', '') or ''
    return _parse_spec_text(resp.text, content_type)


def _parse_spec_text(text: str, content_type: str = '') -> Dict[str, Any]:
    """将规范文档文本解析为 dict，优先 JSON，其次 YAML。"""
    text = (text or '').strip()
    if not text:
        raise ValueError('响应内容为空，无法解析 Swagger/OpenAPI 规范')

    # 优先尝试 JSON（绝大多数文档为 JSON）
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Content-Type 指明 yaml，或文本以 openapi:/swagger: 开头 → 走 YAML
    looks_yaml = ('yaml' in content_type.lower()) or text[:40].lstrip().startswith(('openapi:', 'swagger:'))
    if looks_yaml:
        try:
            import yaml
            data = yaml.safe_load(text)
            if isinstance(data, dict):
                return data
            raise ValueError('YAML 解析结果不是对象')
        except ImportError:
            raise ValueError('响应为 YAML 但服务端未安装 PyYAML，无法解析；请改用 JSON 格式规范或安装 PyYAML')
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f'YAML 解析失败: {exc}')

    # 兜底再试一次 YAML（部分服务 Content-Type 未标注）
    try:
        import yaml
        data = yaml.safe_load(text)
        if isinstance(data, dict):
            return data
    except ImportError:
        pass
    except Exception:  # noqa: BLE001
        pass

    raise ValueError('响应既非合法 JSON，也无法解析为 YAML（YAML 需安装 PyYAML）')


def _looks_like_spec(obj: Any) -> bool:
    """判定解析结果是否像一份 Swagger/OpenAPI 规范。"""
    if not isinstance(obj, dict):
        return False
    return bool(obj.get('paths') or obj.get('swagger') or obj.get('openapi'))


def discover_openapi_spec(base_url: str, timeout: int = 30) -> Tuple[str, Dict[str, Any]]:
    """在常见路径探测 Swagger/OpenAPI 规范。

    先探测站点根（base_url 本身可能就是文档），再依次探测
    ``COMMON_SWAGGER_PATHS``。命中返回 ``(url, spec_dict)``。

    Raises:
        ValueError: 所有候选路径均未发现规范。
    """
    base = (base_url or '').strip().rstrip('/')
    if not base:
        raise ValueError('base_url 不能为空')

    candidates = [base] + [f'{base}{p}' for p in COMMON_SWAGGER_PATHS]
    last_err: Optional[str] = None
    for url in candidates:
        try:
            spec = fetch_openapi_spec(url, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            logger.debug('Swagger 探测 %s 失败: %s', url, exc)
            continue
        if _looks_like_spec(spec):
            return url, spec

    raise ValueError(f'未在 {base} 的常见路径发现 Swagger/OpenAPI 规范' + (f'（末次错误：{last_err}）' if last_err else ''))
