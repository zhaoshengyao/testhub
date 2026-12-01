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


def _extract_keywords(text):
    """从步骤文本提取关键词：中文按 2-gram，英文/数字按词。"""
    if not text:
        return set()
    words = set()
    # 英文/数字词
    for w in re.findall(r'[A-Za-z0-9_]{2,}', text):
        lw = w.lower()
        if lw not in _STOPWORDS:
            words.add(lw)
    # 中文 2-gram
    cn = re.findall(r'[\u4e00-\u9fa5]+', text)
    for seg in cn:
        seg = seg.strip()
        if len(seg) == 1:
            if seg not in _STOPWORDS:
                words.add(seg)
        else:
            for i in range(len(seg) - 1):
                gram = seg[i:i + 2]
                if gram not in _STOPWORDS:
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

    qs = Element.objects.filter(project=project)
    if page_hint:
        # page_hint 是路径；Element.page 存的也是路径（可为空串）
        qs = qs.filter(page__istartswith=page_hint)

    best, best_score = None, 0.0
    for el in qs.iterator():
        # Element.name 形如 "label@page_url"（_ensure_element 命名约定），也可解析
        name_label = el.name.split('@')[0] if el.name else ''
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
        if score > best_score:
            best, best_score = el, score

    if best_score < CONFIDENCE_THRESHOLD:
        return None, best_score
    return best, round(best_score, 3)
