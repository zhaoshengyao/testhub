# TestHub 第一阶段（P0）详细实施方案

> 版本：v1.4  
> 制定日期：2026-06-25  
> 范围：第一阶段 P0 功能（5-6 周，或拆分为 P0a/P0b）  
> 原则：基于当前开源版代码基线，不盲目照搬星球版，不重复造轮子，优先补齐高价值、低成本的基础能力。
>
> v1.4 修正：根据代码核对调整 T2 URL 断言位置、T7 执行引擎兼容 `{value,type}` 变量结构、T1 导入统计字段说明、T5 APP 视图路径、T9 健康检查 SSL 配置说明。

---

## 1. 本阶段目标

完成 9 个 P0 级功能，让开源版达到一个**完整可用的测试平台标准**：

1. **接口测试 Postman/HAR 导入**
2. **UI 自动化 Allure 报告**（本阶段风险最高项，预留缓冲）
3. **UI 自动化 URL 断言**
4. **测试用例 Excel/CSV 批量导入**
5. **APP 自动化调试日志**
6. **通知服务统一重构**
7. **Environment 变量加密与类型管理**（复用现有变量系统，不新建 app）
8. **接口 Schema 校验（契约测试）**
9. **Environment 健康检查与环境增强**（复用现有 Environment 模型）

---

## 2. 任务拆分与责任人（建议）

| 编号 | 任务 | 复杂度 | 预估工期 | 依赖 |
|------|------|--------|----------|------|
| T1 | 接口 Postman/HAR 导入 | 中 | 3-5 天 | 无 |
| T2 | UI 自动化 URL 断言 | 低 | 1-2 天 | 无 |
| T3 | UI 自动化 Allure 报告 | 高 | 7-10 天 | T2 完成后可并行 |
| T4 | 测试用例 Excel/CSV 批量导入 | 中 | 2-3 天 | 无 |
| T5 | APP 自动化调试日志 | 低 | 1-2 天 | 无 |
| T6 | 通知服务统一重构 | 低 | 2-3 天 | T1-T5 完成后执行更稳妥 |
| T7 | Environment 变量加密与类型管理 | 低 | 2-3 天 | 无 |
| T8 | 接口 Schema 校验 | 低 | 2-3 天 | 无 |
| T9 | Environment 健康检查与环境增强 | 低 | 2-3 天 | 无 |

**建议执行顺序（按依赖与风险排序，5-6 周版本）：**
```
Week 1: T2(URL断言) → T5(APP日志) → T7(Environment变量加密)
Week 2: T9(环境健康检查) → T8(Schema校验)
Week 3: T4(用例导入) → T6(通知重构)
Week 4: T1(Postman/HAR导入) 联调
Week 5-6: T3(UI Allure报告) + 全量回归测试
```

**备选：拆分为 P0a / P0b（更稳妥）：**
```
P0a（2-3 周，快速见效）：T2 → T5 → T7 → T8 → T9
P0b（2-3 周，导入与报告）：T4 → T1 → T6 → T3
```

> **执行顺序说明：**
> - T2/T5/T7 成本低、风险小，先落地可热身并建立节奏；
> - T7 复用现有 `Environment` + `ExecutionContext` 变量系统，为 T8、T9 的执行时变量替换提供加密能力；
> - T9 与 T8 都与现有 `Environment` 密切相关，放在一起做可减少上下文切换；
> - T4 为后续 AI 用例生成、需求导入铺路；
> - T1 依赖接口导入逻辑稳定，与 T6 并行可互不干扰；
> - T6 需要 API/UI/APP 执行统计逻辑都稳定后再统一重构，避免重复返工；
> - T3 是本阶段技术风险最高项，放最后确保有充足 buffer；资源紧张时可移出 P0 作为 P1 首项。

---

## 3. T1：接口测试 Postman/HAR 导入

### 3.1 现状

- `ApiRequestViewSet.import_batch`（`apps/api_testing/views.py:435`）已支持 Swagger 风格字段导入。
- 当前仅处理基础字段（name/method/url/headers/params/body），不支持 Postman Collection v2.0/v2.1 和 HAR 格式。
- 已有 `ApiRequest`、`ApiCollection`、`ApiProject` 模型可直接复用。

### 3.2 设计目标

- 支持 `POST /api-testing/requests/import-batch/` 接收 `import_type` 参数：`swagger` / `postman` / `har`。
- 解析后创建/更新 `ApiRequest` 记录，自动归入指定集合或默认集合。
- 支持变量占位符 `{{var}}` 保留原样导入。
- 支持断言、提取器字段的初步导入（Postman 的 tests 脚本可解析为断言，HAR 无断言信息）。

### 3.3 后端变更

#### 3.3.1 新增文件

| 文件 | 用途 |
|------|------|
| `apps/api_testing/importers/__init__.py` | 导入器包 |
| `apps/api_testing/importers/base.py` | 抽象基类 `BaseImporter` |
| `apps/api_testing/importers/swagger_importer.py` | Swagger/OpenAPI 导入器（从 views.py 抽离） |
| `apps/api_testing/importers/postman_importer.py` | Postman Collection 导入器 |
| `apps/api_testing/importers/har_importer.py` | HAR 导入器 |
| `apps/api_testing/importers/factory.py` | 导入器工厂 `get_importer(import_type)` |

#### 3.3.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/api_testing/views.py` | 调整 `import_batch` 方法：参数校验后调用 `ImporterFactory` 分发；保留现有 Swagger 解析逻辑作为 fallback，避免破坏现有调用方 |
| `apps/api_testing/importers/swagger_importer.py` | 将 `import_batch` 内原有 Swagger 解析逻辑逐步迁移至此，实现统一接口 |

#### 3.3.3 核心类设计

```python
# apps/api_testing/importers/base.py
from abc import ABC, abstractmethod
from typing import List, Dict, Any

class BaseImporter(ABC):
    def __init__(self, project_id: int, collection_id: int = None, import_mode: str = 'add'):
        self.project_id = project_id
        self.collection_id = collection_id
        self.import_mode = import_mode  # 'add' | 'skip_existing'
    
    @abstractmethod
    def parse(self, data: Any) -> List[Dict[str, Any]]:
        """返回标准化的 ApiRequest 数据列表"""
        pass
    
    def get_or_create_collection(self, name: str = "默认集合"):
        from apps.api_testing.models import ApiCollection
        if self.collection_id:
            return ApiCollection.objects.get(id=self.collection_id)
        return ApiCollection.objects.get_or_create(
            project_id=self.project_id,
            name=name,
            defaults={'description': '自动导入创建'}
        )[0]
    
    def save(self, items: List[Dict[str, Any]], created_by) -> Dict[str, Any]:
        """批量保存，返回统计信息"""
        pass
```

#### 3.3.4 Postman 导入器实现要点

Postman Collection v2.1 结构：
```json
{
  "info": { "name": "集合名", "schema": "https://schema.getpostman.com/..." },
  "item": [
    {
      "name": "接口名",
      "request": {
        "method": "POST",
        "header": [{"key": "Content-Type", "value": "application/json"}],
        "url": { "raw": "{{base_url}}/api/users", "host": ["{{base_url}}"], "path": ["api", "users"], "query": [{"key": "page", "value": "1"}] },
        "body": { "mode": "raw", "raw": "{\"name\":\"test\"}" }
      },
      "response": [],
      "event": [{"listen": "test", "script": {"exec": ["pm.test(...)", "pm.expect(...).to.eql(...)"]}}]
    }
  ]
}
```

解析逻辑：
1. 递归遍历 `item`，支持文件夹嵌套。
2. 对每个 `request`：
   - `method` → `ApiRequest.method`
   - `url.raw` → `ApiRequest.url`
   - `url.query` → `ApiRequest.params`
   - `header` → `ApiRequest.headers`
   - `body`：
     - `mode=raw` → `body.type='raw'`, `body.content=raw`
     - `mode=formdata` → `body.type='form_data'`
     - `mode=urlencoded` → `body.type='x_www_form_urlencoded'`
3. 根据 `info.name` 创建/获取集合。
4. `event.listen=test` 脚本：使用正则匹配 `pm.expect(pm.response.json().xxx).to.eql(yyy)` 或 `pm.response.to.have.status(200)`，转换为断言列表。

#### 3.3.5 HAR 导入器实现要点

HAR 1.2 结构：
```json
{
  "log": {
    "entries": [
      {
        "request": { "method": "GET", "url": "...", "headers": [], "queryString": [], "postData": {} },
        "response": { "status": 200, "content": { "mimeType": "application/json", "text": "..." } }
      }
    ]
  }
}
```

解析逻辑：
1. 遍历 `log.entries`。
2. 取 `request` 构建 ApiRequest。
3. HAR 无断言信息，仅导入请求定义。
4. 过滤非目标域名请求（可选参数 `filter_domain`）。

#### 3.3.6 API 设计

**端点：** `POST /api-testing/requests/import-batch/`

**请求参数：**
```json
{
  "project_id": 1,
  "collection_id": 2,
  "import_type": "postman",  // swagger | postman | har
  "import_mode": "add",      // add | skip_existing
  "data": { /* Postman/HAR/Swagger JSON */ },
  "requests": [ /* 兼容现有 Swagger 导入的数组格式 */ ],
  "options": {
    "skip_empty_url": true,
    "default_collection_name": "Postman导入"
  }
}
```

> **参数说明：**
> - `data` 与 `requests` 二选一：新导入器使用 `data` 字段接收完整 JSON；保留 `requests` 字段以兼容当前 `import_batch` 已有调用方。
> - `import_mode` 简化为 `add`（新增）和 `skip_existing`（按 `method+url` 去重跳过），第一阶段不做 `replace`/`merge` 逻辑，降低复杂度并避免误删数据。
> - `options.default_collection_name` 仅在未指定 `collection_id` 时使用。

**响应：**
```json
{
  "success": true,
  "import_type": "postman",
  "statistics": {
    "total": 15,
    "created": 12,
    "skipped": 3,
    "updated": 0,
    "failed": 0
  },
  "collection_id": 2,
  "collection_name": "Postman导入",
  "errors": []
}
```

> **统计字段说明：** 本阶段 `import_mode` 仅支持 `add`（新增）和 `skip_existing`（按 `method+url` 去重跳过），不支持更新已存在记录，因此 `updated` 始终为 0。`skipped` 表示因去重规则被跳过的记录数。

### 3.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/api-testing/InterfaceManagement.vue` | 在导入按钮下拉菜单中增加「Postman 导入」「HAR 导入」选项 |
| 新增 `frontend/src/components/api-testing/ImportDialog.vue` | 通用导入弹窗，支持文件上传/JSON 粘贴、导入类型选择、进度展示 |

#### 3.4.1 前端交互流程

1. 用户点击「导入」→ 弹出 ImportDialog。
2. 选择导入类型（Postman/HAR/Swagger）。
3. 选择文件上传或粘贴 JSON。
4. 选择目标项目/集合。
5. 点击确认，调用 `/api-testing/requests/import-batch/`。
6. 展示导入结果统计。

### 3.5 测试计划

- 单元测试：
  - `test_postman_importer.py`：测试 Postman v2.0/v2.1 解析、嵌套文件夹、变量保留、断言提取。
  - `test_har_importer.py`：测试 HAR 解析、域名过滤、请求体识别。
- 集成测试：
  - 调用 `import-batch` 端点，验证数据库记录正确创建。
- 示例数据：
  - 准备 `fixtures/postman_collection_v2.1.json`
  - 准备 `fixtures/har_example.json`

---

## 4. T2：UI 自动化 URL 断言

### 4.1 现状

- `TestCaseStep.ASSERT_TYPE_CHOICES` 当前有 5 种：
  - `textContains`、`textEquals`、`isVisible`、`exists`、`hasAttribute`
- 断言执行逻辑在 `apps/ui_automation/test_executor.py` 中，按 `assert_type` 分发。

### 4.2 设计目标

新增两种 URL 断言类型：
- `urlContains`：当前页面 URL 包含指定字符串
- `urlEquals`：当前页面 URL 等于指定字符串
- （可选）`urlMatches`：正则匹配

### 4.3 后端变更

#### 4.3.1 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/ui_automation/models.py` | `TestCaseStep.ASSERT_TYPE_CHOICES` 新增 `('urlContains', 'URL包含')`、`('urlEquals', 'URL等于')` |
| `apps/ui_automation/test_executor.py` | 在 Playwright 和 Selenium 两个断言执行分支中新增 URL 断言处理 |
| `apps/ui_automation/serializers.py` | 如 AssertType 有 choices 校验，同步更新 |

#### 4.3.2 执行逻辑设计

在 `TestExecutor` 的断言执行方法中，URL 断言**不依赖元素定位器**，必须放在 `if step_data['element']:` 的 `else` 分支中处理。

当前代码中 `assert` 分支位于 element 存在分支内（`execute_step_playwright` 与 `execute_step_selenium` 皆是）。新增 `urlContains`/`urlEquals` 后，无 element 的步骤会进入 `else` 分支，因此需在两处 `else` 中同时添加 URL 断言处理：

```python
# Playwright 分支 execute_step_playwright
if step_data['element']:
    # ... 原有元素相关断言逻辑（textContains/textEquals/isVisible/exists）
else:
    if step_data['action_type'] == 'wait':
        ...
    elif step_data['action_type'] == 'switchTab':
        ...
    elif step_data['action_type'] == 'assert':
        # URL 断言：无需元素定位器
        current_url = self.current_page.url
        resolved_assert_value = resolve_variables(step_data['assert_value'])
        if step_data['assert_type'] == 'urlContains':
            step_result['success'] = resolved_assert_value in current_url
            if not step_result['success']:
                step_result['error'] = f"✗ 断言失败: URL 不包含 '{resolved_assert_value}'\n  - 当前 URL: '{current_url}'"
        elif step_data['assert_type'] == 'urlEquals':
            step_result['success'] = current_url == resolved_assert_value
            if not step_result['success']:
                step_result['error'] = f"✗ 断言失败: URL 不等于 '{resolved_assert_value}'\n  - 当前 URL: '{current_url}'"
```

Selenium 分支 `execute_step_selenium` 的 `else` 中同理，使用 `driver.current_url` 替代 `self.current_page.url`。

> **关键提示：** 不要把 URL 断言放到 `if step_data['element']:` 内部，否则前端保存一个只有 `assert_type/url/assert_value` 而无元素的步骤时，执行会跳过断言直接成功。

#### 4.3.3 数据迁移

生成迁移文件：
```bash
python manage.py makemigrations ui_automation
```

### 4.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/ui-automation/test-cases/TestCaseManager.vue` | 断言类型下拉框新增「URL包含」「URL等于」 |

### 4.5 测试计划

- 单元测试：
  - 测试 Playwright 引擎 URL 断言通过/失败场景。
  - 测试 Selenium 引擎 URL 断言。
- 集成测试：
  - 创建包含 URL 断言的用例，执行后验证结果。

---

## 5. T3：UI 自动化 Allure 报告

### 5.1 现状

- API 测试模块已实现 Allure 报告（`apps/api_testing/views.py` 中 `generate_allure_report`）。
- UI 自动化模块有 `reports.py` 和 `pdf_generator.py`，但无 Allure 报告。
- `allure-pytest==2.15.0` 已在 `requirements.txt` 中。
- `allure/` 目录下已有 Allure CLI 工具。

### 5.2 设计目标

- UI 自动化执行后，可生成 Allure HTML 报告。
- 复用 API 测试模块的 Allure CLI 调用逻辑。
- 前端执行记录页增加「查看 Allure 报告」入口。

> **风险提醒：** 当前 UI 执行基于自定义 `TestExecutor`，未使用 `pytest`，因此不能直接集成 `allure-pytest`。推荐采用**手动生成 Allure result JSON** 的方式，这是本阶段技术风险最高、工作量最大的任务。建议工期预留 **7-10 天**，并先用最小 JSON schema 验证 Allure CLI 可正常渲染。若资源紧张，**可将 T3 移出 P0，作为 P1 阶段首项。**
>
> **MVP 目标：** 第一阶段 Allure 报告不要求完美，只需包含：每个用例 passed/failed 状态、步骤列表、失败截图。其余高级特性（如趋势图、历史记录、行为分类）留到后续迭代。

### 5.3 后端变更

#### 5.3.1 新增文件

| 文件 | 用途 |
|------|------|
| `apps/ui_automation/allure_report.py` | UI Allure 报告生成器，参考 `api_testing/views.py` 的 `generate_allure_report` |

#### 5.3.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/ui_automation/test_executor.py` | 在执行过程中生成 Allure 结果文件（`allure-results/*.json`） |
| `apps/ui_automation/views.py` | `TestExecutionViewSet` 新增 `generate_allure_report` action |
| `apps/ui_automation/models.py` | `TestExecution.report_url` 字段已存在，可直接复用 |
| `apps/ui_automation/serializers.py` | `TestExecutionSerializer` 的 `report_url` 字段已存在 |

#### 5.3.3 Allure 结果生成设计

在执行过程中，为每个用例/步骤生成 Allure 结果：

```python
# apps/ui_automation/allure_report.py
import json
import os
import uuid
from datetime import datetime

class UIAllureReportGenerator:
    def __init__(self, execution_id: int, output_dir: str):
        self.execution_id = execution_id
        self.output_dir = output_dir
        self.results_dir = os.path.join(output_dir, 'allure-results')
        os.makedirs(self.results_dir, exist_ok=True)
    
    def write_case_result(self, case_name: str, status: str, steps: list, attachments: list = None):
        """手动生成单个用例的 Allure result JSON"""
        result = {
            "uuid": str(uuid.uuid4()),
            "historyId": str(uuid.uuid5(uuid.NAMESPACE_DNS, case_name)),
            "name": case_name,
            "status": status,  # passed / failed / skipped / broken
            "stage": "finished",
            "steps": steps,
            "attachments": attachments or [],
            "start": int(datetime.now().timestamp() * 1000),
            "stop": int(datetime.now().timestamp() * 1000),
        }
        file_path = os.path.join(self.results_dir, f"{result['uuid']}-result.json")
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False)
        return file_path
    
    def copy_attachment(self, source_path: str) -> str:
        """将截图复制到 allure-results，返回相对文件名"""
        if not source_path or not os.path.exists(source_path):
            return None
        ext = os.path.splitext(source_path)[1] or '.png'
        dest_name = f"{uuid.uuid4().hex}{ext}"
        dest_path = os.path.join(self.results_dir, dest_name)
        # 复制文件
        import shutil
        shutil.copy2(source_path, dest_path)
        return dest_name
    
    def generate_html(self) -> str:
        """调用 Allure CLI 生成 HTML 报告"""
        # 复用 api_testing 的 Allure CLI 调用逻辑
        pass
```

> **重要：** 由于当前 UI 执行使用自定义 `TestExecutor` 而非 pytest，**不要直接集成 `allure-pytest`**（`import allure` 在非 pytest 上下文中无法工作）。必须采用**手动生成 Allure result JSON** 的方式。
>
> 实施前先用最小 JSON 样例调用 Allure CLI 生成报告，确认 schema 正确后再接入执行器。

参考 Allure 结果 JSON 格式：
```json
{
  "uuid": "...",
  "historyId": "...",
  "name": "用例名",
  "status": "passed",
  "stage": "finished",
  "steps": [
    {"name": "打开首页", "status": "passed", "stage": "finished", "parameters": [], "start": ..., "stop": ...}
  ],
  "attachments": [
    {"name": "截图", "source": "xxx.png", "type": "image/png"}
  ],
  "start": 1234567890,
  "stop": 1234567900
}
```

实现步骤：
1. 在执行器 `TestExecutor.run()` 中初始化 `UIAllureReportGenerator`。
2. 每个用例开始/结束生成一个 Allure result JSON。
3. 每个步骤作为 `steps` 数组元素，附带截图附件。
4. 执行结束后调用 Allure CLI `generate` 命令生成 HTML。
5. 将报告路径写入 `TestExecution.report_url`。

#### 5.3.4 API 设计

**端点：** `POST /ui-automation/test-executions/{id}/generate-allure-report/`

**响应：**
```json
{
  "success": true,
  "report_url": "/media/ui-automation/allure-reports/execution_123/index.html",
  "message": "报告生成成功"
}
```

> 注：也可在 `run_suite` 执行完成后自动生成，无需单独调用。

### 5.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/ui-automation/executions/ExecutionList.vue` | 执行记录行增加「Allure 报告」按钮 |
| `frontend/src/views/ui-automation/reports/ReportList.vue` | 报告列表增加 Allure 报告类型卡片 |

### 5.5 测试计划

- 单元测试：
  - 测试 `UIAllureReportGenerator` 生成的 JSON 格式合法性（先用最小 result JSON 验证）。
  - 测试失败用例截图附件路径正确。
- 集成测试：
  - 执行一个 UI 测试套件，验证 Allure HTML 报告可正常生成和访问。
- MVP 验收：
  - 报告包含用例列表、状态、步骤名称；失败用例附带截图即可。

---

## 6. T4：测试用例 Excel/CSV 批量导入

### 6.1 现状

- `apps.testcases.models.TestCase` 模型字段清晰：`title`/`description`/`preconditions`/`steps`/`expected_result`/`priority`/`status`/`test_type`/`tags`。
- `TestCaseGenerationTaskViewSet.save_to_records`（`requirement_analysis/views.py:2232`）已实现 AI 生成用例保存到 `testcases`，字段映射逻辑可直接参考。
- 前端 `package.json` 已安装 `xlsx` 库。

### 6.2 设计目标

- 支持 Excel (.xlsx) 和 CSV 批量导入测试用例。
- 支持字段映射（用户可配置 Excel 列名 → 模型字段）。
- 支持多步骤用例（多行合并为一个用例，或用例与步骤分离）。
- 支持导入预览（先解析展示，用户确认后再保存）。

### 6.3 数据模型

无需新增模型，复用 `apps.testcases.TestCase` 和 `apps.testcases.TestCaseStep`。

### 6.4 后端变更

#### 6.4.1 新增文件

| 文件 | 用途 |
|------|------|
| `apps/testcases/importers/__init__.py` | 导入器包 |
| `apps/testcases/importers/base.py` | 抽象基类 |
| `apps/testcases/importers/excel_importer.py` | Excel/CSV 解析器 |

#### 6.4.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/testcases/views.py` | 新增 `TestCaseViewSet.import_batch` action |
| `apps/testcases/urls.py` | 注册路由（如使用 DefaultRouter） |

#### 6.4.3 核心类设计

```python
# apps/testcases/importers/excel_importer.py
import openpyxl
import csv
import io
from typing import List, Dict, Any

class TestCaseExcelImporter:
    DEFAULT_FIELD_MAPPING = {
        '标题': 'title',
        '描述': 'description',
        '前置条件': 'preconditions',
        '步骤': 'steps',
        '预期结果': 'expected_result',
        '优先级': 'priority',
        '类型': 'test_type',
        '标签': 'tags',
    }
    
    def __init__(self, file_content: bytes, file_type: str, field_mapping: Dict[str, str] = None):
        self.file_content = file_content
        self.file_type = file_type  # 'xlsx' | 'csv'
        self.field_mapping = field_mapping or self.DEFAULT_FIELD_MAPPING
    
    def parse(self) -> List[Dict[str, Any]]:
        if self.file_type == 'xlsx':
            return self._parse_excel()
        elif self.file_type == 'csv':
            return self._parse_csv()
        raise ValueError(f"不支持的文件类型: {self.file_type}")
    
    def _parse_excel(self) -> List[Dict[str, Any]]:
        wb = openpyxl.load_workbook(io.BytesIO(self.file_content))
        ws = wb.active
        headers = [cell.value for cell in ws[1]]
        rows = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            row_dict = {}
            for idx, header in enumerate(headers):
                if header and header in self.field_mapping:
                    row_dict[self.field_mapping[header]] = row[idx]
            rows.append(row_dict)
        return rows
    
    def _parse_csv(self) -> List[Dict[str, Any]]:
        content = self.file_content.decode('utf-8-sig')
        reader = csv.DictReader(io.StringIO(content))
        rows = []
        for row in reader:
            mapped = {self.field_mapping[k]: v for k, v in row.items() if k in self.field_mapping}
            rows.append(mapped)
        return rows
```

#### 6.4.4 导入策略

**单表模式（推荐第一阶段）：**
- 每行 Excel 对应一个 TestCase。
- `steps` 字段为文本，多步骤用换行符分隔。
- 如需结构化步骤，可后续扩展「用例 ID 合并模式」。

**字段处理：**
- `project_id`：必填，所有导入用例归属该项目。
- `author`：必填，取当前登录用户作为 `created_by`/`updated_by`。
- `title`：必填，为空时标记为 invalid 行。
- `priority`：支持 P0/P1/P2/P3 → 映射为 critical/high/medium/low。
- `test_type`：支持 功能/接口/UI/性能/安全 → 映射为 functional/api/ui/performance/security。
- `tags`：支持逗号分隔或 JSON 数组字符串，统一转换为 Python 列表后存入 `JSONField`；空值转为 `[]`。
- `status`：默认 `draft`（草稿），也可通过字段映射指定。
- `steps` 与 `expected_result`：纯文本字段，多步骤建议用换行符分隔。

#### 6.4.5 API 设计

**端点 1 - 预览：** `POST /testcases/test-cases/import-preview/`

**请求：**
```json
{
  "project_id": 1,
  "file": <multipart>,
  "field_mapping": {
    "标题": "title",
    "步骤": "steps"
  }
}
```

**响应：**
```json
{
  "total": 100,
  "valid": 98,
  "invalid": 2,
  "preview": [
    {"row": 2, "title": "登录功能", "steps": "...", "expected_result": "...", "priority": "high"}
  ],
  "errors": [
    {"row": 5, "reason": "标题为空"}
  ]
}
```

**端点 2 - 确认导入：** `POST /testcases/test-cases/import-batch/`

**请求：**
```json
{
  "project_id": 1,
  "data": [ /* 预览后的数据 */ ],
  "import_mode": "add"  // add | skip_existing
}
```

> 后端从 `request.user` 获取 `author`/`created_by`，无需前端显式传递。若字段校验失败，返回每行失败原因。

**响应：**
```json
{
  "success": true,
  "created": 98,
  "skipped": 0,
  "updated": 0,
  "failed": 0
}
```

### 6.5 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/testcases/` | 新增「批量导入」按钮 |
| 新增 `frontend/src/components/testcases/TestCaseImportDialog.vue` | 导入弹窗：文件上传、字段映射、预览、确认导入 |

### 6.6 测试计划

- 单元测试：
  - 测试 Excel/CSV 解析、字段映射、优先级/类型转换。
- 集成测试：
  - 调用 import-preview 和 import-batch，验证数据库记录。
- 示例数据：
  - `fixtures/testcases_template.xlsx`
  - `fixtures/testcases_template.csv`

---

## 7. T5：APP 自动化调试日志

### 7.1 现状

- `UiFlowRunner`（`apps/app_automation/runners/ui_flow_runner.py`）使用 Python `logging` 输出步骤日志。
- `AppTestExecution` 模型没有日志字段，仅 `error_message` 存储错误摘要。
- UI 自动化模块有 `TestCaseExecution.execution_logs` TextField，但 APP 模块缺失。

### 7.2 设计目标

- 结构化存储 APP 执行步骤日志。
- 前端可实时/事后查看执行日志（按时间、级别、步骤筛选）。
- 支持日志级别：`DEBUG`、`INFO`、`WARN`、`ERROR`。

### 7.3 后端变更

#### 7.3.1 新增模型

```python
# apps/app_automation/models.py

class AppExecutionLog(models.Model):
    LEVEL_CHOICES = [
        ('DEBUG', '调试'),
        ('INFO', '信息'),
        ('WARN', '警告'),
        ('ERROR', '错误'),
    ]
    
    execution = models.ForeignKey(
        'AppTestExecution',
        on_delete=models.CASCADE,
        related_name='logs',
        verbose_name='执行记录'
    )
    timestamp = models.DateTimeField(auto_now_add=True, verbose_name='时间')
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES, default='INFO')
    step_name = models.CharField(max_length=500, blank=True, verbose_name='步骤名称')
    step_index = models.IntegerField(default=0, verbose_name='步骤序号')
    message = models.TextField(verbose_name='日志内容')
    screenshot = models.ImageField(upload_to='app_logs/%Y/%m/', blank=True, null=True, verbose_name='截图')
    extra_data = models.JSONField(default=dict, blank=True, verbose_name='扩展数据')
    
    class Meta:
        db_table = 'app_execution_logs'
        ordering = ['timestamp', 'id']
        indexes = [
            models.Index(fields=['execution', 'level']),
            models.Index(fields=['execution', 'timestamp']),
        ]
```

#### 7.3.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/app_automation/models.py` | 新增 `AppExecutionLog` 模型 |
| `apps/app_automation/runners/ui_flow_runner.py` | 将 `logger.info/error` 改为写入 `AppExecutionLog`；失败时附加截图 |
| `apps/app_automation/views/execution_views.py` | `AppTestExecutionViewSet` 新增 `logs` action |
| `apps/app_automation/serializers.py` | 新增 `AppExecutionLogSerializer` |

#### 7.3.3 日志采集实现

在 `UiFlowRunner` 中注入 `log_callback`，并向后兼容：

```python
class UiFlowRunner:
    def __init__(self, image_base_dir=None, username=None, execution_id=None, log_callback=None):
        # ...
        self.execution_id = execution_id
        self.log_callback = log_callback or self._default_log_callback
    
    def _default_log_callback(self, level, step_name, step_index, message, screenshot=None, extra=None):
        if self.execution_id:
            # 优先写入内存/队列，执行结束或步骤批量落库
            AppExecutionLog.objects.create(
                execution_id=self.execution_id,
                level=level,
                step_name=step_name,
                step_index=step_index,
                message=message,
                screenshot=screenshot,
                extra_data=extra or {}
            )
    
    def _execute_step(self, step, index):
        self.log_callback('INFO', step.get('name', ''), index, f"开始执行步骤: {step.get('name', '')}")
        try:
            # ... 执行逻辑
            self.log_callback('INFO', step.get('name', ''), index, "步骤执行成功")
        except Exception as e:
            screenshot = self._take_screenshot()
            self.log_callback('ERROR', step.get('name', ''), index, str(e), screenshot=screenshot)
            raise
```

> **性能优化：** 默认使用 `AppExecutionLog.objects.create` 单条写入；步骤数较多时，可改为先收集到内存列表，步骤结束或失败时调用 `AppExecutionLog.objects.bulk_create(log_batch)` 批量写入，避免高频单条 insert。
>
> **兼容性：** `execution_id` 与 `log_callback` 均为新增可选参数，不传递时保持原有行为，避免破坏现有调用方。

#### 7.3.4 API 设计

**端点：** `GET /app-automation/test-executions/{id}/logs/`

**查询参数：**
- `level`：INFO/ERROR/DEBUG/WARN
- `step_index`：步骤序号
- `start_time` / `end_time`：时间范围
- `page` / `page_size`：分页

**响应：**
```json
{
  "count": 50,
  "results": [
    {
      "id": 1,
      "timestamp": "2026-06-25T10:00:01Z",
      "level": "INFO",
      "step_name": "点击登录按钮",
      "step_index": 3,
      "message": "步骤执行成功",
      "screenshot": "/media/app_logs/2026/06/xxx.png"
    }
  ]
}
```

### 7.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/app-automation/executions/ExecutionList.vue` | 执行记录行增加「查看日志」按钮 |
| 新增 `frontend/src/views/app-automation/executions/ExecutionLogDialog.vue` | 日志查看弹窗：按级别筛选、按步骤分组、时间轴展示 |

### 7.5 测试计划

- 单元测试：
  - 测试 `UiFlowRunner` 日志回调正确写入数据库。
- 集成测试：
  - 执行一个 APP 测试用例，验证日志 API 返回正确。

---

## 8. T6：通知服务统一重构

### 8.1 现状

- `apps/core/models.py` 已有 `UnifiedNotificationConfig`，支持飞书/企微/钉钉三种 Webhook。
- `apps/api_testing/views.py` 中已有 Webhook 发送的局部实现，UI/APP 模块也有各自的邮件/Webhook 通知代码。
- 当前问题：
  - 通知逻辑分散在三个模块中，重复实现飞书/企微/钉钉签名算法；
  - 邮件通知与 Webhook 通知未统一入口；
  - 模板和变量替换由各模块自行维护，格式不一致。

> **方案修正说明：** 原方案将 T6 定义为「新增 Webhook 通知能力」，但代码基线已具备该能力。本任务应聚焦为**将分散的通知代码重构为统一服务**，而非重新实现。

### 8.2 设计目标

- 统一通知发送服务，支持邮件 + Webhook（飞书/企微/钉钉）。
- 将 API/UI/APP 三个模块的执行完成通知统一调用该服务。
- 支持通知模板变量替换（项目名称、用例数、通过数、失败数、报告链接等）。
- 兼容现有 `UnifiedNotificationConfig` 的字段结构；若当前字段与下方设计不一致，按实际字段名适配。

### 8.3 后端变更

#### 8.3.1 新增文件

| 文件 | 用途 |
|------|------|
| `apps/core/notification_service.py` | 统一通知服务 `NotificationService` |
| `apps/core/message_templates.py` | 通知消息模板 |

#### 8.3.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/api_testing/views.py` | 替换原有局部 Webhook/邮件通知代码，改为调用 `NotificationService` |
| `apps/ui_automation/views.py` | `run_suite` 执行完成后调用 `NotificationService`（当前手动执行套件无通知，此处为新增）；同时保留/复用定时任务 `_send_task_notification` 中的通知逻辑 |
| `apps/app_automation/tasks.py` | 执行完成后调用 `NotificationService`，替换现有 `_send_app_webhook_notification` / 邮件通知逻辑 |

#### 8.3.3 统一通知服务设计

> 以下设计基于常见的 `UnifiedNotificationConfig` 字段。若实际模型字段不同（例如没有 `notification_type`/`email_recipients`），按实际字段调整，核心逻辑不变。

```python
# apps/core/notification_service.py
import requests
import json
import hmac
import hashlib
import base64
import urllib.parse
import time
from django.core.mail import send_mail
from apps.core.models import UnifiedNotificationConfig

class NotificationService:
    def __init__(self, config: UnifiedNotificationConfig = None):
        self.config = config or UnifiedNotificationConfig.get_default()
    
    def send(self, event_type: str, context: dict):
        """
        event_type: 'execution_success' | 'execution_failure' | 'scheduled_task'
        context: 模板变量，如 project_name, total, passed, failed, report_url
        """
        if not self.config or not self.config.is_active:
            return
        
        message = self._render_message(event_type, context)
        
        # 根据实际模型字段判断：若字段名不同则适配
        if getattr(self.config, 'enable_email', False):
            self._send_email(message, context)
        
        if getattr(self.config, 'enable_webhook', False):
            self._send_webhook(message, context)
    
    def _render_message(self, event_type: str, context: dict) -> str:
        templates = {
            'execution_success': '项目 {project_name} 测试执行成功！\n总计: {total}\n通过: {passed}\n失败: {failed}\n报告: {report_url}',
            'execution_failure': '项目 {project_name} 测试执行失败！\n总计: {total}\n通过: {passed}\n失败: {failed}\n报告: {report_url}',
        }
        return templates.get(event_type, '').format(**context)
    
    def _send_email(self, message, context):
        recipients = getattr(self.config, 'email_recipients', []) or []
        if not recipients:
            return
        send_mail(
            subject=f"[{context.get('project_name')}] 测试执行通知",
            message=message,
            from_email=None,
            recipient_list=recipients
        )
    
    def _send_webhook(self, message, context):
        bots = self.config.get_webhook_bots() if hasattr(self.config, 'get_webhook_bots') else []
        for bot in bots:
            if bot.get('type') == 'feishu':
                self._send_feishu(bot, message)
            elif bot.get('type') == 'wechat':
                self._send_wechat(bot, message)
            elif bot.get('type') == 'dingtalk':
                self._send_dingtalk(bot, message)
    
    def _send_feishu(self, bot, message):
        payload = {"msg_type": "text", "content": {"text": message}}
        headers = {"Content-Type": "application/json"}
        if bot.get('secret'):
            timestamp = str(int(time.time()))
            string_to_sign = f"{timestamp}\n{bot['secret']}"
            sign = base64.b64encode(hmac.new(bot['secret'].encode(), string_to_sign.encode(), hashlib.sha256).digest()).decode()
            payload["timestamp"] = timestamp
            payload["sign"] = sign
        requests.post(bot['url'], json=payload, headers=headers, timeout=10)
    
    def _send_wechat(self, bot, message):
        payload = {"msgtype": "text", "text": {"content": message}}
        requests.post(bot['url'], json=payload, timeout=10)
    
    def _send_dingtalk(self, bot, message):
        payload = {"msgtype": "text", "text": {"content": message}}
        if bot.get('secret'):
            timestamp = str(round(time.time() * 1000))
            string_to_sign = f"{timestamp}\n{bot['secret']}"
            sign = urllib.parse.quote_plus(base64.b64encode(hmac.new(bot['secret'].encode(), string_to_sign.encode(), hashlib.sha256).digest()).decode())
            payload["timestamp"] = timestamp
            payload["sign"] = sign
        requests.post(bot['url'], json=payload, timeout=10)
```

### 8.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/configuration/ConfigurationCenter.vue` 或 `frontend/src/views/configuration/Notification.vue` | 统一通知配置页面，支持配置 Webhook 机器人和邮件收件人 |
| 现有 API/UI/APP 通知设置页 | 改为调用统一配置，避免重复维护 |

### 8.5 测试计划

- 单元测试：
  - 测试三种 Webhook 签名算法（飞书、企微、钉钉）。
  - 测试模板变量替换。
  - 测试配置不存在或 `is_active=False` 时静默跳过。
- 集成测试：
  - 执行一个测试套件，验证通知成功发送到 mock webhook 服务器。
- 回归测试：
  - 原有 API 测试模块的邮件/Webhook 通知行为保持一致。

---

## 9. T7：Environment 变量加密与类型管理

### 9.1 现状

- 当前接口/UI/APP 测试中存在大量硬编码的 URL、Token、账号密码。
- `apps/api_testing/execution_engine.py` 已提供 `ExecutionContext` 和 `resolve_reference()`，支持 `{{env.xxx}}`、`{{runtime.xxx}}`、`{{step.xxx}}` 和遗留变量解析。
- `apps/api_testing/models.py` 中的 `Environment` 模型已有 `variables` JSONField，用于存储环境变量。
- `apps/core/variable_resolver.py` 提供 `${function()}` 动态函数解析。
- 敏感信息（密码、API Key）在 `Environment.variables` 中明文存储，存在安全风险。
- **本任务不复用/新建 `apps/variables`，而是在现有 `Environment` 变量系统基础上增强加密和类型管理能力。**

### 9.2 设计目标

- 在现有 `Environment` 变量系统中支持变量类型：`string`、`secret`。
- 敏感变量（`secret`）加密存储，列表接口返回时脱敏。
- 在执行引擎中读取 `secret` 类型值时自动解密，确保发送请求时使用真实值。
- 前端变量展示时默认脱敏，提供权限查看真实值。

### 9.3 后端变更

#### 9.3.1 新增文件

| 文件 | 用途 |
|------|------|
| `apps/api_testing/crypto.py` | 基于 `cryptography.fernet` 的加密/解密工具 |

#### 9.3.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/api_testing/models.py` | `Environment` 的 `variables` 数据结构支持 `{ "key": { "value": "xxx", "type": "string|secret" } }`；兼容旧版纯字符串格式 |
| `apps/api_testing/serializers.py` | `EnvironmentSerializer` 读取时 `secret` 类型值脱敏为 `********`；写入时允许更新真实值 |
| `apps/api_testing/execution_engine.py` | `ExecutionContext` 读取环境变量时，自动解密 `secret` 类型值 |
| `backend/settings.py` | 配置变量加密密钥（默认从 `SECRET_KEY` 派生） |

#### 9.3.3 数据结构兼容

旧数据格式：
```json
{
  "base_url": "https://api.example.com",
  "api_key": "sk-123456"
}
```

新数据格式（向后兼容，旧格式视为 `type=string`）：
```json
{
  "base_url": {
    "value": "https://api.example.com",
    "type": "string"
  },
  "api_key": {
    "value": "gAAAAAB...",
    "type": "secret"
  }
}
```

#### 9.3.4 核心类设计

```python
# apps/api_testing/crypto.py
from cryptography.fernet import Fernet
from django.conf import settings
import hashlib
import base64

class VariableCrypto:
    def __init__(self):
        key = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(key))
    
    def encrypt(self, value: str) -> str:
        if value is None:
            return value
        return self._fernet.encrypt(value.encode()).decode()
    
    def decrypt(self, value: str) -> str:
        if value is None:
            return value
        return self._fernet.decrypt(value.encode()).decode()


# apps/api_testing/serializers.py 中的脱敏处理
from apps.api_testing.crypto import VariableCrypto

crypto = VariableCrypto()

def mask_secret_variables(variables):
    """序列化时对 secret 类型值脱敏"""
    result = {}
    for key, item in variables.items():
        if isinstance(item, dict) and item.get('type') == 'secret':
            result[key] = {'value': '********', 'type': 'secret'}
        elif isinstance(item, dict):
            result[key] = item
        else:
            # 旧格式兼容
            result[key] = {'value': item, 'type': 'string'}
    return result


def encrypt_secret_variables(variables):
    """反序列化时加密 secret 类型值"""
    result = {}
    for key, item in variables.items():
        if isinstance(item, dict) and item.get('type') == 'secret':
            raw_value = item.get('value', '')
            if raw_value != '********':  # 前端用 ******** 表示不更新
                result[key] = {
                    'value': crypto.encrypt(raw_value),
                    'type': 'secret'
                }
            else:
                # 保留原值，需要重新查询数据库获取
                result[key] = item
        elif isinstance(item, dict):
            result[key] = item
        else:
            result[key] = {'value': item, 'type': 'string'}
    return result
```

#### 9.3.5 执行引擎兼容

现有 `ExecutionContext._normalize_value` 会递归规范化字典。当变量值变为 `{"value": "xxx", "type": "secret"}` 时，会被当作普通字典递归，导致引用该变量的地方拿到整个 dict。必须让执行引擎识别新版结构并自动解密：

```python
# apps/api_testing/execution_engine.py
class ExecutionContext:
    def _normalize_value(self, value):
        if isinstance(value, dict):
            # 兼容新版 {value, type} 变量结构
            if 'value' in value and 'type' in value:
                from apps.api_testing.crypto import VariableCrypto
                raw = value.get('value') or ''
                if value.get('type') == 'secret' and raw:
                    try:
                        return VariableCrypto().decrypt(raw)
                    except Exception:
                        # 解密失败时返回原始值，避免阻断执行
                        return raw
                return raw
            # 兼容旧版 currentValue/initialValue
            if 'currentValue' in value or 'initialValue' in value:
                return value.get('currentValue') or value.get('initialValue') or ''
            return {k: self._normalize_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._normalize_value(item) for item in value]
        return value
```

> 说明：`ExecutionContext.from_environment(environment)` 会读取 `environment.variables` 并调用 `_normalize_mapping`，因此上述修改可保证执行时 secret 变量自动解密为真实值；序列化脱敏仍由 `EnvironmentSerializer` 负责。

#### 9.3.5 API 设计

复用现有环境管理 API：
- `GET/POST /api-testing/environments/`
- `GET/PUT/PATCH/DELETE /api-testing/environments/{id}/`

**变量渲染测试端点（可选）：**
- `POST /api-testing/environments/{id}/render/`：传入模板字符串，返回渲染结果（自动解密 secret）。

### 9.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/api-testing/EnvironmentManagement.vue` | 变量表格增加「类型」列（字符串/密钥），密钥值默认显示 `********`，提供查看/隐藏按钮 |
| `frontend/src/views/api-testing/components/EnvironmentTable.vue` | 同步展示类型与脱敏状态 |

### 9.5 测试计划

- 单元测试：
  - 测试 `VariableCrypto` 加密/解密对称性。
  - 测试 `EnvironmentSerializer` 对 `secret` 类型脱敏。
  - 测试旧格式变量（纯字符串）兼容。
  - 测试执行引擎读取 `secret` 时自动解密。
- 集成测试：
  - 创建含 `secret` 的环境变量，执行接口测试，验证请求头中使用真实值。

---

## 10. T8：接口 Schema 校验（契约测试）

### 10.1 现状

- `api_testing` 已支持 `status_code`、`contains`、`equals` 等基础断言。
- 缺少对响应结构进行 schema 级别校验的能力。
- Swagger 导入时只保存了接口定义，未保存响应 schema。

### 10.2 设计目标

- 新增 `json_schema` 断言类型，自动校验响应是否符合 JSON Schema。
- 从 Swagger/OpenAPI 导入时自动提取并保存响应 schema。
- 提供 schema 可视化编辑与快速生成（从示例响应推断）。

### 10.3 后端变更

#### 10.3.1 新增文件

| 文件 | 用途 |
|------|------|
| `apps/api_testing/schema_validator.py` | JSON Schema 校验封装 |

#### 10.3.2 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/api_testing/models.py` | `ApiRequest` 新增 `response_schema` JSONField |
| `apps/api_testing/execution_engine.py` | 断言执行时支持 `json_schema` 类型 |
| `apps/api_testing/importers/swagger_importer.py` | 导入时自动提取 `responses[200].schema` 保存到 `response_schema` |
| `apps/api_testing/serializers.py` | `ApiRequestSerializer` 增加 `response_schema` 字段 |

#### 10.3.3 断言执行逻辑

```python
# apps/api_testing/execution_engine.py
from jsonschema import validate, ValidationError

class AssertionExecutor:
    def execute_json_schema(self, response, schema):
        try:
            validate(instance=response.json(), schema=schema)
            return AssertionResult(passed=True, actual="JSON 结构符合 schema", expected=schema)
        except ValidationError as e:
            return AssertionResult(
                passed=False,
                actual=f"校验失败: {e.message}",
                expected=schema,
                path=list(e.path)
            )
```

#### 10.3.4 API 设计

- `ApiRequest` 新增字段 `response_schema`。
- 执行断言时，若 `assert_type == 'json_schema'`，则读取 `assert_value` 或 `api_request.response_schema` 进行校验。

### 10.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/api-testing/InterfaceManagement.vue` | 接口编辑页新增「响应 Schema」Tab，支持 JSON 编辑与从示例生成 |
| `frontend/src/components/api-testing/AssertionConfig.vue` | 断言类型下拉新增「JSON Schema 校验」 |

### 10.5 测试计划

- 单元测试：
  - 测试 `AssertionExecutor.execute_json_schema` 对必填字段、类型、枚举的校验。
  - 测试 Swagger 导入时 schema 正确提取。
- 集成测试：
  - 执行接口测试，响应结构不符合 schema 时正确标记失败。

---

## 11. T9：Environment 健康检查与环境增强

### 11.1 现状

- `apps/api_testing/models.py` 已有 `Environment` 模型，包含 `name`、`scope`、`variables`、`is_active`、`project` 等字段。
- 前端已有 `EnvironmentManagement.vue` 和 `EnvironmentTable.vue` 用于环境 CRUD。
- `RequestHistory`、`TestSuite`、`ScheduledTask` 均已关联 `Environment`。
- 没有环境健康检查机制；环境切换时依赖 `variables` 中的 `base_url`、headers 等。
- **本任务不新建 `base_url`/`headers` 字段，而是复用现有 `Environment.variables`，并增加健康检查、状态、排序能力。**

### 11.2 设计目标

- 扩展 `Environment` 模型，支持健康检查 URL、健康状态、最后检查时间、排序字段。
- 提供环境健康检查 API（HTTP 探活）。
- 在接口执行/测试套件执行时，支持选择环境，自动使用 `variables` 中的 `base_url`、headers 等。
- 增强前端环境管理页，展示健康状态、排序、健康检查按钮。

### 11.3 后端变更

#### 11.3.1 修改文件

| 文件 | 修改内容 |
|------|----------|
| `apps/api_testing/models.py` | 扩展 `Environment` 模型：新增 `health_check_url`、`is_healthy`、`last_health_check`、`sort_order` |
| `apps/api_testing/serializers.py` | 扩展 `EnvironmentSerializer`，包含新增字段 |
| `apps/api_testing/views.py` | `EnvironmentViewSet` 新增 `health_check` action |
| `apps/api_testing/execution_engine.py` | 执行时传入 `environment_id`，构建变量上下文；如 URL 为相对路径，可自动拼接 `env.base_url` |

#### 11.3.2 扩展 Environment 模型

```python
# apps/api_testing/models.py
class Environment(models.Model):
    SCOPE_CHOICES = [('GLOBAL', '全局环境变量'), ('LOCAL', '局部环境变量')]
    name = models.CharField(max_length=200)
    scope = models.CharField(max_length=10, choices=SCOPE_CHOICES)
    variables = models.JSONField(default=dict, verbose_name='环境变量')
    is_active = models.BooleanField(default=False)
    # 新增字段
    health_check_url = models.URLField(blank=True, verbose_name='健康检查 URL')
    is_healthy = models.BooleanField(null=True, blank=True, default=None, verbose_name='是否健康')
    last_health_check = models.DateTimeField(null=True, blank=True, verbose_name='最后检查时间')
    sort_order = models.IntegerField(default=0, verbose_name='排序')
    project = models.ForeignKey(ApiProject, on_delete=models.CASCADE, null=True, blank=True,
                                related_name='environments')
    created_by = models.ForeignKey(User, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'api_testing_environments'
        ordering = ['sort_order', 'id']
```

#### 11.3.3 健康检查实现

```python
# apps/api_testing/views.py
from rest_framework.decorators import action
from django.utils import timezone
import requests

class EnvironmentViewSet(viewsets.ModelViewSet):
    @action(detail=True, methods=['post'])
    def health_check(self, request, pk=None):
        env = self.get_object()
        url = env.health_check_url or env.variables.get('base_url', '')
        if not url:
            return Response({'healthy': False, 'error': '未配置健康检查 URL 或 base_url'}, status=400)
        try:
            # verify 建议从 settings/environment 读取，默认 False 以兼容自签名证书；生产环境可配置为 True
            resp = requests.get(url, timeout=10, verify=False)
            healthy = resp.status_code < 500
            env.is_healthy = healthy
            env.last_health_check = timezone.now()
            env.save(update_fields=['is_healthy', 'last_health_check'])
            return Response({
                'healthy': healthy,
                'status_code': resp.status_code,
                'last_health_check': env.last_health_check
            })
        except Exception as e:
            env.is_healthy = False
            env.last_health_check = timezone.now()
            env.save(update_fields=['is_healthy', 'last_health_check'])
            return Response({
                'healthy': False,
                'error': str(e),
                'last_health_check': env.last_health_check
            })
```

#### 11.3.4 API 设计

- `GET/POST /api-testing/environments/`
- `GET/PUT/PATCH/DELETE /api-testing/environments/{id}/`
- `POST /api-testing/environments/{id}/health-check/`

### 11.4 前端变更

| 文件 | 修改内容 |
|------|----------|
| `frontend/src/views/api-testing/EnvironmentManagement.vue` | 环境列表增加健康状态标签、排序字段、健康检查按钮 |
| `frontend/src/views/api-testing/components/EnvironmentTable.vue` | 同步展示状态与排序 |
| `frontend/src/views/api-testing/InterfaceManagement.vue` | 接口编辑/执行时选择环境（若已存在则确认） |
| `frontend/src/views/api-testing/TestExecution.vue` | 执行测试时选择环境（若已存在则确认） |

### 11.5 测试计划

- 单元测试：
  - 测试环境变量上下文构建（`ExecutionContext.from_environment` 读取 `variables`）。
  - 测试健康检查成功/失败/超时/无 URL 场景。
  - 测试排序字段生效。
- 集成测试：
  - 同一接口在不同环境下执行，验证 `variables.base_url` 和 `variables.headers` 被正确替换。

---

## 12. 数据迁移计划

本阶段涉及 5 个数据迁移（按重新定义后）：

| 迁移 | 应用 | 说明 |
|------|------|------|
| M1 | `ui_automation` | `TestCaseStep.assert_type` 新增 `urlContains`、`urlEquals` choices |
| M2 | `app_automation` | 新增 `AppExecutionLog` 模型 |
| M3 | `api_testing` | `Environment` 新增 `health_check_url`、`is_healthy`、`last_health_check`、`sort_order` |
| M4 | `api_testing` | `ApiRequest` 新增 `response_schema` JSONField |
| M5 | `api_testing` | `Environment` 变量结构兼容 `type` 字段（仅新增可选字段，无需迁移脚本，代码兼容旧数据） |

> 不再新建 `apps/variables` 迁移。

迁移命令：
```bash
python manage.py makemigrations ui_automation app_automation api_testing
python manage.py migrate
```

---

## 13. 前端公共组件新增

本阶段新增/复用以下前端组件：

| 组件 | 路径 | 用途 |
|------|------|------|
| `ImportDialog` | `frontend/src/components/api-testing/ImportDialog.vue` | API 导入通用弹窗 |
| `TestCaseImportDialog` | `frontend/src/components/testcases/TestCaseImportDialog.vue` | 用例导入弹窗 |
| `ExecutionLogDialog` | `frontend/src/views/app-automation/executions/ExecutionLogDialog.vue` | APP 日志查看弹窗 |
| `EnvironmentManagement` | `frontend/src/views/api-testing/EnvironmentManagement.vue` | 环境管理页（已存在，增强变量类型/健康检查/状态） |
| `SchemaEditor` | `frontend/src/components/api-testing/SchemaEditor.vue` 或复用 Monaco JSON 模式 | JSON Schema 编辑器 |

> 不再新建 `frontend/src/views/variables/VariableManagement.vue`；变量管理功能复用现有 `EnvironmentManagement.vue`。`EnvironmentManagement` 组件已存在，只需增强。

---

## 14. 测试与验收标准

### 14.1 单元测试

新增测试文件：

| 测试文件 | 覆盖内容 |
|----------|----------|
| `apps/api_testing/tests/test_postman_importer.py` | Postman v2.0/v2.1 解析 |
| `apps/api_testing/tests/test_har_importer.py` | HAR 解析 |
| `apps/ui_automation/tests/test_url_assertion.py` | URL 断言执行逻辑 |
| `apps/ui_automation/tests/test_allure_report.py` | Allure 最小 result JSON 格式验证 |
| `apps/testcases/tests/test_excel_importer.py` | Excel/CSV 解析与字段映射 |
| `apps/app_automation/tests/test_execution_log.py` | 日志写入与查询 |
| `apps/core/tests/test_notification_service.py` | Webhook 签名与发送 |
| `apps/api_testing/tests/test_variable_crypto.py` | Environment 变量加密/解密与脱敏 |
| `apps/api_testing/tests/test_schema_validator.py` | JSON Schema 断言 |
| `apps/api_testing/tests/test_environment.py` | 环境健康检查与变量替换 |

> 不再新建 `apps/variables/tests/`。

### 14.2 集成测试

| 场景 | 验收标准 |
|------|----------|
| Postman 导入 | 上传 Postman Collection 后，接口列表正确显示，变量占位符保留 |
| HAR 导入 | 上传 HAR 后，过滤域名选项生效，请求体正确解析 |
| URL 断言 | UI 用例新增 URL 断言步骤，执行失败/成功结果正确 |
| UI Allure 报告 | 执行 UI 套件后，可打开 Allure HTML 报告，包含用例状态、步骤、失败截图（MVP 标准） |
| 用例导入 | 上传 Excel 后，预览正确，确认导入后 TestCase 数量增加 |
| APP 日志 | 执行 APP 用例后，日志弹窗展示每步骤 INFO/ERROR 日志 |
| Webhook 通知 | 测试套件执行完成后，企微/钉钉/飞书机器人收到通知消息 |
| 环境变量加密 | `secret` 类型环境变量在接口执行时自动解密，列表接口返回脱敏值 |
| Schema 校验 | 响应不符合 schema 时断言失败，并返回具体路径 |
| 环境健康检查 | 切换环境后健康检查状态正确，执行时使用 `variables` 中的 `base_url` 和 `headers` |

### 14.3 回归测试

- 原有 Swagger 导入功能不受影响。
- 原有 UI 断言类型（textContains/textEquals/isVisible/exists/hasAttribute）继续可用。
- 原有邮件通知功能不受影响。
- 原有各模块 Webhook 签名行为保持一致。
- 原有接口执行逻辑在不传变量/环境时行为不变。

---

## 15. 风险与应对

| 风险 | 影响 | 应对措施 |
|------|------|----------|
| Postman tests 脚本解析不完整 | 断言导入可能漏解析 | 明确支持常见模式（`pm.expect().to.eql()`、`pm.response.to.have.status()`），复杂脚本跳过并记录 warning |
| UI Allure 手动生成 JSON 格式不兼容 | 报告无法展示 | 参考 Allure 官方 result JSON schema，先用最小 JSON 验证 Allure CLI 可渲染；MVP 优先保证状态/步骤/截图 |
| Excel 字段映射不灵活 | 用户模板多样导致导入失败 | 提供导入预览和字段映射配置，给出标准模板下载 |
| APP 日志高频写入影响性能 | 大量步骤导致数据库写入慢 | 使用批量写入或异步写入（Celery），前端采用分页加载 |
| Webhook 签名算法版本差异 | 不同机器人版本签名不同 | 支持常见版本，文档中说明支持的机器人类型 |
| T7 与现有变量系统冲突 | 重复造轮子 | 不再新建 `apps/variables`，只在现有 `Environment` 中增加加密/类型能力 |
| T9 字段冗余 | 与 `Environment.variables` 语义重叠 | 不新增 `base_url`/`headers` 字段，复用 `variables` 存储环境配置 |
| 密钥加密密钥轮换 | 旧数据无法解密 | 记录加密版本号，轮换时支持双读 |
| Schema 校验增加执行耗时 | 大响应体校验慢 | 支持关闭 schema 校验，或设置最大校验深度 |
| 环境模型字段扩展影响旧数据 | 已有 Environment 记录字段缺失 | 新增字段均设置默认值，迁移时填充 |
| 9 任务排期过紧 | 质量失控 | 整体周期延长至 5-6 周，或拆分为 P0a/P0b 两个阶段；T3 可移出 P0 |

---

## 16. 下一步行动

1. **确认本阶段范围**：
   - 是否保留 T3（UI Allure 报告）在 P0 中？若资源紧张，建议移出 P0 作为 P1 首项。
   - 是否采用 5-6 周连续推进，还是拆分为 P0a/P0b？
2. **创建 feature 分支**：建议每个任务一个独立分支，方便并行开发和代码审查。
3. **分配开发顺序**：建议按 **T2 → T5 → T7 → T9 → T8 → T4 → T1 → T6 → T3** 的顺序逐个落地。
4. **T7 前置确认**：实施前先确认 `Environment.variables` 当前使用方式（是否所有地方都是简单 key-value 字符串），确保加密逻辑兼容。
5. **逐个输出详细设计**：对每个任务进一步细化到函数级别和 API 字段级别。
6. **开始编码**：完成一个任务后立即自测并合并。

---

*文档结束*
