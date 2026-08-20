"""browser-use AI 智能探索采集（AI 流水线 Phase 3 · 接口扫描新模式）

在 api_scan.explore_mode == 'ai_explore' 时使用。由 browser-use Agent 自主导航目标站点，
借助 BrowserProfile.record_har_path 原生录制流量，再经 hybrid 域名过滤后落入与 manual 模式
相同的 HAR→入库链路。

设计要点：
- browser_use 懒导入：未安装 / 无可用 LLM 配置时抛 BrowserUseUnavailable，由 pipeline 捕获并
  best-effort 跳过（需求/用例/评审阶段已完成，不因浏览器失败而整体失败）。
- LLM 来自 AIServiceConfig（role='explore' 优先，否则 'description'，取激活者），经
  browser_use.llm.ChatOpenAI 构造 OpenAI 兼容端点。
- 域名过滤在采集器侧完成（hybrid 策略，复用 traffic_capture._host_allowed）。
- 凭据（account/password）仅运行时使用；登录经 session 当前页面注入（best-effort）。
- storage_state 经 session.export_storage_state() 回传，供后续复用（P3-1 闭环）。
"""

import asyncio
import json
import logging
import os
import tempfile
from urllib.parse import urlparse

from .traffic_capture import _build_allow_domains, _host_allowed, _do_login

logger = logging.getLogger(__name__)


class BrowserUseUnavailable(RuntimeError):
    """browser-use 或所需 LLM 配置不可用，无法执行 AI 探索。"""


DEFAULT_GOAL = (
    "自主探索该网站：优先完成账号登录（若需要），并尽可能触发核心业务接口的调用，"
    "包括浏览列表、搜索、查看详情、提交表单、翻页等交互，以尽可能多地覆盖后端 API 请求。"
    "注意：不要删除或提交任何不可逆的重要数据。"
)


def _build_agent_llm():
    """从 AIServiceConfig 构造 browser-use 可用的 LLM（OpenAI 兼容端点）。

    Returns: browser_use.llm.ChatOpenAI 实例
    Raises: BrowserUseUnavailable 若无激活配置或 api_key 为空
    """
    from apps.api_testing.models import AIServiceConfig

    cfg = (AIServiceConfig.objects
           .filter(is_active=True, role__in=('explore', 'description'))
           .order_by('id').first())
    if not cfg or not cfg.api_key:
        raise BrowserUseUnavailable(
            'AI 探索缺少可用的 AIServiceConfig（role=explore/description）或 api_key 为空'
        )

    from browser_use.llm import ChatOpenAI

    return ChatOpenAI(
        model=cfg.model_name,
        api_key=cfg.api_key,
        base_url=cfg.base_url,
        temperature=0.2,
    )


async def capture_traffic_ai(
    target_url: str,
    account: str = "",
    password: str = "",
    goal: str = "",
    options: dict = None,
    domains=None,
    storage_state: dict = None,
    instruction: str = "",
) -> dict:
    """用 browser-use Agent 自主探索目标站并录制流量，返回与 manual 模式同构的 HAR dict。

    若传入 storage_state（浏览器登录态），则经 BrowserProfile 恢复会话并跳过 best-effort
    登录，实现免密重跑（P3-1 闭环）。

    Returns:
        {
          "har": {"log": {"entries": [...]}},
          "login_detected": bool,
          "auth_headers": [...],
          "request_count": int,
          "storage_state": {...},
          "explore_mode": "ai_explore",
        }
    Raises: BrowserUseUnavailable / 其他运行时错误
    """
    options = options or {}

    # 懒导入：未安装 browser_use 时给出清晰错误
    try:
        from browser_use.agent.service import Agent
        from browser_use.browser.profile import BrowserProfile
        from browser_use.browser.session import BrowserSession
    except ImportError as exc:  # pragma: no cover - 依赖缺失
        raise BrowserUseUnavailable(f'browser-use 未安装：{exc}')

    allow_domains = _build_allow_domains(domains, target_url)

    # 临时 HAR 录制文件（由 BrowserProfile.record_har_path 驱动 Playwright 写入）
    har_fd, har_path = tempfile.mkstemp(prefix='bu_har_', suffix='.har')
    os.close(har_fd)

    profile = BrowserProfile(
        headless=True,
        disable_security=True,
        args=['--disable-blink-features=AutomationControlled'],
        # 限制 Agent 导航范围（探索阶段仍可能触发第三方请求，HAR 侧再过滤）
        allowed_domains=list(allow_domains) or None,
        record_har_path=har_path,
        record_har_content='attach',
        storage_state=storage_state,
    )
    session = BrowserSession(browser_profile=profile)
    login_detected = False
    exported_storage_state = None
    try:
        await session.start()

        # best-effort 登录（在 Agent 接管前注入登录态）；若已通过 storage_state 恢复则跳过
        if storage_state:
            login_detected = True
        elif account or password:
            try:
                page = await session.get_current_page()
                login_detected = await _do_login(page, account, password, instruction, target_url)
            except Exception as exc:
                logger.warning(f'ai_explore 登录注入失败（best-effort）: {exc}')

        llm = _build_agent_llm()
        agent = Agent(
            task=goal or DEFAULT_GOAL,
            llm=llm,
            browser_session=session,
            use_vision=False,
            max_failures=3,
        )
        max_steps = int(options.get('max_steps', 30))
        await agent.run(max_steps=max_steps)

        try:
            exported_storage_state = await session.export_storage_state()
        except Exception as exc:
            logger.warning(f'ai_explore 导出 storage_state 失败: {exc}')
    finally:
        try:
            await session.stop()
        except Exception as exc:
            logger.debug("ai_explore 关闭浏览器会话失败（忽略）: %s", exc)

    # 读取录制 HAR → 按域名过滤 → 转成与 manual 同构的 har dict
    har = _read_and_filter_recorded_har(har_path, allow_domains)
    try:
        os.remove(har_path)
    except OSError:
        pass

    # 去敏统计鉴权头名
    auth_headers = set()
    for entry in har.get('log', {}).get('entries', []):
        for h in entry.get('request', {}).get('headers', []):
            if isinstance(h, dict) and h.get('name', '').lower() in ('authorization', 'cookie', 'set-cookie'):
                auth_headers.add(h['name'].lower())

    return {
        'har': har,
        'login_detected': login_detected,
        'auth_headers': sorted(auth_headers),
        'request_count': len(har.get('log', {}).get('entries', [])),
        'storage_state': exported_storage_state,
        'explore_mode': 'ai_explore',
    }


def _read_and_filter_recorded_har(har_path: str, allow_domains: set) -> dict:
    """读取 Playwright 录制的 HAR，按 hybrid 域名过滤后返回标准 HAR dict。"""
    try:
        with open(har_path, 'r', encoding='utf-8') as f:
            recorded = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f'读取 browser-use 录制的 HAR 失败: {exc}')
        return {'log': {'entries': []}}

    entries = recorded.get('log', {}).get('entries', [])
    kept = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = entry.get('request', {}).get('url', '')
        host = urlparse(url).hostname or ''
        if not _host_allowed(host, allow_domains):
            continue
        kept.append(entry)
    return {'log': {'entries': kept, 'pages': recorded.get('log', {}).get('pages', [])}}


def capture_traffic_ai_sync(
    target_url: str,
    account: str = "",
    password: str = "",
    goal: str = "",
    options: dict = None,
    domains=None,
    storage_state: dict = None,
    instruction: str = "",
) -> dict:
    """同步包装：供同步 Celery 任务 run_phase1 调用。"""
    return asyncio.run(
        capture_traffic_ai(target_url, account, password, goal, options, domains, storage_state, instruction)
    )
