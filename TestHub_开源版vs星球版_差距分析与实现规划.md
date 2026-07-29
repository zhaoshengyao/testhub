# TestHub 开源版 vs 星球版差距分析与实现规划

> 分析日期：2026-06-25  
> 分析对象：当前工作区代码（TestHub 开源版）与星球版功能对比文档  
> 目的：从代码与架构层面定位差距，并给出功能一致的实现路径

---

## 1. 总体结论

**开源版与星球版是完全不同的项目**，星球版做了底层架构重构和大量增强。

- 当前开源版已具备一个**比较完整的测试平台基础底座**：Django 4.2 + Vue3 + 14 个核心应用，支持需求分析、API 测试、UI 自动化、APP 自动化、用例/执行/报告/评审/数据工厂等。
- 星球版的核心差异在于：
  1. **架构重构**（目录结构、Django 6.0、Django-Q2、统一配置、一键部署、监控面板）
  2. **AI 智能体化**（Hermes + SKills 技能管理、全局 AI 助手）
  3. **移动端增强**（投屏、性能监控、调试日志）
  4. **运维工具**（Text2SQL、远程服务器工具）
  5. **多模块深度优化**（接口批量导入、Allure 报告统一、知识库驱动、UI 主题等）

如果要在当前开源版代码上实现与星球版功能一致，**不能靠简单打补丁**，需要分阶段做结构性改造。

---

## 2. 架构层差距与实现路径

### 2.1 项目目录结构

**星球版结构特点：**
```
testhub_platform/
├── backend/
│   ├── apps/              # Django apps 统一迁移到 backend 下
│   ├── backend/
│   ├── manage.py
│   ├── requirements.txt
│   ├── start.sh / start.bat
├── frontend/
├── config.yaml            # 全局统一配置文件
├── expand/allure/
└── docs/
```

**当前开源版：**
```
testhub_platform/
├── apps/                  # apps 在根目录
├── backend/               # 仅配置
├── frontend/
├── manage.py              # 在根目录
├── requirements.txt     # 在根目录
├── allure/                # 在根目录
└── docs/
```

| 维度 | 当前开源版 | 星球版 | 差距 | 实现建议 |
|------|----------|--------|------|----------|
| apps 位置 | 根目录 | backend/apps | 目录组织不同 | **P1** 迁移 `apps/` 到 `backend/apps/`，修改 `INSTALLED_APPS` 从 `apps.xxx` 改为 `backend.apps.xxx` |
| manage.py | 根目录 | backend/manage.py | 目录组织不同 | **P1** 移动并更新路径引用 |
| requirements.txt | 根目录 | backend/requirements.txt | 目录组织不同 | **P1** 移动 |
| start.sh/start.bat | 有 `start_all_windows.bat` / `start_all_linux.sh` | backend/start.sh / start.bat | 已有类似脚本，但功能更全面 | **P2** 可选优化，当前脚本已能一键启动多服务 |
| config.yaml | 无 | 全局统一配置 | 缺失 | **P1** 新建 `config.yaml` + 配置中心 |
| expand/allure | 根目录 `allure/` | `expand/allure/` | 目录组织不同 | **P2** 可移动，不影响功能 |

**实施建议：** 目录结构迁移属于**非功能性强需求**，可以先保留现有结构，把功能补齐后再考虑迁移，避免一次性破坏所有导入路径。

---

### 2.2 任务队列框架

**星球版：** Django-Q2（49 行依赖）  
**开源版：** Celery（requirements.txt 中 `celery==5.3.4`，含 amqp/billiard/kombu/vine 等依赖）

| 维度 | 当前开源版 | 差距 | 建议 |
|------|----------|------|------|
| 任务队列 | Celery 已完整集成 | 已满足需求 | **不建议迁移**。Django-Q2 只是部署更轻，但当前 Celery 已覆盖所有场景。若确实想减少依赖，属于 P3 长期优化。 |
| 定时任务 | `manage.py run_all_scheduled_tasks` 独立调度器 | 无 | 当前方案可行，但可升级为 Celery Beat 或 Django-Q2 调度器 |
| 独立定时任务模块 | 内嵌在 `api_testing` 等应用中 | 星球版有独立定时任务模块 | **P1** 可新建 `apps/scheduler/` 统一调度 |

**结论：任务队列不是当前主要差距点**，Celery 完全可以承载星球版的功能。

---

### 2.3 可视化接口性能监控

**星球版：** Admin 后台内置接口性能监控面板，支持按时间/接口维度查看性能。

**当前开源版：**
- `api_testing` 的 `RequestHistory` 模型记录了 `response_time`。
- 但无聚合分析、趋势图、P50/P90/P99、错误率、吞吐量等。
- 无 Admin 内嵌监控面板。

**实现路径（P1）：**
1. 后端：`apps/api_testing/admin.py` 增加自定义 `AdminSite`/`ModelAdmin`，或新增 API 聚合端点 `/api/api-testing/performance/`。
2. 模型：新增 `APIPerformanceSummary`（每日/每小时聚合缓存）。
3. 前端：Admin 用 `simpleui` 自定义首页，或前端 Dashboard 增加 ECharts 性能图表。
4. 数据：`RequestHistory` 已有 `response_time`，可基于此做聚合。

---

### 2.4 Django 版本

**星球版：** Django 6.0  
**开源版：** Django 4.2.7

**差距与建议：**
- Django 6.0 需要 Python 3.12+（当前环境 Python 3.12 已满足）。
- 从 4.2 → 5.x → 6.0 有多个 breaking changes，需要逐步迁移。
- **优先级 P3**，因为功能上可以先用 4.2 实现，后续再升级版本。

---

### 2.5 通知模板与配置中心

**星球版：** 新增通知模板、统一配置中心。

**当前开源版：**
- 有 `notification` 应用（`frontend/src/views/notification`），但需确认是否完整。
- 无 `config.yaml` 文件，配置分散在数据库模型（`DifyConfig`、`AIModelConfig` 等）。

**实现路径（P1）：**
- 新建 `apps/config_center/`：
  - 模型：`GlobalConfig`（分组、键、值、加密标记、环境隔离）
  - 视图：`ConfigViewSet` 提供 CRUD + 按分组获取
  - 管理命令：`load_config_from_yaml` 从 `config.yaml` 导入
- 前端：`configuration` 新增配置中心页面。
- 配置项分类：AI 模型、邮件、Redis、通知模板、系统开关。

---

## 3. 功能层差距与实现路径

### 3.1 Hermes 智能体 + SKills 技能管理（星球独有，高优先级 P2）

**星球版能力：**
- 4 套原生技能：requirements-analysis、requirement-reviewer、testcase-reviewer、universal-testcase-generator
- 支持导入第三方技能包、自定义创建 Skill
- 落地场景：PRD 高保真图 → 测试用例、API 测试用例生成、Playwright MCP 驱动 UI 自动化

**当前开源版：**
- 无 Hermes 智能体概念。
- AI 能力分散：
  - `requirement_analysis`：需求分析与用例生成
  - `assistant`：Dify 对话代理
  - `ui_automation`：browser-use AI 浏览器代理
- 无统一的 Agent 框架、Tool 注册机制、技能编排能力。

**实现路径（高复杂度，P2）：**
1. 新建 `apps/hermes/` 或 `apps/ai_agent/`：
   - 模型：`Agent`（智能体定义）、`Tool`（工具注册）、`AgentTask`（任务执行）、`Skill`（技能包）
   - 设计插件化注册机制：`register_tool(func)` 或 YAML 配置
2. 将现有能力封装为 Tool：
   - `requirement_analysis` → 需求分析工具
   - `api_testing` → 接口测试工具
   - `ui_automation` → UI 自动化工具
   - `app_automation` → APP 自动化工具
3. 技能管理：
   - 模型：`Skill`（名称、描述、触发词、参数 Schema、执行脚本/工作流）
   - 视图：CRUD + 导入第三方技能包（zip/yaml）
   - 执行引擎：根据 Skill 类型调用对应 Tool
4. 前端：新增 `AI Agent` 或 `Skills` 页面，支持技能导入、配置、执行。
5. 参考实现：类似 Dify / LangChain Agent 架构。

---

### 3.2 APP 移动端专项能力（星球独有，高复杂度）

| 能力 | 星球版 | 开源版 | 实现路径 |
|------|--------|--------|----------|
| 手机投屏录制 | 实时视频流 | 仅单帧截图 | 集成 scrcpy（推荐）或 minicap + WebSocket 推流 |
| 设备性能监控 | CPU/内存/流量实时面板 | 仅静态设备规格 | `adb shell dumpsys` 采集 + 定时任务 + 前端图表 |
| APP 性能监控 | 启动时间、FPS、ANR、内存泄漏 | 无 | 在执行 runner 中埋点 + `dumpsys gfxinfo/meminfo` |
| 移动端调试日志 | 实时日志查看 | 无 | 新建 `AppExecutionLog` 模型 + 日志采集钩子 |

**实现路径：**
- 投屏：新建 `apps/app_automation/consumers/screen_mirror.py` WebSocket Consumer，调用 `scrcpy --record-format` 或高频截图。
- 性能：新建 `DevicePerformanceSnapshot` / `AppPerformanceProfile` 模型，用 Celery 定时采集。
- 日志：新建 `AppExecutionLog` 模型，在 `ui_flow_runner.py` 关键步骤记录日志。

---

### 3.3 运维工具模块（星球新增）

#### 3.3.1 Text2SQL（自然语言转 SQL）

**当前开源版：** 无。

**实现路径（P2）：**
1. 新建 `apps/text2sql/`：
   - 模型：`DatabaseConnection`（数据源）、`NL2SQLQuery`（查询记录）
   - 后端：集成 LLM + 数据库 Schema 上下文 + SQL 验证执行
   - 使用 `sqlglot` 做 SQL 语法校验
2. 支持 MySQL 为主，可扩展 ClickHouse。
3. 前端：SQL 编辑器 + 自然语言输入框 + 结果表格。

#### 3.3.2 远程服务器工具

**当前开源版：** 无（`app_automation` 有远程模拟器连接，但不是 SSH 服务器运维）。

**实现路径（P2）：**
1. 新建 `apps/server_ops/`：
   - 模型：`ServerConnection`（主机/端口/认证方式）、`CommandTask`（命令模板）
   - 后端：`paramiko` 实现 SSH 命令执行、SFTP 文件传输
2. 前端：服务器列表 + Web 终端（可用 `xterm.js`）+ 文件管理器。

---

### 3.4 接口测试模块深度优化

| 能力 | 开源版 | 星球版 | 状态 | 实现路径 |
|------|--------|--------|------|----------|
| Swagger 导入 | 已实现（部分） | 完整 | 已实现 | 完善 headers/path 参数、response schema 解析 |
| Postman 导入 | 未实现 | 完整 | 缺失 | 新增 `PostmanParser` |
| HAR 导入 | 未实现 | 完整 | 缺失 | 新增 `HARParser` |
| 接口变量提取 | 已实现 | 完整 | 已实现 | -- |
| 串行上下文传参 | 已实现 | 完整 | 已实现 | -- |
| 响应体树形展示 | 需确认 | 树形/原始视图 + JSONPath | 待确认 | 增强前端 JSON 展示组件 |
| 测试套件跳过条件 | 未实现 | 支持 | 缺失 | 扩展 `TestSuite` 配置 + 执行引擎条件判断 |
| 自定义变量提取 | 已实现 | 支持 | 已实现 | -- |
| 批量添加断言 | 需确认 | 支持 | 待确认 | 前端批量操作 + 后端批量创建 API |
| Allure-pytest 报告 | 已实现 | 完整 | 已实现 | -- |

**实现路径（P1）：**
1. 在 `apps/api_testing/utils.py` 新增 `PostmanParser` 和 `HARParser`。
2. 扩展 `import_batch` 端点按 `import_type` 分发。
3. 前端增加 Postman/HAR 文件上传入口。
4. 测试套件增强：在 `TestSuite` 模型新增 `skip_conditions`，在执行引擎 `execution_engine.py` 中判断。

---

### 3.5 UI 自动化模块全面升级

| 能力 | 开源版 | 星球版 | 状态 | 实现路径 |
|------|--------|--------|------|----------|
| Allure 报告 | 未实现 | 支持 | 缺失 | 参考 `api_testing` 的 Allure 生成逻辑，新增 `ui_automation` 的 Allure 报告端点 |
| 页面/元素双维度筛选 | 基础支持 | 强化联动 | 已实现基础 | 前端优化联动筛选 UI |
| URL 跳转步骤类型 | 已实现 | 支持 | 已实现 | -- |
| 元素库复制/删除/拖拽排序 | 需确认 | 支持 | 待确认 | 前端增强 Element 列表操作 |
| URL 包含断言 | 未实现 | 支持 | 缺失 | 新增 `urlContains` 断言类型 |

**实现路径（P0/P1）：**
- URL 包含断言（P0，1-2 天）：
  - `TestCaseStep.ASSERT_TYPE_CHOICES` 新增 `urlContains`、`urlEquals`
  - 在 `test_executor.py` 中获取 `page.url` 匹配
  - 前端断言编辑区增加 URL 类型选项
- UI Allure 报告（P1，3-5 天）：
  - 复用 `api_testing` 的 Allure CLI 调用模式
  - 在 `UiTestExecutionViewSet` 新增 `generate_allure_report` 端点
  - 前端执行记录页增加 Allure 报告入口

---

### 3.6 AI 测试用例生成模块深度优化

| 能力 | 开源版 | 星球版 | 状态 | 实现路径 |
|------|--------|--------|------|----------|
| Tika 多模态文档解析 | 未实现 | 批量解析多格式/压缩包 | 缺失 | 集成 `tika-python` 或 Tika Server |
| OCR 图片识别 | 仅在 APP 模块 | 需求截图识别 | 缺失 | 复用 `easyocr` 到 `requirement_analysis` |
| 知识库驱动用例生成 | 未实现 | RAG 增强 | 缺失 | 新增向量数据库 + 知识库应用 |
| 知识库批量上传/向量化 | 未实现 | 支持 | 缺失 | 新增 `KnowledgeBase` 模型 + embedding |
| 测试用例批量导入 | 未实现 | 支持 | 缺失 | 新增 Excel/CSV 导入端点 |
| 测试计划创建交互优化 | 需确认 | 重构 | 待确认 | 前端优化用例选择界面 |

**实现路径：**
- Tika 文档解析（P1）：部署 Tika Server，新增 `TikaDocumentExtractor` 类。
- OCR 图片识别（P1）：将 `app_automation/utils/ocr_helper.py` 抽象到 `apps/core/`，在 `requirement_analysis` 中调用。
- 知识库（P2，高复杂度）：
  - 新建 `apps/knowledge_base/`
  - 模型：`KnowledgeBase`、`KnowledgeDocument`、`DocumentChunk`、`VectorIndex`
  - 向量库推荐 ChromaDB（嵌入式，无需额外服务）
  - 在 `requirement_analysis` 中接入 RAG 管道
- 测试用例批量导入（P0）：
  - 新增 `import_testcases` 端点，使用 `openpyxl` 解析 Excel
  - 前端上传弹窗 + 字段映射

---

### 3.7 全局 AI 助手（星球新增）

**当前开源版：**
- `assistant` 应用已实现 Dify 对话代理（`DifyConfig`、`AssistantSession`、`ChatMessage`）。
- 但仅支持文本对话，**不支持系统问答、数据查询、平台 API 调用**。
- 无 Function Calling / Tool Use 能力。

**实现路径（P2）：**
1. 扩展 `assistant` 应用：
   - 新增 `AgentTool` 模型：定义工具（数据查询、API 执行、报告生成）
   - 实现本地 Function Calling：将用户问题路由到对应工具
2. 工具类型：
   - 数据查询：查询项目/用例/执行记录/报告
   - API 执行：调用平台内部 API
   - 报告生成：生成测试报告并返回链接
3. 前端：将 `AssistantView.vue` 从 iframe 升级为全功能 AI 面板。
4. 两种实现方案：
   - **方案 A**：继续用 Dify，在 Dify 工作流中增加调用 TestHub API 的节点。
   - **方案 B**：本地实现 Function Calling（推荐，更可控）。

---

### 3.8 UI 界面全新升级

| 能力 | 开源版 | 星球版 | 建议 |
|------|--------|--------|------|
| 全站图标 | Element Plus 默认 | 统一重构 | **P3** 设计层面优化 |
| 多套主题 | 默认主题 | 翡翠绿/靛蓝/暖橙等 | **P2** 前端增加 CSS 变量主题切换 |

**实现路径：**
- 定义 CSS 变量（主色、辅色、背景色）
- 在 Element Plus 主题系统中覆盖
- 用户配置存储到 localStorage 或后端 `UserConfig`

---

## 4. 实现优先级与阶段规划

### 阶段一：快速补齐（P0，1-2 周）

目标：低成本、高可见度的功能补齐。

1. **UI 自动化 URL 包含断言**（1-2 天）
2. **测试用例批量导入（Excel/CSV）**（2-3 天）
3. **APP 自动化调试日志**（1-2 天）
4. **Swagger 导入完善**（补齐 headers、path 参数、response schema）（2-3 天）

### 阶段二：核心增强（P1，1-2 个月）

目标：补齐核心专业模块与平台能力。

1. **接口测试 Postman/HAR 导入**（3-5 天）
2. **UI 自动化 Allure 报告**（3-5 天）
3. **Tika 多模态文档解析**（3-5 天）
4. **OCR 图片识别接入需求分析**（3-5 天）
5. **接口性能监控面板**（5-7 天）
6. **统一配置中心（config.yaml）**（5-7 天）
7. **APP 设备/APP 性能监控**（5-7 天）
8. **UI 主题切换**（3-5 天）

### 阶段三：AI 与智能体重构（P2，2-3 个月）

目标：实现星球版最核心的 AI 差异化能力。

1. **知识库 + RAG 体系**（15-30 天）
2. **Hermes 智能体框架**（20-30 天）
3. **SKills 技能管理**（15-20 天）
4. **全局 AI 助手（系统问答/数据查询/API 调用）**（15-30 天）
5. **Text2SQL**（15-20 天）
6. **远程服务器运维工具**（10-15 天）

### 阶段四：架构升级（P3，长期）

1. **目录结构迁移**：`apps/` → `backend/apps/`（2-3 天）
2. **Django 4.2 → 6.0 升级**（7-14 天）
3. **Celery → Django-Q2**（可选，7-14 天）
4. **图标与视觉统一设计**（持续）

---

## 5. 技术选型建议

| 功能 | 推荐方案 | 理由 |
|------|----------|------|
| 知识库向量存储 | ChromaDB（嵌入式） | 零部署、Python 原生、与 LangChain 兼容 |
| Embedding 模型 | `sentence-transformers` / 通义千问 Embedding | 兼顾本地与云端 |
| 文档解析增强 | Apache Tika Server | 支持 PDF/Word/PPT/Excel/压缩包 |
| OCR | 复用 easyocr（已安装） | 已包含在 requirements.txt |
| 投屏 | scrcpy + WebSocket | 成熟方案，延迟低 |
| 远程服务器 | paramiko + fabric | SSH/SFTP 标准库 |
| SQL 校验 | sqlglot | 安全解析、防注入 |
| 主题切换 | CSS 变量 + Element Plus 主题 | 轻量可控 |

---

## 6. 风险与注意事项

1. **版本升级风险**：Django 4.2 → 6.0 涉及多个 breaking changes，应放在功能补齐之后。
2. **目录结构迁移**：会改变所有导入路径，必须配合全局替换 + 测试，否则容易破坏。
3. **AI 功能集中化**：Hermes、SKills、全局 AI 助手需要统一架构，避免各自为战。
4. **移动端能力**：投屏和性能监控需要真机/模拟器环境，调试成本高。
5. **安全性**：Text2SQL 和远程服务器工具涉及直接操作数据库/服务器，必须做 SQL 校验、权限控制、命令白名单。
6. **依赖管理**：当前 requirements.txt 已很庞大（193 行），新增依赖应定期清理未使用项。

---

## 7. 总结

当前开源版已经具备**完整的基础测试平台能力**，但距离星球版主要有以下三类差距：

1. **架构组织差距**：apps 目录位置、配置中心、Django 版本，这些属于“搬家”性质，不影响功能但影响维护性。
2. **专业模块增强**：Postman/HAR 导入、Tika/OCR、Allure 报告统一、性能监控，这些属于“在现有模块上增强”。
3. **AI 智能体重构**：Hermes、SKills、知识库 RAG、全局 AI 助手、Text2SQL，这些属于“新增独立模块”，工程量最大，也是星球版最核心的差异化。

**建议落地顺序**：先 P0 快速补齐，再 P1 核心增强，最后 P2 AI 重构。目录结构和版本升级可以放到最后。

---

*文档结束*
