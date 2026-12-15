# -*- coding: utf-8 -*-
"""元素匹配器（方案 v3 Stage B 主路径，从零新写）。

红线（P1-6）：宁缺勿错——绑错元素（执行"成功"但点错目标）比不绑更危险。
- 强制 page 上下文：有 page_hint 时限定 Element.page
- 置信度分级：label 精确包含 > 多关键词重叠 > 弱模糊
- 低于阈值返回 None，调用方标 [需人工绑定]
"""
import re

from apps.ui_automation.models import Element

# 中文动作关键词 → TestCaseStep.action_type（枚举已核对兼容 ui_automation/models.py:583）
ACTION_KEYWORDS = [
    ('点击', 'click'), ('单击', 'click'), ('按下', 'click'), ('选择', 'click'),
    ('输入', 'fill'), ('填写', 'fill'), ('填入', 'fill'), ('录入', 'fill'),
    ('获取文本', 'getText'), ('读取文本', 'getText'), ('读取', 'getText'),
    ('悬停', 'hover'), ('滚动', 'scroll'), ('截图', 'screenshot'),
    ('等待', 'waitFor'),
    ('断言', 'assert'), ('校验', 'assert'), ('验证', 'assert'), ('检查', 'assert'),
]

# 需要目标元素的 action（无元素时这些动作不可执行）
ELEMENT_REQUIRED_ACTIONS = {'click', 'fill', 'getText', 'hover'}

# 停用词：从步骤文本提取关键词时排除
_STOPWORDS = {
    '页面', '按钮', '输入框', '文本框', '下拉', '下拉框', '复选框', '单选框',
    '点击', '单击', '输入', '填写', '填入', '录入', '获取', '读取', '悬停',
    '滚动', '截图', '等待', '断言', '校验', '验证', '检查', '然后', '并且',
    '成功', '显示', '出现', '进入', '打开', '跳转', '切换', '确认', '取消',
    'the', 'a', 'an', 'and', 'or', 'to', 'in', 'on', 'click', 'input',
    'enter', 'type', 'select', 'button', 'page',
}

# 置信度阈值：低于此值视为弱匹配，宁可不绑
CONFIDENCE_THRESHOLD = 0.34

# 地址栏导航类步骤识别：对象是浏览器地址栏而非页面元素，
# 执行时由脚本直接 goto，不进人工绑定清单、不做元素匹配。
_ADDRESS_BAR_RE = re.compile(r'(地址栏|地址输入框|URL栏)')
_URL_IN_TEXT_RE = re.compile(r'(https?://[^\s，。；」"\'）)]+|(?:^|[\s：:，])/[A-Za-z0-9_\-/]+)')


def is_direct_nav_step(step_text):
    """步骤文本是否为地址栏导航类（「在地址栏输入 /finance/dashboard」等）。

    判定：文本提及地址栏，或本身含 URL/绝对路径（生成 AI 常省略「地址栏」字样）。
    返回 (bool, url_or_None)——url 为提取到的目标地址（可能为 None，执行时取 input_value）。
    """
    text = (step_text or '').strip()
    if not text:
        return False, None
    if _ADDRESS_BAR_RE.search(text):
        m = _URL_IN_TEXT_RE.search(text)
        return True, (m.group(1).strip().strip('：:，') if m else None)
    # 未提地址栏但含明确 URL → 视为导航（如「访问 https://host/index」）
    m = re.search(r'https?://[^\s，。；」"\'）)]+', text)
    if m and ('访问' in text or '打开' in text or '跳转' in text or '输入' in text):
        return True, m.group(0)
    return False, None


# 菜单/导航链接类元素的定位特征：这类元素（侧边菜单项、顶部导航链接）
# 存在于多个页面，其 page 记录的是"点击后去向"而非"所在页面"——
# 不能作为页面状态机的导航依据（R20 实测：对它插导航会破坏
# "从起点页点击菜单"的用例语义，点击在目标页上反而找不到菜单项）。
_MENU_LOCATOR_RE = re.compile(
    r'el-menu-item|el-sub-menu|el-submenu|submenu|link_text|^a[:.\[]|^a$', re.I)


def is_menu_like_element(element):
    """元素是否为菜单/导航链接类（不该作为自动导航的依据）。

    判定依据：定位器特征（el-menu-item / link_text / a 标签选择器）。
    locator_strategy 是外键（LocatorStrategy 实例）或字符串，两种形态都兼容。
    """
    if element is None:
        return False
    strategy = getattr(element, 'locator_strategy', '')
    if hasattr(strategy, 'name'):
        strategy = strategy.name
    strategy = (strategy or '').lower()
    value = (getattr(element, 'locator_value', '') or '').strip()
    if strategy in ('link_text', 'link', 'linktext'):
        return True
    return bool(_MENU_LOCATOR_RE.search(value))


def _extract_keywords(text, stopwords=None):
    """从文本提取关键词：中文按 2-gram，英文/数字按词；stopwords 缺省为 UI 侧停用词表。"""
    if stopwords is None:
        stopwords = _STOPWORDS
    if not text:
        return set()
    words = set()
    # 英文/数字词
    for w in re.findall(r'[A-Za-z0-9_]{2,}', text):
        lw = w.lower()
        if lw not in stopwords:
            words.add(lw)
    # 中文 2-gram
    cn = re.findall(r'[\u4e00-\u9fa5]+', text)
    for seg in cn:
        seg = seg.strip()
        if len(seg) == 1:
            if seg not in stopwords:
                words.add(seg)
        else:
            for i in range(len(seg) - 1):
                gram = seg[i:i + 2]
                if gram not in stopwords:
                    words.add(gram)
    return words


def parse_action(step_text):
    """步骤文本 → (action_type, 是否需要元素)。未命中关键词默认 wait。"""
    text = (step_text or '').strip()
    for kw, action in ACTION_KEYWORDS:
        if kw in text:
            return action, action in ELEMENT_REQUIRED_ACTIONS
    return 'wait', False


def match_element_by_description(project, step_text, page_hint=None):
    """步骤文本 → 项目已有 Element 的保守匹配器。

    Args:
        project: projects.Project
        step_text: 核心用例单步文本（如「点击登录按钮」）
        page_hint: 可选页面路径（如 '/login'）。提供时限定 Element.page 前缀匹配。

    Returns:
        (Element | None, confidence float)
        None 表示无足够置信的匹配——调用方必须标 [需人工绑定]，禁止静默当可执行。
    """
    step_kw = _extract_keywords(step_text)
    if not step_kw:
        return None, 0.0

    # 引号内精确名（WP6 生成时绑定增强）：AI 步骤常用「点击"登录按钮"」写法，
    # 引号内的名字是对目标元素的明确指称——与元素 label 或核心词完全相等时
    # 视为确定匹配（confidence=1.0），优先级高于词重叠打分
    quoted_names = set()
    for m in re.finditer(r'[“"]([^”"]{1,40})[”"]', step_text or ''):
        q = m.group(1).strip()
        if q:
            quoted_names.add(q)

    def _best_in(qs, score_factor=1.0):
        best, best_score = None, 0.0
        for el in qs.iterator():
            # Element.name 形如 "label@page_url"（_ensure_element 命名约定），也可解析
            name_label = el.name.split('@')[0] if el.name else ''
            core = re.sub(
                r'(输入框|文本框|下拉框|复选框|单选框|按钮|链接|图标|标签|字段|页面|弹窗|对话框)+$',
                '', name_label or '').strip()
            # 引号名精确命中：直接满分
            if name_label and (name_label in quoted_names
                               or (len(core) >= 2 and core in quoted_names)):
                if score_factor > best_score:
                    best, best_score = el, score_factor
                continue
            candidate_text = f'{name_label} {el.description or ""}'
            el_kw = _extract_keywords(candidate_text)
            if not el_kw:
                continue
            overlap = step_kw & el_kw
            if not overlap:
                continue
            # 置信度：重叠词数 / 步骤关键词数（元素关键词作分母会惩罚描述丰富的元素）
            score = len(overlap) / len(step_kw)
            # label 精确出现在步骤文本中 → 强信号加分
            if name_label and len(name_label) >= 2 and name_label in (step_text or ''):
                score = min(1.0, score + 0.3)
            elif len(core) >= 2 and core in (step_text or ''):
                # 核心词包含：元素名去掉类型后缀后的核心词出现在步骤文本
                # （如元素「用户名输入框」核心词「用户名」∈ 步骤「输入正确的用户名」）
                score = min(1.0, score + 0.3)
            score *= score_factor
            if score > best_score:
                best, best_score = el, score
        return best, best_score

    # 第一轮：页面内精确匹配
    qs = Element.objects.filter(project=project)
    if page_hint:
        # page_hint 是路径；Element.page 存的也是路径（可为空串）
        qs = qs.filter(page__istartswith=page_hint)
    best, best_score = _best_in(qs)

    # 第二轮兜底：页面内零命中（或全部低于阈值）时放开页面限制跨页复用。
    # 场景：分页/表格等 Element Plus 通用组件在 A 页登记过、目标页从未登记。
    # 打 0.6 折并仍须过 CONFIDENCE_THRESHOLD——同项目同语义才放行，守住「宁缺勿错」。
    if best_score < CONFIDENCE_THRESHOLD:
        all_qs = Element.objects.filter(project=project)
        if page_hint:
            all_qs = all_qs.exclude(page__istartswith=page_hint)
        cross_best, cross_score = _best_in(all_qs, score_factor=0.6)
        if cross_score > best_score:
            best, best_score = cross_best, cross_score

    if best_score < CONFIDENCE_THRESHOLD:
        return None, best_score
    return best, round(best_score, 3)


# ---------------------------------------------------------------------------
# 接口请求匹配器（方案 v3 B3 Stage C；与 UI 匹配器同哲学：宁缺勿错）
# ---------------------------------------------------------------------------

# API 侧停用词：在 UI 侧基础上补充接口领域高频通用词
_API_STOPWORDS = _STOPWORDS | {
    '接口', '请求', '返回', '响应', '调用', '发送', '数据', '参数', '结果',
    '新增', '删除', '修改', '查询', '用户', '信息', '管理', '成功', '失败',
    'get', 'post', 'put', 'delete', 'patch', 'head', 'options',
    'http', 'https', 'api', 'com', 'cn', 'www', 'json',
}

# 置信度阈值：低于此值视为弱匹配，宁可不匹配（与 UI 侧 CONFIDENCE_THRESHOLD 同值）
API_CONFIDENCE_THRESHOLD = 0.34

# 单条核心用例最多匹配的请求数
API_MATCH_LIMIT = 3


def match_api_requests_by_description(project, case_text, limit=API_MATCH_LIMIT):
    """核心用例文本 → 项目 HTTP ApiRequest 资产池的保守匹配器。

    Args:
        project: projects.Project
        case_text: 核心用例「标题 + 步骤 + 预期」拼接文本
        limit: 单用例最多返回的请求数（按得分降序）

    Returns:
        list[(ApiRequest, confidence)]，按得分降序；空列表 = 无足够置信匹配，
        调用方必须标 unmatched，禁止凭空造 URL/method。

    红线（v3 风险表）：
    - 只匹配 request_type='HTTP'（WEBSOCKET 引擎套件执行支持度未验证，保守排除）
    - 只读：不修改任何 ApiRequest 资产
    """
    case_kw = _extract_keywords(case_text, _API_STOPWORDS)
    if not case_kw:
        return []

    from apps.api_testing.models import ApiRequest

    scored = []
    for req in (ApiRequest.objects
                .filter(collection__project=project, request_type='HTTP')
                .order_by('order', 'created_at').iterator()):
        candidate_text = f'{req.name or ""} {req.description or ""} {req.url or ""}'
        req_kw = _extract_keywords(candidate_text, _API_STOPWORDS)
        if not req_kw:
            continue
        overlap = case_kw & req_kw
        if not overlap:
            continue
        # 得分：重叠词数 / 用例关键词数（对齐 UI 匹配器口径）；名称精确命中加分
        score = len(overlap) / len(case_kw)
        req_name = (req.name or '').strip()
        if len(req_name) >= 2 and req_name in (case_text or ''):
            score = min(1.0, score + 0.3)
        scored.append((score, req.id, req))

    scored.sort(key=lambda t: (-t[0], t[1]))
    results = []
    for score, _rid, req in scored:
        if score < API_CONFIDENCE_THRESHOLD:
            break
        results.append((req, round(score, 3)))
        if len(results) >= limit:
            break
    return results
