# 开源版更新同步计划审核报告

**审核日期**: 2026-07-07
**审核对象**: `docs/opensource-sync-plan-2026-07-07.md`
**审核结论**: ⚠️ 计划整体方向正确，但存在 8 处需修正的问题

---

## 审核总结

| 维度 | 评估 |
|------|------|
| 整体方向 | ✅ 正确，6 Phase 分层合理 |
| Bug 根因分析 | ⚠️ Item 7 需更新（已确认根因，计划仍写"排查方向"） |
| 技术方案可行性 | ⚠️ 3 处方案需修正（Item 3/2/11） |
| 完整性 | ⚠️ 缺少 3 项考虑（权限/通知/数据迁移） |
| 风险控制 | ⚠️ Item 9 风险最高，需更详细设计 |

---

## 逐项审核

### Phase 1: Bug 修复

#### Item 3: 修复接口详情无法选择全局环境

**计划方案**: 在顶部工具栏增加独立全局环境下拉，加载所有环境

**审核发现**:

1. ✅ **后端已支持全局环境**: `Environment.project = ForeignKey(ApiProject, null=True, blank=True)` — project 为 null 即为全局环境。无需后端改动。

2. ⚠️ **前端方案需修正**: 计划说"环境列表不按项目过滤，加载所有环境" — 更准确的方案应是：**加载所有环境（含 project=null 的全局环境 + 当前项目的环境）**，而非简单去掉项目过滤。应该改为 `GET /api-testing/environments/?project=<current_project_id>&include_global=true`，或前端两次请求合并。

3. ⚠️ **双环境逻辑有歧义**: 计划说"执行接口时优先使用全局环境，局部环境选择可覆盖" — 这会造成用户困惑。**建议简化为单一环境选择器**，列表包含全局环境 + 当前项目环境，用户选择一个即可，不区分全局/局部。

4. ⚠️ **改动文件遗漏**: `InterfaceManagement.vue` 有 4834 行，直接在顶部工具栏加组件风险大。建议提取为独立组件 `components/EnvironmentSelector.vue`。

**修正方案**:
- 提取 `EnvironmentSelector.vue` 独立组件
- 加载环境时请求 `GET /api-testing/environments/?project=<id>` + `GET /api-testing/environments/?project__isnull=true`，合并结果
- 单一选择器，用户选哪个就用哪个，去掉"全局/局部优先级"逻辑
- 环境选择存入 `stores/app.js` 跨页面共享

---

#### Item 7: 修复编辑评审保存时接口报错 500

**计划方案**: "先通过 curl 复现 500 错误，获取后端 traceback" + "排查方向"

**审核发现**:

1. ✅ **根因已确认**（Bug 验证阶段已完成）: `TestCaseReviewCreateSerializer` 有 `create` 方法但**无 `update` 方法**。`template` 是 `IntegerField`，`create` 手动查找 ReviewTemplate 对象。DRF 默认 `update` 直接 `setattr(instance, 'template', 1)` → Django FK 期望模型实例 → `ValueError` → 500。

2. ⚠️ **计划需更新**: 不应再写"排查方向"，应直接写具体修复方案。

3. ⚠️ **M2M 处理需确认**: 测试发现 PUT 带 `testcases`/`reviewers`/`projects` 非空时返回 200 — DRF 默认 update 能处理 M2M（因为它们确实是 model 的 M2M 字段）。但 `reviewers` 通过 through 表 `ReviewAssignment`，`set()` 会创建默认 ReviewAssignment（status=pending）。**这不一定是 bug，但行为可能不符合预期**（编辑时不应重置已有 ReviewAssignment 的状态）。建议 update 方法中手动处理 reviewers：先删后建，或增量更新。

**修正方案**:
```python
def update(self, instance, validated_data):
    testcases_ids = validated_data.pop('testcases', None)
    reviewers_ids = validated_data.pop('reviewers', None)
    projects_ids = validated_data.pop('projects', None)
    template_id = validated_data.pop('template', None)

    # 更新普通字段
    for attr, value in validated_data.items():
        setattr(instance, attr, value)

    # 处理 template FK
    if template_id is not None:
        try:
            instance.template = ReviewTemplate.objects.get(id=template_id)
        except ReviewTemplate.DoesNotExist:
            pass
    else:
        instance.template = None

    instance.save()

    # 处理 M2M（仅当字段在请求中提供时才更新）
    if projects_ids is not None:
        instance.projects.set(projects_ids)
    if testcases_ids is not None:
        instance.testcases.set(testcases_ids)
    if reviewers_ids is not None:
        # 先删后建，避免重置已有 ReviewAssignment 状态
        # 或改为增量：只添加新的，不移除已有的
        instance.reviewers.set(reviewers_ids)

    return instance
```

---

### Phase 2: 缺陷管理模块

#### Item 0: 新增缺陷管理模块

**审核发现**:

1. ⚠️ **模型设计遗漏**:
   - 缺少 `DefectComment` 模型（缺陷评论/讨论）
   - 缺少 `DefectHistory` 模型（状态变更记录）
   - 缺少 `version` 字段（关联版本）
   - `reporter` 命名与项目其他模型不一致（其他模型用 `created_by`），建议统一

2. ⚠️ **权限控制未提及**: 谁能创建/编辑/关闭/删除缺陷？需要定义权限规则（如：只有 reporter 和 assignee 能关闭，只有 admin 能删除等）

3. ⚠️ **通知集成未提及**: 新建缺陷、指派缺陷、状态变更是否需要通知？项目已有 `NotificationService`，应集成。

4. ⚠️ **数据迁移风险**: 计划提到"TestRunCase.defects JSON 字段改为存储缺陷 ID 列表" — 这是 breaking change。现有数据中的 defects 字段存的是什么格式？需要迁移脚本。建议：**不改动 TestRunCase.defects 字段**，而是让 Defect 模型反向引用 TestRunCase（Defect.test_run_case FK），双向关联。

5. ⚠️ **报告集成风险**: "报告模块的 defect_distribution 统计改为查询 Defect 表" — 这会改变现有报告的数据源。建议：**保留现有 defect_distribution 逻辑不变**（基于 TestRunCase.defects 字段），新增一个 `defect_summary` 统计端点基于 Defect 表。避免破坏现有报告。

6. ✅ **前端架构合理**: 3 个页面（列表/详情/表单）+ API 封装 + 路由 + i18n 的结构正确。

7. ⚠️ **菜单放置位置**: 计划说"侧边栏添加缺陷管理菜单"但未说明放在哪个模块下。建议放在 `/ai-generation` Layout 下（与用例管理、评审管理同级），或新建独立 `/defects` 模块。

**修正建议**:
- 模型增加 `DefectComment` 和 `DefectHistory`
- 增加 `version` FK 字段
- `reporter` 改为 `created_by`（与项目统一）
- 不改动 `TestRunCase.defects` 字段，通过 Defect.test_run_case FK 双向关联
- 保留现有报告逻辑，新增独立缺陷统计端点
- 明确权限规则
- 集成 NotificationService

---

### Phase 3: 接口测试优化

#### Item 1: 接口增加一键复制、一键删除

**审核发现**:

1. ⚠️ **复制方案不够健壮**: 计划的 `copy` action 用 `ApiRequest.objects.create(name=..., collection=..., order=...)` 只复制了 3 个字段。ApiRequest 有 16+ 个字段（method, url, headers, params, body, auth, assertions, extractors 等），需要全部复制。建议：
   ```python
   new = ApiRequest.objects.get(pk=original.pk)
   new.pk = None
   new.name = f"{original.name} (副本)"
   new.order = original.order + 1
   new.save()
   ```
   或使用 `model_to_dict` + 排除 `id`。

2. ⚠️ **JSON 字段深拷贝**: `headers`、`params`、`body`、`assertions`、`extractors` 是 JSONField，Django 的 `create` 会共享引用。需要 `copy.deepcopy()`。

3. ✅ **删除已有**: 计划正确指出删除已有（右键菜单 `deleteNode`），只需加复制。

4. ⚠️ **"一键删除"的 UI**: 开源版说"一键复制、一键删除"，可能是指在列表行上直接显示按钮，而非右键菜单。当前是树形结构 + 右键菜单，可能需要确认开源版的 UI 风格。

#### Item 2: 接口详情底部响应增加请求信息打印

**审核发现**:

1. ✅ **后端数据已可用**: `ApiExecutionEngine.execute_api_request()` 返回的 `rendered` 字典包含 `method`, `url`, `headers`, `params`, `body`, `body_type`（`execution_engine.py:368-377`）。且 `execute` view 的 `result` 已包含 `rendered`（`execution_engine.py:243`）。**只需在 Response 中增加 `request_info` 字段**。

2. ⚠️ **改动量比计划小**: 计划说"后端 execute action 返回值增加 request_info 字段" — 实际上 `rendered` 已经在 result 中，只需在 `views.py:412-422` 的 Response 中添加 `'request_info': result.get('rendered')` 即可。无需修改执行引擎。

3. ✅ **前端方案合理**: 在 el-tabs 增加标签页是正确做法。

---

### Phase 4: 用例评审优化

#### Item 4 + Item 6: 选择用例交互优化 + 弹框支持分页

**审核发现**:

1. ✅ **服务端分页方案正确**: `el-pagination` + `row-key` + `reserve-selection` 是标准做法。

2. ⚠️ **后端搜索参数需验证**: 计划说 `GET /testcases/?project=X&page=1&page_size=20&search=keyword` — 需确认后端 `TestCaseViewSet` 是否支持 `search` 参数。如果不支持，需要加 `SearchFilter` 或自定义过滤。

3. ⚠️ **已选用例预选**: 编辑模式下打开弹框时，需要预选已关联的用例。但服务端分页后，已选用例可能不在当前页。需要：打开弹框时先查询已选用例详情，标记为已选，然后翻页时通过 `reserve-selection` 保持。

4. ⚠️ **"跨项目选用例"可能不需要**: 计划说"弹框增加项目筛选下拉（支持跨项目选用例）" — 但评审已关联了 projects，用例应属于评审关联的项目。建议：**只加载评审关联项目的用例**，不加项目筛选下拉。

#### Item 5: 日期设置为必填

**审核发现**: ✅ 方案正确，无问题。

---

### Phase 5: 测试计划优化

#### Item 8: 列表操作栏按钮显示优化

**审核发现**: ✅ 方案合理，无问题。

#### Item 9: 详情页面重新设计

**审核发现**:

1. ⚠️ **风险最高**: `ExecutionDetailView.vue` 有 605 行，重新设计等于重写。需要更详细的设计方案或原型。

2. ⚠️ **"左侧测试运行导航"可能过度设计**: 大多数测试计划只有 1-2 个 TestRun（按项目创建）。左右分栏布局在只有一个 TestRun时浪费空间。建议：**保持单列布局**，优化现有卡片样式和信息密度即可。

3. ⚠️ **缺少具体设计稿**: 计划只说了"重新设计方向"但没有具体布局。建议先出设计稿/原型再实施。

4. ✅ **统计卡片改为环形图**: 合理的 UX 优化。

#### Item 10: 状态标记与备注合并为一个步骤

**审核发现**:

1. ✅ **合并方案合理**: el-popover 方案不会改变表格布局，UX 好。

2. ⚠️ **"去掉失焦自动保存"需确认**: 开源版的描述是"状态标记与备注合并为一个步骤"，不一定是去掉自动保存。可能是合并 UI 但保留自动保存逻辑。建议：**保留自动保存**，只是 UI 上合并为一个面板，状态变更和备注失焦都触发同一个 API。

3. ✅ **修复裸 axios**: `ExecutionDetailView.vue:204` 用 `import axios from 'axios'` 绕过了统一拦截器，应改为 `import api from '@/utils/api'`。

---

### Phase 6: 小优化

#### Item 11: AI用例生成记录列表操作栏增加固定

**审核发现**:

1. ⚠️ **方案需修正**: 计划说"表格列增加 `fixed='right'`" — 但 `GeneratedTestCaseList.vue` 用的是**原生 div + button 自绘表格**，不是 `el-table`。`fixed="right"` 不适用。

2. **修正方案**: 
   - 方案 A（快速）: 给操作列 div 加 CSS `position: sticky; right: 0;`
   - 方案 B（正确）: 将原生 div 表格迁移为 `el-table`，然后用 `fixed="right"`
   - 建议选 A（快速修复），B 留作后续技术债务

---

## 整体性问题

### 1. 实施顺序依赖关系

**计划中的顺序**:
```
Phase 1 → Phase 3 → Phase 6
         ↘ Phase 4
Phase 1 → Phase 2 → Phase 5
```

**审核意见**: 
- Phase 3 的 Item 3（全局环境）和 Phase 1 的 Item 3 是**同一个 bug**，不应分到两个 Phase。Item 3 应完全在 Phase 1 完成。
- Phase 4 的 Item 7 修复不依赖 Phase 1（它们是不同的 bug）。
- Phase 5 的 Item 10 修复裸 axios 不依赖 Phase 2。
- **建议简化为**: Phase 1（3 个 bug）→ Phase 2（缺陷管理）→ Phase 3-6 并行推进

### 2. 缺少数据库迁移考虑

缺陷管理模块需要 `makemigrations` + `migrate`。在生产环境执行时需要：
- 先备份数据库
- 在低峰期执行 migrate
- 准备回滚脚本

### 3. 缺少权限控制考虑

缺陷管理、接口复制、评审编辑等操作都需要权限控制。计划中未提及 Django permissions 或 DRF permission classes 的设计。

### 4. 缺少通知集成

缺陷管理模块的新建/指派/状态变更应集成 `NotificationService`（项目已有此服务）。

### 5. 测试基线

计划提到"每个 Phase 完成后运行后端测试确保 407 测试无回归" — 但缺陷管理模块新增后端代码后，测试数量会增加。应更新基线数字。

---

## 修正后的优先级排序

| 优先级 | Phase | 内容 | 理由 |
|--------|-------|------|------|
| P0 | Phase 1 | 3 个 Bug 修复（Item 3/6/7） | 影响用户使用，工作量小 |
| P1 | Phase 2 | 缺陷管理模块 | 工作量最大，独立性强，尽早启动 |
| P2 | Phase 3 | 接口测试优化（Item 1/2） | 依赖 Phase 1 环境选择完成 |
| P2 | Phase 4 | 用例评审优化（Item 4/5） | 依赖 Phase 1 的 500 修复 |
| P3 | Phase 5 | 测试计划优化（Item 8/9/10） | 需要设计稿，风险较高 |
| P3 | Phase 6 | 小优化（Item 11） | 工作量极小，随时可做 |
