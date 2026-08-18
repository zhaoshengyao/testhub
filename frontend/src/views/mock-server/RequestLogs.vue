<template>
  <div class="mock-request-logs">
    <div class="page-header">
      <h2>{{ $t('mockServer.requestLogs') }}</h2>
    </div>

    <!-- 筛选 -->
    <div class="filter-bar">
      <el-select v-model="projectId" :placeholder="$t('mockServer.selectProject')" clearable style="width: 250px" @change="loadLogs">
        <ProjectOptions :projects="projectList" />
      </el-select>
      <el-select v-model="methodFilter" :placeholder="$t('mockServer.filterMethod')" clearable style="width: 120px; margin-left: 12px" @change="loadLogs">
        <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH']" :key="m" :label="m" :value="m" />
      </el-select>
      <el-select v-model="matchedFilter" :placeholder="$t('mockServer.filterMatched')" clearable style="width: 120px; margin-left: 12px" @change="loadLogs">
        <el-option label="匹配" value="true" />
        <el-option label="未匹配" value="false" />
      </el-select>
      <el-button v-if="projectId" type="danger" plain style="margin-left: 12px" @click="clearLogs">
        <el-icon><Delete /></el-icon> {{ $t('mockServer.clearLogs') }}
      </el-button>
    </div>

    <!-- 日志列表 -->
    <el-table :data="logs" v-loading="loading" stripe>
      <el-table-column type="expand">
        <template #default="{ row }">
          <div class="log-detail">
            <div class="detail-section">
              <h4>{{ $t('mockServer.requestInfo') }}</h4>
              <div class="detail-item">
                <span class="label">{{ $t('mockServer.requestHeaders') }}:</span>
                <pre>{{ formatJson(row.request_headers) }}</pre>
              </div>
              <div v-if="row.request_body" class="detail-item">
                <span class="label">{{ $t('mockServer.requestBody') }}:</span>
                <pre>{{ formatBody(row.request_body) }}</pre>
              </div>
              <div v-if="row.request_query_params && Object.keys(row.request_query_params).length" class="detail-item">
                <span class="label">{{ $t('mockServer.queryParams') }}:</span>
                <pre>{{ formatJson(row.request_query_params) }}</pre>
              </div>
            </div>
            <div class="detail-section">
              <h4>{{ $t('mockServer.responseInfo') }}</h4>
              <div class="detail-item">
                <span class="label">{{ $t('mockServer.responseHeaders') }}:</span>
                <pre>{{ formatJson(row.response_headers) }}</pre>
              </div>
              <div v-if="row.response_body" class="detail-item">
                <span class="label">{{ $t('mockServer.responseBody') }}:</span>
                <pre>{{ formatBody(row.response_body) }}</pre>
              </div>
            </div>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="request_method" :label="$t('mockServer.method')" width="90">
        <template #default="{ row }">
          <el-tag :type="methodTagType(row.request_method)" size="small" effect="dark">{{ row.request_method }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="request_path" :label="$t('mockServer.path')" min-width="200" />
      <el-table-column prop="response_status" :label="$t('mockServer.statusCode')" width="100">
        <template #default="{ row }">
          <el-tag :type="statusCodeTagType(row.response_status)" size="small">{{ row.response_status }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="matched" :label="$t('mockServer.matched')" width="90">
        <template #default="{ row }">
          <el-tag :type="row.matched ? 'success' : 'danger'" size="small">
            {{ row.matched ? $t('mockServer.matchedYes') : $t('mockServer.matchedNo') }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="route_name" :label="$t('mockServer.matchedRoute')" min-width="140">
        <template #default="{ row }">{{ row.route_name || '-' }}</template>
      </el-table-column>
      <el-table-column prop="ip_address" :label="$t('mockServer.ip')" width="130">
        <template #default="{ row }">{{ row.ip_address || '-' }}</template>
      </el-table-column>
      <el-table-column prop="latency_ms" :label="$t('mockServer.latency')" width="90">
        <template #default="{ row }">{{ row.latency_ms }}ms</template>
      </el-table-column>
      <el-table-column prop="created_at" :label="$t('mockServer.requestTime')" width="170">
        <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
      </el-table-column>
    </el-table>

    <!-- 分页 -->
    <div class="pagination-bar">
      <el-pagination
        v-model:current-page="currentPage"
        v-model:page-size="pageSize"
        :total="total"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next"
        @current-change="loadLogs"
        @size-change="loadLogs"
      />
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { getMockProjects, getMockLogs, clearProjectLogs } from '@/api/mock-server'
import ProjectOptions from '@/components/ProjectOptions.vue'

const logs = ref([])
const projectList = ref([])
const loading = ref(false)
const projectId = ref(null)
const methodFilter = ref('')
const matchedFilter = ref('')
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)

function formatDate(dateStr) {
  if (!dateStr) return '-'
  return new Date(dateStr).toLocaleString('zh-CN')
}

function formatJson(data) {
  if (data === undefined || data === null) return '(空)'
  if (typeof data === 'object' && Object.keys(data).length === 0) return '(空)'
  if (typeof data === 'string') {
    if (!data.trim()) return '(空)'
    return formatBody(data)
  }
  try { return JSON.stringify(data, null, 2) } catch { return String(data) }
}

function formatBody(body) {
  try {
    const parsed = JSON.parse(body)
    return JSON.stringify(parsed, null, 2)
  } catch { return body }
}

function methodTagType(method) {
  const map = { GET: 'success', POST: 'warning', PUT: '', DELETE: 'danger', PATCH: 'info' }
  return map[method] || ''
}

function statusCodeTagType(code) {
  if (code >= 200 && code < 300) return 'success'
  if (code >= 400) return 'danger'
  return ''
}

async function loadProjects() {
  try {
    const res = await getMockProjects()
    projectList.value = res.data?.results || res.data || []
  } catch (e) { ElMessage.error('加载项目失败') }
}

async function loadLogs() {
  loading.value = true
  try {
    const params = { page: currentPage.value, page_size: pageSize.value }
    if (projectId.value) params.project = projectId.value
    if (methodFilter.value) params.request_method = methodFilter.value
    if (matchedFilter.value) params.matched = matchedFilter.value === 'true'
    const res = await getMockLogs(params)
    logs.value = res.data?.results || res.data || []
    total.value = res.data?.count || logs.value.length
  } catch (e) { ElMessage.error('加载日志失败') }
  loading.value = false
}

async function clearLogs() {
  try {
    await ElMessageBox.confirm('确定清除该项目所有请求日志？', '确认', { type: 'warning' })
    await clearProjectLogs(projectId.value)
    ElMessage.success('日志已清除')
    loadLogs()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error('清除失败')
  }
}

onMounted(async () => {
  await loadProjects()
  await loadLogs()
})
</script>

<style scoped>
.mock-request-logs { padding: 20px; }
.page-header { margin-bottom: 20px; }
.filter-bar { margin-bottom: 16px; display: flex; align-items: center; }
.pagination-bar { margin-top: 16px; display: flex; justify-content: right; }
.log-detail { padding: 16px; }
.detail-section { margin-bottom: 16px; }
.detail-section h4 { margin: 0 0 8px 0; font-size: 14px; color: #303133; }
.detail-item { margin-bottom: 8px; }
.detail-item .label { font-weight: 500; color: #606266; }
.detail-item pre { background: #f5f7fa; padding: 8px; border-radius: 4px; font-size: 12px; max-height: 200px; overflow: auto; }
</style>
