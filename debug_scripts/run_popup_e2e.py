"""
弹窗录制端到端验证（独立脚本，绕过测试 runner 发现机制）。
验证链路：注入脚本 -> console 通道缓冲 -> flush 落库 -> save-as-testcase 生成步骤。
使用 headless Chromium + data: URL，不依赖外部站点/显示。

覆盖：
1) 常规页面录制 -> 步骤生成
2) 动态 id 场景（Vue/Element Plus 风格 id=el-id-xxxx）：断言主定位器不使用动态 id，
   且 Element.backup_locators 生成了有序候选链
3) choose_locator 回退纯函数单测
"""
import os
import sys
import django

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import time
import uuid as _uuid
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.ui_automation.recording_engine import (
    PopupRecorder, RECORDER_INIT_SCRIPT,
    register_recorder, unregister_recorder, MAX_CONCURRENT_RECORDERS,
)
from apps.ui_automation.models import (
    UiProject, RecordingSession, RecordingEvent, TestCase, TestCaseStep, Element,
)
from apps.ui_automation.locator_candidates import choose_locator

User = get_user_model()

PAGE = (
    "data:text/html;charset=utf-8,"
    "<!DOCTYPE html><html><head><style>body{font-family:sans-serif;padding:20px}</style></head>"
    "<body>"
    "<h3>Demo</h3>"
    "<button id='b1'>Login</button>"
    "<div><label>User</label><input id='u' type='text'></div>"
    "<div><label>Pass</label><input id='p' type='password'></div>"
    "<select id='role'><option>admin</option><option>user</option></select>"
    "<a id='link' href='#next'>next</a>"
    "</body></html>"
)

# 动态 id 场景：模拟 Vue/Element Plus 生成的 el-id-xxxx
PAGE_DYN = (
    "data:text/html;charset=utf-8,"
    "<!DOCTYPE html><html><head><style>body{font-family:sans-serif;padding:20px}</style></head>"
    "<body>"
    "<h3>Vue Demo</h3>"
    "<button id='el-id-9912-3'>提交</button>"
    "<div><label>用户名</label>"
    "<input id='el-id-2072-1' type='text' placeholder='用户名'></div>"
    "<div><label>密码</label>"
    "<input id='el-id-2072-2' type='password' placeholder='密码'></div>"
    "</body></html>"
)

# Element Plus 风格场景：按钮带 BEM 类、内部嵌套 <span>；输入框带 el-input__inner
PAGE_EP = (
    "data:text/html;charset=utf-8,"
    "<!DOCTYPE html><html><head><style>body{font-family:sans-serif;padding:20px}"
    ".el-button{display:inline-block;padding:8px 16px}"
    ".el-input__inner{display:block;margin-top:4px}</style></head>"
    "<body>"
    "<h3>EP Demo</h3>"
    "<div><label>用户名</label><input class='el-input__inner' type='text' placeholder='用户名'></div>"
    "<button class='el-button el-button--primary'><span>登录</span></button>"
    "</body></html>"
)

# Element Plus 风格侧边菜单：ul.el-menu > li.el-sub-menu > div.el-sub-menu__title(含文本)
# 复现用户反馈的失败场景（绩效管理菜单项点击超时，旧逻辑退化为 div:nth-of-type(6) 结构链）
# 注：data: URL 中的中文会被 Chromium 百分号编码，故不在此放 <style>（避免超 page_url 列 500 上限）
PAGE_EP_MENU = (
    "data:text/html;charset=utf-8,"
    "<!DOCTYPE html><html><head></head>"
    "<body>"
    "<ul class='el-menu el-menu--vertical'>"
    "<li class='el-sub-menu'><div class='el-sub-menu__title'>系统管理</div></li>"
    "<li class='el-sub-menu'><div class='el-sub-menu__title'>绩效管理</div></li>"
    "<li class='el-sub-menu'><div class='el-sub-menu__title'>用户中心</div></li>"
    "</ul>"
    "</body></html>"
)


# 登录表单：输入账号密码后直接敲 Enter 提交（用户反馈的真实操作方式）
# 注：不放中文，避免 data: URL 百分号编码后超出 page_url(500) 列上限
PAGE_LOGIN = (
    "data:text/html;charset=utf-8,"
    "<!DOCTYPE html><html><head></head>"
    "<body>"
    "<form id='lf' onsubmit='return false'>"
    "<input class='el-input__inner' name='username' type='text' placeholder='Username'>"
    "<input class='el-input__inner' name='password' type='password' placeholder='Password'>"
    "<button type='submit'>Sign in</button>"
    "</form>"
    "</body></html>"
)


def drive(page, url):
    page.on('console', None)  # 由调用方已绑定
    page.goto(url, wait_until='domcontentloaded')
    return page


def run_recording(url, actions):
    """通用录制：actions(page) 在已绑定 console 的页面上操作。"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        ctx = b.new_context()
        page = ctx.new_page()
        # 用 PopupRecorder 的真实回调
        rec = actions.rec
        page.on('console', rec._on_console)
        page.add_init_script(RECORDER_INIT_SCRIPT)
        page.goto(url, wait_until='domcontentloaded')
        actions.act(page)
        page.wait_for_timeout(800)
        b.close()


class _Actions:
    def __init__(self, rec, fn):
        self.rec = rec
        self.fn = fn

    def act(self, page):
        self.fn(page)


def test_basic():
    suffix = _uuid.uuid4().hex[:8]
    uname = f'rec_tester_{suffix}'
    user = User.objects.create_user(username=uname, password='x')
    # 绝不复用真实项目：必须自建临时项目，收尾只删自己建的（历史上曾误删开发库真实项目）
    project = UiProject.objects.create(name=f'tmp_rec_proj_{suffix}', owner=user)
    client = APIClient()
    client.force_authenticate(user=user)
    case_name = f'E2E 录制用例_{suffix}'

    session = RecordingSession.objects.create(project=project, created_by=user, base_url=PAGE)
    rec = PopupRecorder(session_id=str(session.id), base_url=PAGE,
                        project_id=str(project.id), user_id=user.id, headless=True)
    run_recording(PAGE, _Actions(rec, lambda page: (
        page.click('#b1'),
        page.fill('#u', 'alice'),
        page.fill('#p', 'secret'),
        page.select_option('#role', 'user'),
    )))

    event_count = rec.stop()
    print('[E2E] buffered events =', event_count)
    assert event_count > 0
    flushed = rec.flush_events_to_db()
    assert flushed == event_count
    assert RecordingEvent.objects.filter(session=session).count() == event_count

    resp = client.post(
        f'/api/ui-automation/recordings/{session.id}/save-as-testcase/',
        {'name': case_name, 'description': '', 'priority': 'medium'}, format='json',
    )
    assert resp.status_code in (200, 201), resp.content.decode('utf-8')
    assert TestCase.objects.filter(name=case_name).count() == 1
    steps = TestCaseStep.objects.filter(test_case__name=case_name)
    assert steps.count() > 0
    for s in steps.order_by('step_number'):
        print(f'  step#{s.step_number} {s.action_type} elem={s.element.name if s.element else None} val={s.input_value!r}')
    print('[E2E] basic PASS')

    # 清理
    TestCase.objects.filter(name=case_name).delete()
    RecordingSession.objects.filter(id=session.id).delete()
    UiProject.objects.filter(id=project.id).delete()
    User.objects.filter(username=uname).delete()


def test_dynamic_id():
    suffix = _uuid.uuid4().hex[:8]
    uname = f'rec_tester_{suffix}'
    user = User.objects.create_user(username=uname, password='x')
    project = UiProject.objects.create(name=f'tmp_rec_dyn_{suffix}', owner=user)
    client = APIClient()
    client.force_authenticate(user=user)
    case_name = f'E2E 动态ID_{suffix}'

    session = RecordingSession.objects.create(project=project, created_by=user, base_url=PAGE_DYN)
    rec = PopupRecorder(session_id=str(session.id), base_url=PAGE_DYN,
                        project_id=str(project.id), user_id=user.id, headless=True)
    run_recording(PAGE_DYN, _Actions(rec, lambda page: (
        page.click('#el-id-9912-3'),
        page.fill('#el-id-2072-1', 'alice'),
        page.fill('#el-id-2072-2', 'secret'),
    )))
    event_count = rec.stop()
    assert event_count >= 3, f'动态id场景事件不足: {event_count}'
    rec.flush_events_to_db()

    resp = client.post(
        f'/api/ui-automation/recordings/{session.id}/save-as-testcase/',
        {'name': case_name, 'description': '', 'priority': 'medium'}, format='json',
    )
    assert resp.status_code in (200, 201), resp.content.decode('utf-8')

    # 断言1：用户名输入框以稳定定位器（placeholder）存储，而非动态 id
    inp_el = Element.objects.filter(project=project, locator_value='用户名',
                                    locator_strategy__name='placeholder').first()
    assert inp_el, '动态id输入框未以稳定定位器(placeholder)存储 -> 仍可能用了动态id'
    # 断言2：生成了候选链
    assert inp_el.backup_locators, '动态id场景未生成候选链 backup_locators'
    print(f'[E2E] 用户名输入框: 主={inp_el.locator_strategy.name}={inp_el.locator_value!r} '
          f'候选链={inp_el.backup_locators}')
    # 断言3：整个项目不应存在以 el-id 动态 id 作主定位器的元素
    bad = Element.objects.filter(project=project, locator_strategy__name='id',
                                 locator_value__startswith='el-id')
    assert not bad.exists(), '存在以动态 el-id 作主定位器的元素（根因未修复）'
    # 断言4：提交按钮以文本稳定定位（而非 el-id）
    btn = Element.objects.filter(project=project, locator_value__contains='提交').first()
    assert btn and btn.locator_strategy.name != 'id', '提交按钮错误使用了动态id'
    print(f'[E2E] 提交按钮: 主={btn.locator_strategy.name}={btn.locator_value!r}')
    print('[E2E] dynamic-id PASS')

    TestCase.objects.filter(name=case_name).delete()
    RecordingSession.objects.filter(id=session.id).delete()
    UiProject.objects.filter(id=project.id).delete()
    User.objects.filter(username=uname).delete()


def test_choose_locator_unit():
    # primary 0 匹配，backup[0] 1 匹配 -> 返回 backup[0]
    def cf1(s, v):
        return 1 if (s, v) == ('css', '.ok') else 0
    assert choose_locator('css', '#missing', [{'strategy': 'css', 'value': '.ok'}], cf1) == ('css', '.ok')

    # primary 1 匹配 -> 直接返回 primary（不浪费回退）
    def cf2(s, v):
        return 1 if (s, v) == ('css', '#good') else 0
    assert choose_locator('css', '#good', [{'strategy': 'css', 'value': '.other'}], cf2) == ('css', '#good')

    # 全部 0 匹配 -> 退回主定位器
    def cf3(s, v):
        return 0
    assert choose_locator('css', '#x', [{'strategy': 'css', 'value': '.y'}], cf3) == ('css', '#x')

    # 主定位器歧义(>1)，backup 精确(1) -> 返回 backup
    def cf4(s, v):
        return 2 if (s, v) == ('css', '#amb') else (1 if (s, v) == ('name', 'u') else 0)
    assert choose_locator('css', '#amb', [{'strategy': 'name', 'value': 'u'}], cf4) == ('name', 'u')

    print('[E2E] choose_locator unit PASS')


class _FakeRec:
    """仅用于并发上限单测的占位对象（register_recorder 只读取 session_id）。"""
    def __init__(self, sid):
        self.session_id = sid


def test_concurrency_limit():
    """验证并发录制上限：注册 MAX 个后可再注册会被拒绝（抛 RuntimeError）。"""
    fakes = []
    try:
        for i in range(MAX_CONCURRENT_RECORDERS):
            fr = _FakeRec('test-limit-%d' % i)
            register_recorder(fr)
            fakes.append(fr)
        over = _FakeRec('test-limit-over')
        raised = False
        try:
            register_recorder(over)
        except RuntimeError:
            raised = True
        assert raised, '超过并发上限后仍允许注册 -> 上限未生效'
        print('[E2E] concurrency limit PASS (MAX=%d)' % MAX_CONCURRENT_RECORDERS)
    finally:
        for fr in fakes:
            unregister_recorder(fr.session_id)
        unregister_recorder('test-limit-over')


def test_ep_recording():
    """验证 Element Plus 组件感知录制：点击按钮内部 <span> 时，应回溯到带稳定
    BEM 类的 <button>，并生成「稳定 class + 文本」复合候选（button.el-button:has-text(...)）。"""
    suffix = _uuid.uuid4().hex[:8]
    uname = f'rec_tester_{suffix}'
    user = User.objects.create_user(username=uname, password='x')
    project = UiProject.objects.create(name=f'tmp_rec_ep_{suffix}', owner=user)
    client = APIClient()
    client.force_authenticate(user=user)
    case_name = f'E2E EP_{suffix}'

    session = RecordingSession.objects.create(project=project, created_by=user, base_url=PAGE_EP)
    rec = PopupRecorder(session_id=str(session.id), base_url=PAGE_EP,
                        project_id=str(project.id), user_id=user.id, headless=True)
    run_recording(PAGE_EP, _Actions(rec, lambda page: (
        page.fill('.el-input__inner', 'alice'),
        page.click('.el-button'),
    )))
    event_count = rec.stop()
    assert event_count >= 2, f'EP 场景事件不足: {event_count}'
    rec.flush_events_to_db()

    resp = client.post(
        f'/api/ui-automation/recordings/{session.id}/save-as-testcase/',
        {'name': case_name, 'description': '', 'priority': 'medium'}, format='json',
    )
    assert resp.status_code in (200, 201), resp.content.decode('utf-8')

    # 登录按钮：应解析到 <button>（而非内部 <span>），并带有 EP 复合候选
    btn = Element.objects.filter(project=project, locator_value__contains='登录').first()
    assert btn, '未找到登录按钮元素'
    backups = btn.backup_locators or []
    composite = [c for c in backups
                 if c.get('strategy') == 'css' and ':has-text("登录")' in c.get('value', '')]
    stable_class = [c for c in backups
                    if c.get('strategy') == 'css' and 'el-button' in c.get('value', '')]
    assert composite or stable_class, '登录按钮未生成 EP 组件感知候选(复合/稳定class)'
    # 主定位器不应是内部 <span> 的纯文本（应回溯到 button）
    assert btn.locator_strategy.name != 'id' or not btn.locator_value.startswith('el-id'), \
        '登录按钮错误使用了动态id'
    print(f'[E2E] 登录按钮: 主={btn.locator_strategy.name}={btn.locator_value!r} 候选数={len(backups)}')
    print(f'[E2E] 候选含EP复合: {bool(composite)} / 稳定class: {bool(stable_class)}')
    print('[E2E] ep-recording PASS')

    TestCase.objects.filter(name=case_name).delete()
    RecordingSession.objects.filter(id=session.id).delete()
    UiProject.objects.filter(id=project.id).delete()
    User.objects.filter(username=uname).delete()


def test_ep_menu():
    """验证 EP 侧边菜单子项点击不再退化为脆弱的 nth-of-type 结构链。

    复现用户失败场景：点击「绩效管理」菜单标题，其 DOM 为
    ul.el-menu > li.el-sub-menu > div.el-sub-menu__title(文本)。
    旧逻辑主定位器为 'div:nth-of-type(N) > ...el-sub-menu__title'（绝对位置索引，
    菜单顺序一变即错位，且 EP 顶层是 li 不是 div 导致 0 匹配→超时）。
    修复后主定位器应使用 class:has-text 文本锚定，绝不含 nth-of-type。
    """
    suffix = _uuid.uuid4().hex[:8]
    uname = f'rec_menu_{suffix}'
    user = User.objects.create_user(username=uname, password='x')
    # 绝不复用真实项目：必须自建临时项目，收尾只删自己建的（历史上曾误删开发库真实项目）
    project = UiProject.objects.create(name=f'tmp_rec_menu_{suffix}', owner=user)
    client = APIClient()
    client.force_authenticate(user=user)
    case_name = f'E2E 菜单录制_{suffix}'

    session = RecordingSession.objects.create(project=project, created_by=user, base_url='about:blank')
    rec = PopupRecorder(session_id=str(session.id), base_url=PAGE_EP_MENU,
                        project_id=str(project.id), user_id=user.id, headless=True)

    run_recording(PAGE_EP_MENU, _Actions(rec,
        lambda page: page.locator('div.el-sub-menu__title:has-text("绩效管理")').click()))
    rec.stop()
    rec.flush_events_to_db()

    resp = client.post(
        f'/api/ui-automation/recordings/{session.id}/save-as-testcase/',
        {'name': case_name, 'description': '', 'priority': 'medium'}, format='json',
    )
    assert resp.status_code in (200, 201), resp.content.decode('utf-8')

    el = Element.objects.filter(project=project, locator_value__contains='绩效管理').first()
    assert el, '未找到菜单标题元素(绩效管理)'
    # 关键断言：主定位器必须文本锚定，绝不能含脆弱的 nth-of-type 位置索引
    assert 'nth-of-type' not in el.locator_value, f'菜单标题仍用脆弱位置定位: {el.locator_value}'
    assert (':has-text' in el.locator_value) or (el.locator_strategy.name == 'text'), \
        f'菜单标题未用文本锚定: {el.locator_strategy.name}={el.locator_value}'
    print(f'[E2E] 菜单标题: 主={el.locator_strategy.name}={el.locator_value!r}')
    print('[E2E] ep-menu PASS')

    TestCase.objects.filter(name=case_name).delete()
    RecordingSession.objects.filter(id=session.id).delete()
    UiProject.objects.filter(id=project.id).delete()
    User.objects.filter(username=uname).delete()


def test_ep_text_ambiguity():
    """验证 Element Plus 按钮（<button><span>文本</span></button>）的文本定位歧义修复。

    这种结构下 get_by_text(文本) 会同时命中 button 与 span（2 个），
    历史上导致 Playwright strict-mode 冲突而回放失败。修复后 choose_locator 仍选
    text 候选，且执行时取 .first 恰好命中 1 个（按钮），点击不再冲突。
    """
    from playwright.sync_api import sync_playwright
    html = (
        '<button id="b"><span>提交</span></button>'
        '<button id="c"><span>取消</span></button>'
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)

        def cf(s, v):
            if s == 'text':
                return page.get_by_text(v).count()
            return page.locator(v).count()

        strat, val = choose_locator('text', '提交', [], cf)
        assert (strat, val) == ('text', '提交'), '文本歧义应回退到 text 候选'
        # 执行时取 .first 必须恰好命中 1 个可点击元素
        assert page.get_by_text('提交').first.count() == 1, '.first 应恰好命中 1 个(按钮)'
        # 点击 .first 不应抛 strict mode 冲突
        page.get_by_text('提交').first.click()
        browser.close()
    print('[E2E] ep-text-ambiguity PASS')


def test_key_press():
    """验证键盘操作录制：输入账号密码后按 Enter 提交，必须录出 key_press 事件，
    并在 save-as-testcase 时生成 action_type='keyPress' 的步骤。

    复现用户反馈：登录用 Enter 提交但没被录制 -> 回放时缺一步 -> 后续步骤整体错位，
    菜单还没渲染就去点，导致「元素超时」。
    同时验证顺序：输入防抖(700ms)必须在按键前 flush，不能出现「先回车后输入」。
    """
    suffix = _uuid.uuid4().hex[:8]
    uname = f'rec_key_{suffix}'
    user = User.objects.create_user(username=uname, password='x')
    project = UiProject.objects.create(name=f'tmp_rec_key_{suffix}', owner=user)
    client = APIClient()
    client.force_authenticate(user=user)
    case_name = f'E2E 键盘录制_{suffix}'

    session = RecordingSession.objects.create(project=project, created_by=user, base_url='about:blank')
    rec = PopupRecorder(session_id=str(session.id), base_url=PAGE_LOGIN,
                        project_id=str(project.id), user_id=user.id, headless=True)

    run_recording(PAGE_LOGIN, _Actions(rec, lambda page: (
        page.fill('input[name="username"]', 'alice'),
        page.fill('input[name="password"]', 'secret'),
        page.press('input[name="password"]', 'Enter'),
    )))
    rec.stop()
    rec.flush_events_to_db()

    events = list(RecordingEvent.objects.filter(session=session).order_by('sequence'))
    types = [e.event_type for e in events]
    print('[E2E] key_press 录制事件序列 =', types)
    assert 'key_press' in types, f'Enter 键未被录制，事件序列={types}'
    # 顺序断言：两次输入必须在按键之前（防抖 flush 生效）
    kp_idx = types.index('key_press')
    assert types[:kp_idx].count('input') >= 2, f'按键前缺少输入事件（顺序错乱）: {types}'
    kp_event = events[kp_idx]
    assert (kp_event.extra or {}).get('key') == 'Enter', f'按键值不正确: {kp_event.extra}'
    # 浏览器隐式提交会对 submit 按钮合成一次 click(detail=0)，不能重复录进来
    assert 'click' not in types, f'合成点击未被过滤，回放会重复提交: {types}'

    resp = client.post(
        f'/api/ui-automation/recordings/{session.id}/save-as-testcase/',
        {'name': case_name, 'description': '', 'priority': 'medium'}, format='json',
    )
    assert resp.status_code in (200, 201), resp.content.decode('utf-8')

    steps = list(TestCaseStep.objects.filter(test_case__name=case_name).order_by('step_number'))
    for s in steps:
        print(f'  step#{s.step_number} {s.action_type} elem={s.element.name if s.element else None} '
              f'val={s.input_value!r} key={s.key_value!r}')
    actions = [s.action_type for s in steps]
    assert 'keyPress' in actions, f'未生成 keyPress 步骤: {actions}'
    kp_step = steps[actions.index('keyPress')]
    assert kp_step.key_value == 'Enter', f'keyPress 步骤未存按键值: {kp_step.key_value!r}'
    assert kp_step.element is not None, 'keyPress 步骤未绑定目标元素'
    # 顺序：两个 fill 在 keyPress 之前
    assert actions[:actions.index('keyPress')].count('fill') >= 2, f'步骤顺序错乱: {actions}'
    print('[E2E] key-press PASS')

    TestCase.objects.filter(name=case_name).delete()
    RecordingSession.objects.filter(id=session.id).delete()
    UiProject.objects.filter(id=project.id).delete()
    User.objects.filter(username=uname).delete()


def test_key_press_replay():
    """验证 keyPress 步骤能被异步 Playwright 引擎真正执行（Enter 提交表单）。"""
    import asyncio
    from apps.ui_automation.playwright_engine import PlaywrightTestEngine

    class _Step:
        action_type = 'keyPress'
        key_value = 'Enter'
        input_value = ''
        assert_value = ''
        assert_type = ''
        wait_time = 5000

    async def _run():
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                "<form id='lf' onsubmit=\"document.title='SUBMITTED';return false\">"
                "<input name='password' type='password'></form>"
            )
            engine = PlaywrightTestEngine.__new__(PlaywrightTestEngine)
            engine.page = page
            engine.context = page.context
            ok, log, _ = await engine.execute_step(_Step(), {
                'locator_strategy': 'css', 'locator_value': 'input[name="password"]',
                'name': '密码框', 'backup_locators': [],
            })
            title = await page.title()
            await browser.close()
            return ok, log, title

    ok, log, title = asyncio.run(_run())
    assert ok, f'keyPress 回放失败: {log}'
    assert title == 'SUBMITTED', f'Enter 未真正提交表单, title={title!r}'
    print('[E2E] key-press replay PASS')


def test_async_count_awaited():
    """回归：异步引擎 choose_locator 的 count_fn 必须 await。

    历史 bug：`.count()` 未 await 返回协程对象，导致候选回退完全失效，
    失败日志打印 `<coroutine object Locator.count ...> 个匹配`。
    """
    import asyncio
    from apps.ui_automation.playwright_engine import PlaywrightTestEngine

    async def _run():
        from playwright.async_api import async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content("<div class='menu-title'>Marketing</div>")
            engine = PlaywrightTestEngine.__new__(PlaywrightTestEngine)
            engine.page = page
            backups = [{'strategy': 'css', 'value': 'div.menu-title'}]
            resolved = await engine._resolve_candidate(page, 'css', 'div.nope', backups)
            diag = await engine._candidate_diagnosis(
                {'locator_strategy': 'css', 'locator_value': 'div.nope',
                 'backup_locators': backups}, resolved[0], resolved[1])
            await browser.close()
            return resolved, diag

    resolved, diag = asyncio.run(_run())
    assert resolved == ('css', 'div.menu-title'), f'候选回退未生效: {resolved}'
    assert 'coroutine' not in diag, f'诊断仍打印协程对象（未 await）: {diag}'
    assert '1 个匹配' in diag, f'诊断未输出真实匹配数: {diag}'
    print('[E2E] async-count-awaited PASS')
    print(diag.strip())


def main():
    test_choose_locator_unit()
    test_async_count_awaited()
    test_key_press()
    test_key_press_replay()
    test_concurrency_limit()
    test_ep_recording()
    test_ep_menu()
    test_ep_text_ambiguity()
    test_basic()
    test_dynamic_id()
    print('\n[E2E] ALL PASS')


if __name__ == '__main__':
    main()
