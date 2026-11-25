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

# 临时调试指纹：确认 celery worker 实际加载的是哪版探索引擎代码（验证后可删除）
EXPLORER_PATCH_VERSION = "3.1.4.2-modal"

# ──────────────────────────────────────────────
# 常量
# ──────────────────────────────────────────────

# 危险操作关键词（交互时跳过，避免误删数据）
_DANGEROUS_KEYWORDS = frozenset({
    '删除', '移除', '退出', '登出', '清空', '撤销', '注销', '断开',
    'delete', 'remove', 'destroy', 'logout', 'signout', 'sign_out',
    'clear', 'drop', 'reset', 'revoke',
})

# 按钮类导航入口的额外黑名单（2026-10-15）：与 _DANGEROUS_KEYWORDS 互补，

# 排除会产生数据变更的动词（保存/提交/新建/编辑/导入/导出/重置等）。

# 背景：原型站 /console 无侧边栏菜单，唯一入口是 el-button（"全部项目 →"），

# 但同一套选择器也会命中表单页的"保存/提交"——导航用途必须比交互更保守。

_BUTTON_SKIP_KEYWORDS = frozenset({

    '保存', '提交', '确定', '确认', '新建', '添加', '新增', '编辑', '修改',

    '导入', '上传', '导出', '下载', '重置', '批量', '同步', '发布', '下发',

    'save', 'submit', 'confirm', 'create', 'add', 'new', 'edit', 'update',

    'import', 'upload', 'export', 'download', 'reset', 'publish', 'sync',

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


async def _verify_login(page, target_url, login_results=None):
    """验证登录是否成功。

    优先级（2026-10-19 调整：**服务端登录响应 > 一切猜测**）：
    0. 服务端登录响应已明确给出结果（最强、最可信）
    1. URL 已离开登录页
    2. 存在 auth 相关 cookie（token/session/jwt）
    3. 页面存在用户特有元素（头像/下拉菜单/登出按钮）

    ⚠️ 第 0 条是补丁：2026-10-19 实测 RuoYi 类系统密码**错误**时，cookie 里
    照样有命中 `token/session/auth` 关键字的项，于是判定 2 误报成功 →
    `login_success=True` → 流水线一路走到 completed，最后只说"0 请求"。
    服务端的 `{"code":500,"msg":"密码输入错误1次"}` 才是权威证据。

    login_results: [{'ok': True/False, 'code':..., 'msg':...}, ...]
    """
    await page.wait_for_timeout(2000)

    # 检查 0: 服务端登录响应（唯一权威信号）
    if login_results:
        failures = [r for r in login_results if r.get('ok') is False]
        if failures:
            logger.info('登录判定：服务端明确返回失败 %s',
                        [r.get('msg') for r in failures])
            return False
        if any(r.get('ok') for r in login_results):
            return True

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


# 通用折叠菜单展开选择器（覆盖 Element Plus / Ant Design / layui / 自研框架）
_DEFAULT_EXPAND_SELECTORS = [
    '.el-sub-menu__title',       # Element Plus 子菜单标题
    '.ant-menu-submenu-title',   # Ant Design 子菜单标题
    '.layui-nav-more',           # layui 子菜单展开箭头
    '[class*="sub-menu-title"]',
    '[class*="submenu-title"]',
    '[class*="menu-title"]',
]

# 父级菜单语义词：文本命中这些词、且非真实导航链接的元素，视为折叠父级菜单标题
_PARENT_MENU_KEYWORDS = (
    '管理', '中心', '配置', '设置', '系统', '平台', '监控', '报表',
    '统计', '权限', '字典', '日志', '审计', '审批',
)


async def _is_submenu_open(el):
    """判断子菜单标题元素当前是否已展开（open-only 幂等所需）。

    双源判定，覆盖两类 SUT：
    1. 标准 a11y：元素自身带 aria-expanded（Element Plus / Ant Design / 通用规范）。
    2. 国内阉割版：元素自身无 aria，由最近的 li.el-sub-menu / li.ant-menu-submenu
       父节点承载 is-opened class（治为 CRM 这类老 Element UI 分支）。

    调用方（_expand_submenus / _expand_by_parent_keywords）已在点击前用 is_title
    约束 el 必为子菜单标题，故此处沿祖先查找 li 安全，不会误伤命中关键字的叶子。
    任何读取异常都返回 False（保守视为未展开，允许点击展开）。
    """
    try:
        state = await el.get_attribute('aria-expanded')
        if state is not None:
            return state.lower() in ('true', 'open')
        # 回退：沿 DOM 向上找最近的 submenu 容器 li，读其 is-opened
        cls = await el.evaluate(
            "node => {"
            "  const c = node.closest('li.el-sub-menu, li.ant-menu-submenu');"
            "  return c ? c.className : '';"
            "}"
        )
        return 'is-opened' in (cls or '')
    except Exception:
        return False


async def _expand_submenus(page, extra_selectors=None, by_keywords=False):
    """展开所有可折叠的子菜单，暴露被收起的叶子菜单项，使其可被 query_selector 采集。

    - 覆盖 Element Plus / Ant Design，以及 layui / 自研框架（通用选择器）。
    - 二次展开用于处理三级嵌套：展开一级后，更深层级的标题才渲染出来。
    - by_keywords=True 时，额外点击文本命中父级语义词、且非真实导航链接的元素（兜底）。
    """
    selectors = list(_DEFAULT_EXPAND_SELECTORS)
    if extra_selectors:
        selectors.extend(extra_selectors)

    # 二次展开（三级嵌套：展开一级后更深层级标题才出现）
    # 关键修复（open-only 幂等）：已展开的子菜单标题不再点击，避免每轮遍历把
    # 已展开菜单反复 toggle 折回，否则后续轮次只剩顶级无子菜单项可见，页面/用例骤减。
    for _round in range(2):
        for sel in selectors:
            try:
                titles = await page.query_selector_all(sel)
                for t in titles:
                    try:
                        if not await t.is_visible():
                            continue
                        if await _is_submenu_open(t):
                            continue  # 已展开，跳过点击，避免 toggle 折回
                        await t.click(timeout=3000)
                    except Exception:
                        pass
            except Exception:
                pass
        await page.wait_for_timeout(500)

    # 父级语义词兜底展开（可选）
    if by_keywords:
        await _expand_by_parent_keywords(page)

    await page.wait_for_timeout(800)


async def _expand_by_parent_keywords(page):
    """点击文本命中父级语义词、且非真实导航链接的元素，展开折叠菜单组。

    兜底策略：目标系统的菜单若用非标准 class 实现折叠（如自研 <li><a href="javascript:;">
    父级标题</a></li>），通用选择器可能覆盖不到，此时按语义词点击展开。best-effort，
    单个元素失败不影响整体。
    """
    try:
        for el in await page.query_selector_all('a, li, div, span'):
            try:
                if not await el.is_visible():
                    continue
                text = (await el.text_content() or '').strip()
                if not text or len(text) > 20:
                    continue
                if not any(kw in text for kw in _PARENT_MENU_KEYWORDS):
                    continue
                href = await el.get_attribute('href')
                if href and not href.startswith(('javascript', '#')):
                    continue  # 真实导航链接（叶子项），跳过
                # open-only 幂等：仅当元素本身是子菜单标题且已展开时跳过，
                # 避免 toggle 把已展开父菜单折回；命中关键字的叶子项不应被误跳过。
                cls = (await el.get_attribute('class')) or ''
                is_title = ('el-sub-menu__title' in cls) or ('ant-menu-submenu-title' in cls)
                if is_title and await _is_submenu_open(el):
                    continue
                await el.click(timeout=2000)
                await page.wait_for_timeout(300)
            except Exception:
                pass
    except Exception:
        pass


# ──────────────────────────────────────────────
# 手风琴（unique-opened）菜单支持
# ──────────────────────────────────────────────

# 子菜单【标题】与【容器】的 class 片段。
# 关键：li.el-sub-menu 容器同样带 role="menuitem"，会被 [role=menuitem] 选择器命中；
# 它只负责展开/折叠，点击它不产生页面跳转。旧逻辑只判断 'el-sub-menu__title'（那是
# 标题 div），容器 class 为 'el-sub-menu'（无 __title）从而漏网，导致 11 个容器被
# 当成导航项点击、白白消耗轮次。Element UI 2.x 的容器 class 为 'el-submenu'，同理。
_SUBMENU_CLASS_MARKERS = (
    'el-sub-menu__title', 'ant-menu-submenu-title',    # 标题元素
    'el-sub-menu', 'el-submenu', 'ant-menu-submenu',   # 容器元素（Plus / UI 2.x / AntD）
)

# 手风琴遍历：连续多少轮"点击失败或无新页面"后提前终止，防止空转耗尽 explore_deadline。
_MAX_NO_PROGRESS_ROUNDS = 5

# 登录失败时，等多少秒让「登录响应 body 读取任务」跑完，以便把服务端返回的
# 真实原因（msg）带进报错。等的是异步任务，不是页面，不宜长。
_LOGIN_HINT_WAIT = 2.0


def _is_submenu_title_or_container(cls):
    """判断 class 字符串是否属于子菜单标题或子菜单容器（二者都不是可导航叶子）。

    用纯 class 判断而非 el.evaluate()，以兼容既有单测的 AsyncMock（已支持 get_attribute）。
    """
    return any(m in cls for m in _SUBMENU_CLASS_MARKERS)


async def _detect_accordion(page):
    """探测 el-menu 是否启用 unique-opened（手风琴：同时只允许展开一个子菜单）。

    做法：连续点击前两个子菜单标题，若第一个由"展开"变为"折叠"即判定为手风琴。
    异常或元素不足时保守返回 False（走原遍历路径，不改变既有行为）。
    """
    try:
        titles = await page.query_selector_all('.el-sub-menu__title')
        if len(titles) < 2:
            return False
        await titles[0].click(timeout=3000)
        await page.wait_for_timeout(500)
        first_open = await _is_submenu_open(titles[0])
        if not first_open:
            return False
        await titles[1].click(timeout=3000)
        await page.wait_for_timeout(500)
        titles = await page.query_selector_all('.el-sub-menu__title')
        still_open = await _is_submenu_open(titles[0])
        return first_open and not still_open
    except Exception as exc:
        logger.debug('手风琴探测失败，按非手风琴处理: %s', exc)
        return False


_MENU_TREE_JS = r"""
() => {
  const titles = Array.from(document.querySelectorAll('.el-sub-menu__title'));
  const out = [];
  Array.from(document.querySelectorAll('.el-menu-item')).forEach((el, i) => {
    const cls = (el.className || '').toString();
    if (cls.indexOf('el-sub-menu__title') >= 0) return;
    const chain = [];
    let p = el.parentElement;
    while (p) {
      if (p.classList && p.classList.contains('el-sub-menu')) {
        const t = p.querySelector(':scope > .el-sub-menu__title');
        if (t) {
          const idx = titles.indexOf(t);
          if (idx >= 0) chain.unshift(idx);
        }
      }
      p = p.parentElement;
    }
    out.push({
      dom_index: i,
      text: (el.textContent || '').trim().slice(0, 50),
      parent_chain: chain,
      parent_index: chain.length ? chain[chain.length - 1] : null,
      parent_text: chain.length
        ? (titles[chain[chain.length - 1]].textContent || '').trim().slice(0, 30)
        : null,
    });
  });
  return out;
}
"""


async def _enumerate_menu_tree(page, log=None):
    """枚举手风琴菜单的全部叶子，返回待访问队列（DOM 祖先链，无需展开）。

    Returns: list of {'text', 'dom_index', 'parent_index', 'parent_chain'}
      - parent_chain     → 祖先子菜单序号链（outermost → innermost），空 = 顶级叶子
      - parent_index     → 链尾（最近一层父菜单），保留向后兼容
      - dom_index        → .el-menu-item 在 DOM 中的序号（文本匹配失败时兜底）

    2026-10-15 重写（原实现失效）：旧逻辑"展开第 N 个子菜单 → 登记当时可见的叶子"，
    实测测试环境 /index（41 叶）只走到 5 个就放弃。原因：初始态恰有多个子菜单展开，
    _collect(None) 会把本属于子菜单的叶子误记成顶级叶子（parent_index=None）；
    随后手风琴在逐个点击子菜单标题时把它们折叠 —— 遍历阶段既无父菜单可展开、
    元素又不可见 → 连续 5 次点击失败 → 提前终止。
    DOM 祖先链与展开状态完全无关，天然免疫该失效模式。

    注意：这里刻意**不再用 is_visible 过滤**——折叠中的叶子是真实页面，
    遍历阶段会先展开其祖先链，必须登记在册。
    """
    try:
        raw = await page.evaluate(_MENU_TREE_JS)
    except Exception as exc:
        logger.warning('读取菜单树 DOM 结构失败: %s', exc)
        raw = []

    queue = []
    seen_keys = set()
    for it in raw:
        text = str(it.get('text') or '').strip()
        if not text:
            continue
        if any(kw in text.lower() for kw in _DANGEROUS_KEYWORDS):
            continue
        chain = [c for c in (it.get('parent_chain') or []) if isinstance(c, int)]
        key = (tuple(chain), text)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        queue.append({
            'text': text,
            'dom_index': it.get('dom_index'),
            'parent_index': chain[-1] if chain else None,
            'parent_chain': chain,
        })

    msg = '手风琴菜单枚举完成，登记 %d 个叶子（DOM 祖先链）' % len(queue)
    if log:
        log(msg, 'info')
    else:
        logger.info(msg)
    return queue


async def _traverse_accordion_menu(page, queue, ctx):
    """按队列遍历手风琴菜单页面（阶段 2）。

    与"每轮重新提取菜单"的原路径不同：这里依据阶段 1 登记的 parent_index，
    每次访问前重新展开对应父菜单（SPA 跳转后菜单状态会重置），再定位叶子点击，
    因此可连续处理整个队列、无需每轮 break。

    ctx 需含：target_url, visited_urls, visited_keys, page_snapshots,
              max_pages, max_interactions, explore_start, explore_deadline
    """
    visited_urls = ctx['visited_urls']
    visited_keys = ctx['visited_keys']
    page_snapshots = ctx['page_snapshots']
    max_pages = ctx['max_pages']
    max_interactions = ctx['max_interactions']
    explore_start = ctx['explore_start']
    explore_deadline = ctx['explore_deadline']

    no_progress_rounds = 0

    for item in queue:
        if len(visited_urls) >= max_pages:
            break
        # 防御：清掉上一页交互残留的模态弹窗（遮罩会挡死后续所有菜单点击）
        try:
            await _dismiss_modals(page)
        except Exception:
            pass
        if time.monotonic() - explore_start > explore_deadline:
            logger.warning(
                '手风琴遍历超过 %ds 上限，提前结束（已访问 %d 页）',
                explore_deadline, len(visited_urls),
            )
            break

        # P2：去重键加 parent_index 前缀，避免不同父菜单下的同名叶子被误判重复
        key = '%s::%s' % (item.get('parent_index'), item.get('text'))
        if key in visited_keys:
            continue

        # 1) 重新展开祖先链（2026-10-15：支持多级 parent_chain）
        #    手风琴(unique-opened)下同时只能展开一个子菜单，SPA 跳转后菜单状态会重置，
        #    因此每个叶子访问前都要从最外层向内层逐级展开。
        chain = item.get('parent_chain')
        if chain is None:
            _pi = item.get('parent_index')
            chain = [_pi] if _pi is not None else []
        chain_failed = False
        for pi in chain:
            try:
                titles = await page.query_selector_all('.el-sub-menu__title')
                if pi >= len(titles):
                    chain_failed = True
                    break
                before_url = page.url
                # open-only 关键：SPA 跳转后 Element UI 会【自动展开】当前路由所属的父菜单
                # （路由激活态），此时再点击 titles[pi] 反而是"折叠"，导致后续叶子全部
                # 不可见 → 点击失败 → no_progress_rounds 累积 → 提前终止（实测只采 2 页
                # 的根因）。必须先判已展开，仅对折叠态点击。
                if not await _is_submenu_open(titles[pi]):
                    await titles[pi].click(timeout=3000)
                    await page.wait_for_timeout(500)
                # P2：若"点父菜单"被目标系统自定义为"跳首个子页"，会打断枚举节奏
                if page.url != before_url:
                    # 2026-10-15：回首页前先判是否"必须导航"。原型站登录态纯内存，
                    # 强行回首页会打回 /login 并把后续遍历全部废掉；此时应留在
                    # 当前页（祖先链每轮都会重新展开，菜单壳始终存在）。
                    if await _need_site_navigation(page, ctx['target_url']):
                        logger.warning('展开父菜单触发了页面跳转，回首页重新枚举')
                        await page.goto(ctx['target_url'], wait_until='domcontentloaded', timeout=20000)
                        await page.wait_for_timeout(1500)
                    else:
                        logger.info(
                            '展开父菜单触发了页面跳转，保留当前页继续遍历：%s', page.url)
            except Exception as exc:
                logger.debug('展开父菜单[%s]失败: %s', pi, exc)
                chain_failed = True
                break
        if chain_failed:
            # 结构性失败（父菜单序号对不上）：只登记跳过，不计入"无进展"熔断，
            # 否则个别菜单结构异常会把整棵菜单树的遍历提前掐死。
            logger.debug('祖先链展开失败，跳过叶子[%s] chain=%s', item.get('text'), chain)
            visited_keys.add(key)
            continue

        # 2) 点击叶子：优先按文本匹配（更稳），匹配不到再退回 DOM 序号
        clicked = False
        try:
            leaves = await page.query_selector_all('.el-menu-item')
            target_el = None
            for el in leaves:
                try:
                    cls = (await el.get_attribute('class')) or ''
                    if _is_submenu_title_or_container(cls):
                        continue
                    if not await el.is_visible():
                        continue
                    if ((await el.text_content() or '').strip()[:50] == item['text']):
                        target_el = el
                        break
                except Exception:
                    continue
            if target_el is None and item['dom_index'] < len(leaves):
                target_el = leaves[item['dom_index']]
            if target_el is not None:
                await target_el.click(timeout=5000)
                clicked = True
        except Exception as exc:
            logger.debug('点击叶子[%s]失败: %s', item.get('text'), exc)

        if not clicked:
            visited_keys.add(key)
            no_progress_rounds += 1
            if no_progress_rounds >= _MAX_NO_PROGRESS_ROUNDS:
                logger.warning('连续 %d 个叶子点击失败，提前结束手风琴遍历', no_progress_rounds)
                break
            continue

        await page.wait_for_timeout(1500)

        cur = _normalize_url(page.url)
        if cur in visited_urls:
            # 未产生新页面（同路由/弹窗）
            visited_keys.add(key)
            no_progress_rounds += 1
            if no_progress_rounds >= _MAX_NO_PROGRESS_ROUNDS:
                logger.warning('连续 %d 轮无新页面，提前结束手风琴遍历', no_progress_rounds)
                break
            continue

        visited_urls.add(cur)
        visited_keys.add(key)
        no_progress_rounds = 0

        snap = await _capture_page_snapshot(page)
        page_snapshots.append(snap)
        ic = await _interact_page(page, max_interactions)
        logger.info(
            '已访问页面 %d/%d: %s (手风琴点击, 交互 %d 次, 累计快照 %d)',
            len(visited_urls), max_pages, cur, ic, len(page_snapshots),
        )

    return len(visited_urls)


async def _extract_nav_items(page, expand_selectors=None, expand_by_keywords=False):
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

    # 2) 等待菜单容器挂载（SPA 路由切换瞬间菜单可能未挂载），超时仅告警不阻断
    try:
        await page.wait_for_selector(
            '.el-menu, .ant-menu, [role=menu], .el-menu--collapse',
            timeout=5000,
        )
    except Exception:
        logger.debug('菜单容器等待超时（可能非标准菜单），继续尝试提取')

    # 3) 先展开所有子菜单，暴露叶子项
    await _expand_submenus(page, expand_selectors, expand_by_keywords)

    # 4) SPA 叶子菜单项（Element Plus / Ant / 通用 role=menuitem）
    for sel in ['.el-menu-item', '.ant-menu-item', '[role=menuitem]',
                '.nav-item', '.menu-item', '.sidebar-item']:
        try:
            for el in await page.query_selector_all(sel):
                try:
                    # 跳过子菜单【标题】与【容器】：二者只负责展开/折叠，不是可导航叶子。
                    # 容器 li.el-sub-menu 同样带 role="menuitem" 会被选中，旧判断漏网。
                    cls = (await el.get_attribute('class')) or ''
                    if _is_submenu_title_or_container(cls):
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



    # 5) 通用按钮入口（2026-10-15）：无侧边栏的 SPA 仪表盘导航入口。

    #    实测原型站 /console（老板视角）：el_menu=13 全是隐藏 dropdown 项，

    #    a[href]=0，唯一可见入口是 el-button「全部项目 →」「查看全部 →」。

    #    旧提取器对此类页面 0 可导航项 → 遍历器原地空转到预算耗尽。

    for sel in ('button', '.el-button', '[role=button]', '.btn'):

        try:

            for el in await page.query_selector_all(sel):

                try:

                    if not await el.is_visible():

                        continue

                    text = (await el.text_content() or '').strip()[:50]

                    if not text or text in seen:

                        continue

                    if any(kw in text.lower() for kw in _DANGEROUS_KEYWORDS):

                        continue

                    if any(kw in text for kw in _BUTTON_SKIP_KEYWORDS):

                        continue

                    # 只保留页面级入口：弹窗/抽屉/下拉内的操作按钮不参与导航

                    if await el.evaluate(

                        'el => !!el.closest('

                        '".el-dialog, .el-message-box, .ant-modal, '

                        '.el-drawer, .el-popover, .el-dropdown-menu")'

                    ):

                        continue

                    seen.add(text)

                    items.append({

                        'text': text, 'href': None, 'index': None,

                        'selector': None, 'handle': el, 'kind': 'button',

                    })

                except Exception:

                    pass

        except Exception:

            pass

    return items


async def _dismiss_modals(page):
    """检测并关闭当前页面的模态弹窗（Element UI dialog / message-box / AntD modal）。

    背景（治为 CRM 实测）：_interact_page 点击页面按钮（如"新建目标"）会弹出模态
    对话框，其全屏遮罩若不关闭，会挡死侧边栏菜单的一切后续点击——从该页起遍历
    全部失败直至 no_progress 提前终止。这是"每轮成功页面不同、总数极少"的根因。
    Returns: True 表示检测到并尝试关闭了弹窗。
    """
    try:
        has_modal = await page.evaluate(
            "() => [...document.querySelectorAll("
            "'.el-dialog__wrapper, .el-overlay, .el-message-box__wrapper, .ant-modal-wrap'"
            ")]"
            ".some(e => { const s = getComputedStyle(e);"
            " if (s.display === 'none' || s.visibility === 'hidden') return false;"
            " const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; })"
        )
        if not has_modal:
            return False
        # 优先点可见的关闭按钮（比 ESC 更贴近真实用户操作），失败再退回 ESC
        for sel in ('.el-dialog__headerbtn', '.el-message-box__headerbtn', '.ant-modal-close'):
            try:
                btn = page.locator(f'{sel} >> visible=true').first
                if await btn.is_visible(timeout=500):
                    await btn.click(timeout=2000)
                    await page.wait_for_timeout(400)
                    return True
            except Exception:
                continue
        try:
            await page.keyboard.press('Escape')
            await page.wait_for_timeout(400)
        except Exception:
            pass
        return True
    except Exception as exc:
        logger.debug('关闭弹窗失败: %s', exc)
        return False


async def _interact_page(page, max_interactions=5, outbound_links=None):
    """在当前页面安全交互，触发更多 API 请求。

    策略：遍历可见按钮类元素，跳过危险操作词，逐个 click + wait。

    2026-11-23 业务深度优化：点击前后对比 URL，若变化则记录一条出边到
    outbound_links——后台系统按钮跳转靠 JS（router.push）没有 href，
    这是唯一能采到「列表→详情」这类业务流转的证据。
    """
    clicked = 0
    links = outbound_links if outbound_links is not None else []

    for sel in _SAFE_CLICK_SELECTORS:
        if clicked >= max_interactions:
            break
        try:
            elements = await page.query_selector_all(sel)
            for el in elements:
                if clicked >= max_interactions:
                    break
                try:
                    text = (await el.text_content() or '').strip()
                    if any(kw in text.lower() for kw in _DANGEROUS_KEYWORDS):
                        continue
                    before = page.url
                    await el.click(timeout=3000)
                    await page.wait_for_timeout(1500)
                    clicked += 1
                    after = page.url
                    if after and after != before:
                        links.append({
                            'from': _normalize_page_id(before),
                            'to': _normalize_page_id(after),
                            'trigger': f'click [{text[:40]}]' if text else 'click',
                            'element_index': None,
                            'observed_url_change': True,
                        })
                    # 点击可能触发模态弹窗（实测"新建目标"弹 dialog），不关会把
                    # 侧边栏菜单全部遮死，导致后续遍历全军覆没
                    await _dismiss_modals(page)
                except Exception:
                    pass
        except Exception:
            pass

    return clicked


# ──────────────────────────────────────────────
# 页面元素快照（供第二批 UI 用例生成）
# ──────────────────────────────────────────────

def _compute_element_locator(tag, text, elem_id, name, placeholder, href):
    """为快照元素计算稳定定位器元组 (strategy, value, backups)。

    优先选择 DOM 稳定的定位方式，确保后续生成的 UI 用例在执行引擎中
    能真正定位到元素（见 playwright_engine.execute_step 的策略分支）：
    - 输入框：id → name → placeholder → 兜底 css(input)
    - 按钮：css button:has-text("原文") 主（覆盖原生 button 与 Element Plus
            .el-button 内嵌 <span> 的情况），backup 用 text 原文（get_by_text 兜底）
    - 链接：css a[href="x"] 主，backup 用 text
    所有文本均做空白折叠，保留 Element Plus 按钮 "登 录" 这类中间空格。
    """
    def _clean(t):
        return ' '.join((t or '').split())

    text = _clean(text)
    placeholder = _clean(placeholder)
    name = _clean(name)
    elem_id = _clean(elem_id)

    if tag == 'input':
        backups = []
        if elem_id:
            if name:
                backups.append({'strategy': 'name', 'value': name})
            if placeholder:
                backups.append({'strategy': 'placeholder', 'value': placeholder})
            return ('id', elem_id, backups)
        if name:
            if placeholder:
                backups.append({'strategy': 'placeholder', 'value': placeholder})
            return ('name', name, backups)
        if placeholder:
            return ('placeholder', placeholder, [])
        return ('css', 'input', [])

    if tag == 'button':
        if text:
            esc = text.replace('\\', '\\\\').replace('"', '\\"')
            return ('css', f'button:has-text("{esc}")', [
                {'strategy': 'text', 'value': text},
            ])
        return ('css', 'button', [])

    if tag == 'link':
        if href:
            esc = href.replace('\\', '\\\\').replace('"', '\\"')
            backups = [{'strategy': 'text', 'value': text}] if text else []
            return ('css', f'a[href="{esc}"]', backups)
        return ('css', 'a', [])

    return ('css', tag, [])


async def _collect_interactive_elements(scope):
    """从 page 或 ElementHandle 收集可交互元素的【原始属性】（不含 index/locator）。

    同时支持 Page 与 ElementHandle（二者均有 query_selector_all / is_visible），
    因此既可用于整页快照，也可用于对话框容器内表单字段的采集。
    """
    raw = []

    # 按钮
    for sel in ['button', '[role=button]', '.el-button', '.ant-btn', 'input[type=submit]']:
        try:
            for el in await scope.query_selector_all(sel):
                try:
                    if not await el.is_visible():
                        continue
                    text = (await el.text_content() or '').strip()[:100]
                    raw.append({
                        'tag': 'button',
                        'text': text,
                        'id': await el.get_attribute('id') or '',
                    })
                except Exception:
                    pass
        except Exception:
            pass

    # 输入框 / 下拉 / 文本域
    for sel in ['input:not([type=hidden])', 'textarea', 'select']:
        try:
            for el in await scope.query_selector_all(sel):
                try:
                    if not await el.is_visible():
                        continue
                    input_type = await el.get_attribute('type') or 'text'
                    placeholder = await el.get_attribute('placeholder') or ''
                    name = await el.get_attribute('name') or ''
                    elem_id = await el.get_attribute('id') or ''
                    raw.append({
                        'tag': 'input',
                        'type': input_type,
                        'placeholder': placeholder,
                        'name': name,
                        'id': elem_id,
                    })
                except Exception:
                    pass
        except Exception:
            pass

    # 链接
    try:
        for el in await scope.query_selector_all('a[href]'):
            try:
                if not await el.is_visible():
                    continue
                text = (await el.text_content() or '').strip()[:100]
                href = await el.get_attribute('href') or ''
                raw.append({
                    'tag': 'link',
                    'text': text,
                    'href': href,
                    'id': await el.get_attribute('id') or '',
                })
            except Exception:
                pass
    except Exception:
        pass

    return raw


def _finalize_elements(raw):
    """给原始元素分配稳定 index 并计算 locator，返回元素列表。"""
    out = []
    for idx, e in enumerate(raw, 1):
        strategy, value, backups = _compute_element_locator(
            e.get('tag'),
            e.get('text', ''),
            e.get('id', ''),
            e.get('name', ''),
            e.get('placeholder', ''),
            e.get('href', ''),
        )
        e['index'] = idx
        e['locator'] = {
            'strategy': strategy,
            'value': value,
            'backups': [b for b in backups if b],
        }
        out.append(e)
    return out


_DIALOG_SELECTORS = '.el-dialog,.ant-modal,[role=dialog],.modal,.el-drawer,[class*="dialog"],[class*="modal"]'
_CREATE_KEYWORDS = ('新增', '新建', '创建', '添加', '录入')


async def _find_button_by_text(page, text, contains=False):
    """在页面可见按钮中按文本查找第一个匹配的句柄。"""
    for sel in ['button', '.el-button', '.ant-btn', '[role=button]', 'input[type=submit]']:
        try:
            for el in await page.query_selector_all(sel):
                try:
                    if not await el.is_visible():
                        continue
                    t = (await el.text_content() or '').strip()
                    if (contains and text in t) or (not contains and t == text):
                        return el
                except Exception:
                    pass
        except Exception:
            pass
    return None


async def _close_dialog(page):
    """关闭已打开的对话框：优先点『取消/关闭』，否则 Esc。"""
    for txt in ('取消', '关闭', '取 消', '关 闭', 'Close', '×'):
        try:
            for sel in ['button', '.el-button', '.ant-btn']:
                for el in await page.query_selector_all(sel):
                    if (await el.text_content() or '').strip() == txt:
                        await el.click(timeout=3000)
                        await page.wait_for_timeout(600)
                        return
        except Exception:
            pass
    try:
        await page.keyboard.press('Escape')
        await page.wait_for_timeout(600)
    except Exception:
        pass


async def _discover_dialogs(page, snapshot):
    """点开页面上的『新增/新建/创建』按钮，采集对话框内的表单字段。

    这是第二批 UI 用例生成能产出【完整 CRUD 流】的关键：列表页快照本身
    不含新增/编辑表单字段（它们在点击按钮、弹窗打开后才渲染），若不采集，
    模型只能生成『点开弹窗→断言弹窗可见』这种无业务价值的浅用例。

    采用 best-effort：任一对话框采集失败都不影响整页快照；最多处理 3 个
    创建入口，避免重复点击每行的『新增』。
    """
    # 收集去重后的创建入口文本（按文本去重，最多 3 个）
    texts = []
    for sel in ['button', '.el-button', '.ant-btn', '[role=button]', 'input[type=submit]']:
        try:
            for el in await page.query_selector_all(sel):
                try:
                    if not await el.is_visible():
                        continue
                    t = (await el.text_content() or '').strip()
                    if t and any(k in t for k in _CREATE_KEYWORDS) and t not in texts:
                        texts.append(t)
                except Exception:
                    pass
        except Exception:
            pass
    if not texts:
        return snapshot

    dialogs = []
    for t in texts[:3]:
        el = await _find_button_by_text(page, t, contains=False)
        if el is None:
            el = await _find_button_by_text(page, t, contains=True)
        if el is None:
            continue
        orig_url = page.url
        try:
            await el.click(timeout=5000)
            await page.wait_for_timeout(1200)

            # 定位对话框容器；未找到则退化为整页（可能是独立路由的创建页）
            dlg = None
            for ds in _DIALOG_SELECTORS.split(','):
                try:
                    for h in await page.query_selector_all(ds.strip()):
                        if await h.is_visible():
                            dlg = h
                            break
                except Exception:
                    pass
                if dlg:
                    break
            if dlg is None:
                try:
                    await page.wait_for_selector('input:visible', timeout=3000)
                except Exception:
                    pass
                dlg = page

            form_els = [e for e in await _collect_interactive_elements(dlg)
                        if e.get('tag') in ('input', 'button', 'link')]
            if form_els:
                dialogs.append({'name': t, 'elements': _finalize_elements(form_els)})

            # 关闭对话框 / 回到原页
            await _close_dialog(page)
            if page.url != orig_url:
                await page.goto(orig_url, wait_until='domcontentloaded', timeout=20000)
                await page.wait_for_timeout(800)
        except Exception as exc:
            logger.debug('采集对话框(%s)失败：%s', t, exc)
            try:
                await page.keyboard.press('Escape')
                await page.wait_for_timeout(500)
                if page.url != orig_url:
                    await page.goto(orig_url, wait_until='domcontentloaded', timeout=20000)
                    await page.wait_for_timeout(800)
            except Exception:
                pass

    if dialogs:
        snapshot['dialogs'] = dialogs
    return snapshot


# 业务语义 query 白名单（2026-11-23）：财务审批的状态常写在 ?status=pending 里，
# 这是状态流转的直接证据，规范化 page_id 时必须保留；只脱敏纯数字 ID 与追踪参数。
_BUSINESS_QUERY_KEYS = {'status', 'type', 'tab', 'mode', 'step', 'action', 'state', 'category'}
_TRACKING_QUERY_KEYS = {'timestamp', 't', '_t', 'random', 'nonce', 'r'}


def _normalize_page_id(url: str) -> str:
    """规范化页面标识：保留业务语义 query，脱敏纯数字 ID 段与追踪参数。

    例：
      /finance/ledger?status=pending&t=123  → /finance/ledger?status=pending
      /finance/ledger/12345                 → /finance/ledger/{id}
    """
    try:
        parsed = urlparse(url or '')
        path = parsed.path or '/'
        # 脱敏纯数字路径段（通常是不稳定的业务主键）
        path = '/'.join('{id}' if seg.isdigit() else seg for seg in path.split('/'))
        pairs = parse_qsl(parsed.query, keep_blank_values=False)
        kept = []
        for k, v in pairs:
            if k.lower() in _TRACKING_QUERY_KEYS:
                continue
            if k.lower() in _BUSINESS_QUERY_KEYS:
                kept.append(f'{k}={v}')
            elif v.isdigit() and len(v) > 4:
                kept.append(f'{k}={{id}}')
            else:
                kept.append(f'{k}={v}')
        return path + ('?' + '&'.join(kept) if kept else '')
    except Exception:
        return url or ''


async def _capture_page_snapshot(page):
    """采集当前页面的可交互元素快照。

    每个元素除基础属性外，额外计算：
    - index：页面内稳定序号（供生成阶段让 LLM 用 element_ref 精确引用）
    - locator：稳定定位器元组 {strategy, value, backups}，供生成阶段
               get_or_create Element 并绑定到用例步骤（解决"无锚点用例"问题）

    2026-11-23 业务深度优化扩展（均向后兼容，旧字段不变）：
    - page_id：规范化页面标识（保业务 query、脱敏纯数字 ID）
    - outbound_links：点击前后 URL 变化感知的出边（由调用方回填）
    - form_fields：从 elements 派生的表单字段摘要（给业务模型提取用）

    Returns: {url, page_id, title, elements, form_fields, outbound_links, ...}
    """
    snapshot = {
        'url': page.url,
        'page_id': _normalize_page_id(page.url),
        'title': '',
        'elements': [],
        'form_fields': [],
        'outbound_links': [],
    }

    try:
        snapshot['title'] = await page.title()
    except Exception:
        pass

    # 采集整页可交互元素（含稳定 index + locator）
    elements = _finalize_elements(await _collect_interactive_elements(page))
    snapshot['elements'] = elements
    # 表单字段摘要：只保留生成业务模型需要的字段，避免把 locator 等噪音塞进 prompt
    snapshot['form_fields'] = [
        {k: e.get(k, '') for k in ('tag', 'type', 'placeholder', 'name', 'id', 'text')}
        for e in elements if e.get('tag') == 'input'
    ]

    # 尝试点开『新增/新建/创建』按钮，采集对话框内的表单字段
    # （供生成完整 CRUD 流；best-effort，失败不影响整页快照）
    try:
        snapshot = await _discover_dialogs(page, snapshot)
    except Exception as exc:
        logger.debug('采集对话框表单失败（不影响页面快照）：%s', exc)

    return snapshot


# 页内可交互元素采集（纯 DOM 读，不点开弹窗、不点击任何东西）。
# 与 _collect_interactive_elements 的差异：只用 page.evaluate，不依赖
# query_selector_all / is_visible / text_content 等 Playwright 专有 API，
# 因此对 browser-use 的 Page（AI 探索模式）同样可用——AI 模式无法预知 Agent
# 会打开哪些页面，只能在每步结束后就地采集当前页 DOM。
_PAGE_ELEMENTS_JS = r"""
() => {
  const out = [];
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (!r || r.width <= 0 || r.height <= 0) return false;
    const st = window.getComputedStyle(el);
    if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
    return parseFloat(st.opacity || '1') > 0;
  };
  document.querySelectorAll('button,[role=button],.el-button,.ant-btn,input[type=submit]').forEach((el) => {
    if (!visible(el)) return;
    out.push({tag: 'button', text: (el.textContent || '').trim().slice(0, 100), id: el.id || ''});
  });
  document.querySelectorAll('input:not([type=hidden]),textarea,select').forEach((el) => {
    if (!visible(el)) return;
    out.push({
      tag: 'input',
      type: el.getAttribute('type') || (el.tagName || '').toLowerCase(),
      placeholder: el.getAttribute('placeholder') || '',
      name: el.getAttribute('name') || '',
      id: el.id || '',
    });
  });
  document.querySelectorAll('a[href]').forEach((el) => {
    if (!visible(el)) return;
    out.push({
      tag: 'link',
      text: (el.textContent || '').trim().slice(0, 100),
      href: el.getAttribute('href') || '',
      id: el.id || '',
    });
  });
  return out;
}
"""


def _parse_evaluate_result(raw):
    """归一 page.evaluate 的返回：Playwright 直接给 list，browser-use 给 JSON 字符串。"""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            logger.warning('页面元素采集返回无法解析的字符串：%s', raw[:120])
            return []
        return parsed if isinstance(parsed, list) else []
    return []


async def _read_page_identity(page):
    """读取当前页 url/title，兼容 Playwright 与 browser-use 两套 Page API。

    Playwright:  ``page.url``（属性）/ ``await page.title()``
    browser-use: ``await page.get_url()`` / ``await page.get_title()``
    """
    url = ''
    for getter in ('get_url', 'url'):
        try:
            val = getattr(page, getter)
            url = await val() if callable(val) else (val or '')
        except Exception:
            continue
        if url:
            break

    title = ''
    for getter in ('get_title', 'title'):
        try:
            val = getattr(page, getter)
            title = await val() if callable(val) else (val or '')
        except Exception:
            continue
        if title:
            break

    return str(url or ''), str(title or '')


def _static_outbound_links(url: str, elements):
    """从 `<a href>` 派生静态出边（AI 探索模式不点击，无 URL 变化观测）。

    2026-11-23 修复：此前只有 manual 链路的 _interact_page 会产生
    outbound_links，ai_explore 链路（财务系统用的就是它）快照该字段恒空，
    导致页面图 0 条流转边、跨页业务流用例 0 条。侧边栏导航链接（如
    `/finance/ledger`）虽是 JS 路由，但 href 真实存在，可零成本聚合出页面图。

    格式与 _interact_page 的观测出边保持一致，供 build_business_model_from_snapshots 消费。
    """
    links = []
    source_page = _normalize_page_id(url)
    for el in elements or []:
        if not isinstance(el, dict) or el.get('tag') != 'link':
            continue
        href = str(el.get('href') or '').strip()
        if not href or href.startswith('#') or href.lower().startswith('javascript:'):
            continue
        try:
            target = urljoin(url, href)
        except Exception:
            continue
        to_page = _normalize_page_id(target)
        if not to_page or to_page == source_page:
            continue
        text = str(el.get('text') or '').strip()[:40]
        links.append({
            'from': source_page,
            'to': to_page,
            'trigger': f'link [{text}]' if text else 'link',
            'element_index': el.get('index'),
            'observed_url_change': False,
        })
    return links


async def capture_page_snapshot_js(page, max_elements: int = 400):
    """采集当前页面快照——纯 ``page.evaluate`` 实现（AI 探索模式用）。

    与 :func:`_capture_page_snapshot` 的差异：
    1. 只依赖 ``page.evaluate``，Playwright Page 与 browser-use Page 均支持；
    2. **不调用 _discover_dialogs**：它靠点击页面上的「新增/新建」按钮来渲染弹窗
       表单，而 AI 模式下 Agent 正在自主操作同一页面，我们的点击会污染它的操作
       序列与推理上下文。

    元素属性与 locator 计算完全复用 manual 模式的 ``_finalize_elements``，
    保证两条链路产出的快照结构一致（Stage3.5 UI 用例生成只认这一种结构）。

    2026-11-23：补齐 page_id / form_fields / outbound_links，与 manual 链路
    产出同构（此前 AI 链路缺这三个字段，导致页面图为空）。

    Returns: {url, page_id, title, elements, form_fields, outbound_links, ...}
    """
    raw = _parse_evaluate_result(await page.evaluate(_PAGE_ELEMENTS_JS))
    items = [dict(e) for e in raw if isinstance(e, dict)]
    if max_elements and len(items) > max_elements:
        items = items[:max_elements]
    url, title = await _read_page_identity(page)
    elements = _finalize_elements(items)
    return {
        'url': url,
        'page_id': _normalize_page_id(url),
        'title': title,
        'elements': elements,
        # 表单字段摘要：与 manual 链路同口径（只留 input 的业务属性）
        'form_fields': [
            {k: e.get(k, '') for k in ('tag', 'type', 'placeholder', 'name', 'id', 'text')}
            for e in elements if e.get('tag') == 'input'
        ],
        # 静态出边：从导航 href 派生（AI 模式不点击，无 URL 变化观测）
        'outbound_links': _static_outbound_links(url, elements),
    }


# ──────────────────────────────────────────────
# 核心探索函数
# ──────────────────────────────────────────────

def _resolve_explore_sites(target_url: str, config: dict) -> list:
    """解析本次探索要遍历的站点列表：target_url + domains 中的完整 URL。

    domains 同时承担两个角色（2026-10-15 明确）：
    1. 流量白名单——_build_allow_domains 只取 hostname；
    2. **遍历目标**——带 scheme 的完整 URL（如用户把测试环境
       http://192.168.2.68:6089/ 填进 domains）视为"也要遍历的站点"。
       只采流量不遍历等于白填（用户原话："两个都是有用的"）。
    纯 hostname（如 api.shop.com）只做白名单，不当站点。
    """
    sites = [target_url]
    domains = (config or {}).get('domains') or []
    if isinstance(domains, str):
        domains = [d for d in domains.replace(',', ' ').split() if d]
    for d in domains:
        s = str(d).strip()
        if not s.lower().startswith(('http://', 'https://')):
            continue
        if not any(s.rstrip('/') == x.rstrip('/') for x in sites):
            sites.append(s)
    return sites


def _site_role(site: str, target_url: str) -> str:
    """站点角色：'page' = 页面站点（只出页面快照），'api' = 接口站点（接口采集目标）。

    2026-10-19 用户明确要求「**接口只认测试环境，原型站只出页面快照**」：
    - `target_url`（原型/展示站）是**页面站点**——遍历它的页面产出 UI 用例快照，
      它本身没有后端接口（纯前端原型、数据 mock），拿它当接口采集目标是白费预算；
    - `domains` 里填的完整 URL（如测试环境）才是**接口站点**。

    ⚠️ 角色只影响**判定与归因**，不改变采集行为（两站都照常采流量），
    以免破坏既有 HAR 导入行为。
    """
    if (site or '').rstrip('/') == (target_url or '').rstrip('/'):
        return 'page'
    return 'api'


# 站点角色预算权重：接口站点是采集目标，理应拿大头；页面站点只需够遍历出快照。
# 均分会让「没有接口的原型站」白吃一半预算——实测两站均分 420s 时测试环境只采到
# 34 个业务接口，而单跑给满预算时是 62 个（2026-10-19）。
_SITE_ROLE_WEIGHTS = {'api': 3, 'page': 1}
_SITE_MIN_BUDGET = 60   # 单站保底（秒），避免轮到最后只剩几秒


def _site_budget_share(left: float, roles: list, idx: int) -> int:
    """把剩余预算 `left` 按角色权重分给第 `idx` 个站点，返回该站预算（秒）。

    纯函数，便于单测。规则：
    - 权重按**剩余站点**的角色求和，本站按自己的权重切一块；
    - 前面的站点没花完的时间自然回流（每次都用剩余时间重算），
      故接口站排在后面也不会被浪费；
    - 不足保底时给 `_SITE_MIN_BUDGET`，避免「只剩 3 秒」的站点等于没跑。
    """
    if idx >= len(roles):
        return _SITE_MIN_BUDGET
    total_weight = sum(_SITE_ROLE_WEIGHTS.get(r, 1) for r in roles[idx:]) or 1
    weight = _SITE_ROLE_WEIGHTS.get(roles[idx], 1)
    return max(_SITE_MIN_BUDGET, int(left * weight / total_weight))


async def _need_site_navigation(page, site_url: str) -> bool:
    """判断是否需要硬导航到 site_url（False = 保留当前落地页继续遍历）。

    2026-10-15 事故修复：SPA 登录后必须保留落地页。
    实测原型站（一体数字化管理平台）：登录态只存内存，localStorage /
    sessionStorage 全空，登录后落在 /console 老板视角工作台；一旦
    page.goto(target_url) 整页刷新，路由守卫立即把页面打回 /login，
    表现为"打开原型登录页后就关闭浏览器、什么都没遍历"。
    判据（任一不满足才导航）：
      1. 当前页主机与站点主机一致（跨站必须导航）；
      2. 当前页不是登录页（路径不含 login）；
      3. 当前页没有可见的密码输入框。
    """
    from urllib.parse import urlparse as _up
    try:
        cur = page.url or ''
    except Exception:
        return True
    try:
        if _up(cur).hostname != _up(site_url).hostname:
            return True
        if 'login' in (_up(cur).path or '').lower():
            return True
        pwd = await page.query_selector('input[type=password]')
        if pwd is not None:
            try:
                if await pwd.is_visible():
                    return True
            except Exception:
                return True
    except Exception:
        return True
    return False


async def _traverse_site_pages(page, site_url: str, ctx: dict) -> int:
    """单站点遍历：首页快照+交互，随后 SPA 菜单深度遍历（手风琴两阶段 / 逐轮提取）。

    2026-10-15 从 explore_site 内联逻辑原样抽取（多站点支持）：行为与原实现
    完全一致，仅两处参数化——
    - 预算：ctx['explore_start'] + ctx['explore_deadline']（站点级，单调时钟）；
    - 去重：ctx['visited_urls'] / ctx['visited_keys'] 为**站点内**集合
      （不同站点出现相同路径是不同页面，不跨站去重）。

    ctx 需含：target_url(忽略，用 site_url), visited_urls, visited_keys,
              page_snapshots, max_pages, max_interactions, max_depth,
              explore_start, explore_deadline, menu_expand_selectors,
              menu_expand_by_keywords, accordion_override(None=自动检测)

    Returns: 本站访问的页面数
    """
    target_url = site_url
    visited_urls = ctx['visited_urls']

    logger.info(
        '开始站点遍历：%s（max_pages=%d, max_interactions=%d, 本站预算=%ds）',
        target_url, ctx['max_pages'], ctx['max_interactions'], ctx['explore_deadline'],
    )

    visited_keys = ctx['visited_keys']
    page_snapshots = ctx['page_snapshots']
    max_pages = ctx['max_pages']
    max_interactions = ctx['max_interactions']
    max_depth = ctx['max_depth']
    explore_start = ctx['explore_start']
    explore_deadline = ctx['explore_deadline']
    menu_expand_selectors = ctx.get('menu_expand_selectors') or []
    menu_expand_by_keywords = bool(ctx.get('menu_expand_by_keywords'))

    # 首页（2026-10-15 修复：登录后的 SPA 落地页必须保留，禁止无条件硬导航）
    # 原型站登录态纯内存存储：硬 goto(target_url) 会整页刷新 → 路由守卫打回
    # /login → 20 轮提取不到菜单、预算全废。只有"确实还在登录页/跨站/空白页"
    # 时才导航。
    if await _need_site_navigation(page, site_url):
        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2000)
            logger.info('站点首页加载完成：%s', target_url)
        except Exception as exc:
            logger.warning(f'站点首页加载异常: {exc}')
    else:
        logger.info(
            '保留登录后落地页（跳过整页刷新以保住 SPA 登录态）：%s', page.url,
        )

    # 提前初始化 visited_urls：登录后可能从 target_url 重定向到 /index 等落地页，
    # 两者都纳入，避免首页被重复采集或后续"首页"菜单被当成新页面。
    visited_urls.add(_normalize_url(target_url))
    visited_urls.add(_normalize_url(page.url))

    # 首页快照 + 交互
    snapshot = await _capture_page_snapshot(page)
    page_snapshots.append(snapshot)
    await _interact_page(page, max_interactions)

    # P2：首页交互可能跳转到新页面（如"查看全部"按钮），纳入 visited + 快照
    _after_interact = _normalize_url(page.url)
    if _after_interact not in visited_urls:
        visited_urls.add(_after_interact)
        _snap2 = await _capture_page_snapshot(page)
        page_snapshots.append(_snap2)

    # SPA 深度遍历：逐个点击菜单项触发客户端路由跳转。关键修复：
    # 1) Element Plus 等 SPA 菜单项没有 href，必须用 click() 触发 Vue Router 跳转，
    #    原 BFS 依赖 href 导致遍历止于首页（仅采到 1 个快照）。
    # 2) 导航成功后【留在当前页】继续提取菜单（懒加载菜单进入业务页后才展开，
    #    回首页会导致菜单折叠、丢失新菜单项），直到无新页面或达上限。
    visited_keys = ctx['visited_keys']
    safety = 0
    max_iter = max(max_depth * max_pages, max_pages * 3)

    # ── 手风琴(unique-opened)菜单：同时只能展开一个子菜单 ──
    # "先全展开再统一采集"结构性失效，必须走"枚举队列 → 逐个访问"两阶段遍历。
    _accordion_cfg = ctx.get('accordion_override')
    if _accordion_cfg is None:
        accordion = await _detect_accordion(page)
    else:
        accordion = bool(_accordion_cfg)
    if accordion:
        logger.info('检测到手风琴(unique-opened)菜单，启用两阶段队列遍历（站点 %s）', target_url)
        _queue = await _enumerate_menu_tree(page)
        await _traverse_accordion_menu(page, _queue, {
            'target_url': target_url,
            'visited_urls': visited_urls,
            'visited_keys': visited_keys,
            'page_snapshots': page_snapshots,
            'max_pages': max_pages,
            'max_interactions': max_interactions,
            'explore_start': explore_start,
            'explore_deadline': explore_deadline,
        })

    # 手风琴已由两阶段遍历处理完毕，此处跳过。
    # 用 (not accordion) 门控而非重构整块 while，确保非手风琴系统行为完全不变。
    while (not accordion) and len(visited_urls) < max_pages and safety < max_iter:
        safety += 1
        if time.monotonic() - explore_start > explore_deadline:
            logger.warning(
                '站点 %s 探索超过 %ds 安全上限，提前结束遍历（已访问 %d 页）',
                target_url, explore_deadline, len(visited_urls),
            )
            break
        try:
            items = await _extract_nav_items(
                page,
                expand_selectors=menu_expand_selectors,
                expand_by_keywords=menu_expand_by_keywords,
            )
        except Exception as exc:
            logger.warning(f'第 {safety} 轮提取菜单失败，2s 后重试: {exc}')
            await page.wait_for_timeout(2000)
            continue
        logger.debug('提取到 %d 个可导航菜单项', len(items))
        if not items:
            logger.warning('第 %d 轮未提取到菜单项，2s 后重试', safety)
            await page.wait_for_timeout(2000)
            continue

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
                logger.debug(f"导航失败，跳过 {item.get('text')}: {exc}")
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
            # 2026-11-23：交互中捕获的 URL 变化出边回填到刚落的快照，
            # 供后续页面图聚合生成跨页业务流用例（无点击路径时为空，不阻断）
            outbound = []
            ic = await _interact_page(page, max_interactions, outbound_links=outbound)
            if outbound:
                snap['outbound_links'] = outbound
            logger.info(
                '已访问页面 %d/%d: %s (导航方式=%s, 交互 %d 次, 累计快照 %d)',
                len(visited_urls), max_pages, cur,
                'goto' if item.get('href') else 'click', ic, len(page_snapshots),
            )

            # P0 关键修复：不再 goto(target_url) 回首页（懒加载侧边栏进入业务页后
            # 菜单才展开，回首页会折叠丢失新菜单项）。href 导航（page.goto）不依赖
            # 元素句柄，可连续处理后续 href 项，在当前页一次性覆盖全部叶子菜单；
            # click 导航（SPA 无 href 项）后句柄失效，break 由下一轮重新提取菜单。
            if not item.get('href'):
                break

    logger.info(
        '站点 %s 遍历结束：访问 %d 个页面，采集 %d 个页面快照',
        target_url, len(visited_urls), len(page_snapshots),
    )
    return len(visited_urls)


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
            - max_pages: 最大页面数（默认 20）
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

    # 菜单展开增强（P1）：可选自定义折叠菜单选择器 + 父级语义词兜底
    menu_expand_selectors = config.get('menu_expand_selectors') or []
    if isinstance(menu_expand_selectors, str):
        menu_expand_selectors = [s.strip() for s in menu_expand_selectors.split(',') if s.strip()]
    menu_expand_by_keywords = bool(config.get('menu_expand_by_keywords', False))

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

        # ── 登录失败的真实原因（2026-10-19）──
        # 教训 #0：登录失败后上层只会看到「0 请求」，而服务端其实**明明白白**
        # 回了原因（实测 RuoYi 类系统：`{"code":500,"msg":"密码输入错误1次"}`）。
        # 不把它捞出来，人就会被引去查"站点不可达/验证码/选择器"，反复试错
        # 还可能触发账号锁定（该系统真的会按次计数）。
        login_hints: list = []
        login_results: list = []   # 服务端登录响应判定（权威，见 _verify_login）

        def _on_login_response(resp):
            u = (resp.url or '').lower()
            if not any(k in u for k in ('login', 'signin', 'sign-in', 'auth',
                                        'session', 'captcha')):
                return

            async def _read():
                try:
                    body = await resp.text()
                except Exception:  # noqa: BLE001
                    return
                try:
                    data = json.loads(body)
                except Exception:  # noqa: BLE001
                    return
                if not isinstance(data, dict):
                    return
                code = data.get('code')
                msg = data.get('msg') or data.get('message') or data.get('error')
                if code is None:
                    return          # 解析不出 code 就不判定，交回启发式
                ok = str(code) in ('200', '0')
                login_results.append({'ok': ok, 'code': code, 'msg': msg})
                if msg and not ok:
                    login_hints.append(f'{msg}（服务端 code={code}）')

            try:
                asyncio.get_running_loop().create_task(_read())
            except Exception:  # noqa: BLE001
                pass

        page.on('request', _on_request)
        page.on('response', _on_response)
        page.on('response', _on_login_response)

        login_success = False
        login_detected = False

        # ── 登录（首站 target_url）──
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
                    await asyncio.sleep(_LOGIN_HINT_WAIT)
                    login_success = await _verify_login(
                        page, target_url, login_results)
                    if not login_success:
                        raise RuntimeError(
                            '登录失败：已提交登录表单，但校验未通过。'
                            + (f'服务端返回原因：{"；".join(login_hints)}。'
                               if login_hints else '')
                            + '请核对流水线配置里的账号/密码'
                            + ('，或补充登录表单的 CSS 选择器（用户名/密码/提交按钮）'
                               if not login_selectors else '')
                            + '。'
                        )
                else:
                    # 启发式/选择器均未能完成登录动作 → fail-hard
                    await asyncio.sleep(_LOGIN_HINT_WAIT)
                    raise RuntimeError(
                        '登录失败：无法定位或操作登录表单元素。'
                        + (f'服务端返回原因：{"；".join(login_hints)}。'
                           if login_hints else '')
                        + '请在流水线配置中提供登录表单的 CSS 选择器'
                        '（用户名/密码/提交按钮），或检查目标系统登录页结构。'
                    )
            except RuntimeError:
                raise
            except Exception as exc:
                raise RuntimeError(f'登录过程异常：{exc}') from exc

        # 探索总预算（秒，单调时钟）：per-run 可通过 api_scan.explore_deadline 覆盖
        # （默认 900s）；深度菜单树需抬高到 1800s。多站点时按剩余站点数均分。
        explore_deadline = int(config.get('explore_deadline', 900))
        # ── 多站点遍历（target_url + domains 中的完整 URL，如测试环境）──
        # 2026-10-15：用户把测试环境地址填进 domains，只采流量不遍历等于白填。
        # 首站登录已 fail-hard 完成；后续站 best-effort 登录（失败仅告警，
        # 以未登录状态继续采公开流量——辅助站点不阻断主流程）。
        sites = _resolve_explore_sites(target_url, config)
        roles = [_site_role(s, target_url) for s in sites]
        if len(sites) > 1:
            logger.info('本次探索覆盖 %d 个站点：%s（角色 %s）',
                        len(sites), sites, roles)
        global_deadline_ts = time.monotonic() + explore_deadline
        site_reports: list = []
        for idx, site in enumerate(sites):
            site_login_ok = False   # 首站用 login_success，后续站用本轮结果
            now = time.monotonic()
            left = global_deadline_ts - now
            if left <= 0:
                logger.warning('探索预算已用尽，跳过剩余站点：%s', sites[idx:])
                break
            # 剩余时间按角色权重分配：接口站点拿大头（原型站没接口，给它再多
            # 也换不来请求，只会挤占测试环境）。单站超时不挤占后续站。
            share = _site_budget_share(left, roles, idx)
            if len(sites) > 1:
                logger.info('站点 %d/%d %s（%s）分得预算 %ds，剩余 %.0fs',
                            idx + 1, len(sites), site, roles[idx], share, left)

            if idx > 0:
                site_login_ok = False
                try:
                    if login_selectors:
                        await _login_with_selectors(
                            page, site, account, password, login_selectors,
                        )
                        site_login_ok = True
                    elif account or password:
                        site_login_ok = await _login_heuristic(
                            page, site, account, password,
                        )
                except Exception as exc:
                    logger.warning(f'站点 {site} 登录异常（继续未登录探索）: {exc}')
                append_stage_log_fn = config.get('_log_fn')
                if site_login_ok:
                    logger.info('站点 %s 登录成功', site)
                    if append_stage_log_fn:
                        append_stage_log_fn(f'站点 {site} 登录成功', 'info')
                else:
                    logger.warning(
                        f'站点 {site} 未能完成登录，以未登录状态继续探索'
                        f'（仅采集公开接口）'
                    )
                    if append_stage_log_fn:
                        append_stage_log_fn(
                            f'站点 {site} 未登录，仅采集公开接口', 'warning')

            mark_req = len(captured)
            mark_snap = len(page_snapshots)
            await _traverse_site_pages(page, site, {
                'target_url': site,
                'visited_urls': set(),
                'visited_keys': set(),
                'page_snapshots': page_snapshots,
                'max_pages': max_pages,
                'max_interactions': max_interactions,
                'max_depth': max_depth,
                'explore_start': now,
                'explore_deadline': share,
                'menu_expand_selectors': menu_expand_selectors,
                'menu_expand_by_keywords': menu_expand_by_keywords,
                'accordion_override': config.get('accordion_menu'),
            })
            # 逐站明细：0 产出时用于归因（哪一站没采到）。
            # role 区分「页面站点」与「接口站点」——两者失败的处置不同。
            site_reports.append({
                'url': site,
                'role': roles[idx],
                'request_count': len(captured) - mark_req,
                'snapshot_count': len(page_snapshots) - mark_snap,
                'login': bool(site_login_ok) if idx > 0 else bool(login_success),
                'budget': share,
            })
            logger.info('站点 %d/%d 完成：%s（%s）→ %d 请求 / %d 快照',
                        idx + 1, len(sites), site, site_reports[-1]['role'],
                        site_reports[-1]['request_count'],
                        site_reports[-1]['snapshot_count'])

        logger.info(
            '全部站点遍历结束：共采集 %d 个页面快照，捕获 %d 个 API 请求',
            len(page_snapshots), len(captured),
        )
        exported_storage_state = await context.storage_state()
        await browser.close()

    har = {"log": {"entries": [_to_har_entry(s) for s in captured]}}

    # 接口站点（role='api'）的请求数：接口采集的真正目标。
    # 没有接口站点时（用户只填了 target_url）回退到总数，保持向后兼容。
    api_reports = [r for r in site_reports if r.get('role') == 'api']
    api_request_count = (
        sum(r['request_count'] for r in api_reports)
        if api_reports else len(captured)
    )

    return {
        "har": har,
        "login_detected": login_detected,
        "login_success": login_success,
        "auth_headers": sorted(auth_headers),
        "request_count": len(captured),
        # 接口只认测试环境（2026-10-19）：原型站只出页面快照，不担接口指标
        "api_request_count": api_request_count,
        "site_reports": site_reports,
        "storage_state": exported_storage_state,
        "page_snapshots": page_snapshots,
        "explorer_patch": EXPLORER_PATCH_VERSION,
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

    # 页面快照由 capture_traffic_ai 的 on_step_end 钩子随 Agent 步进采集
    # （2026-10-16 修复：旧实现硬编码 []，导致 Stage3.5 永不触发、UI 用例恒为 0）。
    result.setdefault('page_snapshots', [])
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
