"""
动态自愈定位（Playwright / Selenium 通用）

当候选定位链全部 0 匹配（页面改版 / 元素消失 / 重排）导致点击或输入失败时，
把「当前页可见可交互元素」喂给 LLM，让它按语义描述重新挑一个真实存在的
元素并返回新的定位器。

设计约束（来自增强方案 §3.2）：
- 只改定位，不改断言逻辑：自愈成功仅替换「怎么找元素」，验证步骤原样执行。
- 节流：每用例自愈次数上限（默认 3），超限仍抛原始错误，不掩盖真 bug。
- 快照元素硬上限 60（与 site_explorer._MAX_AI_SNAPSHOTS 对齐），控 token 成本。
- LLM 输出必须是给定元素列表中的某个元素（禁止编造选择器）。

注意：本模块使用**同步** httpx 调用 LLM。执行引擎（selenium_engine /
test_executor）均为同步上下文，直接 await async 接口可能与已有 event loop
冲突；自愈是失败兜底，同步阻塞数百毫秒~数秒是可接受的。
"""

import json
import logging
import re
import time
from typing import Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger('django')

_SELF_HEAL_MAX_ELEMENTS = 60
_SELF_HEAL_LLM_TIMEOUT = 120.0
_INTERACTIVE_SELECTOR = (
    'button, a, input, select, textarea, '
    '[role="button"], [role="menuitem"], [role="option"], '
    '[onclick], [tabindex]'
)


# ---------------------------------------------------------------------------
# 页面快照
# ---------------------------------------------------------------------------
def _is_playwright(obj) -> bool:
    """粗略判断对象是否 Playwright 的 Page/Locator（duck typing，避免硬依赖）。"""
    return hasattr(obj, 'query_selector_all') and hasattr(obj, 'evaluate')


def _snapshot_playwright(page) -> List[Dict]:
    elements: List[Dict] = []
    try:
        els = page.query_selector_all(_INTERACTIVE_SELECTOR)
    except Exception as e:
        logger.warning(f"⚠️ 自愈快照(Playwright)失败: {e}")
        return elements
    for el in els:
        if len(elements) >= _SELF_HEAL_MAX_ELEMENTS:
            break
        try:
            if not el.is_visible():
                continue
        except Exception:
            pass
        info = _extract_playwright_info(el, len(elements) + 1)
        if info:
            elements.append(info)
    return elements


def _extract_playwright_info(el, num: int) -> Optional[Dict]:
    try:
        tag = (el.evaluate('el => el.tagName') or '').lower()
        text = (el.inner_text() or '').strip()[:40]
        eid = el.get_attribute('id') or ''
        name = el.get_attribute('name') or ''
        ph = el.get_attribute('placeholder') or ''
        aria = el.get_attribute('aria-label') or ''
        role = el.get_attribute('role') or ''
    except Exception:
        return None
    if not (text or eid or name or ph or aria):
        return None
    return {
        'num': num, 'tag': tag, 'text': text, 'id': eid,
        'name': name, 'placeholder': ph, 'aria_label': aria, 'role': role,
    }


def _snapshot_selenium(driver) -> List[Dict]:
    from selenium.webdriver.common.by import By
    elements: List[Dict] = []
    try:
        els = driver.find_elements(By.CSS_SELECTOR, _INTERACTIVE_SELECTOR)
    except Exception as e:
        logger.warning(f"⚠️ 自愈快照(Selenium)失败: {e}")
        return elements
    for el in els:
        if len(elements) >= _SELF_HEAL_MAX_ELEMENTS:
            break
        try:
            if not el.is_displayed():
                continue
        except Exception:
            pass
        info = _extract_selenium_info(el, len(elements) + 1)
        if info:
            elements.append(info)
    return elements


def _extract_selenium_info(el, num: int) -> Optional[Dict]:
    try:
        tag = (el.tag_name or '').lower()
        text = (el.text or '').strip()[:40]
        eid = el.get_attribute('id') or ''
        name = el.get_attribute('name') or ''
        ph = el.get_attribute('placeholder') or ''
        aria = el.get_attribute('aria-label') or ''
        role = el.get_attribute('role') or ''
    except Exception:
        return None
    if not (text or eid or name or ph or aria):
        return None
    return {
        'num': num, 'tag': tag, 'text': text, 'id': eid,
        'name': name, 'placeholder': ph, 'aria_label': aria, 'role': role,
    }


# ---------------------------------------------------------------------------
# LLM 调用（同步）
# ---------------------------------------------------------------------------
def _build_messages(elements, element_desc, action_type, original_locators) -> List[Dict]:
    lines = []
    for e in elements:
        parts = [f"<{e['tag']}>"]
        if e['text']:
            parts.append(f"文本={e['text']!r}")
        if e['id']:
            parts.append(f"id={e['id']!r}")
        if e['name']:
            parts.append(f"name={e['name']!r}")
        if e['placeholder']:
            parts.append(f"placeholder={e['placeholder']!r}")
        if e['aria_label']:
            parts.append(f"aria-label={e['aria_label']!r}")
        if e['role']:
            parts.append(f"role={e['role']!r}")
        lines.append(f"  [{e['num']}] {' '.join(parts)}")
    elem_block = "\n".join(lines) if lines else "  (无可见可交互元素)"

    orig_block = "\n".join(
        f"  - {o.get('strategy', '')}: {o.get('value', '')}" for o in (original_locators or [])
    ) or "  (无)"

    prompt = (
        "你是 UI 自动化元素定位修复助手。页面当前可见且可交互的元素如下（已编号，"
        "你只能从中选择一个）：\n"
        f"{elem_block}\n\n"
        f"意图：对描述为「{element_desc}」的元素执行「{action_type}」操作"
        "（action_type ∈ click/input/select）。\n"
        "原始定位链（已失效，仅供理解意图，请勿使用）：\n"
        f"{orig_block}\n\n"
        "请从中选择**最匹配**的元素编号。仅输出 JSON：{\"index\": <编号>}；"
        "若没有匹配输出 {\"index\": null}。禁止编造列表外的元素。"
    )
    return [
        {'role': 'system', 'content': '你是严谨的定位修复助手，只输出给定 JSON。'},
        {'role': 'user', 'content': prompt},
    ]


def _call_llm_sync(config, messages: List[Dict], timeout: Optional[float] = None) -> Optional[str]:
    """同步调用 OpenAI 兼容端点。空 api_key 时传 'ollama'（Ollama 不校验）。

    超时 / 重试 / 退避参数来自配置中心「UI 自愈定位配置」(UiSelfHealConfig.get_effective())；
    读取失败则回退到模块级默认值 _SELF_HEAL_LLM_TIMEOUT。
    重试策略：仅对 429 限流 / 连接错误 / 超时重试（指数退避）；业务 4xx（如 401 鉴权失败）
    不重试，直接返回 None。
    """
    # 读取自愈策略参数（函数内 import，避免模块加载期跨 app 循环依赖）
    try:
        from apps.requirement_analysis.models import UiSelfHealConfig
        _eff = UiSelfHealConfig.get_effective()
        _timeout = float(timeout) if timeout is not None else float(_eff.llm_timeout)
        _max_retries = int(_eff.llm_max_retries)
        _backoff_base = float(_eff.llm_backoff_base)
    except Exception as e:
        logger.warning(f"⚠️ 读取自愈 LLM 配置失败，使用默认值: {e}")
        _timeout = _SELF_HEAL_LLM_TIMEOUT
        _max_retries = 2
        _backoff_base = 1.0

    last_err = None
    for attempt in range(_max_retries + 1):
        try:
            base_url = (getattr(config, 'base_url', '') or '').rstrip('/')
            if not base_url:
                return None
            if not base_url.endswith('/chat/completions'):
                if re.search(r'/v\d+/?$', base_url):
                    url = f"{base_url}/chat/completions"
                else:
                    url = f"{base_url}/v1/chat/completions"
            else:
                url = base_url
            api_key = getattr(config, 'api_key', None) or 'ollama'
            model_name = getattr(config, 'model_name', '') or ''
            headers = {
                'Authorization': f'Bearer {api_key}',
                'Content-Type': 'application/json',
            }
            data = {
                'model': model_name,
                'messages': messages,
                'max_tokens': 256,
                'temperature': 0,
                'stream': False,
            }
            # trust_env=False：LLM 端点是用户配置的内网地址，永不走系统代理——
            # 实测（2026-12-11）代理工具写出的 NO_PROXY 含裸 IPv6 '[::1]'，
            # httpx 解析代理环境时直接抛 Invalid port: ':1]'，导致每次自愈调用失败
            with httpx.Client(timeout=_timeout, trust_env=False) as client:
                resp = client.post(url, headers=headers, json=data)
                if resp.status_code in (429, 403):
                    resp.raise_for_status()  # 触发 HTTPStatusError → 进入可重试分支
                resp.raise_for_status()
                return resp.json()['choices'][0]['message']['content']
        except httpx.HTTPStatusError as e:
            last_err = e
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            # 429 限流 / 403 网关上游饱和（PITFALLS #36）/ 5xx 可重试；
            # 其余 4xx（如 401/400 业务错误）不重试
            retryable = status in (429, 403) or (status is not None and 500 <= status < 600)
            if status is not None and 400 <= status < 500 and not retryable:
                logger.warning(f"⚠️ 自愈 LLM 返回业务错误 {status}，不重试: {e}")
                return None
            logger.warning(f"⚠️ 自愈 LLM 调用第 {attempt + 1} 次失败(可重试): {e}")
        except (httpx.TimeoutException, httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as e:
            last_err = e
            logger.warning(f"⚠️ 自愈 LLM 调用第 {attempt + 1} 次超时/连接失败(可重试): {e}")
        except Exception as e:
            last_err = e
            logger.warning(f"⚠️ 自愈 LLM 调用第 {attempt + 1} 次失败(不重试): {e}")
            return None

        # 指数退避（最后一次不等待）
        if attempt < _max_retries:
            time.sleep(_backoff_base * (2 ** attempt))

    logger.warning(f"⚠️ 自愈 LLM 调用在 {_max_retries + 1} 次尝试后仍失败: {last_err}")
    return None


def _extract_json_obj(text: str) -> Optional[Dict]:
    """括号配对扫描提取第一个 JSON 对象（兼容 LLM 额外包装文本）。"""
    if not text:
        return None
    s = text.strip()
    start = s.find('{')
    if start == -1:
        return None
    depth = 0
    instr = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if instr:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                instr = False
            continue
        if ch == '"':
            instr = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start:i + 1])
                except Exception:
                    return None
    return None


def _safe_selector(val: str) -> str:
    """转义选择器内引号，防止 CSS 选择器语法冲突。"""
    return (val or '').replace('"', '\\"').replace("'", "\\'")


def _xpath_literal(val: str) -> str:
    """把字符串安全地包成 XPath 1.0 字符串字面量（处理单/双引号共存）。"""
    if "'" not in val:
        return f"'{val}'"
    if '"' not in val:
        return f'"{val}"'
    # 同时含单双引号：用 concat 拆分拼接
    parts = val.split("'")
    return "concat('" + "', \"'\", '".join(parts) + "')"


def _element_to_locator(el: Dict) -> Optional[Tuple[str, str]]:
    """把快照元素转成 (strategy, value)。优先稳定属性（id/name/aria）。

    文本兜底改用 xpath+contains：① 双引擎(Selenium/Playwright)都支持 xpath；
    ② 快照文本被截断到 40 字，contains 比精确=更容错；③ 避免 Selenium 下
    ('text', ...) 落到 _by_for_strategy 默认 CSS_SELECTOR 而失效的 bug（P0 修复）。
    """
    if el.get('id'):
        return ('id', el['id'])
    if el.get('name'):
        return ('name', el['name'])
    if el.get('aria_label'):
        return ('css', f"[aria-label=\"{_safe_selector(el['aria_label'])}\"]")
    if el.get('text'):
        tag = el.get('tag') or '*'
        return ('xpath', f"//{tag}[contains(normalize-space(.), {_xpath_literal(el['text'])})]")
    if el.get('placeholder'):
        return ('css', f"[placeholder=\"{_safe_selector(el['placeholder'])}\"]")
    return None


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------
def self_heal_locator(page_or_driver, element_desc, action_type,
                      original_locators, config, llm_caller=None) -> Optional[Tuple[str, str]]:
    """动态自愈：返回新的 (strategy, value) 或 None（自愈失败）。

    Args:
        page_or_driver: Playwright Page/Locator 或 Selenium WebDriver
        element_desc: 元素语义描述（如"登录按钮"），来自 element_data['name']
        action_type: 'click' / 'input' / 'select'
        original_locators: 原始定位链 [{strategy, value}, ...]（仅供 LLM 理解意图）
        config: AIModelConfig 实例（需有 base_url / model_name；api_key 可空）
        llm_caller: 可注入的同步调用函数 (config, messages)->str|None（单测用）
    """
    if _is_playwright(page_or_driver):
        elements = _snapshot_playwright(page_or_driver)
    else:
        elements = _snapshot_selenium(page_or_driver)
    if not elements:
        return None

    messages = _build_messages(elements, element_desc, action_type, original_locators)
    caller = llm_caller or _call_llm_sync
    content = caller(config, messages)
    if not content:
        return None

    parsed = _extract_json_obj(content)
    if not parsed:
        return None
    idx = parsed.get('index')
    if idx is None:
        return None
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return None

    target = next((e for e in elements if e['num'] == idx), None)
    if not target:
        logger.warning(f"⚠️ 自愈 LLM 返回了列表外编号 {idx}，放弃自愈")
        return None
    return _element_to_locator(target)


# ---------------------------------------------------------------------------
# D6-④ SelfHealMixin：TestExecutor / SeleniumTestEngine 共用的自愈公共能力
# （原两处近似逐字重复的 _resolve_heal_config / _can_self_heal / 自愈包装 /
#   _writeback_healed_locator 收敛于此，宿主类通过继承获得。）
# ---------------------------------------------------------------------------
HEAL_ROLE_FALLBACK = ['ui_self_heal', 'browser_use_text']


class SelfHealMixin:
    """UI 自愈公共能力：配置解析回退链 / 触发判定 / LLM 兜底包装 / D2 沉淀回写。

    宿主类需在 __init__ 提供：
    - enable_self_heal / max_self_heal / heal_config 属性；
    - _self_heal_count / _self_heal_attempts 计数（_self_heal_successes 可选，
      有则 D3 成功数独立累计，无则统计层回退用 count）。
    """

    def _resolve_heal_config(self):
        """按需解析自愈 LLM 配置：优先用传入实例，否则按 HEAL_ROLE_FALLBACK 取激活配置。

        回退链：ui_self_heal（可选专用）→ browser_use_text（自动跟随用户已有的
        浏览器模型配置）。两者皆无则自愈关闭（None）。
        """
        if getattr(self, 'heal_config', None) is not None:
            return self.heal_config
        try:
            from apps.requirement_analysis.models import AIModelConfig
            cfg = None
            for role in HEAL_ROLE_FALLBACK:
                cfg = AIModelConfig.objects.filter(role=role, is_active=True).first()
                if cfg:
                    break
            self.heal_config = cfg
            return cfg
        except Exception as e:
            logger.warning(f"⚠️ 解析自愈 LLM 配置失败: {e}")
            return None

    def _can_self_heal(self):
        """触发判定：总开关开启 且 LLM 配置可用 且 未达每用例上限。"""
        if not getattr(self, 'enable_self_heal', False):
            return False
        cfg = getattr(self, 'heal_config', None)
        if cfg is None:
            cfg = self._resolve_heal_config()
        return cfg is not None and getattr(self, '_self_heal_count', 0) < getattr(self, 'max_self_heal', 3)

    def _register_heal_attempt(self):
        """D3 观测：自愈触发（含失败）计数。"""
        self._self_heal_attempts = getattr(self, '_self_heal_attempts', 0) + 1

    def _register_heal_success(self):
        """D3 观测：自愈成功计数（宿主无 _self_heal_successes 时只累计 count）。"""
        self._self_heal_count = getattr(self, '_self_heal_count', 0) + 1
        if hasattr(self, '_self_heal_successes'):
            self._self_heal_successes = getattr(self, '_self_heal_successes', 0) + 1

    def _heal_via_llm(self, runtime, element_name, action_type, locator_strategy, locator_value,
                      backups, element_ref=None):
        """统一自愈包装：计数 → self_heal_locator → 成功则日志 + D2 回写。

        runtime: Selenium WebDriver 或 Playwright Page；element_ref: Element 实例
        或其 id（None 则跳过回写）。返回 (new_strategy, new_value) 或 None。
        """
        self._register_heal_attempt()
        original = [{'strategy': locator_strategy, 'value': locator_value}] + list(backups or [])
        try:
            result = self_heal_locator(runtime, element_name, action_type, original, self.heal_config)
        except Exception as e:
            logger.warning(f"⚠️ 自愈异常: {e}")
            return None
        if result:
            self._register_heal_success()
            logger.info(f"✅ 自愈定位成功：{locator_strategy}={locator_value} → {result[0]}={result[1]}")
            self._writeback_healed_locator(element_ref, result)
        return result

    def _writeback_healed_locator(self, element_or_id, healed):
        """D2 沉淀：自愈成功后把新定位器回写 Element.backup_locators（减少后续 LLM 调用）。

        element_or_id 接受 Element 实例或其 id；去重后追加；任何异常只告警不阻断执行。
        """
        try:
            el = element_or_id
            if el is None:
                return
            if not hasattr(el, 'backup_locators'):
                from apps.ui_automation.models import Element
                el = Element.objects.get(id=el)
            backups = list(el.backup_locators or [])
            new = {'strategy': healed[0], 'value': healed[1]}
            if any(b.get('strategy') == new['strategy'] and b.get('value') == new['value']
                   for b in backups):
                return
            backups.append(new)
            el.backup_locators = backups
            el.save(update_fields=['backup_locators'])
            logger.info(f"📝 自愈定位已沉淀回 Element#{getattr(el, 'id', '?')} 的 backup_locators")
        except Exception as e:
            logger.warning(f"⚠️ 自愈定位回写 backup_locators 失败(不影响执行): {e}")
