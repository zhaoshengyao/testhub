<template>
  <div class="pipeline-list">
    <div class="page-header">
      <h2>{{ $t('pipeline.pipelineList') }}</h2>
      <el-button type="primary" @click="showCreateDialog">
        <el-icon><Plus /></el-icon>
        {{ $t('pipeline.createPipeline') }}
      </el-button>
    </div>

    <div class="filter-bar">
      <el-input
        v-model="searchQuery"
        :placeholder="$t('pipeline.searchPlaceholder')"
        clearable
        prefix-icon="Search"
        style="width: 300px"
        @clear="loadRuns"
        @keyup.enter="loadRuns"
      />
      <el-select
        v-model="statusFilter"
        :placeholder="$t('pipeline.statusFilter')"
        clearable
        style="width: 180px; margin-left: 12px"
        @change="loadRuns"
      >
        <el-option label="已创建" value="created" />
        <el-option label="需求分析中" value="analyzing" />
        <el-option label="写入用例中" value="writing_cases" />
        <el-option label="浏览器探索中" value="browser_exploring" />
        <el-option label="评审中" value="reviewing" />
        <el-option label="已完成" value="completed" />
        <el-option label="失败" value="failed" />
      </el-select>
    </div>

    <el-table :data="runs" v-loading="loading" stripe>
      <el-table-column prop="name" :label="$t('pipeline.name')" min-width="180" show-overflow-tooltip />
      <el-table-column prop="project_name" :label="$t('pipeline.project')" min-width="140" show-overflow-tooltip />
      <el-table-column prop="source" :label="$t('pipeline.source')" width="120">
        <template #default="{ row }">
          <el-tag :type="row.source === 'text' ? 'primary' : 'warning'" size="small">
            {{ row.source === 'text' ? $t('pipeline.sourceText') : $t('pipeline.sourceAiRecognition') }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="status" :label="$t('pipeline.status')" width="130">
        <template #default="{ row }">
          <el-tag :type="statusTagType(row.status)" size="small">
            {{ statusLabel(row.status) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="progress" :label="$t('pipeline.progress')" width="100">
        <template #default="{ row }">
          <el-progress :percentage="row.progress" :status="progressStatus(row.status)" :stroke-width="6" />
        </template>
      </el-table-column>
      <el-table-column prop="created_by" :label="$t('pipeline.createdBy')" width="120">
        <template #default="{ row }">
          {{ row.created_by?.username || '-' }}
        </template>
      </el-table-column>
      <el-table-column prop="created_at" :label="$t('pipeline.createdAt')" width="180">
        <template #default="{ row }">
          {{ formatDate(row.created_at) }}
        </template>
      </el-table-column>
      <el-table-column :label="$t('pipeline.actions')" width="200" fixed="right">
        <template #default="{ row }">
          <el-button type="primary" link size="small" @click="viewDetail(row)">
            {{ $t('pipeline.viewDetail') }}
          </el-button>
          <el-button
            v-if="row.status === 'failed' || row.status === 'created' || row.status === 'completed'"
            type="warning" link size="small" @click="handleRetry(row)"
          >
            {{ $t('pipeline.rerun') }}
          </el-button>
          <el-button type="danger" link size="small" @click="handleDelete(row)">
            {{ $t('pipeline.delete') }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 创建流水线对话框 -->
    <el-dialog
      v-model="createDialogVisible"
      :title="$t('pipeline.createPipeline')"
      width="600px"
      destroy-on-close
    >
      <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-width="120px">
        <el-form-item :label="$t('pipeline.pipelineName')" prop="name">
          <el-input v-model="createForm.name" :placeholder="$t('pipeline.pipelineNamePlaceholder')" />
        </el-form-item>
        <el-form-item :label="$t('pipeline.selectProject')" prop="project_id">
          <el-select v-model="createForm.project_id" :placeholder="$t('pipeline.selectProjectPlaceholder')" filterable style="width: 100%">
            <ProjectOptions :projects="projects" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('pipeline.requirementSource')" prop="source">
          <el-radio-group v-model="createForm.source">
            <el-radio value="text">{{ $t('pipeline.sourceText') }}</el-radio>
            <el-radio value="ai_recognition">{{ $t('pipeline.sourceAiRecognition') }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item
          v-if="createForm.source === 'text'"
          :label="$t('pipeline.requirementText')"
          prop="requirement_text"
        >
          <el-input
            v-model="createForm.requirement_text"
            type="textarea"
            :rows="6"
            :placeholder="$t('pipeline.requirementTextPlaceholder')"
          />
          <div v-if="docRecognized" style="color: #67c23a; font-size: 12px; margin-top: 4px">{{ $t('pipeline.filledFromDoc') }}</div>
        </el-form-item>
        <el-form-item
          v-if="createForm.source === 'text'"
          :label="$t('pipeline.requirementDoc')"
        >
          <div style="display: flex; align-items: center; gap: 12px; width: 100%">
            <el-input
              :model-value="documentFileName"
              :placeholder="$t('pipeline.requirementDocPlaceholder')"
              readonly
              style="flex: 1"
            />
            <el-upload
              action="#"
              :auto-upload="false"
              :show-file-list="false"
              :on-change="onDocumentChange"
              :disabled="recognizing"
            >
              <el-button>{{ $t('pipeline.selectDoc') }}</el-button>
            </el-upload>
            <el-button
              type="primary"
              :loading="recognizing"
              :disabled="!documentFile"
              @click="recognizeDocument"
            >{{ $t('pipeline.recognizeDoc') }}</el-button>
          </div>
          <div style="color: #909399; font-size: 12px; margin-top: 4px">{{ $t('pipeline.requirementDocTip') }}</div>
        </el-form-item>
        <el-form-item
          v-if="createForm.source === 'ai_recognition'"
          :label="$t('pipeline.targetUrl')"
          prop="target_url"
        >
          <el-input v-model="createForm.target_url" :placeholder="$t('pipeline.targetUrlPlaceholder')" />
        </el-form-item>
        <el-form-item :label="$t('pipeline.aiInstruction')">
          <el-input
            v-model="createForm.ai_instruction"
            type="textarea"
            :rows="3"
            :placeholder="$t('pipeline.aiInstructionPlaceholder')"
          />
        </el-form-item>
        <el-form-item :label="$t('pipeline.autoReview')">
          <el-switch v-model="createForm.auto_review" />
          <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.autoReviewDesc') }}</span>
        </el-form-item>

        <!-- 接口扫描（Phase 2） -->
        <el-divider content-position="left">{{ $t('pipeline.interfaceScan') }}</el-divider>
        <el-form-item :label="$t('pipeline.enableInterfaceScan')">
          <el-switch v-model="createForm.api_scan_enabled" />
          <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.interfaceScanDesc') }}</span>
        </el-form-item>
        <template v-if="createForm.api_scan_enabled">
          <el-form-item :label="$t('pipeline.selectApiProject')" prop="api_project_id">
            <el-select v-model="createForm.api_project_id" :placeholder="$t('pipeline.selectApiProjectPlaceholder')" filterable style="width: 100%">
              <ProjectOptions :projects="apiProjects" />
            </el-select>
          </el-form-item>

          <!-- 采集策略：两个入口分开（全量扫描 / Swagger 导入） -->
          <el-form-item :label="$t('pipeline.scanStrategy')">
            <el-radio-group v-model="createForm.api_strategy">
              <el-radio value="crawl">{{ $t('pipeline.scanStrategyCrawl') }}</el-radio>
              <el-radio value="swagger">{{ $t('pipeline.scanStrategySwagger') }}</el-radio>
            </el-radio-group>
            <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.scanStrategyDesc') }}</span>
          </el-form-item>

          <!-- 入口 A：全量扫描（浏览器抓包） -->
          <template v-if="createForm.api_strategy === 'crawl'">
            <el-form-item :label="$t('pipeline.scanTargetUrl')">
              <el-input v-model="createForm.target_url" :placeholder="$t('pipeline.scanTargetUrlPlaceholder')" />
            </el-form-item>
            <el-form-item :label="$t('pipeline.loginAccount')">
              <el-input v-model="createForm.api_account" :placeholder="$t('pipeline.loginAccount')" style="width: 48%; margin-right: 4%" />
              <el-input v-model="createForm.api_password" type="password" show-password :placeholder="$t('pipeline.loginPassword')" style="width: 48%" />
            </el-form-item>
            <el-form-item :label="$t('pipeline.loginSelectors')">
              <div style="width: 100%">
                <div style="display: flex; gap: 8px">
                  <el-input v-model="createForm.api_username_sel" :placeholder="$t('pipeline.usernameSelectorPlaceholder')" style="flex: 1" />
                  <el-input v-model="createForm.api_password_sel" :placeholder="$t('pipeline.passwordSelectorPlaceholder')" style="flex: 1" />
                  <el-input v-model="createForm.api_submit_sel" :placeholder="$t('pipeline.submitSelectorPlaceholder')" style="flex: 1" />
                </div>
                <div style="color: #909399; font-size: 12px; margin-top: 4px">{{ $t('pipeline.loginSelectorsTip') }}</div>
              </div>
            </el-form-item>
            <el-form-item :label="$t('pipeline.reuseStorageState')">
              <el-switch v-model="createForm.reuse_storage_state" />
              <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.reuseStorageStateDesc') }}</span>
            </el-form-item>
            <el-form-item :label="$t('pipeline.scanMode')">
              <el-radio-group v-model="createForm.api_mode">
                <el-radio value="crawl">{{ $t('pipeline.scanModeCrawl') }}</el-radio>
                <el-radio value="ai">{{ $t('pipeline.scanModeAi') }}</el-radio>
              </el-radio-group>
              <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.scanModeDesc') }}</span>
            </el-form-item>
            <el-form-item v-if="createForm.api_mode === 'ai'" :label="$t('pipeline.exploreGoal')">
              <el-input v-model="createForm.api_goal" type="textarea" :rows="3"
                        :placeholder="$t('pipeline.exploreGoalPlaceholder')" />
            </el-form-item>
            <el-form-item :label="$t('pipeline.scanDomains')">
              <el-input v-model="createForm.api_domains" :placeholder="$t('pipeline.scanDomainsPlaceholder')" />
            </el-form-item>
          </template>

          <!-- 入口 B：Swagger / OpenAPI 规范导入（与全量扫描入口分开） -->
          <template v-if="createForm.api_strategy === 'swagger'">
            <el-form-item :label="$t('pipeline.swaggerUrl')">
              <el-input v-model="createForm.swagger_url" :placeholder="$t('pipeline.swaggerUrlPlaceholder')" style="width: 76%" />
              <el-button style="margin-left: 8px" :loading="discovering" @click="handleDiscoverSwagger">
                {{ $t('pipeline.swaggerDiscover') }}
              </el-button>
            </el-form-item>
            <el-form-item :label="$t('pipeline.swaggerTip')">
              <span style="color: #909399; font-size: 13px">{{ $t('pipeline.swaggerTipDesc') }}</span>
            </el-form-item>
          </template>
        </template>

        <!-- UI 自动化用例生成（方案A 轻量映射） -->
        <el-divider content-position="left">{{ $t('pipeline.uiAutomation') }}</el-divider>
        <el-form-item :label="$t('pipeline.enableUiAutomation')">
          <el-switch v-model="createForm.ui_automation_enabled" />
          <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.uiAutomationDesc') }}</span>
        </el-form-item>
        <el-form-item v-if="createForm.ui_automation_enabled" :label="$t('pipeline.selectUiProject')" prop="ui_project_id">
          <el-select v-model="createForm.ui_project_id" :placeholder="$t('pipeline.selectUiProjectPlaceholder')" filterable style="width: 100%">
            <ProjectOptions :projects="projects" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="submitting" @click="handleCreate">{{ $t('pipeline.submit') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { getPipelineRuns, createPipelineRun, deletePipelineRun, retryPipelineRun, discoverSwagger } from '@/api/pipeline'
import { getProjects } from '@/api/projects'
import request from '@/utils/api'
import { getApiProjects } from '@/api/api-testing'
import ProjectOptions from '@/components/ProjectOptions.vue'

const router = useRouter()
const { t } = useI18n()

const runs = ref([])
const loading = ref(false)
const searchQuery = ref('')
const statusFilter = ref('')
const createDialogVisible = ref(false)
const submitting = ref(false)
const discovering = ref(false)
const createFormRef = ref(null)
const projects = ref([])
const apiProjects = ref([])

const createForm = reactive({
  name: '',
  project_id: '',
  source: 'text',
  requirement_text: '',
  target_url: '',
  ai_instruction: '',
  auto_review: true,
  api_scan_enabled: false,
  api_project_id: '',
  api_strategy: 'crawl',
  api_account: '',
  api_password: '',
  api_username_sel: '',
  api_password_sel: '',
  api_submit_sel: '',
  reuse_storage_state: false,
  api_mode: 'crawl',
  api_goal: '',
  api_domains: '',
  swagger_url: '',
  ui_automation_enabled: false,
  ui_project_id: '',
})

// 文本需求 - 文档识别（复用 requirement_analysis 文档解析链路）
const documentFile = ref(null)
const documentFileName = ref('')
const recognizing = ref(false)
const docRecognized = ref(false)

const createRules = computed(() => ({
  name: [{ required: true, message: t('pipeline.pipelineNameRequired'), trigger: 'blur' }],
  project_id: [{ required: true, message: t('pipeline.selectProjectRequired'), trigger: 'change' }],
  source: [{ required: true, message: t('pipeline.requirementSourceRequired'), trigger: 'change' }],
  requirement_text: [{
    required: createForm.source === 'text' && !docRecognized.value,
    message: t('pipeline.requirementTextRequired'),
    trigger: 'blur',
  }],
  target_url: [{
    required: createForm.source === 'ai_recognition',
    message: t('pipeline.targetUrlRequired'),
    trigger: 'blur',
  }],
}))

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

async function loadRuns() {
  loading.value = true
  try {
    const params = {}
    if (searchQuery.value) params.search = searchQuery.value
    if (statusFilter.value) params.status = statusFilter.value
    const res = await getPipelineRuns(params)
    runs.value = res.data?.results || res.data || []
  } catch (e) {
    ElMessage.error(t('pipeline.fetchListFailed'))
  }
  loading.value = false
}

async function loadProjects() {
  try {
    const res = await getProjects()
    projects.value = res.data?.results || res.data || []
  } catch (e) {
    // silent - projects load is not critical for list view
  }
}

async function loadApiProjects() {
  try {
    const res = await getApiProjects()
    apiProjects.value = res.data?.results || res.data || []
  } catch (e) {
    // silent - api projects load is not critical
  }
}

function showCreateDialog() {
  Object.assign(createForm, {
    name: '', project_id: '', source: 'text', requirement_text: '', target_url: '',
    ai_instruction: t('pipeline.defaultAiInstruction'), auto_review: true,
    api_scan_enabled: false, api_project_id: '', api_strategy: 'crawl', api_account: '', api_password: '',
    api_username_sel: '', api_password_sel: '', api_submit_sel: '',
    reuse_storage_state: false, api_mode: 'crawl', api_goal: '', api_domains: '', swagger_url: '',
    ui_automation_enabled: false, ui_project_id: '',
  })
  documentFile.value = null
  documentFileName.value = ''
  docRecognized.value = false
  createDialogVisible.value = true
}

// 选择文档（el-upload on-change：file.raw 为原生 File）
function onDocumentChange(uploadFile) {
  const f = uploadFile?.raw || (uploadFile instanceof File ? uploadFile : null)
  if (!f) return
  documentFile.value = f
  documentFileName.value = f.name
}

// 上传并识别文档文本，填入需求文本
async function recognizeDocument() {
  if (!documentFile.value) {
    ElMessage.error(t('pipeline.selectDocFirst'))
    return
  }
  recognizing.value = true
  try {
    const formData = new FormData()
    formData.append('title', documentFileName.value || 'pipeline-requirement')
    formData.append('file', documentFile.value)
    if (createForm.project_id) {
      formData.append('project', Number(createForm.project_id))
    }
    ElMessage.info(t('pipeline.extractingContent'))
    const uploadResp = await request({
      url: '/requirement-analysis/documents/',
      method: 'post',
      data: formData,
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    const docId = uploadResp?.data?.id
    if (!docId) {
      ElMessage.error(t('pipeline.documentProcessingFailed'))
      return
    }
    const extractResp = await request({
      url: `/requirement-analysis/documents/${docId}/extract_text/`,
      method: 'get',
    })
    const extracted = extractResp?.data?.extracted_text
    if (!extracted || !extracted.trim()) {
      ElMessage.error(t('pipeline.extractionFailed'))
      return
    }
    createForm.requirement_text = extracted
    docRecognized.value = true
    ElMessage.success(t('pipeline.recognizeSuccess'))
  } catch (e) {
    console.error('文档识别失败', e)
    ElMessage.error(t('pipeline.documentProcessingFailed') + ': ' + (e?.response?.data?.error || e?.message))
  } finally {
    recognizing.value = false
  }
}


    async function handleDiscoverSwagger() {
  if (!createForm.swagger_url) {
    ElMessage.warning(t('pipeline.swaggerUrlRequired'))
    return
  }
  discovering.value = true
  try {
    const res = await discoverSwagger(createForm.swagger_url)
    const d = res.data || res
    if (d.swagger_url) {
      createForm.swagger_url = d.swagger_url
    }
    ElMessage.success(t('pipeline.swaggerDiscoverSuccess', { count: d.path_count || 0 }))
  } catch (e) {
    ElMessage.error(t('pipeline.swaggerDiscoverFailed'))
  }
  discovering.value = false
}

async function handleCreate() {
  const formEl = createFormRef.value
  if (!formEl) return
  await formEl.validate()
  if (createForm.api_scan_enabled && !createForm.api_project_id) {
    ElMessage.error(t('pipeline.selectApiProjectRequired'))
    submitting.value = false
    return
  }
  if (createForm.api_scan_enabled && createForm.api_strategy === 'swagger' && !createForm.swagger_url) {
    ElMessage.error(t('pipeline.swaggerUrlRequired'))
    submitting.value = false
    return
  }
  if (createForm.ui_automation_enabled && !createForm.ui_project_id) {
    ElMessage.error(t('pipeline.selectUiProjectRequired'))
    submitting.value = false
    return
  }
  submitting.value = true
  try {
    const data = {
      name: createForm.name,
      project_id: Number(createForm.project_id),
      source: createForm.source,
      requirement_text: createForm.requirement_text,
      target_url: createForm.target_url,
      ai_instruction: createForm.ai_instruction,
      auto_review: createForm.auto_review,
    }
    if (createForm.api_scan_enabled) {
      const isSwagger = createForm.api_strategy === 'swagger'
      const scan = {
        enabled: true,
        api_project_id: Number(createForm.api_project_id),
        target_url: createForm.target_url,
        explore_mode: createForm.api_mode === 'ai' ? 'ai_explore' : 'manual',
        goal: createForm.api_mode === 'ai' ? (createForm.api_goal || '') : '',
        domains: createForm.api_domains
          ? createForm.api_domains.split(',').map(s => s.trim()).filter(Boolean)
          : [],
        reuse_storage_state: createForm.reuse_storage_state,
      }
      if (isSwagger) {
        // 入口 B：Swagger / OpenAPI 规范导入（与全量扫描入口分开）
        scan.strategy = 'swagger'
        scan.swagger_url = createForm.swagger_url
      } else {
        // 入口 A：全量扫描（浏览器抓包），凭据仅运行时透传不落库
        scan.strategy = createForm.api_mode === 'ai' ? 'ai_explore' : 'manual'
        scan.account = createForm.api_account
        scan.password = createForm.api_password
        // 登录选择器（可选）：精确定位登录表单元素，空值不传
        if (createForm.api_username_sel) scan.username_sel = createForm.api_username_sel.trim()
        if (createForm.api_password_sel) scan.password_sel = createForm.api_password_sel.trim()
        if (createForm.api_submit_sel) scan.submit_sel = createForm.api_submit_sel.trim()
      }
      data.api_scan = scan
    }
    if (createForm.ui_automation_enabled) {
      data.ui_automation = {
        enabled: true,
        ui_project_id: Number(createForm.ui_project_id),
      }
    }
    await createPipelineRun(data)
    ElMessage.success(t('pipeline.createSuccess'))
    createDialogVisible.value = false
    loadRuns()
  } catch (e) {
    ElMessage.error(t('pipeline.createFailed'))
  }
  submitting.value = false
}

function viewDetail(row) {
  if (!row || !row.id) {
    ElMessage.error(t('pipeline.rowIdMissing'))
    return
  }
  router.push({ name: 'PipelineDetail', params: { id: row.id } })
}

async function handleDelete(row) {
  try {
    await ElMessageBox.confirm(t('pipeline.deleteConfirm'), t('common.tips'), {
      confirmButtonText: t('common.confirm'),
      cancelButtonText: t('common.cancel'),
      type: 'warning',
    })
    await deletePipelineRun(row.id)
    ElMessage.success(t('pipeline.deleteSuccess'))
    loadRuns()
  } catch (e) {
    if (e !== 'cancel') {
      ElMessage.error(t('pipeline.deleteFailed'))
    }
  }
}

async function handleRetry(row) {
  if (!row || !row.id) {
    ElMessage.error(t('pipeline.rowIdMissing'))
    return
  }
  try {
    const confirmMsg = row.status === 'completed'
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
  try {
    await retryPipelineRun(row.id)
    ElMessage.success(t('pipeline.rerunSuccess'))
    loadRuns()
    startListPolling() // 重新运行后恢复进度轮询
  } catch (e) {
    const msg = e?.response?.data?.detail || ''
    if (msg) {
      ElMessage.error(msg)
    } else {
      ElMessage.error(t('pipeline.rerunFailed'))
    }
  }
}

// 列表页条件轮询：存在运行中任务时每 5 秒刷新，全部终态后停止（P2-1）
let pollTimer = null

function startListPolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    const hasRunning = runs.value.some(r =>
      ['created', 'analyzing', 'writing_cases', 'reviewing', 'api_scanning', 'api_importing', 'api_analyzing', 'generating_ui_cases'].includes(r.status)
    )
    if (hasRunning) {
      loadRuns()
    } else {
      stopListPolling()
    }
  }, 5000)
}

function stopListPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

onMounted(() => {
  loadRuns()
  loadProjects()
  loadApiProjects()
  startListPolling()
})

onUnmounted(() => {
  stopListPolling()
})
</script>

<style scoped>
.pipeline-list { padding: 20px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
.filter-bar { margin-bottom: 16px; display: flex; }
</style>
