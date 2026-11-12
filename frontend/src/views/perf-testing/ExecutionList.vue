<template>
  <div class="execution-list">
    <!-- 工具栏 -->
    <el-card class="toolbar" shadow="never">
      <el-row :gutter="16">
        <el-col :span="5">
          <el-select
            v-model="projectFilter"
            placeholder="全部项目"
            clearable
            filterable
            style="width: 100%"
            @change="loadRuns"
          >
            <ProjectOptions :projects="projectList" />
          </el-select>
        </el-col>
        <el-col :span="4">
          <el-select
            v-model="statusFilter"
            placeholder="状态筛选"
            clearable
            style="width: 100%"
            @change="loadRuns"
          >
            <el-option label="等待中" value="pending" />
            <el-option label="执行中" value="running" />
            <el-option label="成功" value="success" />
            <el-option label="失败" value="failed" />
            <el-option label="已取消" value="cancelled" />
          </el-select>
        </el-col>
        <el-col :span="15" class="text-right">
          <el-button @click="loadRuns">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <!-- 执行记录列表 -->
    <el-card class="table-card" shadow="never">
      <el-table v-loading="loading" :data="runs" stripe style="width: 100%">
        <el-table-column prop="scenario_name" label="场景" min-width="160">
          <template #default="{ row }">{{ row.scenario_name || '-' }}</template>
        </el-table-column>
        <el-table-column prop="project_name" label="项目" width="130" />
        <el-table-column label="状态" width="200">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">
              {{ row.status_display || row.status }}
            </el-tag>
            <el-tooltip v-if="stalePendingMinutes(row)" :content="PENDING_HINT" placement="top">
              <el-tag type="danger" size="small" style="margin-left: 4px">
                未被领取 {{ stalePendingMinutes(row) }}min
              </el-tag>
            </el-tooltip>
            <el-tooltip
              v-else-if="staleHeartbeatMinutes(row)"
              :content="heartbeatHint(staleHeartbeatMinutes(row))"
              placement="top"
            >
              <el-tag type="warning" size="small" style="margin-left: 4px">
                无心跳 {{ staleHeartbeatMinutes(row) }}min
              </el-tag>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="并发" width="80">
          <template #default="{ row }">{{ row.config?.users || '-' }}</template>
        </el-table-column>
        <el-table-column label="RPS" width="90">
          <template #default="{ row }">{{ fmt(row.stats_summary?.rps) }}</template>
        </el-table-column>
        <el-table-column label="失败率" width="90">
          <template #default="{ row }">
            <span :class="{ 'fail-text': (row.stats_summary?.fail_ratio || 0) > 0 }">
              {{ fmtRatio(row.stats_summary?.fail_ratio) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="总请求" width="90">
          <template #default="{ row }">{{ row.stats_summary?.total_requests ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="90">
          <template #default="{ row }">{{ formatDuration(row.duration) }}</template>
        </el-table-column>
        <el-table-column label="触发" width="80">
          <template #default="{ row }">{{ row.trigger_type_display || row.trigger_type }}</template>
        </el-table-column>
        <el-table-column label="开始时间" width="160">
          <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="220" fixed="right">
          <template #default="{ row }">
            <el-button
              type="primary"
              size="small"
              text
              @click="$router.push(`/perf-testing/executions/${row.id}`)"
            >
              详情
            </el-button>
            <el-button
              v-if="['pending', 'running'].includes(row.status)"
              type="warning"
              size="small"
              text
              @click="handleCancel(row)"
            >
              取消
            </el-button>
            <el-button
              v-if="row.report_url"
              type="primary"
              size="small"
              text
              @click="viewReport(row)"
            >
              查看报告
            </el-button>
            <el-button
              v-if="row.error_message"
              type="danger"
              size="small"
              text
              @click="viewError(row)"
            >
              查看错误
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="loadRuns"
          @current-change="loadRuns"
        />
      </div>
    </el-card>

    <!-- 错误信息对话框 -->
    <el-dialog v-model="errorDialogVisible" title="错误信息" width="600px">
      <div class="error-content">
        <pre>{{ currentError }}</pre>
      </div>
      <template #footer>
        <el-button type="primary" @click="errorDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import { getRuns, cancelRun } from '@/api/perfTesting'
import { getProjects } from '@/api/projects'
import ProjectOptions from '@/components/ProjectOptions.vue'
import { safeOpenUrl } from '@/utils/safeOpen'
import {
  PENDING_HINT, heartbeatHint, staleHeartbeatMinutes, stalePendingMinutes,
} from '@/utils/taskHealth'

const loading = ref(false)
const runs = ref([])
const projectFilter = ref(null)
const statusFilter = ref('')
const projectList = ref([])
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)

const errorDialogVisible = ref(false)
const currentError = ref('')

let refreshTimer = null

const statusType = (status) => {
  const map = {
    pending: 'info',
    running: 'primary',
    success: 'success',
    failed: 'danger',
    cancelled: 'info',
  }
  return map[status] || 'info'
}

const loadRuns = async () => {
  loading.value = true
  try {
    const params = { page: currentPage.value, page_size: pageSize.value }
    if (projectFilter.value) params.project = projectFilter.value
    if (statusFilter.value) params.status = statusFilter.value
    const res = await getRuns(params)
    runs.value = res.data.results || []
    total.value = res.data.count || 0
  } catch (error) {
    ElMessage.error('加载执行记录失败: ' + (error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

const handleCancel = async (row) => {
  try {
    await ElMessageBox.confirm('确定要取消该压测吗？', '确认取消', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch (e) {
    return
  }
  try {
    await cancelRun(row.id)
    ElMessage.success('已请求取消')
    loadRuns()
  } catch (error) {
    const detail = error.response?.data?.detail || error.message || '未知错误'
    ElMessage.error('取消失败: ' + detail)
  }
}

const viewReport = (row) => {
  if (!row.report_url) {
    ElMessage.warning('该记录没有可访问的报告')
    return
  }
  safeOpenUrl(row.report_url)
}

const viewError = (row) => {
  currentError.value = row.error_message
  errorDialogVisible.value = true
}

const fmt = (v) => (v === null || v === undefined ? '-' : Number(v).toFixed(2))

const fmtRatio = (v) => {
  if (v === null || v === undefined) return '-'
  return (Number(v) * 100).toFixed(2) + '%'
}

const formatDuration = (seconds) => {
  if (!seconds) return '-'
  if (seconds < 60) return `${Math.floor(seconds)}秒`
  const minutes = Math.floor(seconds / 60)
  const secs = Math.floor(seconds % 60)
  return `${minutes}分${secs}秒`
}

const formatDateTime = (value) => {
  if (!value) return '-'
  return value.replace('T', ' ').slice(0, 19)
}

const startAutoRefresh = () => {
  refreshTimer = setInterval(() => {
    const hasRunning = runs.value.some((r) => ['running', 'pending'].includes(r.status))
    if (hasRunning) loadRuns()
  }, 5000)
}

const stopAutoRefresh = () => {
  if (refreshTimer) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
}

onMounted(() => {
  getProjects({ page_size: 100 })
    .then((res) => {
      projectList.value = res.data.results || res.data || []
    })
    .catch(() => {})
  loadRuns()
  startAutoRefresh()
})

onUnmounted(() => {
  stopAutoRefresh()
})
</script>

<style scoped lang="scss">
.execution-list {
  padding: 20px;
}

.toolbar {
  margin-bottom: 20px;

  .text-right {
    text-align: right;
  }
}

.table-card {
  .pagination {
    margin-top: 20px;
    display: flex;
    justify-content: flex-end;
  }
}

.fail-text {
  color: #f56c6c;
  font-weight: 600;
}

.error-content {
  max-height: 400px;
  overflow-y: auto;

  pre {
    background: #f5f7fa;
    padding: 15px;
    border-radius: 4px;
    font-family: 'Courier New', Courier, monospace;
    font-size: 13px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-wrap: break-word;
  }
}
</style>
