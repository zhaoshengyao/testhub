# 开源版更新同步实施计划（v2 — 审核修订版）

**日期**: 2026-07-07
**修订**: 2026-07-07（根据审核报告修正 8 处问题）
**目标**: 将开源版 12 项更新同步到当前定制版本
**前提**: 代码已大幅定制，无法直接合并，需逐项手工实现

---

## 更新项总览

| 编号 | 模块 | 更新内容 | 工作量 | 优先级 |
|------|------|----------|--------|--------|
| 0 | 缺陷管理 | 新增缺陷管理模块（从零搭建） | 🔴 大 | P1 |
| 1 | 接口测试 | 接口增加一键复制、一键删除 | 🟡 中 | P2 |
| 2 | 接口测试 | 接口详情底部响应增加请求信息打印 | 🟢 极小 | P2 |
| 3 | 接口测试 | 修复接口详情无法选择全局环境 | 🟠 小 | P0 |
| 4 | 用例评审 | 新建/编辑评审选择用例交互优化 | 🟡 中 | P2 |
| 5 | 用例评审 | 新建评审未选择日期设置为必填 | 🟢 极小 | P3 |
| 6 | 用例评审 | 修复选择用例弹框不支持分页 | 🟡 中 | P0 |
| 7 | 用例评审 | 修复编辑评审保存时接口报错500 | 🟠 小 | P0 |
| 8 | 测试计划 | 列表操作栏按钮显示优化 | 🟢 极小 | P3 |
| 9 | 测试计划 | 详情页面重新设计 | 🔴 大 | P2 |
| 10 | 测试计划 | 状态标记与备注合并为一个步骤 | 🟡 中 | P2 |
| 11 | AI用例生成 | 记录列表操作栏增加固定 | 🟢 极小 | P3 |

---

## Phase 1: Bug 修复（3 个，优先级最高）

### Item 3: 修复接口详情无法选择全局环境

**问题确认**: ✅ Bug 存在
**根因**: `InterfaceManagement.vue:1332` 的 `loadEnvironments(projectId)` 按 `project` 参数过滤，仅加载当前项目环境，未加载 `project=null` 的全局环境
**后端状态**: ✅ 已支持 — `Environment.project = ForeignKey(ApiProject, null=True, blank=True)`，project 为 null 即为全局环境

**方案**（简化为单一选择器，去掉全局/局部优先级逻辑）:

1. 提取独立组件 `frontend/src/components/EnvironmentSelector.vue`
2. 加载环境时合并两个请求：
   ```javascript
   const [projResp, globalResp] = await Promise.all([
     api.get('/api-testing/environments/', { params: { project: projectId } }),
     api.get('/api-testing/environments/', { params: { project__isnull: true } })
   ])
   environments.value = [
     ...(globalResp.data.results || globalResp.data || []).map(e => ({ ...e, _global: true })),
     ...(projResp.data.results || projResp.data || [])
   ]
   ```
3. 全局环境显示标签标记（如"🌐"前缀），用户选择一个即可
4. 选中环境 ID 存入 `stores/app.js` 的 `globalEnvironmentId`，跨页面共享
5. `InterfaceManagement.vue` 用 `<EnvironmentSelector>` 替换内嵌的 `el-select`

**改动文件**:
- `frontend/src/components/EnvironmentSelector.vue` — 新建独立组件
- `frontend/src/views/api-testing/InterfaceManagement.vue` — 替换环境选择器
- `frontend/src/stores/app.js` — 添加 `globalEnvironmentId` 状态

---

### Item 6: 修复选择用例弹框不支持分页

**问题确认**: ✅ Bug 存在
**根因**: `ReviewForm.vue:147-162` el-table `:data="filteredTestcases"` 一次性渲染所有用例，无 `el-pagination`

**方案**（服务端分页 + 跨页选中保留）:

1. 弹框表格改为服务端分页：
   - 添加 `el-pagination`，`@current-change` 和 `@size-change` 触发后端请求
   - 搜索时 debounce 300ms 后调用 `GET /testcases/?project=X&page=1&page_size=20&search=keyword`
2. el-table 添加 `row-key="id"` + selection 列添加 `:reserve-selection="true"`，保留跨页选中
3. 编辑模式打开弹框时：先查询已选用例 ID 列表，标记为预选状态
4. 已选用例区域增加"移除"和"清空"操作

**改动文件**:
- `frontend/src/views/reviews/ReviewForm.vue:133-168` — 重构弹框
- 后端 `apps/testcases/views.py` — 确认 `search` 参数支持（如无则添加 `SearchFilter`）

---

### Item 7: 修复编辑评审保存时接口报错 500

**问题确认**: ✅ 已通过 API 调用复现
**根因**: `TestCaseReviewCreateSerializer`（`apps/reviews/serializers.py:83`）有 `create` 方法但**无 `update` 方法**。`template` 定义为 `IntegerField`，`create` 手动查找 ReviewTemplate 对象。DRF 默认 `update` 直接 `setattr(instance, 'template', 1)` → Django FK 期望模型实例 → `ValueError` → 500
**触发条件**: PUT 请求带 `template` 非空（整数 ID）
**不影响**: template=null 时正常（200），PATCH 部分更新正常（200）

**方案**（为序列化器添加 `update` 方法）:

```python
def update(self, instance, validated_data):
    testcases_ids = validated_data.pop('testcases', None)
    reviewers_ids = validated_data.pop('reviewers', None)
    projects_ids = validated_data.pop('projects', None)
    template_id = validated_data.pop('template', None)

    # 更新普通字段
    for attr, value in validated_data.items():
        setattr(instance, attr, value)

    # 处理 template FK — 手动查找对象，不能用整数直接 set
    if template_id is not None:
        try:
            from .models import ReviewTemplate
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
        # reviewers 通过 ReviewAssignment through 表
        # set() 会创建默认 ReviewAssignment（status=pending）
        # 编辑时增量更新：只添加新的 reviewer，不移除已有的
        existing_reviewer_ids = set(instance.reviewers.values_list('id', flat=True))
        new_reviewer_ids = set(reviewers_ids) - existing_reviewer_ids
        removed_reviewer_ids = existing_reviewer_ids - set(reviewers_ids)
        for rid in new_reviewer_ids:
            try:
                from apps.users.models import User
                reviewer = User.objects.get(id=rid)
                ReviewAssignment.objects.create(review=instance, reviewer=reviewer)
            except User.DoesNotExist:
                continue
        # 移除被取消的 reviewer
        if removed_reviewer_ids:
            ReviewAssignment.objects.filter(review=instance, reviewer_id__in=removed_reviewer_ids).delete()

    return instance
```

**改动文件**:
- `apps/reviews/serializers.py` — 添加 `update` 方法
- `apps/reviews/tests/` — 添加编辑保存测试用例

---

## Phase 2: 缺陷管理模块（新增，工作量最大）

### Item 0: 新增缺陷管理模块

**后端架构** (`apps/defects/`):
```
apps/defects/
├── __init__.py
├── apps.py                    # DefectsConfig
├── models.py                  # Defect + DefectComment + DefectHistory
├── serializers.py             # DefectSerializer + DefectCreateSerializer
├── views.py                   # DefectViewSet + DefectCommentViewSet
├── urls.py                    # 路由注册
├── permissions.py             # 自定义权限（reporter/assignee/admin）
├── admin.py                   # Django Admin 注册
└── migrations/
    └── 0001_initial.py
```

**Defect 模型设计**:
```python
class Defect(models.Model):
    STATUS_CHOICES = [
        ('open', '新建'),
        ('in_progress', '处理中'),
        ('resolved', '已解决'),
        ('closed', '已关闭'),
        ('reopened', '重新打开'),
    ]
    SEVERITY_CHOICES = [
        ('critical', '致命'),
        ('major', '严重'),
        ('minor', '一般'),
        ('trivial', '建议'),
    ]
    PRIORITY_CHOICES = [
        ('urgent', '紧急'),
        ('high', '高'),
        ('medium', '中'),
        ('low', '低'),
    ]

    # 基础信息
    title = models.CharField(max_length=200, verbose_name='缺陷标题')
    description = models.TextField(verbose_name='缺陷描述')

    # 关联
    project = models.ForeignKey('projects.Project', on_delete=models.CASCADE, verbose_name='所属项目')
    testcase = models.ForeignKey('testcases.TestCase', null=True, blank=True, on_delete=models.SET_NULL, verbose_name='关联用例')
    test_run_case = models.ForeignKey('executions.TestRunCase', null=True, blank=True, on_delete=models.SET_NULL, verbose_name='关联执行记录')
    version = models.ForeignKey('versions.Version', null=True, blank=True, on_delete=models.SET_NULL, verbose_name='发现版本')

    # 分类
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, default='minor', verbose_name='严重等级')
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='medium', verbose_name='优先级')

    # 状态流转
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open', verbose_name='状态')

    # 人员
    created_by = models.ForeignKey(User, related_name='created_defects', on_delete=models.SET_NULL, null=True, verbose_name='报告人')
    assignee = models.ForeignKey(User, related_name='assigned_defects', on_delete=models.SET_NULL, null=True, blank=True, verbose_name='处理人')

    # 复现信息
    environment = models.TextField(blank=True, verbose_name='复现环境')
    steps_to_reproduce = models.TextField(blank=True, verbose_name='复现步骤')
    expected_result = models.TextField(blank=True, verbose_name='预期结果')
    actual_result = models.TextField(blank=True, verbose_name='实际结果')

    # 时间
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)


class DefectComment(models.Model):
    """缺陷评论/讨论"""
    defect = models.ForeignKey(Defect, related_name='comments', on_delete=models.CASCADE)
    author = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    content = models.TextField(verbose_name='评论内容')
    created_at = models.DateTimeField(auto_now_add=True)


class DefectHistory(models.Model):
    """缺陷状态变更记录"""
    defect = models.ForeignKey(Defect, related_name='history', on_delete=models.CASCADE)
    field = models.CharField(max_length=50, verbose_name='变更字段')
    old_value = models.TextField(blank=True, verbose_name='旧值')
    new_value = models.TextField(blank=True, verbose_name='新值')
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    changed_at = models.DateTimeField(auto_now_add=True)
```

**权限设计** (`permissions.py`):
- 创建缺陷：任何认证用户
- 编辑缺陷：报告人、处理人、管理员
- 关闭缺陷：报告人、管理员
- 删除缺陷：仅管理员
- 指派缺陷：管理员

**DefectViewSet 自定义 action**:
- `assign` — 指派缺陷（POST，仅管理员）
- `change_status` — 状态流转（POST，记录 DefectHistory，发送通知）
- `my_defects` — 我报告的缺陷（GET）
- `assigned_to_me` — 指派给我的缺陷（GET）
- `statistics` — 缺陷统计（按状态/严重等级/优先级分布）
- `batch_delete` — 批量删除（POST，仅管理员）

**通知集成**:
- 新建缺陷 → 通知项目负责人
- 指派缺陷 → 通知处理人
- 状态变更 → 通知报告人和处理人
- 使用现有 `apps/core/notification_service.py` 的 `NotificationService`

**前端架构**:
```
frontend/src/
├── api/defects.js                    # API 封装
├── views/defects/
│   ├── DefectList.vue                # 缺陷列表（表格 + 筛选 + 批量操作）
│   ├── DefectDetail.vue              # 缺陷详情（基本信息 + 状态流转 + 评论 + 历史）
│   └── DefectForm.vue                # 新建/编辑缺陷表单
├── router/index.js                   # 添加 /defects 路由组
└── layout/index.vue                  # 侧边栏添加"缺陷管理"菜单
```

**路由配置**（放在 /ai-generation Layout 下，与用例管理、评审管理同级）:
```javascript
{
  path: '/defects',
  component: Layout,
  meta: { requiresAuth: true },
  children: [
    { path: '', redirect: 'list' },
    { path: 'list', name: 'DefectList', component: () => import('@/views/defects/DefectList.vue') },
    { path: 'create', name: 'CreateDefect', component: () => import('@/views/defects/DefectForm.vue') },
    { path: ':id', name: 'DefectDetail', component: () => import('@/views/defects/DefectDetail.vue') },
    { path: ':id/edit', name: 'EditDefect', component: () => import('@/views/defects/DefectForm.vue') }
  ]
}
```

**i18n**: 新建 `locales/lang/zh-cn/defects.js` 和 `locales/lang/en/defects.js`

**与现有代码集成**（不破坏现有功能）:
- ✅ **不改动** `TestRunCase.defects` JSON 字段 — 保持现有数据格式和报告逻辑不变
- ✅ 通过 `Defect.test_run_case` FK 实现双向关联（Defect → 执行记录）
- ✅ **保留**报告模块现有 `defect_distribution` 逻辑不变（基于 TestRunCase.defects 字段）
- ✅ 新增独立的 `defect_statistics` 端点（基于 Defect 表），供缺陷管理模块使用
- ✅ 测试计划详情页用例行增加"创建缺陷"快捷入口（跳转到 DefectForm 并预填 test_run_case）

**数据库迁移**:
- `python manage.py makemigrations defects`
- `python manage.py migrate`
- 生产环境需先备份数据库，低峰期执行

---

## Phase 3: 接口测试优化

### Item 1: 接口增加一键复制、一键删除

**现状**: 删除已有（右键菜单 `deleteNode`），复制完全缺失

**后端**（用对象克隆方式，确保所有字段完整复制）:
```python
@action(detail=True, methods=['post'])
def copy(self, request, *args, **kwargs):
    import copy as copy_module
    original = self.get_object()
    # 克隆对象（排除 id）
    new = copy_module.copy(original)
    new.pk = None
    new.name = f"{original.name} (副本)"
    new.order = (original.order or 0) + 1
    new.created_by = request.user
    # JSON 字段深拷贝（避免共享引用）
    new.headers = copy_module.deepcopy(original.headers)
    new.params = copy_module.deepcopy(original.params)
    new.body = copy_module.deepcopy(original.body)
    new.assertions = copy_module.deepcopy(original.assertions)
    new.extractors = copy_module.deepcopy(original.extractors)
    new.auth = copy_module.deepcopy(original.auth) if original.auth else None
    new.save()
    serializer = ApiRequestSerializer(new)
    return Response(serializer.data, status=201)
```

**前端**:
- 右键菜单增加"复制接口"选项（`InterfaceManagement.vue:875-880`）
- 添加 `copyNode` 函数：`POST /api-testing/requests/${id}/copy/`，成功后刷新树

**改动文件**:
- `apps/api_testing/views.py` — ApiRequestViewSet 添加 `copy` action
- `frontend/src/views/api-testing/InterfaceManagement.vue` — 右键菜单 + copyNode 函数

---

### Item 2: 接口详情底部响应增加请求信息打印

**现状**: 响应区仅有 Body/Headers/断言/提取结果 4 个 tab，无"已发送请求"回显

**后端**（改动极小 — `rendered` 已在执行引擎返回结果中）:

`execution_engine.py:236-246` 的 `execute_api_request` 返回值已包含 `rendered` 字典，内容为：
```python
{
    'method': method,        # 请求方法
    'url': url,              # 最终 URL（变量替换后）
    'headers': headers,      # 请求头（变量替换后）
    'params': params,        # 请求参数（变量替换后）
    'body': body_data,       # 请求体（变量替换后）
    'body_type': body_type,  # 请求体类型
}
```

只需在 `views.py:412-422` 的 Response 中添加一行：
```python
return Response({
    'success': result.get('success', True),
    'history_id': history.id if history else None,
    'status_code': response.status_code if response else None,
    'response_time': result.get('response_time'),
    'assertions_results': result.get('assertions_results'),
    'extractor_results': result.get('extractor_results', []),
    'extracted_variables': result.get('extracted_variables', {}),
    'runtime_variables': context.snapshot().get('runtime', {}),
    'response_data': result.get('response_data'),
    'request_info': result.get('rendered'),  # ← 新增这一行
})
```

**前端**:
- `InterfaceManagement.vue:717` 响应区 el-tabs 增加"请求信息"标签页（放在第一个）
- 展示：请求方法 + URL、请求头表格、请求参数表格、请求体（格式化显示）

**改动文件**:
- `apps/api_testing/views.py:412-422` — Response 添加 `request_info` 字段
- `frontend/src/views/api-testing/InterfaceManagement.vue` — 响应区增加 tab

---

## Phase 4: 用例评审优化

### Item 4 + Item 6: 选择用例交互优化 + 弹框支持分页

（已在 Phase 1 Item 6 中描述了分页修复，此处补充交互优化）

**方案**:
1. 弹框表格服务端分页（Phase 1 Item 6 已描述）
2. 已选用例区域优化：
   - 用 `el-tag` 展示已选用例（带移除按钮）
   - 增加"清空全部"按钮
   - 已选数量显示在弹框标题中
3. 搜索框增加 debounce，避免频繁请求

**改动文件**:
- `frontend/src/views/reviews/ReviewForm.vue:133-168` — 重构弹框 + 已选区域

### Item 5: 日期设置为必填

**方案**:
- `ReviewForm.vue:50-58` 的 `el-form-item` 添加 `prop="deadline"`
- `rules` 添加 `deadline: [{ required: true, message: t('reviewForm.deadlineRequired'), trigger: 'change' }]`
- 后端 `TestCaseReviewCreateSerializer` 的 `deadline` 添加 `required=True`
- i18n 添加 `deadlineRequired` 文案

**改动文件**:
- `frontend/src/views/reviews/ReviewForm.vue` — 添加 prop + rule
- `apps/reviews/serializers.py` — deadline 添加 required=True
- `frontend/src/locales/lang/zh-cn/review.js` + `en/review.js` — 添加文案

---

## Phase 5: 测试计划优化

### Item 8: 列表操作栏按钮显示优化

**方案**:
- 主操作只保留"查看执行"按钮
- 次要操作（编辑/关闭/激活/删除）放入 `el-dropdown` "更多"菜单
- 状态标签列移到表格前方

**改动文件**:
- `frontend/src/views/executions/ExecutionListView.vue:81-96` — 重构操作栏

---

### Item 9: 详情页面重新设计

**风险**: 🔴 最高 — `ExecutionDetailView.vue` 605 行，接近重写

**前置要求**: 先出设计稿/原型，确认后再实施

**重新设计方向**:
1. 顶部信息卡片精简（去掉渐变背景，改为白色卡片 + 标签）
2. 保持单列布局（大多数计划只有 1-2 个 TestRun，左右分栏浪费空间）
3. TestRun 卡片优化：统计数字改为环形进度图 + 数字
4. 用例表格优化：增加批量操作工具栏（批量标记状态、导出）
5. 保留现有历史记录对话框

**改动文件**:
- `frontend/src/views/executions/ExecutionDetailView.vue` — 重构（需设计稿确认后实施）

---

### Item 10: 状态标记与备注合并为一个步骤

**现状**: 状态（el-select）和备注（el-textarea）是表格中两个独立列，各自触发 API
**附加问题**: `ExecutionDetailView.vue:204` 使用裸 `import axios from 'axios'`，绕过统一拦截器

**方案**:
1. 合并为"执行结果"列：使用 `el-popover` 行内展开面板
2. 面板内包含：状态下拉 + 备注文本框
3. **保留自动保存逻辑**：状态变更触发 API，备注失焦也触发 API（但共用同一个 `update_status` 端点）
4. 修复裸 axios：`import axios from 'axios'` → `import api from '@/utils/api'`

**改动文件**:
- `frontend/src/views/executions/ExecutionDetailView.vue` — 合并列 + 修复 axios 导入

---

## Phase 6: 小优化

### Item 11: AI用例生成记录列表操作栏增加固定

**现状**: `GeneratedTestCaseList.vue` 使用**原生 div + button 自绘表格**，非 el-table

**方案**（CSS sticky 快速修复）:
```css
.action-col {
  position: sticky;
  right: 0;
  background: #fff;
  box-shadow: -2px 0 4px rgba(0, 0, 0, 0.06);
  z-index: 1;
}
```

**改动文件**:
- `frontend/src/views/requirement-analysis/GeneratedTestCaseList.vue` — 操作列 div 添加 sticky CSS

---

## 实施顺序与依赖

```
Phase 1 (3 Bug修复)  ──→  Phase 3 (接口测试)
        │
        ├──→  Phase 4 (用例评审)
        │
        └──→  Phase 2 (缺陷管理)  ──→  Phase 5 (测试计划)
                                          │
                                    Phase 6 (小优化)
```

1. **Phase 1 先行** — 修复 3 个 bug（环境选择 + 选例分页 + 评审500），影响用户使用，工作量小
2. **Phase 2 缺陷管理** — 工作量最大，独立性强，尽早启动
3. **Phase 3 接口测试** — Item 2 改动极小（1 行代码），Item 1 中等
4. **Phase 4 用例评审** — 依赖 Phase 1 的分页修复和 500 修复
5. **Phase 5 测试计划** — Item 9 需设计稿，与缺陷管理有交叉（关联缺陷入口）
6. **Phase 6 小优化** — 工作量极小，随时可做

---

## 测试策略

- 每个 Phase 完成后运行后端测试 (`python manage.py test`) 确保无回归
- 每个 Phase 完成后运行前端测试 (`npm test`) 确保无回归
- 新增功能补充对应的单元测试
- 缺陷管理模块完成后进行前后端联调验证
- Bug 修复（Phase 1）完成后通过 API 调用验证修复效果

---

## 数据库迁移注意事项

- 缺陷管理模块需要 `makemigrations` + `migrate`
- 生产环境执行前需备份数据库
- 在低峰期执行 migrate
- 准备回滚脚本（`migrate defects 0001` 可回滚）
- **不改动** `TestRunCase.defects` 字段，无需数据迁移
