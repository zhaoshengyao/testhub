<template>
  <el-select
    v-model="selectedEnvId"
    :placeholder="placeholder"
    class="env-selector"
    clearable
    @change="handleChange"
  >
    <el-option :label="noEnvironmentLabel" :value="null" />
    <el-option-group v-if="globalEnvs.length" :label="globalGroupLabel">
      <el-option
        v-for="env in globalEnvs"
        :key="env.id"
        :label="env.name"
        :value="env.id"
      />
    </el-option-group>
    <el-option-group v-if="projectEnvs.length" :label="projectGroupLabel">
      <el-option
        v-for="env in projectEnvs"
        :key="env.id"
        :label="env.name"
        :value="env.id"
      />
    </el-option-group>
  </el-select>
</template>

<script setup>
import { ref, computed, watch, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/utils/api'
import { useAppStore } from '@/stores/app'

const props = defineProps({
  projectId: { type: [Number, String], default: null },
  placeholder: { type: String, default: '环境' },
  noEnvironmentLabel: { type: String, default: '无环境' },
  globalGroupLabel: { type: String, default: '全局环境' },
  projectGroupLabel: { type: String, default: '项目环境' },
})

const emit = defineEmits(['change', 'update:modelValue'])

const appStore = useAppStore()
const globalEnvs = ref([])
const projectEnvs = ref([])

const selectedEnvId = computed({
  get: () => appStore.globalEnvironmentId,
  set: (val) => appStore.setGlobalEnvironment(val),
})

const loadEnvironments = async () => {
  try {
    const requests = [
      api.get('/api-testing/environments/', { params: { project__isnull: true } }),
    ]
    if (props.projectId) {
      requests.push(
        api.get('/api-testing/environments/', { params: { project: props.projectId } })
      )
    }

    const responses = await Promise.all(requests)
    globalEnvs.value = responses[0].data.results || responses[0].data || []
    if (responses[1]) {
      projectEnvs.value = responses[1].data.results || responses[1].data || []
    } else {
      projectEnvs.value = []
    }
  } catch (error) {
    console.error('Load environments failed:', error)
    globalEnvs.value = []
    projectEnvs.value = []
  }
}

const handleChange = (val) => {
  // computed setter 已调用 setGlobalEnvironment，此处只触发事件
  emit('change', val)
  emit('update:modelValue', val)
}

watch(() => props.projectId, () => {
  loadEnvironments()
})

onMounted(() => {
  loadEnvironments()
})

defineExpose({ loadEnvironments })
</script>

<style scoped>
.env-selector {
  width: 160px;
}
</style>
