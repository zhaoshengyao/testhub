<template>
  <div class="page-container">
    <div class="page-header">
      <h1 class="page-title">{{ $t('project.projectManagement') }}</h1>
      <el-button type="primary" @click="handleCreateProject">
        <el-icon><Plus /></el-icon>
        {{ $t('project.newProject') }}
      </el-button>
    </div>

    <div class="card-container">
      <div class="filter-bar">
        <el-row :gutter="20">
          <el-col :span="6">
            <el-input
              v-model="searchText"
              :placeholder="$t('project.searchPlaceholder')"
              clearable
              @input="handleSearch"
            >
              <template #prefix>
                <el-icon><Search /></el-icon>
              </template>
            </el-input>
          </el-col>
          <el-col :span="4">
            <el-select v-model="statusFilter" :placeholder="$t('project.statusFilter')" clearable @change="handleFilter">
              <el-option :label="$t('project.active')" value="active" />
              <el-option :label="$t('project.paused')" value="paused" />
              <el-option :label="$t('project.completed')" value="completed" />
              <el-option :label="$t('project.archived')" value="archived" />
            </el-select>
          </el-col>
          <el-col :span="4">
            <el-select v-model="categoryFilter" :placeholder="$t('project.categoryFilter')" clearable @change="handleFilter">
              <el-option :label="$t('project.categoryAll')" value="" />
              <el-option :label="$t('project.categoryCore')" value="core" />
              <el-option :label="$t('project.categoryApi')" value="api" />
              <el-option :label="$t('project.categoryUi')" value="ui" />
              <el-option :label="$t('project.categoryApp')" value="app" />
              <el-option :label="$t('project.categoryMock')" value="mock" />
            </el-select>
          </el-col>
        </el-row>
      </div>
      
      <el-table :data="projects" v-loading="loading" style="width: 100%">
        <el-table-column prop="name" :label="$t('project.projectName')" min-width="200">
          <template #default="{ row }">
            <el-link @click="goToProject(row.id)" type="primary">
              {{ row.name }}
            </el-link>
          </template>
        </el-table-column>
        <el-table-column prop="description" :label="$t('project.description')" min-width="300" show-overflow-tooltip />
        <el-table-column prop="status" :label="$t('project.status')" width="100">
          <template #default="{ row }">
            <el-tag :type="getStatusType(row.status)">{{ getStatusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="owner.username" :label="$t('project.owner')" width="120" />
        <el-table-column prop="created_at" :label="$t('project.createdAt')" width="180">
          <template #default="{ row }">
            {{ formatDate(row.created_at) }}
          </template>
        </el-table-column>
        <el-table-column :label="$t('project.actions')" width="150" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click="editProject(row)">{{ $t('common.edit') }}</el-button>
            <el-button size="small" type="danger" @click="deleteProject(row)">{{ $t('common.delete') }}</el-button>
          </template>
        </el-table-column>
      </el-table>
      
      <div class="pagination-container">
        <el-pagination
          v-model:current-page="currentPage"
          :page-size="pageSize"
          :total="total"
          layout="total, prev, pager, next"
          @current-change="handlePageChange"
        />
      </div>
    </div>
    
    <!-- 创建/编辑项目对话框 -->
    <el-dialog
      :title="isEdit ? $t('project.editProject') : $t('project.createProject')"
      v-model="showCreateDialog"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :modal="true"
      :destroy-on-close="false"
      width="600px"
      @close="handleDialogClose"
    >
      <el-form ref="formRef" :model="form" :rules="rules" label-width="100px">
        <el-form-item :label="$t('project.projectName')" prop="name">
          <el-input v-model="form.name" :placeholder="$t('project.projectNamePlaceholder')" />
        </el-form-item>
        <el-form-item :label="$t('project.projectDescription')" prop="description">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="4"
            :placeholder="$t('project.projectDescriptionPlaceholder')"
          />
        </el-form-item>
        <el-form-item :label="$t('project.status')" prop="status">
          <el-select v-model="form.status" :placeholder="$t('project.selectStatus')">
            <el-option :label="$t('project.active')" value="active" />
            <el-option :label="$t('project.paused')" value="paused" />
            <el-option :label="$t('project.completed')" value="completed" />
            <el-option :label="$t('project.archived')" value="archived" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('project.category')" prop="category">
          <el-select v-model="form.category" :placeholder="$t('project.selectCategory')">
            <el-option :label="$t('project.categoryCore')" value="core" />
            <el-option :label="$t('project.categoryApi')" value="api" />
            <el-option :label="$t('project.categoryUi')" value="ui" />
            <el-option :label="$t('project.categoryApp')" value="app" />
            <el-option :label="$t('project.categoryMock')" value="mock" />
          </el-select>
        </el-form-item>

        <!-- 方案 B：按项目类型展示专属字段 -->
        <el-form-item v-if="form.category === 'api'" :label="$t('project.projectType')" prop="project_type">
          <el-select v-model="form.project_type" :placeholder="$t('project.selectCategory')">
            <el-option label="HTTP" value="HTTP" />
            <el-option label="WebSocket" value="WEBSOCKET" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.category === 'ui'" :label="$t('project.uiBaseUrl')" prop="ui_base_url">
          <el-input v-model="form.ui_base_url" placeholder="https://..." />
        </el-form-item>
        <template v-if="form.category === 'mock'">
          <el-form-item :label="$t('project.mockBaseUrl')" prop="mock_base_url">
            <el-input v-model="form.mock_base_url" :placeholder="$t('project.mockBaseUrl')" />
          </el-form-item>
          <el-form-item :label="$t('project.corsEnabled')">
            <el-switch v-model="form.cors_enabled" />
          </el-form-item>
          <el-form-item :label="$t('project.isPublic')">
            <el-switch v-model="form.is_public" />
          </el-form-item>
          <el-form-item v-if="isEdit && form.project_key" :label="$t('project.projectKey')">
            <el-input :model-value="form.project_key" readonly />
          </el-form-item>
        </template>
      </el-form>

      <template #footer>
        <el-button @click="showCreateDialog = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" @click="handleSubmit" :loading="submitting">
          {{ isEdit ? $t('project.update') : $t('project.create') }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, computed } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '@/utils/api'
import dayjs from 'dayjs'

const router = useRouter()
const route = useRoute()
const { t } = useI18n()
const loading = ref(false)
const submitting = ref(false)
const showCreateDialog = ref(false)
const isEdit = ref(false)
const formRef = ref()

const projects = ref([])
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)
const searchText = ref('')
const statusFilter = ref('')
const categoryFilter = ref('')

const form = reactive({
  id: null,
  name: '',
  description: '',
  status: 'active',
  category: 'core',
  // 方案 B：各测试类型专属字段
  project_type: '',
  ui_base_url: '',
  mock_base_url: '',
  cors_enabled: true,
  is_public: true,
  project_key: ''
})

const rules = {
  name: [
    { required: true, message: computed(() => t('project.projectNameRequired')), trigger: 'blur' },
    { min: 2, max: 200, message: computed(() => t('project.projectNameLength')), trigger: 'blur' }
  ],
  status: [
    { required: true, message: computed(() => t('project.projectStatusRequired')), trigger: 'change' }
  ]
}

const fetchProjects = async () => {
  loading.value = true
  try {
    const params = {
      page: currentPage.value,
      search: searchText.value,
      status: statusFilter.value,
      category: categoryFilter.value
    }
    const response = await api.get('/projects/', { params })
    projects.value = response.data.results
    total.value = response.data.count
  } catch (error) {
    ElMessage.error(t('project.fetchListFailed'))
  } finally {
    loading.value = false
  }
}

const handleSearch = () => {
  currentPage.value = 1
  fetchProjects()
}

const handleFilter = () => {
  currentPage.value = 1
  fetchProjects()
}

const handlePageChange = () => {
  fetchProjects()
}

const goToProject = (id) => {
  router.push(`/projects/${id}`)
}

const handleCreateProject = () => {
  resetForm()
  showCreateDialog.value = true
}

const editProject = (project) => {
  isEdit.value = true
  form.id = project.id
  form.name = project.name
  form.description = project.description
  form.status = project.status
  form.category = project.category || 'core'
  form.project_type = project.project_type || ''
  form.ui_base_url = project.ui_base_url || ''
  form.mock_base_url = project.mock_base_url || ''
  form.cors_enabled = project.cors_enabled !== undefined ? project.cors_enabled : true
  form.is_public = project.is_public !== undefined ? project.is_public : true
  form.project_key = project.project_key || ''
  showCreateDialog.value = true
}

const handleDialogClose = () => {
  resetForm()
}

const resetForm = () => {
  form.id = null
  form.name = ''
  form.description = ''
  form.status = 'active'
  form.category = 'core'
  form.project_type = ''
  form.ui_base_url = ''
  form.mock_base_url = ''
  form.cors_enabled = true
  form.is_public = true
  form.project_key = ''
  isEdit.value = false
  // 清除表单验证错误
  if (formRef.value) {
    formRef.value.clearValidate()
  }
}

// 仅提交与当前项目类型相关的字段，避免向 DRF 发送空字符串触发 choice 校验失败
const buildPayload = () => {
  const payload = {
    name: form.name,
    description: form.description,
    status: form.status,
    category: form.category
  }
  if (form.category === 'api') payload.project_type = form.project_type || ''
  if (form.category === 'ui') payload.ui_base_url = form.ui_base_url || ''
  if (form.category === 'mock') {
    payload.mock_base_url = form.mock_base_url || ''
    payload.cors_enabled = form.cors_enabled
    payload.is_public = form.is_public
  }
  return payload
}

const handleSubmit = async () => {
  if (!formRef.value) return

  await formRef.value.validate(async (valid) => {
    if (valid) {
      submitting.value = true
      try {
        if (isEdit.value) {
          await api.put(`/projects/${form.id}/`, buildPayload())
          ElMessage.success(t('project.updateSuccess'))
        } else {
          await api.post('/projects/', buildPayload())
          ElMessage.success(t('project.createSuccess'))
        }
        showCreateDialog.value = false
        resetForm()
        fetchProjects()
      } catch (error) {
        ElMessage.error(isEdit.value ? t('project.updateFailed') : t('project.createFailed'))
      } finally {
        submitting.value = false
      }
    }
  })
}

const deleteProject = async (project) => {
  try {
    await ElMessageBox.confirm(t('project.deleteConfirm'), t('common.warning'), {
      confirmButtonText: t('common.confirm'),
      cancelButtonText: t('common.cancel'),
      type: 'warning'
    })

    await api.delete(`/projects/${project.id}/`)
    ElMessage.success(t('project.deleteSuccess'))
    fetchProjects()
  } catch (error) {
    if (error !== 'cancel') {
      ElMessage.error(t('project.deleteFailed'))
    }
  }
}

const getStatusType = (status) => {
  const typeMap = {
    active: 'success',
    paused: 'warning',
    completed: 'info',
    archived: 'info'
  }
  return typeMap[status] || 'info'
}

const getStatusText = (status) => {
  const textMap = {
    active: t('project.active'),
    paused: t('project.paused'),
    completed: t('project.completed'),
    archived: t('project.archived')
  }
  return textMap[status] || status
}

const formatDate = (dateString) => {
  return dayjs(dateString).format('YYYY-MM-DD HH:mm')
}

onMounted(() => {
  if (route.query.category) {
    categoryFilter.value = String(route.query.category)
  }
  fetchProjects()
})
</script>

<style lang="scss" scoped>
.filter-bar {
  margin-bottom: 20px;
}

.pagination-container {
  margin-top: 20px;
  display: flex;
  justify-content: center;
}

@media screen and (max-width: 1920px) {
  .filter-bar {
    margin-bottom: 18px;
  }
  
  .pagination-container {
    margin-top: 18px;
  }
}

@media screen and (max-width: 1600px) {
  .filter-bar {
    margin-bottom: 16px;
  }
  
  .pagination-container {
    margin-top: 16px;
  }
}

@media screen and (max-width: 1440px) {
  .filter-bar {
    margin-bottom: 14px;
  }
  
  .pagination-container {
    margin-top: 14px;
  }
}

@media screen and (max-width: 1366px) {
  .filter-bar {
    margin-bottom: 12px;
  }
  
  .pagination-container {
    margin-top: 12px;
  }
}

@media screen and (max-width: 1280px) {
  .filter-bar {
    margin-bottom: 12px;
  }
  
  .pagination-container {
    margin-top: 12px;
  }
}

@media screen and (max-width: 1024px) {
  .filter-bar {
    margin-bottom: 10px;
    
    :deep(.el-row) {
      flex-direction: column;
      
      .el-col {
        width: 100%;
        margin-bottom: 10px;
      }
    }
  }
  
  .pagination-container {
    margin-top: 10px;
    
    :deep(.el-pagination) {
      flex-wrap: wrap;
      justify-content: center;
    }
  }
}

@media screen and (max-width: 768px) {
  .page-header {
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
  }
  
  .filter-bar {
    margin-bottom: 8px;
  }
  
  .pagination-container {
    margin-top: 8px;
    
    :deep(.el-pagination) {
      :deep(.el-pagination__sizes),
      :deep(.el-pagination__jump) {
        display: none;
      }
    }
  }
  
  :deep(.el-dialog) {
    width: 95% !important;
    margin: 0 auto;
  }
}

@media screen and (max-width: 480px) {
  .page-header {
    :deep(.el-button) {
      width: 100%;
    }
  }
  
  .filter-bar {
    margin-bottom: 6px;
  }
  
  .pagination-container {
    margin-top: 6px;
  }
  
  :deep(.el-table) {
    font-size: 12px;
    
    .el-button {
      padding: 5px 8px;
      font-size: 12px;
    }
  }
  
  :deep(.el-dialog) {
    width: 98% !important;
  }
}
</style>