<template>
  <div class="execution-detail">
    <!-- 白色卡片头部 -->
    <div class="page-header-card">
      <div class="header-top">
        <div class="title-section">
          <h1 class="page-title">{{ testPlan.name }}</h1>
          <el-tag v-if="testPlan.version" type="primary" size="large" class="version-tag">
            <el-icon><Stamp /></el-icon>
            {{ testPlan.version }}
          </el-tag>
          <el-tag
            v-if="testPlan.is_active !== undefined"
            :type="testPlan.is_active ? 'success' : 'info'"
            size="large">
            {{ testPlan.is_active ? $t('execution.active') : $t('execution.closed') }}
          </el-tag>
        </div>
        <div class="header-meta">
          <span v-if="testPlan.created_at" class="meta-item">
            <el-icon><Clock /></el-icon>
            {{ formatDate(testPlan.created_at) }}
          </span>
        </div>
      </div>

      <div class="project-info">
        <el-icon class="info-icon"><FolderOpened /></el-icon>
        <span v-if="testPlan.projects && testPlan.projects.length > 0">
          {{ testPlan.projects.join(', ') }}
        </span>
        <span v-else class="no-data">{{ $t('execution.noProject') }}</span>
      </div>
    </div>

    <!-- 测试执行区域 -->
    <div v-if="testPlan.test_runs && testPlan.test_runs.length > 0">
      <div v-for="run in testPlan.test_runs" :key="run.id" class="test-run-card">
        <!-- 运行头部：标题 + 环形进度 + 紧凑统计 -->
        <div class="run-header">
          <div class="run-title-section">
            <h2 class="run-title">{{ run.name }}</h2>
            <el-tag :type="getRunStatusType(run.progress)" size="large" class="run-status-tag">
              {{ getRunStatusText(run.progress) }}
            </el-tag>
          </div>

          <!-- 环形进度图 + 紧凑统计 -->
          <div class="stats-area">
            <div class="ring-progress">
              <el-progress
                type="circle"
                :percentage="run.progress.progress"
                :width="100"
                :stroke-width="8"
                :color="getProgressColor(run.progress.progress)">
                <template #default="{ percentage }">
                  <div class="ring-content">
                    <span class="ring-value">{{ percentage }}%</span>
                    <span class="ring-label">{{ $t('execution.progressRate') }}</span>
                  </div>
                </template>
              </el-progress>
            </div>
            <div class="compact-stats">
              <div class="compact-stat">
                <span class="stat-dot total-dot"></span>
                <span class="stat-num">{{ run.progress.total }}</span>
                <span class="stat-text">{{ $t('execution.total') }}</span>
              </div>
              <div class="compact-stat">
                <span class="stat-dot passed-dot"></span>
                <span class="stat-num">{{ run.progress.passed }}</span>
                <span class="stat-text">{{ $t('execution.passed') }}</span>
              </div>
              <div class="compact-stat">
                <span class="stat-dot failed-dot"></span>
                <span class="stat-num">{{ run.progress.failed }}</span>
                <span class="stat-text">{{ $t('execution.failed') }}</span>
              </div>
              <div class="compact-stat">
                <span class="stat-dot blocked-dot"></span>
                <span class="stat-num">{{ run.progress.blocked }}</span>
                <span class="stat-text">{{ $t('execution.blocked') }}</span>
              </div>
              <div class="compact-stat">
                <span class="stat-dot untested-dot"></span>
                <span class="stat-num">{{ run.progress.untested }}</span>
                <span class="stat-text">{{ $t('execution.untested') }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 线性进度条 -->
        <div class="progress-section">
          <el-progress
            :percentage="run.progress.progress"
            :stroke-width="10"
            :color="getProgressColor(run.progress.progress)"
            :show-text="false">
          </el-progress>
        </div>

        <!-- 工具栏：状态筛选 + 批量操作 -->
        <div class="table-toolbar">
          <div class="toolbar-left">
            <el-select
              v-model="statusFilter"
              :placeholder="$t('execution.filterByStatus')"
              size="small"
              clearable
              style="width: 160px">
              <el-option :label="$t('execution.allStatuses')" value="" />
              <el-option :label="$t('execution.untested')" value="untested" />
              <el-option :label="$t('execution.passed')" value="passed" />
              <el-option :label="$t('execution.failed')" value="failed" />
              <el-option :label="$t('execution.blocked')" value="blocked" />
              <el-option :label="$t('execution.retest')" value="retest" />
            </el-select>
          </div>
          <div v-if="selectedCases.length > 0" class="toolbar-right">
            <span class="selected-count">{{ $t('execution.selectedCount', { count: selectedCases.length }) }}</span>
            <el-button size="small" type="success" :icon="CircleCheck" @click="batchUpdateStatus('passed')" :disabled="isBatchUpdating">
              {{ $t('execution.batchMarkPassed') }}
            </el-button>
            <el-button size="small" type="danger" :icon="CircleClose" @click="batchUpdateStatus('failed')" :disabled="isBatchUpdating">
              {{ $t('execution.batchMarkFailed') }}
            </el-button>
            <el-button size="small" type="warning" :icon="WarningFilled" @click="batchUpdateStatus('blocked')" :disabled="isBatchUpdating">
              {{ $t('execution.batchMarkBlocked') }}
            </el-button>
            <el-button size="small" type="danger" plain :icon="Delete" @click="batchDeleteCases" :disabled="isBatchUpdating">
              {{ $t('execution.batchDelete') }}
            </el-button>
          </div>
        </div>

        <!-- 用例表格 -->
        <el-table
          ref="tableRef"
          :data="filteredAndPaginatedCases(run.run_cases)"
          style="width: 100%"
          class="execution-table"
          @selection-change="handleSelectionChange"
          :row-key="(row) => row.id">
          <el-table-column type="selection" width="55" :reserve-selection="true" />
          <el-table-column
            type="index"
            :label="$t('execution.serialNumber')"
            width="80"
            :index="getSerialNumber" />
          <el-table-column prop="testcase" :label="$t('execution.testCase')" min-width="250" />
          <el-table-column :label="$t('execution.executionResult')" min-width="220">
            <template #default="scope">
              <el-popover
                trigger="click"
                placement="bottom"
                :width="340"
                :show-after="100"
              >
                <template #reference>
                  <div class="result-cell">
                    <el-tag :type="getStatusType(scope.row.status)" size="small" class="result-tag">
                      {{ getStatusText(scope.row.status) }}
                    </el-tag>
                    <span v-if="scope.row.comments" class="result-comment" :title="scope.row.comments">
                      {{ scope.row.comments }}
                    </span>
                    <span v-else class="result-placeholder">{{ $t('execution.clickToEdit') }}</span>
                    <el-icon class="edit-icon"><Edit /></el-icon>
                  </div>
                </template>

                <div class="result-popover">
                  <el-form label-width="80px" size="small">
                    <el-form-item :label="$t('execution.executionStatus')">
                      <el-select
                        v-model="scope.row.status"
                        @change="updateCaseStatus(scope.row)"
                        style="width: 100%">
                        <el-option :label="$t('execution.untested')" value="untested" />
                        <el-option :label="$t('execution.passed')" value="passed" />
                        <el-option :label="$t('execution.failed')" value="failed" />
                        <el-option :label="$t('execution.blocked')" value="blocked" />
                        <el-option :label="$t('execution.retest')" value="retest" />
                      </el-select>
                    </el-form-item>
                    <el-form-item :label="$t('execution.comments')">
                      <el-input
                        v-model="scope.row.comments"
                        :placeholder="$t('execution.commentsPlaceholder')"
                        type="textarea"
                        :rows="3"
                        @blur="updateCaseDetails(scope.row)"
                      />
                    </el-form-item>
                  </el-form>
                </div>
              </el-popover>
            </template>
          </el-table-column>
          <el-table-column :label="$t('execution.actions')" width="120" fixed="right">
            <template #default="scope">
              <el-button
                size="small"
                type="primary"
                :icon="Clock"
                @click="viewCaseHistory(scope.row)">
                {{ $t('execution.viewHistory') }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>

        <!-- 分页组件 -->
        <div v-if="run.run_cases && run.run_cases.length > 0" class="pagination-container">
          <el-pagination
            v-model:current-page="currentPage"
            v-model:page-size="pageSize"
            :page-sizes="[10, 20, 50, 100]"
            :total="getFilteredTotal(run.run_cases)"
            layout="total, sizes, prev, pager, next, jumper"
            @current-change="handlePageChange"
            @size-change="handleSizeChange">
          </el-pagination>
        </div>
      </div>
    </div>

    <!-- 历史记录对话框 -->
    <el-dialog
      :title="$t('execution.executionHistory')"
      v-model="historyDialogVisible"
      width="80%">
      <el-table :data="currentCaseHistory" style="width: 100%">
        <el-table-column prop="status" :label="$t('execution.status')" width="100">
          <template #default="scope">
            <el-tag :type="getStatusType(scope.row.status)">
              {{ getStatusText(scope.row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="comments" :label="$t('execution.comments')" show-overflow-tooltip />
        <el-table-column prop="executed_by.username" :label="$t('execution.executedBy')" width="120" />
        <el-table-column prop="executed_at" :label="$t('execution.executedAt')" width="180">
          <template #default="scope">
            {{ formatDate(scope.row.executed_at) }}
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Delete, Clock, Document, CircleCheck, CircleClose,
  WarningFilled, QuestionFilled, Stamp, FolderOpened, Edit
} from '@element-plus/icons-vue'
import api from '@/utils/api'

const { t } = useI18n()

const route = useRoute()
const testPlan = ref({})
const historyDialogVisible = ref(false)
const currentCaseHistory = ref([])
const selectedCases = ref([])
const currentPage = ref(1)
const pageSize = ref(10)
const isDeleting = ref(false)
const isBatchUpdating = ref(false)
const statusFilter = ref('')
const tableRef = ref(null)

const fetchTestPlan = async () => {
  try {
    const planId = route.params.id
    const response = await api.get(`/executions/plans/${planId}/`)
    testPlan.value = response.data
  } catch (error) {
    ElMessage.error(t('execution.fetchDetailFailed'))
  }
}

const updateCaseStatus = async (runCase) => {
  try {
    await api.patch(`/executions/run_cases/${runCase.id}/update_status/`, {
      status: runCase.status,
      comments: runCase.comments || ''
    })
    await fetchTestPlan()
    ElMessage.success(t('execution.statusUpdateSuccess'))
  } catch (error) {
    ElMessage.error(t('execution.statusUpdateFailed'))
  }
}

const updateCaseDetails = async (runCase) => {
  try {
    await api.patch(`/executions/run_cases/${runCase.id}/update_status/`, {
      status: runCase.status,
      comments: runCase.comments || ''
    })
    ElMessage.success(t('execution.detailsUpdateSuccess'))
  } catch (error) {
    ElMessage.error(t('execution.detailsUpdateFailed'))
  }
}

const viewCaseHistory = async (runCase) => {
  try {
    const response = await api.get(`/executions/run_cases/${runCase.id}/history/`)
    currentCaseHistory.value = response.data
    historyDialogVisible.value = true
  } catch (error) {
    ElMessage.error(t('execution.fetchHistoryFailed'))
  }
}

// 批量更新状态
const batchUpdateStatus = async (status) => {
  if (selectedCases.value.length === 0) {
    ElMessage.warning(t('execution.selectCasesFirst'))
    return
  }

  try {
    await ElMessageBox.confirm(
      t('execution.batchUpdateConfirm', { count: selectedCases.value.length, status: getStatusText(status) }),
      t('common.warning'),
      {
        confirmButtonText: t('common.confirm'),
        cancelButtonText: t('common.cancel'),
        type: 'warning'
      }
    )

    isBatchUpdating.value = true
    let successCount = 0
    let failCount = 0

    for (const runCase of selectedCases.value) {
      try {
        await api.patch(`/executions/run_cases/${runCase.id}/update_status/`, {
          status: status,
          comments: runCase.comments || ''
        })
        successCount++
      } catch (error) {
        console.error(`更新用例 ${runCase.id} 状态失败:`, error)
        failCount++
      }
    }

    if (successCount > 0) {
      if (failCount > 0) {
        ElMessage.success(t('execution.batchUpdatePartialSuccess', { successCount, failCount }))
      } else {
        ElMessage.success(t('execution.batchUpdateSuccess', { successCount }))
      }
    } else {
      ElMessage.error(t('execution.batchUpdateFailed'))
    }

    selectedCases.value = []
    if (tableRef.value) {
      tableRef.value.clearSelection()
    }
    await fetchTestPlan()

  } catch (error) {
    if (error !== 'cancel') {
      console.error('批量更新状态失败:', error)
      ElMessage.error(t('execution.batchUpdateFailed'))
    }
  } finally {
    isBatchUpdating.value = false
  }
}

// 处理选择变化
const handleSelectionChange = (selection) => {
  selectedCases.value = selection
}

// 批量删除
const batchDeleteCases = async () => {
  if (selectedCases.value.length === 0) {
    ElMessage.warning(t('execution.selectCasesFirst'))
    return
  }

  try {
    await ElMessageBox.confirm(
      t('execution.batchDeleteCasesConfirm', { count: selectedCases.value.length }),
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

    for (const runCase of selectedCases.value) {
      try {
        await api.delete(`/executions/run_cases/${runCase.id}/`)
        successCount++
      } catch (error) {
        console.error(`删除用例 ${runCase.id} 失败:`, error)
        failCount++
      }
    }

    if (successCount > 0) {
      if (failCount > 0) {
        ElMessage.success(t('execution.batchDeleteCasesPartialSuccess', { successCount, failCount }))
      } else {
        ElMessage.success(t('execution.batchDeleteCasesSuccess', { successCount }))
      }
    } else {
      ElMessage.error(t('execution.batchDeleteFailed'))
    }

    selectedCases.value = []
    if (tableRef.value) {
      tableRef.value.clearSelection()
    }
    await fetchTestPlan()

  } catch (error) {
    if (error !== 'cancel') {
      console.error('批量删除失败:', error)
      ElMessage.error(t('execution.batchDeleteFailed'))
    }
  } finally {
    isDeleting.value = false
  }
}

// 状态筛选 + 分页
const getFilteredCases = (cases) => {
  if (!cases) return []
  if (!statusFilter.value) return cases
  return cases.filter(c => c.status === statusFilter.value)
}

const getFilteredTotal = (cases) => {
  return getFilteredCases(cases).length
}

const filteredAndPaginatedCases = (cases) => {
  const filtered = getFilteredCases(cases)
  const start = (currentPage.value - 1) * pageSize.value
  const end = start + pageSize.value
  return filtered.slice(start, end)
}

const getSerialNumber = (index) => {
  return (currentPage.value - 1) * pageSize.value + index + 1
}

const handlePageChange = () => {
  selectedCases.value = []
  if (tableRef.value) {
    tableRef.value.clearSelection()
  }
}

const handleSizeChange = () => {
  currentPage.value = 1
  selectedCases.value = []
  if (tableRef.value) {
    tableRef.value.clearSelection()
  }
}

const formatDate = (dateString) => {
  if (!dateString) return '-'
  return new Date(dateString).toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit'
  })
}

const getProgressColor = (percentage) => {
  if (percentage < 30) return '#f56c6c'
  if (percentage < 70) return '#e6a23c'
  return '#67c23a'
}

const getRunStatusType = (progress) => {
  if (progress.progress === 100) return 'success'
  if (progress.failed > 0) return 'danger'
  if (progress.blocked > 0) return 'warning'
  return 'info'
}

const getRunStatusText = (progress) => {
  if (progress.progress === 100) return t('execution.completed')
  if (progress.untested === progress.total) return t('execution.notStarted')
  return t('execution.inProgress')
}

const getStatusType = (status) => {
  const typeMap = {
    'untested': 'info',
    'passed': 'success',
    'failed': 'danger',
    'blocked': 'warning',
    'retest': 'primary'
  }
  return typeMap[status] || 'info'
}

const getStatusText = (status) => {
  const textMap = {
    'untested': t('execution.untested'),
    'passed': t('execution.passed'),
    'failed': t('execution.failed'),
    'blocked': t('execution.blocked'),
    'retest': t('execution.retest')
  }
  return textMap[status] || status
}

onMounted(() => {
  fetchTestPlan()
})

// 同路由参数变化时重新加载（review P3-10）
watch(() => route.params.id, (newId, oldId) => {
  if (newId && newId !== oldId) {
    currentPage.value = 1
    fetchTestPlan()
  }
})
</script>

<style scoped>
.execution-detail {
  padding: 24px;
  background: #f5f7fa;
  min-height: 100vh;
}

/* 白色卡片头部 */
.page-header-card {
  background: white;
  border: 1px solid #e4e7ed;
  border-radius: 12px;
  padding: 24px;
  margin-bottom: 24px;
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.04);
}

.header-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 12px;
}

.title-section {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.page-title {
  margin: 0;
  font-size: 24px;
  font-weight: 600;
  color: #303133;
}

.version-tag {
  display: flex;
  align-items: center;
  gap: 6px;
}

.header-meta {
  display: flex;
  align-items: center;
  gap: 16px;
}

.meta-item {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  color: #909399;
}

.project-info {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: #606266;
}

.info-icon {
  font-size: 18px;
  color: #909399;
}

.no-data {
  color: #c0c4cc;
  font-style: italic;
}

/* 测试运行卡片 */
.test-run-card {
  background: white;
  border: 1px solid #e4e7ed;
  border-radius: 12px;
  padding: 24px;
  margin-bottom: 24px;
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.04);
}

.run-header {
  margin-bottom: 20px;
}

.run-title-section {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 20px;
}

.run-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: #303133;
}

.run-status-tag {
  font-weight: 600;
}

/* 环形进度图 + 紧凑统计 */
.stats-area {
  display: flex;
  align-items: center;
  gap: 32px;
  padding: 16px 0;
}

.ring-progress {
  flex-shrink: 0;
}

.ring-content {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.ring-value {
  font-size: 22px;
  font-weight: 700;
  color: #303133;
  line-height: 1;
}

.ring-label {
  font-size: 11px;
  color: #909399;
  margin-top: 4px;
}

.compact-stats {
  display: flex;
  gap: 28px;
  flex-wrap: wrap;
}

.compact-stat {
  display: flex;
  align-items: center;
  gap: 8px;
}

.stat-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex-shrink: 0;
}

.total-dot {
  background: #409eff;
}

.passed-dot {
  background: #67c23a;
}

.failed-dot {
  background: #f56c6c;
}

.blocked-dot {
  background: #e6a23c;
}

.untested-dot {
  background: #909399;
}

.stat-num {
  font-size: 22px;
  font-weight: 700;
  color: #303133;
  line-height: 1;
}

.stat-text {
  font-size: 13px;
  color: #606266;
}

/* 线性进度条 */
.progress-section {
  margin-bottom: 16px;
}

/* 工具栏 */
.table-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
  min-height: 40px;
}

.toolbar-left {
  display: flex;
  align-items: center;
  gap: 12px;
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.selected-count {
  font-size: 13px;
  color: #606266;
  margin-right: 4px;
}

/* 表格样式 */
.execution-table {
  border-radius: 8px;
  overflow: hidden;
}

/* 分页 */
.pagination-container {
  margin-top: 20px;
  display: flex;
  justify-content: center;
}

/* 执行结果列 (el-popover) */
.result-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  padding: 4px 8px;
  border-radius: 4px;
  transition: background 0.2s;
}

.result-cell:hover {
  background: #f5f7fa;
}

.result-tag {
  flex-shrink: 0;
}

.result-comment {
  color: #606266;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 120px;
}

.result-placeholder {
  color: #c0c4cc;
  font-size: 13px;
  font-style: italic;
}

.edit-icon {
  color: #909399;
  font-size: 14px;
  flex-shrink: 0;
}

.result-popover {
  padding: 4px 0;
}

.result-popover .el-form-item {
  margin-bottom: 12px;
}

.result-popover .el-form-item:last-child {
  margin-bottom: 0;
}
</style>
