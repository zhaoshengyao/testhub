"""browser-use AI 智能探索采集（AI 流水线 Phase 3 · 接口扫描新模式）

在 api_scan.explore_mode == 'ai_explore' 时使用。由 browser-use Agent 自主导航目标站点，
流量经 **CDP Network 域自采集**（_CdpTrafficRecorder），再按 hybrid 域名过滤后落入与
manual 模式相同的 HAR→入库链路。

设计要点：
- browser_use 懒导入：未安装 / 无可用 LLM 配置 / LLM 端点预检不通时抛 BrowserUseUnavailable。
  按用户铁律「失败不降级」，pipeline 会 _fail_run 并中断流水线，不会静默产出空结果。
- LLM 来自 AIServiceConfig（role='explore' 优先，否则 'description'，取激活者），经
  browser_use.llm.ChatOpenAI 构造 OpenAI 兼容端点。
- **流量采集不依赖 record_har_path**：browser_use 0.10.1 的 BrowserProfile.record_har_path
  只有参数声明、无任何消费方，录出的 HAR 永远是空文件（2026-10-14 事故：Agent 逛了 13 分钟、
  踩到 25+ 接口，HAR 读取却报 "Expecting value: line 1 column 1"，采集 0 请求）。改为在根
  CDP client 上订阅 Network.requestWillBeSent/responseReceived，并对每个新 session 主动
  Network.enable（新标签页默认不开 Network）。
- **建 Agent 前必做 LLM 预检**（_preflight_llm）：共享网关在上游饱和时回 403、
  限流时回 429，饱和窗口远超 browser-use 自带重试窗口（~13s）。预检用长退避先扛抖动，
  扛不过就带真实根因硬错。0 产出时再用 AgentHistoryList 归因（_agent_llm_failure_hint），
  避免把「网关拒绝服务」误报成「站点不可达 / 登录态失效」（2026-10-16 事故）。
- **页面快照随 Agent 步进采集**（Agent.run 的 on_step_end 钩子 → site_explorer.
  capture_page_snapshot_js）：按 URL 去重、封顶 _MAX_AI_SNAPSHOTS。此前 ai_explore
  恒不产快照，Stage3.5（UI 用例生成）永不触发（2026-10-16 修复）。
- 域名过滤在采集器侧完成（hybrid 策略，复用 traffic_capture._host_allowed）。
- 凭据（account/password）仅运行时使用；登录经 session 当前页面注入（best-effort）。
- BrowserProfile.keep_alive=True：Agent.run() 收尾时 close() 只在不 keep_alive 时才 kill
  浏览器。不设它，agent 一结束 CDP 就被 reset，export_storage_state 必报
  "Root CDP client not initialized"（2026-10-14 事故：免密重跑链路断）。finally 里
  自行 kill()，不会泄漏浏览器进程。
"""

import asyncio
import contextlib
import json
import logging
import re
from urllib.parse import parse_qsl, urlparse

from asgiref.sync import sync_to_async

from .traffic_capture import (
    _build_allow_domains,
    _host_allowed,
    _looks_like_api,
    _to_har_entry,
)

logger = logging.getLogger(__name__)


class BrowserUseUnavailable(RuntimeError):
    """browser-use 或所需 LLM 配置不可用，无法执行 AI 探索。"""


DEFAULT_GOAL = (
    "自主探索该网站：优先完成账号登录（若需要），并尽可能触发核心业务接口的调用，"
    "包括浏览列表、搜索、查看详情、提交表单、翻页等交互，以尽可能多地覆盖后端 API 请求。"
    "注意：不要删除或提交任何不可逆的重要数据。"
)

# 页面快照上限（AI 模式随 Agent 步进采集，按 URL 去重后的封顶值）。
# 每个快照在 Stage3.5 都会触发一次 writer LLM 调用，必须设上限防失控。
_MAX_AI_SNAPSHOTS = 60


class _CdpTrafficRecorder:
    """CDP Network 域流量采集器（2026-10-15，替代已失效的 record_har_path）。

    挂在 BrowserSession 的**根 CDP client** 上，覆盖所有 session（含 agent 新开的
    标签页——Target.attachedToTarget 里补 Network.enable，因为 browser-use 只给
    Page 对象用过会话开 Network）。过滤与落盘契约与 manual 模式完全一致：
    - 过滤：_host_allowed（hybrid 白名单）+ 资源类型（xhr/fetch，websocket 需 _looks_like_api）；
    - 输出：经 traffic_capture._to_har_entry 转成 HarImporter 认识的 HAR entries。

    重定向：同一 requestId 会多次触发 requestWillBeSent（带 redirectResponse），
    **保留首次**（应用真正请求的原始 URL），后续跳转不重复记。
    """

    # 与 manual 模式（site_explorer._on_request）保持一致的资源类型过滤
    _KEEP_TYPES = {'xhr', 'fetch'}
    _WS_TYPE = 'websocket'

    def __init__(self, allow_domains):
        self._allow_domains = allow_domains or set()
        self._entries = {}  # requestId -> 快照 dict（字段同 manual 模式 captured）
        self._cdp_client = None

    # ── 挂载 ──
    def attach(self, cdp_client) -> None:
        """在根 CDP client 上注册事件处理器（幂等）。

        ⚠️ **禁止注册 ``Target.attachedToTarget``**（2026-10-16 事故）。

        曾用它给 agent 新开的标签页补开 Network 域。但该注册会让新 target 在
        ``Target.createTarget`` 返回后**立即从 browser-use 的 SessionManager 中消失**
        （实测：``Failed to set viewport for new tab <id>: Target ... not found``），
        于是 ``on_SwitchTabEvent`` 抛 ValueError、``on_NavigateToUrlEvent`` 的
        ``assert agent_focus_target_id == target_id`` 失败 ⇒ **Agent 一切跨站导航
        （navigate 且 new_tab=True）被整条否决**。

        真实后果：流水线 Step 29 模型输出
        ``navigate: url: http://<测试环境>/, new_tab: True``（LLM 通识认为跨站该开新页），
        导航即失败；30 步预算此时已耗尽 29 步，测试环境从未打开 ⇒ **接口采集恒为 0**。

        二分复现见 ``debug_scripts/smoke_new_tab_repro.py``：
        裸 session ✅ ／ 仅挂 Network ✅ ／ 仅挂 ``Target.attachedToTarget`` ❌

        代价：agent 自行新开的标签页不再自动开 Network（采不到那里的流量）。
        已由 ``_force_same_tab_navigation()`` 强制 Agent 在当前标签页内导航兜底。
        """
        self._cdp_client = cdp_client
        cdp_client.register.Network.requestWillBeSent(self._on_request)
        cdp_client.register.Network.responseReceived(self._on_response)
        cdp_client.register.Network.loadingFailed(self._on_failed)

    # ── CDP 事件处理器（签名由 cdp_use 约定：handler(params, session_id)）──
    #
    # ⚠️⚠️ 铁律：CDP 事件处理器里**绝对不能 await 任何 CDP send**。
    # cdp_use 的收发**共用唯一循环** ``Client._handle_messages()``：::
    #
    #     raw = await self.ws.recv()
    #     ...
    #     handled = await self._event_registry.handle_event(method, params, session_id)
    #
    # 而 ``send_raw()`` 发完消息后 ``return await future``，该 future **只能**由
    # 同一个循环的 ``ws.recv()`` 分支来 ``set_result``。若 handler 内 await send：
    # 「接收循环等 handler 返回」与「handler 等接收循环兑现 future」互相等待 ⇒
    # **双向永久死锁**，且不抛异常、不超时、无任何日志。
    #
    # 2026-10-15 事故：流水线卡在 55%「浏览器探索中」1 小时，worker 与浏览器都活着、
    # 浏览器停在 about:blank（`page.goto` 的第一行 `_ensure_session()` 里
    # `Target.attachToTarget` 触发本事件的瞬间即死锁，URL 都没来得及变）。
    #
    # 正确姿势：用 ``asyncio.create_task`` 把 send 甩出去——handler 立即返回，
    # 接收循环解锁，随后该任务发出的 Network.enable 才能拿到响应。
    #
    # 注：本采集器现已**不注册任何 Target 域处理器**（见 attach 的告警），
    # 但上述铁律对任何将来新增的 CDP 事件处理器依然成立。
    def _should_keep(self, url: str, resource_type: str) -> bool:
        host = urlparse(url).hostname or ''
        if not _host_allowed(host, self._allow_domains):
            return False
        rt = (resource_type or '').lower()
        if rt in self._KEEP_TYPES:
            return True
        return rt == self._WS_TYPE and _looks_like_api(url)

    def _on_request(self, params, session_id=None):
        params = params or {}
        request_id = params.get('requestId')
        if not request_id or request_id in self._entries:
            return  # 重定向后续跳转不重复记录（保留首次原始 URL）
        request = params.get('request') or {}
        url = request.get('url', '')
        if not self._should_keep(url, params.get('type', '')):
            return
        headers = {}
        for h in request.get('headers') or []:
            if not isinstance(h, dict):
                continue
            name = h.get('name') or ''
            # 跳过 HTTP/2 伪头（:method/:authority 等），与 Playwright 视图对齐
            if not name or name.startswith(':'):
                continue
            headers[name] = h.get('value', '')
        self._entries[request_id] = {
            'method': (request.get('method') or 'GET').upper(),
            'url': url,
            'headers': headers,
            'post_data': request.get('postData'),
            'query': parse_qsl(urlparse(url).query),
            'resource_type': (params.get('type') or '').lower(),
            'status': None,
        }

    def _on_response(self, params, session_id=None):
        params = params or {}
        entry = self._entries.get(params.get('requestId'))
        if entry is None:
            return
        response = params.get('response') or {}
        status = response.get('status')
        if isinstance(status, int):
            entry['status'] = status

    def _on_failed(self, params, session_id=None):
        # 请求失败时状态留空（与 manual 模式一致：status=None 也照常入库）
        return

    # ── 输出 ──
    def to_har(self) -> dict:
        """转成与 manual 模式同构的 HAR dict（供 HarImporter 消费）。"""
        return {'log': {'entries': [_to_har_entry(s) for s in self._entries.values()]}}

    @property
    def request_count(self) -> int:
        return len(self._entries)


# ── 阶段超时护栏 ──
# 2026-10-15 事故：探索段某个 await 永久挂死后，run 卡在 55% 一小时无人知
# （worker/浏览器都活着、无日志无异常）。此后每个 await 段落都必须有上界，
# 把「永久挂死」降级为「有界失败」。
_START_TIMEOUT = 90.0     # 浏览器启动 + CDP 就绪
_GET_PAGE_TIMEOUT = 60.0  # 取会话当前页面
_LOGIN_TIMEOUT = 180.0    # best-effort 登录注入（含页面加载）
_EXPORT_TIMEOUT = 60.0    # 导出 storage_state
# 总预算到期后给 Agent 的取消宽限：到点不响应取消就放弃等待、直接杀浏览器。
# 没有它，卡死的 Agent 会把 wait_for 一起拖住（实测悬挂 9.6 小时）。
_CANCEL_GRACE = 30.0

# ── LLM 网关预检（2026-10-16 事故）──
# 共享网关 192.168.2.10:3000 在上游饱和时对请求回 **403**、限流时回 **429**，
# 饱和窗口可达数十秒。browser-use 自带的重试窗口只有 ~13s（0.4s→7s 退避），
# 越不过这个窗口 → agent 在 Step 1 就连败 max_failures 次被判死，**从未导航到
# 任何站点**（浏览器停在 about:blank），最终 0 请求；而上层 fail-hard 把原因写成
# 「采集链路异常 / 登录态失效 / 目标站点不可达」，**完全误导**。
# 对策：建 Agent 前先花一个极小请求确认端点真的可用，并用比 browser-use 长得多的
# 退避先扛抖动；扛不过去就带着真实错误硬错（符合用户铁律「失败不降级」）。
# 2026-11-19 实测：饱和窗口可达 **3.5 分钟以上**（17:41:55→17:45:28 连续 16 次
# 全 403），原先 4 次 × (5/15/30s) 总共只等约 95s，必然扛不过 → 两条站点全挂。
# 现拉到 6 分钟级别；单次预检自身的 SDK 内部重试（~13s）会叠加上去。
_LLM_PREFLIGHT_ATTEMPTS = 7
_LLM_PREFLIGHT_BACKOFF = (10.0, 20.0, 30.0, 45.0, 60.0, 60.0)  # 长度 = attempts-1
_LLM_PREFLIGHT_TIMEOUT = 60.0               # 单次预检请求上界

# Agent 每一步都要调 LLM，同一把 key 还会被 writer/reviewer/接口分析共用，
# 所以「网关饱和」必须在**每次调用**上扛住，不能只在建 Agent 前预检一次。
_LLM_CALL_BACKOFF = (5.0, 15.0, 30.0, 45.0, 60.0)  # 累计 ~155s + 每轮 SDK 内部 ~13s

#: 视为「可恢复的网关侧故障」的 HTTP 状态：403=上游饱和，429=限流，5xx=网关异常
_RETRYABLE_LLM_STATUS = frozenset({403, 429, 500, 502, 503, 504})
#: 视为「配置错/不可恢复」，预检立刻失败（重试只会白等）
_FATAL_LLM_STATUS = frozenset({400, 401, 404})


def _llm_error_status(exc) -> int | None:
    """从 browser-use / openai 的异常里挖出真实 HTTP 状态码。

    browser-use 把 `APIConnectionError` 一律包成 `ModelProviderError`（默认
    status_code=502），而网关在回 403 之后直接断连接时，httpx 读 body 失败 →
    openai 抛 APIConnectionError → 最终文案变成 `Connection error.`，
    **真实原因（403 饱和）被吞掉**。所以这里同时看属性与 `__cause__` 链。
    """
    seen = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        code = getattr(cur, 'status_code', None)
        if not isinstance(code, int):
            code = getattr(cur, 'status', None)
        # 502 是 ModelProviderError 的默认值，不能当作「网关真的回了 502」
        if isinstance(code, int) and 400 <= code <= 599:
            if code == 502 and type(cur).__name__ == 'ModelProviderError':
                msg = str(cur)
                if 'connection' in msg.lower():
                    return None
            return code
        cur = getattr(cur, '__cause__', None) or getattr(cur, '__context__', None)

    # 兜底：有些包装层只把状态码写进 message（如 `HTTP 403 Forbidden`、
    # `Error code: 429`），不带任何属性。
    text = str(exc)
    for pat in (r'(?:error code|status code|http)[\s:：]*([45]\d\d)\b',
                r'\b([45]\d\d)\s+(?:forbidden|too many requests|bad gateway|'
                r'service unavailable|gateway timeout|unauthorized|not found)\b'):
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            return int(m.group(1))
    return None


def _is_retryable_llm_error(exc) -> bool:
    """该 LLM 异常是否值得退避重试（网关饱和/限流/连接抖动）。"""
    status = _llm_error_status(exc)
    if status in _RETRYABLE_LLM_STATUS:
        return True
    if status in _FATAL_LLM_STATUS:
        return False
    text = f'{type(exc).__name__}: {exc}'.lower()
    if 'failed to parse structured output' in text:
        return False  # 结构化输出解析失败：重试同样会失败，别空耗
    return any(m in text for m in (
        'connection error', 'connection reset', 'timed out', 'timeout',
        'rate limit', 'too many requests', 'temporarily unavailable',
    ))


def _describe_llm_error(exc) -> str:
    """把异常翻译成「人话」，让用户能分清饱和/限流/配置错。"""
    status = _llm_error_status(exc)
    if status == 403:
        return 'HTTP 403（网关上游渠道饱和）'
    if status == 429:
        return 'HTTP 429（触发网关限流）'
    if status == 401:
        return 'HTTP 401（api_key 无效或已过期）'
    if status == 404:
        return 'HTTP 404（模型名或 base_url 路径不对，检查是否缺 /v1）'
    if status in (400,):
        return f'HTTP {status}（请求被网关拒绝，检查模型名/参数）'
    if status and 500 <= status <= 599:
        return f'HTTP {status}（网关内部错误）'
    if status:
        return f'HTTP {status}'
    text = f'{type(exc).__name__}: {exc}'
    if 'connection error' in text.lower():
        return '连接被中断（网关在返回响应头后断开，通常是饱和期的表现）'
    return text[:160]


def _is_cdp_connection_dead(exc) -> bool:
    """判断异常是否表示 CDP websocket 已断（浏览器进程崩溃/连接被关）。

    实测文案：`websockets.exceptions.ConnectionClosedError: no close frame
    received or sent`。这类错误一旦出现，后续每一步 CDP 调用都会失败，最终
    表现为「0 请求 / 极少快照」——必须和「站点本来就没接口」区分开（教训 #0）。
    """
    text = f'{type(exc).__name__}: {exc}'
    markers = ('ConnectionClosed', 'no close frame', 'connection is closed',
               'Target closed', 'browser has been closed')
    return any(m in text for m in markers)


async def _try_export_storage_state(session):
    """尽力导出登录态；失败/超时仅告警返回 None（不炸主流程）。"""
    try:
        state = await asyncio.wait_for(
            session.export_storage_state(), timeout=_EXPORT_TIMEOUT)
        if state and state.get('cookies'):
            return state
        return state or None
    except asyncio.TimeoutError:
        logger.warning(f'导出 storage_state 超时（{_EXPORT_TIMEOUT}s），跳过')
        return None
    except Exception as exc:
        logger.warning(f'导出 storage_state 失败: {exc}')
        return None


def _build_ai_explore_task(target_url: str, goal: str = "", account: str = "",
                           extra_domains=None) -> str:
    """组装 AI 探索的任务文本。

    ⚠️ 必须显式带上 ``target_url``：2026-10-14 事故中 goal 为空、直接用了
    DEFAULT_GOAL，文案是「自主探索该网站」——**没有任何具体网址**，模型只能自己猜目标，
    实测依次访问知乎 / Reddit / GitHub / 百度 / 维基百科，全被 allowed_domains 拦下，
    2 分半后采集 0 个请求、0 个接口，整条流水线只产出需求阶段的功能用例。

    ``extra_domains``：用户显式配置的限定域名。它**不只是流量过滤器，更是探索范围**——
    典型场景：target_url 是原型地址（如 192.168.2.33:1236），domains 填的是测试环境地址
    （如 192.168.2.68:6089），两个都要采接口。只写在白名单里、不告诉模型，模型永远不会
    主动过去，domains 配置就白填了（2026-10-14 用户反馈的两个地址「都是有用的」）。

    密码**不**进 task：browser-use 会把 task 原文打进日志，避免凭据落盘。
    """
    parts = [f'目标网站（必须从这里开始）：{target_url}']

    # 导航方式约束（2026-10-16）：模型会自然输出 ``new_tab=True``（"跨站该开新页"
    # 的通识），而本环境下新标签页的流量采集不到、且历史上有导航失败事故。
    # 代码层已强制同标签页（``_force_same_tab_navigation``），这里再声明一次，
    # 免得模型把步数浪费在"开新页失败 → 重试"上。
    parts.append(
        '导航约束：所有跳转都在**当前标签页**内完成（navigate 时 new_tab 必须为 false），'
        '不要打开新标签页或新窗口。'
    )

    # 归一化用户显式配置的域名：补 scheme、去重，保证模型拿到可直接跳转的 URL。
    # 容错：domains 可能误传为逗号/空格分隔字符串（序列化器未强制 list 类型）
    if isinstance(extra_domains, str):
        extra_domains = [d for d in extra_domains.replace(',', ' ').split() if d]
    allowed_extra = []
    for d in (extra_domains or []):
        s = str(d).strip()
        if not s:
            continue
        if '://' not in s:
            s = 'http://' + s
        if s not in allowed_extra:
            allowed_extra.append(s)
    if allowed_extra:
        parts.append(
            '以下地址同样在采集范围内（如测试环境），它们的接口请求同样需要采集：'
            + '、'.join(allowed_extra)
            + '。请为**每个站点**都留出足够步数：先逐个站点完成基本探索'
              '（登录 → 进入主页面 → 触发列表/搜索/详情等会调接口的操作），再回头深入。'
              '不要把全部步数耗在第一个站点上——实测曾在原型站用掉 29/30 步，'
              '导致测试环境一步都没走到，接口采集为 0。'
        )
    else:
        parts.append('探索范围仅限该站及其子域，不要访问无关网站。')

    if account:
        parts.append(f'该站点需要登录，账号：{account}（密码已由系统预填；'
                     '若当前未登录，请自行完成登录后再继续探索）')
    parts.append(goal or DEFAULT_GOAL)
    return '\n'.join(parts)


@contextlib.contextmanager
def _force_same_tab_navigation():
    """强制 browser-use 的 navigate 走当前标签页（``new_tab`` 一律置 False）。

    2026-10-16 事故的纵深防御：
    1. 模型会主动输出 ``new_tab: True``（LLM 通识：跨站应开新标签页），实测必现；
    2. 本环境下新标签页的流量**不会**被采集器覆盖（``attach`` 已不再注册 Target 域
       处理器），开了就是静默丢流量；
    3. 同标签页导航语义更简单，也不会把 agent 焦点留在别的 tab 上。

    实现要点：
    - ``on_NavigateToUrlEvent`` 是在 ``BrowserSession.model_post_init`` 里经
      ``BaseWatchdog.attach_handler_to_session(self, ..., self.on_NavigateToUrlEvent)``
      绑定的，**绑定发生在实例构造时**。因此"构造前 patch 类属性 → 构造后立即还原"
      可让补丁只作用于本次 session，不污染同进程其它 browser-use 用法
      （如 Stage 1 的 ai_base 浏览器代理）。
    - 补丁函数**必须命名**为 ``on_NavigateToUrlEvent``：browser-use 会断言
      ``handler.__name__`` 以 ``on_`` 开头且以事件类型结尾，改名即注册失败
      （pydantic ValidationError: Handler ... must start with "on_"）。
    """
    from browser_use.browser.session import BrowserSession

    original = BrowserSession.on_NavigateToUrlEvent

    async def on_NavigateToUrlEvent(self, event):  # noqa: N802 - 必须匹配事件名
        if getattr(event, 'new_tab', False):
            logger.debug('ai_explore：new_tab=True 强制改为同标签页导航 %s',
                         getattr(event, 'url', ''))
            event.new_tab = False
        return await original(self, event)

    BrowserSession.on_NavigateToUrlEvent = on_NavigateToUrlEvent
    try:
        yield
    finally:
        BrowserSession.on_NavigateToUrlEvent = original


def _resilient_chat_openai_cls():
    """返回「带长退避重试」的 ChatOpenAI 子类（惰性创建，避免模块导入即拉 browser-use）。

    为什么必须包一层：ai_explore 的 Agent 每一步都要问一次模型，而网关饱和窗口
    是**分钟级**、browser-use 自带的 ~13s 重试越不过去。只在建 Agent 前预检一次
    不够——预检通过后第 3 步照样会被饱和打断，agent 连败 max_failures 次后放弃，
    上层只看到「0 请求」。所以重试必须落到**每一次 ainvoke** 上。
    """
    from browser_use.llm import ChatOpenAI

    class _ResilientChatOpenAI(ChatOpenAI):
        async def ainvoke(self, messages, output_format=None, **kwargs):
            attempts = len(_LLM_CALL_BACKOFF) + 1
            for attempt in range(1, attempts + 1):
                try:
                    return await super().ainvoke(messages, output_format, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    if attempt >= attempts or not _is_retryable_llm_error(exc):
                        raise
                    delay = _LLM_CALL_BACKOFF[attempt - 1]
                    logger.warning(
                        'ai_explore LLM 调用失败 %d/%d（%s），%.0fs 后重试：%s',
                        attempt, attempts, _describe_llm_error(exc), delay,
                        str(exc)[:160],
                    )
                    await asyncio.sleep(delay)

    return _ResilientChatOpenAI


async def _build_agent_llm(resilient: bool = True):
    """构造 browser-use 可用的 LLM（OpenAI 兼容端点）。

    Args:
        resilient: True —— 返回带长退避重试的子类，供 Agent 每步调用；
            False —— 返回原生 ChatOpenAI，供预检使用（预检自己有退避阶梯，
            两者叠加会变成十几分钟，必须只留一层）。


    配置来源（按优先级）：
    1. ``AIServiceConfig``（role='explore' 或 'description'）—— 接口自动化侧的 AI 服务配置；
    2. **回退** ``AIModelConfig``（role='browser_use_text'）—— AI 配置中心。

    回退是必需的：项目里存在两套并存的 AI 配置体系，而 `AIServiceConfig.ROLE_CHOICES`
    甚至没有 'explore' 这一项。用户在 AI 配置中心配好了 browser_use_text，
    若这里只认第一套，就会报「缺少可用配置」——明明配过 AI 却跑不起来（2026-10-14 事故）。

    注意：本函数在 async event loop（capture_traffic_ai 协程）中被调用，
    必须用 sync_to_async 包裹同步 ORM 查询，否则会触发 Django 的
    SynchronousOnlyOperation（async 上下文禁止同步访问数据库）。

    Returns: browser_use.llm.ChatOpenAI 实例
    Raises: BrowserUseUnavailable 若两套配置都没有可用的激活记录
    """
    from browser_use.llm import ChatOpenAI

    # 与 nl_to_plan 共用同一个权威解析函数，保证规划模型 = 执行模型（P0-3）。
    # 同步 ORM 查询必须用 sync_to_async 包裹（本函数在 async event loop 中调用）。
    cfg = await sync_to_async(_resolve_explore_llm_config_sync)()
    if cfg and cfg.api_key:
        cls = _resilient_chat_openai_cls() if resilient else ChatOpenAI
        return cls(
            model=cfg.model_name,
            api_key=cfg.api_key,
            base_url=cfg.base_url,
            temperature=0.2,
        )

    raise BrowserUseUnavailable(
        'AI 探索缺少可用的 LLM 配置：AIModelConfig(role=browser_use_text) 与 '
        'AIServiceConfig(role=explore/description) 均无激活记录或 api_key 为空。'
        '请在「AI 配置中心」配置 browser_use_text 角色后重试。'
    )


def _resolve_explore_llm_config_sync():
    """同步解析探索用 LLM 配置——探索 Agent 与 nl_to_plan 的唯一权威来源。

    优先级（P0-3 修复）：
      1. AIModelConfig(role=browser_use_text)：用户在「AI 配置中心」为该能力配的专用模型；
      2. AIServiceConfig(role=explore/description)：接口自动化侧旧配置，兼容历史。

    返回对象含 base_url / api_key / model_name 字段（两张表都有），可被
    _build_agent_llm（ChatOpenAI）与 self_heal._call_llm_sync 共同消费，
    保证「规划用的模型」和「执行用的模型」一致。两张表都无可用配置时返回 None。
    """
    try:
        from apps.requirement_analysis.models import AIModelConfig
        cfg = (AIModelConfig.objects
               .filter(is_active=True, role='browser_use_text')
               .order_by('id').first())
        if cfg and cfg.api_key:
            return cfg
    except Exception as e:
        logger.warning(f"⚠️ 解析 AIModelConfig(browser_use_text) 失败: {e}")
    try:
        from apps.api_testing.models import AIServiceConfig
        cfg = (AIServiceConfig.objects
               .filter(is_active=True, role__in=('explore', 'description'))
               .order_by('id').first())
        if cfg and cfg.api_key:
            logger.info(
                'AIModelConfig(browser_use_text) 无可用配置，回退到 '
                f'AIServiceConfig(role={cfg.role}, model={cfg.model_name})'
            )
            return cfg
    except Exception as e:
        logger.warning(f"⚠️ 解析 AIServiceConfig(explore/description) 失败: {e}")
    return None


def _compose_task_description(plan):
    """把结构化计划拼成一段可直接回填到「任务描述」框的自然语言。"""
    parts = [plan.get('goal') or '']
    if plan.get('target_url_hint'):
        parts.append(f"起始 URL：{plan['target_url_hint']}")
    if plan.get('focus_areas'):
        parts.append('关注点：\n' + '\n'.join(f"- {x}" for x in plan['focus_areas']))
    if plan.get('suggested_steps'):
        parts.append('建议步骤：\n' + '\n'.join(f"{i + 1}. {x}" for i, x in enumerate(plan['suggested_steps'])))
    return '\n\n'.join(p for p in parts if p)


def nl_to_plan(nl_text, llm_config=None):
    """P2 自然语言任务入口：把自然语言描述拆成结构化探索计划。

    复用 self_heal._call_llm_sync（OpenAI 兼容 + 重试/退避）。无可用 LLM 或解析失败时
    优雅降级：原样把描述作为 goal 返回，不抛异常。
    """
    text = (nl_text or '').strip()
    _empty = {'goal': text, 'focus_areas': [], 'suggested_steps': [], 'target_url_hint': '', 'raw': nl_text,
              'task_description': text}
    if not text:
        return _empty
    config = llm_config or _resolve_explore_llm_config_sync()
    if config is None:
        return _empty
    prompt = (
        "你是一个 UI 自动化探索测试的计划助手。用户用自然语言描述想要测试的页面或流程，"
        "请拆成一个结构化的探索计划，仅输出如下 JSON（不要额外说明）：\n"
        "{\n"
        '  "goal": "一句话探索目标",\n'
        '  "focus_areas": ["关注点1", "关注点2"],\n'
        '  "suggested_steps": ["步骤1", "步骤2"],\n'
        '  "target_url_hint": "若能从描述推断出的起始 URL，否则空字符串"\n'
        "}\n"
        f"用户描述：{text}\n"
    )
    try:
        from .self_heal import _call_llm_sync
        messages = [
            {'role': 'system', 'content': '你是严谨的测试计划助手，只输出给定 JSON。'},
            {'role': 'user', 'content': prompt},
        ]
        content = _call_llm_sync(config, messages, timeout=120)
    except Exception as e:
        logger.warning(f"⚠️ nl_to_plan LLM 调用失败(降级): {e}")
        return _empty
    if not content:
        return _empty
    try:
        s = content.strip()
        start = s.find('{')
        end = s.rfind('}')
        parsed = json.loads(s[start:end + 1]) if start != -1 and end != -1 else None
    except Exception:
        parsed = None
    if not parsed or not isinstance(parsed, dict):
        return _empty
    plan = {
        'goal': (parsed.get('goal') or text).strip(),
        'focus_areas': parsed.get('focus_areas') or [],
        'suggested_steps': parsed.get('suggested_steps') or [],
        'target_url_hint': parsed.get('target_url_hint') or '',
        'raw': nl_text,
    }
    plan['task_description'] = _compose_task_description(plan)
    return plan


def _llm_endpoint_label(llm) -> str:
    """拼一个可读的端点标识，用于错误信息（不含密钥）。"""
    model = getattr(llm, 'model', '?')
    base = getattr(llm, 'base_url', None) or '?'
    return f'{base}（model={model}）'


async def _preflight_llm(llm) -> None:
    """建 Agent 前确认 LLM 端点真的可用；不可用则 fail-fast。

    为什么必须有：配置「存在」≠ 端点「可用」。共享网关饱和时回 403/429，
    browser-use 的自带重试（~13s 窗口）越不过去，agent 会在第 1 步被判死、
    从未导航，最终 0 请求——而上层把原因误报为「站点不可达/登录态失效」。

    两类错误分开处理：
    - **可恢复**（403 饱和 / 429 限流 / 5xx / 连接中断）：按 10/20/30/45/60/60s
      阶梯重试，总窗口 5 分钟以上（实测饱和窗口可达 3.5 分钟）；
    - **不可恢复**（401 密钥无效、404 模型名/base_url 错、400 参数错）：立刻抛，
      重试只是白等，而且必须让用户马上看到「是配置问题不是网关卡了」。

    Raises: BrowserUseUnavailable（重试耗尽或遇到不可恢复错误）
    """
    from browser_use.llm import UserMessage

    label = _llm_endpoint_label(llm)
    last_exc = None
    for attempt in range(1, _LLM_PREFLIGHT_ATTEMPTS + 1):
        try:
            await asyncio.wait_for(
                llm.ainvoke([UserMessage(content='ping')]),
                timeout=_LLM_PREFLIGHT_TIMEOUT,
            )
            if attempt > 1:
                logger.info('ai_explore LLM 预检第 %d 次恢复可用（%s）', attempt, label)
            return
        except Exception as exc:  # noqa: BLE001 - 任何异常都视为不可用
            last_exc = exc
            summary = _describe_llm_error(exc)
            retryable = _is_retryable_llm_error(exc)
            logger.warning(
                'ai_explore LLM 预检失败 %d/%d（%s）：%s | %s',
                attempt, _LLM_PREFLIGHT_ATTEMPTS, label, summary,
                f'{type(exc).__name__}: {exc}'[:200],
            )
            if not retryable:
                raise BrowserUseUnavailable(
                    f'AI 探索所依赖的 LLM 端点配置有误：{label} → {summary}。'
                    '这类错误重试无效，请到「AI 配置中心」检查 browser_use_text 角色'
                    '的 base_url / model_name / api_key 是否正确（base_url 需以 /v1 结尾）。'
                ) from exc
            if attempt < _LLM_PREFLIGHT_ATTEMPTS:
                await asyncio.sleep(_LLM_PREFLIGHT_BACKOFF[attempt - 1])

    total_wait = int(sum(_LLM_PREFLIGHT_BACKOFF))
    raise BrowserUseUnavailable(
        f'AI 探索所依赖的 LLM 网关不可用（持续）：{label}（连续 {_LLM_PREFLIGHT_ATTEMPTS} 次'
        f'预检、约 {total_wait + 60}s 仍未恢复）。最后一次：'
        f'{_describe_llm_error(last_exc)}。'
        '这是共享网关侧的容量问题（上游饱和回 403 / 触发限流回 429），不是代码或站点问题。'
        '请错峰重试；如需立即出结果，可改用「手动指令探索（Playwright）」模式（不依赖大模型）。'
    )


def _agent_llm_failure_hint(history) -> str:
    """从 AgentHistoryList 中提取「LLM 侧失败」的证据摘要，无证据返回空串。

    用于把两类同样「0 请求」的场景区分开：
    - LLM/网关失败 → agent 根本没开始导航（要给网关相关的报错）；
    - LLM 正常但站点没触发接口 → 交给上层 fail-hard 的通用提示。
    """
    if history is None:
        return ''
    try:
        errs = [e for e in (history.errors() or []) if e]
    except Exception:  # noqa: BLE001 - 兼容不同 browser-use 版本
        return ''
    if not errs:
        return ''
    joined = ' | '.join(str(e) for e in errs)
    markers = (
        'Connection error', 'Failed to get model output', 'Failed to get LLM',
        'LLM', 'Connection', 'timed out', 'timeout', 'Timeout',
        'status code', 'HTTP', ' 400', ' 401', ' 403', ' 429',
        ' 500', ' 502', ' 503', 'Rate limit', 'rate limit',
    )
    if not any(m in joined for m in markers):
        return ''
    return joined[:500]


async def _do_login_browser_use(page, account: str, password: str,
                               instruction: str = "", target_url: str = "") -> bool:
    """browser-use Page 对象的 best-effort 登录（D1）。返回是否尝试过登录。

    ⚠️ 为什么另写一个：browser-use 0.10.x 的 Page 只有 ``goto(url)`` /
    ``get_elements_by_css_selector()`` / ``Element.fill()``，**没有** Playwright 的
    ``locator()`` / ``get_by_placeholder()`` / ``fill(timeout=...)``。2026-10-14 之前
    这里直接把 Playwright 版 ``_do_login`` 传进来，第一步
    ``page.goto(url, wait_until=...)`` 就 TypeError，AI 探索的登录**从未成功过**，
    只能收到公开接口。

    manual 模式（site_explorer）仍走 Playwright 版 ``_do_login``，两者不共用。
    """
    if not account and not password:
        return False

    hints = {}
    if instruction:
        try:
            import json as _json
            hints = _json.loads(instruction) if instruction.strip().startswith("{") else {}
        except Exception:
            hints = {}

    async def _fill(selector: str, value: str) -> bool:
        try:
            els = await page.get_elements_by_css_selector(selector)
            if not els:
                return False
            await els[0].fill(value)
            return True
        except Exception as exc:
            logger.debug("browser-use 登录填充 %r 失败: %s", selector, exc)
            return False

    try:
        if target_url:
            await page.goto(target_url)
            # browser-use 的 goto 无 wait_until，给页面一点渲染时间
            await asyncio.sleep(2.0)

        ok_user = False
        for sel in filter(None, [hints.get('username_sel')]):
            ok_user = await _fill(sel, account)
            if ok_user:
                break
        if not ok_user:
            for sel in ('input[placeholder*="用户"]', 'input[placeholder*="账号"]',
                        'input[name="username"]', 'input[name="account"]',
                        '#username', '#account'):
                ok_user = await _fill(sel, account)
                if ok_user:
                    break

        ok_pwd = await _fill(hints.get('password_sel') or 'input[type="password"]', password)

        if not (ok_user and ok_pwd):
            logger.warning('ai_explore 登录：未找到完整用户名/密码输入框，交由 Agent 自行处理')
            return False

        submit_sel = hints.get('submit_sel')
        if submit_sel:
            try:
                els = await page.get_elements_by_css_selector(submit_sel)
                if els:
                    await els[0].click()
            except Exception as exc:
                logger.debug('browser-use 登录点击提交失败: %s', exc)
        else:
            try:
                for sel in ('button[type="submit"]', 'input[type="submit"]'):
                    els = await page.get_elements_by_css_selector(sel)
                    if els:
                        await els[0].click()
                        break
                else:
                    await page.press('Enter')
            except Exception as exc:
                logger.debug('browser-use 登录提交失败: %s', exc)

        await asyncio.sleep(2.5)
        logger.info('ai_explore 登录注入完成（browser-use）')
        return True
    except Exception as exc:
        logger.warning(f'ai_explore 登录注入失败（best-effort）: {exc}')
        return False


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
    """AI 探索入口：**每个站点一轮独立 Agent**，合并返回同构 HAR dict。

    ⚠️ 为什么必须 per-site 拆轮（2026-10-16 事故纵深修复）：
    早期实现是"一个 Agent + 一份放大后的总预算"，靠提示词让它自己去第二个站。
    实测 **30 步里 29 步耗在原型站**，第 30 步才想起去测试环境 —— 放大预算只是
    把更多步数喂给第一个站，接口采集依然接近 0。LLM 的注意力不会自动均分。
    改为"每站一份独立预算、独立浏览器会话"后，遍历才是**确定性**的。

    若传入 storage_state（浏览器登录态），则经 BrowserProfile 恢复会话并跳过
    best-effort 登录，实现免密重跑（P3-1 闭环）。
    ⚠️ storage_state 按站点**分别**导出，不跨站串联：把 A 站的 cookies 带给 B 站
    会让 B 站误判"已登录"而跳过登录注入。

    Returns:
        {
          "har": {"log": {"entries": [...]}},   # 各站合并
          "login_detected": bool,              # 任一站点登录成功即为 True
          "auth_headers": [...],               # 各站鉴权头名并集
          "request_count": int,                # 各站合计
          "storage_state": {...},              # 主站（target_url）的登录态
          "explore_mode": "ai_explore",
          "site_reports": [                    # 逐站明细，0 产出时用于归因
              {"url":..., "request_count":..., "snapshot_count":...,
               "login":..., "steps":...}, ...
          ],
        }
    Raises: BrowserUseUnavailable / 其他运行时错误
    """
    from .site_explorer import _resolve_explore_sites, _site_role

    options = options or {}
    sites = _resolve_explore_sites(target_url, {'domains': domains})
    if len(sites) <= 1:
        return await _capture_traffic_ai_single(
            target_url, account, password, goal, options, domains,
            storage_state, instruction)

    logger.info('ai_explore 覆盖 %d 个站点，逐站独立跑 Agent：%s',
                len(sites), sites)

    merged_entries = []
    merged_snapshots = []
    auth_headers = set()
    login_any = False
    site_reports = []
    primary_state = None

    for idx, site in enumerate(sites, start=1):
        try:
            single = await _capture_traffic_ai_single(
                site, account, password, goal, dict(options), [site],
                storage_state, instruction)
        except Exception as exc:  # noqa: BLE001
            # 单站失败不得拖垮整轮：记录后继续下一站（多站点是 best-effort 增强）
            logger.warning('ai_explore 站点 %s 探索失败，继续下一站：%s',
                           site, exc)
            site_reports.append({'url': site, 'request_count': 0,
                                 'snapshot_count': 0, 'login': False,
                                 'error': str(exc)})
            continue

        entries = (single.get('har') or {}).get('log', {}).get('entries') or []
        snaps = single.get('page_snapshots') or []
        merged_entries.extend(entries)
        merged_snapshots.extend(snaps)
        auth_headers.update(single.get('auth_headers') or [])
        if single.get('login_detected'):
            login_any = True
        if idx == 1:
            primary_state = single.get('storage_state')
        site_reports.append({
            'url': site,
            # 接口只认测试环境（2026-10-19）：target_url 是页面站点（只出快照），
            # domains 里的完整 URL 才是接口采集目标。
            'role': _site_role(site, sites[0]),
            'request_count': single.get('request_count', len(entries)),
            'snapshot_count': len(snaps),
            'login': bool(single.get('login_detected')),
            # 浏览器进程崩溃（CDP ws 断连）时，0 产出不是"站点没接口"。
            'cdp_disconnected': bool(single.get('cdp_disconnected')),
        })
        logger.info('ai_explore 站点 %d/%d 完成：%s → %d 请求 / %d 快照',
                   idx, len(sites), site, len(entries), len(snaps))

    # 接口站点（role='api'）的请求数：接口采集的真正目标（原型站只出快照）。
    # 没有接口站点时回退到总数，向后兼容。
    api_reports = [r for r in site_reports if r.get('role') == 'api']
    api_request_count = (
        sum(r['request_count'] for r in api_reports)
        if api_reports else len(merged_entries)
    )

    return {
        'har': {'log': {'entries': merged_entries}},
        'login_detected': login_any,
        'auth_headers': sorted(auth_headers),
        'request_count': len(merged_entries),
        'api_request_count': api_request_count,
        'storage_state': primary_state,
        'explore_mode': 'ai_explore',
        'page_snapshots': merged_snapshots,
        'site_reports': site_reports,
    }


async def _capture_traffic_ai_single(
    target_url: str,
    account: str = "",
    password: str = "",
    goal: str = "",
    options: dict = None,
    domains=None,
    storage_state: dict = None,
    instruction: str = "",
) -> dict:
    """用 browser-use Agent 自主探索**单个**站点并录制流量。

    被 ``capture_traffic_ai`` 逐站调用；也可单独用于只探索一个站的场景
    （如 pipeline 未配置 domains）。返回与 manual 模式同构的 HAR dict。

    Returns:
        {
          "har": {"log": {"entries": [...]}},
          "login_detected": bool,
          "auth_headers": [...],
          "request_count": int,
          "storage_state": {...},
          "explore_mode": "ai_explore",
          "page_snapshots": [...],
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

    profile = BrowserProfile(
        headless=True,
        disable_security=True,
        args=['--disable-blink-features=AutomationControlled'],
        # 限制 Agent 导航范围（探索阶段仍可能触发第三方请求，采集器侧再过滤）
        allowed_domains=list(allow_domains) or None,
        # keep_alive：Agent.run() 收尾的 close() 只在不 keep_alive 时才 kill 浏览器。
        # 不设它，agent 一结束 CDP 就被 reset，export_storage_state 必报
        # "Root CDP client not initialized"（2026-10-14 事故）。finally 里自行
        # kill()，不会泄漏浏览器进程。
        keep_alive=True,
        storage_state=storage_state,
    )
    # 强制同标签页导航：补丁只在本次 session 的构造瞬间生效（见函数文档）。
    with _force_same_tab_navigation():
        session = BrowserSession(browser_profile=profile)
    recorder = _CdpTrafficRecorder(allow_domains)
    login_detected = False
    exported_storage_state = None
    agent_history = None
    llm = None
    try:
        try:
            await asyncio.wait_for(session.start(), timeout=_START_TIMEOUT)
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f'浏览器会话启动超时（{_START_TIMEOUT:.0f}s），已中止本次探索'
            ) from exc

        # 流量采集挂根 CDP client（覆盖所有 session / agent 新开的标签页）。
        # 挂载失败必须硬错：否则又是一次"浏览器逛了、接口 0 条"的静默空跑。
        try:
            recorder.attach(session.cdp_client)
        except Exception as exc:
            raise RuntimeError(f'CDP 流量采集挂载失败：{exc}') from exc

        # best-effort 登录（在 Agent 接管前注入登录态）；若已通过 storage_state 恢复则跳过
        if storage_state:
            login_detected = True
        elif account or password:
            page = None
            try:
                page = await asyncio.wait_for(
                    session.get_current_page(), timeout=_GET_PAGE_TIMEOUT)
            except asyncio.TimeoutError:
                logger.warning(
                    f'ai_explore 获取会话页面超时（{_GET_PAGE_TIMEOUT:.0f}s），跳过登录注入')
            if page is not None:
                try:
                    login_detected = await asyncio.wait_for(
                        _do_login_browser_use(
                            page=page,
                            account=account,
                            password=password,
                            instruction=instruction,
                            target_url=target_url,
                        ),
                        timeout=_LOGIN_TIMEOUT,
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        f'ai_explore 登录注入超时（{_LOGIN_TIMEOUT:.0f}s），'
                        '交由 Agent 自行处理登录')
                    login_detected = False
            # 登录成功后立刻导一份登录态兜底：agent 跑多久不确定，先落保底，
            # run() 结束若还能导出就覆盖成更新的。
            if login_detected:
                exported_storage_state = await _try_export_storage_state(session)

        llm = await _build_agent_llm()
        # 预检必须先于 Agent 构造/导航：端点不可用时直接硬错，别让 agent
        # 空转到 5 连败再报一个误导性的「站点不可达」。
        # 预检用**原生**客户端：它自己有 10/20/30/45/60/60s 阶梯，若再叠上 Agent
        # 那层长退避，一次失败会拖成十几分钟。
        await _preflight_llm(await _build_agent_llm(resilient=False))
        agent = Agent(
            task=_build_ai_explore_task(target_url, goal, account, domains),
            llm=llm,
            browser_session=session,
            use_vision=False,
            # 超时预算必须与 ai_base 的 Agent 对齐：本模块不走 ai_base 的 Agent 构造，
            # 但 **共用** ai_base 打在 Agent.get_model_output 上的补丁（内层 240s）。
            # 若这里不显式放大，browser-use 默认 llm_timeout=60 / step_timeout=120
            # 会在补丁的 240s 之前就掐断——共享网关（~20 tok/s）下单步常需 80~120s。
            llm_timeout=240,
            step_timeout=300,
            max_failures=5,
        )
        # ── 步数与总预算 ──
        # 本函数只跑**一个站点**；多站点的预算分配在上层 capture_traffic_ai 的
        # 逐站循环里完成（每站各一份完整预算）。
        # ⚠️ 别再回到"一个 Agent 拿放大后的总预算"：LLM 不会自动均分注意力，
        # 实测 30 步里 29 步耗在第一个站（2026-10-16 事故）。
        max_steps = int(options.get('max_steps', 30))
        # 总预算（秒，单调时钟用 wait_for 实现）。超时后取消 agent，但 CDP 采集
        # 全程独立录制，仍能拿到已采集的流量。
        deadline = int(options.get('explore_deadline', 900))

        # ── 页面快照采集（2026-10-16）──
        # ai_explore 此前恒不产快照（site_explorer._explore_with_ai 硬编码 []），
        # 于是 Stage3.5 永不触发、UI 用例恒为 0。这里挂在 Agent 的 on_step_end：
        # 每步结束后就地读当前页 DOM 采可交互元素，按 URL 去重（同页只采一次）。
        # ⚠️ 钩子内必须自吞全部异常——browser-use 的 _execute_step 是直接
        # `await on_step_end(self)`，抛出会打断 Agent 主循环。
        # ⚠️ 钩子里 await CDP 是安全的：它跑在 Agent 主协程，不是 cdp_use 的
        # 事件分发回调，因此不会重演 2026-10-15 的接收循环重入死锁。
        snapshots = []
        seen_snapshot_urls = set()
        cdp_dead = [False]  # 用单元素列表做闭包内可变标记

        async def _capture_snapshot(_agent):
            if len(snapshots) >= _MAX_AI_SNAPSHOTS:
                return
            try:
                page = await session.get_current_page()
            except Exception as exc:  # noqa: BLE001
                logger.debug('ai_explore 快照：取当前页面失败（跳过）：%s', exc)
                return
            try:
                # 延迟导入：site_explorer 在函数内反向依赖本模块，顶层导入会成环。
                from .site_explorer import capture_page_snapshot_js
                snap = await capture_page_snapshot_js(page)
            except Exception as exc:  # noqa: BLE001
                logger.debug('ai_explore 快照：采集失败（跳过）：%s', exc)
                # 归因（教训 #0）：CDP websocket 断掉后，后续每一步都会失败，
                # 最终表现为「0 请求 / 极少快照」，日志却只字不提浏览器已死。
                # 这里显式记一条 WARNING，把「站点没接口」和「浏览器崩了」分开。
                if _is_cdp_connection_dead(exc) and not cdp_dead[0]:
                    cdp_dead[0] = True
                    logger.warning(
                        'ai_explore 检测到 CDP 连接已断开（%s）：浏览器进程可能已崩溃，'
                        '本次剩余步数不会再产出有效数据', exc)
                return
            url = str(snap.get('url') or '').strip()
            key = url.split('#', 1)[0]
            if not key or key in seen_snapshot_urls:
                return
            if not snap.get('elements'):
                # 无可交互元素的页面（空白页/纯展示页）登记了也生成不出用例，
                # 只会让 Stage3.5 白跑一次 LLM 调用，故不登记。
                return
            seen_snapshot_urls.add(key)
            snapshots.append(snap)
            logger.info('ai_explore 快照 %d：%s（%d 个可交互元素）',
                        len(snapshots), key, len(snap['elements']))

        agent_task = None
        try:
            # 接住 AgentHistoryList：0 产出时要用它把「LLM 挂了」和「站点没接口」
            # 区分开（见 _agent_llm_failure_hint）。
            #
            # ⚠️ 不能裸用 `await asyncio.wait_for(agent.run(...))`：wait_for 超时后
            # 会**先 cancel 再 await 该协程真正结束**——协程若卡在一个不响应取消
            # 的地方（2026-10-16 事故：CDP websocket 中途死亡，cdp_use 的
            # send_raw future 永不兑现），wait_for 就永远等下去。实测挂着 9.6 小时
            # 才自己醒来，整条流水线被拖死。
            # 正确姿势：shield 让内部任务不被 wait_for 取消，超时后我们**自己**
            # cancel 并只给 _CANCEL_GRACE 秒宽限，到点就放弃等待、往下走
            # （已采集流量由独立录制器保存，不丢；浏览器在 finally 里 kill）。
            agent_task = asyncio.ensure_future(
                agent.run(max_steps=max_steps, on_step_end=_capture_snapshot))
            try:
                agent_history = await asyncio.wait_for(
                    asyncio.shield(agent_task), timeout=deadline)
            except asyncio.TimeoutError:
                logger.warning(
                    f'ai_explore 达到总预算 {deadline}s，提前终止（已采集流量仍会保留）'
                )
                agent.stop()  # 让 Agent 在 step 边界优雅收尾（能收尾最好）
                agent_task.cancel()
                try:
                    await asyncio.wait_for(agent_task, timeout=_CANCEL_GRACE)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    logger.error(
                        'ai_explore Agent 在 %ds 宽限内未响应取消，放弃等待'
                        '（浏览器将被强制 kill；已采集流量保留）', _CANCEL_GRACE)
                    # 任务仍在跑且我们不再等它：挂个回调吞掉其异常，避免
                    # "Task exception was never retrieved" 噪声。
                    agent_task.add_done_callback(lambda _t: _t.cancelled() or _t.exception())
        except asyncio.CancelledError:
            # 外层（流水线取消 / 调用方超时）：把取消传递下去，不要吞掉。
            if agent_task is not None and not agent_task.done():
                agent.stop()
                agent_task.cancel()
            raise

        # keep_alive=True 保证此刻浏览器还活着，再导一次覆盖兜底快照
        fresh_state = await _try_export_storage_state(session)
        if fresh_state:
            exported_storage_state = fresh_state
    finally:
        # kill() 而非 stop()：stop 在 keep_alive 下不会真正杀浏览器进程。
        # ⚠️ 同样要有上界：CDP ws 已断时 kill() 内部等 CDP 响应会挂住，
        # 于是「收尾」反而成了第二个悬挂点（与 wait_for 那个同源）。
        try:
            await asyncio.wait_for(session.kill(), timeout=_CANCEL_GRACE)
        except asyncio.TimeoutError:
            logger.warning('ai_explore 关闭浏览器会话超时（%ss），放弃等待',
                           _CANCEL_GRACE)
        except Exception as exc:  # noqa: BLE001
            logger.debug("ai_explore 关闭浏览器会话失败（忽略）: %s", exc)

    har = recorder.to_har()
    request_count = recorder.request_count
    logger.info(
        f'ai_explore CDP 采集完成：{request_count} 个请求、{len(snapshots)} 个页面快照'
        f'（白名单 {sorted(allow_domains)}）'
    )

    # ── 0 产出归因（2026-10-16 事故）──
    # agent 因 LLM 连败被中止时**不会抛异常**，run() 正常返回一个失败的 history，
    # 于是「网关 403」最终被上层报成「站点不可达/登录态失效」。这里主动归因，
    # 让报错指向真正的责任方。
    if request_count == 0:
        hint = _agent_llm_failure_hint(agent_history)
        if hint:
            steps = 0
            try:
                steps = len(agent_history)
            except Exception:  # noqa: BLE001
                steps = 0
            raise BrowserUseUnavailable(
                f'AI 探索未采集到任何请求：Agent 在 {steps} 步内因 LLM 调用失败被中止，'
                f'从未成功导航目标站点。LLM 端点：{_llm_endpoint_label(llm)}。'
                f'失败证据：{hint}。'
                '常见原因：网关上游饱和（HTTP 403）或触发限流（HTTP 429）。'
                '请稍后重试，或改用「手动指令探索（Playwright）」模式（不依赖大模型）。'
            )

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
        'request_count': request_count,
        'storage_state': exported_storage_state,
        'page_snapshots': snapshots,
        'explore_mode': 'ai_explore',
        # CDP websocket 中途断开（浏览器崩）：0 产出时用于区分「采集链路死了」
        # 和「站点本来没接口」（教训 #0）。
        'cdp_disconnected': cdp_dead[0],
    }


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
