<template>
  <div class="page-container">
    <div class="page-title">
      执行记录
      <el-button type="primary" plain @click="load" style="float: right">刷新</el-button>
    </div>

    <el-card v-loading="loading">
      <el-form inline class="filter-form">
        <el-form-item label="项目">
          <ProjectOptions v-model="filter.project" style="width: 180px" />
        </el-form-item>
        <el-form-item label="状态">
          <el-select v-model="filter.status" placeholder="全部" clearable style="width: 140px">
            <el-option v-for="s in statuses" :key="s" :label="statusLabel(s)" :value="s" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="onSearch">查询</el-button>
        </el-form-item>
      </el-form>

      <el-table :data="rows" stripe>
        <el-table-column label="ID" prop="id" width="70" />
        <el-table-column label="任务" prop="task_name" min-width="160" show-overflow-tooltip />
        <el-table-column label="项目" prop="project_name" width="150" show-overflow-tooltip />
        <el-table-column label="状态" width="210">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">{{ row.status_display }}</el-tag>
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
        <el-table-column label="引擎摘要" min-width="240">
          <template #default="{ row }">
            <el-tag
              v-for="(st, eng) in row.engine_status"
              :key="eng"
              size="small"
              :type="engineStatusType(st)"
              style="margin-right: 4px"
            >
              {{ engineLabel(eng) }}: {{ st }}
            </el-tag>
            <span v-if="!row.engine_status || !Object.keys(row.engine_status).length">-</span>
          </template>
        </el-table-column>
        <el-table-column label="漏洞数" width="90">
          <template #default="{ row }">
            <span :style="{ color: row.total_findings ? '#f56c6c' : '#909399' }">
              {{ row.total_findings || 0 }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="耗时" width="100">
          <template #default="{ row }">{{ formatDuration(row.duration) }}</template>
        </el-table-column>
        <el-table-column label="开始时间" width="170">
          <template #default="{ row }">{{ formatDate(row.started_at || row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="140" fixed="right">
          <template #default="{ row }">
            <el-button text type="primary" @click="$router.push(`/security-testing/runs/${row.id}`)">详情</el-button>
            <el-button
              v-if="['pending', 'running'].includes(row.status)"
              text
              type="warning"
              @click="cancel(row)"
            >取消</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[20, 50, 100]"
        :total="total"
        layout="total, sizes, prev, pager, next"
        @current-change="load"
        @size-change="load"
        style="margin-top: 16px; text-align: right"
      />
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, onBeforeUnmount } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { secApi } from '@/api/securityTesting'
import ProjectOptions from '@/components/ProjectOptions.vue'
import {
  PENDING_HINT, heartbeatHint, staleHeartbeatMinutes, stalePendingMinutes,
} from '@/utils/taskHealth'

const loading = ref(false)
const rows = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const filter = reactive({ project: null, status: null })

const statuses = ['pending', 'running', 'success', 'failed', 'cancelled']

const statusLabel = (s) => ({ pending: '等待中', running: '扫描中', success: '成功', failed: '失败', cancelled: '已取消' }[s] || s)
const statusType = (s) => ({ pending: 'info', running: 'warning', success: 'success', failed: 'danger', cancelled: 'info' }[s] || '')
const engineLabel = (e) => ({ semgrep: 'Semgrep', bandit: 'Bandit', detect_secrets: 'detect-secrets', pip_audit: 'pip-audit', npm_audit: 'npm audit', api_security: '接口安全' }[e] || e)
const engineStatusType = (st) => {
  if (st === 'ok') return 'success'
  if (st === 'cancelled') return 'info'
  if (String(st).startsWith('failed')) return 'danger'
  if (String(st).startsWith('skipped') || String(st).startsWith('warn')) return 'warning'
  return 'info'
}
const formatDate = (d) => d ? new Date(d).toLocaleString('zh-CN', { hour12: false }) : ''
const formatDuration = (s) => (s === null || s === undefined || s === '') ? '-' : (Number(s) < 1 ? `${Math.round(Number(s) * 1000)}ms` : `${Number(s).toFixed(2)}s`)

const load = async () => {
  loading.value = true
  try {
    const params = { page: page.value, page_size: pageSize.value }
    if (filter.project) params.project = filter.project
    if (filter.status) params.status = filter.status
    const { data } = await secApi.listScanRuns(params)
    rows.value = data.results || data
    total.value = data.count || rows.value.length
  } finally {
    loading.value = false
  }
}

const onSearch = () => { page.value = 1; load() }

const cancel = async (row) => {
  try {
    await ElMessageBox.confirm(`确认取消执行 #${row.id}？`, '取消确认', {
      confirmButtonText: '取消执行', cancelButtonText: '返回', type: 'warning'
    })
    await secApi.cancelScanRun(row.id)
    ElMessage.success('已请求取消')
    load()
  } catch (e) {
    if (e !== 'cancel') {
      console.error(e)
      ElMessage.error(e?.response?.data?.detail || '取消失败')
    }
  }
}

// 列表里若有 running/pending，10s 轮询兜底（WS 只挂在详情页）
let timer = null
onMounted(() => {
  load()
  timer = setInterval(() => {
    if (rows.value.some((r) => ['pending', 'running'].includes(r.status))) load()
  }, 10000)
})
onBeforeUnmount(() => timer && clearInterval(timer))
</script>

<style scoped>
.page-title {
  font-size: 24px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 16px;
}
.filter-form { margin-bottom: 12px; }
</style>
