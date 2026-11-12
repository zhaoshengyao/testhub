<template>
  <div class="scenario-list">
    <!-- 工具栏 -->
    <el-card class="toolbar" shadow="never">
      <el-row :gutter="16">
        <el-col :span="5">
          <el-select
            v-model="projectFilter"
            placeholder="全部项目"
            clearable
            filterable
            style="width: 100%"
            @change="loadScenarios"
          >
            <ProjectOptions :projects="projectList" />
          </el-select>
        </el-col>
        <el-col :span="8">
          <el-input
            v-model="searchQuery"
            placeholder="搜索场景名称"
            clearable
            @clear="loadScenarios"
            @keyup.enter="loadScenarios"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
        </el-col>
        <el-col :span="11" class="text-right">
          <el-button @click="loadScenarios">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" @click="goCreate">
            <el-icon><Plus /></el-icon>
            新建场景
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <!-- 场景列表 -->
    <el-card class="table-card" shadow="never">
      <el-table v-loading="loading" :data="scenarios" stripe style="width: 100%">
        <el-table-column prop="name" label="场景名称" min-width="180" />
        <el-table-column prop="project_name" label="所属项目" width="140" />
        <el-table-column label="模式" width="100">
          <template #default="{ row }">
            <el-tag :type="row.mode === 'script' ? 'warning' : 'success'" size="small">
              {{ row.mode_display || (row.mode === 'script' ? '脚本模式' : '表单模式') }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="默认并发" width="100">
          <template #default="{ row }">{{ row.default_users }} 用户</template>
        </el-table-column>
        <el-table-column label="默认时长" width="100">
          <template #default="{ row }">{{ row.default_run_time }}</template>
        </el-table-column>
        <el-table-column prop="created_by_name" label="创建人" width="100" />
        <el-table-column label="更新时间" width="160">
          <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="220" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" size="small" text @click="openExecute(row)">
              执行
            </el-button>
            <el-button size="small" text @click="goEdit(row)">编辑</el-button>
            <el-button type="danger" size="small" text @click="handleDelete(row)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination">
        <el-pagination
          v-model:current-page="currentPage"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="loadScenarios"
          @current-change="loadScenarios"
        />
      </div>
    </el-card>

    <!-- 执行对话框 -->
    <el-dialog v-model="executeDialogVisible" title="发起压测执行" width="520px">
      <el-form label-width="100px">
        <el-form-item label="目标环境">
          <el-select
            v-model="executeForm.environment_id"
            placeholder="选择环境（决定压测目标 host）"
            clearable
            style="width: 100%"
            :loading="envLoading"
          >
            <el-option
              v-for="env in environments"
              :key="env.id"
              :label="`${env.name}（${env.base_url}）`"
              :value="env.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="并发用户数">
          <el-input-number v-model="executeForm.users" :min="1" :max="10000" />
        </el-form-item>
        <el-form-item label="每秒启动">
          <el-input-number v-model="executeForm.spawn_rate" :min="1" :max="1000" />
        </el-form-item>
        <el-form-item label="运行时长">
          <el-input v-model="executeForm.run_time" placeholder="如 30s / 1m / 5m" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="executeDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="executing" @click="confirmExecute">
          开始执行
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search, Refresh, Plus } from '@element-plus/icons-vue'
import {
  getScenarios,
  deleteScenario,
  executeScenario,
  getProjectEnvironments,
} from '@/api/perfTesting'
import { getProjects } from '@/api/projects'
import ProjectOptions from '@/components/ProjectOptions.vue'

const router = useRouter()

const loading = ref(false)
const scenarios = ref([])
const searchQuery = ref('')
const projectFilter = ref(null)
const projectList = ref([])
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)

const executeDialogVisible = ref(false)
const executing = ref(false)
const envLoading = ref(false)
const environments = ref([])
const currentScenario = ref(null)
const executeForm = ref({ environment_id: null, users: 10, spawn_rate: 1, run_time: '1m' })

const loadScenarios = async () => {
  loading.value = true
  try {
    const params = {
      page: currentPage.value,
      page_size: pageSize.value,
      search: searchQuery.value,
    }
    if (projectFilter.value) params.project = projectFilter.value
    const res = await getScenarios(params)
    scenarios.value = res.data.results || []
    total.value = res.data.count || 0
  } catch (error) {
    ElMessage.error('加载场景失败: ' + (error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

const loadEnvironments = async (projectId) => {
  environments.value = []
  executeForm.value.environment_id = null
  if (!projectId) return
  envLoading.value = true
  try {
    const res = await getProjectEnvironments(projectId, { page_size: 100 })
    environments.value = res.data.results || res.data || []
  } catch (error) {
    environments.value = []
  } finally {
    envLoading.value = false
  }
}

const openExecute = (row) => {
  currentScenario.value = row
  executeForm.value = {
    environment_id: null,
    users: row.default_users || 10,
    spawn_rate: row.default_spawn_rate || 1,
    run_time: row.default_run_time || '1m',
  }
  executeDialogVisible.value = true
  loadEnvironments(row.project)
}

const confirmExecute = async () => {
  if (!currentScenario.value) return
  executing.value = true
  try {
    await executeScenario(currentScenario.value.id, executeForm.value)
    ElMessage.success('已提交执行，可在执行记录中查看进度')
    executeDialogVisible.value = false
  } catch (error) {
    const detail = error.response?.data?.detail || error.message || '未知错误'
    ElMessage.error('执行失败: ' + detail)
  } finally {
    executing.value = false
  }
}

const goCreate = () => {
  router.push('/perf-testing/scenarios/new')
}

const goEdit = (row) => {
  router.push(`/perf-testing/scenarios/${row.id}/edit`)
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定要删除场景「${row.name}」吗？其历史执行记录会保留。`,
      '确认删除',
      { confirmButtonText: '确定', cancelButtonText: '取消', type: 'warning' }
    )
  } catch (e) {
    return
  }
  try {
    await deleteScenario(row.id)
    ElMessage.success('已删除')
    loadScenarios()
  } catch (error) {
    ElMessage.error('删除失败: ' + (error.message || '未知错误'))
  }
}

const formatDateTime = (value) => {
  if (!value) return '-'
  return value.replace('T', ' ').slice(0, 19)
}

onMounted(() => {
  getProjects({ page_size: 100 })
    .then((res) => {
      projectList.value = res.data.results || res.data || []
    })
    .catch(() => {})
  loadScenarios()
})
</script>

<style scoped lang="scss">
.scenario-list {
  padding: 20px;
}

.toolbar {
  margin-bottom: 20px;

  .text-right {
    text-align: right;
  }
}

.table-card {
  .pagination {
    margin-top: 20px;
    display: flex;
    justify-content: flex-end;
  }
}
</style>
