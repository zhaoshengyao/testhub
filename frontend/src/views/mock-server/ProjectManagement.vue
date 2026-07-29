<template>
  <div class="mock-project-management">
    <div class="page-header">
      <h2>{{ $t('mockServer.projectManagement') }}</h2>
      <el-button type="primary" @click="showCreateDialog">
        <el-icon><Plus /></el-icon>
        {{ $t('common.create') }}
      </el-button>
    </div>

    <!-- 搜索和筛选 -->
    <div class="filter-bar">
      <el-input v-model="searchQuery" :placeholder="$t('common.search')" clearable style="width: 300px" @clear="loadProjects" @keyup.enter="loadProjects">
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <el-select v-model="statusFilter" :placeholder="$t('mockServer.filterStatus')" clearable style="width: 150px; margin-left: 12px" @change="loadProjects">
        <el-option label="活跃" value="ACTIVE" />
        <el-option label="停用" value="INACTIVE" />
      </el-select>
    </div>

    <!-- 项目列表 -->
    <el-table :data="projects" v-loading="loading" stripe>
      <el-table-column prop="name" :label="$t('mockServer.projectName')" min-width="180" />
      <el-table-column prop="project_key" :label="$t('mockServer.projectKey')" min-width="120">
        <template #default="{ row }">
          <el-tag size="small" type="info">{{ row.project_key }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="mock_url" :label="$t('mockServer.mockUrl')" min-width="200">
        <template #default="{ row }">
          <div class="mock-url-cell">
            <el-link :href="row.mock_url" target="_blank" type="primary" :underline="false">{{ row.mock_url }}</el-link>
            <el-button size="small" text @click="copyUrl(row.mock_url)">
              <el-icon><CopyDocument /></el-icon>
            </el-button>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="status" :label="$t('mockServer.status')" width="100">
        <template #default="{ row }">
          <el-tag :type="row.status === 'ACTIVE' ? 'success' : 'danger'" size="small">
            {{ row.status === 'ACTIVE' ? $t('mockServer.active') : $t('mockServer.inactive') }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="route_count" :label="$t('mockServer.routeCount')" width="100" />
      <el-table-column prop="owner" :label="$t('mockServer.owner')" width="120">
        <template #default="{ row }">{{ row.owner?.username || '-' }}</template>
      </el-table-column>
      <el-table-column prop="created_at" :label="$t('common.createdAt')" width="170">
        <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
      </el-table-column>
      <el-table-column :label="$t('common.actions')" width="280" fixed="right">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="viewRoutes(row)">
            <el-icon><List /></el-icon> {{ $t('mockServer.viewRoutes') }}
          </el-button>
          <el-button size="small" text type="warning" @click="toggleStatus(row)">
            <el-icon><Switch /></el-icon> {{ $t('mockServer.toggleStatus') }}
          </el-button>
          <el-button size="small" text type="info" @click="regenerateKey(row)">
            <el-icon><RefreshRight /></el-icon> {{ $t('mockServer.regenerateKey') }}
          </el-button>
          <el-button size="small" text type="danger" @click="deleteProject(row)">
            <el-icon><Delete /></el-icon> {{ $t('common.delete') }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 创建/编辑弹窗 -->
    <el-dialog v-model="dialogVisible" :title="isEdit ? $t('common.edit') : $t('common.create')" width="500px">
      <el-form ref="formRef" :model="formData" :rules="formRules" label-width="100px">
        <el-form-item :label="$t('mockServer.projectName')" prop="name">
          <el-input v-model="formData.name" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.description')" prop="description">
          <el-input v-model="formData.description" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.corsEnabled')">
          <el-switch v-model="formData.cors_enabled" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.baseUrl')">
          <el-input v-model="formData.base_url" :placeholder="$t('mockServer.baseUrlPlaceholder')" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" @click="submitForm">{{ $t('common.confirm') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getMockProjects, createMockProject, updateMockProject, deleteMockProject,
  regenerateProjectKey, toggleProjectStatus
} from '@/api/mock-server'

const router = useRouter()
const projects = ref([])
const loading = ref(false)
const searchQuery = ref('')
const statusFilter = ref('')
const dialogVisible = ref(false)
const isEdit = ref(false)
const formRef = ref(null)

const formData = reactive({
  id: null,
  name: '',
  description: '',
  cors_enabled: true,
  base_url: '',
})

const formRules = {
  name: [{ required: true, message: '请输入项目名称', trigger: 'blur' }],
}

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString('zh-CN')
}

async function loadProjects() {
  loading.value = true
  try {
    const params = {}
    if (searchQuery.value) params.search = searchQuery.value
    if (statusFilter.value) params.status = statusFilter.value
    const res = await getMockProjects(params)
    projects.value = res.data?.results || res.data || []
  } catch (e) {
    ElMessage.error('加载项目列表失败')
  }
  loading.value = false
}

function showCreateDialog() {
  isEdit.value = false
  formData.id = null
  formData.name = ''
  formData.description = ''
  formData.cors_enabled = true
  formData.base_url = ''
  dialogVisible.value = true
}

async function submitForm() {
  await formRef.value.validate()
  try {
    if (isEdit.value) {
      await updateMockProject(formData.id, formData)
      ElMessage.success('更新成功')
    } else {
      await createMockProject(formData)
      ElMessage.success('创建成功')
    }
    dialogVisible.value = false
    loadProjects()
  } catch (e) {
    ElMessage.error(isEdit.value ? '更新失败' : '创建失败')
  }
}

function viewRoutes(row) {
  router.push(`/mock-server/routes?project=${row.id}`)
}

async function toggleStatus(row) {
  try {
    await toggleProjectStatus(row.id)
    ElMessage.success('状态切换成功')
    loadProjects()
  } catch (e) {
    ElMessage.error('状态切换失败')
  }
}

async function regenerateKey(row) {
  try {
    await ElMessageBox.confirm('重新生成项目标识后，原URL将失效，确定继续？', '警告', { type: 'warning' })
    const res = await regenerateProjectKey(row.id)
    ElMessage.success(`新标识: ${res.data.project_key}`)
    loadProjects()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error('重新生成失败')
  }
}

async function deleteProject(row) {
  try {
    await ElMessageBox.confirm(`确定删除项目 "${row.name}"？`, '确认删除', { type: 'danger' })
    await deleteMockProject(row.id)
    ElMessage.success('删除成功')
    loadProjects()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error('删除失败')
  }
}

function copyUrl(url) {
  navigator.clipboard.writeText(url).then(() => ElMessage.success('URL已复制'))
}

onMounted(() => loadProjects())
</script>

<style scoped>
.mock-project-management { padding: 20px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
.filter-bar { margin-bottom: 16px; display: flex; }
.mock-url-cell { display: flex; align-items: center; gap: 4px; }
</style>
