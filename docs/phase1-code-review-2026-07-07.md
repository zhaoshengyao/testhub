# Phase 1 Bug 修复代码审查报告

**审查日期**: 2026-07-07
**审查范围**: Item 7 / Item 3 / Item 6 三项 Bug 修复
**审查结论**: ⚠️ 2 个需修复问题 + 5 个建议优化项

---

## 审查总结

| Bug | 代码质量 | 需修复 | 建议 |
|-----|----------|--------|------|
| Item 7 (serializers.py) | ✅ 良好 | 0 | 1 |
| Item 3 (EnvironmentSelector) | ⚠️ 有问题 | 0 | 3 |
| Item 6 (ReviewForm 分页) | ⚠️ 有问题 | 2 | 1 |

---

## Item 7: serializers.py update 方法

### ✅ 正确点
- `pop` 字段用 `None` 默认值，兼容 PUT 和 PATCH
- template FK 手动查找 ReviewTemplate 对象，避免 ValueError
- reviewers 增量更新（新增/删除），不重置已有 ReviewAssignment 状态
- M2M 字段仅在请求中提供时才更新（`is not None` 检查）

### ⚠️ 建议优化

**P3-1: `template` 无 `default` 导致 PUT 时不传该字段会清空模板**

`testcases`/`reviewers`/`projects` 都有 `default=list`，但 `template` 没有 `default`。PUT 请求如果不传 `template`，`pop('template', None)` 返回 `None`，代码执行 `instance.template = None` 清空模板。

实际影响：前端始终发送 `template: form.template || null`，不会触发此问题。但 API 级别存在不一致。

**建议**: 给 `template` 添加 `default=None`，或在 update 方法中检查 `template_id` 是否在原始 request.data 中。

---

## Item 3: EnvironmentSelector 组件

### ✅ 正确点
- 独立组件结构清晰，props/emits/computed/watch/onMounted 齐全
- 合并全局环境（`project__isnull: true`）+ 项目环境的 API 调用正确
- `selectedEnvId` computed 双向绑定 appStore，跨页面共享

### ⚠️ 建议优化

**P2-1: `handleChange` 与 computed setter 重复调用 `setGlobalEnvironment`**

```javascript
const selectedEnvId = computed({
  get: () => appStore.globalEnvironmentId,
  set: (val) => appStore.setGlobalEnvironment(val),  // ← 第一次调用
})

const handleChange = (val) => {
  appStore.setGlobalEnvironment(val)  // ← 第二次调用（冗余）
  emit('change', val)
  emit('update:modelValue', val)
}
```

el-select 的 `v-model` 变化触发 computed setter，`@change` 又触发 `handleChange`。`setGlobalEnvironment` 被调用两次。虽然幂等无副作用，但冗余。

**建议**: `handleChange` 中移除 `appStore.setGlobalEnvironment(val)`，只保留 emit。

**P2-2: `loadEnvironments` 无错误处理**

API 失败时 `Promise.all` 会 reject，组件显示空列表，用户无感知。

**建议**: 添加 try-catch，失败时 ElMessage.error 提示。

**P3-1: `InterfaceManagement.vue` 中旧的 `loadEnvironments` 函数仍被调用**

`onMounted` 中仍调用旧的 `loadEnvironments(projectId)` 加载到 `environments` ref，但模板已改用 `EnvironmentSelector` 组件，`environments` ref 不再被渲染。造成不必要的 API 请求。

**建议**: 移除 `InterfaceManagement.vue` 中对旧 `loadEnvironments` 的调用，或保留 `environments` ref 但不在 onMounted 中加载。

---

## Item 6: ReviewForm 分页弹框

### ✅ 正确点
- `row-key="id"` + `:reserve-selection="true"` 实现跨页选中保留
- `el-pagination` 配置正确（current-change/size-change 事件）
- `debouncedSearchTestcases` 300ms 防抖
- `showTestcaseSelector` 打开时同步已选用例到临时选择
- `handleTestcaseSelection` 正确使用 `reserve-selection` 下的全量 selection

### 🔴 需修复

**P1-1: 多项目评审只加载第一个项目的用例 — 功能回归**

```javascript
const projectId = form.projects[0]  // ← 只取第一个项目
const params = { project: projectId, ... }
```

旧代码 `fetchTestcases` 加载所有选中项目的用例并去重。新代码只加载 `form.projects[0]`，如果用户选了多个项目，其他项目的用例无法选择。

**修复方案**: 后端不支持多项目 OR 查询，需前端循环请求并合并：
```javascript
const promises = form.projects.map(pid =>
  api.get('/testcases/', { params: { project: pid, page: dialogPage.value, page_size: dialogPageSize.value, ...(testcaseSearchInDialog.value ? { search: testcaseSearchInDialog.value } : {}) } })
)
const responses = await Promise.all(promises)
// 合并结果 + 去重
```

或者更简单：后端添加 `projects` 参数支持多项目过滤。

**P1-2: 弹框重新打开时 el-table 选中状态未清除**

`reserve-selection` 会保留 el-table 内部选中状态。当用户：
1. 打开弹框 → 选中 3 个用例 → 点确认
2. 再次打开弹框 → 移除 1 个用例 → 点取消
3. 第三次打开弹框 → el-table 内部仍保留第 2 步的选中状态（3 个），而非 `selectedTestcases` 的 3 个

`showTestcaseSelector` 中虽然设置了 `tempSelectedTestcases.value = [...selectedTestcases.value]`，但 el-table 的内部 selection state 未清除。

**修复方案**: 在 `showTestcaseSelector` 中调用 `dialogTableRef.value?.clearSelection()` 清除旧状态：
```javascript
const showTestcaseSelector = () => {
  if (!form.projects || form.projects.length === 0) {
    ElMessage.warning(t('reviewForm.selectProjectFirst'))
    return
  }
  dialogPage.value = 1
  testcaseSearchInDialog.value = ''
  tempSelectedTestcases.value = [...selectedTestcases.value]
  testcaseSelectorVisible.value = true
  // 清除 el-table 旧选中状态，等数据加载后重新预选
  nextTick(() => {
    dialogTableRef.value?.clearSelection()
    loadDialogTestcases()
  })
}
```

### ⚠️ 建议优化

**P2-1: 后端 `search` 参数未验证**

`loadDialogTestcases` 发送 `params.search = testcaseSearchInDialog.value`，但未确认 `TestCaseViewSet` 是否支持 `search` 过滤。如果不支持，搜索功能将无效（不报错但不过滤）。

**建议**: 检查 `apps/testcases/views.py` 的 `TestCaseViewSet`，如无 `SearchFilter` 则添加 `filter_backends = [SearchFilter]` + `search_fields = ['title', 'description']`。

**P3-1: `onProjectChange` 仍调用 `fetchTestcases` 但结果未使用**

`fetchTestcases` 加载所有用例到 `testcases` ref，但弹框已改用 `dialogTestcases`（服务端分页）。`testcases` ref 可能只用于其他地方（如模板匹配），但 `onProjectChange` 中的调用是多余的 API 开销。

**建议**: 确认 `testcases` ref 是否还有其他用途，如无则移除 `fetchTestcases` 调用。
