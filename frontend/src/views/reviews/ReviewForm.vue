<template>
  <div class="page-container">
    <div class="page-header">
      <h1 class="page-title">{{ isEdit ? $t('reviewForm.editTitle') : $t('reviewForm.createTitle') }}</h1>
      <div>
        <el-button @click="$router.back()">{{ $t('reviewForm.back') }}</el-button>
        <el-button type="primary" @click="saveReview" :loading="saving">{{ $t('reviewForm.save') }}</el-button>
      </div>
    </div>

    <div class="form-container">
      <el-form :model="form" :rules="rules" ref="formRef" label-width="120px">
        <el-row :gutter="24">
          <el-col :span="12">
            <el-form-item :label="$t('reviewForm.reviewTitle')" prop="title">
              <el-input v-model="form.title" :placeholder="$t('reviewForm.reviewTitlePlaceholder')" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item :label="$t('reviewForm.associatedProject')" prop="projects">
              <el-select
                v-model="form.projects"
                multiple
                :placeholder="$t('reviewForm.selectProject')"
                @change="onProjectChange"
              >
                <ProjectOptions :projects="projects" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>

        <el-row :gutter="24">
          <el-col :span="12">
            <el-form-item :label="$t('reviewForm.priority')" prop="priority">
              <el-select v-model="form.priority" :placeholder="$t('reviewForm.selectPriority')">
                <el-option :label="$t('reviewForm.priorityLow')" value="low" />
                <el-option :label="$t('reviewForm.priorityMedium')" value="medium" />
                <el-option :label="$t('reviewForm.priorityHigh')" value="high" />
                <el-option :label="$t('reviewForm.priorityUrgent')" value="urgent" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item :label="$t('reviewForm.deadline')" prop="deadline">
              <el-date-picker
                v-model="form.deadline"
                type="datetime"
                :placeholder="$t('reviewForm.deadlinePlaceholder')"
                format="YYYY-MM-DD HH:mm"
                value-format="YYYY-MM-DD HH:mm:ss"
              />
            </el-form-item>
          </el-col>
        </el-row>

        <el-form-item :label="$t('reviewForm.description')">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="4"
            :placeholder="$t('reviewForm.descriptionPlaceholder')"
          />
        </el-form-item>

        <el-form-item :label="$t('reviewForm.selectTestcases')" prop="testcases">
          <div class="testcase-selector">
            <div class="search-bar">
              <el-input
                v-model="testcaseSearch"
                :placeholder="$t('reviewForm.searchTestcases')"
                @input="searchTestcases"
                clearable
              >
                <template #prefix>
                  <el-icon><Search /></el-icon>
                </template>
              </el-input>
              <el-button type="primary" @click="showTestcaseSelector">{{ $t('reviewForm.selectTestcasesBtn') }}</el-button>
            </div>

            <div class="selected-testcases">
              <div class="selected-header" v-if="selectedTestcases.length > 0">
                <span class="selected-count">{{ $t('reviewForm.selectedCount', { count: selectedTestcases.length }) }}</span>
                <el-button text type="danger" size="small" @click="clearAllTestcases">{{ $t('reviewForm.clearAll') }}</el-button>
              </div>
              <el-tag
                v-for="testcase in selectedTestcases"
                :key="testcase.id"
                closable
                @close="removeTestcase(testcase.id)"
                class="testcase-tag"
              >
                {{ testcase.title }}
              </el-tag>
              <div v-if="selectedTestcases.length === 0" class="empty-tip">
                {{ $t('reviewForm.emptyTestcasesTip') }}
              </div>
            </div>
          </div>
        </el-form-item>

        <el-form-item :label="$t('reviewForm.reviewers')" prop="reviewers">
          <el-select
            v-model="form.reviewers"
            multiple
            :placeholder="$t('reviewForm.selectReviewers')"
            @change="onReviewersChange"
          >
            <el-option
              v-for="user in projectUsers"
              :key="user.id"
              :label="user.username"
              :value="user.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('reviewForm.reviewTemplate')">
          <el-select v-model="form.template" :placeholder="$t('reviewForm.selectTemplate')" @change="applyTemplate">
            <el-option
              v-for="template in templates"
              :key="template.id"
              :label="template.name"
              :value="template.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
    </div>

    <!-- 用例选择对话框 -->
    <el-dialog v-model="testcaseSelectorVisible" :title="$t('reviewForm.testcaseSelectorTitle') + (selectedTestcases.length ? ` (${selectedTestcases.length})` : '')" :close-on-click-modal="false" width="800px">
      <div class="testcase-selector-content">
        <el-input
          v-model="testcaseSearchInDialog"
          :placeholder="$t('reviewForm.searchTestcases')"
          @input="debouncedSearchTestcases"
          clearable
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>

        <div class="dialog-toolbar">
          <el-button type="primary" plain :loading="selectingAll" @click="selectAllProjectTestcases">
            {{ $t('reviewForm.selectAllCases') }} ({{ testcases.length }})
          </el-button>
          <span class="dialog-toolbar-tip">{{ $t('reviewForm.selectedCount', { count: tempSelectedTestcases.length }) }}</span>
        </div>

        <el-table
          ref="dialogTableRef"
          :data="dialogTestcases"
          @selection-change="handleTestcaseSelection"
          row-key="id"
          max-height="400"
          class="testcase-table"
        >
          <el-table-column type="selection" width="55" :reserve-selection="true" />
          <el-table-column prop="title" :label="$t('reviewForm.testcaseTitle')" min-width="200" show-overflow-tooltip />
          <el-table-column prop="test_type" :label="$t('reviewForm.testType')" width="120">
            <template #default="{ row }">
              {{ getTestTypeText(row.test_type) }}
            </template>
          </el-table-column>
          <el-table-column prop="priority" :label="$t('reviewForm.priority')" width="100">
            <template #default="{ row }">
              <el-tag :class="`priority-tag ${row.priority}`">{{ getPriorityText(row.priority) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="author" :label="$t('reviewForm.author')" width="120">
            <template #default="{ row }">
              {{ row.author?.username || row.author || '-' }}
            </template>
          </el-table-column>
        </el-table>

        <div class="dialog-pagination">
          <el-pagination
            v-model:current-page="dialogPage"
            v-model:page-size="dialogPageSize"
            :total="dialogTotal"
            :page-sizes="[10, 20, 50]"
            layout="total, sizes, prev, pager, next"
            @current-change="loadDialogTestcases"
            @size-change="onDialogPageSizeChange"
          />
        </div>
      </div>
      <template #footer>
        <el-button @click="testcaseSelectorVisible = false">{{ $t('reviewForm.cancel') }}</el-button>
        <el-button type="primary" @click="confirmTestcaseSelection">{{ $t('reviewForm.confirm') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, computed, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { debounce } from 'lodash-es'
import api from '@/utils/api'
import ProjectOptions from '@/components/ProjectOptions.vue'

const route = useRoute()
const router = useRouter()
const { t, te } = useI18n()
const isEdit = computed(() => !!route.params.id)

const formRef = ref()
const saving = ref(false)
const testcaseSelectorVisible = ref(false)
const testcaseSearch = ref('')
const testcaseSearchInDialog = ref('')
const dialogTableRef = ref(null)
const dialogTestcases = ref([])
const dialogPage = ref(1)
const dialogPageSize = ref(20)
const dialogTotal = ref(0)
const selectingAll = ref(false)

const projects = ref([])
const projectUsers = ref([])
const templates = ref([])
const testcases = ref([])
const selectedTestcases = ref([])
const tempSelectedTestcases = ref([])

const form = reactive({
  title: '',
  description: '',
  projects: [],
  priority: 'medium',
  deadline: '',
  testcases: [],
  reviewers: [],
  template: ''
})

const rules = computed(() => ({
  title: [{ required: true, message: t('reviewForm.titleRequired'), trigger: 'blur' }],
  projects: [{ required: true, message: t('reviewForm.projectRequired'), trigger: 'change' }],
  testcases: [{ required: true, message: t('reviewForm.testcasesRequired'), trigger: 'change' }],
  reviewers: [{ required: true, message: t('reviewForm.reviewersRequired'), trigger: 'change' }],
  deadline: [{ required: true, message: t('reviewForm.deadlineRequired'), trigger: 'change' }]
}))

const loadDialogTestcases = async () => {
  if (!form.projects || form.projects.length === 0) {
    dialogTestcases.value = []
    dialogTotal.value = 0
    return
  }
  try {
    // 加载所有选中项目的用例（分页）
    const params = {
      page: dialogPage.value,
      page_size: dialogPageSize.value,
    }
    if (testcaseSearchInDialog.value) {
      params.search = testcaseSearchInDialog.value
    }

    // 多项目：循环请求并合并去重
    const promises = form.projects.map(pid =>
      api.get('/testcases/', { params: { ...params, project: pid } })
    )
    const responses = await Promise.all(promises)

    let allCases = []
    let totalCount = 0
    responses.forEach(response => {
      const data = response.data
      const cases = data.results || data
      allCases.push(...cases)
      totalCount += data.count || cases.length
    })

    // 去重（基于用例 ID）
    const seen = new Set()
    dialogTestcases.value = allCases.filter(tc => {
      if (seen.has(tc.id)) return false
      seen.add(tc.id)
      return true
    })
    dialogTotal.value = totalCount

    // 预选已选中的行（reserve-selection 会在翻页后自动保留，但首次加载需要手动设置）
    await nextTick()
    if (dialogTableRef.value && tempSelectedTestcases.value.length > 0) {
      const selectedIds = new Set(tempSelectedTestcases.value.map(tc => tc.id))
      dialogTestcases.value.forEach(row => {
        if (selectedIds.has(row.id)) {
          dialogTableRef.value.toggleRowSelection(row, true)
        }
      })
    }
  } catch (error) {
    console.error('Load dialog testcases failed:', error)
    ElMessage.error(t('reviewForm.fetchTestcasesFailed'))
  }
}

const debouncedSearchTestcases = debounce(() => {
  dialogPage.value = 1
  loadDialogTestcases()
}, 300)

const onDialogPageSizeChange = () => {
  dialogPage.value = 1
  loadDialogTestcases()
}

const fetchProjects = async () => {
  try {
    const response = await api.get('/projects/')
    projects.value = response.data.results || response.data
  } catch (error) {
    ElMessage.error(t('reviewForm.fetchProjectsFailed'))
  }
}

const fetchProjectUsers = async () => {
  try {
    const response = await api.get('/users/')
    projectUsers.value = response.data.results || response.data || []
    console.log('All users:', projectUsers.value)
  } catch (error) {
    console.error('Fetch users failed:', error)
    ElMessage.error(t('reviewForm.fetchUsersFailed'))
    projectUsers.value = []
  }
}

const fetchTestcases = async (projectIds) => {
  try {
    // 如果没有选择项目，清空用例列表
    if (!projectIds || projectIds.length === 0) {
      testcases.value = []
      return
    }

    // 获取所有选中项目的用例
    // 后端 testcases 分页默认 10 条、上限 100，需按页取全量
    const PAGE_SIZE = 100
    const promises = projectIds.map(async (projectId) => {
      const collected = []
      let page = 1
      for (;;) {
        const response = await api.get('/testcases/', {
          params: { project: projectId, page_size: PAGE_SIZE, page }
        })
        const data = response.data || {}
        const cases = data.results || data || []
        collected.push(...cases)
        if (!data.count || collected.length >= data.count || cases.length === 0) break
        page += 1
        if (page > 100) break // 防御：极端情况下的死循环保护
      }
      return collected
    })

    const responses = await Promise.all(promises)
    const allTestcases = responses.flat()

    // 去重（基于用例ID）
    const uniqueTestcases = allTestcases.filter((testcase, index, self) =>
      index === self.findIndex(t => t.id === testcase.id)
    )

    testcases.value = uniqueTestcases
  } catch (error) {
    console.error('Fetch testcases failed:', error)
  }
}

const fetchTemplates = async (projectIds) => {
  try {
    let allTemplates = []

    if (!projectIds || projectIds.length === 0) {
      // 未选项目时仍加载全局内置模板，避免下拉只有值没有选项
      const response = await api.get('/reviews/review-templates/')
      allTemplates = response.data.results || response.data || []
      templates.value = allTemplates.filter(t => t.is_builtin)
    } else {
      // 获取所有选中项目的模板（后端同时返回全局内置模板）
      const promises = projectIds.map(projectId =>
        api.get('/reviews/review-templates/', { params: { project: projectId } })
      )
      const responses = await Promise.all(promises)
      responses.forEach(response => {
        const temps = response.data.results || response.data || []
        allTemplates.push(...temps)
      })

      // 去重（基于模板ID）
      templates.value = allTemplates.filter((template, index, self) =>
        index === self.findIndex(t => t.id === template.id)
      )
    }

    // 清理失效的模板值，避免 el-select 直接显示裸 ID
    if (form.template && !templates.value.some(t => t.id === form.template)) {
      form.template = ''
    }
  } catch (error) {
    console.error('Fetch templates failed:', error)
  }
}

const onProjectChange = (projectIds) => {
  if (projectIds && projectIds.length > 0) {
    fetchTestcases(projectIds)
    fetchTemplates(projectIds)
  } else {
    // 如果没有选择项目，清空项目数据，但保留全局内置模板
    testcases.value = []
    fetchTemplates([])
  }

  // 清空相关选择
  form.reviewers = []
  form.testcases = []
  selectedTestcases.value = []
}

const showTestcaseSelector = () => {
  if (!form.projects || form.projects.length === 0) {
    ElMessage.warning(t('reviewForm.selectProjectFirst'))
    return
  }
  // 打开弹框时初始化分页并加载第一页
  dialogPage.value = 1
  testcaseSearchInDialog.value = ''
  // 同步已选用例到临时选择
  tempSelectedTestcases.value = [...selectedTestcases.value]
  testcaseSelectorVisible.value = true
  // 清除 el-table 旧选中状态（reserve-selection 会跨弹框保留，需手动清除）
  nextTick(() => {
    dialogTableRef.value?.clearSelection()
    loadDialogTestcases()
  })
}

const handleTestcaseSelection = (selection) => {
  // reserve-selection 启用时，selection 包含所有页的选中项
  tempSelectedTestcases.value = selection
}

const confirmTestcaseSelection = () => {
  selectedTestcases.value = [...tempSelectedTestcases.value]
  form.testcases = selectedTestcases.value.map(tc => tc.id)
  testcaseSelectorVisible.value = false
}

// 一键全选当前项目（多项目时为全部已选项目）下的所有用例。
// 全量用例已在 fetchTestcases 中按项目分页取回，不受弹窗内搜索/分页影响。
const selectAllProjectTestcases = async () => {
  if (!form.projects || form.projects.length === 0) return
  selectingAll.value = true
  try {
    if (!testcases.value.length) {
      await fetchTestcases(form.projects)
    }
    if (!testcases.value.length) {
      ElMessage.error(t('reviewForm.fetchTestcasesFailed'))
      return
    }
    selectedTestcases.value = [...testcases.value]
    tempSelectedTestcases.value = [...testcases.value]
    form.testcases = selectedTestcases.value.map(tc => tc.id)
    testcaseSelectorVisible.value = false
    ElMessage.success(t('reviewForm.selectAllSuccess', { count: selectedTestcases.value.length }))
  } catch (error) {
    console.error('Select all testcases failed:', error)
    ElMessage.error(t('reviewForm.fetchTestcasesFailed'))
  } finally {
    selectingAll.value = false
  }
}

const clearAllTestcases = () => {
  selectedTestcases.value = []
  form.testcases = []
  // 同步清除弹框中的临时选中状态
  tempSelectedTestcases.value = []
  nextTick(() => {
    dialogTableRef.value?.clearSelection()
  })
}

const removeTestcase = (id) => {
  selectedTestcases.value = selectedTestcases.value.filter(tc => tc.id !== id)
  form.testcases = selectedTestcases.value.map(tc => tc.id)
  // 同步移除弹框中的临时选中
  tempSelectedTestcases.value = tempSelectedTestcases.value.filter(tc => tc.id !== id)
}

const onReviewersChange = () => {
  // 可以在这里添加评审人员变更的逻辑
}

const applyTemplate = async (templateId) => {
  if (!templateId) return

  try {
    const template = templates.value.find(t => t.id === templateId)
    if (template) {
      // 应用模板的默认评审人员
      form.reviewers = template.default_reviewers.map(u => u.id)
      // 评审描述为空时，预填模板评审要点（不覆盖用户已填内容）
      if (!form.description || !form.description.trim()) {
        form.description = t('reviewForm.templateDefaultDescription')
      }
    }
  } catch (error) {
    console.error('Apply template failed:', error)
  }
}

const saveReview = async () => {
  if (!formRef.value) return

  try {
    await formRef.value.validate()
    saving.value = true

    const data = {
      ...form,
      testcases: form.testcases,
      reviewers: form.reviewers,
      // 确保包含 template 字段
      template: form.template || null
    }

    if (isEdit.value) {
      await api.put(`/reviews/reviews/${route.params.id}/`, data)
      ElMessage.success(t('reviewForm.updateSuccess'))
    } else {
      await api.post('/reviews/reviews/', data)
      ElMessage.success(t('reviewForm.createSuccess'))
    }

    router.push('/ai-generation/reviews')

  } catch (error) {
    if (error.response?.data) {
      const errors = Object.values(error.response.data).flat()
      ElMessage.error(errors[0] || t('reviewForm.saveFailed'))
    } else {
      ElMessage.error(t('reviewForm.saveFailed'))
    }
  } finally {
    saving.value = false
  }
}

const getPriorityText = (priority) => {
  const textMap = {
    low: t('reviewForm.priorityLow'),
    medium: t('reviewForm.priorityMedium'),
    high: t('reviewForm.priorityHigh'),
    critical: t('reviewForm.priorityUrgent')
  }
  return textMap[priority] || priority
}

const getTestTypeText = (type) => {
  if (!type) return '-'
  const key = `testcase.${String(type).toLowerCase()}`
  // 复用 testcase 模块的测试类型双语映射，未知类型原样显示
  return te(key) ? t(key) : type
}

const findMatchingTemplate = (review, templateList) => {
  if (!templateList || templateList.length === 0) return null

  // 获取评审的项目ID列表和评审人ID列表
  const reviewProjectIds = review.projects.map(p => p.id).sort()
  const reviewReviewerIds = review.assignments.map(a => a.reviewer.id).sort()

  let bestMatch = null
  let bestScore = 0

  for (const template of templateList) {
    let score = 0

    // 检查项目匹配度
    const templateProjectIds = (template.project || []).map(p => p.id).sort()
    const projectIntersection = reviewProjectIds.filter(id => templateProjectIds.includes(id))
    if (projectIntersection.length > 0) {
      score += projectIntersection.length * 2 // 项目匹配权重更高
    }

    // 检查默认评审人匹配度
    const templateReviewerIds = (template.default_reviewers || []).map(r => r.id).sort()
    const reviewerIntersection = reviewReviewerIds.filter(id => templateReviewerIds.includes(id))
    if (reviewerIntersection.length > 0) {
      score += reviewerIntersection.length // 评审人匹配
    }

    // 如果有更高的匹配分数，更新最佳匹配
    if (score > bestScore) {
      bestScore = score
      bestMatch = template
    }
  }

  // 只有当匹配分数大于0时才返回匹配的模板
  return bestScore > 0 ? bestMatch : null
}

const fetchReviewData = async (reviewId) => {
  try {
    const response = await api.get(`/reviews/reviews/${reviewId}/`)
    const review = response.data

    // 填充表单数据
    form.title = review.title
    form.description = review.description
    form.projects = review.projects.map(p => p.id)
    form.priority = review.priority
    form.deadline = review.deadline
    form.reviewers = review.assignments.map(a => a.reviewer.id)

    // 处理测试用例
    selectedTestcases.value = review.testcases
    form.testcases = review.testcases.map(tc => tc.id)

    // 加载项目相关数据
    if (form.projects.length > 0) {
      await fetchTestcases(form.projects)
      await fetchTemplates(form.projects)

      // 在模板加载完成后，尝试找到匹配的模板
      const matchingTemplate = findMatchingTemplate(review, templates.value)
      if (matchingTemplate) {
        form.template = matchingTemplate.id
      }
    }

  } catch (error) {
    console.error('Fetch review data failed:', error)
    ElMessage.error(t('reviewForm.fetchReviewFailed'))
    router.push('/ai-generation/reviews')
  }
}

const searchTestcases = () => {
  // 搜索用例的逻辑
}

onMounted(async () => {
  await fetchProjects()
  fetchProjectUsers() // 页面加载时就获取所有用户

  if (isEdit.value) {
    // 如果是编辑模式，加载现有数据
    fetchReviewData(route.params.id)
  } else {
    // 创建模式，无项目时也加载全局内置模板
    fetchTemplates([])

    // 检查是否有模板参数
    const templateId = route.query.template
    if (templateId) {
      try {
        // 获取模板详情
        const response = await api.get(`/reviews/review-templates/${templateId}/`)
        const template = response.data
        const parsedTemplateId = parseInt(templateId)

        // 自动填充项目；内置模板不绑项目，项目留给用户选择
        if (template.project && template.project.length > 0) {
          form.projects = template.project.map(p => p.id)

          // 触发项目变更，加载对应的用例和模板
          await onProjectChange(form.projects)
        } else {
          // 无项目时也要加载模板下拉（至少包含全局内置模板）
          await fetchTemplates([])
        }

        // 兜底注入模板详情，保证下拉一定能显示模板名称
        if (template && template.id && !templates.value.some(t => t.id === template.id)) {
          templates.value.push(template)
        }

        form.template = parsedTemplateId

        // 直接赋值不会触发 @change，需显式应用默认评审人
        await applyTemplate(parsedTemplateId)
      } catch (error) {
        console.error('加载模板失败:', error)
      }
    }
  }
})
</script>

<style lang="scss" scoped>
.testcase-selector {
  .search-bar {
    display: flex;
    gap: 12px;
    margin-bottom: 16px;
  }

  .selected-testcases {
    border: 1px solid #dcdfe6;
    border-radius: 4px;
    min-height: 80px;
    padding: 8px;

    .selected-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 8px;
      padding-bottom: 4px;
      border-bottom: 1px solid #ebeef5;

      .selected-count {
        font-size: 13px;
        color: #606266;
      }
    }

    .testcase-tag {
      margin: 4px;
    }

    .empty-tip {
      color: #909399;
      text-align: center;
      padding: 24px;
    }
  }
}

.testcase-selector-content {
  .el-input {
    margin-bottom: 16px;
  }
}

.dialog-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;

  .dialog-toolbar-tip {
    color: #909399;
    font-size: 13px;
  }
}

.dialog-pagination {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

.priority-tag {
  &.low { color: #67c23a; }
  &.medium { color: #e6a23c; }
  &.high { color: #f56c6c; }
  &.critical { color: #f56c6c; font-weight: bold; }
}
</style>
