# -*- coding: utf-8 -*-
"""压测任务快照：把「接口管理」里的接口归一成可生成 locustfile 的任务。

需求（2026-09-15）：**压测本身不添加接口**，选中项目后只能从该项目的接口列表里选。

因此本模块是**唯一的权威入口**：前端只提交 ``[{request_id, weight}]``，
method / path / 请求头 / 参数 / 请求体 / 断言 全部由服务端从
``api_testing.ApiRequest`` 重新读取并归一。前端即便伪造 ``method`` / ``path`` 也不生效
（有测试钉住这一点）。

**存引用、执行时现读（2026-10-08）**：场景库里只留 ``[{request_id, weight}]``
（:func:`store_form_config`），请求内容在**执行那一刻**由
:func:`rebuild_form_config` 现读 —— 即"压测永远跟着接口走"。接口改了/删了，
场景自动跟随，不存在"压测里那份定义已过期"；每次执行解析出的快照写进
``PerfTestRun.config``，保证单次执行仍可追溯。

三条归一规则，每条都对应一次实测发现：

1. **URL 拆解**：接口 URL 实测 168/168 都是绝对地址（``http://192.168.2.80:9091/...``）。
   原样交给 locust 时 ``requests`` 会优先使用绝对 URL，从而**忽略 ``--host``** ——
   执行时选的"目标环境"会静默失效，也永远压不到别的环境。故剥掉 scheme+host（含端口），
   只留路径，query 拆进 ``query`` 字段；host 交由执行环境决定。
2. **body 协议**：接口的 body 是 ``{"type": ..., "data": ...}``（不是裸 JSON），
   且 ``json`` 类型的 ``data`` 还是**字符串**，必须解析后才能当 ``json=`` 传给 locust。
3. **能力边界**：``extractors``（跨请求提取）、``form-data`` / ``binary`` 请求体、
   非 bearer/basic/apikey 的鉴权、``json_schema`` 断言 —— **保存时就明确拒绝**并给出
   具体原因（第 10 条铁律"有缺口的不做"，不留空壳、不静默降级）。
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlsplit

#: 支持的鉴权类型（Postman 风格 ``{"type", "config"}``，见 api_testing/importers/postman.py）
SUPPORTED_AUTH_TYPES = ('bearer', 'basic', 'apikey', 'api_key')

#: 支持的断言类型（与 InterfaceManagement 的断言编辑器一致）
SUPPORTED_ASSERTION_TYPES = (
    'status_code', 'response_time', 'contains', 'json_path', 'header', 'equals',
)

#: 权重上下限（与前端 el-input-number 一致）
WEIGHT_MIN, WEIGHT_MAX = 1, 100


# --------------------------------------------------------------------------- #
# 归一
# --------------------------------------------------------------------------- #

def split_url(url: str) -> Tuple[str, Dict[str, Any]]:
    """把接口 URL 拆成 ``(路径, query 字典)``。

    绝对地址只保留 path（host 由执行环境决定）；相对地址原样当路径。
    """
    raw = (url or '').strip()
    if not raw:
        return '/', {}

    if '://' in raw or raw.startswith('//'):
        parts = urlsplit(raw)
        return (parts.path or '/'), _query_dict(parts.query)

    if '?' in raw:
        path, _, query = raw.partition('?')
        return (path or '/'), _query_dict(query)
    return raw, {}


def _query_dict(query_string: str) -> Dict[str, Any]:
    return {k: v for k, v in parse_qsl(query_string or '', keep_blank_values=True)}


def normalize_pairs(value: Any) -> Dict[str, Any]:
    """把 headers / params 归一成 dict。

    实测两种结构并存：``dict``（167/168）与 ``[{"key","value","enabled"}]``（1/168）。
    """
    if isinstance(value, list):
        out: Dict[str, Any] = {}
        for item in value:
            if not isinstance(item, dict):
                continue
            if item.get('enabled') is False:
                continue
            key = item.get('key')
            if not key:
                continue
            out[str(key)] = _scalar(item.get('value'))
        return out

    if isinstance(value, dict):
        return {str(k): _scalar(v) for k, v in value.items()}
    return {}


def _scalar(value: Any) -> Any:
    if value is None:
        return ''
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def normalize_body(body: Any) -> Dict[str, Any]:
    """归一请求体为 ``{"kind", "data"}``；kind ∈ none|json|form|raw|unsupported。"""
    if not isinstance(body, dict):
        return {'kind': 'none', 'data': None}

    btype = str(body.get('type') or 'none').strip().lower()
    data = body.get('data')

    if btype in ('', 'none') or data in (None, '', {}, []):
        return {'kind': 'none', 'data': None}

    if btype == 'json':
        if isinstance(data, str):
            try:
                return {'kind': 'json', 'data': json.loads(data)}
            except (ValueError, TypeError):
                # data 声明是 json 但解析不了 —— 按原始文本发，不假装是 JSON
                return {'kind': 'raw', 'data': data}
        return {'kind': 'json', 'data': data}

    if btype == 'x-www-form-urlencoded':
        pairs = data if isinstance(data, str) else normalize_pairs(data)
        return {'kind': 'form', 'data': pairs}

    if btype == 'raw':
        raw_type = str(body.get('raw_type') or body.get('rawType') or '').lower()
        if raw_type == 'json' and isinstance(data, str):
            try:
                return {'kind': 'json', 'data': json.loads(data)}
            except (ValueError, TypeError):
                return {'kind': 'raw', 'data': data}
        return {'kind': 'raw',
                'data': data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)}

    return {'kind': 'unsupported', 'data': None, 'reason': f'请求体类型 {btype} 暂不支持'}


def normalize_auth(auth: Any) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """归一鉴权，返回 ``(dict|None, 问题列表)``。"""
    if not isinstance(auth, dict) or not auth:
        return None, []

    atype = str(auth.get('type') or '').strip().lower()
    if atype in ('', 'none', 'noauth'):
        return None, []

    cfg = auth.get('config')
    if not isinstance(cfg, dict):
        cfg = {}

    if atype == 'bearer':
        token = cfg.get('token') or cfg.get('key') or cfg.get('value')
        if token in (None, ''):
            return None, ['bearer 鉴权缺少 token']
        return {'type': 'bearer', 'token': str(token)}, []

    if atype == 'basic':
        return {'type': 'basic',
                'username': str(cfg.get('username') or ''),
                'password': str(cfg.get('password') or '')}, []

    if atype in ('apikey', 'api_key'):
        key = cfg.get('key')
        if key in (None, ''):
            return None, ['apikey 鉴权缺少 key']
        return {'type': 'apikey', 'key': str(key), 'value': _scalar(cfg.get('value')),
                'in': str(cfg.get('in') or 'header').strip().lower()}, []

    return None, [f'鉴权类型 {atype} 暂不支持（仅支持 bearer / basic / apikey）']


def normalize_assertions(items: Any) -> Tuple[List[Dict[str, Any]], List[str]]:
    """归一断言：只保留启用项，字段按 ``execute_assertions`` 的读取键透传。"""
    out: List[Dict[str, Any]] = []
    problems: List[str] = []

    for item in items or []:
        if not isinstance(item, dict) or item.get('enabled') is False:
            continue
        atype = str(item.get('type') or '').strip()
        if atype not in SUPPORTED_ASSERTION_TYPES:
            problems.append(f'断言类型 {atype} 暂不支持')
            continue
        kept: Dict[str, Any] = {'type': atype, 'name': item.get('name') or atype}
        if atype == 'json_path':
            kept['json_path'] = item.get('json_path') or ''
            kept['expected'] = item.get('expected')
        elif atype == 'header':
            kept['header_name'] = item.get('header_name') or ''
            kept['expected_value'] = item.get('expected_value')
        else:
            kept['expected'] = item.get('expected')
        out.append(kept)

    return out, problems


def build_task_snapshot(api_request, weight: Any = 1) -> Tuple[Dict[str, Any], List[str]]:
    """由接口记录构造一个压测任务快照，返回 ``(task, 问题列表)``。"""
    path, query = split_url(getattr(api_request, 'url', '') or '')
    query.update(normalize_pairs(getattr(api_request, 'params', None)))

    body = normalize_body(getattr(api_request, 'body', None))
    auth, auth_problems = normalize_auth(getattr(api_request, 'auth', None))
    assertions, assertion_problems = normalize_assertions(getattr(api_request, 'assertions', None))

    problems: List[str] = list(auth_problems) + list(assertion_problems)
    if body.get('kind') == 'unsupported':
        problems.append(body.get('reason') or '请求体类型暂不支持')

    extractors = getattr(api_request, 'extractors', None) or []
    if extractors:
        problems.append(
            '用了提取器（把响应字段传给后续接口）—— 压测的每个虚拟用户相互独立、'
            '任务按权重随机调度，没有"顺序流"语义，暂不支持')
    if getattr(api_request, 'pre_request_script', None) or getattr(api_request, 'post_request_script', None):
        problems.append('用了前置/后置脚本 —— 压测子进程不执行接口脚本，暂不支持')

    collection = getattr(api_request, 'collection', None)
    task = {
        'request_id': api_request.id,
        'name': getattr(api_request, 'name', '') or f"{getattr(api_request, 'method', 'GET')} {path}",
        'method': str(getattr(api_request, 'method', 'GET') or 'GET').upper(),
        'path': path,
        'query': query,
        'headers': normalize_pairs(getattr(api_request, 'headers', None)),
        'body': {'kind': body.get('kind'), 'data': body.get('data')},
        'auth': auth,
        'assertions': assertions,
        'weight': coerce_weight(weight),
        'source_url': getattr(api_request, 'url', '') or '',
        'collection_name': getattr(collection, 'name', '') if collection else '',
    }
    return task, problems


def coerce_weight(value: Any) -> int:
    try:
        weight = int(value)
    except (TypeError, ValueError):
        weight = 1
    return max(WEIGHT_MIN, min(WEIGHT_MAX, weight))


# --------------------------------------------------------------------------- #
# 场景表单配置：引用（存的） + 重建（执行时算的）
# --------------------------------------------------------------------------- #

def normalize_task_refs(items: Any) -> List[Dict[str, int]]:
    """把提交的 items 归一成 ``[{"request_id": int, "weight": int}]``。

    只做**结构**校验（空 / 缺 id / 重复），不碰数据库。
    """
    if not isinstance(items, list) or not items:
        raise ValueError('表单模式至少选择一个接口')

    refs: List[Dict[str, int]] = []
    seen: set = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('接口项格式不正确')
        raw_id = item.get('request_id')
        if not raw_id:
            raise ValueError('每个接口项都必须带 request_id —— 压测不能自建接口，'
                             '只能从所选项目的接口列表中选择')
        try:
            request_id = int(raw_id)
        except (TypeError, ValueError):
            raise ValueError(f'request_id 不是合法整数：{raw_id!r}')

        if request_id in seen:
            raise ValueError(f'接口 {request_id} 被重复选择，请合并权重')
        seen.add(request_id)
        refs.append({'request_id': request_id, 'weight': coerce_weight(item.get('weight', 1))})

    return refs


def store_form_config(project_id: int, items: Any) -> Dict[str, Any]:
    """**保存**场景时要落库的结构 —— 只存引用，不存快照。

    压测场景**永远跟着接口走**：库里只留 ``request_id + weight``，method / path /
    请求头 / 参数 / 请求体 / 鉴权 / 断言全部在**执行那一刻**由
    :func:`rebuild_form_config` 从接口库现读。

    这样接口在「接口管理」里被改了、删了、或加了新能力，压测场景自动跟随，不存在
    "压测里那份定义已经过期"的问题。

    代价是历史可追溯性不能靠场景本身 —— 因此**执行时会把解析出的快照写进
    ``PerfTestRun.config``**（见 ``views.PerfScenarioViewSet.execute``），
    每一次执行记录都能自证当时压的是哪个版本的接口。

    保存阶段依然把能力边界检查跑一遍（fail-fast），让用户当场看到"这个接口压不了"，
    而不是等到点执行才报错。
    """
    refs = normalize_task_refs(items)
    rebuild_form_config(project_id, refs)  # 只为 fail-fast 校验，返回值刻意不落库
    return {
        'tasks': refs,
        'source': 'api_testing.ApiRequest',
        'resolve_at': 'runtime',
    }


def rebuild_form_config(project_id: int, items: Any) -> Dict[str, Any]:
    """按 ``request_id`` 从接口库**现读**接口定义，重建出可执行的任务快照。

    执行前 / 预览时调用。场景里存的只有引用，真正的请求内容都在这里算出来。

    :raises ValueError: 参数不合法、接口不存在或不属于该项目、或接口用了暂不支持的能力。
        错误信息面向用户，必须可直接行动（指出是哪个接口、哪一项能力）。
    """
    from django.utils import timezone

    from apps.api_testing.models import ApiRequest

    refs = normalize_task_refs(items)
    request_ids = [ref['request_id'] for ref in refs]
    weights = {ref['request_id']: ref['weight'] for ref in refs}

    found = {
        req.id: req
        for req in ApiRequest.objects.filter(
            id__in=request_ids, collection__project_id=project_id,
        ).select_related('collection')
    }
    missing = [rid for rid in request_ids if rid not in found]
    if missing:
        raise ValueError('以下接口不存在或不属于该项目：%s' % '、'.join(str(m) for m in missing))

    tasks: List[Dict[str, Any]] = []
    problems: List[str] = []
    for request_id in request_ids:
        api_request = found[request_id]
        task, task_problems = build_task_snapshot(api_request, weights[request_id])
        tasks.append(task)
        problems.extend(f'接口《{api_request.name}》：{p}' for p in task_problems)

    if problems:
        raise ValueError('所选接口使用了压测暂不支持的能力 —— ' + '；'.join(problems))

    return {
        'tasks': tasks,
        'snapshot_at': timezone.now().isoformat(),
        'source': 'api_testing.ApiRequest',
    }
