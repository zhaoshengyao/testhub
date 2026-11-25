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
        <el-option label="生成 UI 用例中" value="generating_ui_cases" />
        <el-option label="接口分析中" value="api_analyzing" />
        <el-option label="评审中" value="reviewing" />
        <el-option label="已完成" value="completed" />
        <el-option label="失败" value="failed" />
      </el-select>
    </div>

    <el-table :data="runs" v-loading="loading" stripe>
      <el-table-column prop="name" :label="$t('pipeline.name')" min-width="180" show-overflow-tooltip />
      <el-table-column prop="project_name" :label="$t('pipeline.project')" min-width="140" show-overflow-tooltip />
      <el-table-column prop="source" :label="$t('pipeline.source')" width="190">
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
      <el-table-column :label="$t('pipeline.actions')" width="260" fixed="right">
        <template #default="{ row }">
          <el-button type="primary" link size="small" @click="viewDetail(row)">
            {{ $t('pipeline.viewDetail') }}
          </el-button>
          <el-button
            v-if="row.status === 'failed' || row.status === 'created' || row.status === 'completed'"
            type="success" link size="small" @click="openEditDialog(row)"
          >
            {{ $t('pipeline.edit') }}
          </el-button>
          <el-button
            v-if="row.status === 'failed' || row.status === 'created' || row.status === 'completed'"
            type="warning" link size="small" :loading="isRowPending(row.id)" :disabled="isRowPending(row.id)" @click="handleRetry(row)"
          >
            {{ $t('pipeline.rerun') }}
          </el-button>
          <el-button type="danger" link size="small" :loading="isRowPending(row.id)" :disabled="isRowPending(row.id)" @click="handleDelete(row)">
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
      <PipelineRunForm
        v-if="createDialogVisible"
        ref="createFormComp"
        v-model="createForm"
        :projects="projects"
        :api-projects="apiProjects"
        @submit="handleCreate"
      />
      <template #footer>
        <el-button @click="createDialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="submitting" @click="submitCreate">{{ $t('pipeline.submit') }}</el-button>
      </template>
    </el-dialog>

    <!-- 编辑流水线对话框（仅终态可见按钮；后端同样校验） -->
    <el-dialog
      v-model="editDialogVisible"
      :title="$t('pipeline.editPipeline')"
      width="600px"
      destroy-on-close
    >
      <div v-if="editLoading" style="padding: 20px; text-align: center">
        <el-icon class="is-loading" style="font-size: 24px"><Loading /></el-icon>
      </div>
      <PipelineRunForm
        v-if="editDialogVisible && !editLoading"
        ref="editFormComp"
        v-model="editForm"
        :projects="projects"
        :api-projects="apiProjects"
        @submit="handleEdit"
      />
      <template #footer>
        <el-button @click="editDialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button :loading="submitting" @click="submitEdit('save')">{{ $t('pipeline.saveConfig') }}</el-button>
        <el-button type="primary" :loading="submitting" @click="submitEdit('save_rerun')">{{ $t('pipeline.saveAndRerun') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { getPipelineRuns, createPipelineRun, updatePipelineRun, deletePipelineRun, retryPipelineRun, getPipelineRunDetail, discoverSwagger, isActiveStatus } from '@/api/pipeline'
import { getProjects } from '@/api/projects'
import { getApiProjects } from '@/api/api-testing'
import ProjectOptions from '@/components/ProjectOptions.vue'
import PipelineRunForm from './PipelineRunForm.vue'

const router = useRouter()
const { t } = useI18n()

const runs = ref([])
const loading = ref(false)
const searchQuery = ref('')
const statusFilter = ref('')
const createDialogVisible = ref(false)
const editDialogVisible = ref(false)
const editLoading = ref(false)
const submitting = ref(false)
const createFormComp = ref(null)
const editFormComp = ref(null)
const editingRunId = ref(null)
// 'save' = 仅保存配置；'save_rerun' = 保存后立即重跑
const pendingEditAction = ref('save')
const projects = ref([])
const apiProjects = ref([])

const emptyForm = () => ({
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
  // 编辑态：原 run 已加密存储凭据时为 true（密码框留空 = 不修改）
  has_credentials: false,
})

const createForm = reactive(emptyForm())
const editForm = reactive(emptyForm())

const statusMap = {
  created: t('pipeline.statusCreated'),
  queued: t('pipeline.statusQueued'),
  analyzing: t('pipeline.statusAnalyzing'),
  writing_cases: t('pipeline.statusWritingCases'),
  browser_exploring: t('pipeline.statusBrowserExploring'),
  generating_ui_cases: t('pipeline.statusGeneratingUiCases'),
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
    created: 'info', queued: 'info', analyzing: 'warning', writing_cases: 'warning',
    browser_exploring: 'warning', generating_ui_cases: 'warning', reviewing: 'warning',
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
  Object.assign(createForm, emptyForm(), { ai_instruction: t('pipeline.defaultAiInstruction') })
  createFormComp.value?.resetDocState()
  createDialogVisible.value = true
}

async function handleCreate(payload) {
  submitting.value = true
  try {
    await createPipelineRun(payload)
    ElMessage.success(t('pipeline.createSuccess'))
    createDialogVisible.value = false
    loadRuns()
    startListPolling()
  } catch (e) {
    ElMessage.error(t('pipeline.createFailed'))
  }
  submitting.value = false
}

function submitCreate() {
  createFormComp.value?.submit()
}

// ──────────────────────────────────────────────
// 编辑流水线（仅终态；后端同样校验，运行中 400）
// ──────────────────────────────────────────────

async function openEditDialog(row) {
  if (!row?.id) {
    ElMessage.error(t('pipeline.rowIdMissing'))
    return
  }
  editingRunId.value = row.id
  editDialogVisible.value = true
  editLoading.value = true
  try {
    const res = await getPipelineRunDetail(row.id)
    const d = res.data || res
    fillEditForm(d)
  } catch (e) {
    ElMessage.error(t('pipeline.fetchDetailFailed'))
    editDialogVisible.value = false
  } finally {
    editLoading.value = false
  }
}

function fillEditForm(d) {
  const cfg = d.input_config || {}
  const api = cfg.api_scan || {}
  const ui = cfg.ui_automation || {}
  const isSwagger = (api.strategy || api.explore_mode) === 'swagger'
  Object.assign(editForm, emptyForm(), {
    name: d.name || '',
    project_id: d.project || '',
    source: d.source || 'text',
    requirement_text: cfg.requirement_text || '',
    target_url: cfg.target_url || '',
    ai_instruction: cfg.ai_instruction || '',
    auto_review: (d.options || {}).auto_review ?? true,
    api_scan_enabled: !!api.enabled,
    api_project_id: api.api_project_id || '',
    api_strategy: isSwagger ? 'swagger' : 'crawl',
    api_account: '',
    api_password: '',
    api_username_sel: api.username_sel || '',
    api_password_sel: api.password_sel || '',
    api_submit_sel: api.submit_sel || '',
    reuse_storage_state: !!api.reuse_storage_state,
    api_mode: (api.explore_mode === 'ai_explore') ? 'ai' : 'crawl',
    api_goal: api.goal || '',
    api_domains: (api.domains || []).join(', '),
    swagger_url: api.swagger_url || '',
    ui_automation_enabled: !!ui.enabled,
    ui_project_id: ui.ui_project_id || '',
    // 详情接口只暴露布尔（密文永不外泄）：true 时密码框留空即不修改
    has_credentials: !!api.has_credentials,
  })
  editFormComp.value?.resetDocState()
}

function submitEdit(action) {
  pendingEditAction.value = action
  editFormComp.value?.submit()
}

async function handleEdit(payload) {
  if (!editingRunId.value) return
  submitting.value = true
  try {
    await updatePipelineRun(editingRunId.value, payload)
    if (pendingEditAction.value === 'save_rerun') {
      // 保存并重跑：先落配置，再以新配置启动
      try {
        await retryPipelineRun(editingRunId.value)
        ElMessage.success(t('pipeline.rerunSuccess'))
        editDialogVisible.value = false
        loadRuns()
        startListPolling()
      } catch (e2) {
        // 配置已保存，仅重跑失败：明确告知，避免用户以为配置也丢了
        const msg = e2?.response?.data?.detail || t('pipeline.rerunFailed')
        ElMessage.warning(t('pipeline.editSuccess') + '（' + msg + '）')
        editDialogVisible.value = false
        loadRuns()
      }
    } else {
      ElMessage.success(t('pipeline.editSuccess'))
      editDialogVisible.value = false
      loadRuns()
    }
  } catch (e) {
    // 运行中编辑等后端校验失败：透传 detail
    const msg = e?.response?.data?.detail || t('pipeline.editFailed')
    ElMessage.error(msg)
  } finally {
    submitting.value = false
  }
}

function viewDetail(row) {
  if (!row || !row.id) {
    ElMessage.error(t('pipeline.rowIdMissing'))
    return
  }
  router.push({ name: 'PipelineDetail', params: { id: row.id } })
}

const pendingRows = ref(new Set())

function isRowPending(id) { return pendingRows.value.has(id) }

function markRowPending(id, on) {
  const next = new Set(pendingRows.value)
  if (on) next.add(id); else next.delete(id)
  pendingRows.value = next
}

async function handleDelete(row) {
  if (isRowPending(row.id)) return
  markRowPending(row.id, true)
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
  } finally {
    markRowPending(row.id, false)
  }
}

async function handleRetry(row) {
  if (!row || !row.id) {
    ElMessage.error(t('pipeline.rowIdMissing'))
    return
  }
  if (isRowPending(row.id)) return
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
  markRowPending(row.id, true)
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
  } finally {
    markRowPending(row.id, false)
  }
}

// 列表页条件轮询：存在运行中任务时每 5 秒刷新，全部终态后停止（P2-1）
let pollTimer = null

function startListPolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    const hasRunning = runs.value.some(r => isActiveStatus(r.status))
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

function handleVisibilityChange() {
  if (document.hidden) {
    stopListPolling()
  } else {
    startListPolling()
  }
}

onMounted(() => {
  loadRuns()
  loadProjects()
  loadApiProjects()
  startListPolling()
  document.addEventListener('visibilitychange', handleVisibilityChange)
})

onUnmounted(() => {
  stopListPolling()
  document.removeEventListener('visibilitychange', handleVisibilityChange)
})
</script>

<style scoped>
.pipeline-list { padding: 20px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
.filter-bar { margin-bottom: 16px; display: flex; }
</style>
