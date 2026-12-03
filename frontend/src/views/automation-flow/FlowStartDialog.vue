<template>
  <el-dialog
    v-model="visible"
    :title="$t('automationFlow.startTitle')"
    width="720px"
    :close-on-click-modal="false"
  >
    <el-alert :title="$t('automationFlow.startTip')" type="info" :closable="false" class="mb12" />

    <div class="section-label">{{ $t('automationFlow.selectedCases', { count: rows.length }) }}</div>
    <el-table :data="rows" size="small" max-height="260" stripe>
      <el-table-column prop="title" :label="$t('testcase.title')" min-width="200" show-overflow-tooltip />
      <el-table-column :label="$t('testcase.testType')" width="110">
        <template #default="{ row }">{{ typeText(row.test_type) }}</template>
      </el-table-column>
      <el-table-column :label="$t('automationFlow.targetSystem')" width="200">
        <template #default="{ row }">
          <el-select v-model="row.target" size="small" :disabled="row.target === 'api'">
            <el-option :label="$t('automationFlow.targetUi')" value="ui" />
            <el-option :label="$t('automationFlow.targetApi')" value="api" disabled />
            <el-option :label="$t('automationFlow.targetSkip')" value="skip" />
          </el-select>
        </template>
      </el-table-column>
    </el-table>

    <div class="section-label mt12">{{ $t('automationFlow.envSection') }}</div>
    <el-descriptions :column="2" border size="small">
      <el-descriptions-item :label="$t('automationFlow.uiBaseUrl')" :span="2">
        <el-input
          v-model="uiBaseUrl"
          size="small"
          clearable
          :placeholder="$t('automationFlow.uiBaseUrlPlaceholder')"
        />
        <div class="hint-text">{{ $t('automationFlow.uiBaseUrlHint') }}</div>
      </el-descriptions-item>
      <el-descriptions-item :label="$t('automationFlow.sourceRun')" :span="2">
        <el-select
          v-model="sourceRunId"
          :placeholder="$t('automationFlow.sourceRunPlaceholder')"
          clearable filterable size="small"
          style="width: 100%"
          class="mt4"
        >
          <el-option
            v-for="run in pipelineRuns"
            :key="run.id"
            :label="`#${run.id} ${run.name || run.status}`"
            :value="run.id"
          />
        </el-select>
        <div class="hint-text">{{ $t('automationFlow.sourceRunTip') }}</div>
      </el-descriptions-item>
    </el-descriptions>

    <template #footer>
      <el-button @click="visible = false">{{ $t('common.cancel') }}</el-button>
      <el-button type="primary" :loading="submitting" @click="submit">
        {{ $t('automationFlow.confirmStart') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import dayjs from 'dayjs'
import api from '@/utils/api'
import { createFlow } from '@/api/automationFlow'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  cases: { type: Array, default: () => [] },
  // 列表页显式传入的项目筛选（比路由 query 可靠，避免误取项目列表第一个）
  projectId: { type: [Number, String], default: null },
})
const emit = defineEmits(['update:modelValue', 'started'])

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const visible = computed({
  get: () => props.modelValue,
  set: v => emit('update:modelValue', v),
})

const rows = ref([])
const sourceRunId = ref(null)
const pipelineRuns = ref([])
const uiBaseUrl = ref('')
const projectInfo = ref(null)
const submitting = ref(false)

// 默认分配规则（方案 v3 3.4）：ui→UI；api→API（本批次禁用改跳过）；其余默认跳过
function defaultTarget(testType) {
  if (testType === 'ui') return 'ui'
  if (testType === 'api') return 'api'
  return 'skip'
}

watch(visible, async (v) => {
  if (!v) return
  rows.value = props.cases.map(c => ({
    id: c.id,
    title: c.title,
    test_type: c.test_type,
    target: defaultTarget(c.test_type),
  }))
  // 接口分支 B3 前不可选：把默认 api 降为 skip
  rows.value.forEach(r => { if (r.target === 'api') r.target = 'skip' })
  sourceRunId.value = null

  // 项目环境信息：用列表页的项目筛选（或路由 query），取该项目 ui_base_url
  // 项目优先级：列表页显式传入（项目筛选）> 路由 query > 单项目回退
  const pid = props.projectId ? Number(props.projectId) : (Number(route.query.project) || null)
  try {
    const res = await api.get('/projects/', { params: pid ? { page_size: 100 } : { page_size: 100 } })
    const list = res.data.results || res.data || []
    projectInfo.value = pid ? list.find(p => p.id === pid) : (list[0] || null)
    if (projectInfo.value) {
      uiBaseUrl.value = projectInfo.value.ui_base_url || ''
    }
  } catch (e) {
    console.error('fetch project info failed', e)
  }
  // 可选快照来源：该项目最近的流水线 run
  try {
    const res = await api.get('/pipeline/runs/', { params: { page_size: 10 } })
    pipelineRuns.value = res.data.results || res.data || []
  } catch (e) {
    pipelineRuns.value = []
  }
})

const typeText = (tt) => {
  const map = {
    functional: t('testcase.functional'), integration: t('testcase.integration'),
    api: t('testcase.api'), ui: t('testcase.ui'),
    performance: t('testcase.performance'), security: t('testcase.security'),
  }
  return map[tt] || tt
}

const uiRows = computed(() => rows.value.filter(r => r.target === 'ui'))

async function submit() {
  const caseIds = rows.value.map(r => r.id)
  if (!caseIds.length) return
  if (uiRows.value.length && !uiBaseUrl.value) {
    ElMessage.error(t('automationFlow.uiBaseUrlMissing'))
    return
  }
  submitting.value = true
  try {
    const payload = {
      project_id: projectInfo.value?.id,
      case_ids: caseIds,
      case_allocations: rows.value.map(r => ({ case_id: r.id, target: r.target })),
      source_run_id: sourceRunId.value || null,
      // 项目未配置时允许对话框补填；空项目会被服务端回写记住
      ui_base_url: (uiBaseUrl.value || '').trim(),
    }
    const res = await createFlow(payload)
    ElMessage.success(t('automationFlow.started'))
    visible.value = false
    emit('started', res.data)
    router.push(`/ai-generation/automation-flows/${res.data.id}`)
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || t('automationFlow.startFailed'))
  } finally {
    submitting.value = false
  }
}

defineExpose({})
</script>

<style scoped>
.mb12 {
  margin-bottom: 12px;
}

.mt12 {
  margin-top: 12px;
}

.mt4 {
  margin-top: 4px;
}

.section-label {
  font-weight: 600;
  margin: 8px 0;
}

.hint-text {
  font-size: 12px;
  color: #909399;
  margin-top: 4px;
}
</style>
