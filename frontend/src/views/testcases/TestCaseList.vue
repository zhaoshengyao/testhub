<template>
  <div class="page-container">
    <div class="page-header">
      <h1 class="page-title">{{ $t('testcase.title') }}</h1>
      <div class="header-actions">
        <el-button
          v-if="selectedTestCases.length > 0"
          type="danger"
          @click="batchDeleteTestCases"
          :disabled="isDeleting">
          <el-icon><Delete /></el-icon>
          {{ $t('testcase.batchDelete') }} ({{ selectedTestCases.length }})
        </el-button>
        <el-button
          v-if="selectedTestCases.length > 0"
          type="primary"
          plain
          @click="flowDialogVisible = true">
          <el-icon><Promotion /></el-icon>
          {{ $t('automationFlow.startTitle') }} ({{ selectedTestCases.length }})
        </el-button>
        <el-button
          v-if="total > 0"
          type="success"
          plain
          :loading="selectAllLoading"
          @click="selectAllFiltered">
          <el-icon><Select /></el-icon>
          {{ $t('testcase.selectAllFiltered') }} ({{ total }})
        </el-button>
        <el-button type="success" @click="exportToExcel">
          <el-icon><Download /></el-icon>
          {{ $t('testcase.exportExcel') }}
        </el-button>
        <el-button type="warning" @click="openImportDialog">
          <el-icon><Upload /></el-icon>
          {{ $t('testcase.importExcel') }}
        </el-button>
        <el-button type="primary" @click="$router.push('/testcases/create')">
          <el-icon><Plus /></el-icon>
          {{ $t('testcase.newCase') }}
        </el-button>
      </div>
    </div>
    
    <div class="card-container">
      <div class="filter-bar">
        <el-row :gutter="20">
          <el-col :span="5">
            <el-input
              v-model="searchText"
              :placeholder="$t('testcase.searchPlaceholder')"
              clearable
              @input="handleSearch"
            >
              <template #prefix>
                <el-icon><Search /></el-icon>
              </template>
            </el-input>
          </el-col>
          <el-col :span="4">
            <el-select v-model="projectFilter" :placeholder="$t('testcase.relatedProject')" clearable @change="handleFilter">
              <ProjectOptions :projects="projects" />
            </el-select>
          </el-col>
          <el-col :span="3">
            <el-select v-model="priorityFilter" :placeholder="$t('testcase.priorityFilter')" clearable @change="handleFilter">
              <el-option :label="$t('testcase.low')" value="low" />
              <el-option :label="$t('testcase.medium')" value="medium" />
              <el-option :label="$t('testcase.high')" value="high" />
              <el-option :label="$t('testcase.critical')" value="critical" />
            </el-select>
          </el-col>
        </el-row>
      </div>
      
      <div class="table-container">
        <el-table 
          ref="testCaseTableRef"
          :data="testcases" 
          v-loading="loading" 
          style="width: 100%"
          height="100%"
          row-key="id"
          @selection-change="handleSelectionChange">
          <el-table-column type="selection" width="55" :reserve-selection="true" />
          <el-table-column type="index" :label="$t('testcase.serialNumber')" width="80" :index="getSerialNumber" />
          <el-table-column prop="title" :label="$t('testcase.caseTitle')" min-width="250">
            <template #default="{ row }">
              <el-link @click="goToTestCase(row.id)" type="primary">
                {{ row.title }}
              </el-link>
            </template>
          </el-table-column>
          <el-table-column prop="project.name" :label="$t('testcase.relatedProject')" width="150">
            <template #default="{ row }">
              {{ row.project?.name || '-' }}
            </template>
          </el-table-column>
          <el-table-column prop="versions" :label="$t('testcase.relatedVersions')" width="200">
            <template #default="{ row }">
              <div v-if="row.versions && row.versions.length > 0" class="version-tags">
                <el-tag 
                  v-for="version in row.versions.slice(0, 2)" 
                  :key="version.id" 
                  size="small" 
                  :type="version.is_baseline ? 'warning' : 'info'"
                  class="version-tag"
                >
                  {{ version.name }}
                </el-tag>
                <el-tooltip v-if="row.versions.length > 2" :content="getVersionsTooltip(row.versions)">
                  <el-tag size="small" type="info" class="version-tag">
                    +{{ row.versions.length - 2 }}
                  </el-tag>
                </el-tooltip>
              </div>
              <span v-else class="no-version">{{ $t('testcase.noVersion') }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="priority" :label="$t('testcase.priority')" width="100">
            <template #default="{ row }">
              <el-tag :class="`priority-tag ${row.priority}`">{{ getPriorityText(row.priority) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="test_type" :label="$t('testcase.testType')" width="120">
            <template #default="{ row }">
              {{ getTypeText(row.test_type) }}
            </template>
          </el-table-column>
          <el-table-column prop="author.username" :label="$t('testcase.author')" width="120" />
          <el-table-column prop="created_at" :label="$t('testcase.createdAt')" width="180">
            <template #default="{ row }">
              {{ formatDate(row.created_at) }}
            </template>
          </el-table-column>
          <el-table-column :label="$t('project.actions')" width="150" fixed="right">
            <template #default="{ row }">
              <el-button size="small" @click="editTestCase(row)">{{ $t('common.edit') }}</el-button>
              <el-button size="small" type="danger" @click="deleteTestCase(row)">{{ $t('common.delete') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
      
      <div class="pagination-container">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :page-sizes="[15, 25, 35, 50, 100]"
          :total="total"
          layout="total, sizes, prev, pager, next"
          @current-change="handlePageChange"
          @size-change="handleSizeChange"
        />
      </div>
    </div>

    <!-- 导入对话框 -->
    <el-dialog
      v-model="importDialogVisible"
      :title="$t('testcase.importTitle')"
      width="800px"
      :close-on-click-modal="false"
      @close="resetImportState"
    >
      <!-- 步骤 1：上传文件 + 选择项目 -->
      <div v-if="importStep === 1" class="import-step-1">
        <el-form label-width="100px">
          <el-form-item :label="$t('testcase.importProject')" required>
            <el-select
              v-model="importProjectId"
              :placeholder="$t('testcase.selectProject')"
              style="width: 100%"
            >
              <ProjectOptions :projects="projects" />
            </el-select>
          </el-form-item>
          <el-form-item :label="$t('testcase.importMode')">
            <el-radio-group v-model="importMode">
              <el-radio value="add">
                {{ $t('testcase.importModeAdd') }}
                <span class="import-mode-desc">{{ $t('testcase.importModeAddDesc') }}</span>
              </el-radio>
              <el-radio value="skip_existing">
                {{ $t('testcase.importModeSkip') }}
                <span class="import-mode-desc">{{ $t('testcase.importModeSkipDesc') }}</span>
              </el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item :label="$t('testcase.importSelectFile')" required>
            <el-upload
              ref="importUploadRef"
              :auto-upload="false"
              :limit="1"
              :on-change="handleImportFileChange"
              :on-remove="handleImportFileRemove"
              accept=".xlsx,.csv"
              :file-list="importFileList"
            >
              <el-button type="primary">{{ $t('testcase.importSelectFile') }}</el-button>
              <template #tip>
                <div class="el-upload__tip">{{ $t('testcase.importFileTip') }}</div>
              </template>
            </el-upload>
          </el-form-item>
          <el-form-item>
            <el-button link type="primary" @click="downloadImportTemplate">
              <el-icon><Download /></el-icon>
              {{ $t('testcase.importDownloadTemplate') }}
            </el-button>
          </el-form-item>
        </el-form>
      </div>

      <!-- 步骤 2：预览数据 -->
      <div v-if="importStep === 2" class="import-step-2">
        <!-- 统计信息 -->
        <div class="import-stats">
          <el-tag type="info" size="large">
            {{ $t('testcase.importTotalCount') }}: {{ importPreviewData.total }}
          </el-tag>
          <el-tag type="success" size="large">
            {{ $t('testcase.importValidCount') }}: {{ importPreviewData.valid }}
          </el-tag>
          <el-tag v-if="importPreviewData.invalid > 0" type="danger" size="large">
            {{ $t('testcase.importInvalidCount') }}: {{ importPreviewData.invalid }}
          </el-tag>
        </div>

        <!-- 错误列表 -->
        <div v-if="importPreviewData.errors && importPreviewData.errors.length > 0" class="import-errors-section">
          <h4>{{ $t('testcase.importInvalidCount') }} ({{ importPreviewData.errors.length }})</h4>
          <el-table :data="importPreviewData.errors" max-height="150" size="small" border>
            <el-table-column prop="row" :label="$t('testcase.importPreviewRow')" width="80" />
            <el-table-column prop="reason" :label="$t('testcase.importErrorReason')" min-width="200" />
          </el-table>
        </div>

        <!-- 有效数据预览 -->
        <div v-if="importPreviewData.preview && importPreviewData.preview.length > 0" class="import-preview-section">
          <h4>{{ $t('testcase.importValidCount') }} ({{ importPreviewData.preview.length }})</h4>
          <el-table :data="importPreviewData.preview" max-height="300" size="small" border>
            <el-table-column prop="row" :label="$t('testcase.importPreviewRow')" width="60" />
            <el-table-column prop="title" :label="$t('testcase.importPreviewTitle')" min-width="150" show-overflow-tooltip />
            <el-table-column prop="priority" :label="$t('testcase.importPreviewPriority')" width="80">
              <template #default="{ row }">
                <el-tag :class="`priority-tag ${row.priority}`" size="small">{{ getPriorityText(row.priority) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="test_type" :label="$t('testcase.importPreviewType')" width="90">
              <template #default="{ row }">
                {{ getTypeText(row.test_type) }}
              </template>
            </el-table-column>
            <el-table-column prop="status" :label="$t('testcase.importPreviewStatus')" width="80">
              <template #default="{ row }">
                {{ getStatusText(row.status) }}
              </template>
            </el-table-column>
            <el-table-column prop="steps" :label="$t('testcase.importPreviewSteps')" min-width="120" show-overflow-tooltip />
            <el-table-column prop="expected_result" :label="$t('testcase.importPreviewResult')" min-width="120" show-overflow-tooltip />
          </el-table>
        </div>
      </div>

      <!-- 底部按钮 -->
      <template #footer>
        <div v-if="importStep === 1">
          <el-button @click="importDialogVisible = false">{{ $t('common.cancel') }}</el-button>
          <el-button
            type="primary"
            :disabled="!importProjectId || !importFile"
            :loading="importParsingLoading"
            @click="handleImportPreview"
          >
            {{ $t('testcase.importPreview') }}
          </el-button>
        </div>
        <div v-if="importStep === 2">
          <el-button @click="importStep = 1">{{ $t('common.back') }}</el-button>
          <el-button @click="importDialogVisible = false">{{ $t('common.cancel') }}</el-button>
          <el-button
            type="primary"
            :loading="importBatchLoading"
            :disabled="importPreviewData.valid === 0"
            @click="handleImportConfirm"
          >
            {{ $t('testcase.importConfirm') }} ({{ importPreviewData.valid }})
          </el-button>
        </div>
      </template>
    </el-dialog>

    <FlowStartDialog
      v-model="flowDialogVisible"
      :cases="selectedTestCases"
      :project-id="projectFilter"
      @started="clearSelection"
    />
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import FlowStartDialog from '@/views/automation-flow/FlowStartDialog.vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Search, Download, Delete, Upload, Promotion, Select } from '@element-plus/icons-vue'
import api from '@/utils/api'
import { importPreview, importBatch } from '@/api/testcases'
import dayjs from 'dayjs'
import * as XLSX from 'xlsx'
import ProjectOptions from '@/components/ProjectOptions.vue'

const { t } = useI18n()
const router = useRouter()
const loading = ref(false)
const testcases = ref([])
const projects = ref([])
const currentPage = ref(1)
const pageSize = ref(15)
const total = ref(0)
const searchText = ref('')
const projectFilter = ref('')
const priorityFilter = ref('')
const selectedTestCases = ref([])
const flowDialogVisible = ref(false)
const testCaseTableRef = ref(null)

// 跨页选择后，删除/编排启动成功时需显式清空表格内部保留的选中态
const clearSelection = () => {
  testCaseTableRef.value?.clearSelection?.()
  selectedTestCases.value = []
}

// ── 全选筛选结果：按当前筛选条件拉全量（跨页），逐行勾选 ──
const selectAllLoading = ref(false)
const selectAllFiltered = async () => {
  if (selectAllLoading.value) return
  selectAllLoading.value = true
  try {
    const collected = []
    let page = 1
    const PAGE = 100
    while (true) {
      const { data } = await api.get('/testcases/', {
        params: {
          page,
          page_size: PAGE,
          search: searchText.value,
          project: projectFilter.value,
          priority: priorityFilter.value,
        },
      })
      const rows = data.results || []
      collected.push(...rows)
      const totalCount = data.count || 0
      if (rows.length === 0 || collected.length >= totalCount) break
      page += 1
    }
    const seen = new Set()
    const table = testCaseTableRef.value
    for (const row of collected) {
      if (seen.has(row.id)) continue
      seen.add(row.id)
      table?.toggleRowSelection?.(row, true)
    }
    ElMessage.success(t('testcase.selectAllDone', { count: seen.size }))
  } catch (e) {
    ElMessage.error(t('testcase.fetchListFailed'))
  } finally {
    selectAllLoading.value = false
  }
}
const isDeleting = ref(false)

// ==================== 导入相关状态 ====================
const importDialogVisible = ref(false)
const importStep = ref(1)  // 1: 上传+设置, 2: 预览
const importProjectId = ref('')
const importMode = ref('add')
const importFile = ref(null)
const importFileList = ref([])
const importUploadRef = ref(null)
const importParsingLoading = ref(false)
const importBatchLoading = ref(false)
const importPreviewData = ref({
  total: 0,
  valid: 0,
  invalid: 0,
  preview: [],
  errors: []
})

// ==================== 导入功能 ====================
const openImportDialog = () => {
  importDialogVisible.value = true
  importStep.value = 1
}

const resetImportState = () => {
  importStep.value = 1
  importProjectId.value = ''
  importMode.value = 'add'
  importFile.value = null
  importFileList.value = []
  importPreviewData.value = { total: 0, valid: 0, invalid: 0, preview: [], errors: [] }
  importParsingLoading.value = false
  importBatchLoading.value = false
}

const handleImportFileChange = (file) => {
  importFile.value = file.raw
}

const handleImportFileRemove = () => {
  importFile.value = null
}

const handleImportPreview = async () => {
  if (!importProjectId.value) {
    ElMessage.warning(t('testcase.importNoProject'))
    return
  }
  if (!importFile.value) {
    ElMessage.warning(t('testcase.importPreviewEmpty'))
    return
  }

  importParsingLoading.value = true
  try {
    const response = await importPreview(importFile.value)
    importPreviewData.value = response.data
    importStep.value = 2

    if (importPreviewData.value.valid > 0) {
      ElMessage.success(t('testcase.importPreviewSuccess'))
    } else {
      ElMessage.warning(t('testcase.importPreviewFailed'))
    }
  } catch (error) {
    const msg = error.response?.data?.detail || error.message || t('common.error')
    ElMessage.error(t('testcase.importPreviewFailed') + ': ' + msg)
  } finally {
    importParsingLoading.value = false
  }
}

const handleImportConfirm = async () => {
  if (importPreviewData.value.valid === 0) {
    ElMessage.warning(t('testcase.importPreviewEmpty'))
    return
  }

  importBatchLoading.value = true
  try {
    const response = await importBatch(
      importProjectId.value,
      importMode.value,
      importPreviewData.value.preview
    )
    const result = response.data

    if (result.failed === 0) {
      ElMessage.success(t('testcase.importSuccess', { created: result.created }))
    } else {
      ElMessage.warning(t('testcase.importPartialSuccess', {
        created: result.created,
        skipped: result.skipped,
        failed: result.failed
      }))
    }

    importDialogVisible.value = false
    resetImportState()
    fetchTestCases()
  } catch (error) {
    const msg = error.response?.data?.detail || error.message || t('common.error')
    ElMessage.error(t('testcase.importFailed') + ': ' + msg)
  } finally {
    importBatchLoading.value = false
  }
}

const downloadImportTemplate = () => {
  const workbook = XLSX.utils.book_new()
  const headers = [
    '标题', '描述', '前置条件', '操作步骤', '预期结果',
    '优先级', '测试类型', '标签', '状态'
  ]
  const exampleRow = [
    '登录功能测试', '验证用户登录流程', '用户已注册账号',
    '1. 打开登录页面\n2. 输入用户名和密码\n3. 点击登录按钮',
    '成功登录并跳转到主页', '高', '功能测试', '登录,冒烟', '草稿'
  ]
  const worksheetData = [headers, exampleRow]
  const worksheet = XLSX.utils.aoa_to_sheet(worksheetData)

  // 设置列宽
  worksheet['!cols'] = [
    { wch: 20 }, { wch: 20 }, { wch: 15 },
    { wch: 40 }, { wch: 30 }, { wch: 10 },
    { wch: 12 }, { wch: 15 }, { wch: 8 }
  ]

  XLSX.utils.book_append_sheet(workbook, worksheet, t('testcase.excelSheetName'))
  const fileName = t('testcase.importDownloadTemplate') + '.xlsx'
  XLSX.writeFile(workbook, fileName)
}

// ==================== 列表功能 ====================
const fetchTestCases = async () => {
  loading.value = true
  try {
    const params = {
      page: currentPage.value,
      page_size: pageSize.value,
      search: searchText.value,
      project: projectFilter.value,
      priority: priorityFilter.value
    }
    const response = await api.get('/testcases/', { params })
    testcases.value = response.data.results || []
    total.value = response.data.count || 0
  } catch (error) {
    ElMessage.error(t('testcase.fetchListFailed'))
  } finally {
    loading.value = false
  }
}

const handleSearch = () => {
  currentPage.value = 1
  clearSelection()
  fetchTestCases()
}

const handleFilter = () => {
  currentPage.value = 1
  clearSelection()
  fetchTestCases()
}

const handlePageChange = () => {
  fetchTestCases()
}

const handleSizeChange = () => {
  currentPage.value = 1
  fetchTestCases()
}

const goToTestCase = (id) => {
  router.push(`/testcases/${id}`)
}

const editTestCase = (testcase) => {
  router.push(`/testcases/${testcase.id}/edit`)
}

const deleteTestCase = async (testcase) => {
  try {
    await ElMessageBox.confirm(t('testcase.deleteConfirm'), t('common.warning'), {
      confirmButtonText: t('common.confirm'),
      cancelButtonText: t('common.cancel'),
      type: 'warning'
    })
    
    await api.delete(`/testcases/${testcase.id}/`)
    ElMessage.success(t('testcase.deleteSuccess'))
    fetchTestCases()
  } catch (error) {
    if (error !== 'cancel') {
      ElMessage.error(t('testcase.deleteFailed'))
    }
  }
}

// 处理选择变化
const handleSelectionChange = (selection) => {
  selectedTestCases.value = selection
}

// 获取序号
const getSerialNumber = (index) => {
  return (currentPage.value - 1) * pageSize.value + index + 1
}

// 批量删除
const batchDeleteTestCases = async () => {
  if (selectedTestCases.value.length === 0) {
    ElMessage.warning(t('testcase.selectFirst'))
    return
  }

  try {
    await ElMessageBox.confirm(
      t('testcase.batchDeleteConfirm', { count: selectedTestCases.value.length }),
      t('common.warning'),
      {
        confirmButtonText: t('common.confirm'),
        cancelButtonText: t('common.cancel'),
        type: 'warning'
      }
    )

    isDeleting.value = true
    let successCount = 0
    let failCount = 0

    // 逐个删除选中的测试用例
    for (const testcase of selectedTestCases.value) {
      try {
        await api.delete(`/testcases/${testcase.id}/`)
        successCount++
      } catch (error) {
        console.error(`Delete test case ${testcase.id} failed:`, error)
        failCount++
      }
    }

    // 显示删除结果
    if (successCount > 0) {
      if (failCount > 0) {
        ElMessage.success(t('testcase.batchDeletePartialSuccess', { successCount, failCount }))
      } else {
        ElMessage.success(t('testcase.batchDeleteSuccess', { successCount }))
      }
    } else {
      ElMessage.error(t('testcase.batchDeleteFailed'))
    }

    // 清空选择并重新加载列表（reserve-selection 模式下需同时清表格内部保留态）
    clearSelection()
    fetchTestCases()

  } catch (error) {
    if (error !== 'cancel') {
      console.error('Batch delete failed:', error)
      ElMessage.error(t('testcase.batchDeleteError') + ': ' + (error.message || t('common.error')))
    }
  } finally {
    isDeleting.value = false
  }
}

const getPriorityText = (priority) => {
  const textMap = {
    low: t('testcase.low'),
    medium: t('testcase.medium'),
    high: t('testcase.high'),
    critical: t('testcase.critical')
  }
  return textMap[priority] || priority
}

const getTypeText = (type) => {
  const textMap = {
    functional: t('testcase.functional'),
    integration: t('testcase.integration'),
    api: t('testcase.api'),
    ui: t('testcase.ui'),
    performance: t('testcase.performance'),
    security: t('testcase.security')
  }
  return textMap[type] || '-'
}

const getStatusText = (status) => {
  const textMap = {
    draft: t('testcase.draft'),
    active: t('testcase.active'),
    deprecated: t('testcase.deprecated')
  }
  return textMap[status] || '-'
}

const formatDate = (dateString) => {
  return dayjs(dateString).format('YYYY-MM-DD HH:mm')
}

const getVersionsTooltip = (versions) => {
  return versions.map(v => v.name + (v.is_baseline ? ' (' + t('testcase.baseline') + ')' : '')).join('、')
}

// 将HTML的<br>标签转换为换行符（用于Excel导出）
const convertBrToNewline = (text) => {
  if (!text) return ''
  return text.replace(/<br\s*\/?>/gi, '\n')
}

const exportToExcel = async () => {
  try {
    loading.value = true

    // 确定要导出的数据
    let testCasesToExport = []

    if (selectedTestCases.value.length > 0) {
      testCasesToExport = selectedTestCases.value
    } else {
      const pageSize = 100
      let page = 1
      let hasMore = true
      let allData = []

      while (hasMore) {
        const response = await api.get('/testcases/', {
          params: {
            page: page,
            page_size: pageSize,
            search: searchText.value,
            project: projectFilter.value,
            priority: priorityFilter.value
          }
        })

        const results = response.data.results || []
        allData.push(...results)

        if (results.length < pageSize) {
          hasMore = false
        } else {
          page++
        }
      }

      testCasesToExport = allData
    }

    if (testCasesToExport.length === 0) {
      ElMessage.warning(t('testcase.noDataToExport'))
      loading.value = false
      return
    }

    // 创建工作簿
    const workbook = XLSX.utils.book_new()

    // 准备Excel数据
    const worksheetData = [
      [t('testcase.excelNumber'), t('testcase.excelTitle'), t('testcase.excelProject'), t('testcase.excelVersions'), t('testcase.excelPreconditions'), t('testcase.excelSteps'), t('testcase.excelExpectedResult'), t('testcase.excelPriority'), t('testcase.excelTestType'), t('testcase.excelAuthor'), t('testcase.excelCreatedAt')]
    ]

    testCasesToExport.forEach((testcase, index) => {
      const versions = testcase.versions && testcase.versions.length > 0
        ? testcase.versions.map(v => v.name + (v.is_baseline ? '(' + t('testcase.baseline') + ')' : '')).join('、')
        : t('testcase.noVersion')

      worksheetData.push([
        `TC${String(index + 1).padStart(3, '0')}`,
        testcase.title || '',
        testcase.project?.name || '',
        versions,
        convertBrToNewline(testcase.preconditions || ''),
        convertBrToNewline(testcase.steps || ''),
        convertBrToNewline(testcase.expected_result || ''),
        getPriorityText(testcase.priority),
        getTypeText(testcase.test_type),
        testcase.author?.username || '',
        formatDate(testcase.created_at)
      ])
    })
    
    // 创建工作表
    const worksheet = XLSX.utils.aoa_to_sheet(worksheetData)
    
    // 设置列宽
    worksheet['!cols'] = [
      { wch: 15 }, { wch: 30 }, { wch: 20 }, { wch: 25 },
      { wch: 30 }, { wch: 40 }, { wch: 30 }, { wch: 10 },
      { wch: 15 }, { wch: 15 }, { wch: 20 }
    ]

    XLSX.utils.book_append_sheet(workbook, worksheet, t('testcase.excelSheetName'))
    const fileName = t('testcase.excelFileName', { date: new Date().toISOString().slice(0, 10) })
    XLSX.writeFile(workbook, fileName)

    ElMessage.success(t('testcase.exportSuccess'))
  } catch (error) {
    console.error('Export test cases failed:', error)
    ElMessage.error(t('testcase.exportFailed') + ': ' + (error.message || t('common.error')))
  } finally {
    loading.value = false
  }
}

const fetchProjects = async () => {
  try {
    const response = await api.get('/projects/')
    projects.value = response.data.results || response.data || []
  } catch (error) {
    ElMessage.error(t('testcase.fetchProjectsFailed'))
  }
}

onMounted(() => {
  fetchProjects()
  fetchTestCases()
})
</script>

<style lang="scss" scoped>
.page-container {
  display: flex;
  flex-direction: column;
  height: 100vh;
  padding: 20px;
  box-sizing: border-box;
  overflow: hidden;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 20px;
  flex-shrink: 0;
}

.page-title {
  margin: 0;
  font-size: 24px;
  font-weight: 600;
  color: #303133;
}

.header-actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.card-container {
  display: flex;
  flex-direction: column;
  flex: 1;
  overflow: hidden;
  background: #fff;
  border-radius: 4px;
  box-shadow: 0 2px 12px 0 rgba(0, 0, 0, 0.1);
}

.filter-bar {
  padding: 20px;
  border-bottom: 1px solid #ebeef5;
  flex-shrink: 0;
}

.table-container {
  flex: 1;
  overflow: hidden;
  padding: 0 20px;
  
  :deep(.el-table) {
    height: 100% !important;
  }
  
  :deep(.el-table__body-wrapper) {
    overflow-y: auto !important;
  }
}

.pagination-container {
  padding: 20px;
  border-top: 1px solid #ebeef5;
  display: flex;
  justify-content: center;
  flex-shrink: 0;
}

.priority-tag {
  &.low { color: #67c23a; }
  &.medium { color: #e6a23c; }
  &.high { color: #f56c6c; }
  &.critical { color: #f56c6c; font-weight: bold; }
}

.version-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  
  .version-tag {
    margin: 0;
  }
}

.no-version {
  color: #909399;
  font-size: 12px;
  font-style: italic;
}

// 导入对话框样式
.import-step-1,
.import-step-2 {
  padding: 10px 0;
}

.import-mode-desc {
  color: #909399;
  font-size: 12px;
  margin-left: 4px;
}

.import-stats {
  display: flex;
  gap: 12px;
  margin-bottom: 16px;
}

.import-errors-section {
  margin-bottom: 16px;

  h4 {
    margin: 0 0 8px;
    color: #f56c6c;
    font-size: 14px;
  }
}

.import-preview-section {
  h4 {
    margin: 0 0 8px;
    color: #67c23a;
    font-size: 14px;
  }
}

@media (max-width: 1200px) {
  .page-container {
    height: auto;
    min-height: 100vh;
    overflow-y: auto;
  }
  
  .card-container {
    min-height: 600px;
  }
  
  .table-container {
    min-height: 400px;
  }
}

@media (max-width: 768px) {
  .page-container {
    padding: 10px;
  }
  
  .page-header {
    flex-direction: column;
    align-items: flex-start;
    gap: 15px;
  }
  
  .header-actions {
    width: 100%;
  }
  
  .filter-bar {
    padding: 15px;
  }
  
  .pagination-container {
    padding: 15px;
  }
}

.step-content {
  min-height: 200px;
}

.preview-info {
  padding: 15px;
  background-color: #f5f7fa;
  border-radius: 4px;

  p {
    margin: 5px 0;
  }
}
</style>
