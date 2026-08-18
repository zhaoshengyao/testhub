"""临时验证脚本：注入 admin session，打开流水线列表，点击「查看详情」，捕获 URL 与请求。
仅用于本地排查 runs/undefined bug，不修改业务数据。"""
import os, sys, django, importlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()
from django.contrib.auth import get_user_model
from django.conf import settings
SessionStore = importlib.import_module(settings.SESSION_ENGINE).SessionStore
from playwright.sync_api import sync_playwright

U = get_user_model()
u = U.objects.get(username='admin')
s = SessionStore()
s['_auth_user_id'] = str(u.id)
s['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'
s.modified = True
s.save()
print('SESSION_KEY=', s.session_key)

reqs = []
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context()
    ctx.add_cookies([{'name': 'sessionid', 'value': s.session_key, 'domain': '127.0.0.1', 'path': '/'}])
    page = ctx.new_page()
    page.on('request', lambda r: reqs.append(r.url) if 'pipeline/runs' in r.url else None)
    page.goto('http://127.0.0.1:3000/pipeline/runs', wait_until='domcontentloaded')
    page.wait_for_selector('tbody tr', timeout=15000)
    page.wait_for_timeout(1500)
    print('rows rendered:', page.locator('tbody tr').count())
    btn = page.locator('tbody tr').first.get_by_text('查看详情')
    btn.click()
    page.wait_for_timeout(2500)
    print('URL_AFTER_CLICK=', page.url())
    print('REQUESTS=')
    for r in reqs:
        print('  ', r)
    browser.close()
