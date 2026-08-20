"""统一浏览器探索引擎

替代 traffic_capture.py (manual) 和 browser_explore.py (AI) 在流水线中的角色。
一次探索同时产出：API 流量 HAR（给接口分析）+ 页面元素快照（给第二批 UI 用例生成）。

设计要点：
- 登录三层策略：CSS 选择器配置 → 启发式兜底；AI 模式由 browser-use Agent 自主登录
- SPA 交互式遍历：点击菜单/按钮导航，而非纯 BFS goto
- 页面元素快照：每页采集可交互元素（供第二批 UI 用例生成）
- 失败不降级：登录失败 / 探索异常直接抛错，由调用方决定 pipeline 是否失败
- 凭据（account/password）为解密后的明文，由 Playwright 填入 input 框，
  目标系统的前端 JS 会在表单提交时自动加密（与用户手动登录行为一致）
"""

import asyncio
import json
import logging
import time
from urllib.parse import urlparse, urljoin, parse_qsl

from .traffic_capture import (
    _build_allow_domains, _host_allowed, _to_har_entry, _safe_post_data,
    _normalize_url, _looks_like_api,
)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────
# 常量
# ──────────────────────────────────────────────

# 危险操作关键词（交互时跳过，避免误删数据）
_DANGEROUS_KEYWORDS = frozenset({
    '删除', '移除', '退出', '登出', '清空', '撤销', '注销', '断开',
    'delete', 'remove', 'destroy', 'logout', 'signout', 'sign_out',
    'clear', 'drop', 'reset', 'revoke',
})

# SPA 导航选择器（覆盖常见 UI 框架：Element Plus / Ant Design / 原生）
_NAV_SELECTORS = [
    'a[href]',
    '.el-menu-item',
    '.el-sub-menu__title',
    '.ant-menu-item',
    '.ant-menu-submenu-title',
    '[role=menuitem]',
    '[role=tab]',
    '.nav-item',
    '.menu-item',
    '.sidebar-item',
]

# 安全可交互元素选择器
_SAFE_CLICK_SELECTORS = [
    'button:not([disabled])',
    '[role=button]:not([disabled])',
    '.el-button:not(.is-disabled)',
    '.ant-btn:not([disabled])',
    'input[type=submit]:not([disabled])',
]

# 登录成功判定：用户特有元素选择器
_USER_PRESENCE_SELECTORS = [
    '.user-info', '.avatar', '.user-avatar',
    '.el-dropdown', '.ant-dropdown-trigger',
    '[class*="user-menu"]', '[class*="logout"]',
    '.logout', '.sign-out',
]


# ──────────────────────────────────────────────
# 登录
# ──────────────────────────────────────────────

async def _login_with_selectors(page, target_url, account, password, selectors):
    """使用 CSS 选择器定位登录表单元素并填入凭据。
    
    selectors: dict with username_sel, password_sel, submit_sel
    """
    await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)

    username_sel = selectors.get('username_sel')
    password_sel = selectors.get('password_sel')
    submit_sel = selectors.get('submit_sel')

    if username_sel:
        await page.locator(username_sel).first.fill(account, timeout=10000)
    if password_sel:
        await page.locator(password_sel).first.fill(password, timeout=10000)
    if submit_sel:
        await page.locator(submit_sel).first.click(timeout=10000)
    elif username_sel and password_sel:
        # 没有提交按钮选择器时尝试回车
        await page.locator(password_sel).first.press('Enter', timeout=10000)

    # 等待 SPA 完成跳转
    await page.wait_for_timeout(2000)


async def _login_heuristic(page, target_url, account, password):
    """启发式登录（复用 traffic_capture._do_login 逻辑）。"""
    from .traffic_capture import _do_login
    return await _do_login(page, account, password, '', target_url)


async def _verify_login(page, target_url):
    """验证登录是否成功：URL 变化 / auth cookie / 用户元素。
    
    优先级：
    1. URL 已离开登录页（最强信号）
    2. 存在 auth 相关 cookie（token/session/jwt）
    3. 页面存在用户特有元素（头像/下拉菜单/登出按钮）
    """
    await page.wait_for_timeout(2000)

    # 检查 1: URL 已离开登录页
    current_url = page.url
    if current_url != target_url and 'login' not in current_url.lower():
        return True

    # 检查 2: 存在 auth 相关 cookie
    try:
        cookies = await page.context.cookies()
        for cookie in cookies:
            name = cookie.get('name', '').lower()
            if any(k in name for k in ['token', 'session', 'auth', 'jwt']):
                return True
    except Exception:
        pass

    # 检查 3: 页面存在用户特有元素
    for sel in _USER_PRESENCE_SELECTORS:
        try:
            if await page.locator(sel).first.is_visible(timeout=2000):
                return True
        except Exception:
            pass

    return False


# ──────────────────────────────────────────────
# SPA 交互式遍历
# ──────────────────────────────────────────────

def _css_attr_selector(base, attr, value):
    """构造带转义属性值的 CSS 选择器，用于 SPA 菜单项重定位。"""
    esc = (value or '').replace('\\', '\\\\').replace('"', '\\"')
    return f'{base}[{attr}="{esc}"]'


async def _expand_submenus(page):
    """展开所有可折叠的子菜单（.el-sub-menu / .ant-menu-submenu），
    暴露被收起的叶子菜单项，使其可被 query_selector 采集。

    二次展开用于处理三级嵌套：展开一级后，更深层级的标题才渲染出来。
    """
    for sel in ['.el-sub-menu__title', '.ant-menu-submenu-title']:
        try:
            titles = await page.query_selector_all(sel)
            for t in titles:
                try:
                    if await t.is_visible():
                        await t.click(timeout=3000)
                except Exception:
                    pass
        except Exception:
            pass
    # 二级/三级嵌套：展开并等待后，更深层标题出现，再展开一次
    try:
        titles = await page.query_selector_all('.el-sub-menu__title, .ant-menu-submenu-title')
        for t in titles:
            try:
                if await t.is_visible():
                    await t.click(timeout=3000)
            except Exception:
                pass
    except Exception:
        pass
    await page.wait_for_timeout(800)


async def _extract_nav_items(page):
    """提取当前页可导航的叶子菜单项（SPA 友好，覆盖常见 UI 框架）。

    Returns: list of dict:
      {
        'text': str,
        'href': str | None,     # 经典链接，可 page.goto
        'index': str | None,    # Element Plus 路由（用于去重）
        'selector': str | None, # 可重定位 CSS selector（SPA 点击兜底）
        'handle': ElementHandle,# 当前页可直接 click 的元素
        'kind': str,
      }

    - 经典链接 a[href]：用 page.goto(href) 导航
    - Element Plus / Ant 叶子菜单项：用 handle.click() 触发 Vue Router 客户端跳转
    - 子菜单标题(.el-sub-menu__title) 仅用于展开，不计入可导航项
    """
    items = []
    seen = set()

    # 1) 经典链接（有 href 即可 goto）
    try:
        for el in await page.query_selector_all('a[href]'):
            try:
                href = await el.get_attribute('href')
                if not href:
                    continue
                text = (await el.text_content() or '').strip()[:50]
                if not text or text in seen:
                    continue
                # 跳过危险链接（删除/退出等）
                if any(kw in text.lower() for kw in _DANGEROUS_KEYWORDS):
                    continue
                seen.add(text)
                items.append({
                    'text': text, 'href': href, 'index': None,
                    'selector': None, 'handle': el, 'kind': 'link',
                })
            except Exception:
                pass
    except Exception:
        pass

    # 2) 先展开所有子菜单，暴露叶子项
    await _expand_submenus(page)

    # 3) SPA 叶子菜单项（Element Plus / Ant / 通用 role=menuitem）
    for sel in ['.el-menu-item', '.ant-menu-item', '[role=menuitem]',
                '.nav-item', '.menu-item', '.sidebar-item']:
        try:
            for el in await page.query_selector_all(sel):
                try:
                    # 跳过子菜单标题（负责展开，不应作为导航项）
                    cls = (await el.get_attribute('class')) or ''
                    if 'el-sub-menu__title' in cls or 'ant-menu-submenu-title' in cls:
                        continue
                    if not await el.is_visible():
                        continue
                    text = (await el.text_content() or '').strip()[:50]
                    if not text or text in seen:
                        continue
                    if any(kw in text.lower() for kw in _DANGEROUS_KEYWORDS):
                        continue
                    href = await el.get_attribute('href')
                    index = await el.get_attribute('index')
                    seen.add(text)
                    selector = None
                    if index:
                        selector = _css_attr_selector(sel.split()[0], 'index', index)
                    items.append({
                        'text': text, 'href': href, 'index': index,
                        'selector': selector, 'handle': el, 'kind': 'menu-item',
                    })
                except Exception:
                    pass
        except Exception:
            pass

    return items


async def _interact_page(page, max_interactions=5):
    """在当前页面安全交互，触发更多 API 请求。
    
    策略：遍历可见按钮类元素，跳过危险操作词，逐个 click + wait。
    """
    clicked = 0

    for sel in _SAFE_CLICK_SELECTORS:
        if clicked >= max_interactions:
            break
        try:
            elements = await page.query_selector_all(sel)
            for el in elements:
                if clicked >= max_interactions:
                    break
                try:
                    text = (await el.text_content() or '').strip().lower()
                    if any(kw in text for kw in _DANGEROUS_KEYWORDS):
                        continue
                    await el.click(timeout=3000)
                    await page.wait_for_timeout(1500)
                    clicked += 1
                except Exception:
                    pass
        except Exception:
            pass

    return clicked


# ──────────────────────────────────────────────
# 页面元素快照（供第二批 UI 用例生成）
# ──────────────────────────────────────────────

async def _capture_page_snapshot(page):
    """采集当前页面的可交互元素快照。
    
    Returns: {url, title, elements: [{tag, text/type/placeholder/name/href, ...}]}
    """
    snapshot = {
        'url': page.url,
        'title': '',
        'elements': [],
    }

    try:
        snapshot['title'] = await page.title()
    except Exception:
        pass

    # 按钮
    for sel in ['button', '[role=button]', '.el-button', '.ant-btn', 'input[type=submit]']:
        try:
            for el in await page.query_selector_all(sel):
                try:
                    if not await el.is_visible():
                        continue
                    text = (await el.text_content() or '').strip()[:100]
                    snapshot['elements'].append({
                        'tag': 'button',
                        'text': text,
                    })
                except Exception:
                    pass
        except Exception:
            pass

    # 输入框
    for sel in ['input:not([type=hidden])', 'textarea', 'select']:
        try:
            for el in await page.query_selector_all(sel):
                try:
                    if not await el.is_visible():
                        continue
                    input_type = await el.get_attribute('type') or 'text'
                    placeholder = await el.get_attribute('placeholder') or ''
                    name = await el.get_attribute('name') or ''
                    snapshot['elements'].append({
                        'tag': 'input',
                        'type': input_type,
                        'placeholder': placeholder,
                        'name': name,
                    })
                except Exception:
                    pass
        except Exception:
            pass

    # 链接
    try:
        for el in await page.query_selector_all('a[href]'):
            try:
                if not await el.is_visible():
                    continue
                text = (await el.text_content() or '').strip()[:100]
                href = await el.get_attribute('href') or ''
                snapshot['elements'].append({
                    'tag': 'link',
                    'text': text,
                    'href': href,
                })
            except Exception:
                pass
    except Exception:
        pass

    return snapshot


# ──────────────────────────────────────────────
# 核心探索函数
# ──────────────────────────────────────────────

async def explore_site(
    target_url: str,
    account: str = "",
    password: str = "",
    config: dict = None,
    storage_state: dict = None,
) -> dict:
    """统一浏览器探索（Manual 模式）。
    
    一次探索同时产出 API 流量 HAR + 页面元素快照。
    
    Args:
        target_url: 目标站点 URL
        account: 登录账号（明文，已解密）
        password: 登录密码（明文，已解密）
        config: 探索配置，支持以下键：
            - login_selectors: dict {username_sel, password_sel, submit_sel}（可选）
            - instruction: JSON 字符串（向后兼容 login_selectors）
            - explore_mode / strategy: 'manual' 或 'ai_explore'
            - max_depth: 遍历深度（默认 5）
            - max_pages: 最大页面数（默认 30）
            - max_interactions_per_page: 每页最大交互数（默认 5）
            - domains: 域名过滤白名单
            - goal: AI 模式探索目标
        storage_state: 浏览器登录态（免密重跑）
    
    Returns:
        {
          "har": {"log": {"entries": [...]}},
          "login_detected": bool,
          "login_success": bool,
          "auth_headers": [...],
          "request_count": int,
          "storage_state": {...},
          "page_snapshots": [...],
          "error": str or None,
        }
    
    Raises:
        RuntimeError: 登录失败或探索过程发生不可恢复的异常
    """
    config = config or {}
    captured = []
    auth_headers = set()
    page_snapshots = []

    allow_domains = _build_allow_domains(config.get('domains'), target_url)

    # 登录选择器：优先 login_selectors dict，兼容 instruction JSON
    login_selectors = config.get('login_selectors') or {}
    if not login_selectors:
        instruction = config.get('instruction', '')
        if instruction and instruction.strip().startswith('{'):
            try:
                login_selectors = json.loads(instruction)
            except Exception:
                pass

    max_depth = int(config.get('max_depth', 5))
    # 默认值已调优：原 30 页 × 5 次交互/页 + 每页回首页 reload 累加可达 15-25 分钟，
    # 单次流水线容易被 worker 重启打断而「卡死」。20 页 × 3 次交互可在 ~7 分钟内完成，
    # 且足以覆盖多数后台系统的菜单树与接口流量。流水线配置可覆盖这些值。
    max_pages = int(config.get('max_pages', 20))
    max_interactions = int(config.get('max_interactions_per_page', 3))

    # AI 模式使用 browser-use Agent
    explore_mode = (config.get('explore_mode') or config.get('strategy') or 'manual').lower()
    if explore_mode == 'ai_explore':
        return await _explore_with_ai(
            target_url, account, password, config, storage_state, allow_domains,
            login_selectors,
        )

    # Manual 模式：Playwright 直接控制
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=['--disable-blink-features=AutomationControlled'],
        )
        context = await browser.new_context(
            ignore_https_errors=True,
            viewport={'width': 1280, 'height': 800},
            storage_state=storage_state,
        )
        page = await context.new_page()

        # 请求/响应采集（与 traffic_capture 保持一致）
        def _on_request(req):
            hostname = urlparse(req.url).hostname or ""
            if not _host_allowed(hostname, allow_domains):
                return
            rt = req.resource_type
            if rt in ('xhr', 'fetch') or (rt == 'websocket' and _looks_like_api(req.url)):
                headers = {}
                try:
                    headers = dict(req.headers)
                except Exception:
                    pass
                for h in ('authorization', 'cookie', 'set-cookie'):
                    if h in {k.lower() for k in headers}:
                        auth_headers.add(h)
                captured.append({
                    "method": (req.method or "GET").upper(),
                    "url": req.url,
                    "headers": headers,
                    "post_data": _safe_post_data(req),
                    "query": parse_qsl(urlparse(req.url).query),
                    "resource_type": rt,
                    "status": None,
                })

        def _on_response(resp):
            for snap in captured:
                if snap["url"] == resp.url and snap["status"] is None:
                    snap["status"] = resp.status
                    break

        page.on('request', _on_request)
        page.on('response', _on_response)

        login_success = False
        login_detected = False

        # ── 登录 ──
        if storage_state:
            # 免密重跑：已通过 storage_state 恢复登录态
            login_success = True
            login_detected = True
            append_stage_log_fn = config.get('_log_fn')
            if append_stage_log_fn:
                append_stage_log_fn('复用上次登录态，跳过登录', 'info')
        elif account or password:
            try:
                if login_selectors:
                    # 优先用 CSS 选择器
                    await _login_with_selectors(
                        page, target_url, account, password, login_selectors,
                    )
                    login_detected = True
                else:
                    # 启发式兜底
                    login_detected = await _login_heuristic(
                        page, target_url, account, password,
                    )

                if login_detected:
                    login_success = await _verify_login(page, target_url)
                    if not login_success:
                        raise RuntimeError(
                            '登录失败：已提交表单但无法验证登录成功。'
                            '可能原因：账号密码错误、登录表单结构不匹配、'
                            '验证码拦截。请在流水线配置中提供登录表单的 '
                            'CSS 选择器（用户名/密码/提交按钮）。'
                        )
                else:
                    # 启发式/选择器均未能完成登录动作 → fail-hard
                    raise RuntimeError(
                        '登录失败：无法定位或操作登录表单元素。'
                        '请在流水线配置中提供登录表单的 CSS 选择器'
                        '（用户名/密码/提交按钮），或检查目标系统登录页结构。'
                    )
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(f'登录过程异常：{exc}') from exc

        # ── 探索页面（SPA 交互式遍历）──
        # 首页
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2000)
            logger.info('首页加载完成：%s', target_url)
        except Exception as exc:
            logger.warning(f'首页加载异常: {exc}')

        # 首页快照 + 交互
        snapshot = await _capture_page_snapshot(page)
        page_snapshots.append(snapshot)
        await _interact_page(page, max_interactions)

        # SPA 深度遍历：逐个点击菜单项触发客户端路由跳转，每次导航后回到首页
        # 重新提取菜单，保证元素句柄有效、菜单树稳定。重复直到无新页面或达上限。
        # 关键修复：Element Plus 等 SPA 菜单项没有 href，必须用 click() 触发
        # Vue Router 跳转，原 BFS 依赖 href 导致遍历止于首页（仅采到 1 个快照）。
        visited_urls = {_normalize_url(target_url)}
        visited_keys = set()
        safety = 0
        max_iter = max(max_depth * max_pages, max_pages * 3)
        progressed = True
        explore_start = time.monotonic()
        # 失败不降级：探索设硬上限，超时不静默续跑，直接抛出 RuntimeError 由调用方判失败。
        explore_deadline = 900
        logger.info(
            '开始 SPA 深度遍历：max_pages=%d, max_interactions=%d, 安全上限=%ds',
            max_pages, max_interactions, explore_deadline,
        )
        while progressed and len(visited_urls) < max_pages and safety < max_iter:
            safety += 1
            if time.monotonic() - explore_start > explore_deadline:
                logger.warning(
                    '浏览器探索超过 %ds 安全上限，提前结束遍历（已访问 %d 页）',
                    explore_deadline, len(visited_urls),
                )
                break
            progressed = False
            try:
                items = await _extract_nav_items(page)
            except Exception as exc:
                logger.debug(f'提取菜单失败: {exc}')
                break
            logger.debug('提取到 %d 个可导航菜单项', len(items))

            for item in items:
                if len(visited_urls) >= max_pages:
                    break
                key = item.get('index') or item.get('text')
                if key in visited_keys:
                    continue
                try:
                    if item.get('href'):
                        abs_url = urljoin(target_url, item['href'])
                        await page.goto(abs_url, wait_until="domcontentloaded", timeout=20000)
                        await page.wait_for_timeout(1500)
                    else:
                        # SPA 点击（Vue Router 客户端跳转）
                        await item['handle'].click(timeout=5000)
                except Exception as exc:
                    logger.debug(f'导航失败，跳过 {item.get("text")}: {exc}')
                    visited_keys.add(key)
                    continue

                # 等待 SPA 跳转 + 数据加载（触发更多 API 请求）
                try:
                    await page.wait_for_timeout(1500)
                except Exception:
                    pass

                cur = _normalize_url(page.url)
                if cur in visited_urls:
                    # 未产生新页面（如弹窗/同路由），标记避免重复点击
                    visited_keys.add(key)
                    continue
                visited_urls.add(cur)
                visited_keys.add(key)

                # 采集快照 + 交互（采集该页可交互元素，供第二批 UI 用例生成）
                snap = await _capture_page_snapshot(page)
                page_snapshots.append(snap)
                ic = await _interact_page(page, max_interactions)
                progressed = True
                logger.info(
                    '已访问页面 %d/%d: %s (导航方式=%s, 交互 %d 次, 累计快照 %d)',
                    len(visited_urls), max_pages, cur,
                    'goto' if item.get('href') else 'click', ic, len(page_snapshots),
                )

                # 回到首页重新提取（保证句柄有效、菜单树稳定），处理下一个菜单项
                try:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                    await page.wait_for_timeout(800)
                except Exception:
                    pass
                break

        logger.info(
            'SPA 遍历结束：访问 %d 个页面，采集 %d 个页面快照，捕获 %d 个 API 请求',
            len(visited_urls), len(page_snapshots), len(captured),
        )
        exported_storage_state = await context.storage_state()
        await browser.close()

    har = {"log": {"entries": [_to_har_entry(s) for s in captured]}}

    return {
        "har": har,
        "login_detected": login_detected,
        "login_success": login_success,
        "auth_headers": sorted(auth_headers),
        "request_count": len(captured),
        "storage_state": exported_storage_state,
        "page_snapshots": page_snapshots,
        "error": None,
    }


async def _explore_with_ai(
    target_url, account, password, config, storage_state, allow_domains,
    login_selectors,
):
    """AI 模式：使用 browser-use Agent 自主探索。
    
    在 Agent 接管前注入登录态（优先用 login_selectors），然后让 Agent 自主导航。
    """
    from .browser_explore import capture_traffic_ai

    # 将 login_selectors 转为 instruction 传给 capture_traffic_ai
    instruction = ''
    if login_selectors:
        instruction = json.dumps(login_selectors)

    goal = config.get('goal', '')
    max_steps = int(config.get('max_steps', 30))

    options = dict(config)
    options['max_steps'] = max_steps

    result = await capture_traffic_ai(
        target_url, account, password, goal,
        options, config.get('domains'),
        storage_state=storage_state,
        instruction=instruction,
    )

    # AI 模式暂不采集 page_snapshots（browser-use Agent 内部控制页面）
    result['page_snapshots'] = []
    result['login_success'] = result.get('login_detected', False)

    return result


def explore_site_sync(
    target_url: str,
    account: str = "",
    password: str = "",
    config: dict = None,
    storage_state: dict = None,
) -> dict:
    """同步包装：供 Celery 任务调用。"""
    return asyncio.run(
        explore_site(target_url, account, password, config or {}, storage_state)
    )
