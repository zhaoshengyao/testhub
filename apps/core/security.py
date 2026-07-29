"""集中式安全工具：SSRF 防护（出站 URL 协议白名单）、报告访问签名等。

SSRF（服务端请求伪造）是测试平台最常见的风险面之一：用户可配置健康检查 URL、
目标站点、LLM 端点等，服务端会代发 HTTP 请求。若允许 file://、gopher://、ftp://、
dict:// 等危险协议，攻击者可读取本地文件或探测内网。

本模块提供：
- ``validate_url_scheme``：强制仅放行 http/https（测试平台需访问内网 API，故不拦截
  私有地址段，仅收紧协议，避免误伤正常内部测试）。
- ``safe_http_get`` / ``safe_http_post``：带协议校验的 requests 封装，供无定制错误
  处理需求的落点直接复用。
- ``sign_report_token`` / ``verify_report_token``：为 Allure 报告生成短时签名 URL，
  使报告链接不可被未授权者直接猜测访问（原始文件存放于 REPORTS_ROOT，不挂静态路由）。
"""

import hashlib
import hmac
import ipaddress
import logging
import socket
import time
from urllib.parse import urlparse, urljoin

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# 报告签名 token 有效期（秒），默认 1 小时，过期需重新拉取执行详情获取新链接。
REPORT_TOKEN_TTL = 3600

# 出站请求仅允许 http/https。file/gopher/ftp/dict/javascript/data 等一律拒绝。
ALLOWED_HTTP_SCHEMES = ('http', 'https')

# 无论是否允许私网，以下云元数据 / 链路本地目标一律禁止（SSRF 高危：
# 攻击者可借服务端请求读取云厂商实例元数据中的临时凭据）。
ALWAYS_BLOCKED_HOSTNAMES = {
    '169.254.169.254',
    'metadata.google.internal',
    'metadata',
}
ALWAYS_BLOCKED_NETWORKS = (
    ipaddress.ip_network('169.254.0.0/16'),  # 链路本地 / 云元数据网段
)


def _resolve_ips(hostname):
    """将主机名解析为 IP 列表；解析失败返回空列表（视为不可信，但不强制拦截，
    以免离线环境误杀合法外部地址）。"""
    try:
        infos = socket.getaddrinfo(hostname, None)
    except (socket.gaierror, UnicodeError, ValueError, OSError):
        return []
    ips = set()
    for info in infos:
        addr = info[4][0].split('%')[0]  # 去掉 IPv6 Scope ID
        try:
            ips.add(ipaddress.ip_address(addr))
        except ValueError:
            continue
    return list(ips)


def is_restricted_host(hostname, allow_private=False):
    """判断主机是否应被 SSRF 防护拦截。

    - 始终拦截云元数据主机名及其网段（169.254.0.0/16）。
    - ``allow_private=False`` 时额外拦截私有/回环/链路本地/保留/多播地址；
      ``True`` 时放行私网（供自托管 LLM、内网测试目标等合法场景）。
    - DNS 解析失败时不强制拦截（避免离线误杀），但已知元数据主机名仍拦截。
    """
    if hostname in ALWAYS_BLOCKED_HOSTNAMES:
        return True
    ips = _resolve_ips(hostname)
    if not ips:
        return False
    for ip in ips:
        if any(ip in net for net in ALWAYS_BLOCKED_NETWORKS):
            return True
        if not allow_private and (
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast
        ):
            return True
    return False


def validate_ssrf_url(url, allow_private=False, allowed=ALLOWED_HTTP_SCHEMES):
    """SSRF 强校验：协议白名单 + 主机私网/元数据屏蔽。

    ``allow_private=True`` 时仅屏蔽云元数据（供自托管 LLM / 内网测试目标等
    合法内网访问）；``False`` 时额外屏蔽所有私网地址（供外部发现类抓取）。
    """
    parsed = validate_url_scheme(url, allowed=allowed)  # 协议 + netloc 校验
    host = parsed.hostname
    if not host:
        raise UnsafeUrlScheme('URL 缺少主机名')
    if is_restricted_host(host, allow_private=allow_private):
        raise UnsafeUrlScheme(
            f'目标主机 "{host}" 被 SSRF 防护拦截（私网 / 链路本地 / 云元数据）'
        )
    return parsed


class UnsafeUrlScheme(ValueError):
    """用户提供的 URL 使用了不被允许的协议（潜在 SSRF）。"""


def validate_url_scheme(url, allowed=ALLOWED_HTTP_SCHEMES):
    """校验出站 URL 协议白名单。

    - 空 URL → 报错
    - 协议不在白名单 → 报错（SSRF 防护，阻断 file:// / gopher:// / ftp:// 等）
    - 缺少主机名（netloc）→ 报错

    Returns:
        urllib.parse.ParseResult：解析结果，便于调用方进一步处理。
    """
    if not url or not str(url).strip():
        raise UnsafeUrlScheme('URL 不能为空')
    parsed = urlparse(str(url))
    scheme = (parsed.scheme or '').lower()
    if scheme not in allowed:
        raise UnsafeUrlScheme(
            f'不允许的 URL 协议 "{scheme or "无"}"，仅允许 {", ".join(allowed)}'
        )
    if not parsed.netloc:
        raise UnsafeUrlScheme('URL 缺少主机名（host），无法发起请求')
    return parsed


def safe_http_get(url, timeout=10, **kwargs):
    """带协议白名单 + SSRF 主机屏蔽的 ``requests.get`` 封装。

    ``allow_private``（默认 False）：为 False 时额外屏蔽私网/回环/链路本地地址，
    仅放行公网（适用于 OpenAPI 等外部发现类抓取）；为 True 时仅屏蔽云元数据，
    放行私网（适用于自托管 LLM、内网测试目标等合法内网访问）。
    重定向会被手动逐跳跟随，并对每一跳目标重新做 SSRF 校验。
    """
    return _safe_http_request('GET', url, timeout=timeout, **kwargs)


def safe_http_post(url, timeout=120, **kwargs):
    """带协议白名单 + SSRF 主机屏蔽的 ``requests.post`` 封装（见 ``safe_http_get``）。"""
    return _safe_http_request('POST', url, timeout=timeout, **kwargs)


def _safe_http_request(method, url, timeout=10, allow_private=False, max_redirects=5, **kwargs):
    """统一的带 SSRF 防护的请求封装，并重校验重定向目标。"""
    validate_ssrf_url(url, allow_private=allow_private)
    allow_redirects = kwargs.pop('allow_redirects', True)
    remaining = max_redirects if allow_redirects else 0
    current_url = url
    http_func = requests.get if method == 'GET' else requests.post
    while True:
        resp = http_func(current_url, timeout=timeout, allow_redirects=False, **kwargs)
        if resp.is_redirect and remaining > 0 and resp.headers.get('Location'):
            location = resp.headers['Location']
            if not isinstance(location, str):
                break
            current_url = urljoin(current_url, location)
            # 重定向二次校验：阻断指向私网/元数据的跳转
            validate_ssrf_url(current_url, allow_private=allow_private)
            remaining -= 1
            continue
        return resp


# ---------------------------------------------------------------------------
# 报告访问签名（短时效、单执行隔离）
# ---------------------------------------------------------------------------
def _report_token_payload(execution_id, ts, scope=''):
    # scope 用于隔离不同资源类型（api/ui/app）的 token，避免相同 execution_id
    # 在不同模块间被跨资源复用（潜在越权）。默认空以保持历史兼容。
    return f'{scope}:{execution_id}:{ts}'.encode('utf-8')


def sign_report_token(execution_id, scope=''):
    """为指定执行记录生成短时签名 token（``{timestamp}.{hmac}``）。

    用于构造受保护的报告访问 URL，避免报告文件被静态路由公开下载。
    ``scope`` 用于区分资源类型（如 'api'/'ui'/'app'），防止跨模块 token 复用。
    """
    ts = str(int(time.time()))
    sig = hmac.new(
        settings.SECRET_KEY.encode('utf-8'),
        _report_token_payload(execution_id, ts, scope),
        hashlib.sha256,
    ).hexdigest()
    return f'{ts}.{sig}'


def verify_report_token(token, execution_id, scope=''):
    """校验报告签名 token：结构正确、未过期、且绑定到该 execution_id + scope。

    Returns:
        bool：有效为真。
    """
    if not token:
        return False
    try:
        ts, sig = token.split('.', 1)
        ts_int = int(ts)
    except (ValueError, AttributeError):
        return False
    now = int(time.time())
    if ts_int > now:
        # 拒绝未来时间戳，避免签名 token 永不过期
        return False
    if now - ts_int > REPORT_TOKEN_TTL:
        return False
    expected = hmac.new(
        settings.SECRET_KEY.encode('utf-8'),
        _report_token_payload(execution_id, ts, scope),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, sig)
