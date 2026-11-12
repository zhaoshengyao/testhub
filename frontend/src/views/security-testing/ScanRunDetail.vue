<template>
  <div class="page-container">
    <div class="page-title">
      执行详情
      <el-button @click="$router.push('/security-testing/runs')" style="float: right">返回</el-button>
    </div>

    <!-- 概要 -->
    <el-card v-loading="loading" class="summary-card">
      <template v-if="run">
        <div class="summary-head">
          <span class="run-title">
            #{{ run.id }} {{ run.task_name || '（任务已删除）' }}
            <el-tag :type="statusType(run.status)" size="small">{{ run.status_display }}</el-tag>
          </span>
          <div class="summary-actions">
            <el-button
              v-if="['pending', 'running'].includes(run.status)"
              type="warning"
              @click="handleCancel"
            >取消扫描</el-button>
            <el-button @click="load" :loading="loading">刷新</el-button>
          </div>
        </div>

        <!-- R14/R15 健康提示：把"点了没反应"的原因直接写在页面上 -->
        <el-alert
          v-if="stalePendingMinutes(run)"
          type="error"
          :closable="false"
          show-icon
          class="health-alert"
        >
          <template #title>
            任务已等待 {{ stalePendingMinutes(run) }} 分钟仍未被 worker 领取
          </template>
          请确认 longrun worker 已启动（<code>start_dev.bat status</code>），
          否则任务会一直停在"等待中"且不会报错。可运行
          <code>manage.py check_external_tools --check-longrun</code> 自检。
        </el-alert>
        <el-alert
          v-else-if="staleHeartbeatMinutes(run)"
          type="warning"
          :closable="false"
          show-icon
          class="health-alert"
        >
          <template #title>
            已 {{ staleHeartbeatMinutes(run) }} 分钟无心跳，任务可能已中断
          </template>
          后端会在超过判定阈值后自动改判为失败；如确认已中断，可手动取消后重新执行。
        </el-alert>

        <el-descriptions :column="4" border size="small">
          <el-descriptions-item label="项目">{{ run.project_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="目标类型">{{ targetTypeLabel(run.config_snapshot?.target_type) }}</el-descriptions-item>
          <el-descriptions-item label="触发方式">{{ run.trigger_type_display }}</el-descriptions-item>
          <el-descriptions-item label="执行人">{{ run.created_by_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="开始时间">{{ formatDate(run.started_at) }}</el-descriptions-item>
          <el-descriptions-item label="结束时间">{{ formatDate(run.finished_at) }}</el-descriptions-item>
          <el-descriptions-item label="耗时">{{ formatDuration(run.duration) }}</el-descriptions-item>
          <el-descriptions-item label="漏洞总数">
            <span :style="{ color: run.total_findings ? '#f56c6c' : '#909399', fontWeight: 600 }">
              {{ run.total_findings || 0 }}
            </span>
          </el-descriptions-item>
        </el-descriptions>

        <!-- 严重度分布 -->
        <div class="sev-row">
          <el-tag v-for="s in severities" :key="s" :type="severityType(s)" effect="dark" size="small">
            {{ severityLabel(s) }} {{ run.counts?.[s] || 0 }}
          </el-tag>
        </div>

        <el-alert
          v-if="run.error_message"
          type="error"
          :closable="false"
          show-icon
          class="error-alert"
        >
          <template #title>执行告警（部分引擎降级或失败）</template>
          <pre class="error-pre">{{ run.error_message }}</pre>
        </el-alert>
      </template>
    </el-card>

    <!-- 引擎状态 -->
    <el-card class="section-card">
      <template #header><span>引擎执行情况</span></template>
      <el-table :data="engineRows" size="small">
        <el-table-column label="引擎" width="160">
          <template #default="{ row }">{{ engineLabel(row.engine) }}</template>
        </el-table-column>
        <el-table-column label="状态" min-width="240">
          <template #default="{ row }">
            <el-tag :type="engineStatusType(row.status)" size="small">{{ row.status || '-' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="扫描文件数" width="140">
          <template #default="{ row }">
            <span v-if="row.files === -1" style="color: #909399">不适用</span>
            <span v-else-if="row.files === 0" style="color: #e6a23c">⚠ 0（未扫到文件）</span>
            <span v-else>{{ row.files }}</span>
          </template>
        </el-table-column>
      </el-table>
      <el-alert
        v-if="hasZeroFiles"
        type="warning"
        :closable="false"
        show-icon
        style="margin-top: 12px"
        title="有引擎扫描到 0 个文件"
        description="通常是被 gitignore 排除、路径错误或目标不是 git 仓库。此类「无漏洞」结果不可信，请检查任务配置的扫描路径。"
      />
    </el-card>

    <!-- 实时进度 / 日志 -->
    <el-card class="section-card">
      <template #header>
        <span>实时进度</span>
        <span v-if="liveFindings.length" class="live-count">实时新增 {{ liveFindings.length }} 条</span>
      </template>
      <TaskLogPanel
        module="security"
        :run-id="runId"
        :auto-connect="true"
        @sample="onSample"
        @status="onStatus"
        @done="onDone"
      />
    </el-card>

    <!-- 本次发现的漏洞 -->
    <el-card class="section-card">
      <template #header>
        <span>本次发现（实时）</span>
        <el-button
          text
          type="primary"
          style="float: right"
          @click="$router.push(`/security-testing/findings?run=${runId}`)"
        >在漏洞列表中查看</el-button>
      </template>
      <el-table :data="liveFindings" size="small" :max-height="360" empty-text="暂无实时结果">
        <el-table-column label="严重度" width="100">
          <template #default="{ row }">
            <el-tag :type="severityType(row.severity)" size="small">{{ severityLabel(row.severity) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="引擎" width="120">
          <template #default="{ row }">{{ engineLabel(row.engine) }}</template>
        </el-table-column>
        <el-table-column label="标题" prop="title" min-width="260" show-overflow-tooltip />
        <el-table-column label="位置" prop="location" min-width="220" show-overflow-tooltip />
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { secApi } from '@/api/securityTesting'
import TaskLogPanel from '@/components/TaskLogPanel.vue'
import { staleHeartbeatMinutes, stalePendingMinutes } from '@/utils/taskHealth'

const route = useRoute()
const runId = route.params.id

const loading = ref(false)
const run = ref(null)
const liveFindings = ref([])

const severities = ['critical', 'high', 'medium', 'low', 'info']

const severityLabel = (s) => ({ critical: '严重', high: '高危', medium: '中危', low: '低危', info: '提示' }[s] || s)
const severityType = (s) => ({ critical: 'danger', high: 'danger', medium: 'warning', low: 'info', info: 'info' }[s] || '')
const engineLabel = (e) => ({ semgrep: 'Semgrep', bandit: 'Bandit', detect_secrets: 'detect-secrets', pip_audit: 'pip-audit', npm_audit: 'npm audit', api_security: '接口安全' }[e] || e)
const statusType = (s) => ({ pending: 'info', running: 'warning', success: 'success', failed: 'danger', cancelled: 'info' }[s] || '')
const targetTypeLabel = (t) => ({ code: '源码', deps: '依赖', api: '接口' }[t] || '-')
const engineStatusType = (st) => {
  if (st === 'ok') return 'success'
  if (st === 'cancelled') return 'info'
  if (String(st).startsWith('failed')) return 'danger'
  if (String(st).startsWith('skipped') || String(st).startsWith('warn')) return 'warning'
  return 'info'
}
const formatDate = (d) => d ? new Date(d).toLocaleString('zh-CN', { hour12: false }) : '-'
const formatDuration = (s) => (s === null || s === undefined || s === '') ? '-' : (Number(s) < 1 ? `${Math.round(Number(s) * 1000)}ms` : `${Number(s).toFixed(2)}s`)

const engineRows = computed(() => {
  const status = run.value?.engine_status || {}
  const files = run.value?.engine_files || {}
  return Object.keys(status).map((engine) => ({
    engine,
    status: status[engine],
    files: files[engine] ?? -1,
  }))
})

const hasZeroFiles = computed(() => engineRows.value.some((r) => r.files === 0))

const load = async () => {
  loading.value = true
  try {
    const { data } = await secApi.getScanRun(runId)
    run.value = data
  } finally {
    loading.value = false
  }
}

// WS sample 事件的数据结构：{type:'sample', data:{id,engine,severity,title,target,location,...}}
const onSample = (evt) => {
  const f = evt?.data
  if (!f || f.id === undefined) return
  if (liveFindings.value.some((x) => x.id === f.id)) return
  liveFindings.value.push(f)
}

const onStatus = (evt) => {
  if (['success', 'failed', 'cancelled'].includes(evt?.status)) load()
}

const onDone = () => load()

const handleCancel = async () => {
  try {
    await ElMessageBox.confirm(`确认取消执行 #${runId}？`, '取消确认', {
      confirmButtonText: '取消扫描', cancelButtonText: '返回', type: 'warning'
    })
    await secApi.cancelScanRun(runId)
    ElMessage.success('已请求取消')
    load()
  } catch (e) {
    if (e !== 'cancel') {
      console.error(e)
      ElMessage.error(e?.response?.data?.detail || '取消失败')
    }
  }
}

// WS 不可用时的兜底：运行中每 5s 轮询一次
let poll = null
onMounted(async () => {
  await load()
  poll = setInterval(() => {
    if (run.value && ['pending', 'running'].includes(run.value.status)) load()
  }, 5000)
})
onBeforeUnmount(() => poll && clearInterval(poll))
</script>

<style scoped>
.page-title {
  font-size: 24px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 16px;
}
.summary-card { margin-bottom: 16px; }
.section-card { margin-bottom: 16px; }
.summary-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}
.run-title { font-size: 16px; font-weight: 600; color: #303133; }
.summary-actions { display: flex; gap: 8px; }
.sev-row { margin-top: 12px; display: flex; gap: 8px; }
.error-alert { margin-top: 12px; }
.health-alert { margin-top: 12px; }
.error-pre { margin: 0; white-space: pre-wrap; font-size: 12px; }
.live-count { font-size: 12px; color: #909399; margin-left: 8px; }
</style>
