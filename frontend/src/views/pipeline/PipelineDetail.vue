<template>
  <div class="pipeline-detail" v-loading="loading">
    <div class="page-header">
      <el-button @click="router.push('/pipeline/runs')">
        <el-icon><ArrowLeft /></el-icon>
        {{ $t('common.back') }}
      </el-button>
      <h2>{{ detail.name }}</h2>
      <el-tag :type="statusTagType(detail.status)" size="large">
        {{ statusLabel(detail.status) }}
      </el-tag>
      <el-button
        v-if="detail.status === 'failed' || detail.status === 'created' || detail.status === 'completed'"
        type="warning"
        :loading="rerunning"
        :disabled="cancelling"
        @click="handleRetry"
      >
        <el-icon><RefreshRight /></el-icon>
        {{ $t('pipeline.rerun') }}
      </el-button>
      <el-button
        v-if="isActiveStatus(detail.status)"
        type="danger"
        plain
        :loading="cancelling"
        :disabled="rerunning"
        @click="handleCancel"
      >
        {{ $t('pipeline.cancelRun') }}
      </el-button>
    </div>

    <!-- 阶段步骤条 + 进度 + 健康状态 -->
    <div class="progress-section" v-if="detail.status">
      <el-steps :active="-1" align-center finish-status="success">
        <el-step
          v-for="(s, index) in visibleStages"
          :key="s.key"
          :title="s.label"
          :status="stepStatusOf(index)"
        >
          <template #title>
            <span :class="{ 'step-active': stepStatusOf(index) === 'process' }">
              {{ s.label }}
              <el-icon v-if="stepStatusOf(index) === 'process'" class="spin"><Loading /></el-icon>
            </span>
          </template>
        </el-step>
      </el-steps>

      <div class="progress-row">
        <el-progress
          :percentage="detail.progress"
          :status="progressStatus(detail.status)"
          :stroke-width="12"
          :text-inside="true"
          class="progress-bar"
        />
        <span class="elapsed" v-if="elapsed">{{ $t('pipeline.elapsed', { time: elapsed }) }}</span>
        <span class="elapsed" v-else-if="detail.status === 'created'">{{ $t('pipeline.queuedHint') }}</span>
      </div>

      <div class="health-banner" :class="healthBannerClass">
        <span class="hb-item">Celery Worker：<b :class="health.worker ? 'ok' : 'bad'">{{ health.worker ? (health.busy ? $t('pipeline.busy') : $t('pipeline.online')) : $t('pipeline.offline') }}</b></span>
        <span class="hb-item">Redis：<b :class="health.redis ? 'ok' : 'bad'">{{ health.redis ? $t('pipeline.connected') : $t('pipeline.disconnected') }}</b></span>
        <span class="hb-warn" v-if="!health.worker">{{ $t('pipeline.workerOfflineWarning') }}</span>
        <span class="hb-warn" v-else-if="health.busy">{{ $t('pipeline.workerBusyHint') }}</span>
      </div>
    </div>

    <!-- 运行日志面板 -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="detail.stage_logs && detail.stage_logs.length">
      <template #header>
        <span>{{ $t('pipeline.runLog') }}</span>
      </template>
      <div class="log-panel" ref="logPanelRef">
        <div v-for="(log, i) in detail.stage_logs" :key="i" :class="['log-line', 'log-' + log.level]">
          <span class="log-ts">[{{ log.ts }}]</span>
          <span class="log-msg">{{ log.msg }}</span>
        </div>
      </div>
    </el-card>

    <!-- 基本信息卡片 -->
    <el-card shadow="hover" style="margin-bottom: 20px">
      <template #header>
        <span>{{ $t('pipeline.basicInfo') }}</span>
      </template>
      <el-descriptions :column="2" border>
        <el-descriptions-item :label="$t('pipeline.name')">{{ detail.name }}</el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.project')">{{ detail.project_name || '-' }}</el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.source')">
          <el-tag :type="detail.source === 'text' ? 'primary' : 'warning'" size="small">
            {{ detail.source === 'text' ? $t('pipeline.sourceText') : $t('pipeline.sourceAiRecognition') }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.status')">
          <el-tag :type="statusTagType(detail.status)" size="small">
            {{ statusLabel(detail.status) }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.createdAt')">{{ formatDate(detail.created_at) }}</el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.startedAt')">{{ formatDate(detail.started_at) }}</el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.completedAt')" v-if="detail.completed_at">{{ formatDate(detail.completed_at) }}</el-descriptions-item>
        <el-descriptions-item :label="$t('pipeline.createdBy')">{{ detail.created_by?.username || '-' }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- 接口扫描产物卡片（Phase 2） -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="detail.artifacts && detail.artifacts.api_collection_id">
      <template #header>
        <span>{{ $t('pipeline.interfaceScan') }}</span>
      </template>
      <el-descriptions :column="1" border>
        <el-descriptions-item label="扫描接口数">
          {{ detail.artifacts.api_request_count ?? 0 }}
        </el-descriptions-item>
        <el-descriptions-item label="登录检测">
          <el-tag :type="detail.artifacts.login_detected ? 'success' : 'info'" size="small">
            {{ detail.artifacts.login_detected ? '已检测到登录' : '未检测/公开接口' }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="AI 分析数">
          {{ detail.artifacts.api_analyzed_count ?? 0 }}
        </el-descriptions-item>
      </el-descriptions>
      <el-button
        type="primary"
        style="margin-top: 16px; margin-right: 12px"
        :disabled="!apiDeepLink"
        @click="router.push(apiDeepLink)"
      >
        {{ $t('pipeline.viewInApiTesting') }}
      </el-button>
      <el-button
        type="success"
        style="margin-top: 16px"
        :loading="executing"
        :disabled="!detail.artifacts.api_collection_id"
        @click="runAndReport"
      >
        {{ executing ? $t('pipeline.executing') : $t('pipeline.executeAndReport') }}
      </el-button>
      <el-button
        v-if="reportUrl"
        type="primary"
        plain
        style="margin-top: 16px; margin-left: 12px"
        @click="safeOpenUrl(reportUrl)"
      >
        {{ $t('pipeline.openAllureReport') }}
      </el-button>
    </el-card>

    <!-- 第四层：运行输入摘要卡（确认这次配对了没，已合并原输入配置/运行选项） -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="resolvedCfg">
      <template #header>
        <span>运行输入摘要</span>
      </template>
      <el-descriptions :column="1" border>
        <el-descriptions-item label="需求来源">
          <el-tag size="small" :type="resolvedCfg.source === 'text' ? 'primary' : 'warning'">
            {{ resolvedCfg.source === 'text' ? $t('pipeline.sourceText') : $t('pipeline.sourceAiRecognition') }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="需求文本" v-if="resolvedCfg.requirement_text">
          <div class="text-content">{{ resolvedCfg.requirement_text }}</div>
        </el-descriptions-item>
        <el-descriptions-item label="目标 URL" v-if="resolvedCfg.target_url">
          <el-link type="primary" :href="resolvedCfg.target_url" target="_blank">{{ resolvedCfg.target_url }}</el-link>
        </el-descriptions-item>
        <el-descriptions-item label="AI 指令" v-if="resolvedCfg.ai_instruction">
          <div class="text-content">{{ resolvedCfg.ai_instruction }}</div>
        </el-descriptions-item>
        <el-descriptions-item label="自动评审">
          <el-tag :type="resolvedCfg.auto_review ? 'success' : 'info'" size="small">
            {{ resolvedCfg.auto_review ? '是' : '否' }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="UI 自动化">
          <template v-if="resolvedCfg.ui_automation.enabled">
            <el-tag type="success" size="small">已开启</el-tag>
            <span class="cfg-pair">绑定项目：<b>{{ resolvedCfg.ui_automation.project_name || ('ID ' + resolvedCfg.ui_automation.project_id) }}</b></span>
          </template>
          <el-tag v-else type="info" size="small">未开启</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="接口扫描">
          <template v-if="resolvedCfg.api_scan.enabled">
            <el-tag type="success" size="small">已开启</el-tag>
            <span class="cfg-pair">策略：<b>{{ resolvedCfg.api_scan.strategy }}</b></span>
            <span class="cfg-pair">绑定项目：<b>{{ resolvedCfg.api_scan.project_name || ('ID ' + resolvedCfg.api_scan.project_id) }}</b></span>
          </template>
          <el-tag v-else type="info" size="small">未开启</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="Writer 模型">
          <template v-if="writerModel">
            <el-tag type="primary" size="small">{{ writerModel.model_name }}</el-tag>
            <span class="muted">（端点：{{ writerModel.base_url_domain }}）</span>
          </template>
          <el-tag v-else type="warning" size="small">未记录</el-tag>
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- 第四层：需求分析结果卡（Markdown 渲染） -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="reqAnalysis">
      <template #header>
        <span>需求分析结果（AI 原始产出）</span>
      </template>
      <div class="md-content" v-html="renderMarkdown(reqAnalysis)"></div>
    </el-card>

    <!-- 第四层：产物内联预览卡（全部标题，展开看步骤，不跳模块） -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="preview?.counts && (preview.counts.functional || preview.counts.ui || preview.counts.api)">
      <template #header>
        <span>执行产物内联预览</span>
      </template>
      <el-collapse>
        <el-collapse-item name="functional" v-if="preview.functional?.length">
          <template #title>功能用例（{{ preview.counts.functional }}）</template>
          <el-table :data="preview.functional" max-height="360" size="small" row-key="id">
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="steps-content">{{ row.steps || '（无步骤）' }}</div>
              </template>
            </el-table-column>
            <el-table-column prop="title" label="标题" min-width="240" show-overflow-tooltip />
            <el-table-column prop="priority" label="优先级" width="90">
              <template #default="{ row }">{{ getCasePriorityText(row.priority) }}</template>
            </el-table-column>
            <el-table-column prop="status" label="状态" width="100">
              <template #default="{ row }">{{ getCaseStatusText(row.status) }}</template>
            </el-table-column>
          </el-table>
        </el-collapse-item>
        <el-collapse-item name="ui" v-if="preview.ui?.length">
          <template #title>UI 用例（{{ preview.counts.ui }}）</template>
          <el-table :data="preview.ui" max-height="360" size="small" row-key="id">
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="steps-content">{{ row.description || '（无描述）' }}</div>
              </template>
            </el-table-column>
            <el-table-column prop="title" label="标题" min-width="240" show-overflow-tooltip />
            <el-table-column prop="priority" label="优先级" width="90">
              <template #default="{ row }">{{ getCasePriorityText(row.priority) }}</template>
            </el-table-column>
            <el-table-column prop="status" label="状态" width="100">
              <template #default="{ row }">{{ getCaseStatusText(row.status) }}</template>
            </el-table-column>
          </el-table>
        </el-collapse-item>
        <el-collapse-item name="api" v-if="preview.api?.length">
          <template #title>接口（{{ preview.counts.api }}）</template>
          <el-table :data="preview.api" max-height="360" size="small" row-key="id">
            <el-table-column prop="method" label="方法" width="90" />
            <el-table-column prop="title" label="名称" min-width="200" show-overflow-tooltip />
            <el-table-column prop="url" label="URL" min-width="280" show-overflow-tooltip />
          </el-table>
        </el-collapse-item>
      </el-collapse>
    </el-card>

    <!-- 第四层：LLM Token 用量统计卡（始终展示，无数据时提示） -->
    <el-card shadow="hover" style="margin-bottom: 20px">
      <template #header>
        <span>LLM Token 用量统计</span>
      </template>
      <template v-if="tokenUsage && tokenUsage.segments && tokenUsage.segments.length">
        <el-table :data="tokenUsage.segments" size="small" border>
          <el-table-column prop="label" label="调用位点" min-width="180" />
          <el-table-column prop="model" label="模型" min-width="140">
            <template #default="{ row }">{{ row.model || '（未知）' }}</template>
          </el-table-column>
          <el-table-column label="Prompt" width="110" align="right">
            <template #default="{ row }">{{ fmtTokens(row.prompt_tokens) }}</template>
          </el-table-column>
          <el-table-column label="Completion" width="120" align="right">
            <template #default="{ row }">{{ fmtTokens(row.completion_tokens) }}</template>
          </el-table-column>
          <el-table-column label="Total" width="130" align="right">
            <template #default="{ row }">
              <b>{{ fmtTokens(row.total_tokens) }}</b>
              <span v-if="!row.total_tokens" class="muted">（未返回用量）</span>
            </template>
          </el-table-column>
        </el-table>
        <div class="token-total" v-if="tokenUsage.totals">
          合计：Prompt <b>{{ fmtTokens(tokenUsage.totals.prompt_tokens) }}</b> ·
          Completion <b>{{ fmtTokens(tokenUsage.totals.completion_tokens) }}</b> ·
          Total <b>{{ fmtTokens(tokenUsage.totals.total_tokens) }}</b>
        </div>
      </template>
      <el-alert
        v-else
        type="info"
        :closable="false"
        :title="tokenUsage ? '本次运行未采集到 LLM Token 用量' : '本次运行无 Token 用量记录'"
      >
        <template #default>
          可能原因：重跑复用了已完成的需求生成（未重新调用 LLM）、LLM provider 未返回 usage 字段，或运行记录创建于新统计功能上线前。
          <span v-if="!tokenUsage">重启 Celery worker 并重新执行流水线后，本卡片将展示真实 Token 用量。</span>
        </template>
      </el-alert>
    </el-card>

    <!-- 错误信息卡片 -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="detail.error_message">
      <template #header>
        <span>{{ $t('pipeline.errorMessage') }}</span>
      </template>
      <div class="error-content">
        {{ detail.error_message }}
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { getPipelineRunDetail, retryPipelineRun, cancelPipelineRun, getPipelineHealth, isActiveStatus } from '@/api/pipeline'
import { executeCollectionAndReport, getTestExecution } from '@/api/api-testing'
import { safeOpenUrl } from '@/utils/safeOpen'

const router = useRouter()
const route = useRoute()
const { t } = useI18n()

const detail = ref({})
const loading = ref(false)
const executing = ref(false)
const reportUrl = ref('')
const rerunning = ref(false)
const cancelling = ref(false)
const health = ref({ redis: false, worker: false, busy: false })
const elapsed = ref('')
const logPanelRef = ref(null)
let pollTimer = null
let execPollTimer = null
let healthTimer = null
let elapsedTimer = null

// ── 阶段步骤条（按本条 run 配置动态显隐条件步骤）──
const ALL_STAGES = [
  { key: 'analyzing', label: t('pipeline.stepAnalyze') },
  { key: 'writing_cases', label: t('pipeline.stepWriteCases') },
  { key: 'browser_exploring', label: t('pipeline.stepBrowserExplore') },
  { key: 'generating_ui_cases', label: t('pipeline.stepGenerateUiCases') },
  { key: 'api_analyzing', label: t('pipeline.stepAnalyzeApi') },
  { key: 'reviewing', label: t('pipeline.stepReview') },
]
const API_STEP_KEYS = ['browser_exploring', 'api_analyzing']
const UI_STEP_KEYS = ['generating_ui_cases']

const visibleStages = computed(() => {
  const cfg = detail.value.input_config || {}
  const scan = cfg.api_scan || {}
  const ui = cfg.ui_automation || {}
  return ALL_STAGES.filter((s) => {
    if (API_STEP_KEYS.includes(s.key)) return !!scan.enabled
    if (UI_STEP_KEYS.includes(s.key)) return !!ui.enabled
    return true
  })
})

function stepStatusOf(index) {
  const st = detail.value.status
  if (st === 'completed') return 'finish'
  if (st === 'failed') {
    // 后端在 artifacts.failed_stage 记录失败阶段 key（如 'browser_exploring'）
    const failedKey = detail.value.artifacts?.failed_stage || ''
    const failIdx = visibleStages.value.findIndex((s) => s.key === failedKey)
    if (failIdx === -1) return 'wait'
    if (index < failIdx) return 'finish'
    if (index === failIdx) return 'error'
    return 'wait'
  }
  const cur = visibleStages.value.findIndex((s) => s.key === st)
  if (index < cur) return 'finish'
  if (index === cur) return 'process'
  return 'wait'
}

const healthBannerClass = computed(() => (health.value.worker ? 'hb-ok' : 'hb-bad'))

async function loadHealth() {
  try {
    const res = await getPipelineHealth()
    health.value = res.data || res || { redis: false, worker: false, busy: false }
  } catch (e) {
    health.value = { redis: false, worker: false, busy: false }
  }
}

function startHealthPolling() {
  if (isActiveStatus(detail.value.status)) {
    if (!healthTimer) healthTimer = setInterval(loadHealth, 10000)
  } else if (healthTimer) {
    clearInterval(healthTimer)
    healthTimer = null
  }
}

function tickElapsed() {
  const st = detail.value.status
  const start = detail.value.started_at
  if (st === 'created' || st === 'completed' || st === 'failed' || !start) {
    elapsed.value = ''
    return
  }
  const sec = Math.max(0, Math.floor((Date.now() - new Date(start).getTime()) / 1000))
  const m = String(Math.floor(sec / 60)).padStart(2, '0')
  const s = String(sec % 60).padStart(2, '0')
  elapsed.value = `${m}:${s}`
}

function scrollLogToBottom() {
  nextTick(() => {
    const el = logPanelRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

const statusMap = {
  created: t('pipeline.statusCreated'),
  queued: t('pipeline.statusQueued'),
  analyzing: t('pipeline.statusAnalyzing'),
  writing_cases: t('pipeline.statusWritingCases'),
  browser_exploring: t('pipeline.statusBrowserExploring'),
  reviewing: t('pipeline.statusReviewing'),
  api_scanning: t('pipeline.statusApiScanning'),
  api_importing: t('pipeline.statusApiImporting'),
  api_analyzing: t('pipeline.statusApiAnalyzing'),
  generating_ui_cases: t('pipeline.statusGeneratingUiCases'),
  completed: t('pipeline.statusCompleted'),
  failed: t('pipeline.statusFailed'),
}

function statusLabel(status) {
  return statusMap[status] || status
}

function getCasePriorityText(priority) {
  const map = {
    low: t('testcase.low'),
    medium: t('testcase.medium'),
    high: t('testcase.high'),
    critical: t('testcase.critical')
  }
  return map[priority] || priority || '-'
}

function getCaseStatusText(status) {
  const map = {
    draft: t('testcase.draft'),
    active: t('testcase.active'),
    deprecated: t('testcase.deprecated')
  }
  return map[status] || status || '-'
}

function statusTagType(status) {
  const map = {
    created: 'info', queued: 'info', analyzing: 'warning', writing_cases: 'warning', reviewing: 'warning',
    browser_exploring: 'warning', api_scanning: 'warning', api_importing: 'warning',
    api_analyzing: 'warning', generating_ui_cases: 'warning',
    completed: 'success', failed: 'danger',
  }
  return map[status] || 'info'
}

function progressStatus(status) {
  if (status === 'completed') return 'success'
  if (status === 'failed') return 'exception'
  return undefined
}

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString()
}

const apiDeepLink = computed(() => {
  const a = detail.value.artifacts
  const scan = detail.value.input_config?.api_scan
  if (!a?.api_collection_id || !scan?.api_project_id) return ''
  return `/api-testing/interfaces?projectId=${scan.api_project_id}&collectionId=${a.api_collection_id}`
})

// ── 第四层：自包含字段（详情页不用来回跳模块）──
const resolvedCfg = computed(() => {
  const cfg = detail.value.resolved_config
  if (!cfg) return null
  return {
    ...cfg,
    ui_automation: cfg.ui_automation || {},
    api_scan: cfg.api_scan || {},
  }
})
const reqAnalysis = computed(() => detail.value.requirement_analysis || '')
const writerModel = computed(() => detail.value.writer_model || null)
const preview = computed(() => detail.value.artifact_preview || null)
const tokenUsage = computed(() => detail.value.token_usage || null)

function fmtTokens(n) {
  if (n == null) return '-'
  return Number(n).toLocaleString()
}

// ── Markdown 渲染（复用项目 AssistantView 的转义防 XSS 思路，增强标题/列表/表格）──
function renderMarkdown(md) {
  if (!md) return ''
  const esc = (s) =>
    String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')

  const inline = (text) => {
    let t = esc(text)
    t = t.replace(/`([^`]+)`/g, '<code class="md-inline-code">$1</code>')
    t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    t = t.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
    t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
    return t
  }
  const splitRow = (row) =>
    row.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim())

  const lines = md.replace(/\r\n/g, '\n').split('\n')
  let html = ''
  let listType = null // 'ul' | 'ol'
  const closeList = () => {
    if (listType) {
      html += `</${listType}>`
      listType = null
    }
  }

  let i = 0
  while (i < lines.length) {
    const line = lines[i]

    // 代码块
    const fence = line.match(/^```(\w*)\s*$/)
    if (fence) {
      closeList()
      const buf = []
      i++
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        buf.push(lines[i])
        i++
      }
      i++ // 跳过结束围栏
      html += `<pre class="md-code"><code>${esc(buf.join('\n'))}</code></pre>`
      continue
    }

    // 标题
    const h = line.match(/^(#{1,4})\s+(.*)$/)
    if (h) {
      closeList()
      const level = h[1].length
      html += `<h${level} class="md-h md-h${level}">${inline(h[2])}</h${level}>`
      i++
      continue
    }

    // 表格（当前行含 | 且下一行是分隔行 |---|）
    if (
      line.includes('|') &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) &&
      lines[i + 1].includes('-')
    ) {
      closeList()
      const header = splitRow(line)
      const aligns = splitRow(lines[i + 1]).map((c) => {
        const t = c.trim()
        if (t.startsWith(':') && t.endsWith(':')) return 'center'
        if (t.endsWith(':')) return 'right'
        if (t.startsWith(':')) return 'left'
        return ''
      })
      i += 2
      let tbody = ''
      while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
        const cells = splitRow(lines[i])
        tbody +=
          '<tr>' +
          cells
            .map((c, idx) => `<td${aligns[idx] ? ` style="text-align:${aligns[idx]}"` : ''}>${inline(c)}</td>`)
            .join('') +
          '</tr>'
        i++
      }
      html +=
        `<table class="md-table"><thead><tr>` +
        header
          .map((c, idx) => `<th${aligns[idx] ? ` style="text-align:${aligns[idx]}"` : ''}>${inline(c)}</th>`)
          .join('') +
        `</tr></thead><tbody>${tbody}</tbody></table>`
      continue
    }

    // 无序列表
    const ul = line.match(/^\s*[-*]\s+(.*)$/)
    if (ul) {
      if (listType !== 'ul') {
        closeList()
        html += '<ul class="md-ul">'
        listType = 'ul'
      }
      html += `<li>${inline(ul[1])}</li>`
      i++
      continue
    }

    // 有序列表
    const ol = line.match(/^\s*\d+\.\s+(.*)$/)
    if (ol) {
      if (listType !== 'ol') {
        closeList()
        html += '<ol class="md-ol">'
        listType = 'ol'
      }
      html += `<li>${inline(ol[1])}</li>`
      i++
      continue
    }

    // 分割线
    if (/^\s*---\s*$/.test(line)) {
      closeList()
      html += '<hr class="md-hr">'
      i++
      continue
    }

    // 引用（连续 > 行合并为一个 blockquote，避免多行引用断开成多个块）
    const bq = line.match(/^>\s?(.*)$/)
    if (bq) {
      closeList()
      const buf = [bq[1]]
      i++
      while (i < lines.length) {
        const m = lines[i].match(/^>\s?(.*)$/)
        if (!m) break
        buf.push(m[1])
        i++
      }
      const inner = buf.map((t) => inline(t)).join('<br>')
      html += `<blockquote class="md-quote">${inner}</blockquote>`
      continue
    }

    // 空行
    if (line.trim() === '') {
      closeList()
      i++
      continue
    }

    // 段落
    closeList()
    html += `<p class="md-p">${inline(line)}</p>`
    i++
  }
  closeList()
  return html
}

async function runAndReport() {
  const collectionId = detail.value.artifacts?.api_collection_id
  if (!collectionId) return
  executing.value = true
  reportUrl.value = ''
  try {
    const res = await executeCollectionAndReport(collectionId)
    const data = res.data || res
    const executionId = data.execution_id
    if (!executionId) {
      ElMessage.warning(t('pipeline.executeReportNoAllure'))
      executing.value = false
      return
    }
    // 异步执行：轮询 TestExecution 状态，完成后打开报告
    pollExecution(executionId)
  } catch (e) {
    ElMessage.error(t('pipeline.executeReportFailed'))
    executing.value = false
  }
}

function pollExecution(executionId) {
  if (execPollTimer) clearInterval(execPollTimer)
  // 后端先把状态置 COMPLETED、随后才生成 Allure 文件。完成态暂无报告时
  // 给若干次宽限轮询，避免竞态误报；报告以用户可点击链接呈现，不在定时器里弹窗。
  let graceLeft = 5
  execPollTimer = setInterval(async () => {
    try {
      const res = await getTestExecution(executionId)
      const data = res.data || res
      const terminal = ['COMPLETED', 'FAILED', 'CANCELLED'].includes(data.status)
      if (terminal && data.report_url) {
        stopExecPolling()
        executing.value = false
        reportUrl.value = data.report_url
        ElMessage.success(t('pipeline.executeReportSuccess', {
          passed: data.passed_requests, failed: data.failed_requests,
        }))
        return
      }
      if (!terminal) return
      if (['FAILED', 'CANCELLED'].includes(data.status)) {
        stopExecPolling()
        executing.value = false
        ElMessage.error(t('pipeline.executeReportFailed'))
        return
      }
      // COMPLETED 但报告文件尚未落盘 → 宽限等待
      graceLeft -= 1
      if (graceLeft <= 0) {
        stopExecPolling()
        executing.value = false
        ElMessage.warning(t('pipeline.executeReportNoAllure'))
      }
    } catch (e) {
      stopExecPolling()
      executing.value = false
      ElMessage.error(t('pipeline.executeReportFailed'))
    }
  }, 2000)
}

function stopExecPolling() {
  if (execPollTimer) {
    clearInterval(execPollTimer)
    execPollTimer = null
  }
}

async function loadDetail() {
  loading.value = true
  const id = route.params.id
  console.log('[PipelineDetail] route.path=', route.path, 'route.params=', route.params, 'id=', id)
  if (!id) {
    ElMessage.error(t('pipeline.detailIdMissing'))
    loading.value = false
    return
  }
  try {
    const res = await getPipelineRunDetail(id)
    detail.value = res.data || res
  } catch (e) {
    ElMessage.error(t('pipeline.fetchDetailFailed'))
  }
  loading.value = false
}

// 自动轮询：如果流水线还在运行中，每5秒刷新一次
function startPolling() {
  if (pollTimer) return
  const status = detail.value.status
  if (isActiveStatus(status)) {
    pollTimer = setInterval(() => {
      loadDetail()
    }, 5000)
  }
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function handleVisibilityChange() {
  if (document.hidden) {
    stopPolling()
    stopExecPolling()
    if (healthTimer) { clearInterval(healthTimer); healthTimer = null }
    if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null }
  } else {
    startPolling()
    startHealthPolling()
    if (!elapsedTimer) elapsedTimer = setInterval(tickElapsed, 1000)
  }
}

onMounted(async () => {
  await loadDetail()
  startPolling()
  loadHealth()
  startHealthPolling()
  tickElapsed()
  elapsedTimer = setInterval(tickElapsed, 1000)
  document.addEventListener('visibilitychange', handleVisibilityChange)
})

// 同路由不同记录跳转时先清理全部定时器，再加载并按新状态重建轮询
watch(() => route.params.id, () => {
  stopPolling()
  stopExecPolling()
  if (healthTimer) { clearInterval(healthTimer); healthTimer = null }
  if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null }
  loadDetail()
})

// 运行日志增长时自动滚到底部
watch(() => detail.value.stage_logs, scrollLogToBottom, { deep: true })

onUnmounted(() => {
  stopPolling()
  stopExecPolling()
  if (healthTimer) {
    clearInterval(healthTimer)
    healthTimer = null
  }
  if (elapsedTimer) {
    clearInterval(elapsedTimer)
    elapsedTimer = null
  }
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})

async function handleCancel() {
  if (!detail.value || !detail.value.id || cancelling.value) return
  try {
    await ElMessageBox.confirm(t('pipeline.cancelRunConfirm'), t('common.tips'), {
      confirmButtonText: t('common.confirm'),
      cancelButtonText: t('common.cancel'),
      type: 'warning',
    })
  } catch (e) {
    return
  }
  cancelling.value = true
  try {
    await cancelPipelineRun(detail.value.id)
    ElMessage.success(t('pipeline.cancelRunSuccess'))
    await loadDetail()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || t('pipeline.cancelRunFailed'))
  } finally {
    cancelling.value = false
  }
}

async function handleRetry() {
  if (!detail.value || !detail.value.id) {
    ElMessage.error(t('pipeline.detailIdMissing'))
    return
  }
  try {
    const confirmMsg = detail.value.status === 'completed'
      ? t('pipeline.rerunConfirmCompleted')
      : t('pipeline.rerunConfirm')
    await ElMessageBox.confirm(confirmMsg, t('common.tips'), {
      confirmButtonText: t('common.confirm'),
      cancelButtonText: t('common.cancel'),
      type: 'warning',
    })
  } catch (e) {
    return
  }
  rerunning.value = true
  try {
    await retryPipelineRun(detail.value.id)
    ElMessage.success(t('pipeline.rerunSuccess'))
    await loadDetail()
    startPolling() // 重新运行后恢复进度轮询
  } catch (e) {
    const msg = e?.response?.data?.detail || ''
    if (msg) {
      ElMessage.error(msg)
    } else {
      ElMessage.error(t('pipeline.rerunFailed'))
    }
  }
  rerunning.value = false
}

// 当状态变化时，停止或重新启动轮询
watch(() => detail.value.status, (newStatus) => {
  stopPolling()
  if (isActiveStatus(newStatus)) {
    startPolling()
  }
  startHealthPolling()
})
</script>

<style scoped>
.pipeline-detail { padding: 20px; }
.page-header { display: flex; align-items: center; gap: 16px; margin-bottom: 20px; }
.progress-section { margin-bottom: 24px; }
.stage-info { color: #909399; font-size: 14px; }
.text-content { white-space: pre-wrap; word-break: break-all; max-height: 200px; overflow-y: auto; }
.error-content { color: #f56c6c; white-space: pre-wrap; word-break: break-all; }

/* 第四层：自包含卡片样式 */
.md-content { max-height: 520px; overflow-y: auto; background: #fafafa; border: 1px solid #ebeef5; border-radius: 6px; padding: 16px 20px; font-size: 13px; line-height: 1.7; color: #303133; word-break: break-word; }
.md-content .md-h { margin: 14px 0 8px; font-weight: 600; color: #1f2d3d; line-height: 1.4; }
.md-content .md-h:first-child { margin-top: 0; }
.md-content .md-h1 { font-size: 19px; border-bottom: 1px solid #ebeef5; padding-bottom: 6px; }
.md-content .md-h2 { font-size: 16px; border-bottom: 1px solid #ebeef5; padding-bottom: 5px; }
.md-content .md-h3 { font-size: 14px; }
.md-content .md-h4 { font-size: 13px; color: #606266; }
.md-content .md-p { margin: 8px 0; }
.md-content .md-ul, .md-content .md-ol { margin: 8px 0; padding-left: 24px; }
.md-content .md-ul li, .md-content .md-ol li { margin: 4px 0; }
.md-content .md-code { background: #2d2d2d; color: #f8f8f2; border-radius: 6px; padding: 12px 14px; overflow-x: auto; font-size: 12.5px; line-height: 1.6; margin: 10px 0; }
.md-content .md-code code { font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace; white-space: pre; }
.md-content .md-inline-code { background: #eef0f3; color: #c7254e; border-radius: 3px; padding: 1px 5px; font-family: 'SFMono-Regular', Consolas, monospace; font-size: 12px; }
.md-content .md-table { border-collapse: collapse; width: 100%; margin: 10px 0; font-size: 12.5px; }
.md-content .md-table th, .md-content .md-table td { border: 1px solid #ebeef5; padding: 6px 10px; text-align: left; }
.md-content .md-table th { background: #f5f7fa; font-weight: 600; color: #1f2d3d; }
.md-content .md-table tr:nth-child(even) td { background: #fcfcfd; }
.md-content .md-quote { border-left: 3px solid #dcdfe6; margin: 10px 0; padding: 4px 14px; color: #606266; background: #f5f7fa; }
.md-content .md-hr { border: none; border-top: 1px solid #ebeef5; margin: 14px 0; }
.md-content a { color: #409eff; text-decoration: none; }
.md-content a:hover { text-decoration: underline; }
.steps-content { white-space: pre-wrap; word-break: break-all; padding: 8px 12px; background: #f5f7fa; border-radius: 4px; font-size: 13px; line-height: 1.6; }
.cfg-pair { margin: 0 12px; }
.muted { color: #909399; font-size: 12px; }
.token-total { margin-top: 12px; text-align: right; font-size: 13px; color: #606266; }

.progress-row { display: flex; align-items: center; gap: 16px; margin: 10px 0 4px; }
.progress-bar { flex: 1; }
.elapsed { color: #909399; font-size: 13px; white-space: nowrap; }
.step-active { color: #409eff; font-weight: 600; }
.spin { animation: spin 1s linear infinite; vertical-align: middle; }
@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }

.health-banner { display: flex; align-items: center; gap: 20px; flex-wrap: wrap; margin-top: 12px; padding: 8px 12px; border-radius: 6px; font-size: 13px; }
.hb-ok { background: #f0f9eb; color: #67c23a; }
.hb-bad { background: #fef0f0; color: #f56c6c; }
.hb-item b.ok { color: #67c23a; }
.hb-item b.bad { color: #f56c6c; }
.hb-warn { color: #e6a23c; font-weight: 600; }

.log-panel { background: #1e1e1e; color: #d4d4d4; font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 13px; line-height: 1.6; padding: 12px; border-radius: 6px; max-height: 320px; overflow-y: auto; white-space: pre-wrap; word-break: break-all; }
.log-line { margin-bottom: 2px; }
.log-ts { color: #6a9955; margin-right: 6px; }
.log-info .log-msg { color: #d4d4d4; }
.log-success .log-msg { color: #4ec9b0; }
.log-warning .log-msg { color: #e6a23c; }
.log-error .log-msg { color: #f56c6c; }
</style>
