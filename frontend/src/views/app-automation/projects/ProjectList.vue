<template>
  <div class="redirect-tip">
    <el-empty description="APP 项目已统一到「项目管理」，正在跳转…" />
  </div>
</template>

<script setup>
import { onMounted } from 'vue'
import { useRouter } from 'vue-router'

// 方案 B Phase 1：APP 项目已并入主项目表 projects.Project（category='app'），
// 统一管理入口为「项目管理」页（/projects）。此处直接跳转，避免旧接口 404。
const router = useRouter()
onMounted(() => {
  router.replace({ path: '/projects', query: { category: 'app' } })
})
</script>

<style scoped>
.redirect-tip {
  padding: 60px 0;
  display: flex;
  justify-content: center;
}
</style>
