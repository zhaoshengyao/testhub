<template>
  <el-option-group v-for="g in groups" :key="g.category" :label="g.label">
    <el-option
      v-for="p in g.options"
      :key="p.id"
      :label="p.name"
      :value="p.id"
    />
  </el-option-group>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  projects: { type: Array, default: () => [] }
})

const LABELS = {
  core: '通用',
  api: '接口测试',
  ui: 'UI自动化',
  app: 'APP自动化',
  mock: 'Mock服务'
}
const ORDER = ['core', 'api', 'ui', 'app', 'mock']

const groups = computed(() => {
  const map = {}
  for (const p of (props.projects || [])) {
    const cat = p.category || 'core'
    if (!map[cat]) {
      map[cat] = { category: cat, label: LABELS[cat] || cat, options: [] }
    }
    map[cat].options.push(p)
  }
  return ORDER.filter((k) => map[k]).map((k) => map[k])
})
</script>
