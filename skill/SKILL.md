---
name: testhub-playwright-coverage
description: |-
  Use this skill when running full-menu or deep-CRUD Playwright UI/e2e coverage
  tests against the TestHub platform (Django 4.2 + DRF + Vue3 + Vite + Element
  Plus), or any Vue3+DRF app following the same conventions. It provides a proven
  helper library and specialized handlers that navigate every menu route, verify
  core resources can be created through the UI, and confirm via backend APIs. It
  encodes hard-won patterns for: icon-only create buttons (button[title=...]),
  el-dialog/el-drawer forms, vite-proxy API verification with JWT cookies, CSRF
  on POST, Sortable.js native-DnD drag fallback, and headless Chromium
  ERR_INSUFFICIENT_RESOURCES mitigation. Trigger on requests like "全菜单覆盖",
  "菜单功能测试", "deep CRUD e2e", "Playwright 覆盖所有页面/创建", or any
  broad UI smoke/coverage pass on this platform.
agent_created: true
---

# TestHub Playwright Coverage

## Overview

A reusable methodology + ready-to-run scripts for broad UI/e2e coverage of the
TestHub platform. Two tiers:

1. **Full-menu coverage** — navigate every menu route (navigation health), then
   attempt to *create* each core resource through the UI, confirm via API, and
   optionally fire main feature actions (AI chat, data factory).
2. **Specialized blind-spot handlers** — for pages whose create flow is NOT
   reachable by a generic "click 新建/创建 → fill form → submit" filler (icon
   buttons, multi-step forms, drag-to-build editors).

Both scripts run in **keep-data mode** by default (no cleanup) so QA can inspect
what was created. All created   records use a unique `PREFIX` (e.g.
  `__menu_cov_` plus a timestamp) for later lookup/filtering.

## When to use

- "跑一遍全菜单/所有页面的功能测试"
- "对每个资源做创建闭环验证"
- "把之前没覆盖到的页面也纳入回归"
- "Playwright 覆盖 TestHub 的 UI"（smoke / coverage / CRUD e2e）

## Preconditions

- Backend (`http://localhost:8000`) and frontend dev server (`http://localhost:3000`,
  vite proxy) are running; MySQL up.
- Playwright chromium installed in the project venv: `venv312/Scripts/python.exe`
  (Playwright 1.57.x). Run scripts with that interpreter, never bare `python`.
- Admin credentials `admin / Admin@123456` (adjust in script constants).
- Keep-data requirement: do NOT delete created records unless the user explicitly
  asks (dangerous operation — confirm first per user policy).

## Reusable helper library (copy into any coverage script)

Paste these into a new sync_playwright script. They were battle-tested across the
whole menu and handle Element Plus quirks:

```python
def btn(page, text): return page.locator("button", has_text=text).first
def click_btn(page, text, timeout=8000):
    b = btn(page, text); b.wait_for(state="visible", timeout=timeout); b.click(timeout=timeout)

def dialog(page):
    """Visible create container: prefer .el-dialog, fall back to .el-drawer."""
    d = page.locator(".el-dialog").filter(visible=True)
    if d.count(): return d.last
    dr = page.locator(".el-drawer").filter(visible=True)
    if dr.count(): return dr.last
    return d

def form_item(scope, label): return scope.locator(".el-form-item", has_text=label).first
def fill_field(scope, label, value):
    it = form_item(scope, label); el = it.locator("input, textarea").first; el.fill(value); return el
def fill_by_placeholder(scope, placeholder, value):
    el = scope.locator(f"input[placeholder='{placeholder}'], textarea[placeholder='{placeholder}']").first
    el.fill(value); return el
def radio_pick(scope, text):
    scope.locator("label.el-radio, label.el-radio-button", has_text=text).first.click(timeout=6000)

def submit_in_dialog(page, dlg, texts=("确定","创建","保存","提交","新增","连接")):
    for t in texts:
        loc = dlg.locator("button", has_text=t).filter(visible=True)
        if loc.count():
            try: loc.first.click(timeout=6000); return t
            except Exception: continue
    return None

def select_first_select(page, scope=None, timeout=8000):
    base = scope if scope is not None else page
    sel = base.locator(".el-select").filter(visible=True).first
    sel.wait_for(state="visible", timeout=timeout); sel.click(); page.wait_for_timeout(500)
    opt = page.locator(".el-select-dropdown__item").filter(visible=True).first
    opt.wait_for(state="visible", timeout=timeout); opt.click(); page.wait_for_timeout(400)
    page.keyboard.press("Escape"); page.wait_for_timeout(200)

def csrf_token(page):
    for c in page.context.cookies():
        if c["name"] == "csrftoken": return c["value"]
    return ""

def api_get(page, path):
    # MUST go through the vite proxy (BASE + "/api") so the JWT cookie is sent.
    r = page.request.get(BASE + "/api" + path, timeout=8000); return r.status, r.json()
```

## Critical gotchas (read before writing any locator)

1. **Verify API through the vite proxy, not `:8000` directly.** Use
   `BASE + "/api" + path` (e.g. `http://localhost:3000/api/api-testing/collections/`).
   A direct `:8000/api-testing/...` call fails auth (no JWT cookie) → 401/404 and
   you'll wrongly think the create failed.
2. **Backend real prefix is often double-segment.** `api_testing` app registers
   `path('api-testing/', ...)` under `backend/urls.py`'s `path('api/', ...)` → the
   real path is `/api/api-testing/...`. The frontend baseURL already is `/api`, so
   frontend code must NOT add another `/api-testing` prefix (that yields a bogus
   double prefix). Other apps: `/api/mock-server/`, `/api/pipeline/`,
   `/api/ui-automation/`, `/api/app-automation/`, `/api/ai-generation/`,
   `/api/reviews/`, `/api/versions/`, `/api/variables/`, `/api/defects/`,
   `/api/testcases/`.
3. **POST requires `X-CSRFToken`.** DRF SessionAuthentication returns 403 without
   it. Pull the token from the `csrftoken` context cookie and send
   `headers={"X-CSRFToken": csrf_token(page)}`.
4. **Icon-only create buttons use `:title`, not text.** Locate via
   `button[title="创建集合"]`, `button[title="创建页面"]`. Some create buttons
   are hardcoded Chinese text → `button:has-text("手动创建")`,
   `button:has-text("添加远程设备")`, `button:has-text("保存用例")`.
5. **Sortable.js / vuedraggable native HTML5 DnD cannot be simulated by Playwright**
   (`drag_to` and even synthetic `DragEvent` with `dataTransfer.setData` do not move
   the item). Fall back to calling the same backend endpoint the UI's save button
   invokes (verify via API). See `scripts/specialized_handlers.py` → `h_scene_builder`.
6. **Headless Chromium hits `ERR_INSUFFICIENT_RESOURCES`** on heavy pages
   (echarts/monaco) after several script runs. Always launch with
   `args=["--disable-dev-shm-usage","--no-sandbox","--disable-gpu"]`, and restart
   the vite dev server with `NODE_OPTIONS=--max-old-space-size=8192` when it
   recurs. Kill stray chromium processes between runs.
7. **Vue i18n v9 bare-brace pitfall:** ensure test data / expected strings never
   contain `{{ }}` literal braces that the UI might render; UI code with
   `{{var.xxx}}` triggers `Message compilation error` console noise (not a failure).
8. **Keep-data mode:** never auto-clean. Log created ids; let the user decide.

## Workflow A — Full-menu coverage

1. Read `references/testhub_selector_map.md` for the current `MENUS` route list and
   the generic-vs-specialized split.
2. Copy `scripts/full_menu_coverage.py`. It already implements:
   - Phase A: navigate all `MENUS` routes, record `loaded` / `fatal_error` /
     `console_errors` / `http_errors`.
   - Phase B: call `SPECIAL` handlers (Mock project/route, api/ui/app projects,
     review template/version, pipeline, defect, review, testcase) then `GENERIC`
     handlers (icon/drawer/standalone-create-route forms) for the rest.
   - Phase C: fire AI chat + data factory actions.
   - Writes `playwright_menu_full_coverage_result.json`, keeps all data.
3. Run with `venv312/Scripts/python.exe scripts/full_menu_coverage.py`.
4. If a route shows `ERR_INSUFFICIENT_RESOURCES`, re-run that single page after
   restarting vite; it is a test-env artifact, not a product bug.

## Workflow B — Specialized blind-spot handlers

For pages the generic filler cannot reach (icon buttons, multi-step, drag editors):
use `scripts/specialized_handlers.py`. Each `h_*` function is hand-written against
the page's real DOM (confirmed via source read / Explore). Current coverage of the
6 known blind spots (4/5 auto-create OK, 1 design note, 1 env-dependent):

| Page | Route | Approach | Result |
|---|---|---|---|
| 接口管理 | `/api-testing/interfaces` | `button[title="创建集合"]` → fill name → 创建 | ✅ |
| UI元素管理 | `/ui-automation/elements-enhanced` | `button[title="创建页面"]` → fill name → 确定 | ✅ |
| APP元素 | `/app-automation/elements` | `手动创建` → radio 坐标元素 → x/y → 保存 | ✅ |
| 用例编排 | `/app-automation/scene-builder` | Sortable.js drag un-simulable → POST `/api/app-automation/test-cases/` | ✅ (api-fallback) |
| APP用例管理 | `/app-automation/test-cases` | no create button (entry in scene-builder) | ℹ️ note |
| 设备管理 | `/app-automation/devices` | `添加远程设备` → connect | ⚠️ env-dependent (needs ADB device) |

When adding a new blind-spot page: read its `.vue` source (or use the Explore
agent) to extract the exact trigger button, required fields, and submit API;
encode a dedicated `h_*` handler.

## Bundled resources

- `scripts/full_menu_coverage.py` — proven full-menu navigation + creation + action
  coverage script (keep-data).
- `scripts/specialized_handlers.py` — proven 6-page blind-spot specialized
  handlers (icon buttons, radios, drag fallback, env-dependent device connect).
- `references/testhub_selector_map.md` — concrete route/selector/API map: the
  `MENUS` list, the generic-vs-specialized route split, per-page create buttons,
  required fields, and submit APIs for the blind spots.

## Keep these out of version control

The scripts write result JSONs next to themselves and create prefixed DB records.
Do NOT commit `playwright_*.py`, `playwright_*.json`, or test records. The `.gitignore`
already excludes `playwright_*.py|json`, `pw_*.png`, and `.workbuddy/`.
