<template>
  <div class="page-container">
    <div class="page-title">
      {{ isEdit ? '编辑扫描任务' : '新建扫描任务' }}
      <el-button @click="$router.back()" style="float: right">返回</el-button>
    </div>

    <el-card v-loading="loading">
      <el-form :model="form" label-width="110px" style="max-width: 780px">
        <el-form-item label="任务名称" required>
          <el-input v-model="form.name" placeholder="例如：每周扫描" maxlength="200" show-word-limit />
        </el-form-item>
        <el-form-item label="项目" required>
          <ProjectOptions v-model="form.project" @change="onProjectChange" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="目标类型" required>
          <el-radio-group v-model="form.target_type" @change="onTargetTypeChange">
            <el-radio-button value="code">源码</el-radio-button>
            <el-radio-button value="deps">依赖</el-radio-button>
            <el-radio-button value="api">接口安全</el-radio-button>
          </el-radio-group>
          <div class="hint">
            <span v-if="form.target_type === 'code'">SAST + 密钥检测。引擎：Semgrep / Bandit / detect-secrets</span>
            <span v-else-if="form.target_type === 'deps'">依赖 CVE 检测。引擎：pip-audit / npm audit</span>
            <span v-else>按规则库对真实接口发起注入变体请求并判定。目标环境需可访问</span>
          </div>
        </el-form-item>

        <!-- ===== 源码 / 依赖 ===== -->
        <template v-if="isCodeOrDeps">
          <el-form-item label="启用引擎" required>
            <el-checkbox-group v-model="form.engines">
              <el-checkbox v-for="e in availableEngines" :key="e.value" :value="e.value">
                {{ e.label }}
              </el-checkbox>
            </el-checkbox-group>
          </el-form-item>
          <el-form-item label="扫描路径" v-if="form.target_type === 'code'">
            <el-input v-model="form.scan_path" placeholder="相对项目根路径，默认 '.'" />
            <div class="hint">npm audit 会自动用 frontend/，其他引擎用此路径</div>
          </el-form-item>
        </template>

        <!-- ===== 接口安全 ===== -->
        <template v-else>
          <el-form-item label="待测接口" required>
            <el-select
              v-model="form.config.api_request_ids"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              :loading="requestsLoading"
              placeholder="选择本项目下要测试的接口"
              style="width: 100%"
            >
              <el-option
                v-for="r in apiRequests"
                :key="r.id"
                :label="`${r.method} ${r.name}`"
                :value="r.id"
              >
                <span class="opt-method">{{ r.method }}</span>
                <span>{{ r.name }}</span>
                <span class="opt-url">{{ r.url }}</span>
              </el-option>
            </el-select>
            <div class="hint">
              已选 {{ form.config.api_request_ids.length }} 个接口。
              <span v-if="!apiRequests.length">该项目下暂无接口，请先到「接口测试 → 接口管理」创建。</span>
            </div>
          </el-form-item>

          <el-form-item label="目标环境" required>
            <el-select v-model="form.environment" placeholder="选择目标环境" style="width: 100%">
              <el-option v-for="e in environments" :key="e.id" :label="e.name" :value="e.id">
                <span>{{ e.name }}</span>
                <el-tag v-if="e.is_production" type="danger" size="small" style="margin-left: 8px">生产</el-tag>
              </el-option>
            </el-select>
            <div class="hint" v-if="selectedEnvIsProduction">
              该环境已标记为生产环境，禁止执行注入类测试（需要时可在执行时显式放行）。
            </div>
          </el-form-item>

          <el-form-item label="规则范围">
            <el-select
              v-model="form.config.rule_ids"
              multiple
              filterable
              collapse-tags
              collapse-tags-tooltip
              :loading="rulesLoading"
              placeholder="留空 = 全部启用的适用规则"
              style="width: 100%"
            >
              <el-option
                v-for="r in rules"
                :key="r.id"
                :label="`[${r.category_display || r.category}] ${r.name}`"
                :value="r.id"
              >
                <span class="opt-tag">{{ r.category_display || r.category }}</span>
                <span>{{ r.name }}</span>
                <el-tag v-if="r.risk_level === 'dangerous'" type="danger" size="small">危险</el-tag>
              </el-option>
            </el-select>
            <div class="hint">留空时使用全部启用规则（危险规则默认跳过）；规则库可在「接口规则库」维护。</div>
          </el-form-item>

          <el-form-item label="请求间隔">
            <el-input-number v-model="form.config.delay" :min="0" :max="10" :step="0.1" :precision="1" />
            <span class="hint" style="margin-left: 8px">秒/请求。压测他人环境时建议 0.2 以上</span>
          </el-form-item>

          <el-form-item label="基线比对">
            <el-switch v-model="form.config.compare_baseline" />
            <span class="hint" style="margin-left: 8px">
              先发一次未注入请求，响应完全一致则抑制命中（大幅降低误报）
            </span>
          </el-form-item>

          <el-form-item label="危险规则">
            <el-switch v-model="form.config.allow_dangerous" />
            <span class="hint" style="margin-left: 8px">放行标记为「危险」的规则（可能对目标产生写入副作用）</span>
            <el-alert
              v-if="form.config.allow_dangerous"
              type="warning"
              :closable="false"
              show-icon
              style="margin-top: 8px"
              title="将执行危险规则"
              description="例如命令注入探测。请确认目标环境允许写入/执行副作用操作，否则可能污染数据。"
            />
          </el-form-item>
        </template>

        <el-form-item>
          <el-button type="primary" @click="save" :loading="saving">保存</el-button>
          <el-button @click="$router.back()">取消</el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { secApi } from '@/api/securityTesting'
import ProjectOptions from '@/components/ProjectOptions.vue'

const route = useRoute()
const router = useRouter()
const loading = ref(false)
const saving = ref(false)
const isEdit = computed(() => !!route.params.id)

const apiRequests = ref([])
const requestsLoading = ref(false)
const environments = ref([])
const rules = ref([])
const rulesLoading = ref(false)

const form = reactive({
  name: '', description: '', project: null,
  target_type: 'code', engines: ['semgrep'], scan_path: '',
  environment: null,
  config: {
    api_request_ids: [],
    rule_ids: [],
    delay: 0.2,
    compare_baseline: true,
    allow_dangerous: false
  }
})

const isCodeOrDeps = computed(() => form.target_type !== 'api')

const availableEngines = computed(() => {
  if (form.target_type === 'code') {
    return [
      { value: 'semgrep', label: 'Semgrep（SAST 主力）' },
      { value: 'bandit', label: 'Bandit（Python 快扫）' },
      { value: 'detect_secrets', label: 'detect-secrets（密钥泄露）' }
    ]
  }
  return [
    { value: 'pip_audit', label: 'pip-audit（Python 依赖 CVE）' },
    { value: 'npm_audit', label: 'npm audit（前端依赖 CVE）' }
  ]
})

const selectedEnvIsProduction = computed(() => {
  const env = environments.value.find((e) => e.id === form.environment)
  return !!env?.is_production
})

// 目标类型切换：接口目标固定走 api_security 单引擎，避免与子进程引擎混用
const onTargetTypeChange = (t) => {
  if (t === 'api') {
    form.engines = ['api_security']
    loadEnvironments()
    loadRules()
  } else {
    form.environment = null
    form.engines = t === 'code' ? ['semgrep'] : ['pip_audit']
  }
}

const onProjectChange = () => {
  form.config.api_request_ids = []
  form.environment = null
  if (!form.project) return
  loadApiRequests()
  loadEnvironments()
}

const loadApiRequests = async () => {
  if (!form.project) return
  requestsLoading.value = true
  try {
    // 全局分页默认 20 条，必须显式传 page_size，否则接口会被静默截断
    const { data } = await secApi.listApiRequests({
      project: form.project, page_size: 500
    })
    apiRequests.value = data.results || data || []
  } catch (e) {
    console.error(e)
    apiRequests.value = []
  } finally {
    requestsLoading.value = false
  }
}

const loadEnvironments = async () => {
  if (!form.project) return
  try {
    const { data } = await secApi.listProjectEnvironments(form.project)
    environments.value = data.results || data || []
  } catch (e) {
    console.error(e)
    environments.value = []
  }
}

const loadRules = async () => {
  if (rules.value.length) return
  rulesLoading.value = true
  try {
    const { data } = await secApi.listApiSecurityRules({ page_size: 500 })
    rules.value = data.results || data || []
  } catch (e) {
    console.error(e)
    rules.value = []
  } finally {
    rulesLoading.value = false
  }
}

const load = async () => {
  if (!isEdit.value) return
  loading.value = true
  try {
    const { data } = await secApi.getScanTask(route.params.id)
    const cfg = data.config || {}
    Object.assign(form, {
      name: data.name,
      description: data.description || '',
      project: data.project,
      target_type: data.target_type,
      engines: data.engines || [],
      scan_path: data.scan_path || '',
      environment: data.environment ?? null,
      config: {
        api_request_ids: cfg.api_request_ids || [],
        rule_ids: cfg.rule_ids || [],
        delay: cfg.delay ?? 0.2,
        compare_baseline: cfg.compare_baseline !== false,
        allow_dangerous: !!cfg.allow_dangerous
      }
    })
    if (form.target_type === 'api') {
      await Promise.all([loadApiRequests(), loadEnvironments(), loadRules()])
    }
  } finally {
    loading.value = false
  }
}

const save = async () => {
  if (!form.name) return ElMessage.warning('请输入任务名称')
  if (!form.project) return ElMessage.warning('请选择项目')
  if (isCodeOrDeps.value && !form.engines?.length) return ElMessage.warning('至少选一个引擎')
  if (form.target_type === 'api') {
    if (!form.config.api_request_ids?.length) return ElMessage.warning('至少选择一个待测接口')
    if (!form.environment) return ElMessage.warning('请选择目标环境')
    form.engines = ['api_security']
  }
  saving.value = true
  try {
    const payload = {
      name: form.name,
      description: form.description,
      project: form.project,
      target_type: form.target_type,
      engines: form.engines,
      scan_path: form.target_type === 'code' ? form.scan_path : '',
      environment: form.target_type === 'api' ? form.environment : null,
      config: form.config
    }
    if (isEdit.value) {
      await secApi.updateScanTask(route.params.id, payload)
      ElMessage.success('已保存')
    } else {
      const { data } = await secApi.createScanTask(payload)
      ElMessage.success(`已创建 #${data.id}`)
    }
    router.push('/security-testing/tasks')
  } catch (e) {
    console.error(e)
    const detail = e?.response?.data
    ElMessage.error(
      typeof detail === 'object' ? Object.values(detail).flat().join('；') : detail?.detail || '保存失败'
    )
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.page-title {
  font-size: 24px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 16px;
}
.hint { font-size: 12px; color: #909399; line-height: 1.5; margin-top: 4px; }
.opt-method {
  display: inline-block;
  min-width: 56px;
  font-size: 12px;
  font-weight: 600;
  color: #409eff;
}
.opt-url { float: right; font-size: 12px; color: #c0c4cc; margin-left: 12px; }
.opt-tag { font-size: 12px; color: #909399; margin-right: 6px; }
</style>
