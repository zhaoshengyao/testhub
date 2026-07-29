<template>
  <div class="provider-config-container">
    <div class="page-header">
      <h1>{{ $t('assistant.config.title') }}</h1>
      <p>{{ $t('assistant.config.description') }}</p>
    </div>

    <div class="config-content">
      <!-- 当前状态卡片 -->
      <el-card class="status-card">
        <template #header>
          <span>{{ $t('assistant.config.currentStatus') }}</span>
        </template>
        <div class="status-info" v-if="providerStatus.active">
          <el-tag type="success" size="large">
            {{ $t('assistant.config.activeProvider') }}: {{ providerStatus.provider_display || providerStatus.provider }}
          </el-tag>
          <span v-if="providerStatus.model" class="model-info">
            {{ $t('assistant.config.model') }}: {{ providerStatus.model }}
          </span>
        </div>
        <div v-else class="status-info">
          <el-tag type="warning">{{ $t('assistant.config.noActiveProvider') }}</el-tag>
        </div>
      </el-card>

      <!-- 配置列表 -->
      <el-card class="configs-card">
        <template #header>
          <div class="card-header">
            <span>{{ $t('assistant.config.providerList') }}</span>
            <el-button type="primary" :icon="Plus" size="small" @click="showAddDialog">
              {{ $t('assistant.config.addProvider') }}
            </el-button>
          </div>
        </template>

        <el-table :data="configs" stripe>
          <el-table-column prop="name" :label="$t('assistant.config.configName')" width="140" />
          <el-table-column prop="provider_display" :label="$t('assistant.config.providerType')" width="140" />
          <el-table-column prop="model_name" :label="$t('assistant.config.modelName')" width="160" />
          <el-table-column prop="api_url" :label="$t('assistant.config.apiUrl')" min-width="200" show-overflow-tooltip />
          <el-table-column prop="api_key_masked" :label="$t('assistant.config.apiKey')" width="140" />
          <el-table-column :label="$t('assistant.config.status')" width="80">
            <template #default="{ row }">
              <el-tag :type="row.is_active ? 'success' : 'info'" size="small">
                {{ row.is_active ? $t('assistant.config.enabled') : $t('assistant.config.disabled') }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="$t('assistant.config.actions')" width="220" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="!row.is_active"
                type="success"
                size="small"
                @click="activateConfig(row.id)"
              >
                {{ $t('assistant.config.activate') }}
              </el-button>
              <el-button type="warning" size="small" @click="testConfig(row)">
                {{ $t('assistant.config.testConnection') }}
              </el-button>
              <el-button type="danger" size="small" @click="deleteConfig(row.id)">
                {{ $t('assistant.config.delete') }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 支持的 Provider 信息 -->
      <el-card class="providers-card">
        <template #header>
          <span>{{ $t('assistant.config.supportedProviders') }}</span>
        </template>
        <div class="provider-grid">
          <div v-for="provider in supportedProviders" :key="provider.type" class="provider-item">
            <span class="provider-icon">{{ provider.icon }}</span>
            <div class="provider-info">
              <span class="provider-name">{{ provider.name }}</span>
              <div class="provider-meta">
                <el-tag v-if="provider.needs_url" size="small" type="info">URL</el-tag>
                <el-tag v-if="provider.needs_key" size="small" type="warning">Key</el-tag>
                <el-tag v-if="provider.needs_model" size="small" type="success">Model</el-tag>
              </div>
            </div>
          </div>
        </div>
      </el-card>
    </div>

    <!-- 新增/编辑配置弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="isEditing ? $t('assistant.config.editProvider') : $t('assistant.config.addProvider')"
      width="600px"
    >
      <el-form :model="form" :rules="formRules" ref="formRef" label-width="120px">
        <el-form-item :label="$t('assistant.config.providerType')" prop="provider_type">
          <el-select v-model="form.provider_type" @change="onProviderTypeChange">
            <el-option
              v-for="p in supportedProviders"
              :key="p.type"
              :label="`${p.icon} ${p.name}`"
              :value="p.type"
            />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('assistant.config.configName')" prop="name">
          <el-input v-model="form.name" placeholder="如：我的OpenAI、本地Ollama等" />
        </el-form-item>

        <el-form-item
          v-if="currentProviderInfo.needs_url"
          :label="$t('assistant.config.apiUrl')"
          prop="api_url"
        >
          <el-input v-model="form.api_url" :placeholder="urlPlaceholder" clearable />
        </el-form-item>

        <el-form-item
          v-if="currentProviderInfo.needs_key"
          :label="$t('assistant.config.apiKey')"
          prop="api_key"
        >
          <el-input v-model="form.api_key" type="password" show-password clearable />
        </el-form-item>

        <el-form-item
          v-if="currentProviderInfo.needs_model"
          :label="$t('assistant.config.modelName')"
          prop="model_name"
        >
          <el-input v-model="form.model_name" :placeholder="modelPlaceholder" clearable />
        </el-form-item>

        <el-form-item :label="$t('assistant.config.extraConfig')">
          <div class="extra-config">
            <el-form-item :label="$t('assistant.config.temperature')" label-width="80px">
              <el-slider v-model="form.temperature" :min="0" :max="2" :step="0.1" :format-tooltip="v => v.toFixed(1)" />
            </el-form-item>
            <el-form-item :label="$t('assistant.config.maxTokens')" label-width="80px">
              <el-input-number v-model="form.max_tokens" :min="100" :max="32000" :step="100" />
            </el-form-item>
          </div>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">{{ $t('assistant.cancel') }}</el-button>
        <el-button type="warning" @click="testNewConfig" :loading="testing">
          {{ $t('assistant.config.testConnection') }}
        </el-button>
        <el-button type="primary" @click="saveConfig" :loading="saving">
          {{ $t('assistant.confirm') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import {
  getProviderConfigs, createProviderConfig, updateProviderConfig,
  deleteProviderConfig, activateProviderConfig, testProviderConnection,
  getSupportedProviders, getProviderStatus
} from '@/api/assistant'

const { t } = useI18n()

const configs = ref([])
const supportedProviders = ref([])
const providerStatus = ref({ active: false, provider: null })
const dialogVisible = ref(false)
const isEditing = ref(false)
const testing = ref(false)
const saving = ref(false)
const formRef = ref(null)

const form = ref({
  provider_type: 'openai',
  name: '',
  api_url: '',
  api_key: '',
  model_name: '',
  temperature: 0.7,
  max_tokens: 4096,
})

const currentProviderInfo = computed(() => {
  const p = supportedProviders.value.find(sp => sp.type === form.value.provider_type)
  return p || { needs_url: true, needs_key: true, needs_model: true }
})

const urlPlaceholder = computed(() => {
  const defaults = {
    openai: 'https://api.openai.com/v1',
    deepseek: 'https://api.deepseek.com/v1',
    ollama: 'http://localhost:11434/v1',
    dify: 'https://your-dify-instance.com/v1',
    anthropic: '无需填写（SDK内置）',
    groq: '无需填写（SDK内置）',
    google: '无需填写（SDK内置）',
  }
  return defaults[form.value.provider_type] || ''
})

const modelPlaceholder = computed(() => {
  const defaults = {
    openai: 'gpt-4o-mini',
    deepseek: 'deepseek-chat',
    ollama: 'llama3',
    anthropic: 'claude-3-5-sonnet-20241022',
    groq: 'llama-3.1-8b-instant',
    google: 'gemini-2.0-flash',
    dify: '无需填写（Dify内置）',
  }
  return defaults[form.value.provider_type] || ''
})

const formRules = computed(() => ({
  provider_type: [{ required: true, message: t('assistant.config.validation.providerRequired'), trigger: 'change' }],
  name: [{ required: true, message: t('assistant.config.validation.nameRequired'), trigger: 'blur' }],
  api_url: currentProviderInfo.value.needs_url ? [
    { required: true, message: t('assistant.config.validation.urlRequired'), trigger: 'blur' }
  ] : [],
  api_key: currentProviderInfo.value.needs_key ? [
    { required: true, message: t('assistant.config.validation.keyRequired'), trigger: 'blur' }
  ] : [],
}))

const onProviderTypeChange = () => {
  // 自动填充默认值
  if (!form.value.api_url) form.value.api_url = ''
  if (!form.value.model_name && form.value.provider_type !== 'dify') {
    const defaults = {
      openai: 'gpt-4o-mini', deepseek: 'deepseek-chat', ollama: 'llama3',
      anthropic: 'claude-3-5-sonnet-20241022', groq: 'llama-3.1-8b-instant',
      google: 'gemini-2.0-flash',
    }
    form.value.model_name = defaults[form.value.provider_type] || ''
  }
}

// ==================== 数据加载 ====================
const loadConfigs = async () => {
  try {
    const res = await getProviderConfigs()
    configs.value = res.data.configs || res.data || []
  } catch (e) {
    console.error('Load configs failed:', e)
  }
}

const loadSupportedProviders = async () => {
  try {
    const res = await getSupportedProviders()
    supportedProviders.value = res.data || []
  } catch (e) {
    console.error('Load providers failed:', e)
  }
}

const loadStatus = async () => {
  try {
    const res = await getProviderStatus()
    providerStatus.value = res.data
  } catch (e) {
    console.error('Load status failed:', e)
  }
}

// ==================== 操作 ====================
const showAddDialog = () => {
  isEditing.value = false
  form.value = {
    provider_type: 'openai',
    name: '',
    api_url: '',
    api_key: '',
    model_name: '',
    temperature: 0.7,
    max_tokens: 4096,
  }
  dialogVisible.value = true
}

const activateConfig = async (id) => {
  try {
    await activateProviderConfig(id)
    ElMessage.success(t('assistant.config.messages.activateSuccess'))
    await loadConfigs()
    await loadStatus()
  } catch (e) {
    ElMessage.error(e.response?.data?.error || t('assistant.config.messages.activateFailed'))
  }
}

const testConfig = async (row) => {
  try {
    const res = await testProviderConnection({
      provider_type: row.provider_type,
      api_url: row.api_url || '',
      api_key: '', // 已保存的 key 无法取回，使用空值
    })
    if (res.data.success) {
      ElMessage.success(t('assistant.config.messages.testSuccess'))
    } else {
      ElMessage.error(res.data.error || t('assistant.config.messages.testFailed'))
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.error || t('assistant.config.messages.testFailed'))
  }
}

const testNewConfig = async () => {
  if (!formRef.value) return
  await formRef.value.validate(async (valid) => {
    if (!valid) return
    testing.value = true
    try {
      const res = await testProviderConnection({
        provider_type: form.value.provider_type,
        api_url: form.value.api_url,
        api_key: form.value.api_key,
        model_name: form.value.model_name,
        extra_config: { temperature: form.value.temperature, max_tokens: form.value.max_tokens },
      })
      if (res.data.success) {
        ElMessage.success(t('assistant.config.messages.testSuccess'))
      } else {
        ElMessage.error(res.data.error || t('assistant.config.messages.testFailed'))
      }
    } catch (e) {
      ElMessage.error(e.response?.data?.error || t('assistant.config.messages.testFailed'))
    } finally {
      testing.value = false
    }
  })
}

const saveConfig = async () => {
  if (!formRef.value) return
  await formRef.value.validate(async (valid) => {
    if (!valid) return
    saving.value = true
    try {
      const data = {
        provider_type: form.value.provider_type,
        name: form.value.name,
        api_url: form.value.api_url,
        api_key: form.value.api_key,
        model_name: form.value.model_name,
        extra_config: { temperature: form.value.temperature, max_tokens: form.value.max_tokens },
        is_active: configs.value.length === 0, // 第一个配置自动激活
      }
      await createProviderConfig(data)
      ElMessage.success(t('assistant.config.messages.saveSuccess'))
      dialogVisible.value = false
      await loadConfigs()
      await loadStatus()
    } catch (e) {
      ElMessage.error(e.response?.data?.error || t('assistant.config.messages.saveFailed'))
    } finally {
      saving.value = false
    }
  })
}

const deleteConfig = async (id) => {
  try {
    await ElMessageBox.confirm(t('assistant.config.messages.deleteConfirm'), t('assistant.confirm'), {
      confirmButtonText: t('assistant.confirm'),
      cancelButtonText: t('assistant.cancel'),
      type: 'warning',
    })
    await deleteProviderConfig(id)
    ElMessage.success(t('assistant.config.messages.deleteSuccess'))
    await loadConfigs()
    await loadStatus()
  } catch (e) {
    if (e !== 'cancel') {
      ElMessage.error(t('assistant.config.messages.deleteFailed'))
    }
  }
}

onMounted(() => {
  loadConfigs()
  loadSupportedProviders()
  loadStatus()
})
</script>

<style scoped lang="scss">
.provider-config-container {
  padding: 20px;
  max-width: 1000px;
  margin: 0 auto;
}

.page-header {
  text-align: center;
  margin-bottom: 24px;
  h1 { font-size: 1.8rem; color: #2c3e50; margin-bottom: 8px; }
  p { color: #666; }
}

.config-content {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.status-card {
  .status-info {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .model-info {
    color: #606266;
    font-size: 14px;
  }
}

.configs-card {
  .card-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
}

.provider-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 12px;

  .provider-item {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px;
    background: #f5f7fa;
    border-radius: 8px;

    .provider-icon {
      font-size: 24px;
    }

    .provider-info {
      .provider-name {
        font-size: 14px;
        font-weight: 600;
        color: #303133;
      }
      .provider-meta {
        display: flex;
        gap: 4px;
        margin-top: 4px;
      }
    }
  }
}

.extra-config {
  display: flex;
  gap: 20px;
}
</style>
