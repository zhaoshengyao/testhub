# -*- coding: utf-8 -*-
"""诊断：直接通过 API 创建 Mock 路由，抓取后端真实错误。"""
import json, time
from playwright.sync_api import sync_playwright

BASE = "http://localhost:3000"
API = "http://localhost:8000"
USER, PASS = "admin", "Admin@123456"

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context()
    page = ctx.new_page()
    page.goto(BASE + "/login", wait_until="domcontentloaded"); page.wait_for_timeout(1000)
    page.fill('input[placeholder*="用户名"], input[placeholder*="账号"]', USER)
    page.fill('input[type="password"]', PASS)
    page.click('button:has-text("登录")'); page.wait_for_timeout(2500)

    def get(path):
        return page.request.get(API + path)
    def post(path, data):
        csrf = ""
        for c in page.context.cookies():
            if c["name"] == "csrftoken": csrf = c["value"]
        return page.request.post(API + path, data=json.dumps(data),
                                 headers={"X-CSRFTOKEN": csrf, "Content-Type": "application/json"})
    def delete(path):
        csrf = ""
        for c in page.context.cookies():
            if c["name"] == "csrftoken": csrf = c["value"]
        return page.request.delete(API + path, headers={"X-CSRFTOKEN": csrf})

    # 先建一个 mock 项目，再在其下建路由，排查后端是否真有 bug
    pr = post("/api/mock-server/projects/", {"name": "__diag_proj__", "description": "diag", "cors_enabled": True})
    print("POST project:", pr.status, pr.text()[:200])
    pj = pr.json()
    pid = pj.get("id")
    print("created project id:", pid)

    payload = {
        "name": "__diag_route__",
        "project": pid,
        "path": "/api/diag-test",
        "method": "GET",
        "status_code": 200,
        "content_type": "application/json",
        "response_body": "hello",
    }
    r2 = post("/api/mock-server/routes/", payload)
    print("POST route status:", r2.status)
    try:
        print("POST route body:", r2.text()[:600])
    except Exception as e:
        print("body err", e)
    # 清理
    if r2.status in (200, 201):
        new_id = r2.json().get("id")
        print("cleanup:", delete(f"/api/mock-server/routes/{new_id}/").status)
    b.close()
