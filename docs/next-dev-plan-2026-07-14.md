# TestHub 下一步开发计划

**日期**: 2026-07-14
**基线**: 开源版同步 12/12 完成，后端 407 tests + 前端 62 tests 全绿
**目标**: 补齐模块短板 → 基础设施建设 → 深度能力增强

---

## 关键发现（影响工作量估算）

深入探查代码后发现，多项功能**后端已完整实现**，仅需前端补齐 UI：

| 功能 | 后端状态 | 前端状态 | 实际工作量 |
|------|----------|----------|-----------|
| JSON Schema 断言 | ✅ 完整（`schema_validator.py` + `utils.py` 执行引擎集成） | ❌ 未暴露（InterfaceManagement.vue + AutomationTesting.vue 缺少 `json_schema` 选项） | 🟢 极小（仅前端） |
| 用例 Excel/CSV 导入 | ✅ 完整（`TestCaseExcelImporter` + `import-preview/import-batch` API） | ❌ 仅导出，无导入 UI | 🟢 小（仅前端） |
| UI Allure 报告 | ✅ 完整（`allure_report.py` 401 行 + test_executor 集成 + fallback） | ✅ 已有 | ⬜ **可移除** — 已完成 |
| URL 断言（包含/等于） | ⚠️ 仅 `test_executor.py` 内联引擎有，独立引擎缺失 | ✅ 已有选项 | 🟡 小（补齐独立引擎） |
| 全局变量管理 | ❌ 无独立 app，分散在 `core/variable_resolver` + `api_testing/Environment` + `crypto` | ❌ 仅 API 测试环境管理页 | 🔴 中（新建 app） |

---

## Phase 1: 快速补齐（后端已就绪，仅需前端）

> 预估总工时：2-3 天

### 1.1 JSON Schema 断言 UI 暴露

**现状**: 后端 `execute_assertions()` 支持 7 种断言类型（含 `json_schema`），但前端下拉仅展示 6 种。

**改动**:
| 文件 | 改动内容 |
|------|----------|
| `frontend/src/views/api-testing/InterfaceManagement.vue` | 断言类型下拉增加 `json_schema` 选项 + schema 编辑器（JSON textarea） |
| `frontend/src/views/api-testing/AutomationTesting.vue` | 同上 |
| `frontend/src/locales/lang/zh-cn/api-testing.js` | 增加 `jsonSchema` / `jsonSchemaDesc` / `schemaRequired` 文案 |
| `frontend/src/locales/lang/en/api-testing.js` | 同上英文 |

**交互设计**:
- 选择 `json_schema` 断言类型时，显示 JSON Schema 编辑 textarea（替代原来的 `expected` 单行输入）
- 可增加"从响应推断 Schema"按钮，调用后端 `infer_schema_from_example()` 生成初始 schema

**验证**: 手动测试 — 创建接口 → 添加 json_schema 断言 → 执行 → 校验结果

---

### 1.2 用例 Excel/CSV 导入前端 UI

**现状**: 后端已有完整导入系统（`TestCaseExcelImporter` + 两阶段 API），前端仅有导出，无导入入口。

**改动**:
| 文件 | 改动内容 |
|------|----------|
| `frontend/src/views/testcases/TestCaseList.vue` | 增加"导入用例"按钮 + el-upload 文件上传 + 预览表格 + 确认导入 |
| `frontend/src/api/testcases.js` | 增加 `importPreview` / `importBatch` API 函数 |
| `frontend/src/locales/lang/zh-cn/testcases.js` | 增加 `import` / `importPreview` / `importSuccess` / `importFailed` 等文案 |
| `frontend/src/locales/lang/en/testcases.js` | 同上英文 |

**交互设计**:
1. 点击"导入用例"按钮 → 弹出 el-dialog
2. el-upload 上传 `.xlsx/.csv` 文件 → 调用 `/api/testcases/testcases/import-preview/`
3. 预览表格展示解析结果（标题/优先级/类型/状态/错误提示）
4. 确认导入 → 调用 `/api/testcases/testcases/import-batch/`
5. 导入结果统计弹框（成功数/失败数/跳过数）

**验证**: 手动测试 + 后端测试 (`apps/testcases/tests/test_excel_importer.py`)

---

### 1.3 URL 断言引擎补齐

**现状**: `urlContains`/`urlEquals` 仅在 `test_executor.py` 内联引擎中实现，独立引擎（`PlaywrightTestEngine`/`SeleniumTestEngine`）缺失。`hasAttribute` 定义了但未实现。

**改动**:
| 文件 | 改动内容 |
|------|----------|
| `apps/ui_automation/playwright_engine.py` | `execute_step()` 断言分支增加 `urlContains`/`urlEquals`/`hasAttribute` |
| `apps/ui_automation/selenium_engine.py` | 同上 |
| `apps/ui_automation/step_executor_utils.py` | `format_assert_success/failure` 增加 `hasAttribute` 类型标签 |

**验证**: 单元测试 + 手动测试（创建 UI 用例 → URL 断言 → 执行）

---

## Phase 2: 基础设施建设

> 预估总工时：7-10 天

### 2.1 全局变量与密钥管理

**现状**: 无独立变量管理 app。变量能力分散在：
- `core/variable_resolver.py` — 运行时函数表达式解析（`${random_int(100,200)}`）
- `api_testing/models.py Environment` — 环境变量存储（仅限 API 测试，绑定 ApiProject）
- `api_testing/crypto.py VariableCrypto` — Fernet 加密工具

**目标**: 建立全局变量管理系统，支持项目级/环境级变量，密钥加密存储，所有模块可引用。

**新建 `apps/variables/`**:

```
apps/variables/
├── models.py          # Variable + VariableGroup 模型
├── serializers.py     # VariableSerializer + GroupSerializer
├── views.py           # VariableViewSet + VariableGroupViewSet
├── permissions.py     # 项目级权限
├── urls.py            # DefaultRouter
├── admin.py
└── migrations/
```

**模型设计**:
```python
class VariableGroup(models.Model):
    project = FK(Project)
    name = CharField  # 如 "默认配置"、"测试环境"
    description = TextField
    scope = CharField  # PROJECT / ENVIRONMENT / GLOBAL

class Variable(models.Model):
    group = FK(VariableGroup)
    key = CharField(max_length=100)    # 变量名
    value = TextField                  # 变量值（secret 类型加密存储）
    type = CharField(choices=[('string','字符串'),('secret','密钥'),('number','数字'),('boolean','布尔')])
    description = TextField(blank=True)
    is_active = BooleanField(default=True)
    created_by = FK(User)
    created_at / updated_at
```

**前端**:
- `frontend/src/views/variables/VariableList.vue` — 变量列表 + CRUD
- `frontend/src/views/variables/VariableGroupList.vue` — 变量组管理
- `frontend/src/api/variables.js` — API 封装
- 路由注册 + 侧边栏菜单 + i18n

**与现有系统集成**:
- `core/variable_resolver.py` 扩展，支持 `{{var.base_url}}` 引用全局变量
- `api_testing/execution_engine.py` `ExecutionContext.from_environment()` 扩展，合并全局变量
- 密钥变量复用 `api_testing/crypto.py` 的 `VariableCrypto`

---

### 2.2 执行环境管理增强

**现状**: `Environment` 模型绑定 `ApiProject`，仅限 API 测试使用。

**目标**: 环境模型解耦为平台级资源，所有模块（API/UI/APP）可共享。

**改动**:
| 文件 | 改动内容 |
|------|----------|
| `apps/api_testing/models.py` | Environment `project` FK 改为 `projects` M2M（多项目共享） |
| `apps/api_testing/serializers.py` | 同步序列化器字段变更 |
| `apps/api_testing/views.py` | 环境列表不限当前项目，支持全局筛选 |
| `frontend/src/components/EnvironmentSelector.vue` | 展示全局+项目环境混合列表 |
| 数据库迁移 | 0007_environment_m2m_project.py |

**增强功能**:
- 环境健康检查定时任务（Celery Beat ping `health_check_url`）
- 环境变量与全局变量合并引用：`{{env.base_url}}` + `{{var.api_key}}`
- UI/APP 自动化执行时也可选择环境

---

## Phase 3: 新模块能力建设

> 预估总工时：10-15 天

### 3.1 Postman/HAR 导入

**目标**: 支持从 Postman Collection 和 HAR 文件一键导入接口定义。

**新建后端**:
```
apps/api_testing/importers/
├── postman_importer.py   # 解析 Postman Collection JSON v2.1
├── har_importer.py       # 解析 HAR JSON (Chrome DevTools 格式)
├── base.py               # 共享字段映射 + ImportResult
```

**API 端点**:
- `POST /api/api-testing/requests/import-postman/` — 上传 Postman 文件
- `POST /api/api-testing/requests/import-har/` — 上传 HAR 文件
- 返回预览数据 → 确认导入

**前端**:
- `InterfaceManagement.vue` 增加"导入"按钮 + el-dialog（文件上传 + 格式选择）
- 预览表格展示导入的接口列表 → 确认写入项目

---

### 3.2 APP 自动化调试日志

**目标**: 执行时实时查看调试日志，排查失败原因。

**改动**:
| 文件 | 改动内容 |
|------|----------|
| `apps/app_automation/airtest_executor.py` | 执行日志写入 `ExecutionLog` 模型，WebSocket 推送 |
| `apps/app_automation/models.py` | 新增 `ExecutionLog` 模型（execution FK + step_number + level + message + timestamp） |
| `frontend/src/views/app-automation/AppExecutionDetail.vue` | 新增日志面板（实时滚动 + 筛选 level） |
| `backend/asgi.py` | WebSocket 路由增加 app-execution 通道 |

---

### 3.3 接口性能监控面板

**目标**: 基于 `RequestHistory` 数据做聚合分析，展示 P50/P90/P99、错误率、吞吐量趋势。

**新建后端**:
| 文件 | 改动 |
|------|------|
| `apps/api_testing/views.py` | 新增 `performance_stats` action（按接口+时间维度聚合） |
| `apps/api_testing/models.py` | 确认 `RequestHistory` 有 `response_time` + `status_code` + `timestamp` 字段 |

**前端**:
- `frontend/src/views/api-testing/PerformanceDashboard.vue` — 新建性能面板
  - ECharts 折线图：响应时间趋势（P50/P90/P99）
  - 柱状图：按接口维度错误率
  - 热力图：按时间段吞吐量
- 路由 + 菜单 + i18n

---

## Phase 4: 深度能力建设（长期）

> 预估总工时：30-50 天，按需启动

| 功能 | 工时 | 依赖 | 说明 |
|------|------|------|------|
| **接口 Mock 服务器** | 7-10 天 | Phase 2.1 全局变量 | 基于接口定义动态生成 Mock，支持延迟/错误码模拟 |
| **Tika/OCR 文档解析** | 3-5 天 | 无 | 需求分析模块增强，支持 PDF/图片解析生成用例 |
| **全局 AI 助手升级** | 10-15 天 | Phase 2.1 全局变量 | 从纯聊天升级到 Function Calling，可操作平台数据 |
| **CI/CD 集成** | 7-10 天 | 无 | `testhub-cli` 命令行 + GitHub Actions/GitLab CI 示例 |
| **测试用例版本管理与 Diff** | 5-7 天 | 无 | `django-simple-history` 或自研快照表 |
| **接口流量回放** | 10-15 天 | Phase 3.1 Postman 导入 | 从网关日志解析真实请求，生成测试用例 |

---

## 建议执行顺序

```
Phase 1（3项） → Phase 2.1 → Phase 2.2 → Phase 3（按需选做） → Phase 4（长期）
  ~3天            ~5天        ~3天         ~10-15天              ~30-50天
```

**优先级理由**:
1. Phase 1 三项后端已就绪，前端补齐最快见效
2. Phase 2.1 全局变量是后续 Mock、AI 助手、环境管理的基础设施
3. Phase 2.2 环境增强依赖全局变量完成后才能做合并引用
4. Phase 3/4 按实际需求选做，不急

---

## 已移除项

| 功能 | 原因 |
|------|------|
| **Webhook 通知** | 用户明确暂不需要 |
| **UI 自动化 Allure 报告** | 已完整实现（`allure_report.py` + test_executor 集成），无需重复 |

---

## 验证策略

每个 Phase 完成后：
1. `venv/Scripts/python.exe manage.py test` — 后端全量测试（基线 407）
2. `cd frontend && npx vite build` — 前端编译验证（零错误）
3. `cd frontend && npx vitest run` — 前端测试（基线 62）
4. 手动功能验证 — 启动前后端服务，逐项操作确认

---

*文档结束*
