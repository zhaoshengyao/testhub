<template>
  <div class="self-heal-config">
    <div class="page-header">
      <h1>{{ $t('configuration.uiSelfHeal.title') }}</h1>
      <p>{{ $t('configuration.uiSelfHeal.description') }}</p>
    </div>

    <div class="main-content">
      <div class="info-banner">
        <span class="info-icon">ℹ️</span>
        <span class="info-text">{{ $t('configuration.uiSelfHeal.selfHealNote') }}</span>
      </div>

      <div class="form-card">
        <el-form :model="form" label-width="180px" v-loading="loading">
          <el-form-item :label="$t('configuration.uiSelfHeal.form.enableSelfHeal')">
            <el-switch v-model="form.enable_self_heal" />
            <div class="form-hint">{{ $t('configuration.uiSelfHeal.form.enableSelfHealHint') }}</div>
          </el-form-item>

          <el-form-item :label="$t('configuration.uiSelfHeal.form.maxPerCase')">
            <el-input-number v-model="form.max_self_heal_per_case" :min="1" :max="10" />
            <div class="form-hint">{{ $t('configuration.uiSelfHeal.form.maxPerCaseHint') }}</div>
          </el-form-item>

          <el-form-item :label="$t('configuration.uiSelfHeal.form.llmTimeout')">
            <el-input-number v-model="form.llm_timeout" :min="10" :max="600" />
            <div class="form-hint">{{ $t('configuration.uiSelfHeal.form.llmTimeoutHint') }}</div>
          </el-form-item>

          <el-form-item :label="$t('configuration.uiSelfHeal.form.llmMaxRetries')">
            <el-input-number v-model="form.llm_max_retries" :min="0" :max="5" />
            <div class="form-hint">{{ $t('configuration.uiSelfHeal.form.llmMaxRetriesHint') }}</div>
          </el-form-item>

          <el-form-item :label="$t('configuration.uiSelfHeal.form.backoffBase')">
            <el-input-number v-model="form.llm_backoff_base" :min="0" :max="30" />
            <div class="form-hint">{{ $t('configuration.uiSelfHeal.form.backoffBaseHint') }}</div>
          </el-form-item>

          <el-form-item>
            <el-button type="primary" @click="saveConfig" :loading="saving">
              {{ saving ? $t('configuration.uiSelfHeal.saving') : $t('configuration.uiSelfHeal.save') }}
            </el-button>
          </el-form-item>
        </el-form>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { getActiveUiSelfHealConfig, createUiSelfHealConfig, updateUiSelfHealConfig } from '@/api/requirement-analysis'

const { t } = useI18n()

const loading = ref(false)
const saving = ref(false)
const editingId = ref(null)

const defaultForm = () => ({
  enable_self_heal: true,
  max_self_heal_per_case: 3,
  llm_timeout: 120,
  llm_max_retries: 2,
  llm_backoff_base: 1
})

const form = ref(defaultForm())

const loadActive = async () => {
  loading.value = true
  try {
    const res = await getActiveUiSelfHealConfig()
    const d = res.data
    editingId.value = d.id
    form.value = {
      enable_self_heal: d.enable_self_heal,
      max_self_heal_per_case: d.max_self_heal_per_case,
      llm_timeout: d.llm_timeout,
      llm_max_retries: d.llm_max_retries,
      llm_backoff_base: d.llm_backoff_base
    }
  } catch (e) {
    // 无配置（404）时使用内存默认，与后端 get_effective() 一致
    editingId.value = null
    form.value = defaultForm()
    ElMessage.info(t('configuration.uiSelfHeal.messages.loadDefault'))
  } finally {
    loading.value = false
  }
}

const saveConfig = async () => {
  saving.value = true
  try {
    if (editingId.value) {
      await updateUiSelfHealConfig(editingId.value, form.value)
    } else {
      await createUiSelfHealConfig(form.value)
    }
    ElMessage.success(t('configuration.uiSelfHeal.messages.saveSuccess'))
    await loadActive()
  } catch (e) {
    ElMessage.error(t('configuration.uiSelfHeal.messages.saveFailed') + ': ' + (e.response?.data?.error || e.message))
  } finally {
    saving.value = false
  }
}

onMounted(loadActive)
</script>

<style scoped>
.self-heal-config {
  padding: 20px;
  max-width: 900px;
  margin: 0 auto;
}

.page-header {
  text-align: center;
  margin-bottom: 30px;
}

.page-header h1 {
  font-size: 2rem;
  color: #2c3e50;
}

.page-header p {
  color: #666;
  font-size: 1rem;
}

.info-banner {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  background: #e6f4ff;
  border: 1px solid #91caff;
  border-radius: 8px;
  padding: 12px 16px;
  margin-bottom: 24px;
  color: #0958d9;
  font-size: 0.9rem;
  line-height: 1.6;
}

.info-banner .info-icon {
  flex-shrink: 0;
}

.info-banner .info-text {
  flex: 1;
}

.form-card {
  background: white;
  border-radius: 12px;
  padding: 30px;
  box-shadow: 0 4px 6px rgba(0, 0, 0, 0.08);
  border: 1px solid #e1e8ed;
}

.form-hint {
  color: #888;
  font-size: 0.8rem;
  margin-top: 4px;
  line-height: 1.4;
}
</style>
