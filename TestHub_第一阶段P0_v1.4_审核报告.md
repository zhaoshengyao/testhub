# TestHub 第一阶段 P0 方案 v1.4 审核报告

> 审核日期：2026-06-26
> 审核对象：`TestHub_第一阶段P0_详细实施方案.md` v1.4
> 审核方式：逐任务与代码基线交叉核对

---

## 审核结论

v1.4 已修复 v1.3 中发现的全部硬伤（T2 断言分支、T7 变量结构冲突、T1 统计字段、T5 视图路径、T9 SSL 说明）。本次代码级核对发现 **1 处需要修正的实现路径错误** 和 **2 处可优化的描述/示例**。修正后方案可进入实施阶段。

---

## 1. 已修复的问题确认

### T2 URL 断言位置 ✅

- v1.4 已明确要求 URL 断言放在 `execute_step_playwright` / `execute_step_selenium` 的 `else` 分支。
- 已提示 Playwright 用 `self.current_page.url`，Selenium 用 `driver.current_url`。

### T7 `{value, type}` 变量结构与 `ExecutionContext` 冲突 ✅

- v1.4 已在 `9.3.5 执行引擎兼容` 中给出 `_normalize_value` 修改示例。
- 方案说明 `ExecutionContext.from_environment(environment)` 会读取 `environment.variables` 并调用 `_normalize_mapping`，因此 secret 变量会在执行时自动解密。

### T1 响应统计 `updated` 字段 ✅

- v1.4 已将示例响应中的 `updated` 改为 0，`skipped` 改为 3。
- 已补充说明 `import_mode` 仅支持 `add` / `skip_existing`，`updated` 始终为 0。

### T5 APP 视图路径 ✅

- v1.4 已将 `apps/app_automation/views.py` 修正为 `apps/app_automation/views/execution_views.py`。

### T9 `verify=False` 说明 ✅

- v1.4 已补充说明 `verify` 建议从 settings/environment 读取，默认 `False` 兼容自签名证书。

---

## 2. 本次新发现的问题

### 问题 1（需修正）：T6 APP 通知入口路径错误

**影响：** 方案仍写修改 `apps/app_automation/views.py`，但 APP 自动化模块没有该文件，通知逻辑实际在 `apps/app_automation/tasks.py` 中。

**现状代码：**
- APP 自动化视图是 `apps/app_automation/views/` 包结构。
- 通知逻辑位于 `apps/app_automation/tasks.py:57` 的 `_send_app_webhook_notification` 和 `tasks.py:137` 的邮件发送逻辑。

**修正（已写入 v1.4）：**
- 将 T6 修改文件表格中的 `apps/app_automation/views.py` 改为 `apps/app_automation/tasks.py`。

---

### 问题 2（建议优化）：T6 UI 通知入口描述不准确

**影响：** 方案写“`apps/ui_automation/views.py` 中 `run_suite` 执行完成后调用 `NotificationService`”，但当前 `run_suite` 并无通知逻辑，UI 通知只在定时任务 `ScheduledTaskViewSet._send_task_notification` 中。

**现状代码：**
- `run_suite`（手动执行套件）没有发送通知。
- 定时任务执行完成后会调用 `_send_task_notification` 发送 Webhook/邮件通知。

**修正（已写入 v1.4）：**
- 明确说明 `run_suite` 执行完成后调用 `NotificationService` 是**新增**通知能力。
- 同时保留/复用定时任务中现有的 `_send_task_notification` 通知逻辑。

---

### 问题 3（建议优化）：T3 Allure 示例代码仍使用 `import allure`

**影响：** 虽然 v1.4 文字已说明不能直接用 `allure-pytest`，但紧随其后的代码示例仍使用了 `import allure` 和 `allure.dynamic.feature`，容易误导开发者。

**现状：**
- UI 执行器是自定义 `TestExecutor`，非 pytest 上下文，`allure-pytest` 的 `allure` 模块无法直接使用。

**修正（已写入 v1.4）：**
- 将示例代码改为纯 Python dict + JSON 写入的手动生成 Allure result JSON 方式。
- 强调必须手动生成 JSON，不要直接集成 `allure-pytest`。

---

## 3. 非阻塞性观察

| 观察项 | 说明 | 处理建议 |
|--------|------|----------|
| `hasAttribute` 断言未实现 | `TestCaseStep.ASSERT_TYPE_CHOICES` 包含 `hasAttribute`，但 `test_executor.py` 的 Playwright/Selenium 分支均未处理该类型 | 不属于 P0 范围，可作为后续 bug 修复 |
| T8 Schema 提取仅写 `responses[200].schema` | OpenAPI 3.0 结构为 `responses[200].content[*].schema`，且成功状态码可能是 201/202/204 | 实施时兼容多版本 OpenAPI 和多成功状态码 |
| T9 `health_check_url` 为空字符串 | `models.URLField(blank=True)` 默认存空字符串，代码中 `if not url` 可正确处理 | 无需修改 |
| T7 加密密钥派生 | `Fernet(base64.urlsafe_b64encode(sha256(settings.SECRET_KEY).digest()))` 可生成 32 字节密钥 | 正确，但轮换密钥会导致旧数据无法解密，需记录加密版本 |

---

## 4. 修正后状态

已同步更新 `TestHub_第一阶段P0_详细实施方案.md` 为 **v1.4 修正版**。

本次变更摘要：
- T6：APP 通知入口从 `views.py` 修正为 `tasks.py`；UI `run_suite` 通知说明补充为“新增能力”。
- T3：Allure 示例代码从 `allure-pytest` 风格改为手动生成 JSON 风格。

---

## 5. 下一步建议

1. **确认 v1.4 修正版无其他问题** 后即可进入实施。
2. **首个落地任务仍推荐 T2（UI URL 断言）**：改动最小、可快速验证、风险最低。
3. **T3 前置检查**：实施前先验证 Allure CLI 在当前环境可渲染手动生成的 result JSON。
4. **T6 前置确认**：梳理 API/UI/APP 各自的通知设置模型差异（API 有 `TaskNotificationSetting`，UI/APP 使用 task 自身字段），避免统一服务时字段映射错误。
