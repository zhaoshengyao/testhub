<template>
  <div class="defect-list">
    <!-- 筛选栏 -->
    <el-card class="filter-card" shadow="never">
      <div class="filter-bar">
        <el-input v-model="filters.search" :placeholder="$t('defects.searchPlaceholder')" clearable style="width: 240px" @input="debouncedSearch" />
        <el-select v-model="filters.status" :placeholder="$t('defects.status')" clearable style="width: 130px" @change="fetchData">
          <el-option v-for="s in statusOptions" :key="s.value" :label="s.label" :value="s.value" />
        </el-select>
        <el-select v-model="filters.severity" :placeholder="$t('defects.severity')" clearable style="width: 130px" @change="fetchData">
          <el-option v-for="s in severityOptions" :key="s.value" :label="s.label" :value="s.value" />
        </el-select>
        <el-select v-model="filters.priority" :placeholder="$t('defects.priority')" clearable style="width: 130px" @change="fetchData">
          <el-option v-for="p in priorityOptions" :key="p.value" :label="p.label" :value="p.value" />
        </el-select>
        <el-select v-model="filters.project" :placeholder="$t('defects.project')" clearable style="width: 160px" @change="fetchData">
          <ProjectOptions :projects="projects" />
        </el-select>
        <div class="filter-actions">
          <el-button type="primary" @click="goCreate">{{ $t('defects.createDefect') }}</el-button>
          <el-button v-if="selectedIds.length > 0" type="danger" @click="handleBatchDelete">{{ $t('defects.batchDelete') }}</el-button>
        </div>
      </div>
    </el-card>

    <!-- 列表表格 -->
    <el-card shadow="never" class="table-card">
      <el-table :data="defects" v-loading="loading" @selection-change="onSelectionChange" row-key="id" @row-click="goDetail">
        <el-table-column type="selection" width="45" />
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="title" :label="$t('defects.title')" min-width="200" show-overflow-tooltip />
        <el-table-column prop="status" :label="$t('defects.status')" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)">{{ getStatusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="severity" :label="$t('defects.severity')" width="100">
          <template #default="{ row }">
            <el-tag :type="severityTagType(row.severity)">{{ getSeverityText(row.severity) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="priority" :label="$t('defects.priority')" width="90">
          <template #default="{ row }">{{ getPriorityText(row.priority) }}</template>
        </el-table-column>
        <el-table-column prop="project_name" :label="$t('defects.project')" width="140" show-overflow-tooltip />
        <el-table-column prop="created_by" :label="$t('defects.reporter')" width="100">
          <template #default="{ row }">{{ row.created_by?.username || '-' }}</template>
        </el-table-column>
        <el-table-column prop="assignee" :label="$t('defects.assignee')" width="100">
          <template #default="{ row }">{{ row.assignee?.username || '-' }}</template>
        </el-table-column>
        <el-table-column prop="created_at" :label="$t('defects.createdAt')" width="160">
          <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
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
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { debounce } from 'lodash-es'
import { getDefects, batchDeleteDefects } from '@/api/defects'
import api from '@/utils/api'
import ProjectOptions from '@/components/ProjectOptions.vue'

const router = useRouter()
const { t } = useI18n()

const loading = ref(false)
const defects = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const selectedIds = ref([])
const projects = ref([])

const filters = reactive({ search: '', status: '', severity: '', priority: '', project: '' })

const statusOptions = [
  { value: 'open', label: t('defects.statusOpen') },
  { value: 'in_progress', label: t('defects.statusInProgress') },
  { value: 'resolved', label: t('defects.statusResolved') },
  { value: 'closed', label: t('defects.statusClosed') },
  { value: 'reopened', label: t('defects.statusReopened') },
]
const severityOptions = [
  { value: 'critical', label: t('defects.severityCritical') },
  { value: 'major', label: t('defects.severityMajor') },
  { value: 'minor', label: t('defects.severityMinor') },
  { value: 'trivial', label: t('defects.severityTrivial') },
]
const priorityOptions = [
  { value: 'urgent', label: t('defects.priorityUrgent') },
  { value: 'high', label: t('defects.priorityHigh') },
  { value: 'medium', label: t('defects.priorityMedium') },
  { value: 'low', label: t('defects.priorityLow') },
]

const statusTagType = (s) => ({ open: 'danger', in_progress: 'warning', resolved: 'success', closed: 'info', reopened: 'danger' }[s] || '')
const severityTagType = (s) => ({ critical: 'danger', major: 'danger', minor: 'warning', trivial: 'info' }[s] || '')
const getStatusText = (s) => statusOptions.find(o => o.value === s)?.label || s
const getSeverityText = (s) => severityOptions.find(o => o.value === s)?.label || s
const getPriorityText = (p) => priorityOptions.find(o => o.value === p)?.label || p
const formatDate = (dt) => dt ? new Date(dt).toLocaleString('zh-CN', { hour12: false }) : ''

const fetchData = async () => {
  loading.value = true
  try {
    const params = { page: page.value, page_size: pageSize.value, ...filters }
    Object.keys(params).forEach(k => { if (!params[k]) delete params[k] })
    const resp = await getDefects(params)
    defects.value = resp.data.results || resp.data
    total.value = resp.data.count || defects.value.length
  } catch (e) {
    ElMessage.error(t('defects.fetchFailed'))
  } finally {
    loading.value = false
  }
}

const debouncedSearch = debounce(() => { page.value = 1; fetchData() }, 300)

const onSelectionChange = (rows) => { selectedIds.value = rows.map(r => r.id) }

const goCreate = () => router.push('/testcases/defects/create')
const goDetail = (row) => router.push(`/testcases/defects/${row.id}`)

const handleBatchDelete = async () => {
  try {
    await ElMessageBox.confirm(t('defects.batchDeleteConfirm'), t('common.confirm'), { type: 'warning' })
    await batchDeleteDefects(selectedIds.value)
    ElMessage.success(t('defects.deleteSuccess'))
    fetchData()
  } catch { /* cancelled */ }
}

const loadProjects = async () => {
  try {
    const resp = await api.get('/projects/')
    projects.value = resp.data.results || resp.data
  } catch { /* ignore */ }
}

onMounted(() => { fetchData(); loadProjects() })
</script>

<style scoped>
.filter-card { margin-bottom: 12px; }
.filter-bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.filter-actions { margin-left: auto; display: flex; gap: 8px; }
.table-card { margin-bottom: 12px; }
.pagination-wrapper { margin-top: 16px; display: flex; justify-content: flex-end; }
:deep(.el-table__row) { cursor: pointer; }
</style>
