<template>
  <div class="task-log-panel">
    <div class="tlp-header">
      <div class="tlp-title">
        <span class="tlp-dot" :class="dotClass"></span>
        <span>实时日志</span>
        <span class="tlp-state">{{ stateText }}</span>
        <span v-if="eventCount" class="tlp-count">{{ eventCount }} 条事件</span>
      </div>
      <div class="tlp-actions">
        <el-checkbox v-model="autoScroll" size="small">自动滚动</el-checkbox>
        <el-button size="small" :disabled="!logs.length" text @click="clearLogs">清空</el-button>
        <el-button size="small" :type="connected ? 'default' : 'primary'" @click="toggle">
          {{ connected ? '断开' : '连接' }}
        </el-button>
      </div>
    </div>

    <el-progress
      v-if="showProgress"
      :percentage="progress"
      :stroke-width="4"
      :show-text="false"
      class="tlp-progress"
    />

    <div ref="logBox" class="tlp-body">
      <div v-for="line in logs" :key="line.id" class="tlp-line" :class="`lv-${line.level}`">
        <span class="tlp-time">{{ line.time }}</span>
        <span class="tlp-msg">{{ line.message }}</span>
      </div>
      <div v-if="!logs.length" class="tlp-empty">
        {{ connected ? '已连接，等待日志…' : '未连接 —— 点击右上角「连接」开始接收实时日志' }}
      </div>
    </div>
  </div>
</template>

<script setup>
/**
 * 三模块共用的实时日志面板（S0 共享基建）。
 *
 * 消费 apps/core/ws_protocol.py 定义的统一事件协议：
 *   log      → 追加一行日志（按 level 着色）
 *   progress → 顶部进度条
 *   status   → 更新运行状态
 *   sample   → emit 给父组件（性能采样点 / 安全 Finding / MQTT 消息，各模块渲染不同）
 *   done     → emit 给父组件，携带 summary
 *
 * 设计边界：本组件**只负责日志与连接状态**，
 * 采样数据的可视化（曲线、漏洞表、消息流）由各模块自行处理 —— 避免组件变成大杂烩。
 */
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { ElMessage } from 'element-plus'

const props = defineProps({
  /** 模块标识：perf / security / mqtt —— 决定 WS group 与默认路由前缀 */
  module: { type: String, required: true },
  /** 运行 ID */
  runId: { type: [String, Number], required: true },
  /** WS 路由前缀，默认按 module 推导 */
  urlPrefix: { type: String, default: '' },
  /** WS 路径段，默认 runs（MQTT 长监听可传 listen 等） */
  wsPath: { type: String, default: 'runs' },
  /** 挂载后自动连接 */
  autoConnect: { type: Boolean, default: true },
  /** 日志缓存上限，超出后保留后半段 */
  maxLogs: { type: Number, default: 2000 },
})

const emit = defineEmits(['log', 'progress', 'status', 'sample', 'done', 'connected', 'disconnected'])

// module → 默认路由前缀（与各模块 routing.py 保持一致）
const MODULE_PREFIX = {
  perf: 'perf-testing',
  security: 'security-testing',
  mqtt: 'mqtt-testing',
}

const logs = ref([])
const connected = ref(false)
const autoScroll = ref(true)
const progress = ref(0)
const status = ref('')
const eventCount = ref(0)
const logBox = ref(null)

let ws = null
let seq = 0
// 指数退避重连：1s → 2s → 4s … 上限 30s；超上限次数后提示用户手动重连（P3 修复）
let reconnectAttempts = 0
let reconnectTimer = null
let manualClose = false

const RECONNECT_BASE_MS = 1000
const RECONNECT_MAX_MS = 30000
const RECONNECT_MAX_ATTEMPTS = 10

const dotClass = computed(() => {
  if (connected.value) return 'dot-on'
  return 'dot-off'
})

const stateText = computed(() => {
  if (connected.value) return status.value ? `已连接 · ${statusText(status.value)}` : '已连接'
  return '未连接'
})

const showProgress = computed(() => progress.value > 0 && progress.value < 100)

function statusText(s) {
  return { running: '运行中', success: '已完成', failed: '失败', cancelled: '已取消' }[s] || s
}

function wsUrl() {
  const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const prefix = props.urlPrefix || MODULE_PREFIX[props.module] || props.module
  return `${scheme}://${window.location.host}/ws/${prefix}/${props.wsPath}/${props.runId}/`
}

function pushLine(level, message) {
  logs.value.push({
    id: `e${seq++}`,
    level: level || 'info',
    message,
    time: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
  })
  // 限制缓存，避免长时间压测把内存撑爆
  if (logs.value.length > props.maxLogs) {
    logs.value = logs.value.slice(-Math.floor(props.maxLogs / 2))
  }
}

function scrollToBottom() {
  if (!autoScroll.value || !logBox.value) return
  // 等 DOM 更新后再滚，否则滚不到最新一行
  requestAnimationFrame(() => {
    if (logBox.value) logBox.value.scrollTop = logBox.value.scrollHeight
  })
}

function handleMessage(data) {
  eventCount.value += 1
  switch (data.type) {
    case 'log':
      pushLine(data.level, data.message)
      scrollToBottom()
      emit('log', data)
      break
    case 'progress':
      progress.value = Number(data.percent) || 0
      if (data.stage) pushLine('info', `[${data.stage}] 进度 ${data.percent}%`)
      emit('progress', data)
      break
    case 'status':
      status.value = data.status
      pushLine('info', `状态变更为「${statusText(data.status)}」`)
      emit('status', data)
      break
    case 'sample':
      // 采样数据交给父组件处理（曲线 / 漏洞 / 消息流）
      emit('sample', data)
      break
    case 'done':
      progress.value = 100
      pushLine('info', '任务结束')
      scrollToBottom()
      emit('done', data)
      break
    default:
      // 未知事件不丢，至少在日志里留痕，方便排查协议不一致
      pushLine('info', `[${data.type}] ${JSON.stringify(data)}`)
  }
}

function connect() {
  if (ws) return
  if (!props.runId) return
  manualClose = false
  try {
    ws = new WebSocket(wsUrl())
  } catch (e) {
    ElMessage.warning('WebSocket 不可用，请使用 ASGI 服务器启动后端')
    return
  }

  ws.onopen = () => {
    connected.value = true
    reconnectAttempts = 0
    emit('connected')
  }

  ws.onmessage = (event) => {
    try {
      handleMessage(JSON.parse(event.data))
    } catch (e) {
      // 忽略解析错误：一条脏数据不能打断整个日志流
    }
  }

  ws.onclose = () => {
    connected.value = false
    ws = null
    emit('disconnected')
    // 非用户主动断开 → 指数退避重连（网络抖动后不再永久断流）
    if (!manualClose) scheduleReconnect()
  }

  ws.onerror = () => {
    // onerror 之后浏览器必然触发 onclose，统一在 onclose 里处理清理与重连
    connected.value = false
  }
}

function scheduleReconnect() {
  if (manualClose || !props.autoConnect) return
  if (reconnectAttempts >= RECONNECT_MAX_ATTEMPTS) {
    ElMessage.error('实时日志连接多次失败，已停止自动重连，请检查后端后手动点击「连接」')
    return
  }
  const delay = Math.min(RECONNECT_BASE_MS * 2 ** reconnectAttempts, RECONNECT_MAX_MS)
  reconnectAttempts += 1
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null
    connect()
  }, delay)
}

function disconnect() {
  manualClose = true
  if (reconnectTimer) {
    clearTimeout(reconnectTimer)
    reconnectTimer = null
  }
  if (ws) {
    ws.close()
    ws = null
  }
  connected.value = false
}

function toggle() {
  connected.value ? disconnect() : connect()
}

function clearLogs() {
  logs.value = []
  eventCount.value = 0
}

// runId 变化（切换运行记录）时重连，避免日志串台
watch(
  () => props.runId,
  () => {
    disconnect()
    logs.value = []
    progress.value = 0
    status.value = ''
    eventCount.value = 0
    if (props.autoConnect) connect()
  }
)

onMounted(() => {
  if (props.autoConnect) connect()
})

// 卸载必须断开，否则会留下悬挂连接（长监听场景尤其明显）
onBeforeUnmount(() => {
  disconnect()
})

defineExpose({ connect, disconnect, clearLogs })
</script>

<style scoped>
.task-log-panel {
  border: 1px solid #ebeef5;
  border-radius: 4px;
  background: #fff;
  overflow: hidden;
}
.tlp-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-bottom: 1px solid #ebeef5;
  background: #fafafa;
  flex-wrap: wrap;
}
.tlp-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 500;
  color: #303133;
}
.tlp-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}
.dot-on { background: #67c23a; }
.dot-off { background: #c0c4cc; }
.tlp-state { font-size: 12px; font-weight: 400; color: #909399; }
.tlp-count { font-size: 12px; font-weight: 400; color: #c0c4cc; }
.tlp-actions { display: flex; align-items: center; gap: 8px; }

.tlp-progress { padding: 0 12px; }

.tlp-body {
  height: 320px;
  overflow-y: auto;
  padding: 8px 12px;
  background: #1e1e1e;
  font-family: 'Consolas', 'Monaco', 'Courier New', monospace;
  font-size: 12px;
  line-height: 1.7;
}
.tlp-line { display: flex; gap: 10px; white-space: pre-wrap; word-break: break-all; }
.tlp-time { color: #6b7b8c; flex-shrink: 0; }
.tlp-msg { color: #d4d4d4; }
.lv-info .tlp-msg { color: #d4d4d4; }
.lv-warn .tlp-msg { color: #e6a23c; }
.lv-error .tlp-msg { color: #f56c6c; }
.tlp-empty { color: #6b7b8c; padding: 12px 0; }
</style>
