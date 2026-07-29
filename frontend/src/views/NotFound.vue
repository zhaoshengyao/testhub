<template>
  <div class="not-found">
    <div class="not-found-content">
      <h1 class="error-code">404</h1>
      <p class="error-message">{{ $t('common.pageNotFound') || '页面不存在' }}</p>
      <p class="error-hint">{{ $t('common.pageNotFoundHint') || '您访问的页面可能已被删除或暂时不可用' }}</p>
      <el-button type="primary" @click="goHome">{{ $t('common.backToHome') || '返回首页' }}</el-button>
    </div>
  </div>
</template>

<script setup>
import { useRouter } from 'vue-router'

const router = useRouter()

const goHome = () => {
  router.push('/home')
}
</script>

<style scoped>
.not-found {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  background-color: #f5f5f5;
}

.not-found-content {
  text-align: center;
  padding: 40px;
}

.error-code {
  font-size: 120px;
  font-weight: bold;
  color: #1890ff;
  margin: 0;
  line-height: 1;
}

.error-message {
  font-size: 24px;
  color: #303133;
  margin: 20px 0 10px;
}

.error-hint {
  font-size: 14px;
  color: #909399;
  margin-bottom: 30px;
}
</style>
