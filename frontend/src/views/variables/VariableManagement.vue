<template>
  <div class="variable-management">
    <div class="split-layout">
      <!-- 左侧：变量组列表 -->
      <div class="left-panel">
        <el-card shadow="never">
          <template #header>
            <div class="panel-header">
              <span class="panel-title">{{ $t('variables.groupList') }}</span>
              <el-button type="primary" size="small" @click="openGroupDialog(null)">
                {{ $t('variables.createGroup') }}
              </el-button>
            </div>
          </template>

          <!-- 筛选 -->
          <div class="filter-bar">
            <el-input
              v-model="groupSearch"
              :placeholder="$t('variables.searchPlaceholder')"
              clearable
              size="small"
              @input="fetchGroups"
            />
            <el-select v-model="groupScopeFilter" :placeholder="$t('variables.groupScope')" clearable size="small" style="width: 120px" @change="fetchGroups">
              <el-option :label="$t('variables.scopeGlobal')" value="GLOBAL" />
              <el-option :label="$t('variables.scopeProject')" value="PROJECT" />
              <el-option :label="$t('variables.scopeEnvironment')" value="ENVIRONMENT" />
            </el-select>
          </div>

          <!-- 变量组表格 -->
          <el-table
            :data="groups"
            v-loading="groupsLoading"
            highlight-current-row
            @current-change="handleGroupSelect"
            size="small"
            style="width: 100%"
          >
            <el-table-column prop="name" :label="$t('variables.groupName')" min-width="140" show-overflow-tooltip />
            <el-table-column prop="scope" :label="$t('variables.groupScope')" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="scopeTagType(row.scope)">{{ scopeText(row.scope) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="variable_count" :label="$t('variables.variableCount')" width="80" align="center" />
            <el-table-column :label="$t('common.actions')" width="100" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click.stop="openGroupDialog(row)">
                  {{ $t('common.edit') }}
                </el-button>
                <el-button link type="danger" size="small" @click.stop="handleDeleteGroup(row)">
                  {{ $t('common.delete') }}
                </el-button>
              </template>
            </el-table-column>
          </el-table>

          <div class="pagination-wrapper">
            <el-pagination
              v-model:current-page="groupPage"
              v-model:page-size="groupPageSize"
              :total="groupTotal"
              :page-sizes="[10, 20, 50]"
              layout="total, sizes, prev, pager, next"
              small
              @current-change="fetchGroups"
              @size-change="fetchGroups"
            />
          </div>
        </el-card>
      </div>

      <!-- 右侧：变量列表 -->
      <div class="right-panel">
        <el-card shadow="never">
          <template #header>
            <div class="panel-header">
              <span class="panel-title">
                {{ selectedGroup ? `${$t('variables.variableList')} - ${selectedGroup.name}` : $t('variables.variableList') }}
              </span>
              <div class="panel-actions">
                <el-button type="primary" size="small" :disabled="!selectedGroup" @click="openVariableDialog(null)">
                  {{ $t('variables.createVariable') }}
                </el-button>
              </div>
            </div>
          </template>

          <!-- 筛选 -->
          <div class="filter-bar">
            <el-input
              v-model="varSearch"
              :placeholder="$t('variables.searchPlaceholder')"
              clearable
              size="small"
              style="width: 200px"
              @input="fetchVariables"
            />
            <el-select v-model="varTypeFilter" :placeholder="$t('variables.filterByType')" clearable size="small" style="width: 110px" @change="fetchVariables">
              <el-option :label="$t('variables.allTypes')" value="" />
              <el-option :label="$t('variables.typeString')" value="string" />
              <el-option :label="$t('variables.typeSecret')" value="secret" />
              <el-option :label="$t('variables.typeNumber')" value="number" />
              <el-option :label="$t('variables.typeBoolean')" value="boolean" />
            </el-select>
            <el-select v-model="varActiveFilter" :placeholder="$t('variables.filterByActive')" clearable size="small" style="width: 110px" @change="fetchVariables">
              <el-option :label="$t('variables.activeOnly')" value="true" />
              <el-option :label="$t('variables.inactiveOnly')" value="false" />
            </el-select>
          </div>

          <!-- 变量表格 -->
          <el-table :data="variables" v-loading="varsLoading" size="small" style="width: 100%">
            <el-table-column prop="key" :label="$t('variables.variableKey')" min-width="140" show-overflow-tooltip />
            <el-table-column prop="value" :label="$t('variables.variableValue')" min-width="160" show-overflow-tooltip>
              <template #default="{ row }">
                <span v-if="row.type === 'secret'" class="secret-value">{{ $t('variables.secretMask') }}</span>
                <span v-else>{{ row.value }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="type" :label="$t('variables.variableType')" width="80">
              <template #default="{ row }">
                <el-tag size="small" :type="typeTagType(row.type)">{{ typeText(row.type) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="description" :label="$t('variables.variableDescription')" min-width="120" show-overflow-tooltip />
            <el-table-column prop="is_active" :label="$t('variables.variableActive')" width="80" align="center">
              <template #default="{ row }">
                <el-switch
                  v-model="row.is_active"
                  size="small"
                  @change="handleToggleActive(row)"
                />
              </template>
            </el-table-column>
            <el-table-column :label="$t('common.actions')" width="120" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="openVariableDialog(row)">
                  {{ $t('common.edit') }}
                </el-button>
                <el-button link type="danger" size="small" @click="handleDeleteVariable(row)">
                  {{ $t('common.delete') }}
                </el-button>
              </template>
            </el-table-column>
          </el-table>

          <div class="pagination-wrapper">
            <el-pagination
              v-model:current-page="varPage"
              v-model:page-size="varPageSize"
              :total="varTotal"
              :page-sizes="[10, 20, 50]"
              layout="total, sizes, prev, pager, next"
              small
              @current-change="fetchVariables"
              @size-change="fetchVariables"
            />
          </div>

          <!-- 无选中组提示 -->
          <el-empty v-if="!selectedGroup && !varsLoading" :description="$t('variables.groupRequired')" />
        </el-card>
      </div>
    </div>

    <!-- 变量组创建/编辑弹窗 -->
    <el-dialog
      v-model="groupDialogVisible"
      :title="editingGroup ? $t('variables.editGroup') : $t('variables.createGroup')"
      width="480px"
      destroy-on-close
    >
      <el-form :model="groupForm" :rules="groupRules" ref="groupFormRef" label-width="100px">
        <el-form-item :label="$t('variables.groupName')" prop="name">
          <el-input v-model="groupForm.name" />
        </el-form-item>
        <el-form-item :label="$t('variables.groupScope')" prop="scope">
          <el-radio-group v-model="groupForm.scope">
            <el-radio value="GLOBAL">{{ $t('variables.scopeGlobal') }}</el-radio>
            <el-radio value="PROJECT">{{ $t('variables.scopeProject') }}</el-radio>
            <el-radio value="ENVIRONMENT">{{ $t('variables.scopeEnvironment') }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="groupForm.scope !== 'GLOBAL'" :label="$t('variables.groupProject')" prop="project">
          <el-select v-model="groupForm.project" :placeholder="$t('variables.groupProject')" style="width: 100%">
            <ProjectOptions :projects="projects" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('variables.groupDescription')" prop="description">
          <el-input v-model="groupForm.description" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="groupDialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" @click="submitGroupForm">{{ $t('common.confirm') }}</el-button>
      </template>
    </el-dialog>

    <!-- 变量创建/编辑弹窗 -->
    <el-dialog
      v-model="varDialogVisible"
      :title="editingVar ? $t('variables.editVariable') : $t('variables.createVariable')"
      width="480px"
      destroy-on-close
    >
      <el-form :model="varForm" :rules="varRules" ref="varFormRef" label-width="100px">
        <el-form-item :label="$t('variables.variableKey')" prop="key">
          <el-input v-model="varForm.key" />
        </el-form-item>
        <el-form-item :label="$t('variables.variableType')" prop="type">
          <el-radio-group v-model="varForm.type">
            <el-radio value="string">{{ $t('variables.typeString') }}</el-radio>
            <el-radio value="secret">{{ $t('variables.typeSecret') }}</el-radio>
            <el-radio value="number">{{ $t('variables.typeNumber') }}</el-radio>
            <el-radio value="boolean">{{ $t('variables.typeBoolean') }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item :label="$t('variables.variableValue')" prop="value">
          <el-input
            v-if="varForm.type === 'secret' && editingVar"
            v-model="varForm.value"
            :placeholder="$t('variables.secretPlaceholder')"
            type="password"
            show-password
          />
          <el-input
            v-else
            v-model="varForm.value"
            :placeholder="$t('variables.valueRequired')"
          />
        </el-form-item>
        <el-form-item :label="$t('variables.variableDescription')">
          <el-input v-model="varForm.description" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="varDialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" @click="submitVarForm">{{ $t('common.confirm') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getVariableGroups, createVariableGroup, updateVariableGroup, deleteVariableGroup,
  getVariables, createVariable, updateVariable, deleteVariable, toggleVariableActive
} from '@/api/variables'
import api from '@/utils/api'
import ProjectOptions from '@/components/ProjectOptions.vue'

const { t } = useI18n()

// ========= 项目列表 =========
const projects = ref([])
async function fetchProjects() {
  try {
    const res = await api.get('/projects/')
    projects.value = res.data.results || res.data
  } catch (e) {
    console.error('Failed to fetch projects', e)
  }
}

// ========= 变量组 =========
const groups = ref([])
const groupsLoading = ref(false)
const groupSearch = ref('')
const groupScopeFilter = ref('')
const groupPage = ref(1)
const groupPageSize = ref(10)
const groupTotal = ref(0)
const selectedGroup = ref(null)

async function fetchGroups() {
  groupsLoading.value = true
  try {
    const params = {
      page: groupPage.value,
      page_size: groupPageSize.value,
    }
    if (groupSearch.value) params.search = groupSearch.value
    if (groupScopeFilter.value) params.scope = groupScopeFilter.value
    const res = await getVariableGroups(params)
    groups.value = res.data.results || res.data
    groupTotal.value = res.data.count || groups.value.length
  } catch (e) {
    console.error('Failed to fetch groups', e)
  } finally {
    groupsLoading.value = false
  }
}

function handleGroupSelect(row) {
  if (!row) return
  if (selectedGroup.value?.id === row.id) return
  selectedGroup.value = row
  fetchVariables()
}

// 变量组弹窗
const groupDialogVisible = ref(false)
const editingGroup = ref(null)
const groupFormRef = ref(null)
const groupForm = reactive({
  name: '',
  scope: 'GLOBAL',
  project: null,
  description: '',
})
const groupRules = computed(() => ({
  name: [{ required: true, message: t('variables.keyRequired'), trigger: 'blur' }],
  scope: [{ required: true, message: t('variables.groupRequired'), trigger: 'change' }],
  project: [{
    required: groupForm.scope !== 'GLOBAL',
    message: t('variables.groupRequired'),
    trigger: 'change'
  }],
}))

function openGroupDialog(row) {
  editingGroup.value = row
  if (row) {
    groupForm.name = row.name
    groupForm.scope = row.scope
    groupForm.project = row.project
    groupForm.description = row.description || ''
  } else {
    groupForm.name = ''
    groupForm.scope = 'GLOBAL'
    groupForm.project = null
    groupForm.description = ''
  }
  groupDialogVisible.value = true
}

async function submitGroupForm() {
  const valid = await groupFormRef.value?.validate().catch(() => false)
  if (!valid) return

  try {
    const payload = { ...groupForm }
    if (payload.scope === 'GLOBAL') payload.project = null
    if (editingGroup.value) {
      await updateVariableGroup(editingGroup.value.id, payload)
      ElMessage.success(t('variables.updateSuccess'))
    } else {
      await createVariableGroup(payload)
      ElMessage.success(t('variables.createSuccess'))
    }
    groupDialogVisible.value = false
    fetchGroups()
  } catch (e) {
    const msg = e.response?.data?.name?.[0] || e.response?.data?.detail || e.message
    ElMessage.error(msg)
  }
}

async function handleDeleteGroup(row) {
  try {
    await ElMessageBox.confirm(t('variables.deleteConfirm'), t('common.confirm'), { type: 'warning' })
    await deleteVariableGroup(row.id)
    ElMessage.success(t('variables.deleteSuccess'))
    if (selectedGroup.value?.id === row.id) {
      selectedGroup.value = null
      variables.value = []
    }
    fetchGroups()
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

// ========= 变量 =========
const variables = ref([])
const varsLoading = ref(false)
const varSearch = ref('')
const varTypeFilter = ref('')
const varActiveFilter = ref('')
const varPage = ref(1)
const varPageSize = ref(10)
const varTotal = ref(0)

async function fetchVariables() {
  if (!selectedGroup.value) return
  varsLoading.value = true
  try {
    const params = {
      group_id: selectedGroup.value.id,
      page: varPage.value,
      page_size: varPageSize.value,
    }
    if (varSearch.value) params.search = varSearch.value
    if (varTypeFilter.value) params.type = varTypeFilter.value
    if (varActiveFilter.value) params.is_active = varActiveFilter.value
    const res = await getVariables(params)
    variables.value = res.data.results || res.data
    varTotal.value = res.data.count || variables.value.length
  } catch (e) {
    console.error('Failed to fetch variables', e)
  } finally {
    varsLoading.value = false
  }
}

// 变量弹窗
const varDialogVisible = ref(false)
const editingVar = ref(null)
const varFormRef = ref(null)
const varForm = reactive({
  key: '',
  value: '',
  type: 'string',
  description: '',
})
const varRules = computed(() => ({
  key: [{ required: true, message: t('variables.keyRequired'), trigger: 'blur' }],
  value: [{ required: !editingVar.value, message: t('variables.valueRequired'), trigger: 'blur' }],
  type: [{ required: true, message: t('variables.variableType'), trigger: 'change' }],
}))

function openVariableDialog(row) {
  editingVar.value = row
  if (row) {
    varForm.key = row.key
    varForm.type = row.type
    varForm.value = row.type === 'secret' ? '' : row.value
    varForm.description = row.description || ''
  } else {
    varForm.key = ''
    varForm.value = ''
    varForm.type = 'string'
    varForm.description = ''
  }
  varDialogVisible.value = true
}

async function submitVarForm() {
  const valid = await varFormRef.value?.validate().catch(() => false)
  if (!valid) return

  try {
    const payload = {
      group: selectedGroup.value.id,
      key: varForm.key,
      type: varForm.type,
      value: varForm.value || '',
      description: varForm.description,
    }
    if (editingVar.value) {
      await updateVariable(editingVar.value.id, payload)
      ElMessage.success(t('variables.updateSuccess'))
    } else {
      const res = await createVariable(payload)
      variables.value.unshift(res.data)
      ElMessage.success(t('variables.createSuccess'))
    }
    varDialogVisible.value = false
    await fetchVariables()
    await fetchGroups() // 更新 variable_count
  } catch (e) {
    const msg = e.response?.data?.key?.[0] || e.response?.data?.detail || e.message
    ElMessage.error(msg)
  }
}

async function handleDeleteVariable(row) {
  try {
    await ElMessageBox.confirm(t('variables.deleteVariableConfirm'), t('common.confirm'), { type: 'warning' })
    await deleteVariable(row.id)
    ElMessage.success(t('variables.deleteSuccess'))
    fetchVariables()
    fetchGroups()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error(e.message)
  }
}

async function handleToggleActive(row) {
  try {
    await toggleVariableActive(row.id)
    ElMessage.success(t('variables.updateSuccess'))
  } catch (e) {
    row.is_active = !row.is_active // 回滚
    ElMessage.error(e.message)
  }
}

// Type 显示
function typeTagType(type) {
  const map = { string: '', secret: 'danger', number: 'warning', boolean: 'success' }
  return map[type] || 'info'
}
function typeText(type) {
  const map = { string: t('variables.typeString'), secret: t('variables.typeSecret'), number: t('variables.typeNumber'), boolean: t('variables.typeBoolean') }
  return map[type] || type
}

// 初始化
onMounted(() => {
  fetchProjects()
  fetchGroups()
})
</script>

<style scoped>
.variable-management {
  height: 100%;
}

.split-layout {
  display: flex;
  gap: 16px;
  height: 100%;
}

.left-panel {
  width: 360px;
  min-width: 320px;
  flex-shrink: 0;
}

.right-panel {
  flex: 1;
  min-width: 0;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.panel-title {
  font-size: 16px;
  font-weight: 600;
}

.panel-actions {
  display: flex;
  gap: 8px;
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

.secret-value {
  color: #909399;
  font-style: italic;
}

:deep(.el-card) {
  height: 100%;
}

:deep(.el-card__body) {
  overflow: auto;
}
</style>
