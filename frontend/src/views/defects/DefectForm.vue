<template>
  <div class="defect-form">
    <el-card shadow="never">
      <template #header>
        <span>{{ isEdit ? $t('defects.editDefect') : $t('defects.createDefect') }}</span>
      </template>

      <el-form ref="formRef" :model="form" :rules="rules" label-width="120px" style="max-width: 700px">
        <el-form-item :label="$t('defects.title')" prop="title">
          <el-input v-model="form.title" :placeholder="$t('defects.titlePlaceholder')" />
        </el-form-item>

        <el-form-item :label="$t('defects.project')" prop="project">
          <el-select v-model="form.project" :placeholder="$t('defects.selectProject')" filterable style="width: 100%">
            <ProjectOptions :projects="projects" />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('defects.severity')">
          <el-select v-model="form.severity" style="width: 100%">
            <el-option v-for="s in severityOptions" :key="s.value" :label="s.label" :value="s.value" />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('defects.priority')">
          <el-select v-model="form.priority" style="width: 100%">
            <el-option v-for="p in priorityOptions" :key="p.value" :label="p.label" :value="p.value" />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('defects.category')">
          <el-select v-model="form.category" style="width: 100%">
            <el-option v-for="c in categoryOptions" :key="c.value" :label="c.label" :value="c.value" />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('defects.assignee')">
          <el-select v-model="form.assignee_id" clearable filterable style="width: 100%">
            <el-option v-for="u in users" :key="u.id" :label="u.username" :value="u.id" />
          </el-select>
        </el-form-item>

        <el-form-item :label="$t('defects.description')" prop="description">
          <el-input v-model="form.description" type="textarea" :rows="4" />
        </el-form-item>

        <el-divider content-position="left">{{ $t('defects.reproInfo') }}</el-divider>

        <el-form-item :label="$t('defects.environment')">
          <el-input v-model="form.environment" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item :label="$t('defects.stepsToReproduce')">
          <el-input v-model="form.steps_to_reproduce" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="$t('defects.expectedResult')">
          <el-input v-model="form.expected_result" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item :label="$t('defects.actualResult')">
          <el-input v-model="form.actual_result" type="textarea" :rows="2" />
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="saving" @click="onSave">{{ $t('common.save') }}</el-button>
          <el-button @click="$router.back()">{{ $t('common.cancel') }}</el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { getDefect, createDefect, updateDefect } from '@/api/defects'
import api from '@/utils/api'
import ProjectOptions from '@/components/ProjectOptions.vue'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const isEdit = computed(() => !!route.params.id)
const formRef = ref()
const saving = ref(false)
const projects = ref([])
const users = ref([])

const form = reactive({
  title: '', description: '', category: 'functional',
  project: null, severity: 'minor', priority: 'medium',
  assignee_id: null,
  environment: '', steps_to_reproduce: '', expected_result: '', actual_result: '',
})

const rules = {
  title: [{ required: true, message: t('defects.titleRequired'), trigger: 'blur' }],
  project: [{ required: true, message: t('defects.projectRequired'), trigger: 'change' }],
  description: [{ required: true, message: t('defects.descriptionRequired'), trigger: 'blur' }],
}

const severityOptions = [
  { value: 'critical', label: t('defects.severityCritical') },
  { value: 'major', label: t('defects.severityMajor') },
  { value: 'minor', label: t('defects.severityMinor') },
  { value: 'trivial', label: t('defects.severityTrivial') },
]
const priorityOptions = [
  { value: 'urgent', label: t('defects.priorityUrgent') },
  { value: 'high', label: t('defects.priorityHigh') },
  { value: 'medium', label: t('defects.priorityMedium') },
  { value: 'low', label: t('defects.priorityLow') },
]
const categoryOptions = [
  { value: 'functional', label: t('defects.categoryFunctional') },
  { value: 'performance', label: t('defects.categoryPerformance') },
  { value: 'interface', label: t('defects.categoryInterface') },
  { value: 'security', label: t('defects.categorySecurity') },
  { value: 'compatibility', label: t('defects.categoryCompatibility') },
  { value: 'other', label: t('defects.categoryOther') },
]

const onSave = async () => {
  try {
    await formRef.value.validate()
    saving.value = true
    if (isEdit.value) {
      await updateDefect(route.params.id, form)
      ElMessage.success(t('defects.updateSuccess'))
    } else {
      await createDefect(form)
      ElMessage.success(t('defects.createSuccess'))
    }
    router.push('/testcases/defects')
  } catch (e) {
    if (e.response?.data) {
      const errs = Object.values(e.response.data).flat()
      ElMessage.error(errs[0] || t('defects.saveFailed'))
    }
  } finally {
    saving.value = false
  }
}

const loadDefect = async () => {
  if (!isEdit.value) return
  try {
    const resp = await getDefect(route.params.id)
    const d = resp.data
    Object.assign(form, {
      title: d.title, description: d.description, category: d.category,
      project: d.project, severity: d.severity, priority: d.priority,
      assignee_id: d.assignee?.id || null,
      environment: d.environment, steps_to_reproduce: d.steps_to_reproduce,
      expected_result: d.expected_result, actual_result: d.actual_result,
    })
  } catch { ElMessage.error(t('defects.fetchFailed')) }
}

onMounted(async () => {
  try {
    const [projResp, userResp] = await Promise.all([api.get('/projects/'), api.get('/users/')])
    projects.value = projResp.data.results || projResp.data
    users.value = userResp.data.results || userResp.data
  } catch { /* ignore */ }
  loadDefect()
})
</script>
