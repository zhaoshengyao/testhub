<template>
  <div class="page-container">
    <div class="page-title">工具健康</div>

    <el-alert
      type="info"
      :closable="false"
      title="能力边界"
      description="本系统不做运行时渗透探测（DAST 未启用），仅覆盖 SAST / SCA / 密钥泄露 / 接口安全规则测试。Node SCA 依赖 npm，无 Node 环境时自动降级。pip-audit 需要联网查询漏洞库。"
      show-icon
      style="margin-bottom: 16px"
    />

    <el-card v-loading="loading">
      <el-table :data="items">
        <el-table-column label="引擎" prop="engine" width="160" />
        <el-table-column label="工具" prop="tool" width="120" />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.available ? 'success' : 'warning'" size="small">
              {{ row.available ? '可用' : '不可用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="版本" prop="version" width="120" />
        <el-table-column label="解析来源" prop="resolved_by" width="160" />
        <el-table-column label="说明" prop="purpose" />
        <el-table-column label="路径" prop="path" show-overflow-tooltip />
        <el-table-column label="错误" prop="error" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.error" style="color: #f56c6c">{{ row.error }}</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { secApi } from '@/api/securityTesting'

const loading = ref(false)
const items = ref([])
const notices = ref([])

const load = async () => {
  loading.value = true
  try {
    const { data } = await secApi.toolHealth(true)
    items.value = data.tools
    notices.value = data.notices
  } finally {
    loading.value = false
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
</style>