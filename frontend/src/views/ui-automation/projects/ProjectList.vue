<template>
  <div />
</template>

<script setup>
import { onMounted } from 'vue'
import { useRouter } from 'vue-router'

// 方案 B（Phase 3·Ui）：UI 项目已并入统一主项目表，本页重定向到统一项目管理页，
// 避免后端 /ui-automation/projects/ 路由删除后出现 404（消除分批空窗）。
const router = useRouter()
onMounted(() => {
  router.replace({ path: '/projects', query: { category: 'ui' } })
})
</script>
