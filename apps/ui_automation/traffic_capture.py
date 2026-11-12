"""浏览器流量采集器（AI 流水线 Phase 2 · 接口扫描）

驱动浏览器带着账号密码把站点跑一遍，拦截全部 XHR/fetch 请求（含登录/鉴权端点），
聚合为 HAR `log.entries` 结构，供 `HarImporter.import_data` 落库。

设计要点（对齐 `docs/AI流水线_Phase2详细设计.md` v2.3）：
- websocket 默认排除（落库 request_type 硬编码 HTTP，见 api_testing/importers/base.py）。
- 登录为 best-effort（D1 策略）：instruction 承载选择器提示 > 占位符/标签启发式 > 常见 id/class。
- 失败不阻断：验证码 / 选择器不匹配时仍收公开接口。
- 仅采集 XHR/fetch，域名过滤在采集器侧完成（hybrid 策略：显式 domains 允许名单优先，
  否则回退 target_url 注册域 eTLD+1，保留跨子域真实接口、丢弃第三方噪声）。
- 凭据（account/password）仅运行时使用，不在此模块内落库。
"""

import asyncio
import logging
from urllib.parse import urlparse, parse_qsl

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# 纯函数（无需浏览器，可直接单测）
# ──────────────────────────────────────────────

def _looks_like_api(url: str) -> bool:
    """启发式判断 URL 是否为 API 端点（resource_type 不可靠时的兜底）。"""
    p = urlparse(url)
    path = (p.path or '').lower()
    api_markers = ('/rest/', '/graphql', '/v1/', '/v2/', '/v3/')
    return '/api/' in path or any(seg in path for seg in api_markers)


def _normalize_url(url: str) -> str:
    """规整 URL 用于去重：去掉 fragment、统一 scheme 大小写。"""
    try:
        p = urlparse(url)
        return f"{p.scheme.lower()}://{p.netloc.lower()}{p.path}"
    except Exception as exc:
        logger.debug("URL 规整失败，原样返回: %s", exc)
        return url


# 常见两段式顶级域（注册域需取最后 3 段）
_MULTI_PART_TLDS = {
    'co.uk', 'org.uk', 'ac.uk', 'gov.uk', 'me.uk',
    'com.cn', 'org.cn', 'net.cn', 'gov.cn', 'edu.cn', 'com.tw', 'org.tw',
    'co.jp', 'or.jp', 'ne.jp', 'com.br', 'com.au', 'co.nz', 'com.hk',
}


def _registrable_domain(hostname: str) -> str:
    """提取注册域（eTLD+1），用于未显式提供 domains 时的兜底过滤。

    例：'api.shop.com' -> 'shop.com'；'www.a.b.com.cn' -> 'b.com.cn'；
    IP 地址原样返回。
    """
    if not hostname:
        return ""
    host = hostname.split(':')[0].lower().strip('.')
    if not host:
        return ""
    # IP 地址（纯数字点分或含冒号）
    if ':' in host or host.replace('.', '').isdigit():
        return host
    parts = host.split('.')
    if len(parts) <= 2:
        return host
    last_two = '.'.join(parts[-2:])
    if last_two in _MULTI_PART_TLDS:
        return '.'.join(parts[-3:])
    return last_two


def _host_allowed(hostname: str, allow_domains: set) -> bool:
    """判断请求 host 是否落在允许集合内（含子域匹配）。

    allow_domains 为空表示不限制（理论上不会发生，capture 总会构造兜底）。
    """
    if not allow_domains:
        return True
    if not hostname:
        return False
    host = hostname.split(':')[0].lower().strip('.')
    for base in allow_domains:
        b = base.split(':')[0].lower().strip('.')
        if not b:
            continue
        if host == b or host.endswith('.' + b):
            return True
    return False


def _build_allow_domains(domains, target_url: str) -> set:
    """构造允许域名（base domain）集合，实现 hybrid 域名过滤策略。

    - 显式 domains 优先：用户意图最准，保留跨子域真实接口（www 与 api 分离）。
    - **target_url 的注册域始终并入**：用户可能把 domains 填成别的站点
      （2026-10-14 事故：domains 填了 192.168.2.68:6089，而 target 是
      192.168.2.33:1236），只认 domains 会把目标站自己的请求全部拦掉，
      Agent 也被 allowed_domains 挡住，最终采集 0 个请求。
    - domains 为空时回退到 target_url 的注册域 eTLD+1：保留 api.shop.com，
      丢弃 google-analytics.com / cdn.jsdelivr.net 等第三方噪声。
    """
    result = set()
    if domains:
        # 容错：domains 可能误传为逗号/空格分隔字符串（序列化器未强制 list 类型）
        if isinstance(domains, str):
            domains = [d for d in domains.replace(',', ' ').split() if d]
        for d in domains:
            if not d:
                continue
            # 归一化：用户常把完整 URL 填进 domains（"http://192.168.2.68:6089/"），
            # 原样入库会和 hostname 永远匹配不上（2026-10-14 事故现场）。
            # 只提取 hostname，**不做 eTLD+1 降级**——用户显式列出 api.shop.com 时，
            # 意图就是只放行该子域，不能擅自放宽到整个 shop.com。
            s = str(d).strip().lower()
            if '://' in s:
                try:
                    s = urlparse(s).hostname or s
                except Exception:
                    pass
            s = s.split(':')[0].strip('.')
            if s:
                result.add(s)

    try:
        host = urlparse(target_url).hostname or ""
    except Exception as exc:
        logger.debug("解析 target_url 主机名失败: %s", exc)
        host = ""
    if host:
        reg = _registrable_domain(host)
        if reg:
            result.add(reg)
    return result


def _to_har_entry(snapshot: dict) -> dict:
    """把一次请求快照转为 HAR entry 结构（对齐 HarImporter.parse 契约）。

    snapshot 字段：method, url, headers(dict), post_data(str|None),
    query(list of (name,value)), status(int|None), resource_type(str)
    """
    request = {
        "url": snapshot.get("url", ""),
        "method": snapshot.get("method", "GET"),
        "headers": [{"name": k, "value": v} for k, v in (snapshot.get("headers") or {}).items()],
        "queryString": [{"name": n, "value": v} for n, v in (snapshot.get("query") or [])],
        "postData": None,
    }
    post_data = snapshot.get("post_data")
    if post_data:
        # 简单判定 json vs form：以 { 开头视为 json
        if post_data.strip().startswith("{"):
            request["postData"] = {
                "mimeType": "application/json",
                "text": post_data,
            }
        else:
            params = []
            try:
                for n, v in parse_qsl(post_data, keep_blank_values=True):
                    params.append({"name": n, "value": v})
            except Exception as exc:
                logger.debug("解析表单 post_data 失败: %s", exc)
                params = []
            request["postData"] = {
                "mimeType": "application/x-www-form-urlencoded",
                "params": params,
                "text": post_data,
            }

    response = {"status": snapshot.get("status") or 200}
    return {"request": request, "response": response}


# ──────────────────────────────────────────────
# 浏览器采集（Playwright，懒导入避免无浏览器环境崩）
# ──────────────────────────────────────────────

async def _do_login(page, account: str, password: str, instruction: str, target_url: str) -> bool:
    """D1 best-effort 登录。返回是否检测到登录动作（不保证成功）。"""
    if not account and not password:
        return False
    try:
        # 选择器优先级：① instruction 结构化提示 ② 占位符/标签 ③ 常见 id/class
        username_sel = None
        password_sel = None
        submit_sel = None
        if instruction:
            try:
                import json as _json
                hints = _json.loads(instruction) if instruction.strip().startswith("{") else {}
                username_sel = hints.get("username_sel")
                password_sel = hints.get("password_sel")
                submit_sel = hints.get("submit_sel")
            except Exception:
                hints = {}

        await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)

        if not username_sel:
            try:
                await page.get_by_placeholder("用户名").fill(account)
                username_sel = "placeholder:用户名"
            except Exception as exc:
                logger.debug("登录注入选择器启发式失败: %s", exc)
        if not username_sel:
            try:
                await page.get_by_placeholder("账号").fill(account)
                username_sel = "placeholder:账号"
            except Exception as exc:
                logger.debug("登录注入选择器启发式失败: %s", exc)
        if not username_sel:
            try:
                await page.locator("#username, #account, #user, input[name=username], input[name=account]").first.fill(account)
                username_sel = "common:id/class"
            except Exception as exc:
                logger.debug("登录注入选择器启发式失败: %s", exc)

        if not password_sel:
            try:
                await page.get_by_placeholder("密码").fill(password)
                password_sel = "placeholder:密码"
            except Exception as exc:
                logger.debug("登录注入选择器启发式失败: %s", exc)
        if not password_sel:
            try:
                await page.locator("#password, #pwd, input[name=password]").first.fill(password)
                password_sel = "common:id/class"
            except Exception as exc:
                logger.debug("登录注入选择器启发式失败: %s", exc)

        if username_sel and password_sel:
            if submit_sel:
                await page.locator(submit_sel).first.click(timeout=10000)
            else:
                # 尝试多种提交按钮选择器（覆盖 Element Plus "登 录" 带空格、原生 button[type=submit] 等）
                _submit_attempts = [
                    lambda: page.locator('button[type=submit]'),
                    lambda: page.locator('.el-button--primary'),
                    lambda: page.get_by_role("button", name="登录"),
                    lambda: page.get_by_role("button", name="登 录"),  # Element Plus letter-spacing
                    lambda: page.get_by_role("button", name="Login"),
                    lambda: page.locator('button:not([disabled])'),  # 最后兜底
                ]
                clicked = False
                for attempt in _submit_attempts:
                    try:
                        btn = attempt()
                        await btn.first.click(timeout=5000)
                        clicked = True
                        break
                    except Exception:
                        continue
                if not clicked:
                    raise RuntimeError('无法定位登录提交按钮')
            # 等待登录后跳转 / 令牌落地
            await page.wait_for_timeout(2000)
            return True
    except Exception as exc:
        logger.warning(f"登录注入失败（best-effort，继续收公开接口）: {exc}")
    return False


async def _crawl(page, target_url: str, options: dict):
    """确定性 BFS 遍历同域链接，期间持续采集（采集由 page.on 回调完成）。"""
    max_depth = int(options.get("max_depth", 2))
    max_requests = int(options.get("max_requests", 200))
    # 简单遍历：访问落地页 + 同域 <a> 链接，深度受限
    try:
        await page.goto(target_url, wait_until="networkidle", timeout=30000)
    except Exception as exc:
        logger.warning(f"首屏加载异常: {exc}")
        return

    depth = 0
    visited = {_normalize_url(target_url)}
    frontier = [target_url]
    from urllib.parse import urljoin
    base_host = urlparse(target_url).netloc.lower()
    while frontier and depth < max_depth:
        next_frontier = []
        for url in frontier:
            try:
                await page.goto(url, wait_until="networkidle", timeout=20000)
            except Exception as exc:
                logger.debug("爬取页面导航失败，跳过 %s: %s", url, exc)
                continue
            try:
                links = await page.eval_on_selector_all(
                    "a[href]", "els => els.map(e => e.href)"
                )
            except Exception as exc:
                logger.debug("提取页面链接失败: %s", exc)
                links = []
            for link in links:
                try:
                    abs_link = urljoin(url, link)
                except Exception as exc:
                    logger.debug("拼接链接失败，跳过 %s: %s", link, exc)
                    continue
                if urlparse(abs_link).netloc.lower() != base_host:
                    continue
                norm = _normalize_url(abs_link)
                if norm in visited:
                    continue
                visited.add(norm)
                next_frontier.append(abs_link)
                if len(visited) >= max_requests:
                    break
            if len(visited) >= max_requests:
                break
        frontier = next_frontier
        depth += 1


async def capture_traffic(
    target_url: str,
    account: str = "",
    password: str = "",
    instruction: str = "",
    options: dict = None,
    domains: list = None,
    storage_state: dict = None,
) -> dict:
    """采集目标站在登录态下的全部 XHR/fetch 流量，返回 HAR 结构。

    若传入 storage_state（浏览器登录态，cookies/localStorage），则直接恢复会话并跳过
    best-effort 登录，实现免密重跑（P3-1 闭环）。

    Returns:
        {
          "har": {"log": {"entries": [...]}},
          "login_detected": bool,
          "auth_headers": [...],     # 去敏后的鉴权头名
          "request_count": int,
          "storage_state": {...},     # 登录态，供后续复用（不入库明文密码）
        }
    """
    options = options or {}
    captured = []
    auth_headers = set()
    login_detected = False
    # hybrid 域名过滤：显式 domains 优先，否则回退 target_url 注册域 eTLD+1
    allow_domains = _build_allow_domains(domains, target_url)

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

        def _on_request(req):
            # 域名过滤：丢弃第三方 host（CDN/analytics/OAuth 等噪声）
            hostname = urlparse(req.url).hostname or ""
            if not _host_allowed(hostname, allow_domains):
                return
            rt = req.resource_type
            if rt in ('xhr', 'fetch') or (rt == 'websocket' and _looks_like_api(req.url)):
                # 同步回调内无法 await，直接记录同步可取得的信息
                headers = {}
                try:
                    headers = dict(req.headers)
                except Exception as exc:
                    logger.debug("读取请求头失败，跳过: %s", exc)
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
            # 把响应状态码回填到对应请求快照
            for snap in captured:
                if snap["url"] == resp.url and snap["status"] is None:
                    snap["status"] = resp.status
                    break

        page.on('request', _on_request)
        page.on('response', _on_response)

        # 登录注入（D1 best-effort）；若已通过 storage_state 恢复登录态则跳过
        if storage_state:
            login_detected = True
        elif account or password:
            login_detected = await _do_login(page, account, password, instruction, target_url)

        # 遍历采集
        try:
            await asyncio.wait_for(
                _crawl(page, target_url, options),
                timeout=options.get('timeout', 180),
            )
        except asyncio.TimeoutError:
            logger.warning("采集超时，返回已收集流量")
        except Exception as exc:
            logger.warning(f"采集过程异常（返回已收集流量）: {exc}")

        storage_state = await context.storage_state()
        await browser.close()

    har = {"log": {"entries": [_to_har_entry(s) for s in captured]}}
    return {
        "har": har,
        "login_detected": login_detected,
        "auth_headers": sorted(auth_headers),
        "request_count": len(captured),
        "storage_state": storage_state,
    }


def _safe_post_data(req) -> str:
    # 注意：Playwright 的 `Request.post_data` 是 property（非 method），
    # 调用 req.post_data() 会抛 TypeError 被下面 except 吞掉 → 请求体静默丢失。
    try:
        data = req.post_data
        return data or ""
    except Exception as exc:
        logger.debug("读取请求体失败: %s", exc)
        return ""


def capture_traffic_sync(
    target_url: str,
    account: str = "",
    password: str = "",
    instruction: str = "",
    options: dict = None,
    domains: list = None,
    storage_state: dict = None,
) -> dict:
    """同步包装：供同步 Celery 任务（run_phase1）调用。"""
    return asyncio.run(
        capture_traffic(target_url, account, password, instruction, options, domains, storage_state)
    )
