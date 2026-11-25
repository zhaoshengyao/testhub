<template>
  <el-form ref="formRef" :model="form" :rules="rules" label-width="120px">
    <el-form-item :label="$t('pipeline.pipelineName')" prop="name">
      <el-input v-model="form.name" :placeholder="$t('pipeline.pipelineNamePlaceholder')" />
    </el-form-item>
    <el-form-item :label="$t('pipeline.selectProject')" prop="project_id">
      <el-select v-model="form.project_id" :placeholder="$t('pipeline.selectProjectPlaceholder')" filterable style="width: 100%">
        <ProjectOptions :projects="projects" />
      </el-select>
    </el-form-item>
    <el-form-item :label="$t('pipeline.requirementSource')" prop="source">
      <el-radio-group v-model="form.source">
        <el-radio value="text">{{ $t('pipeline.sourceText') }}</el-radio>
        <el-radio value="ai_recognition">{{ $t('pipeline.sourceAiRecognition') }}</el-radio>
      </el-radio-group>
    </el-form-item>
    <el-form-item
      v-if="form.source === 'text'"
      :label="$t('pipeline.requirementText')"
      prop="requirement_text"
    >
      <el-input
        v-model="form.requirement_text"
        type="textarea"
        :rows="6"
        :placeholder="$t('pipeline.requirementTextPlaceholder')"
      />
      <div v-if="docRecognized" style="color: #67c23a; font-size: 12px; margin-top: 4px">{{ $t('pipeline.filledFromDoc') }}</div>
    </el-form-item>
    <el-form-item
      v-if="form.source === 'text'"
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
      v-if="form.source === 'ai_recognition'"
      :label="$t('pipeline.targetUrl')"
      prop="target_url"
    >
      <el-input v-model="form.target_url" :placeholder="$t('pipeline.targetUrlPlaceholder')" />
      <div style="color: #909399; font-size: 12px; line-height: 1.5; margin-top: 4px">
        {{ $t('pipeline.targetUrlTip') }}
      </div>
    </el-form-item>
    <el-form-item :label="$t('pipeline.aiInstruction')">
      <el-input
        v-model="form.ai_instruction"
        type="textarea"
        :rows="3"
        :placeholder="$t('pipeline.aiInstructionPlaceholder')"
      />
    </el-form-item>
    <el-form-item :label="$t('pipeline.autoReview')">
      <el-switch v-model="form.auto_review" />
      <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.autoReviewDesc') }}</span>
    </el-form-item>

    <!-- 接口扫描（Phase 2） -->
    <el-divider content-position="left">{{ $t('pipeline.interfaceScan') }}</el-divider>
    <el-form-item :label="$t('pipeline.enableInterfaceScan')">
      <el-switch v-model="form.api_scan_enabled" />
      <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.interfaceScanDesc') }}</span>
    </el-form-item>
    <template v-if="form.api_scan_enabled">
      <el-form-item :label="$t('pipeline.selectApiProject')" prop="api_project_id">
        <el-select v-model="form.api_project_id" :placeholder="$t('pipeline.selectApiProjectPlaceholder')" filterable style="width: 100%">
          <ProjectOptions :projects="apiProjects" />
        </el-select>
      </el-form-item>

      <!-- 采集策略：两个入口分开（全量扫描 / Swagger 导入） -->
      <el-form-item :label="$t('pipeline.scanStrategy')">
        <el-radio-group v-model="form.api_strategy">
          <el-radio value="crawl">{{ $t('pipeline.scanStrategyCrawl') }}</el-radio>
          <el-radio value="swagger">{{ $t('pipeline.scanStrategySwagger') }}</el-radio>
        </el-radio-group>
        <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.scanStrategyDesc') }}</span>
      </el-form-item>

      <!-- 入口 A：全量扫描（浏览器抓包） -->
      <template v-if="form.api_strategy === 'crawl'">
        <el-form-item :label="$t('pipeline.scanTargetUrl')">
          <el-input v-model="form.target_url" :placeholder="$t('pipeline.scanTargetUrlPlaceholder')" />
        </el-form-item>
        <el-form-item :label="$t('pipeline.loginAccount')">
          <el-input v-model="form.api_account" :placeholder="form.has_credentials ? $t('pipeline.credentialKeepPlaceholder') : $t('pipeline.loginAccount')" style="width: 48%; margin-right: 4%" />
          <el-input v-model="form.api_password" type="password" show-password :placeholder="form.has_credentials ? $t('pipeline.credentialKeepPlaceholder') : $t('pipeline.loginPassword')" style="width: 48%" />
        </el-form-item>
        <div v-if="form.has_credentials" style="color: #e6a23c; font-size: 12px; margin: -8px 0 8px 120px">{{ $t('pipeline.credentialKeepTip') }}</div>
        <el-form-item :label="$t('pipeline.loginSelectors')">
          <div style="width: 100%">
            <div style="display: flex; gap: 8px">
              <el-input v-model="form.api_username_sel" :placeholder="$t('pipeline.usernameSelectorPlaceholder')" style="flex: 1" />
              <el-input v-model="form.api_password_sel" :placeholder="$t('pipeline.passwordSelectorPlaceholder')" style="flex: 1" />
              <el-input v-model="form.api_submit_sel" :placeholder="$t('pipeline.submitSelectorPlaceholder')" style="flex: 1" />
            </div>
            <div style="color: #909399; font-size: 12px; margin-top: 4px">{{ $t('pipeline.loginSelectorsTip') }}</div>
          </div>
        </el-form-item>
        <el-form-item :label="$t('pipeline.reuseStorageState')">
          <el-switch v-model="form.reuse_storage_state" />
          <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.reuseStorageStateDesc') }}</span>
        </el-form-item>
        <el-form-item :label="$t('pipeline.scanMode')">
          <el-radio-group v-model="form.api_mode">
            <el-radio value="crawl">{{ $t('pipeline.scanModeCrawl') }}</el-radio>
            <el-radio value="ai">{{ $t('pipeline.scanModeAi') }}</el-radio>
          </el-radio-group>
          <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.scanModeDesc') }}</span>
        </el-form-item>
        <el-form-item v-if="form.api_mode === 'ai'" :label="$t('pipeline.exploreGoal')">
          <el-input v-model="form.api_goal" type="textarea" :rows="3"
                    :placeholder="$t('pipeline.exploreGoalPlaceholder')" />
        </el-form-item>
        <el-form-item :label="$t('pipeline.scanDomains')">
          <el-input v-model="form.api_domains" :placeholder="$t('pipeline.scanDomainsPlaceholder')" />
        </el-form-item>
      </template>

      <!-- 入口 B：Swagger / OpenAPI 规范导入（与全量扫描入口分开） -->
      <template v-if="form.api_strategy === 'swagger'">
        <el-form-item :label="$t('pipeline.swaggerUrl')">
          <el-input v-model="form.swagger_url" :placeholder="$t('pipeline.swaggerUrlPlaceholder')" style="width: 76%" />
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
      <el-switch v-model="form.ui_automation_enabled" />
      <span style="margin-left: 8px; color: #909399; font-size: 13px">{{ $t('pipeline.uiAutomationDesc') }}</span>
    </el-form-item>
    <el-form-item v-if="form.ui_automation_enabled" :label="$t('pipeline.selectUiProject')" prop="ui_project_id">
      <el-select v-model="form.ui_project_id" :placeholder="$t('pipeline.selectUiProjectPlaceholder')" filterable style="width: 100%">
        <ProjectOptions :projects="projects" />
      </el-select>
    </el-form-item>
  </el-form>
</template>

<script setup>
import { ref, computed } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import request from '@/utils/api'
import { discoverSwagger } from '@/api/pipeline'
import ProjectOptions from '@/components/ProjectOptions.vue'

const props = defineProps({
  modelValue: { type: Object, required: true },
  projects: { type: Array, default: () => [] },
  apiProjects: { type: Array, default: () => [] },
})

const emit = defineEmits(['update:modelValue', 'submit'])

const { t } = useI18n()
const formRef = ref(null)
const discovering = ref(false)
const recognizing = ref(false)
const documentFile = ref(null)
const documentFileName = ref('')
const docRecognized = ref(false)

// modelValue 为父级 reactive 对象：直接改字段即同步父级状态
const form = computed(() => props.modelValue)

const rules = computed(() => ({
  name: [{ required: true, message: t('pipeline.pipelineNameRequired'), trigger: 'blur' }],
  project_id: [{ required: true, message: t('pipeline.selectProjectRequired'), trigger: 'change' }],
  source: [{ required: true, message: t('pipeline.requirementSourceRequired'), trigger: 'change' }],
  requirement_text: [{
    required: form.value.source === 'text' && !docRecognized.value,
    message: t('pipeline.requirementTextRequired'),
    trigger: 'blur',
  }],
  target_url: [{
    required: form.value.source === 'ai_recognition',
    message: t('pipeline.targetUrlRequired'),
    trigger: 'blur',
  }],
}))

async function validate() {
  if (!formRef.value) return false
  try {
    await formRef.value.validate()
    return true
  } catch {
    return false
  }
}

function resetDocState() {
  documentFile.value = null
  documentFileName.value = ''
  docRecognized.value = false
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
    if (form.value.project_id) {
      formData.append('project', Number(form.value.project_id))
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
    form.value.requirement_text = extracted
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
  if (!form.value.swagger_url) {
    ElMessage.warning(t('pipeline.swaggerUrlRequired'))
    return
  }
  discovering.value = true
  try {
    const res = await discoverSwagger(form.value.swagger_url)
    const d = res.data || res
    if (d.swagger_url) {
      form.value.swagger_url = d.swagger_url
    }
    ElMessage.success(t('pipeline.swaggerDiscoverSuccess', { count: d.path_count || 0 }))
  } catch (e) {
    ElMessage.error(t('pipeline.swaggerDiscoverFailed'))
  }
  discovering.value = false
}

/**
 * 组装提交 payload（创建 / 编辑共用）。
 * 凭据为空且 has_credentials=true 时不传 account/password（后端沿用旧密文）。
 */
function buildPayload() {
  const f = form.value
  const data = {
    name: f.name,
    project_id: Number(f.project_id),
    source: f.source,
    requirement_text: f.requirement_text,
    target_url: f.target_url,
    ai_instruction: f.ai_instruction,
    auto_review: f.auto_review,
  }
  if (f.api_scan_enabled) {
    const isSwagger = f.api_strategy === 'swagger'
    const scan = {
      enabled: true,
      api_project_id: Number(f.api_project_id),
      target_url: f.target_url,
      explore_mode: f.api_mode === 'ai' ? 'ai_explore' : 'manual',
      goal: f.api_mode === 'ai' ? (f.api_goal || '') : '',
      domains: f.api_domains
        ? f.api_domains.split(',').map(s => s.trim()).filter(Boolean)
        : [],
      reuse_storage_state: f.reuse_storage_state,
    }
    if (isSwagger) {
      scan.strategy = 'swagger'
      scan.swagger_url = f.swagger_url
    } else {
      scan.strategy = f.api_mode === 'ai' ? 'ai_explore' : 'manual'
      // 留空 = 不修改（后端沿用旧密文）；填写才覆盖
      if (f.api_account) scan.account = f.api_account
      if (f.api_password) scan.password = f.api_password
      if (f.api_username_sel) scan.username_sel = f.api_username_sel.trim()
      if (f.api_password_sel) scan.password_sel = f.api_password_sel.trim()
      if (f.api_submit_sel) scan.submit_sel = f.api_submit_sel.trim()
    }
    data.api_scan = scan
  }
  if (f.ui_automation_enabled) {
    data.ui_automation = {
      enabled: true,
      ui_project_id: Number(f.ui_project_id),
    }
  }
  return data
}

async function submit() {
  const ok = await validate()
  if (!ok) return null
  if (form.value.api_scan_enabled && !form.value.api_project_id) {
    ElMessage.error(t('pipeline.selectApiProjectRequired'))
    return null
  }
  if (form.value.api_scan_enabled && form.value.api_strategy === 'swagger' && !form.value.swagger_url) {
    ElMessage.error(t('pipeline.swaggerUrlRequired'))
    return null
  }
  if (form.value.ui_automation_enabled && !form.value.ui_project_id) {
    ElMessage.error(t('pipeline.selectUiProjectRequired'))
    return null
  }
  const payload = buildPayload()
  emit('submit', payload)
}

defineExpose({ validate, submit, resetDocState })
</script>
