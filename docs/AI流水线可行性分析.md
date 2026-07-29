# AI 驱动测试全链路自动化流水线 — 可行性分析

> 方案描述：用户向 AI 提供「需求文档 + 原型地址 + 被测项目地址 + 账号密码」，AI 自动完成
> **需求分析 → 写用例 → 评审 → UI 自动化分析写用例 → 接口自动化分析写用例** 全链路。
>
> 分析基准：TestHub 当前代码库（探查日期 2026-07-22，527 tests 全绿）。
> 结论先行：**可行，但需新建编排器 + 攻克 4 个关键缺口；部分环节「能做但不可靠/不安全」，需人工兜底。**

---

## 一、总体判断

| 维度 | 结论 |
|------|------|
| 各环节能否独立运行 | ✅ 能，且都有 DRF API（均需登录） |
| 能否程序化串联 | ⚠️ 能调 API，但缺统一编排器（Orchestrator） |
| 开箱即用程度 | ❌ 不是，需新建编排服务 + 补 4 个缺口 |
| 安全可行性 | ⚠️ 账号密码给 AI 登录真实系统 → 必须隔离/专用测试账号 |
| 可靠性可行性 | ⚠️ AI 生成质量、browser-use 探索成功率、接口自动发现准确率均需兜底 |

**一句话**：链路在技术上走得通，但当前是「五段断开的管道」，需要做的是把管道接起来，并补上 4 个「断头」。

---

## 二、逐环节能力盘点（基于代码实际）

### 环节 1：需求分析 → 生成用例
**现状（✅ 较强）**
- `apps/requirement_analysis` 已有完整 AI 引擎 `AIModelService`（自建 OpenAI 兼容调用器，支持 deepseek/qwen/siliconflow/zhipu/other）。
- 输入支持：**文档上传**（pdf/docx/pptx/xlsx/txt/md/csv + 图片 OCR，经 `DocumentParserEngine`）、**文本粘贴**、**URL 网页分析**（`task_type='ai_recognition'` 会真启动 browser-use 去抓页面内容）。
- 输出：`GeneratedTestCase`（title/priority/precondition/test_steps/expected_result，纯文本字段），状态机 `generated→reviewing→reviewed→approved→adopted`。
- 触发：`POST /api/requirement-analysis/testcase-generation/{id}/generate`，可轮询 `progress` / `stream_progress_sse`。

**缺口**
- ⚠️ 「采纳」到用例库（`save_to_records`/`batch_adopt`）只写扁平 `TestCase.steps` 文本框，**不建结构化 `TestCaseStep`**。

### 环节 2：写入 testcases（用例管理）
**现状（✅ 可写）**
- `TestCase`（主表）+ `TestCaseStep`（步骤表，`step_number/action/expected`）。
- 单条创建：`POST /api/testcases/` 必填 `title`、`expected_result`、`project`。
- 已有文本步骤解析器（`_parse_test_cases_content` 支持 table/text 两种）。

**缺口**
- ❌ `TestCaseCreateSerializer` 不含嵌套 `step_details` 写；**无批量+嵌套步骤端点**，需新增 `bulk_create`。

### 环节 3：评审
**现状（⚠️ 能建不能自动过）**
- `TestCaseReview` 状态机 `pending→in_progress→approved/rejected/cancelled`，M2M 关联 `testcases.TestCase` + `reviewers`。
- 创建评审：`POST /api/reviews/reviews/` 带 `testcases:[id...]` 即可。
- 通过逻辑：`submit_review` 要求所有 `ReviewAssignment` 都 `approved` 才整体通过。

**缺口**
- ❌ **无自动通过 API**。需编排器造一条 `ReviewAssignment`（指向 AI 机器人用户）并模拟提交 approved，或新增 `auto_approve` action。

### 环节 4：UI 自动化分析 → 写用例
**现状（⚠️ 能探索不能沉淀）**
- `apps/ui_automation` 的 `BaseBrowserAgent` 直接封装 browser-use（`Agent` + `ChatOpenAI`）。给定自然语言任务（含「用账号/密码登录 xx」）可**自主导航、点击、输入、登录、探索**——这是已具备的能力。
- 录制模式 `RecordingViewSet.save_as_testcase` 能把 `RecordingEvent` 转成 `UITestCase` + `UITestCaseStep`（含 action_type/element/assert_type）。

**缺口（核心）**
- ❌ **browser-use 探索不沉淀为 `UITestCaseStep`**。`AICase` 只存任务描述文本，`AIExecutionRecord` 只存日志/截图，没有把每步动作落库成可回放步骤。
- ⚠️ UI 自动化用例是独立 `ui_test_cases` 表，与 `testcases.TestCase` 不是同一张表，无关联。

### 环节 5：接口自动化分析 → 写用例
**现状（✅ 导入强，❌ 发现弱）**
- `ApiRequest` 模型完整（method/url/headers/params/body/auth/assertions/extractors/response_schema）。
- 导入器齐全：`IMPORTER_REGISTRY = {postman, har, swagger/openapi}`，`SwaggerImporter` 能完整解析 OpenAPI 2.0/3.x。
- `AIServiceConfig` 可补全参数描述、规范化命名、造 mock 数据、补文档。

**缺口（核心）**
- ❌ **不能从 URL 自动发现接口**。`import-preview/import-batch` 只收已 fetch 的规范内容 JSON，不会自己发请求抓 Swagger。调用方必须先 `GET /v3/api-docs` 拿到 JSON 再传入。
- ❌ `AIServiceConfig` 的 AI 角色只做「补全文档」，没有「从需求/网页反推接口清单」的生成能力。

---

## 三、必须攻克的 4 个关键缺口

| # | 缺口 | 所在模块 | 改造内容 | 难度 |
|---|------|----------|----------|------|
| A | 采纳只写扁平 steps，不建 `TestCaseStep` | requirement_analysis | 在采纳逻辑追加「文本步骤 → `TestCaseStep`」解析 | 低 |
| B | 评审无自动通过 API | reviews | 新增 `auto_approve` action（超管/编排服务可直置 approved） | 低 |
| C | browser-use 探索不沉淀步骤 | ui_automation | 在 `run_task` 挂步骤采集器，把每步 action+定位器落库为 `UITestCaseStep` | 中 |
| D | 接口无法从 URL 自动发现 | api_testing | 新增 URL 采集器（先抓 Swagger/OpenAPI JSON，无则抓 HAR/前端 JS）+ AI 反推接口清单 | 中 |

---

## 四、风险与边界（重点）

### 4.1 安全风险（最高优先级）
- **账号密码给 AI 登录真实系统**：browser-use 会真实操作被测环境。必须：
  - 使用**专用测试账号 + 隔离测试环境**，绝不接生产。
  - 凭据经编排器注入 browser profile / 环境变量，**不写进用例文本、不落日志明文**。
  - 凭据在流水线结束后清除。
- 原型地址若为 Figma/Axure 等需鉴权的，AI 可能无法直接访问（Figma 需 token）。

### 4.2 可靠性风险
- AI 生成用例质量参差 → 评审环节不可完全自动跳过，建议「AI 自审 + 人工抽检」。
- browser-use 探索成功率受页面复杂度影响，复杂 SPA 易失败 → 需失败重试 + 人工补录兜底。
- 接口自动发现依赖目标站是否暴露 Swagger；无 Swagger 时需 HAR/前端 JS 抓取，准确率下降。

### 4.3 配置割裂
- 三套 AI 配置互不相通：`requirement_analysis.AIModelConfig` / `ui_automation.AIIntelligentModeConfig`(browser-use) / `api_testing.AIServiceConfig`。
- 编排前需分别配好 Key，否则流水线会在某阶段因无可用模型中断。**建议**：统一到新建的 `assistant` 多 Provider 引擎（本次升级已具备 7 Provider 注册表）。

### 4.4 数据归属
- `testcases.TestCase` 与 `ui_test_cases` / `ApiRequest` 是三套独立表，无关联。流水线产出的用例分布在三处，需一个「流水线运行记录」把三者聚合，便于追溯。

---

## 五、推荐的分阶段实施路线

> 建议新建独立 app（如 `pipeline` 或 `ai_orchestrator`），用 Celery 链式任务编排，避免阻塞请求。

**Phase 0 — 编排器骨架 + AI 配置统一**
- 建 `pipeline` app：`PipelineRun` 模型（输入/状态/产物关联）、Celery 任务链。
- 复用 `assistant` 的 `AIProviderEngine` 统一 Provider 配置，消除三套割裂。

**Phase 1 — 需求 → 用例(带步骤) → 评审(自动通过)**
- 攻克缺口 A、B。
- 输出：结构化 `TestCase` + `TestCaseStep`，评审自动 approved（保留人工抽检入口）。

**Phase 2 — 接口自动化**
- 攻克缺口 D 的 Swagger 抓取部分（最稳的路径）。
- 编排器抓 `/v3/api-docs` → `import-batch`；用 `AIServiceConfig` 补全文档/造 mock；账号密码写入 `Environment.variables`。

**Phase 3 — UI 自动化**
- 攻克缺口 C（browser-use 步骤采集）。
- 编排器注入 target_url + 凭据 → `run_full_process_sync` → 采集步骤落库 `UITestCaseStep`。

**Phase 4 — 全链路串联 + 看板**
- 五环节串成一条 Celery 链，每步状态回写 `PipelineRun`，前端看板展示进度与产物链接。

---

## 六、编排器接口原型（建议）

```
POST /api/pipeline/runs/
{
  "requirement_doc": <file|text|url>,
  "prototype_url": "https://...",
  "target_url": "https://...",
  "credentials": {"username": "***", "password": "***"},   // 仅编排器内部使用，不落明文
  "project_id": 1,
  "options": {"auto_review": true, "generate_ui": true, "generate_api": true}
}

响应 / 状态机：
PipelineRun.status: created → analyzing → writing_cases → reviewing
                  → ui_analysis → api_analysis → completed / failed
每步产物：requirement_analysis_id, testcase_ids[], review_id,
         ui_testcase_ids[], api_request_ids[]
```

---

## 七、结论与下一步

1. **方案可行**，技术债可控，4 个缺口均为中低难度改造。
2. **最大不在技术，在风险**：账号密码 + 真实环境操作必须隔离；AI 生成质量需人工抽检兜底。
3. **最优切入点**：先打通 Phase 1（需求→用例→评审），价值最高、风险最低、依赖最少。
4. **建议下一步**：确认是否按 Phase 0→4 路线推进；如同意，我可先产出 `pipeline` app 的详细设计 + Phase 1 的具体代码改造方案。

> 注：本分析基于代码探查，未运行任何改造。如需我直接进入 Phase 1 设计或实现，请确认。

---

## 八、代码级复核记录（2026-07-22 二次审核）

> 用户确认：安全风险由操作人自行承担，无需纳入方案约束。本次仅复核非安全类技术判断。

逐条读源码核实了第三节的 4 个缺口与关键旁证，**全部属实**：

| # | 复核项 | 证据（文件:行） | 结论 |
|---|--------|----------------|------|
| A | 采纳只写扁平 `steps`，不建 `TestCaseStep` | `requirement_analysis/views.py:2228-2239`（`TestCase.objects.create` 仅 `steps=...`，全文无 `TestCaseStep.objects.create`） | ✅ 属实 |
| B | 评审无自动通过 API | `reviews/views.py:67` `submit_review` 依赖 `ReviewAssignment`；全文无 `auto_approve` 符号 | ✅ 属实 |
| C | browser-use 探索不沉淀步骤 | `ui_automation/ai_agent.py` 无 `TestCaseStep`/`save_step` 引用；`TestCaseStep.objects.create` 仅出现在 `views.py:1027/1128/2667/2677/2688`（均属 `save_as_testcase` 录制路径） | ✅ 属实 |
| D | 接口不能从 URL 自动发现 | `api_testing/views.py:455/518` `import_preview/import_batch` 强制要求 `data` 字段；`requests.get` 仅用于 `health_check`（:791/:845），非接口发现 | ✅ 属实 |

**旁证复核**：
- `testcases.TestCaseStep` 模型存在（`models.py:56`，`related_name='step_details'`），创建 serializer 不含嵌套步骤写 → 缺口 A 的修复需补批量+嵌套端点。
- 三套 AI 配置确为分立类：`AIModelConfig`（`requirement_analysis/models.py:210`）+ `AIModelService`（:438）、`AIIntelligentModeConfig`（`ui_automation/views_config.py:201`）、`AIServiceConfig`（`api_testing/models.py:608`）。

**复核结论**：原可行性分析技术判断准确，无需修正。剩余待决项仅为实施路径与优先级确认。
