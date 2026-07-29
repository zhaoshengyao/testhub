<template>
  <div class="variable-group-management">
    <el-card shadow="never">
      <template #header>
        <div class="page-header">
          <span class="page-title">{{ $t('variables.groupList') }}</span>
          <el-button type="primary" @click="openGroupDialog(null)">
            {{ $t('variables.createGroup') }}
          </el-button>
        </div>
      </template>

      <!-- 筛选栏 -->
      <div class="filter-bar">
        <el-input
          v-model="filters.search"
          :placeholder="$t('variables.searchPlaceholder')"
          clearable
          style="width: 240px"
          @input="fetchData"
        />
        <el-select v-model="filters.scope" :placeholder="$t('variables.groupScope')" clearable style="width: 140px" @change="fetchData">
          <el-option :label="$t('variables.scopeGlobal')" value="GLOBAL" />
          <el-option :label="$t('variables.scopeProject')" value="PROJECT" />
          <el-option :label="$t('variables.scopeEnvironment')" value="ENVIRONMENT" />
        </el-select>
        <el-select v-model="filters.project" :placeholder="$t('variables.groupProject')" clearable style="width: 160px" @change="fetchData">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
      </div>

      <!-- 表格 -->
      <el-table :data="groups" v-loading="loading" style="width: 100%">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="name" :label="$t('variables.groupName')" min-width="160" show-overflow-tooltip />
        <el-table-column prop="scope" :label="$t('variables.groupScope')" width="100">
          <template #default="{ row }">
            <el-tag :type="scopeTagType(row.scope)">{{ scopeText(row.scope) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="project" :label="$t('variables.groupProject')" width="140">
          <template #default="{ row }">
            <span v-if="row.project">{{ getProjectName(row.project) }}</span>
            <span v-else>{{ $t('variables.noProject') }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="variable_count" :label="$t('variables.variableCount')" width="90" align="center" />
        <el-table-column prop="description" :label="$t('variables.groupDescription')" min-width="160" show-overflow-tooltip />
        <el-table-column prop="created_by_name" :label="$t('common.creator')" width="100" />
        <el-table-column prop="created_at" :label="$t('common.createdAt')" width="160">
          <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
        </el-table-column>
        <el-table-column :label="$t('common.actions')" width="140" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="openGroupDialog(row)">
              {{ $t('common.edit') }}
            </el-button>
            <el-button link type="danger" size="small" @click="handleDelete(row)">
              {{ $t('common.delete') }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination-wrapper">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50]"
          layout="total, sizes, prev, pager, next"
          @current-change="fetchData"
          @size-change="fetchData"
        />
      </div>
    </el-card>

    <!-- 创建/编辑弹窗 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editing ? $t('variables.editGroup') : $t('variables.createGroup')"
      width="480px"
      destroy-on-close
    >
      <el-form :model="form" :rules="rules" ref="formRef" label-width="100px">
        <el-form-item :label="$t('variables.groupName')" prop="name">
          <el-input v-model="form.name" />
        </el-form-item>
        <el-form-item :label="$t('variables.groupScope')" prop="scope">
          <el-radio-group v-model="form.scope">
            <el-radio value="GLOBAL">{{ $t('variables.scopeGlobal') }}</el-radio>
            <el-radio value="PROJECT">{{ $t('variables.scopeProject') }}</el-radio>
            <el-radio value="ENVIRONMENT">{{ $t('variables.scopeEnvironment') }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.scope !== 'GLOBAL'" :label="$t('variables.groupProject')" prop="project">
          <el-select v-model="form.project" :placeholder="$t('variables.groupProject')" style="width: 100%">
            <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('variables.groupDescription')">
          <el-input v-model="form.description" type="textarea" :rows="3" />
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
import { ref, reactive, computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getVariableGroups, createVariableGroup, updateVariableGroup, deleteVariableGroup
} from '@/api/variables'
import api from '@/utils/api'

const { t } = useI18n()

// 项目列表
const projects = ref([])
async function fetchProjects() {
  try {
    const res = await api.get('/projects/')
    projects.value = res.data.results || res.data
  } catch (e) {
    console.error('Failed to fetch projects', e)
  }
}
function getProjectName(projectId) {
  const p = projects.value.find(item => item.id === projectId)
  return p ? p.name : projectId
}

// 数据
const groups = ref([])
const loading = ref(false)
const page = ref(1)
const pageSize = ref(10)
const total = ref(0)
const filters = reactive({
  search: '',
  scope: '',
  project: '',
})

async function fetchData() {
  loading.value = true
  try {
    const params = {
      page: page.value,
      page_size: pageSize.value,
    }
    if (filters.search) params.search = filters.search
    if (filters.scope) params.scope = filters.scope
    if (filters.project) params.project = filters.project
    const res = await getVariableGroups(params)
    groups.value = res.data.results || res.data
    total.value = res.data.count || groups.value.length
  } catch (e) {
    console.error('Failed to fetch groups', e)
  } finally {
    loading.value = false
  }
}

// 弹窗
const dialogVisible = ref(false)
const editing = ref(null)
const formRef = ref(null)
const form = reactive({
  name: '',
  scope: 'GLOBAL',
  project: null,
  description: '',
})
const rules = computed(() => ({
  name: [{ required: true, message: t('variables.keyRequired'), trigger: 'blur' }],
  scope: [{ required: true, message: t('variables.groupRequired'), trigger: 'change' }],
  project: [{
    required: form.scope !== 'GLOBAL',
    message: t('variables.groupRequired'),
    trigger: 'change'
  }],
}))

function openGroupDialog(row) {
  editing.value = row
  if (row) {
    form.name = row.name
    form.scope = row.scope
    form.project = row.project
    form.description = row.description || ''
  } else {
    form.name = ''
    form.scope = 'GLOBAL'
    form.project = null
    form.description = ''
  }
  dialogVisible.value = true
}

async function submitForm() {
  const valid = await formRef.value?.validate().catch(() => false)
  if (!valid) return

  try {
    const payload = { ...form }
    if (payload.scope === 'GLOBAL') payload.project = null
    if (editing.value) {
      await updateVariableGroup(editing.value.id, payload)
      ElMessage.success(t('variables.updateSuccess'))
    } else {
      await createVariableGroup(payload)
      ElMessage.success(t('variables.createSuccess'))
    }
    dialogVisible.value = false
    fetchData()
  } catch (e) {
    const msg = e.response?.data?.name?.[0] || e.response?.data?.detail || e.message
    ElMessage.error(msg)
  }
}

async function handleDelete(row) {
  try {
    await ElMessageBox.confirm(t('variables.deleteConfirm'), t('common.confirm'), { type: 'warning' })
    await deleteVariableGroup(row.id)
    ElMessage.success(t('variables.deleteSuccess'))
    fetchData()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error(e.message)
  }
}

// Scope 显示
function scopeTagType(scope) {
  const map = { GLOBAL: '', PROJECT: 'warning', ENVIRONMENT: 'success' }
  return map[scope] || 'info'
}
function scopeText(scope) {
  const map = { GLOBAL: t('variables.scopeGlobal'), PROJECT: t('variables.scopeProject'), ENVIRONMENT: t('variables.scopeEnvironment') }
  return map[scope] || scope
}

function formatDate(dateStr) {
  if (!dateStr) return ''
  return new Date(dateStr).toLocaleString()
}

onMounted(() => {
  fetchProjects()
  fetchData()
})
</script>

<style scoped>
.variable-group-management {
  height: 100%;
}

.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.page-title {
  font-size: 16px;
  font-weight: 600;
}

.filter-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.pagination-wrapper {
  margin-top: 12px;
  display: flex;
  justify-content: center;
}
</style>
