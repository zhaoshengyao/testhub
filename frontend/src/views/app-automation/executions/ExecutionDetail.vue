<template>
  <div class="execution-detail">
    <!-- 执行信息头 -->
    <el-card class="info-card" shadow="never">
      <el-descriptions :column="4" border size="small">
        <el-descriptions-item label="测试用例">{{ execution.case_name || '-' }}</el-descriptions-item>
        <el-descriptions-item label="设备">{{ execution.device_name || '-' }}</el-descriptions-item>
        <el-descriptions-item label="状态">
          <el-tag :type="statusType" size="small">{{ statusText }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="结果">
          <el-tag v-if="execution.result" :type="resultType" size="small">{{ execution.result }}</el-tag>
          <span v-else>-</span>
        </el-descriptions-item>
        <el-descriptions-item label="进度">
          <el-progress
            :percentage="execution.progress || 0"
            :status="execution.status === 'error' ? 'exception' : execution.result === 'failed' ? 'exception' : execution.result === 'passed' ? 'success' : undefined"
            style="width: 200px;"
          />
        </el-descriptions-item>
        <el-descriptions-item label="步骤">{{ execution.passed_steps || 0 }}/{{ execution.total_steps || 0 }}</el-descriptions-item>
        <el-descriptions-item label="耗时">{{ formatDuration(execution.duration) }}</el-descriptions-item>
        <el-descriptions-item label="执行人">{{ execution.user_name || '-' }}</el-descriptions-item>
      </el-descriptions>

      <div class="action-bar">
        <el-button v-if="execution.status === 'running'" type="warning" size="small" @click="stopExecution">
          停止执行
        </el-button>
        <el-button v-if="execution.report_path" type="primary" size="small" @click="viewReport">
          查看报告
        </el-button>
        <el-button size="small" @click="$router.back()">
          返回列表
        </el-button>
      </div>
    </el-card>

    <!-- 日志面板 -->
    <el-card class="log-card" shadow="never">
      <template #header>
        <div class="log-header">
          <span>调试日志</span>
          <div class="log-controls">
            <el-select v-model="logLevelFilter" placeholder="全部级别" clearable size="small" style="width: 120px;" @change="loadLogs">
              <el-option label="DEBUG" value="DEBUG" />
              <el-option label="INFO" value="INFO" />
              <el-option label="WARN" value="WARN" />
              <el-option label="ERROR" value="ERROR" />
            </el-select>
            <el-switch v-model="autoScroll" active-text="自动滚动" size="small" />
            <el-switch v-model="wsConnected" active-text="实时推送" size="small" @change="toggleWs" />
          </div>
        </div>
      </template>

      <div ref="logContainer" class="log-container">
        <div v-for="log in displayedLogs" :key="log.id || log.timestamp + log.step_index" class="log-line" :class="log.level.toLowerCase()">
          <span class="log-time">{{ log.timestamp_display || log.timestamp }}</span>
          <span class="log-level">{{ log.level }}</span>
          <span class="log-msg">{{ log.message }}</span>
        </div>
        <div v-if="displayedLogs.length === 0" class="log-empty">暂无日志数据</div>
      </div>

      <!-- 分页 (历史日志) -->
      <div v-if="!wsConnected && totalLogs > pageSize" class="pagination">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :total="totalLogs"
          :page-sizes="[50, 100, 200, 500]"
          layout="total, sizes, prev, pager, next"
          @size-change="loadLogs"
          @current-change="loadLogs"
        />
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, nextTick, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { getExecutionDetail, getExecutionLogs, stopExecution as apiStopExecution, getWsStatus } from '@/api/app-automation'
import { getDisplayStatus } from '@/utils/app-automation-helpers'
import { safeOpenUrl } from '@/utils/safeOpen'

const route = useRoute()
const executionId = computed(() => route.params.id)

// 执行信息
const execution = ref({})
const statusType = computed(() => getDisplayStatus(execution.value.status, execution.value.result).type)
const statusText = computed(() => getDisplayStatus(execution.value.status, execution.value.result).text)
const resultType = computed(() => {
  const r = execution.value.result
  if (r === 'passed') return 'success'
  if (r === 'failed') return 'danger'
  return 'info'
})

// 日志数据
const historicalLogs = ref([])
const wsLogs = ref([])
const logLevelFilter = ref('')
const autoScroll = ref(true)
const wsConnected = ref(false)
const currentPage = ref(1)
const pageSize = ref(100)
const totalLogs = ref(0)
const logContainer = ref(null)

// 合并展示：实时模式用 wsLogs，否则用 historicalLogs
const displayedLogs = computed(() => {
  if (wsConnected.value) return wsLogs.value
  return historicalLogs.value
})

let ws = null
let refreshTimer = null

const loadExecution = async () => {
  try {
    const res = await getExecutionDetail(executionId.value)
    execution.value = res.data
  } catch (error) {
    ElMessage.error('加载执行记录失败')
  }
}

const loadLogs = async () => {
  try {
    const params = {
      page: currentPage.value,
      page_size: pageSize.value,
    }
    if (logLevelFilter.value) params.level = logLevelFilter.value
    const res = await getExecutionLogs(executionId.value, params)
    historicalLogs.value = res.data.results || []
    totalLogs.value = res.data.count || 0
    if (autoScroll.value) scrollToBottom()
  } catch (error) {
    ElMessage.error('加载日志失败')
  }
}

const formatDuration = (seconds) => {
  if (!seconds) return '-'
  if (seconds < 60) return `${Math.floor(seconds)}秒`
  const minutes = Math.floor(seconds / 60)
  const secs = Math.floor(seconds % 60)
  return `${minutes}分${secs}秒`
}

// WebSocket 连接
const connectWs = async () => {
  try {
    const wsStatusRes = await getWsStatus()
    if (!wsStatusRes.data.websocket) {
      ElMessage.warning('WebSocket 不可用，请使用 ASGI 服务器（daphne）启动后端')
      wsConnected.value = false
      return
    }
  } catch (e) {
    // 忽略，直接尝试连接
  }

  const wsScheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const wsUrl = `${wsScheme}://${window.location.host}/ws/app-automation/executions/${executionId.value}/`
  ws = new WebSocket(wsUrl)

  ws.onopen = () => {
    ElMessage.success('实时日志推送已连接')
  }

  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data)
      if (data.type === 'execution_log') {
        wsLogs.value.push({
          id: `ws-${wsLogs.value.length}`,
          level: data.level,
          step_index: data.step_index,
          message: data.message,
          timestamp: data.timestamp,
          timestamp_display: new Date(data.timestamp).toLocaleTimeString(),
        })
        // 限制缓存最多 2000 条
        if (wsLogs.value.length > 2000) {
          wsLogs.value = wsLogs.value.slice(-1000)
        }
        if (autoScroll.value) scrollToBottom()
      } else if (data.type === 'execution_update') {
        // 状态更新，刷新执行信息
        execution.value = { ...execution.value, ...data }
        loadExecution()
      }
    } catch (e) {
      // 忽略解析错误
    }
  }

  ws.onclose = () => {
    ws = null
  }

  ws.onerror = () => {
    ElMessage.warning('WebSocket 连接失败，请手动刷新查看日志')
    wsConnected.value = false
    ws = null
  }
}

const disconnectWs = () => {
  if (ws) {
    ws.close()
    ws = null
  }
}

const toggleWs = (val) => {
  if (val) {
    // 切换到实时模式时，先将历史日志加入 wsLogs 作为基础
    wsLogs.value = [...historicalLogs.value]
    connectWs()
  } else {
    disconnectWs()
    // 切换回历史模式时，刷新日志
    loadLogs()
  }
}

const scrollToBottom = () => {
  nextTick(() => {
    if (logContainer.value) {
      logContainer.value.scrollTop = logContainer.value.scrollHeight
    }
  })
}

const stopExecution = async () => {
  try {
    await ElMessageBox.confirm('确定要停止该执行吗？', '确认停止', { type: 'warning' })
    const res = await apiStopExecution(executionId.value)
    if (res.data.success) {
      ElMessage.success('已停止执行')
      loadExecution()
    }
  } catch (e) {
    if (e !== 'cancel') ElMessage.error('停止失败')
  }
}

const viewReport = () => {
  const reportUrl = execution.value?.report_url
  if (!reportUrl) {
    ElMessage.warning('该记录没有可访问的报告')
    return
  }
  safeOpenUrl(reportUrl)
}

onMounted(() => {
  loadExecution()
  loadLogs()
  // 自动刷新（非 WS 模式）
  refreshTimer = setInterval(() => {
    if (!wsConnected.value && ['running', 'pending'].includes(execution.value.status)) {
      loadLogs()
      loadExecution()
    }
  }, 5000)
})

onUnmounted(() => {
  disconnectWs()
  if (refreshTimer) clearInterval(refreshTimer)
})

// 监听执行状态，running 时自动尝试连接 WS
watch(() => execution.value.status, (status) => {
  if (status === 'running' && !wsConnected.value) {
    wsConnected.value = true
    toggleWs(true)
  }
})
</script>

<style scoped lang="scss">
.execution-detail {
  padding: 20px;
}

.info-card {
  margin-bottom: 20px;

  .action-bar {
    margin-top: 10px;
    display: flex;
    gap: 10px;
  }
}

.log-card {
  .log-header {
    display: flex;
    justify-content: space-between;
    align-items: center;

    .log-controls {
      display: flex;
      align-items: center;
      gap: 12px;
    }
  }
}

.log-container {
  height: 500px;
  overflow-y: auto;
  background: #1e1e1e;
  color: #d4d4d4;
  font-family: 'Courier New', Consolas, monospace;
  font-size: 13px;
  line-height: 1.4;
  padding: 10px;
  border-radius: 4px;
}

.log-line {
  display: flex;
  gap: 8px;
  padding: 1px 0;

  .log-time {
    color: #6a9955;
    min-width: 80px;
  }

  .log-level {
    min-width: 50px;
    font-weight: bold;

    &::before { content: '['; }
    &::after { content: ']'; }
  }

  .log-msg {
    flex: 1;
  }

  &.error {
    .log-level { color: #f44747; }
    .log-msg { color: #f44747; }
  }

  &.warn {
    .log-level { color: #cca700; }
    .log-msg { color: #cca700; }
  }

  &.info {
    .log-level { color: #569cd6; }
  }

  &.debug {
    color: #808080;
  }
}

.log-empty {
  color: #808080;
  text-align: center;
  padding-top: 200px;
}

.pagination {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}
</style>
