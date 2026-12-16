"""业务模型提取与聚合（2026-11-23 功能用例业务深度优化 P0）。

设计原则：
1. **来源可溯**：每条实体/规则/状态机/页面边都必须带 source，无 source 一律丢弃——
   宁可漏，不可编（防 LLM 幻觉出根本不存在的业务规则）。
2. **两路输入**：需求文本走 LLM 提取（非结构化文本只能靠模型理解）；
   页面快照走纯代码聚合（page_graph 信息已在快照里，再调 LLM 纯属浪费 token）。
3. **失败不阻断**：任何提取失败只记 warning 并返回空模型，绝不影响首批已能正常产出的用例。

产物结构（run.artifacts['business_model']）：
{
  "entities":       [{"name", "fields", "source"}],
  "business_rules": [{"id", "description", "source"}],
  "state_machines": [{"entity", "states", "transitions", "illegal_transitions_hint", "source"}],
  "page_graph":     [{"from", "to", "trigger", "source"}],
  "pages":          [{"page_id", "title", "form_fields", "source"}],
  "system_profile": {"system_type", "domains", "page_entities", "scanned_at"},  # 2026-12-16 扫描画像
  "inferred_rules": [{"id", "description", "confidence", "based_on", "rule_kind", "executable"}],  # 2026-12-16 竞品推断
  "source_version": "<hash of inputs>",
}

2026-12-16 竞品推断设计（与抽取层分轨）：
- business_rules（BR-xxx）只收文档/快照明确写出的规则，铁律不变；
- inferred_rules（IN-xxx）是「同类系统通用惯例」的推断，每条必须带
  confidence（0-1）、based_on（依据的页面/实体）、rule_kind（page=页面级可自动执行 /
  state=状态级需人工）、executable（page|manual）；
- 推断层按 system_type 域开关控制（INFER_ENABLED_SYSTEM_TYPES），小众域不开；
- 推断类用例执行失败不直接建缺陷，报告单独分组「待人工甄别」。
"""
import copy
import hashlib
import json
import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# 竞品推断的域白名单：LLM 通识对大众品类可靠，垂直小众域推断质量差，默认关闭。
# 值匹配 SCAN_PROFILE_PROMPT 输出的 system_type 字段（包含匹配，忽略大小写）。
INFER_ENABLED_SYSTEM_TYPES = (
    '财务', 'erp', 'crm', 'oa', '供应链', '电商', '进销存', '人事', '项目管理',
    '后台管理', '管理系统',
)

EMPTY_MODEL = {
    'entities': [],
    'business_rules': [],
    'state_machines': [],
    'page_graph': [],
    'pages': [],
    'system_profile': {},
    'inferred_rules': [],
}

BUSINESS_MODEL_SYSTEM_PROMPT = """你是业务建模专家，负责从需求文档中抽取可用于测试设计的业务模型。
只输出 JSON，不要输出任何解释文字、不要使用 markdown 代码块。

输出格式（严格遵循）：
{
  "entities": [{"name": "实体名", "fields": ["字段1", "字段2"], "source": "来源章节或原文片段"}],
  "business_rules": [{"id": "BR-001", "description": "规则描述（含条件与结果）", "source": "来源章节或原文片段"}],
  "state_machines": [{"entity": "实体名", "states": ["草稿","待审"], "transitions": [{"from":"草稿","to":"待审","trigger":"提交","role":"申请人"}], "illegal_transitions_hint": ["草稿→通过"], "source": "来源章节或原文片段"}]
}

铁律：
1. 每一条实体、规则、状态机都必须带 source，source 必须是输入文本里真实存在的章节标题或原文片段（不超过 60 字）。
2. 只允许抽取输入文本里明确写出的内容，禁止推测、禁止补充常识、禁止编造。没有明确写出就不输出。
3. 规则 id 从 BR-001 开始连续编号。
4. 若输入中没有任何业务规则或状态机，输出 {"entities": [], "business_rules": [], "state_machines": []}。
"""


def _strip_json_fence(text: str) -> str:
    """模型偶尔会包 ```json 围栏，去掉后再解析。"""
    text = (text or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text)
        text = re.sub(r'\s*```$', '', text)
    return text.strip()


def _first_json_object(text: str) -> Dict:
    """从可能带前后噪音的文本里截出第一个完整 JSON 对象。"""
    text = _strip_json_fence(text)
    start = text.find('{')
    if start < 0:
        return {}
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return {}
    return {}


def validate_business_model(model: Dict) -> Dict:
    """丢弃无 source 的条目，并做基本结构归一。无 source = 不可信 = 丢弃。"""
    out = copy.deepcopy(EMPTY_MODEL)

    for e in model.get('entities') or []:
        if isinstance(e, dict) and str(e.get('source') or '').strip():
            out['entities'].append({
                'name': str(e.get('name') or '').strip(),
                'fields': [str(f) for f in (e.get('fields') or []) if str(f).strip()],
                'source': str(e['source']).strip()[:200],
            })

    for r in model.get('business_rules') or []:
        if isinstance(r, dict) and str(r.get('source') or '').strip() and str(r.get('description') or '').strip():
            out['business_rules'].append({
                'id': str(r.get('id') or f"BR-{len(out['business_rules']) + 1:03d}").strip(),
                'description': str(r['description']).strip()[:500],
                'source': str(r['source']).strip()[:200],
            })

    for sm in model.get('state_machines') or []:
        if not isinstance(sm, dict) or not str(sm.get('source') or '').strip():
            continue
        if not sm.get('states'):
            continue
        out['state_machines'].append({
            'entity': str(sm.get('entity') or '').strip(),
            'states': [str(s) for s in sm['states'] if str(s).strip()],
            'transitions': [
                {
                    'from': str(t.get('from') or '').strip(),
                    'to': str(t.get('to') or '').strip(),
                    'trigger': str(t.get('trigger') or '').strip(),
                    'role': str(t.get('role') or '').strip(),
                }
                for t in (sm.get('transitions') or []) if isinstance(t, dict)
            ],
            'illegal_transitions_hint': [str(x) for x in (sm.get('illegal_transitions_hint') or []) if str(x).strip()],
            'source': str(sm['source']).strip()[:200],
        })

    for edge in model.get('page_graph') or []:
        if isinstance(edge, dict) and str(edge.get('source') or '').strip():
            out['page_graph'].append({
                'from': str(edge.get('from') or '').strip(),
                'to': str(edge.get('to') or '').strip(),
                'trigger': str(edge.get('trigger') or '').strip(),
                'source': str(edge['source']).strip()[:200],
            })

    for page in model.get('pages') or []:
        if isinstance(page, dict) and str(page.get('source') or '').strip():
            out['pages'].append({
                'page_id': str(page.get('page_id') or '').strip(),
                'title': str(page.get('title') or '').strip(),
                'form_fields': [str(f) for f in (page.get('form_fields') or []) if str(f).strip()],
                'source': str(page['source']).strip()[:200],
            })

    return out


async def extract_business_model_from_text(text: str, model_config, source_label: str = '需求文档') -> Dict:
    """用 writer 模型从需求文本提取业务模型（实体/规则/状态机）。

    失败（网关 403/429、超时、解析失败）时返回空模型，仅记 warning。
    """
    if not text or not str(text).strip():
        return copy.deepcopy(EMPTY_MODEL)

    try:
        from .models import AIModelService

        messages = [
            {'role': 'system', 'content': BUSINESS_MODEL_SYSTEM_PROMPT},
            {'role': 'user', 'content': f"【来源标注】{source_label}\n【输入文本】\n{text[:30000]}"},
        ]
        resp = await AIModelService.call_openai_compatible_api(model_config, messages, max_tokens=4096)
        content = ''
        choices = resp.get('choices') or []
        if choices:
            content = (choices[0].get('message') or {}).get('content') or ''
        parsed = _first_json_object(content)
        model = validate_business_model(parsed)
        logger.info(
            '业务模型提取完成：entities=%d rules=%d state_machines=%d',
            len(model['entities']), len(model['business_rules']), len(model['state_machines']),
        )
        return model
    except Exception as exc:
        logger.warning('业务模型提取失败（跳过，不影响首批用例）: %s', exc)
        return copy.deepcopy(EMPTY_MODEL)


def build_business_model_from_snapshots(page_snapshots: List[Dict]) -> Dict:
    """从页面快照纯代码聚合 page_graph + 页面表单摘要（零 LLM 调用）。

    快照的来源分两类：
    - manual 策略：outbound_links 来自点击前后 URL 变化（site_explorer._interact_page）
    - AI 策略：可能没有 outbound_links，此时只产出 pages（不含 page_graph），不阻断
    """
    out = copy.deepcopy(EMPTY_MODEL)
    if not page_snapshots:
        return out

    seen_edges = set()
    for snap in page_snapshots:
        if not isinstance(snap, dict):
            continue
        url = snap.get('url') or ''
        page_id = snap.get('page_id') or url
        source = f'页面快照 {page_id}'

        form_fields = []
        for f in (snap.get('form_fields') or []):
            if isinstance(f, dict):
                label = f.get('placeholder') or f.get('name') or f.get('text') or f.get('id')
                if label:
                    form_fields.append(str(label).strip()[:60])
        # dialogs 里的字段也并入（新增/编辑弹窗往往才是业务录入点）
        for d in (snap.get('dialogs') or []):
            if not isinstance(d, dict):
                continue
            for f in (d.get('elements') or []):
                if isinstance(f, dict):
                    label = f.get('placeholder') or f.get('name') or f.get('text') or f.get('id')
                    if label:
                        form_fields.append(str(label).strip()[:60])

        out['pages'].append({
            'page_id': str(page_id)[:200],
            'title': str(snap.get('title') or '')[:100],
            'form_fields': list(dict.fromkeys(form_fields))[:30],
            'source': source,
        })

        for edge in (snap.get('outbound_links') or []):
            if not isinstance(edge, dict) or not edge.get('to'):
                continue
            key = (edge.get('from') or page_id, edge['to'], edge.get('trigger') or '')
            if key in seen_edges:
                continue
            seen_edges.add(key)
            out['page_graph'].append({
                'from': str(key[0])[:200],
                'to': str(key[1])[:200],
                'trigger': str(key[2])[:200],
                'source': source,
            })

    logger.info(
        '页面图聚合完成：pages=%d edges=%d',
        len(out['pages']), len(out['page_graph']),
    )
    return out


def build_snapshot_business_material(page_snapshots: List[Dict]) -> str:
    """把页面快照里的业务语义拼成文本，供 LLM 提取实体/规则/状态机。

    2026-11-23 修复（Bug3）：Stage 1.5 提取业务模型时快照尚未产生
    （浏览器探索在 Stage 3），纯 text 模式有需求文档没关系，但
    ai_recognition 模式（财务系统）只有登录页内容，提取出的全是登录校验
    规则。快照里的 title / 按钮文本 / 导航链接才是真实业务素材
    （如「登记实收」「去催收」「项目资金台账」），必须在 Stage 3
    快照出来后补一次提取。

    只保留有业务语义的字段，丢掉 locator/index 等噪音，控制 token。
    """
    if not page_snapshots:
        return ''

    chunks = []
    for snap in page_snapshots:
        if not isinstance(snap, dict):
            continue
        title = str(snap.get('title') or '').strip()
        page_id = str(snap.get('page_id') or snap.get('url') or '').strip()

        header = f"【页面】{title or page_id}  <{page_id}>"
        lines = [header]

        # 按钮/链接文本（业务动作的主要来源），去重保序
        actions = []
        seen = set()
        for el in (snap.get('elements') or []):
            if not isinstance(el, dict):
                continue
            text = str(el.get('text') or '').strip()
            if not text or text in seen:
                continue
            seen.add(text)
            if el.get('tag') == 'link':
                href = str(el.get('href') or '').strip()
                actions.append(f"导航[{text}]({href})" if href else f"导航[{text}]")
            else:
                actions.append(f"操作[{text}]")
        if actions:
            lines.append('可交互元素：' + '、'.join(actions[:40]))

        # 表单字段（业务录入点）
        fields = []
        for f in (snap.get('form_fields') or []):
            if isinstance(f, dict):
                label = (f.get('placeholder') or f.get('name') or f.get('text')
                         or f.get('id') or '')
                if label:
                    fields.append(str(label).strip()[:60])
        if fields:
            lines.append('表单字段：' + '、'.join(list(dict.fromkeys(fields))[:20]))

        # 空壳快照（无标题、无 URL、无元素、无表单）不进素材——
        # 否则 prompt 里全是「【页面】  <>」噪音，还骗过非空判断触发无谓 LLM 调用
        if len(lines) == 1 and not title and not page_id:
            continue
        chunks.append('\n'.join(lines))

    return '\n\n'.join(chunks)[:20000]


async def extract_business_model_from_snapshots(page_snapshots, model_config, source_label='页面快照') -> Dict:
    """从快照业务语义补提取实体/规则/状态机（LLM 调用），失败返回空模型。

    Stage 3.2 之后调用：此时快照已产生，ai_recognition 模式才有真实业务素材。
    """
    material = build_snapshot_business_material(page_snapshots)
    if not material:
        return copy.deepcopy(EMPTY_MODEL)

    # 复用需求提取的 prompt / 解析 / 校验，仅换输入与来源标注
    return await extract_business_model_from_text(
        material, model_config, source_label,
    )


def merge_business_models(*models: Dict) -> Dict:
    """合并多来源业务模型，按 source 去重并计算 source_version。

    列表键按条目签名去重；dict 键（system_profile）取第一个非空值。
    """
    merged = copy.deepcopy(EMPTY_MODEL)
    # seen 必须跨模型共享——否则两路产物里的同一条规则会重复落库
    seen_by_key = {key: set() for key in EMPTY_MODEL}
    for model in models:
        if not model:
            continue
        for key in EMPTY_MODEL:
            item = model.get(key)
            if key == 'system_profile':
                # dict 键：取第一个非空画像（扫描来源只有一个）
                if item and not merged[key]:
                    merged[key] = copy.deepcopy(item)
                continue
            seen = seen_by_key[key]
            for entry in (item or []):
                sig = json.dumps(entry, ensure_ascii=False, sort_keys=True)
                if sig in seen:
                    continue
                seen.add(sig)
                merged[key].append(entry)

    merged['source_version'] = hashlib.sha256(
        json.dumps(merged, ensure_ascii=False, sort_keys=True).encode('utf-8')
    ).hexdigest()[:16]
    return merged


def format_business_model_for_prompt(model: Dict, max_chars: int = 12000) -> str:
    """把业务模型压成紧凑文本，供第二批用例生成 prompt 注入。

    优先保留规则/状态机（业务深度的核心），推断规则次之（writer 有专门的处理
    约定），page_graph 次之，pages 字段最后——保证 token 预算内先装最有价值的内容。
    """
    if not model:
        return ''

    ordered = {
        'system_profile': model.get('system_profile') or {},
        'business_rules': model.get('business_rules') or [],
        'inferred_rules': model.get('inferred_rules') or [],
        'state_machines': model.get('state_machines') or [],
        'page_graph': model.get('page_graph') or [],
        'entities': model.get('entities') or [],
        'pages': model.get('pages') or [],
    }
    text = json.dumps(ordered, ensure_ascii=False, indent=1)
    if len(text) > max_chars:
        text = text[:max_chars] + '\n...[业务模型过长已截断，优先保留规则与状态机]'
    return text


# ──────────────────────────────────────────────
# 2026-12-16 竞品推断层：扫描画像 + 同类系统惯例规则
# ──────────────────────────────────────────────

SCAN_PROFILE_PROMPT = """你是业务系统分析师。下面是从一个后台管理系统浏览器探索采集到的
页面清单（页面标题、可交互元素、表单字段）。请识别这是一个什么类型的业务系统，
并把每个页面映射到领域实体与 CRUD 入口。
只输出 JSON，不要输出任何解释文字、不要使用 markdown 代码块。

输出格式（严格遵循）：
{
  "system_type": "系统类型（如：财务管理系统/ERP/CRM/OA/供应链/电商，无法判断时填『后台管理系统』）",
  "confidence": 0.85,
  "domains": ["子域1（如：合同管理）", "子域2（如：应收应付）"],
  "page_entities": [
    {"page_id": "页面标识（原样照抄输入）", "entity": "该页面管理的领域实体（如：合同）",
     "crud_entries": ["新增", "编辑", "删除", "查询"]}
  ]
}

铁律：
1. system_type 必须从页面标题/按钮/字段名推断，并在心里有依据——confidence 低于 0.5 时填『后台管理系统』。
2. page_entities 的 page_id 必须原样照抄输入里的页面标识，禁止编造。
3. crud_entries 只允许取：新增/编辑/删除/查询/查看/导入/导出/审批 之一或其同义词规整后的写法。
4. 判断不了就输出 {"system_type": "后台管理系统", "confidence": 0.3, "domains": [], "page_entities": []}。
"""

INFERRED_RULES_PROMPT = """你是资深业务测试专家，精通市面上主流业务系统（财务/ERP/CRM/OA/供应链/电商）
的通用业务逻辑与惯例设计。下面给出一个系统的画像（类型/子域/页面实体映射）和页面素材。
请基于**同类系统的通用惯例**推断该系统大概率存在的业务规则，供测试设计参考。
只输出 JSON，不要输出任何解释文字、不要使用 markdown 代码块。

输出格式（严格遵循）：
{
  "inferred_rules": [
    {"id": "IN-001",
     "description": "规则描述，含条件与结果（如：已审批状态的合同不可编辑或删除，需先驳回/作废）",
     "confidence": 0.8,
     "based_on": "依据的页面或实体（如：合同管理 合同实体）",
     "rule_kind": "page",
     "executable": "page"}
  ]
}

铁律：
1. 只输出同类系统**高度通用**的惯例规则（几乎所有同类系统都这么设计），不要脑补行业特有的罕见规则。
2. rule_kind 只允许两种：
   - "page"：页面级规则，不需要特定数据状态即可验证（必填校验、格式校验、删除二次确认弹窗、
     列表默认排序、分页存在性）——executable 必须是 "page"；
   - "state"：状态级规则，需要先把数据置于特定状态才能验证（状态机流转约束、
     有下游依赖禁止删除、审批后不可修改）——executable 必须是 "manual"。
3. confidence 0-1：同类系统几乎必然有的（如必填校验、删除确认）≥0.8；
   大多数有的（如状态约束）0.6-0.8；仅部分有的 <0.6（这类请少输出或不输出）。
4. id 从 IN-001 连续编号；based_on 必须引用输入里真实出现的页面/实体名。
5. 没有足够把握时输出 {"inferred_rules": []}——宁可少，不可滥。"""


def _infer_enabled(system_type: str) -> bool:
    """按域白名单判断是否启用竞品推断。"""
    st = str(system_type or '').lower()
    return any(key in st for key in INFER_ENABLED_SYSTEM_TYPES)


def validate_inferred_rules(rules: Any) -> List[Dict]:
    """推断规则条目校验：无 based_on / confidence 越界 / kind 非法的一律丢弃。"""
    out = []
    for r in rules or []:
        if not isinstance(r, dict):
            continue
        desc = str(r.get('description') or '').strip()
        based_on = str(r.get('based_on') or '').strip()
        try:
            conf = float(r.get('confidence'))
        except (TypeError, ValueError):
            continue
        kind = str(r.get('rule_kind') or '').strip().lower()
        if kind not in ('page', 'state'):
            continue
        if not desc or not based_on or not (0.0 <= conf <= 1.0):
            continue
        out.append({
            'id': str(r.get('id') or f"IN-{len(out) + 1:03d}").strip(),
            'description': desc[:500],
            'confidence': round(conf, 2),
            'based_on': based_on[:100],
            'rule_kind': kind,
            'executable': 'page' if kind == 'page' else 'manual',
        })
    return out


async def infer_system_profile(page_snapshots: List[Dict], model_config) -> Dict:
    """从页面扫描快照推断系统画像（system_type/子域/实体映射）。

    画像单独返回（不塞进业务模型列表键）；失败返回空 dict。
    """
    from datetime import datetime

    material = build_snapshot_business_material(page_snapshots)
    if not material:
        return {}
    try:
        from .models import AIModelService

        messages = [
            {'role': 'system', 'content': SCAN_PROFILE_PROMPT},
            {'role': 'user', 'content': f"【页面清单与素材】\n{material[:20000]}"},
        ]
        resp = await AIModelService.call_openai_compatible_api(model_config, messages, max_tokens=4096)
        content = ''
        choices = resp.get('choices') or []
        if choices:
            content = (choices[0].get('message') or {}).get('content') or ''
        parsed = _first_json_object(content)
        profile = {
            'system_type': str(parsed.get('system_type') or '').strip()[:50],
            'confidence': parsed.get('confidence'),
            'domains': [str(d).strip()[:50] for d in (parsed.get('domains') or []) if str(d).strip()][:20],
            'page_entities': [],
            'scanned_at': datetime.now().isoformat(timespec='seconds'),
        }
        for pe in (parsed.get('page_entities') or []):
            if not isinstance(pe, dict):
                continue
            page_id = str(pe.get('page_id') or '').strip()
            if not page_id:
                continue
            entries = [str(e).strip()[:20] for e in (pe.get('crud_entries') or []) if str(e).strip()]
            profile['page_entities'].append({
                'page_id': page_id[:200],
                'entity': str(pe.get('entity') or '').strip()[:60],
                'crud_entries': entries[:8],
            })
        profile['infer_enabled'] = _infer_enabled(profile['system_type'])
        logger.info(
            '系统画像推断完成：type=%s conf=%s pages=%d infer_enabled=%s',
            profile['system_type'], profile['confidence'],
            len(profile['page_entities']), profile['infer_enabled'],
        )
        return profile
    except Exception as exc:
        logger.warning('系统画像推断失败（跳过，不影响主流程）: %s', exc)
        return {}


async def infer_business_rules_from_profile(profile: Dict, page_snapshots: List[Dict],
                                            model_config) -> List[Dict]:
    """基于画像 + 页面素材推断同类系统惯例规则（IN-xxx）。

    域白名单未命中（infer_enabled=False）时直接返回空列表，不调 LLM。
    """
    if not profile or not profile.get('infer_enabled'):
        logger.info('竞品推断未启用（画像缺失或域不在白名单），跳过')
        return []
    material = build_snapshot_business_material(page_snapshots)
    if not material:
        return []
    try:
        from .models import AIModelService

        payload = json.dumps({
            '画像': {k: v for k, v in profile.items() if k != 'page_entities'},
            '页面实体映射': profile.get('page_entities') or [],
            '页面素材': material[:15000],
        }, ensure_ascii=False)
        messages = [
            {'role': 'system', 'content': INFERRED_RULES_PROMPT},
            {'role': 'user', 'content': payload},
        ]
        resp = await AIModelService.call_openai_compatible_api(model_config, messages, max_tokens=4096)
        content = ''
        choices = resp.get('choices') or []
        if choices:
            content = (choices[0].get('message') or {}).get('content') or ''
        parsed = _first_json_object(content)
        rules = validate_inferred_rules(parsed.get('inferred_rules'))
        logger.info('竞品规则推断完成：inferred=%d', len(rules))
        return rules
    except Exception as exc:
        logger.warning('竞品规则推断失败（跳过，不影响主流程）: %s', exc)
        return []
