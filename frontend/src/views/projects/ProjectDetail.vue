<template>
  <div class="page-container">
    <div class="page-header">
      <h1 class="page-title">{{ $t('project.projectDetail') }}</h1>
      <el-button type="primary" @click="$router.back()">
        <el-icon><ArrowLeft /></el-icon>
        {{ $t('common.back') }}
      </el-button>
    </div>

    <div class="card-container">
      <el-tabs v-model="activeTab">
        <el-tab-pane :label="$t('project.projectInfo')" name="info">
          <div v-if="project">
            <el-descriptions :column="2" border>
              <el-descriptions-item :label="$t('project.projectName')">{{ project.name }}</el-descriptions-item>
              <el-descriptions-item :label="$t('project.status')">
                <el-tag :type="getStatusType(project.status)">{{ getStatusText(project.status) }}</el-tag>
              </el-descriptions-item>
              <el-descriptions-item :label="$t('project.owner')">{{ project.owner?.username }}</el-descriptions-item>
              <el-descriptions-item :label="$t('project.createdAt')">{{ formatDate(project.created_at) }}</el-descriptions-item>
              <el-descriptions-item :label="$t('project.projectDescription')" :span="2">{{ project.description || $t('project.noDescription') }}</el-descriptions-item>
            </el-descriptions>
          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('project.projectMembers')" name="members">
          <div class="members-section">
            <el-button type="primary" @click="showAddMemberDialog = true">{{ $t('project.addMember') }}</el-button>
            <el-table :data="project?.members || []" style="width: 100%; margin-top: 20px;">
              <el-table-column prop="user.username" :label="$t('project.username')" />
              <el-table-column prop="user.email" :label="$t('project.email')" />
              <el-table-column prop="role" :label="$t('project.role')" />
              <el-table-column prop="joined_at" :label="$t('project.joinedAt')">
                <template #default="{ row }">
                  {{ formatDate(row.joined_at) }}
                </template>
              </el-table-column>
              <el-table-column :label="$t('project.actions')" width="100">
                <template #default="{ row }">
                  <el-button size="small" type="danger" @click="removeMember(row)">{{ $t('common.delete') }}</el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </el-tab-pane>

        <el-tab-pane :label="$t('project.environments')" name="environments">
          <div class="environments-section">
            <el-button type="primary" @click="showAddEnvDialog = true">{{ $t('project.addEnvironment') }}</el-button>
            <el-table :data="project?.environments || []" style="width: 100%; margin-top: 20px;">
              <el-table-column prop="name" :label="$t('project.environmentName')" />
              <el-table-column prop="base_url" :label="$t('project.baseUrl')" />
              <el-table-column prop="description" :label="$t('project.description')" />
              <el-table-column prop="is_default" :label="$t('project.defaultEnvironment')">
                <template #default="{ row }">
                  <el-tag v-if="row.is_default" type="success">{{ $t('project.yes') }}</el-tag>
                  <span v-else>{{ $t('project.no') }}</span>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </el-tab-pane>
      </el-tabs>

    <!-- 添加环境弹窗（修复：按钮此前无对应弹窗，点击无响应） -->
    <el-dialog v-model="showAddEnvDialog" :title="$t('project.addEnvironment')" width="480px">
      <el-form :model="envForm" label-width="110px">
        <el-form-item :label="$t('project.environmentName')" required>
          <el-input v-model="envForm.name" />
        </el-form-item>
        <el-form-item :label="$t('project.baseUrl')" required>
          <el-input v-model="envForm.base_url" placeholder="https://..." />
        </el-form-item>
        <el-form-item :label="$t('project.description')">
          <el-input v-model="envForm.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item :label="$t('project.defaultEnvironment')">
          <el-switch v-model="envForm.is_default" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showAddEnvDialog = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="envSubmitting" @click="submitEnvironment">{{ $t('common.confirm') }}</el-button>
      </template>
    </el-dialog>

    <!-- 添加成员弹窗（同样修复死按钮；用户 ID 可在用户管理页查看） -->
    <el-dialog v-model="showAddMemberDialog" :title="$t('project.addMember')" width="480px">
      <el-form :model="memberForm" label-width="110px">
        <el-form-item :label="$t('project.userId')" required>
          <el-input-number v-model="memberForm.user_id" :min="1" style="width: 100%" />
        </el-form-item>
        <el-form-item :label="$t('project.role')">
          <el-select v-model="memberForm.role" style="width: 100%">
            <el-option label="admin" value="admin" />
            <el-option label="developer" value="developer" />
            <el-option label="tester" value="tester" />
            <el-option label="viewer" value="viewer" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showAddMemberDialog = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" :loading="memberSubmitting" @click="submitMember">{{ $t('common.confirm') }}</el-button>
      </template>
    </el-dialog>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import api from '@/utils/api'
import dayjs from 'dayjs'

const route = useRoute()
const { t } = useI18n()
const project = ref(null)
const activeTab = ref('info')
const showAddMemberDialog = ref(false)
const showAddEnvDialog = ref(false)

const fetchProject = async () => {
  try {
    const response = await api.get(`/projects/${route.params.id}/`)
    project.value = response.data
  } catch (error) {
    ElMessage.error(t('project.fetchDetailFailed'))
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

const removeMember = async (member) => {
  try {
    await api.delete(`/projects/${route.params.id}/members/${member.id}/`)
    ElMessage.success(t('project.memberDeleteSuccess'))
    fetchProject()
  } catch (error) {
    ElMessage.error(t('project.memberDeleteFailed'))
  }
}

// ── 添加环境（修复：按钮此前无对应弹窗，点击无响应）──
const envSubmitting = ref(false)
const envForm = ref({ name: '', base_url: '', description: '', is_default: false })

const submitEnvironment = async () => {
  if (!envForm.value.name || !envForm.value.base_url) {
    ElMessage.warning(t('project.envNameAndUrlRequired'))
    return
  }
  envSubmitting.value = true
  try {
    await api.post(`/projects/${route.params.id}/environments/`, {
      name: envForm.value.name,
      base_url: envForm.value.base_url,
      description: envForm.value.description,
      is_default: envForm.value.is_default,
    })
    ElMessage.success(t('project.environmentAddSuccess'))
    showAddEnvDialog.value = false
    envForm.value = { name: '', base_url: '', description: '', is_default: false }
    fetchProject()
  } catch (error) {
    // 兼容三类错误形态：字符串 detail / DRF 字段级 dict（如 {project:["该字段是必填项。"]}）/ 网络层无 response
    const data = error?.response?.data
    let msg = ''
    if (typeof data === 'string') {
      msg = data
    } else if (data && typeof data === 'object') {
      msg = data.error || data.detail || Object.entries(data)
        .map(([field, errs]) => `${field}: ${Array.isArray(errs) ? errs.join('; ') : errs}`)
        .join('；')
    }
    ElMessage.error(msg || t('project.environmentAddFailed'))
  } finally {
    envSubmitting.value = false
  }
}

// ── 添加成员（同样修复死按钮）──
const memberSubmitting = ref(false)
const memberForm = ref({ user_id: null, role: 'tester' })

const submitMember = async () => {
  if (!memberForm.value.user_id) {
    ElMessage.warning(t('project.userIdRequired'))
    return
  }
  memberSubmitting.value = true
  try {
    await api.post(`/projects/${route.params.id}/members/add/`, {
      user_id: memberForm.value.user_id,
      role: memberForm.value.role,
    })
    ElMessage.success(t('project.memberAddSuccess'))
    showAddMemberDialog.value = false
    memberForm.value = { user_id: null, role: 'tester' }
    fetchProject()
  } catch (error) {
    ElMessage.error(error?.response?.data?.error || error?.response?.data?.detail || t('project.memberAddFailed'))
  } finally {
    memberSubmitting.value = false
  }
}

onMounted(() => {
  fetchProject()
})

// 同路由不同记录跳转时重新加载详情
watch(() => route.params.id, () => {
  fetchProject()
})
</script>

<style lang="scss" scoped>
.members-section, .environments-section {
  padding: 20px 0;
}
</style>