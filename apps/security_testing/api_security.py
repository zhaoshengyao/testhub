# -*- coding: utf-8 -*-
"""S4 接口安全测试：变体生成 + 判定引擎（方案 §5.4 / §5.5）。

**本模块是纯函数库**：不碰 DB、不发网络请求、不读文件。全部输入都是普通
dict，全部输出都是普通 dict/list。这样做的原因只有一个 —— 变体生成与判定
是整套 S4 里唯一有算法的地方，必须能被单测穷举覆盖，而不需要起服务、造靶站。

分层：
- ``generate_variants()``  接口 + 规则 → 变体列表（每项含 ``overrides``）
- ``judge_response()``     规则 + 响应 → ``(是否命中, 原因文案)``

``overrides`` 的键与 ``ApiExecutionEngine.render_request(api_request, ctx, overrides=)``
完全对齐：``{'method','url','headers','params','body'}``。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: 单次扫描的变体总数上限（接口 × 规则 × 注入点）。达上限**显式告警**，不静默截断。
MAX_VARIANTS_PER_RUN = 500

#: 变体之间的请求间隔（秒）。串行 + 间隔 = "温和模式"，避免把测试环境打挂。
DEFAULT_DELAY = 0.2

#: 被视为"凭证"的请求头。``unauth`` 类规则会逐个剥离它们。
SENSITIVE_AUTH_HEADERS: Tuple[str, ...] = (
    'authorization', 'cookie', 'x-auth-token', 'x-token',
    'x-api-key', 'token', 'access-token',
)

#: SQL 注入的响应特征词（数据库报错回显）。
#: 只列各数据库**独有**的报错片段，不用 'syntax' / 'error' 这类通用词 —— 否则
#: 任何返回 4xx JSON 的接口都会误报。
SQL_ERROR_SIGNATURES: Tuple[str, ...] = (
    'you have an error in your sql syntax',
    'unclosed quotation mark after the character string',
    'quoted string not properly terminated',
    'sqlstate[',
    'pg::syntaxerror',
    'psycopg2.errors',
    'ora-01756',
    'ora-00933',
    'microsoft ole db provider for sql server',
    'sqlite3.operationalerror',
    'sqlite error',
    'sequelizedatabaseerror',
)

#: 命令注入的响应特征词（命令回显）。
COMMAND_ECHO_SIGNATURES: Tuple[str, ...] = (
    'uid=0(root)',
    'uid=33(www-data)',
    'gid=0(root)',
    'volume serial number is',
    'directory of c:\\',
    'bin/bash:',
    '/bin/sh:',
)

#: 敏感信息泄露的响应特征词。
SENSITIVE_LEAK_SIGNATURES: Tuple[str, ...] = (
    '-----begin rsa private key-----',
    '-----begin openssh private key-----',
    '-----begin private key-----',
    'aws_secret_access_key',
    'traceback (most recent call last)',
)

#: 可注入 body 的类型（``raw`` 无法按 key 注入，直接放弃）。
INJECTABLE_BODY_TYPES: Tuple[str, ...] = ('json', 'form-data', 'x-www-form-urlencoded')

#: 类别 → CWE 编号。给 Finding 补上标准编号，便于与外部平台/报告对齐。
CATEGORY_CWE: Dict[str, str] = {
    'sqli': 'CWE-89',
    'xss': 'CWE-79',
    'path_traversal': 'CWE-22',
    'cmdi': 'CWE-78',
    'idor': 'CWE-639',
    'unauth': 'CWE-306',
    'sensitive_leak': 'CWE-200',
}

#: **只有"注入式"类别才做基线一致性抑制**。
#: unauth / idor / sensitive_leak 的命中条件本身就是"响应与正常请求无差别"或
#: "响应里有敏感内容"，拿基线去比会把真漏洞直接压掉 —— 漏报比误报更危险。
BASELINE_SUPPRESSIBLE_CATEGORIES: Tuple[str, ...] = ('sqli', 'xss', 'path_traversal', 'cmdi')

#: URL 路径中的数字段（IDOR 注入点）
_PATH_ID_RE = re.compile(r'(?<=/)(\d+)(?=/|$)')


# --------------------------------------------------------------------------- #
# 归一化工具
# --------------------------------------------------------------------------- #

def normalize_headers(headers: Any) -> Dict[str, str]:
    """请求头归一化为 dict。

    接口测试模块允许两种写法：``{'K': 'V'}`` 与 ``[{'key','value','enabled'}]``
    （``render_headers`` 两种都认）。变体生成必须先把它们统一成 dict，否则
    "去掉 Authorization" 这类操作要写两遍。
    """
    if isinstance(headers, list):
        out: Dict[str, str] = {}
        for item in headers:
            if not isinstance(item, dict):
                continue
            if not item.get('enabled', True) or not item.get('key'):
                continue
            out[str(item['key'])] = str(item.get('value', ''))
        return out
    if isinstance(headers, dict):
        return {str(k): str(v) for k, v in headers.items()}
    return {}


def normalize_mapping(data: Any) -> Dict[str, Any]:
    """params / form body 归一化为 dict（忽略未启用项）。"""
    if isinstance(data, list):
        out: Dict[str, Any] = {}
        for item in data:
            if isinstance(item, dict) and item.get('enabled', True) and item.get('key'):
                out[str(item['key'])] = item.get('value', '')
        return out
    if isinstance(data, dict):
        return dict(data)
    return {}


def render_payload(template: str, param_name: str = '') -> str:
    """展开 payload 模板里的 ``{{param}}`` 占位符。

    占位符存在的意义：同一个逻辑载荷要打到不同参数上时，载荷本身往往需要知道
    参数名（如 ``1' AND (SELECT ... WHERE {column})``）。不写占位符则原样返回。
    """
    if not template:
        return ''
    return str(template).replace('{{param}}', param_name or '')


def _body_data(body: Any) -> Tuple[str, Any]:
    """拆出 body 的 ``(type, data)``。非法结构一律按 ``('none', None)``。"""
    if not isinstance(body, dict):
        return 'none', None
    return str(body.get('type') or 'none'), body.get('data')


def _with_body_data(body: Any, new_data: Any) -> Dict[str, Any]:
    """构造替换了 ``data`` 的 body 副本（保持 type 等其它键不变）。"""
    new_body = dict(body) if isinstance(body, dict) else {}
    new_body['data'] = new_data
    return new_body


def _non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) > 0
    return True


# --------------------------------------------------------------------------- #
# 变体生成
# --------------------------------------------------------------------------- #

def _variant(overrides: Dict[str, Any], location: str, point: str, key: str, payload: str) -> Dict[str, Any]:
    return {
        'overrides': overrides,
        'location': location,
        'injection': {'point': point, 'key': key, 'payload': payload},
    }


def _param_variants(api_request: Dict[str, Any], rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """``params`` 每个 key 注入一次 + ``body`` 每个顶层 key 注入一次。"""
    payload_template = rule.get('payload_template') or ''
    variants: List[Dict[str, Any]] = []

    params = normalize_mapping(api_request.get('params'))
    for key in params:
        payload = render_payload(payload_template, key)
        variants.append(_variant(
            {'params': {**params, key: payload}},
            f'params.{key}', 'params', str(key), payload,
        ))

    body = api_request.get('body')
    body_type, body_data = _body_data(body)
    if body_type in INJECTABLE_BODY_TYPES and isinstance(body_data, dict):
        for key in body_data:
            payload = render_payload(payload_template, str(key))
            variants.append(_variant(
                {'body': _with_body_data(body, {**body_data, key: payload})},
                f'body.{key}', 'body', str(key), payload,
            ))
    return variants


def _idor_variants(api_request: Dict[str, Any], rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """URL 路径里的每个数字段逐个替换。

    ``payload_template`` 支持逗号分隔的多个候选值（如 ``"1,2,999999"``）——
    越权测试的合法做法就是拿"另一个对象的 ID"去试，而单一值往往试不出来。
    """
    url = str(api_request.get('url') or '')
    if not url:
        return []
    candidates = [c.strip() for c in str(rule.get('payload_template') or '').split(',') if c.strip()]
    if not candidates:
        return []

    segments = list(_PATH_ID_RE.finditer(url))
    if not segments:
        return []

    variants: List[Dict[str, Any]] = []
    for match in segments:
        original = match.group(1)
        for candidate in candidates:
            # 与原值相同的候选无意义（等于没换 ID，不可能发现越权）
            if candidate == original:
                continue
            new_url = url[:match.start()] + candidate + url[match.end():]
            variants.append(_variant(
                {'url': new_url},
                f'path[{match.start()}] {original}→{candidate}',
                'path', f'index:{match.start()}', candidate,
            ))
    return variants


def _unauth_variants(api_request: Dict[str, Any], rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """剥离凭证头。逐个剥离 + 全剥离，便于定位"是哪个头在起作用"。"""
    headers = normalize_headers(api_request.get('headers'))
    present = [k for k in headers if k.lower() in SENSITIVE_AUTH_HEADERS]

    variants: List[Dict[str, Any]] = []
    for key in present:
        stripped = {k: v for k, v in headers.items() if k != key}
        variants.append(_variant(
            {'headers': stripped}, f'header.{key}（已剥离）', 'header', key, '',
        ))
    if not present:
        # 请求本来就没带凭证：仍要发一次，用于发现"完全开放"的接口。
        # 此时 overrides 为空，等价于原请求 —— 也是唯一合理的做法。
        variants.append(_variant({}, '无凭证头（原样请求）', 'header', '', ''))
    elif len(present) > 1:
        stripped = {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_AUTH_HEADERS}
        variants.append(_variant(
            {'headers': stripped}, 'header.*（全部剥离）', 'header', '*', '',
        ))
    return variants


def _passive_variants(api_request: Dict[str, Any], rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """不注入、只看响应（``sensitive_leak``）。"""
    return [_variant({}, 'response', 'response', '', '')]


_CATEGORY_GENERATORS = {
    'sqli': _param_variants,
    'xss': _param_variants,
    'path_traversal': _param_variants,
    'cmdi': _param_variants,
    'idor': _idor_variants,
    'unauth': _unauth_variants,
    'sensitive_leak': _passive_variants,
}


def generate_variants(
    api_request: Dict[str, Any],
    rule: Dict[str, Any],
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """生成一个「接口 × 规则」的全部变体。

    :param api_request: ``{'method','url','headers','params','body'}``
    :param rule: ``{'category','payload_template','matcher',...}``
    :param limit: 本次生成的上限（上层用它做全局预算分配），``None`` 表示不限。
    :return: 变体列表，每项 ``{'overrides','location','injection'}``。
             未知类别返回 ``[]``（**不猜**，宁可少测也不乱打）。
    """
    category = str(rule.get('category') or '')
    generator = _CATEGORY_GENERATORS.get(category)
    if generator is None:
        return []
    variants = generator(api_request, rule)
    if limit is not None and limit >= 0:
        variants = variants[:limit]
    return variants


# --------------------------------------------------------------------------- #
# 判定引擎
# --------------------------------------------------------------------------- #

def _json_path(data: Any, path: str) -> Any:
    """极简 JSON path：``a.b.0.c``，支持 ``$.`` 前缀与 ``[0]`` 下标。"""
    if data is None or not path:
        return None
    token = str(path).strip()
    if token.startswith('$'):
        token = token[1:]
    token = token.replace('[', '.').replace(']', '')
    current = data
    for part in [p for p in token.split('.') if p != '']:
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, list):
            if not part.isdigit():
                return None
            index = int(part)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def _match_regex(expr: str, body: str) -> bool:
    if not expr:
        return False
    try:
        return re.search(expr, body or '', re.IGNORECASE | re.MULTILINE) is not None
    except re.error:
        # 规则写错正则不应让整次扫描崩；当作未命中并如实说明
        return False


def _builtin_judge(category: str, status_code: Optional[int], body: str) -> Tuple[bool, str]:
    """规则未配置 matcher 时的类别兜底判定（方案 §5.5 末行）。"""
    text = (body or '').lower()
    if category == 'unauth':
        if status_code is not None and 200 <= status_code < 300 and (body or '').strip():
            return True, '未携带凭证仍返回 2xx 且响应体非空，存在未授权访问'
        return False, '未携带凭证未获得有效响应（已拦截或无需认证但无内容）'
    if category == 'sqli':
        for sig in SQL_ERROR_SIGNATURES:
            if sig in text:
                return True, f'响应中出现数据库报错特征：{sig}'
        return False, '响应未出现数据库报错特征'
    if category == 'cmdi':
        for sig in COMMAND_ECHO_SIGNATURES:
            if sig in text:
                return True, f'响应中出现命令回显特征：{sig}'
        return False, '响应未出现命令回显特征'
    if category == 'sensitive_leak':
        for sig in SENSITIVE_LEAK_SIGNATURES:
            if sig in text:
                return True, f'响应中出现敏感信息特征：{sig}'
        return False, '响应未出现敏感信息特征'
    return False, f'类别 {category} 无内置判定，且规则未配置 matcher'


def judge_response(
    category: str,
    matcher: Optional[Dict[str, Any]],
    *,
    status_code: Optional[int],
    body: str = '',
    json_body: Any = None,
) -> Tuple[bool, str]:
    """判定一次变体响应是否命中漏洞。

    ``matcher`` 结构（方案 §5.5）：``{"type": "regex|status|jsonpath", "expr": "...", "expect": true}``

    ``expect`` 的语义：把「表达式是否匹配」与「期望是否匹配」做异或 ——
    ``expect=true`` 时匹配即命中；``expect=false`` 时匹配反而说明**合规**，
    不命中才是缺陷（用于"响应不应包含堆栈"这类反向规则）。
    """
    matcher = matcher or {}
    mtype = str(matcher.get('type') or '').strip().lower()
    expr = matcher.get('expr')
    expect = bool(matcher.get('expect', True))

    if not mtype:
        return _builtin_judge(category, status_code, body or '')

    if mtype == 'regex':
        matched = _match_regex(str(expr or ''), body or '')
        return (matched == expect), (
            f"响应体{'命中' if matched else '未命中'}正则 {expr}（期望 {'命中' if expect else '不命中'}）"
        )

    if mtype == 'status':
        try:
            target = int(str(expr).strip())
        except (TypeError, ValueError):
            return False, f'status matcher 的 expr 不是整数：{expr!r}'
        matched = status_code == target
        return (matched == expect), f'响应状态码 {status_code}（期望 {"==" if expect else "!="} {target}）'

    if mtype == 'jsonpath':
        value = _json_path(json_body, str(expr or ''))
        matched = _non_empty(value)
        shown = repr(value)[:120]
        return (matched == expect), f'JSON 路径 {expr} 取值 {shown}（期望 {"非空" if expect else "为空"}）'

    return False, f'未知的 matcher 类型：{mtype}'


def same_as_baseline(
    status_code: Optional[int],
    body: str,
    baseline: Optional[Dict[str, Any]],
) -> bool:
    """变体响应是否与"未注入"的基线响应**完全一致**。

    用途：抑制最常见的误报类 —— 接口本身就会返回数据库报错文案/堆栈，
    注入与否响应一字不差，说明注入根本没有生效到后端。此时判"存在注入"
    是错的。只要状态码或响应体有任一不同，就不抑制（交由 matcher 判定）。

    基线不存在时一律返回 ``False``（不抑制）—— 宁可多报也不能漏。
    """
    if not baseline:
        return False
    if status_code != baseline.get('status_code'):
        return False
    return (body or '') == (baseline.get('body') or '')


def should_suppress_by_baseline(
    category: str,
    status_code: Optional[int],
    body: str,
    baseline: Optional[Dict[str, Any]],
) -> bool:
    """是否因"与基线完全一致"而抑制本次命中。

    先看类别（见 ``BASELINE_SUPPRESSIBLE_CATEGORIES`` 的说明），再做逐字节比较。
    """
    if category not in BASELINE_SUPPRESSIBLE_CATEGORIES:
        return False
    return same_as_baseline(status_code, body, baseline)


def needs_baseline(categories: Iterable[str]) -> bool:
    """给定将要执行的规则类别，是否需要先发一次"未注入"的基线请求。

    需要基线的情形有两种：① 注入式类别要做一致性抑制；② 存在 unauth 规则时，
    基线响应可以直接复用为"无凭证"变体的响应，省掉一次重复请求。
    """
    for category in categories:
        if category in BASELINE_SUPPRESSIBLE_CATEGORIES or category == 'unauth':
            return True
    return False


def build_evidence(
    *,
    method: str,
    url: str,
    headers: Dict[str, Any],
    params: Dict[str, Any],
    body: Any,
    status_code: Optional[int],
    response_body: str,
    response_headers: Optional[Dict[str, Any]] = None,
    elapsed_ms: Optional[float] = None,
    category: str = '',
    rule_id: Any = None,
    injection: Optional[Dict[str, Any]] = None,
    reason: str = '',
    baseline_matched: bool = False,
) -> Dict[str, Any]:
    """构造落进 ``Finding.raw`` 的证据包（方案 §5.7 第 3 条）。

    响应体只截前 4096 字符：证据要够定位，但不能把库和前端拖垮。
    """
    return {
        'request': {
            'method': method,
            'url': url,
            'headers': headers or {},
            'params': params or {},
            'body': body,
        },
        'response': {
            'status': status_code,
            'body': (response_body or '')[:4096],
            'headers': response_headers or {},
        },
        'rule_id': rule_id,
        'category': category,
        'injection': injection or {},
        'reason': reason,
        'baseline_matched': bool(baseline_matched),
        'elapsed_ms': round(elapsed_ms, 1) if elapsed_ms is not None else None,
    }


def summarize_variants(variants: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """按注入点统计变体数（写日志/摘要用，避免刷屏）。"""
    out: Dict[str, int] = {}
    for item in variants:
        point = (item.get('injection') or {}).get('point') or 'unknown'
        out[point] = out.get(point, 0) + 1
    return out
