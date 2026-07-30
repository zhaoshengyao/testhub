import time
from playwright.sync_api import sync_playwright
BASE="http://localhost:3000"; USER,PASS="admin","Admin@123456"
errs=[]
with sync_playwright() as p:
    b=p.chromium.launch(headless=True,args=["--disable-dev-shm-usage","--no-sandbox","--disable-gpu"])
    pg=b.new_context().new_page()
    pg.on("console", lambda m: errs.append(m.text[:120]) if (m.type=="error" and "Message compilation" in m.text) else None)
    pg.goto(BASE+"/login",wait_until="domcontentloaded"); pg.wait_for_timeout(1000)
    try: pg.fill('input[placeholder*="用户名"], input[placeholder*="账号"]',USER,timeout=4000)
    except Exception: pg.locator('input[type="text"]').first.fill(USER,timeout=4000)
    pg.fill('input[type="password"]',PASS,timeout=4000)
    pg.locator("button",has_text="登录").first.click(); pg.wait_for_timeout(2500)
    for r in ["/configuration/variables","/ui-automation/elements-enhanced","/app-automation/elements"]:
        pg.goto(BASE+r,wait_until="domcontentloaded"); pg.wait_for_timeout(2000)
    b.close()
print("Message compilation errors:", len(errs))
for e in errs: print("  -", e)
