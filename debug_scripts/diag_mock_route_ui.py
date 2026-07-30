# -*- coding: utf-8 -*-
"""诊断 Mock路由 UI 提交：捕获真实发出的请求体与后端响应。"""
import time, json
from playwright.sync_api import sync_playwright

BASE = "http://localhost:3000"
API = "http://localhost:8000"
USER, PASS = "admin", "Admin@123456"
TS = time.strftime("%H%M%S")
PREFIX = f"__diag_ui_{TS}__"

captured = []

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context()
    page = ctx.new_page()

    def on_request(req):
        try:
            if req.method != "POST":
                return
            captured.append({"type": "request", "method": req.method, "url": req.url[-55:],
                             "body": str(req.post_data or "")[:400]})
        except Exception as e:
            captured.append({"type": "req_err", "text": str(e)[:120]})
    def on_response(resp):
        try:
            if resp.request.method != "POST":
                return
            captured.append({"type": "response", "status": resp.status,
                             "url": resp.url[-55:], "body": resp.text()[:400]})
        except Exception as e:
            captured.append({"type": "resp_err", "text": str(e)[:120]})
    def on_console(msg):
        try:
            if msg.type == "error":
                captured.append({"type": "console_error", "text": msg.text[:200]})
        except Exception:
            pass
    def on_pageerror(err):
        try:
            captured.append({"type": "pageerror", "text": str(err)[:200]})
        except Exception:
            pass
    page.on("request", on_request)
    page.on("response", on_response)
    page.on("console", on_console)
    page.on("pageerror", on_pageerror)

    page.goto(BASE + "/login", wait_until="domcontentloaded"); page.wait_for_timeout(1200)
    try:
        page.fill('input[placeholder*="用户名"], input[placeholder*="账号"]', USER, timeout=4000)
    except Exception:
        page.locator('input[type="text"]').first.fill(USER, timeout=4000)
    page.fill('input[type="password"]', PASS, timeout=4000)
    page.click("button:has-text('登录')"); page.wait_for_timeout(3000)

    # 1) 创建 Mock 项目
    page.goto(BASE + "/mock-server/projects", wait_until="domcontentloaded"); page.wait_for_timeout(2000)
    page.click("button:has-text('common.create')")
    dlg = page.locator(".el-dialog").filter(visible=True).last
    dlg.wait_for(state="visible", timeout=8000); page.wait_for_timeout(500)
    dlg.locator(".el-form-item:has-text('项目名称') input").first.fill(PREFIX + "Proj")
    dlg.locator("textarea").first.fill("diag")
    dlg.locator("button:has-text('确定')").click(); page.wait_for_timeout(2200)

    # 2) 进入路由页，顶部筛选项目（预填 projectId）
    page.goto(BASE + "/mock-server/routes", wait_until="domcontentloaded"); page.wait_for_timeout(2000)
    top_sel = page.locator(".filter-bar .el-select").first
    top_sel.click(); page.wait_for_timeout(500)
    item = page.locator(".el-select-dropdown__item", has_text=PREFIX + "Proj").first
    item.wait_for(state="visible", timeout=8000); item.click(); page.wait_for_timeout(1500)

    # 3) 点击创建
    page.click("button:has-text('common.create')")
    dlg = page.locator(".el-dialog").filter(visible=True).last
    dlg.wait_for(state="visible", timeout=8000); page.wait_for_timeout(500)
    # 读取 dialog 内「选择项目」当前显示值，判断预填是否生效
    proj_display = dlg.locator(".el-form-item:has-text('选择项目') .el-select").first.inner_text(timeout=2000)
    print("DIALOG project select display:", repr(proj_display), flush=True)
    dlg.locator(".el-form-item:has-text('路由名称') input").first.fill(PREFIX + "Route")
    dlg.locator(".el-form-item:has-text('请求路径') input").first.fill("/api/diag-ui")
    dlg.locator("textarea").first.fill("diag body")
    page.wait_for_timeout(300)
    # 打印提交前各字段的值
    try:
        nm = dlg.locator(".el-form-item:has-text('路由名称') input").first.input_value()
        pt = dlg.locator(".el-form-item:has-text('请求路径') input").first.input_value()
        pr = dlg.locator(".el-form-item:has-text('选择项目') .el-select").first.inner_text()
        print(f"BEFORE name={nm!r} path={pt!r} project={pr!r}", flush=True)
    except Exception as e:
        print("read vals err", str(e)[:120], flush=True)
    dlg.locator("button:has-text('确定')").click(); page.wait_for_timeout(2500)
    # 提交后读取校验错误 + 对话框可见性 + 组件层面诊断
    try:
        errs = dlg.locator(".el-form-item__error").all_inner_texts()
        print("VALIDATION ERRORS:", json.dumps(errs, ensure_ascii=False), flush=True)
    except Exception as e:
        print("read errs err", str(e)[:120], flush=True)
    try:
        print("DIALOG STILL VISIBLE:", dlg.is_visible(), flush=True)
    except Exception as e:
        print("vis err", str(e)[:120], flush=True)
    try:
        comp = page.evaluate("""() => {
          const dlg = [...document.querySelectorAll('.el-dialog')].find(d => d.offsetParent !== null);
          if (!dlg) return 'no visible dialog';
          const formEl = dlg.querySelector('.el-form');
          let node = formEl && formEl.__vueParentComponent;
          while (node) {
            if (node.setupState && node.setupState.formData) {
              const fd = node.setupState.formData;
              return { project: fd.project, name: fd.name, path: fd.path,
                       rhs: fd.response_headers_str, hasFormRef: !!node.setupState.formRef };
            }
            node = node.parent;
          }
          return 'no formData found in tree';
        }""")
        print("FORM DATA CHECK:", comp, flush=True)
    except Exception as e:
        print("eval err", str(e)[:120], flush=True)
    # 直接调用 validate() 看 reject 原因
    try:
        vres = page.evaluate("""async () => {
          const dlg = [...document.querySelectorAll('.el-dialog')].find(d => d.offsetParent !== null);
          const formEl = dlg.querySelector('.el-form');
          const c = formEl.__vueParentComponent;
          try {
            const ok = await c.exposed.validate();
            return 'VALIDATE_OK:' + JSON.stringify(ok);
          } catch (e) {
            return 'VALIDATE_REJECT:' + (e && e.message ? e.message : JSON.stringify(e));
          }
        }""")
        print("VALIDATE CALL:", vres, flush=True)
    except Exception as e:
        print("validate eval err", str(e)[:120], flush=True)

    print("=== PAGE ERRORS ===", flush=True)
    print(json.dumps([c for c in captured if c.get("type") in ("pageerror","req_err","resp_err")], ensure_ascii=False, indent=2), flush=True)
    print("=== ROUTE REQUESTS ===", flush=True)
    print(json.dumps([c for c in captured if "mock-server/routes" in c.get("url","") or (c.get("type")=="response" and "routes" in c.get("url",""))], ensure_ascii=False, indent=2), flush=True)

    # 清理（带 CSRF）
    csrf = ""
    for c in page.context.cookies():
        if c["name"] == "csrftoken":
            csrf = c["value"]
    for path in ("/api/mock-server/routes/", "/api/mock-server/projects/"):
        try:
            r = page.request.get(API + path, timeout=8000)
            data = r.json()
            items = data.get("results", data) if isinstance(data, dict) else []
            for it in items:
                if isinstance(it, dict) and str(it.get("name", "")).startswith(PREFIX):
                    did = it.get("id")
                    rr = page.request.delete(API + path + str(did) + "/",
                                            headers={"X-CSRFTOKEN": csrf} if csrf else {}, timeout=8000)
                    print(f"cleanup {path} id={did}: {rr.status}", flush=True)
        except Exception as e:
            print("cleanup err", str(e)[:120], flush=True)
    b.close()
print("done")
