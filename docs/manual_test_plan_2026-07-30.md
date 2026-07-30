# TestHub 手动验证测试方案

> 适用提交：`03dc277 fix(test): 修复 api_testing 报告 token 鉴权测试 flaky`
> 覆盖本次改动 + 关联安全修复（#187 信息泄露/ReDoS、#200-204 加密/SSRF/CORS/Cookie）
> 制定日期：2026-07-30

---

## 0. 前置准备

### 0.1 启动后端（Django :8000）
```bash
cd D:\TestScript\testhub_platform-dev
venv312/Scripts/python.exe manage.py runserver 0.0.0.0:8000
```

### 0.2 启动前端（Vite :3000）
```bash
cd D:\TestScript\testhub_platform-dev\frontend
NODE_OPTIONS=--max-old-space-size=8192 node.exe ./node_modules/vite/bin/vite.js --host --port 3000
```
> 连续多次启动后若 headless Chromium 出现 `ERR_INSUFFICIENT_RESOURCES`，先杀掉旧 vite 进程再重启。

### 0.3 测试账号
- 管理员：`admin` / `Admin@123456`
- 浏览器：Chrome（用于查看 Cookie 属性、开发者工具 Network）

### 0.4 约定
- 预期结果中标注 **[PASS]** 表示符合预期即通过，**[FAIL]** 表示与预期不符即 Bug。
- 所有「删除/清理」类操作**不要动生产数据**，优先用测试项目验证。

---

## 1. Mock Server 路由管理（本次提交核心 UI 修复）

**入口**：左侧菜单 `Mock Server` → `路由管理`

### 用例 M1：正常创建路由（响应头 + 响应体顺序正确）
1. 点击右上角「创建路由」按钮 → 弹窗。
2. 观察弹窗内 textarea 顺序：
   - **第一个 textarea** = 响应头（placeholder `{"X-Custom": "value"}`，须填合法 JSON）
   - **第二个 textarea** = 响应体（placeholder 为 body 提示）
3. 填写：
   - 名称：`smoke-test`
   - 项目：选一个已有测试项目（弹窗已预填顶部筛选项目）
   - 方法：`GET`
   - 路径：`/api/smoke`
   - 响应头：`{"X-Custom": "hello"}`
   - 响应体：`{"message": "success"}`
4. 点「确认」。
- **[PASS]** 提示创建成功，列表出现 `smoke-test` 记录，无 POST 失败。
- **[FAIL]** 报「创建失败」且无网络请求发出（典型原因：把响应体填进了第一个 textarea，非法 JSON 被 `JSON.parse` 抛异常吞掉）。

### 用例 M2：非法响应头 JSON 应报错而非静默失败
1. 再次创建路由，响应头填 `not-json{{{`（明显非法 JSON），响应体填任意。
2. 点「确认」。
- **[PASS]** 前端给出明确错误提示（如「响应头 JSON 格式错误」），不静默吞异常。
- **[FAIL]** 仅笼统报「创建失败」，用户无法定位是响应头 JSON 问题。

### 用例 M3：编辑回显正确
1. 对 `smoke-test` 点「编辑」。
2. 检查响应头 textarea 应为格式化 JSON、响应体 textarea 为原始 body。
- **[PASS]** 两个 textarea 内容各归各位，与 M1 输入一致。

### 用例 M4：清理
- 删除 `smoke-test` 路由，确认删除二次确认弹窗（`.el-popconfirm`）可用。

---

## 2. Mock Server 安全（#187 信息泄露 + ReDoS）

### 用例 S1：404 不泄露内部 base_url
1. 给某项目配置 `base_url`（如 `http://internal-svc:9000`）。
2. 用 curl/Postman 向 mock 服务请求一个**不存在**的路由。
```bash
curl -s http://localhost:8000/api/mock-server/<project_id>/nonexistent
```
- **[PASS]** 返回**通用 404**（如 `{"detail": "Not found"}`），响应体与 message 中**不包含** `internal-svc:9000` 等内部地址。
- **[FAIL]** 响应中回显了 `base_url`，造成内部信息泄露。

### 用例 S2：ReDoS 防御（嵌套量词正则被拒）
1. 创建路由，path/regex 字段尝试填入灾难性回溯形态：`(a+)+$` 或 `(a*)*b` 或 `(a+){2,}`。
2. 提交。
- **[PASS]** 创建被拒（长度上限：route>200 / req>2000 也被挡），或匹配逻辑显式拒绝嵌套量词。
- **[FAIL]** 接受并在请求时导致 CPU 打满（灾难性回溯）。

### 用例 S3：超大路径/请求被长度上限拦截
- 尝试 path 超 200 字符、匹配串超 2000 字符 → 应被拒。

---

## 3. API Key 加密存储（#200-204 加密项）

### 用例 E1：api_key 明文不落库
1. 进入 `配置中心` → `AI 模型`，新增/编辑一个 Provider，填入测试 API Key（如 `sk-test-1234567890`）。
2. 直接查数据库验证落库形态：
```sql
SELECT id, provider, api_key FROM assistant_aimodelconfig WHERE api_key LIKE '%sk-test-1234567890%';
```
- **[PASS]** 查不到明文 `sk-test-1234567890`；`api_key` 列为密文（EncryptedCharField + FIELD_ENCRYPTION_KEY 加密）。
- **[FAIL]** 明文 `sk-test-1234567890` 直接出现在 `api_key` 列。

---

## 4. SSRF 防护（core/security.py）

### 用例 F1：内网/元数据地址被拦截
1. 在「需求分析」或「AI 助手」配置一个指向内部地址的回调/抓取 URL，如：
   - `http://169.254.169.254/latest/meta-data/`（云元数据）
   - `http://127.0.0.1:6379`（本地 Redis）
   - `http://10.0.0.5/`（私网）
2. 触发该 URL 的访问/抓取。
- **[PASS]** 请求被 `is_restricted_host` 拦截，返回安全错误，不发起实际请求。
- **[FAIL]** 请求放行，可触达内网/元数据服务。

### 用例 F2：重定向绕过被复校
- 配置一个公网 URL，其 302 跳转到 `169.254.169.254` → 应被逐跳复校拦截。

---

## 5. CORS Fail-Closed（#200-204 CORS 项）

### 用例 C1：未配置源站跨域被拒
1. 从 `http://evil.example.com`（或任意非白名单 origin）用浏览器/Postman 发起跨域 `OPTIONS` 预检到 `/api/`。
2. 检查响应头 `Access-Control-Allow-Origin`。
- **[PASS]** 未配置 `CORS_ALLOWED_ORIGINS` 时，`Access-Control-Allow-Origin` 为空/`null`，预检失败（fail-closed）。
- **[FAIL]** 返回 `*` 或任意 origin，存在跨域越权。

### 用例 C2：配置白名单后仅放行白名单
- 在 `.env`/`settings` 配置 `CORS_ALLOWED_ORIGINS` 包含 `http://localhost:3000` → 仅该源放行。

---

## 6. JWT Cookie 安全（#200-204 Cookie/TLS 项）

### 用例 K1：登录 Cookie 属性正确
1. 用 Chrome 打开 `http://localhost:3000`，登录 `admin`。
2. 打开 DevTools → Application → Cookies → `http://localhost:3000`。
3. 找到 `refresh_token`（或同名 refresh Cookie）。
- **[PASS]** Cookie 属性含：`HttpOnly=✓`、`SameSite=Lax`（或 Strict）、`Secure` 在生产 HTTPS 下为 ✓。
- **[FAIL]** 缺少 HttpOnly（JS 可读，易被 XSS 窃取）或 SameSite=None 且无 Secure。

### 用例 K2：过期 refresh 走 Cookie 续期
- 清除请求体、仅依赖 Cookie 调 `/api/auth/token/refresh/` → 应成功续期（`CookieTokenRefreshView` 读 Cookie 兜底）。

---

## 7. 前端 i18n 完整性（本次提交）

### 用例 I1：中文文案覆盖
1. 切换语言为中文（默认）。
2. 依次进入 `API 测试`、`Mock Server`、`UI 自动化` 三个模块。
- **[PASS]** 页面无零散英文 key（如 `mockServer.pathPlaceholder`、`apiTesting.xxx`、`uiAutomation.xxx` 应渲染为中文）；创建/编辑弹窗占位符正常。
- **[FAIL]** 出现未翻译的 i18n key 原文。

### 用例 I2：占位符正确
- Mock Server 路由创建弹窗：响应头 placeholder 显示 `{"X-Custom": "value"}`，响应体 placeholder 为对应中文提示。

---

## 8. 验收清单汇总

| 编号 | 模块 | 验证点 | 结果 |
|------|------|--------|------|
| M1 | Mock 路由 | 响应头/响应体顺序正确、创建成功 | ☐ |
| M2 | Mock 路由 | 非法响应头 JSON 明确报错 | ☐ |
| M3 | Mock 路由 | 编辑回显两 textarea 各归各位 | ☐ |
| M4 | Mock 路由 | 删除二次确认 | ☐ |
| S1 | 安全 | 404 不泄露 base_url | ☐ |
| S2 | 安全 | ReDoS 嵌套量词被拒 | ☐ |
| S3 | 安全 | 超长路径/请求被长度上限拦截 | ☐ |
| E1 | 加密 | api_key 密文落库 | ☐ |
| F1 | SSRF | 内网/元数据地址被拦截 | ☐ |
| F2 | SSRF | 重定向绕过被复校 | ☐ |
| C1 | CORS | 未配置源站跨域被拒(fail-closed) | ☐ |
| C2 | CORS | 白名单仅放行配置源 | ☐ |
| K1 | Cookie | refresh Cookie HttpOnly+SameSite+Lax | ☐ |
| K2 | Cookie | 仅 Cookie 续期成功 | ☐ |
| I1 | i18n | 三模块无英文 key 残留 | ☐ |
| I2 | i18n | 占位符正确 | ☐ |

---

## 9. 备注
- 以上手动用例与自动化回归（`apps.mock_server apps.core apps.assistant apps.users apps.api_testing apps.variables`，294 tests OK）互补：自动化保证逻辑，手动保证 UI 交互与浏览器层行为。
- 唯一仍未闭环：**设备管理**（需真实 ADB 设备，环境依赖，暂不做）。
