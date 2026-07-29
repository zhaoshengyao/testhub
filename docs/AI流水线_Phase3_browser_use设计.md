# AI 测试流水线 Phase 3 · browser-use AI 智能探索（接口扫描新模式）

> 设计 + 落地说明（基于 Phase 2 抓包→入库→分析→执行→Allure 闭环）
> 日期：2026-07-24

## 1. 背景与目标

Phase 2 的接口扫描使用「手动指令」模式（`crawl`）：Playwright 带着凭据登录后，按确定性 BFS
遍历同域链接，拦截全部 XHR/fetch 流量。该模式对「页面结构隐藏接口」「需多步交互才能触达的接口」
覆盖有限，且依赖 selectors 启发式。

Phase 3 新增 **AI 智能探索模式（`ai_explore`）**：由 browser-use Agent 自主理解页面、规划并执行
交互（登录、浏览、搜索、提交等），在探索过程中由 `BrowserProfile.record_har_path` 原生录制全部
网络流量，再经 Phase 2 已有的 hybrid 域名过滤后落入同一 `HAR → HarImporter → ApiRequest` 链路。

目标：无需手写 selectors/指令即可最大化接口覆盖，且复用全部下游（入库 / AI 分析 / 执行 / Allure）。

## 2. 配置契约（api_scan）

| 字段 | 类型 | 说明 |
|------|------|------|
| `enabled` | bool | 启用接口扫描（同 Phase 2） |
| `api_project_id` | int | 目标接口项目（可见性校验同前） |
| `explore_mode` | str | `manual`（默认）/ `ai_explore`。序列化器校验仅允许二者 |
| `target_url` | str | 站点地址 |
| `mode` | str | 兼容字段：`crawl` / `ai`（前端 `api_mode` 透传，后端以 `explore_mode` 为准） |
| `goal` | str | `ai_explore` 时的探索目标；空则使用 `DEFAULT_GOAL` |
| `max_steps` | int | Agent 最大步数（默认 25） |
| `domains` | list | hybrid 域名过滤允许名单（空则回退 target_url 注册域 eTLD+1） |
| `account` / `password` | str | 运行时凭据，不持久化（同 Phase 2） |

前端 `PipelineList.vue`：扫描模式单选 `手动指令探索（Playwright）` / `AI 智能探索（browser-use）`；
选 AI 时显示「探索目标」文本框，提交时映射 `explore_mode = api_mode==='ai' ? 'ai_explore' : 'manual'`。

## 3. 实现

### 3.1 新增模块 `apps/ui_automation/browser_explore.py`

- `capture_traffic_ai(target_url, account, password, goal, options, domains) -> dict`
  返回结构与 `traffic_capture.capture_traffic` **同构**：`{har, login_detected, auth_headers,
  request_count, storage_state, explore_mode}`。
- 流程：
  1. 懒导入 `browser_use`（Agent / BrowserProfile / BrowserSession）；缺失则抛 `BrowserUseUnavailable`。
  2. `allow_domains = _build_allow_domains(domains, target_url)`（复用 Phase 2 hybrid 过滤）。
  3. `BrowserProfile(headless=True, disable_security=True, allowed_domains=list(allow_domains) or None,
     record_har_path=<temp>, record_har_content='attach')` —— 借 Playwright 原生 HAR 录制。
  4. `BrowserSession(profile).start()` → best-effort 登录（复用 `traffic_capture._do_login`）→
     `Agent(task=goal, llm=..., browser_session=session, use_vision=False).run(max_steps=)`。
  5. `session.stop()` 后读取录制 HAR，按 `allow_domains` 过滤第三方噪声，回传同构 har dict。
  6. `storage_state = session.export_storage_state()`（P3-1 闭环：登录态可复用）。
- `_build_agent_llm()`：从 `AIServiceConfig`（role=`explore` 优先，否则 `description`，取激活者）
  经 `browser_use.llm.ChatOpenAI` 构造 OpenAI 兼容 LLM；无 api_key 则 `BrowserUseUnavailable`。
- `capture_traffic_ai_sync(...)`：同步包装，供 `run_phase1` 调用。

### 3.2 `apps/pipeline/services.py` Stage 4 路由

读取 `explore_mode`：
- `ai_explore` → `capture_traffic_ai_sync(target, account, password, goal, api_scan_cfg, domains)`
- 其他 → 沿用 `capture_traffic_sync(...)`（Phase 2 manual）

**best-effort 改造（重要）**：整个抓取阶段（两种模式）包在 `try/except` 中。任一模式因
浏览器/LLM 不可用、Agent 异常等失败时，记录 `artifacts['api_scan_error']` 与 `api_scan_skipped=True`，
流水线仍 `completed`（需求/用例/评审已完成，不因浏览器失败整体失败）。这把「接口扫描」明确降级为
可选增强步骤，符合 Phase 2 设计哲学「失败不阻断」。

### 3.3 序列化器 `apps/pipeline/serializers.py`

`validate` 中新增：`explore_mode` 非法值（非 manual/ai_explore）返回 400。`api_scan` 全字段
（除 account/password）已随 `persisted_scan` 持久化。

## 4. 测试

- `apps/ui_automation/tests_browser_explore.py`（5 测试）：域名过滤（含 eTLD+1 兜底）、
  `_build_agent_llm` 构造与缺失配置、`browser_use` 缺失抛 `BrowserUseUnavailable`。
- `apps/pipeline/tests_browser_explore.py`（4 测试）：ai_explore 路由到 `capture_traffic_ai_sync`、
  manual 路由到 `capture_traffic_sync`、`goal` 透传、采集失败 best-effort 跳过。
- 全部 mock，不依赖真实浏览器 / LLM。

## 5. 风险与设计权衡

| 项 | 说明 | 处置 |
|----|------|------|
| LLM 依赖 | ai_explore 必须有可用 AIServiceConfig（role=explore/description）+ api_key | 缺失即 `BrowserUseUnavailable`，流水线 best-effort 跳过 |
| browser-use 为本平台定制 fork（v0.10.1） | Agent/BrowserSession API 与社区版有差异 | 已按实际签名集成（`BrowserSession(profile=)` / `Agent(task, llm, browser_session)`），测试 mock 隔离 |
| SSRF | 探索触发的请求可能指向内网/元数据地址 | 与 Phase 2 同源风险，记录不阻塞；建议后续加目标白名单 |
| HAR 体积 | `record_har_content='attach'` 录制完整 body，大站 HAR 偏大 | 过滤后仅保留允许域名条目；后续可加 `max_entries` 限制 |
| 探索不确定性 | Agent 覆盖度依赖 LLM 质量与 `max_steps` | 提供 `goal`/`max_steps` 可调；默认目标覆盖登录+核心交互 |

## 6. 待办（后续）

- 执行 `execute_and_report` 改为 Celery 异步（当前同步阻塞，见 CodeReview_v3 P2）。
- `storage_state` 回灌：ai_explore 采到的登录态供免登录复跑（需在 `run_phase1` 消费 artifacts）。
- Allure 报告 URL 鉴权（避免接口路径/响应片段裸暴露）。
