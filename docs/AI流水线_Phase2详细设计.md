# AI 测试全链路自动化流水线 — Phase 2 详细设计（v2 · 浏览器驱动抓包版）

> 修订说明：初版（v1）假设目标站会暴露 Swagger/OpenAPI 规范，再经 fetcher 抓取解析。
> **经复核，这不符合多数真实场景 —— 目标站往往不暴露 Swagger。** 用户明确指正：
> "很多时候是抓不到目标站的 Swagger/OpenAPI 规范（缺口 D 核心），只能通过**扫描接口，包括登录的接口，然后去解析并分析接口**。"
> 故 v2 推翻 Swagger 前提，改为 **驱动浏览器带着账号密码把站点跑一遍、拦截全部网络请求（含登录/鉴权端点），再解析成 `ApiRequest` 并交 AI 分析补全**。
> 上游已完成：Phase 0（pipeline 编排 app）+ Phase 1（需求 → 用例带步骤 → 评审自动通过）
> 设计日期：2026-07-24
>
> **v2.1 修订（2026-07-24，依据 `AI流水线_Phase2_v2_CodeReview.md`）**：修正 3 处 P1 承重调用错误（`import_data` 签名、`get_importer` 需实例化、`generate_test_cases_from_page_content` 位置/语义）、5 处 P2（preview 副作用、集合名来源、域名过滤、去重、`request_type` 硬编码）、2 处 P3（collection id 取回、文档准确性）。设计方向不变，仅订正伪代码与表述。
>
> **v2.2 增补（2026-07-24，用户问"如何集成到现有接口自动化页面"时发现）**：揭示**核心集成断点**——接口自动化模块用独立的 `api_testing.ApiProject`，与 `projects.Project` 无桥接；原 `ImporterCls(project=run.project)` 是类型错误。新增 §7.0 说明，并将 `input_config.api_scan` 加 `api_project_id`（用户显式选目标 ApiProject）、§7.3 改为 `ApiProject.objects.get(id=...)` 传入、§九/§八 补充前端表单下拉 + 详情页深链 + `InterfaceManagement.vue` 读 URL 参数。数据即插即现在有页面无需改查看逻辑。

>
> **v2.3 修订（2026-07-24，依据 `AI流水线_Phase2_v22设计复审.md`）**：订正复审发现的 2 处 P1 承重 bug + 5 处 P2/P3 + 1 个设计决策（D1）。P1-1 `auth_dep` 字段在 `ApiRequest` 模型中不存在 → 鉴权依赖语义并入 `description`（附「[需登录态]」标记）/ `extractors`（不新增字段、零迁移）；P1-2 `completed` 状态机错乱 → §7.3 把"统一收尾 completed"写在 api 阶段之后并示出，原 reviewing 处 completed 逻辑下移；P2-1 websocket 口径统一为采集器侧排除；P2-2 显式定义 `_looks_like_api`；P2-3 删除 `main_domain` 死变量；P2-4 api 阶段 Stage5 包 `transaction.atomic()`；P2-5 `api_project_id` 存在性 + 可见性校验；P3-1 集合命名改用 `run.id`（独立集合）；P3-2 `api_key` 非空校验 + LLM 调用 `try/except`；P3-3 用 `importer.collection` 取真实 id 避免 `name` 截断查不到；D1 登录选择器策略显式化（MVP best-effort，instruction 承载选择器提示）。

---

## 一、现状盘点（基于本次代码调研，非假设）

### 1.1 已具备（可直接复用，省去自研）

| 能力 | 位置 | 说明 |
|------|------|------|
| Playwright 1.57 | `apps/ui_automation/playwright_engine.py:11` (async API) | UI 自动化主引擎，已就绪 |
| browser-use 0.10.1 | `apps/ui_automation/ai_base.py` (BaseBrowserAgent) | AI 智能驱动，底层即 Playwright |
| CDP Network 抓包通道 | browser-use `BrowserSession.get_or_create_cdp_session()` | 可发 `Network.enable` 监听 `requestWillBeSent`/`responseReceived`，**能拿到完整 request/response body、cookies、auth header** |
| HAR → ApiRequest 落库 | `apps/api_testing/importers/har.py` (HarImporter) + `base.py` | 仅 `import_data(data)` 一步落库（内部含自动建集合）；按 `method+url` 去重**必须**显式 `import_mode='skip_existing'`；批量建库 |
| AI 解析/补全基座（仅配置） | `apps/api_testing/models.py:608` AIServiceConfig（角色 `doc_extractor`/`naming`/`description`/`mock_data` 已预留；**模型仅有字段、无调用方法**） | 真实 LLM 调用是 `AIServiceConfigViewSet` 内联 `requests.post(base_url + '/chat/completions', ...)`（`views.py:2199` 等）。`analyze_api_requests` 须**自写 prompt + JSON 解析**，仿 ViewSet 调用模式，不能调某个现成函数 |
| ~~页面内容→用例生成~~（不可用） | `generate_test_cases_from_page_content` **不在** `services.py`（文件仅 588 行），它是 `apps/requirement_analysis/models.py:906` 的 `TestCaseGenerationTask` **实例方法**，需 task 实例、语义为"页面内容→用例文本"，**不适合** Phase 2 的"请求→接口元数据补全" | 不复用；Phase 2 的 AI 分析另起炉灶（见 §五、§7.3） |

### 1.2 缺口（本次需新建/改造）

| 缺口 | 现状 | 需补内容 |
|------|------|----------|
| **G1 抓包能力** | `access_and_analyze_page`（`services.py:120`）只返回文本摘要，**完全不抓请求**；全库无任何 `page.on('request')`/HAR 录制/代理 | 新建 `traffic_capture.py` 采集器，登录态下拦截全部 XHR/fetch |
| **G2 登录/凭据注入** | `BaseBrowserAgent._create_browser_profile` 不接收账号密码，无 `storage_state` | 新增凭据入参 + 登录流程 + `storage_state` 固化 auth |
| **G3 HAR 适配器** | `HarImporter` 要求完整 HAR 文件结构 | 新增"请求列表→HAR `log.entries`"轻量适配（或直接组装 HAR 传给 `HarImporter`） |
| **G4 AI 分析闭环** | `AIServiceConfig` 角色预留但无人调用做"接口分析" | 新增 `analyze_api_requests()`：批量请求 → LLM 结构化补全（命名/断言/鉴权依赖/分类） |
| **G5 编排串联** | pipeline 仅到 Phase 1 | `run_phase1` 扩展"接口扫描"新阶段，或新增 `run_phase2` 串接 |

---

## 二、核心思路与目标

**一句话**：不依赖 Swagger。用浏览器把"登录 + 主流程"跑一遍，把网络层流过的一切 API 请求（含登录端点、带鉴权的后续请求）全量拦截，解析成结构化 `ApiRequest` 存入 `ApiCollection`，再用 AI 把"裸请求"分析成"带命名/断言/鉴权说明"的测试用例。

```
┌─────────────┐  账号密码   ┌──────────────────────┐
│ PipelineRun │────────────▶│ Stage 4: 接口扫描     │
│ (input_cfg) │            │  BrowserTrafficCapturer │
└─────────────┘            └───────────┬──────────┘
                             拦截 XHR/fetch（含登录）
                                        │  聚合为 HAR log.entries
                                        ▼
                              ┌──────────────────────┐
                              │ Stage 5: 解析落库     │
                              │  HarImporter.import_data│──▶ ApiRequest (ApiCollection)
                              └───────────┬──────────┘
                                        │
                                        ▼
                              ┌──────────────────────┐
                              │ Stage 6: AI 分析补全  │
                              │  analyze_api_requests  │──▶ 命名/断言/鉴权依赖
                              └──────────────────────┘
```

**扫描策略（两档，MVP 先做 A）**
- **Phase 2A — 确定性扫描（推荐 MVP）**：基于原生 Playwright。
  1. 用账号密码 `page.fill` 完成登录（或把登录作为 browser-use 指令）；
  2. 从落地页提取同域链接、按深度限制系统性点击/访问，期间 `page.on('request'/'response')` 持续采集；
  3. 只保留 XHR/fetch（按 `resourceType`/Content-Type 过滤，剔除图片/css/js/字体/分析 SDK）。
- **Phase 2B — AI 探索扫描（增强）**：复用 `run_full_process_sync`（browser-use Agent）带着"登录后探索主要功能"指令自由遍历，通过 CDP `Network` 域抓全量请求（含 body）。覆盖 SPA 中靠链接爬取漏掉的路由。

> 2A 确定性高、可控；2B 覆盖广但依赖 AI 探索质量。两者抓包产物形态一致（HAR entries），落库/分析复用同一套。

---

## 三、抓包采集器设计（攻克 G1+G2）

**新文件**：`apps/ui_automation/traffic_capture.py`

### 3.1 对外接口

```python
async def capture_traffic(
    target_url: str,
    account: str = "",
    password: str = "",
    instruction: str = "",          # 可选的 AI 探索指令（2B 用）
    options: dict = None,          # max_depth, max_requests, include_static, domains, mode='crawl'|'ai'
) -> dict:
    """
    返回:
    {
      "har": { "log": { "entries": [ ...HAR entry... ] } },
      "login_detected": bool,
      "auth_headers": [...],        # 去敏后的鉴权头名（如 Authorization/Set-Cookie）
      "request_count": int,
      "storage_state": {...}        # 登录态，供后续复用（不入库明文密码）
    }
    """
```

### 3.2 采集流程（MVP = Playwright 确定性扫描）

1. **启动浏览器**（复用 `playwright_engine.py:46` 模式）：
   ```python
   async with async_playwright() as p:
       browser = await p.chromium.launch(headless=True, args=['--disable-blink-features=AutomationControlled'])
       context = await browser.new_context(ignore_https_errors=True, viewport={'width':1280,'height':800})
       page = await context.new_page()
   ```
2. **挂载请求拦截**（核心）：
   ```python
   captured = []
   from urllib.parse import urlparse
   def _looks_like_api(url: str) -> bool:
       """启发式判断 URL 是否为 API 端点（resource_type 不可靠时的兜底）。"""
       p = urlparse(url)
       path = (p.path or '').lower()
       api_markers = ('/rest/', '/graphql', '/v1/', '/v2/', '/v3/')
       return '/api/' in path or any(seg in path for seg in api_markers)
   async def on_request(req):
       # 仅采集 XHR/fetch（P2-1：默认不收 websocket；落库 request_type 硬编码 HTTP，收 ws 会生成假的 HTTP 用例）
       # ws 仅在明确像 API 网关时才收；MVP 默认排除
       rt = req.resource_type
       if rt in ('xhr', 'fetch') or (rt == 'websocket' and _looks_like_api(req.url)):
           captured.append(_snapshot_request(req))
   async def on_response(resp):
       _attach_response(captured, resp)
   page.on('request', on_request)
   page.on('response', on_response)
   ```
3. **登录注入（G2，D1 显式策略：MVP 登录为 best-effort）**：
   - **选择器来源（优先级）**：① `instruction` 中人工指定的结构化选择器提示（如 `{"username_sel":"#user","password_sel":"#pwd","submit_sel":".btn-login"}`，采集器据此 `page.fill(username_sel, account)` / `page.click(submit_sel)`）；② 占位符/标签启发式（`get_by_placeholder("用户名/账号/email")` / `get_by_label`）；③ 常见 id/class 试探（`#username,#account,.login-btn` 等）。
   - 若给了 `account/password`：先 `page.goto(target_url)` → 按上述优先级定位并填账号密码 → 点登录按钮（选择器由 `instruction` 承载，见 §3.1 入参）；
   - 登录成功后 `storage_state = await context.storage_state()` 固化 cookie/token；
   - 记录 `login_detected` 与鉴权头名（去敏：`Authorization`、`Set-Cookie` 的 key，不存值）；
   - **失败不阻断**：选择器不匹配 / 验证码 → 捕获异常，`login_detected=False`，仍继续收公开接口（与 §十一 一致）。
4. **系统性遍历（2A）**：
   - BFS 提取同域 `<a href>`/路由，深度 ≤ `max_depth`（默认 2），单域请求数 ≤ `max_requests`（默认 200）防爆炸；
   - 每页 `wait_for_load_state('networkidle')` 后采集，去重（method+normalized url）。
5. **聚合为 HAR**：把 `captured` 转成 `HarImporter` 期望的结构（见 §四）。
6. **超时保护**：整段用 `asyncio.wait_for(..., timeout=options.get('timeout', 180))` 包裹（参考 Phase 1 的 P2-2 修复），防止目标站卡死 worker。

### 3.3 与现有 browser-use 的关系

- MVP（2A）用原生 Playwright，确定性高、易控、易测试；
- 2B 增强时，把采集器改成挂到 `BaseBrowserAgent` 的 CDP 会话（`get_or_create_cdp_session()` 发 `Network.enable`），复用 `run_full_process_sync` 的 AI 探索，同时后台收请求。
- **不在 `access_and_analyze_page` 里塞抓包逻辑**，而是新采集器独立可测；`access_and_analyze_page` 后续可改为"调用采集器 + 返回流量"以便 UI 自动化模块也能复用。

---

## 四、HAR → ApiRequest 落库（攻克 G3，复用 HarImporter）

`HarImporter.parse()`（`har.py:17`）精确契约（必须严格对齐）：

```python
har = {
  "log": {
    "pages": [{"title": "接口扫描-<项目名>"}],   # 用作 ApiCollection 名
    "entries": [
      {
        "request": {
          "url": "https://api.example.com/user/login",
          "method": "POST",
          "headers": [{"name": "Content-Type", "value": "application/json"}, ...],
          "queryString": [{"name": "page", "value": "1"}, ...],
          "postData": {
             "mimeType": "application/json",     # json / x-www-form-urlencoded / 其他
             "text": "{\"user\":\"x\"}",          # json/raw 用 text
             "params": [{"name":"user","value":"x"}]  # form 用 params
          }
        },
        "response": {"status": 200}              # 用于自动生成 status_code 断言
      }
    ]
  }
}
```

**落库调用**（只调 `import_data` 一步，关键签名见复审报告 P1-1 / P2-1 / P2-2 / P2-4）：
```python
from apps.api_testing.importers import get_importer
ImporterCls = get_importer('har')            # 返回「类」不是实例
importer = ImporterCls(                       # 必须实例化；project/created_by 在构造器传
    project=api_project,
    collection=None,                          # 让 importer 内部 get_or_create
    created_by=user,
    import_mode='skip_existing',              # 关键：去重幂等（默认 'add' 会重复建）
    options={},                               # 域名过滤在采集器侧完成，见 P2-3
)
result = importer.import_data(har)           # 只收 data；集合名取自 har['log']['pages'][0]['title']
api_ids = [it['id'] for it in result.items]
collection = importer.collection   # P3-3：直接用 importer 已 get_or_create 的集合，避免 name 截断查不到
```
> ⚠️ 不要先调 `preview()`：它内部也会 `_get_or_create_collection()`，会在预览阶段就把集合写库（DB 副作用，P2-1）。自动化流水线无人工确认，直接 `import_data` 一步到位。

**采集器侧适配器**（`traffic_capture.py` 内 `_to_har_entry`）：把 Playwright 的 `Request`/`Response` 对象转成上面结构。关键点：
- headers：`req.headers` 是 dict → 转 `[{name,value}]`；
- query：`urlparse(url).query` 解析 → `[{name,value}]`；
- body：POST 取 `req.post_data()`；JSON 设 `mimeType=application/json, text=...`；form 设 `mimeType=x-www-form-urlencoded, params=[...]`；
- response status：从 `resp.status` 取。
- **过滤**：剔除 `resource_type ∈ {image,stylesheet,script,font}` 且非 XHR/fetch 的请求；**只收 `xhr/fetch`**（不收 websocket，因 importer 落库 `request_type` 硬编码 HTTP，见 P2-1）。域名过滤在采集器侧完成（hybrid 策略）：`api_scan.domains` 显式允许名单优先（用户意图最准、保留跨子域真实接口）；为空时回退 `target_url` 注册域 eTLD+1（如 `shop.com` → 保留 `api.shop.com`、丢弃 `google-analytics.com`/`cdn.jsdelivr.net` 等第三方噪声）。故 `capture_traffic` 自带 `_build_allow_domains` + `_host_allowed`，`options` 不再依赖 importer 的 `filter_domain`。

---

## 五、AI 解析与分析（攻克 G4，自写 prompt + 复用 AIServiceConfig 配置）

落库的 `ApiRequest` 初始命名是 `POST /user/login` 这类"裸名"。需用 AI 把它分析成"带语义命名/断言/鉴权说明"的用例。

**新函数**：`apps/api_testing/services.py` 新增
```python
def analyze_api_requests(api_request_ids: list, instruction: str = "") -> dict:
    """
    批量读取 ApiRequest → 自写 prompt → 调 AIServiceConfig 的 LLM 端点 → 解析返回 → 写回 ApiRequest：
      - name: 语义化（"用户登录"）
      - description: 接口用途（P1-1 修正：鉴权依赖语义并入 description，附「[需登录态]」标记，不新增模型字段）
      - assertions: 补充业务断言（如响应含 token 字段）
    """
```

**实现要点（关键：api_testing 没有 `AIService` 类，必须自写调用，见复审 P1-3）**
- `AIServiceConfig` 模型**只有配置字段，没有调用方法**；真实 LLM 调用模式是 `AIServiceConfigViewSet` 内联的
  `requests.post(f"{config.base_url}/chat/completions", headers={Authorization: Bearer {api_key}}, json={model, messages})`（`views.py:2199` 等）。`analyze_api_requests` 复用同一模式：
  ```python
  cfg = AIServiceConfig.objects.filter(role='description', is_active=True).order_by('id').first()
  if not cfg or not cfg.api_key:                                      # P3-2：api_key 非空校验
      return
  reqs = ApiRequest.objects.filter(id__in=api_request_ids)
  prompt = _build_api_analyze_prompt(reqs, instruction)              # 自写 prompt 组装
  try:                                                                # P3-2：LLM 调用失败不阻断主流程
      resp = requests.post(
          f"{cfg.base_url.rstrip('/')}/chat/completions",
          headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
          json={"model": cfg.model_name, "messages": [{"role": "user", "content": prompt}], "temperature": cfg.temperature},
          timeout=120,
      )
      resp.raise_for_status()
      enriched = _parse_api_analyze_json(resp.json())                 # 自写 JSON 解析（容错）
      for item in enriched:
          # P1-1：patch 不得含 auth_dep；鉴权依赖并入 description（"[需登录态]"）或 extractors
          patch = {k: v for k, v in item.get('patch', {}).items() if k != 'auth_dep'}
          ApiRequest.objects.filter(id=item['id']).update(**patch)
  except Exception:
      # 仅留"未分析"标记，不抛异常阻断 pipeline
      ApiRequest.objects.filter(id__in=api_request_ids).update(description="[AI 分析失败，待手动补全]")
  ```
- **不**复用 `generate_test_cases_from_page_content`（它在 `models.py:906` 是 `TestCaseGenerationTask` 实例方法、语义不符，见复审 P1-2）；
- 写回前对 `auth`/`headers` 里的敏感值做脱敏（与 §六一致）；
- LLM 调用失败不阻断主流程，仅留"未分析"标记（见 §十一）。

---

## 六、登录与凭据处理（攻克 G2，安全按用户要求不阻塞）

- **运行时使用，不落明文**：`account/password` 仅传入 `capture_traffic` 驱动登录，**不写入 `PipelineRun.input_config` 明文**（Phase 1 设计已约定 `api_password` 不落明文）。
- **登录态固化**：`storage_state`（cookie/token）保存在内存/临时文件，供本次抓包携带鉴权；如需跨阶段复用，可写入 `Environment.variables`（注意：现有 `Environment.variables` 为**明文 JSONField**，同 `ApiRequest.auth`、`AIModelConfig.api_key` 一致 —— 按用户"安全不阻塞"要求，维持现状，仅记录风险）。
- **`ApiRequest.auth` 保持空**：鉴权由执行期的 `Environment` 注入，不在用例里硬编码凭据。

---

## 七、Pipeline 编排串联（攻克 G5）

### 7.0 集成关键点：两套独立的 Project 模型（务必先读）

接口自动化模块有**自己独立的项目模型** `apps.api_testing.ApiProject`，与流水线/用例模块的 `apps.projects.Project` **无任何外键桥接**（已核实 `ApiProject` 只有 `owner/members/project_type/status`，无 `project` FK）。而 `ApiRequest` / `ApiCollection` / `Environment` 全部挂在 `ApiProject` 下。

- 因此设计早期伪代码里的 `ImporterCls(project=run.project, ...)` 是**类型错误**——`run.project` 是 `projects.Project`，`HarImporter` 只接受 `ApiProject`，直接传会抛 `ValueError: "ApiCollection.project" must be a "ApiProject" instance`。
- **正确做法**：pipeline 落库时目标必须是**某个已存在的 `ApiProject`**。MVP 采用「用户在创建流水线时显式选择 `api_project_id`」（复用接口自动化页已有的 `getApiProjects()` 下拉），编排器 `ApiProject.objects.get(id=api_project_id)` 后传入 importer。这样插入的 `ApiRequest` 自动出现在该 `ApiProject` 下，**接口自动化页面（按 `ApiProject.id` 过滤）零改动即可看到数据**。
- 备选方案（非 MVP）：① 自动新建 `ApiProject`（用户需手动切到它，体验差）；② 给 `ApiProject` 加 `project = FK('projects.Project')` 桥接（语义最干净，但需迁移 + 改接口自动化项目列表，blast radius 大）。

### 7.1 扩展 `input_config`（pipeline 创建入参）

```json
{
  "source": "text" | "ai_recognition",
  "requirement_text": "...",
  "target_url": "https://app.example.com",
  "ai_instruction": "...",
  "api_scan": {
    "enabled": true,
    "api_project_id": 12,           // ★ 目标 ApiProject（接口自动化模块自己的项目，见 §7.0）。必填；插入的 ApiRequest 落在此项目下
    "account": "testuser",          // 仅运行时使用，不落明文
    "password": "******",           // 同上
    "mode": "crawl",                // crawl | ai
    "max_depth": 2,
    "max_requests": 200,
    "domains": ["api.example.com"]  // 限定只收这些域的接口（hybrid 域名过滤：显式 domains 优先；
                                    // 为空时回退 target_url 注册域 eTLD+1，保留跨子域真实接口、丢弃第三方噪声）
  },
  "auto_review": true
}
```

> **P2-5 校验要求**：`api_project_id` 在 serializer 的 `validate` 中必须校验"存在且当前用户可见"——`ApiProject.objects.filter(id=api_project_id, Q(owner=request.user) | Q(members=request.user)).exists()`，否则 `ValidationError`（不可仅必填，否则误填/越权 id 会在运行时 `DoesNotExist` 或写入他人项目）。与 Phase 1 `project_id` 校验对齐。

### 7.2 状态机扩展

`PipelineRun.status` 在 Phase 1 的 `created→analyzing→writing_cases→reviewing→completed/failed` 基础上，新增接口阶段：
```
...→ reviewing
   → api_scanning      (stage 4: 浏览器抓包，含登录)
   → api_importing     (stage 5: HarImporter 落库)
   → api_analyzing     (stage 6: AI 分析补全)
   → completed / failed
```
进度建议：`api_scanning=80`、`api_importing=90`、`api_analyzing=95`、`completed=100`（对齐 Phase 1 的 P2-5 修复节奏）。

### 7.3 编排实现（推荐合并进 `run_phase1`）

为复用同一函数上下文、避免跨 Celery 任务竞态，推荐在 `apps/pipeline/services.py` 的 `run_phase1` 末尾追加接口阶段（事务包裹、幂等复用，沿用 Phase 1 已落地的 P1-1/P2-6 模式）：

```python
# Stage 4-6（伪代码，已按复审报告 v2.3 订正：P1-1/P1-2/P1-3/P2-1~5/P3-1~3/D1）
from urllib.parse import urlparse
if cfg.get('api_scan', {}).get('enabled'):
    api_cfg = cfg['api_scan']
    from apps.api_testing.models import ApiProject
    # P2-5：api_project_id 的存在性 + 可见性校验已在 serializer 完成；此处取目标 ApiProject
    api_project = ApiProject.objects.get(id=api_cfg['api_project_id'])   # §7.0：目标是 ApiProject，不是 projects.Project

    # Stage 4: 抓包（含登录，D1 best-effort）
    run.status = 'api_scanning'; run.current_stage = '接口扫描中'; run.progress = 80; run.save()
    from apps.ui_automation.traffic_capture import capture_traffic_sync
    traffic = capture_traffic_sync(                       # async 函数包一层同步包装
        api_cfg['target_url'], api_cfg.get('account',''), api_cfg.get('password',''),
        api_cfg.get('instruction',''), api_cfg)
    har = traffic['har']
    # P3-1：集合名用 run.id 保证每次运行独立集合（避免同名运行合并 + skip_existing 全跳过）
    har.setdefault('log', {}).setdefault('pages', [{'title': f"接口扫描-{run.id}"}])

    # Stage 5: 落库（只调 import_data，集合自动建；P2-4 事务包裹 + 去重幂等）
    run.status = 'api_importing'; run.current_stage = '接口入库中'; run.progress = 90; run.save()
    from apps.api_testing.importers import get_importer
    ImporterCls = get_importer('har')
    importer = ImporterCls(                            # P1-1：实例化 + 构造器传参
        project=api_project, collection=None, created_by=run.created_by,
        import_mode='skip_existing',                   # P2-4：去重幂等（重入不重复）
        options=api_scan_cfg,                          # 含 timeout/max_depth/max_requests；域名过滤已由 capture_traffic 完成
        domains=api_scan_cfg.get('domains'),           # hybrid：显式 domains 优先，否则回退 target_url 注册域
    )
    with transaction.atomic():                         # P2-4：整段落库事务，异常回滚避免孤儿
        result = importer.import_data(har)             # P2-1：只一步，无 preview
    api_ids = [it['id'] for it in result.items]
    # P3-3：直接用 importer.collection 拿真实集合 id（避免 ApiCollection.name 截断后 filter 查不到）
    collection = importer.collection

    # Stage 6: AI 分析补全（自写 prompt + requests.post，复用 AIServiceConfig）
    run.status = 'api_analyzing'; run.current_stage = '接口分析中'; run.progress = 95; run.save()
    from apps.api_testing.services import analyze_api_requests   # P1-3：自写，非现成函数
    analyze_api_requests(api_ids, api_cfg.get('instruction',''))

    run.artifacts.update({
        'api_request_count': traffic['request_count'],
        'login_detected': traffic['login_detected'],
        'api_collection_id': collection.id if collection else None,
        'api_analyzed_count': len(api_ids),
    })

# ↓ 统一收尾（P1-2：放在 api 阶段之后；原 reviewing 处的 completed 逻辑下移至此，避免先 completed 再 api_scanning 卡死）
run.status = 'completed'
run.current_stage = '已完成'
run.progress = 100
run.completed_at = timezone.now()
run.save()
```

> 同步包装：`capture_traffic` 是 async，新增一个 `capture_traffic_sync(...)` 薄包装（内部 `loop.run_in_executor` 或直接 `asyncio.run`），供同步 Celery 任务调用（与 Phase 1 调 `access_and_analyze_page` 同构）。

---

## 八、模块/文件改动清单

| 文件 | 动作 | 内容 |
|------|------|------|
| `apps/ui_automation/traffic_capture.py` | **新建** | `capture_traffic()` 采集器：Playwright 启动、登录注入、请求拦截、HAR 聚合、超时保护 |
| `apps/api_testing/services.py` | **新建函数** | `analyze_api_requests()` AI 分析补全（自写 prompt + 仿 ViewSet 的 `requests.post` 调用 `AIServiceConfig`） |
| `apps/pipeline/services.py` | **修改** | `run_phase1` 末尾追加 Stage 4-6（接口扫描/入库/分析），幂等+事务沿用 Phase 1 |
| `apps/pipeline/serializers.py` | **修改** | `input_config` 增加 `api_scan` 字段校验（P2-5：`api_project_id` 必填 + 存在性校验 + 可见性校验 `ApiProject.objects.filter(id=..., owner=request.user | members 包含)`，见 §7.0）、`PipelineRunSerializer` 输出 `artifacts.api_*` |
| `apps/pipeline/models.py` | **修改** | `STATUS_CHOICES` 增加 `api_scanning/api_importing/api_analyzing`（若用单字段状态机） |
| `apps/pipeline/tests.py` | **修改** | 新增接口阶段测试（mock `capture_traffic` + `HarImporter` + `analyze_api_requests`） |
| `frontend/src/views/pipeline/PipelineList.vue` | **修改** | 创建表单加"接口扫描"开关 + 目标 ApiProject 下拉（`getApiProjects()`）+ 账号/密码/模式/域名 |
| `frontend/src/views/pipeline/PipelineDetail.vue` | **修改** | 完成时展示"在接口自动化中查看"按钮，深链 `/api-testing/interfaces?projectId=&collectionId=` |
| `frontend/src/views/api-testing/InterfaceManagement.vue` | **修改** | `onMounted` 读 `route.query.projectId/collectionId` 自动选中项目与集合（深链支持，约 10 行） |

> 不改动：`HarImporter`（契约已满足）、`ApiRequest` 模型（无 Environment FK，符合设计）、`Environment`（明文维持现状）。

---

## 九、API 与前端

- **后端**：无需新端点。沿用 `POST /api/pipeline/runs/`，`input_config.api_scan.enabled=true` 即触发接口阶段；`GET /api/pipeline/runs/:id` 的 `artifacts` 已含 `api_request_count/api_collection_id/api_analyzed_count`，前端可直接展示并跳转到 `ApiCollection` 详情。
- **前端**（`frontend/src/views/pipeline/`）：
  - `PipelineList.vue` 创建表单增加"接口扫描"开关 + **目标 ApiProject 下拉**（`getApiProjects()`，开启扫描时必填）+ 账号/密码/扫描模式/域名限定；
  - `PipelineDetail.vue` 进度条覆盖新状态；完成时展示"已生成 N 条接口用例"并提供**「在接口自动化中查看」按钮**，跳转到 `/api-testing/interfaces?projectId=<api_project_id>&collectionId=<api_collection_id>`；
  - **深链增强（小改）**：`InterfaceManagement.vue` 当前用内部 `selectedProject` 状态、不读 URL 参数。需在 `onMounted` 里读 `route.query.projectId/collectionId` 自动选中对应项目与集合（约 10 行），否则用户点链接后需手动切换项目才能看到数据；
  - 沿用 Phase 1 已落地的轮询逻辑（P2-1），运行中自动刷新。
- **为什么页面自动显示数据**：插入走 `HarImporter.import_data(har)` → 创建 `ApiRequest`（挂到用户选定的 `ApiProject` + 自动建的 `ApiCollection`）。接口自动化页面就是读 `ApiRequest`（按 `ApiProject.id` 过滤），**无需改任何查看/渲染逻辑**，数据即插即现。

---

## 十、测试策略

1. **单元**：`capture_traffic` 用 `playwright` 的 `sync_playwright` + 本地 mock 站点（或直接 mock `page.on` 回调）验证 HAR 结构正确；`analyze_api_requests` mock LLM 返回验证写回。
2. **集成**：mock `capture_traffic` 返回固定 HAR → 验证 `HarImporter.import_data` 落库 `ApiRequest` 数量正确、去重生效。
3. **编排**：mock 三阶段外部依赖，验证 `run_phase1` 在 `api_scan.enabled` 时走到 `api_analyzing` 并最终 `completed`，`artifacts` 含接口产物；验证幂等（重入不重复建 `ApiRequest`）。
4. **前端**：表单校验 + 轮询展示（沿用既有测试模式）���

---

## 十一、风险与缓解

| 风险 | 缓解 |
|------|------|
| **回放污染**：抓包过程向目标站发请求（含登录、写操作），可能污染生产数据 | 默认 `max_depth` 低、优先 GET；写操作（POST/PUT/DELETE）默认只记录不重放；提供"只读扫描"开关；建议对测试环境地址扫描 |
| **反爬/封禁**：频繁请求触发限流或验证码 | 请求间加随机节流；`max_requests` 上限；登录验证码场景回退到人工提供 HAR |
| **SSRF 类**：目标 URL 为内网地址 | 维持 Phase 2 v1 的协议白名单（`http/https`）+ 阻断内网段（基础防护，按用户要求非阻塞） |
| **请求量爆炸**：SPA 单页产生海量 XHR | `max_requests` + 同域去重 + `resource_type` 过滤；仅收 `xhr/fetch`（websocket 不在本 Phase 2 范围，见 P2-5） |
| **解析质量**：AI 命名/断言不全 | `analyze_api_requests` 失败不阻断主流程，仅留"未分析"标记；可后续手动补 |
| **登录失败**：选择器不匹配 / 验证码 | 捕获异常 → `login_detected=False` 但仍收公开接口；记录错误供人工介入 |

---

## 十二、与 Phase 1 / 后续的关系

- **Phase 1** 已闭环（需求→用例→评审），本 Phase 2 在其后追加"接口自动化"阶段，复用同一 `PipelineRun` 与编排骨架。
- **Phase 3（UI 自动化 / 缺口 C）**：browser-use 步骤沉淀落库 `UITestCaseStep` —— 与本节抓包共用浏览器驱动基础设施，可共用 `traffic_capture` 的登录注入与 CDP 通道。
- **Phase 4（全链路看板）**：五个环节串成一条链，各阶段产物（需求任务 / 用例 / 评审 / 接口集合）回写 `PipelineRun.artifacts`，前端看板统一展示。

---

## 十三、实现优先级（建议提交顺序）

1. `traffic_capture.py` + 单测（HAR 结构对齐 `HarImporter`）
2. pipeline `input_config.api_scan` 校验 + 状态机扩展
3. `run_phase1` 追加 Stage 4-6（先 mock 外部依赖跑通编排）
4. `analyze_api_requests` + AI 补全
5. 前端表单 + 详情展示
6. 全量测试（预期新增 ~25 测试，555 → ~580）

> 安全类（凭据明文、Environment.variables 未加密）按用户要求不阻塞，仅在本设计 §六/§十一 记录风险。
