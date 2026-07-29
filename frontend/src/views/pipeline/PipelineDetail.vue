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
    </div>

    <!-- 进度条 -->
    <div class="progress-section" v-if="detail.status !== 'created'">
      <el-progress
        :percentage="detail.progress"
        :status="progressStatus(detail.status)"
        :stroke-width="12"
        :text-inside="true"
        style="margin-bottom: 20px"
      />
      <p class="stage-info" v-if="detail.current_stage">
        {{ $t('pipeline.currentStage') }}：{{ detail.current_stage }}
      </p>
    </div>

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

    <!-- 输入配置卡片 -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="detail.input_config">
      <template #header>
        <span>{{ $t('pipeline.inputConfig') }}</span>
      </template>
      <el-descriptions :column="1" border>
        <el-descriptions-item label="需求来源">
          <el-tag size="small">{{ detail.input_config.source === 'text' ? $t('pipeline.sourceText') : $t('pipeline.sourceAiRecognition') }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="需求文本" v-if="detail.input_config.requirement_text">
          <div class="text-content">{{ detail.input_config.requirement_text }}</div>
        </el-descriptions-item>
        <el-descriptions-item label="目标 URL" v-if="detail.input_config.target_url">
          <el-link type="primary" :href="detail.input_config.target_url" target="_blank">{{ detail.input_config.target_url }}</el-link>
        </el-descriptions-item>
        <el-descriptions-item label="AI 指令" v-if="detail.input_config.ai_instruction">
          <div class="text-content">{{ detail.input_config.ai_instruction }}</div>
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- 运行选项卡片 -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="detail.options">
      <template #header>
        <span>{{ $t('pipeline.options') }}</span>
      </template>
      <el-descriptions :column="1" border>
        <el-descriptions-item label="自动评审">
          <el-tag :type="detail.options.auto_review ? 'success' : 'info'" size="small">
            {{ detail.options.auto_review ? '是' : '否' }}
          </el-tag>
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- 执行产物卡片 -->
    <el-card shadow="hover" style="margin-bottom: 20px" v-if="detail.artifacts && hasArtifacts">
      <template #header>
        <span>{{ $t('pipeline.artifacts') }}</span>
      </template>
      <el-descriptions :column="1" border>
        <el-descriptions-item label="需求任务 ID" v-if="detail.artifacts.requirement_task_id">
          {{ detail.artifacts.requirement_task_id }}
        </el-descriptions-item>
        <el-descriptions-item label="测试用例 IDs" v-if="detail.artifacts.testcase_ids?.length">
          <div class="id-list">
            <el-tag v-for="id in detail.artifacts.testcase_ids" :key="id" size="small" style="margin: 2px 4px">
              {{ id }}
            </el-tag>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="评审 ID" v-if="detail.artifacts.review_id">
          {{ detail.artifacts.review_id }}
        </el-descriptions-item>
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
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { getPipelineRunDetail } from '@/api/pipeline'
import { executeCollectionAndReport, getTestExecution } from '@/api/api-testing'
import { safeOpenUrl } from '@/utils/safeOpen'

const router = useRouter()
const route = useRoute()
const { t } = useI18n()

const detail = ref({})
const loading = ref(false)
const executing = ref(false)
let pollTimer = null
let execPollTimer = null

const statusMap = {
  created: t('pipeline.statusCreated'),
  analyzing: t('pipeline.statusAnalyzing'),
  writing_cases: t('pipeline.statusWritingCases'),
  reviewing: t('pipeline.statusReviewing'),
  api_scanning: t('pipeline.statusApiScanning'),
  api_importing: t('pipeline.statusApiImporting'),
  api_analyzing: t('pipeline.statusApiAnalyzing'),
  completed: t('pipeline.statusCompleted'),
  failed: t('pipeline.statusFailed'),
}

function statusLabel(status) {
  return statusMap[status] || status
}

function statusTagType(status) {
  const map = {
    created: 'info', analyzing: 'warning', writing_cases: 'warning', reviewing: 'warning',
    api_scanning: 'warning', api_importing: 'warning', api_analyzing: 'warning',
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

const hasArtifacts = computed(() => {
  const a = detail.value.artifacts
  return a && (a.requirement_task_id || (a.testcase_ids && a.testcase_ids.length) || a.review_id || a.api_collection_id)
})

const apiDeepLink = computed(() => {
  const a = detail.value.artifacts
  const scan = detail.value.input_config?.api_scan
  if (!a?.api_collection_id || !scan?.api_project_id) return ''
  return `/api-testing/interfaces?projectId=${scan.api_project_id}&collectionId=${a.api_collection_id}`
})

async function runAndReport() {
  const collectionId = detail.value.artifacts?.api_collection_id
  if (!collectionId) return
  executing.value = true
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
  execPollTimer = setInterval(async () => {
    try {
      const res = await getTestExecution(executionId)
      const data = res.data || res
      if (['COMPLETED', 'FAILED', 'CANCELLED'].includes(data.status)) {
        clearInterval(execPollTimer)
        execPollTimer = null
        executing.value = false
        if (data.report_url) {
          safeOpenUrl(data.report_url)
          ElMessage.success(t('pipeline.executeReportSuccess', {
            passed: data.passed_requests, failed: data.failed_requests,
          }))
        } else if (data.status === 'FAILED') {
          ElMessage.error(t('pipeline.executeReportFailed'))
        } else {
          ElMessage.warning(t('pipeline.executeReportNoAllure'))
        }
      }
    } catch (e) {
      clearInterval(execPollTimer)
      execPollTimer = null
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
  try {
    const id = route.params.id
    const res = await getPipelineRunDetail(id)
    detail.value = res.data || res
  } catch (e) {
    ElMessage.error(t('pipeline.fetchDetailFailed'))
  }
  loading.value = false
}

// 自动轮询：如果流水线还在运行中，每5秒刷新一次
function startPolling() {
  const status = detail.value.status
  if (['created', 'analyzing', 'writing_cases', 'reviewing', 'api_scanning', 'api_importing', 'api_analyzing'].includes(status)) {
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

onMounted(async () => {
  await loadDetail()
  startPolling()
})

// 同路由不同记录跳转时重新加载详情
watch(() => route.params.id, () => {
  loadDetail()
})

onUnmounted(() => {
  stopPolling()
  stopExecPolling()
})

// 当状态变化时，停止或重新启动轮询
watch(() => detail.value.status, (newStatus) => {
  stopPolling()
  if (['created', 'analyzing', 'writing_cases', 'reviewing', 'api_scanning', 'api_importing', 'api_analyzing'].includes(newStatus)) {
    startPolling()
  }
})
</script>

<style scoped>
.pipeline-detail { padding: 20px; }
.page-header { display: flex; align-items: center; gap: 16px; margin-bottom: 20px; }
.progress-section { margin-bottom: 24px; }
.stage-info { color: #909399; font-size: 14px; }
.text-content { white-space: pre-wrap; word-break: break-all; max-height: 200px; overflow-y: auto; }
.error-content { color: #f56c6c; white-space: pre-wrap; word-break: break-all; }
.id-list { display: flex; flex-wrap: wrap; }
</style>
