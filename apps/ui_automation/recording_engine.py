"""
托管浏览器弹窗录制引擎（方案① MVP：弹窗接管）

通过 Playwright 同步 API 在后端启动一个真实的 headful Chromium 窗口，
用户在该窗口中直接操作被测页面，引擎自动记录每一步（点击/输入/变更/导航）
并落库到 RecordingEvent。

设计要点：
- 使用独立线程运行浏览器事件循环，避免阻塞 Django 请求线程。
- 通过 threading.Event 控制 start/stop。
- 页面内注入录制脚本，事件通过 console.log('__TESTHUB_REC__' + JSON) 上报，
  由 page.on('console') 接收。相比 page.expose_function，console 通道在
  SPA 内部路由 / set_content 等场景下更稳健，不依赖跨线程函数回调。
- 录制期间事件仅缓存在内存（thread-safe 列表），避免在非请求线程直接写库
  （非请求线程的 Django DB 连接易静默失败，导致「用例无步骤」）。
- 停止时由 stop_popup 视图（请求线程，DB 连接受控）调用 flush_events_to_db()
  批量落库，再交给 save-as-testcase 转用例。
- 模块级 registry 维护 session_id -> PopupRecorder 实例，供 stop 端点查找。
"""

import json
import threading
import uuid
import logging

logger = logging.getLogger(__name__)

# console 上报前缀，用于从页面海量 console 中过滤出录制事件
EVENT_PREFIX = '__TESTHUB_REC__'

# 单进程内允许的最大并发录制数（headful Chromium 资源占用大，需设上限防止失控）
MAX_CONCURRENT_RECORDERS = 5


# ---------------------------------------------------------------------------
# 活动录制器注册表（单进程内有效，dev server 默认单进程，满足 MVP 需求）
# ---------------------------------------------------------------------------
_recorders = {}
_recorders_lock = threading.Lock()


def register_recorder(rec):
    with _recorders_lock:
        if len(_recorders) >= MAX_CONCURRENT_RECORDERS:
            raise RuntimeError(
                '并发录制数已达上限（{}），请先停止其他录制会话'.format(MAX_CONCURRENT_RECORDERS)
            )
        _recorders[rec.session_id] = rec


def active_recorder_count():
    """当前进程内的活跃录制器数量（用于监控/调试）。"""
    with _recorders_lock:
        return len(_recorders)


def get_recorder(session_id):
    with _recorders_lock:
        return _recorders.get(session_id)


def unregister_recorder(session_id):
    with _recorders_lock:
        _recorders.pop(session_id, None)


# ---------------------------------------------------------------------------
# 注入页面的录制脚本（在每次导航前执行，绑定事件监听）
# 通过 console.log(EVENT_PREFIX + JSON) 将事件回传给 Python（page.on('console')）
# ---------------------------------------------------------------------------
RECORDER_INIT_SCRIPT = r"""
(function () {
  if (window.__testhubRecInstalled) return;
  window.__testhubRecInstalled = true;

  function getMeta(el) {
    return {
      tag: el.tagName,
      id: el.id,
      classes: Array.from(el.classList || []),
      text: el.textContent ? el.textContent.trim().slice(0, 200) : '',
      data_testid: el.getAttribute('data-testid'),
      aria_label: el.getAttribute('aria-label'),
      role: el.getAttribute('role'),
      href: el.getAttribute('href'),
      type: el.type || '',
      name: el.name || ''
    };
  }

  // 判断一个 class 是否稳定（用于结构 CSS 定位）
  // 过滤掉看起来由框架动态生成的 class：纯 hex、长数字串、带数字的生成前缀（如 el-id-1234）
  function isStableClass(c) {
    if (!c) return false;
    if (/^[0-9a-f]{6,}$/i.test(c)) return false;                 // 纯 hex
    if (/\d{4,}/.test(c)) return false;                           // 长数字串
    if (/^(el|vue|v|data-v|react|ng)-/i.test(c) && /\d/.test(c)) return false; // 含数字的生成前缀
    return true;
  }

  // 生成有序候选定位链（框架无关、稳定优先，绝不依赖动态 id）
  // 优先级：data-testid > name > aria-label > role > placeholder > title
  //        > 文本(复合 class:has-text 锚定 / 裸 text 兜底) > 稳定class > 稳定结构CSS(兜底)
  function genCandidates(el) {
    var out = [];
    var seen = {};
    function push(strategy, value) {
      if (!value) return;
      var k = (strategy || 'css').toLowerCase() + '|' + value;
      if (seen[k]) return;
      seen[k] = true;
      out.push({ strategy: strategy, value: value });
    }

    var testid = el.getAttribute && (el.getAttribute('data-testid') || el.getAttribute('data-cy') ||
      el.getAttribute('data-test') || el.getAttribute('data-qa'));
    if (testid) push('css', '[data-testid="' + testid + '"]');

    var name = el.getAttribute && el.getAttribute('name');
    if (name) push('name', name);

    var aria = el.getAttribute && el.getAttribute('aria-label');
    if (aria) push('css', '[aria-label="' + aria + '"]');

    var role = el.getAttribute && el.getAttribute('role');
    if (role) push('css', '[role="' + role + '"]');

    if (isTextLike(el)) {
      var ph = el.getAttribute && el.getAttribute('placeholder');
      if (ph) push('placeholder', ph);
    }

    var title = el.getAttribute && el.getAttribute('title');
    if (title) push('css', '[title="' + title + '"]');

    // 收集稳定 class（用于复合定位器，EP 的 BEM 类如 el-button/el-radio 通常不含数字→稳定）
    var stableClasses = (el.classList && Array.from(el.classList).filter(isStableClass)) || [];

    // 可见短文本：放宽到任意元素（EP 菜单标题/标签多为 div/li 包裹），
    // 优先与稳定 class 组合成 class:has-text(锚定，最稳)，再补一个裸 text= (跨引擎兼容)
    var txt = (el.textContent || '').trim();
    if (txt && txt.length <= 50) {
      var safe = txt.replace(/"/g, '\\"');
      if (stableClasses.length) {
        push('css', el.tagName.toLowerCase() + '.' + stableClasses.join('.') + ':has-text("' + safe + '")');
      }
      if (txt.length <= 30) {
        push('text', txt);
      }
    }

    // 稳定 class 单独作为候选（不含 nth-of-type 位置，抵抗 DOM 重排）
    if (stableClasses.length) {
      push('css', el.tagName.toLowerCase() + '.' + stableClasses.join('.'));
    }

    // 稳定结构 CSS：仅用稳定 class + nth-of-type 位置，避免使用任何 id（兜底）
    var path = [];
    var cur = el;
    while (cur && cur.tagName !== 'HTML' && path.length < 6) {
      var sel = cur.tagName.toLowerCase();
      if (cur.classList && cur.classList.length) {
        var stable = Array.from(cur.classList).filter(isStableClass).join('.');
        if (stable) sel += '.' + stable;
      }
      // 仅当元素无稳定 class 时才用位置索引兜底；有稳定 class 已足够唯一，避免 DOM 顺序变化错位
      if (cur.parentElement && !stable) {
        var sibs = Array.from(cur.parentElement.children).filter(function (c) { return c.tagName === cur.tagName; });
        if (sibs.length > 1) sel += ':nth-of-type(' + (sibs.indexOf(cur) + 1) + ')';
      }
      path.unshift(sel);
      cur = cur.parentElement;
    }
    if (path.length) push('css', path.join(' > '));

    return out;
  }

  // 返回最优（第一个）候选，作为 locator 字段，兼容既有逻辑
  function genLocator(el) {
    var c = genCandidates(el);
    if (c.length) return c[0];
    return { strategy: 'css', value: el.tagName.toLowerCase() };
  }

  // 解析「有效录制元素」：点击/输入常落在组件内部子节点（如 EP 按钮里的 <span>，
  // 自身无任何稳定定位属性）。若自身不稳定，向上回溯到最近的稳定祖先
  // （带 data-testid/name/aria-label/role/placeholder 或稳定 class），以组件容器作为录制对象。
  function resolveTarget(el) {
    if (!el || el.nodeType !== 1) return el;
    function hasStable(n) {
      if (!n || n.nodeType !== 1) return false;
      if (n.getAttribute && (n.getAttribute('data-testid') || n.getAttribute('data-cy') ||
        n.getAttribute('data-test') || n.getAttribute('data-qa') || n.getAttribute('name') ||
        n.getAttribute('aria-label') || n.getAttribute('role') || n.getAttribute('placeholder'))) {
        return true;
      }
      var cls = (n.classList && Array.from(n.classList).filter(isStableClass)) || [];
      return cls.length > 0;
    }
    if (hasStable(el)) return el;
    var p = el.parentElement;
    var depth = 0;
    while (p && p.tagName !== 'HTML' && depth < 5) {
      if (hasStable(p)) return p;
      p = p.parentElement;
      depth++;
    }
    return el;
  }

  function isTextLike(el) {
    if (!el) return false;
    if (el.tagName === 'TEXTAREA') return true;
    if (el.tagName === 'INPUT') {
      var ty = (el.type || 'text').toLowerCase();
      return ['text', 'password', 'email', 'search', 'tel', 'url', 'number'].indexOf(ty) >= 0;
    }
    return false;
  }

  function emit(ev) {
    try { console.log('__TESTHUB_REC__' + JSON.stringify(ev)); } catch (e) { /* ignore */ }
  }

  // 输入事件做 700ms 防抖；click / keydown 发生时必须先把挂起的输入补录，
  // 否则会出现「先点登录、后录入账号」的顺序错乱。
  var inputTimers = {};
  var inputPending = {};
  function inputKey(el) {
    return el.id || el.name || el.getAttribute('data-testid') || genLocator(el).value;
  }
  function flushPendingInputs() {
    var keys = Object.keys(inputPending);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      var fn = inputPending[k];
      try { clearTimeout(inputTimers[k]); } catch (e) { /* ignore */ }
      delete inputPending[k];
      delete inputTimers[k];
      try { fn(); } catch (e) { /* ignore */ }
    }
  }

  // 在输入框按 Enter 时，浏览器会对表单默认提交按钮再合成一次 click（detail=0）。
  // 若把它也录进去，回放会「回车 + 再点一次」重复提交，故在按键后短窗口内忽略合成点击。
  var lastEnterAt = 0;

  document.addEventListener('click', function (e) {
    if (e.detail === 0 && (Date.now() - lastEnterAt) < 600) return;
    var t = resolveTarget(e.target);
    flushPendingInputs();
    emit({
      event_type: 'click',
      page_url: location.href,
      locator: genLocator(t),
      candidates: genCandidates(t),
      element_meta: getMeta(t),
      extra: { x: e.clientX, y: e.clientY }
    });
  }, true);

  document.addEventListener('input', function (e) {
    var t = resolveTarget(e.target);
    if (!isTextLike(t)) return;
    var key = inputKey(t);
    clearTimeout(inputTimers[key]);
    var fire = function () {
      delete inputPending[key];
      delete inputTimers[key];
      emit({
        event_type: 'input',
        page_url: location.href,
        locator: genLocator(t),
        candidates: genCandidates(t),
        input_value: t.value,
        element_meta: getMeta(t)
      });
    };
    inputPending[key] = fire;
    inputTimers[key] = setTimeout(fire, 700);
  }, true);

  // 键盘操作录制：表单常见「输入完直接回车提交」，不录会导致后续步骤整体错位
  var KEY_WHITELIST = ['Enter', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
    'Home', 'End', 'PageUp', 'PageDown'];
  document.addEventListener('keydown', function (e) {
    if (KEY_WHITELIST.indexOf(e.key) < 0) return;
    // 中文输入法候选态下的 Enter/Escape 只是选词，不是真实提交
    if (e.isComposing || e.keyCode === 229) return;
    var raw = e.target;
    // Enter 落在按钮/链接上浏览器会再派发 click，跳过避免重复录两步
    if (e.key === 'Enter' && raw && raw.nodeType === 1) {
      var tag = raw.tagName;
      var role = raw.getAttribute && raw.getAttribute('role');
      var ity = (raw.type || '').toLowerCase();
      if (tag === 'BUTTON' || tag === 'A' || role === 'button' || role === 'link' ||
        (tag === 'INPUT' && ['button', 'submit', 'reset'].indexOf(ity) >= 0)) {
        return;
      }
    }
    var t = resolveTarget(raw);
    flushPendingInputs();
    var mods = [];
    if (e.ctrlKey) mods.push('Control');
    if (e.altKey) mods.push('Alt');
    if (e.shiftKey) mods.push('Shift');
    if (e.metaKey) mods.push('Meta');
    var keyName = mods.length ? mods.join('+') + '+' + e.key : e.key;
    if (e.key === 'Enter') lastEnterAt = Date.now();
    emit({
      event_type: 'key_press',
      page_url: location.href,
      locator: genLocator(t),
      candidates: genCandidates(t),
      element_meta: getMeta(t),
      extra: { key: keyName }
    });
  }, true);

  document.addEventListener('change', function (e) {
    var t = resolveTarget(e.target);
    if (isTextLike(t)) return; // 文本类由 debounced input 处理，避免重复
    // change 是即时事件，若不先 flush 会插队到还在防抖中的文本输入前面
    flushPendingInputs();
    emit({
      event_type: 'change',
      page_url: location.href,
      locator: genLocator(t),
      candidates: genCandidates(t),
      input_value: t.value,
      element_meta: getMeta(t)
    });
  }, true);

  window.addEventListener('beforeunload', function () {
    try {
      emit({
        event_type: 'navigate',
        page_url: location.href
      });
    } catch (e) { /* 卸载阶段 emit 不可靠，忽略异常避免影响页面关闭 */ }
  }, true);
})();
"""


class PopupRecorder:
    """托管浏览器弹窗录制器。

    在独立线程中启动 headful Chromium，打开 base_url，注入录制脚本，
    将用户操作实时缓存，停止时由请求线程批量落库到 RecordingEvent。
    """

    def __init__(self, session_id, base_url, project_id, user_id, headless=False):
        self.session_id = str(session_id)
        self.base_url = base_url
        self.project_id = project_id
        self.user_id = user_id
        self.headless = headless

        self.stop_event = threading.Event()
        self.thread = None
        self._running = False
        self._error = None
        self._lock = threading.Lock()
        # 就绪信号：浏览器页面创建成功或启动失败时 set，供视图事件驱动等待
        self._ready = threading.Event()
        # 内存缓冲区：录制期间仅缓存，不在录制线程写库
        self._events = []
        self._sequence = 0

        # Playwright 对象引用（便于调试/兜底关闭）
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None

    # ----------------------------- 生命周期 -----------------------------
    def start(self):
        """启动录制线程（非阻塞）。"""
        self._running = True
        self.thread = threading.Thread(
            target=self._run, name=f'popup-rec-{self.session_id[:8]}', daemon=True
        )
        self.thread.start()

    def stop(self):
        """请求停止并等待线程结束，返回已缓存事件数。"""
        self.stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=10)
        with self._lock:
            return len(self._events)

    @property
    def error(self):
        return self._error

    @property
    def is_running(self):
        return self._running and self.thread and self.thread.is_alive()

    def wait_ready(self, timeout=10):
        """等待浏览器就绪或启动失败。

        返回 True 表示已 set（就绪或已失败，配合 self.error 判断具体状态），
        False 表示超时（启动时间过长，通常不是致命问题，浏览器可能仍在加载）。
        """
        return self._ready.wait(timeout)

    # ----------------------------- 事件接收 -----------------------------
    def _on_console(self, msg):
        """page.on('console') 回调：过滤出录制事件并缓存。"""
        text = msg.text
        if not text.startswith(EVENT_PREFIX):
            return
        try:
            payload = json.loads(text[len(EVENT_PREFIX):])
        except Exception as e:
            logger.warning('解析录制事件失败: %s', e)
            return
        if not isinstance(payload, dict) or 'event_type' not in payload:
            return
        with self._lock:
            self._sequence += 1
            payload['_seq'] = self._sequence
            self._events.append(payload)

    def flush_events_to_db(self):
        """在请求线程中批量落库（避免录制线程直接写库的连接问题）。"""
        from .models import RecordingSession, RecordingEvent

        with self._lock:
            events = list(self._events)

        if not events:
            return 0

        session = RecordingSession.objects.get(id=uuid.UUID(self.session_id))
        objs = [
            RecordingEvent(
                session=session,
                sequence=ev.get('_seq', 0),
                event_type=ev.get('event_type'),
                page_url=ev.get('page_url', ''),
                locator_snapshot=ev.get('locator'),
                candidates=ev.get('candidates'),
                input_value=ev.get('input_value', ''),
                text=ev.get('text', ''),
                element_meta=ev.get('element_meta'),
                extra=ev.get('extra'),
            )
            for ev in events
        ]
        RecordingEvent.objects.bulk_create(objs)
        return len(objs)

    # ----------------------------- 内部实现 -----------------------------
    def _run(self):
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as p:
                self.playwright = p
                browser = p.chromium.launch(
                    headless=self.headless,
                    args=['--disable-blink-features=AutomationControlled'],
                )
                self.browser = browser

                context = browser.new_context(
                    viewport={'width': 1280, 'height': 800},
                    ignore_https_errors=True,
                )
                self.context = context

                page = context.new_page()
                self.page = page
                # 通过 console 通道接收事件（比 expose_function 更稳健）
                page.on('console', self._on_console)
                page.add_init_script(RECORDER_INIT_SCRIPT)
                # 页面对象创建成功即视为「已就绪」，唤醒等待中的请求线程
                self._ready.set()
                page.goto(self.base_url, wait_until='domcontentloaded', timeout=30000)

                logger.info('PopupRecorder 浏览器窗口已打开: %s', self.base_url)

                # 保持窗口打开，直到收到停止信号。
                # wait_for_timeout 让出事件循环，使 console 事件能被持续派发。
                while not self.stop_event.is_set():
                    try:
                        page.wait_for_timeout(500)
                    except Exception:
                        break

                try:
                    browser.close()
                except Exception:
                    pass
        except Exception as e:
            self._error = str(e)
            self._ready.set()
            logger.error('PopupRecorder 运行异常: %s', e, exc_info=True)
        finally:
            self._running = False
            # 异常终止（非用户主动 stop）时主动清理注册表，避免实例与 session 泄漏；
            # 正常 stop 由 stop_popup 负责 unregister，此处不动以免丢失内存缓冲的事件。
            if self._error:
                unregister_recorder(self.session_id)
            logger.info(
                'PopupRecorder 已结束: session=%s, events=%d',
                self.session_id, self._sequence
            )
