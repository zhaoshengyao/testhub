<template>
  <div class="mock-route-management">
    <div class="page-header">
      <div>
        <h2>{{ $t('mockServer.routeManagement') }}</h2>
        <span v-if="currentProject" class="project-badge">
          {{ currentProject.name }} ({{ currentProject.project_key }})
        </span>
      </div>
      <div>
        <el-button @click="goBack">
          <el-icon><ArrowLeft /></el-icon> {{ $t('common.back') }}
        </el-button>
        <el-button type="primary" @click="showCreateDialog">
          <el-icon><Plus /></el-icon> {{ $t('common.create') }}
        </el-button>
      </div>
    </div>

    <!-- 筛选 -->
    <div class="filter-bar">
      <el-select v-model="projectId" :placeholder="$t('mockServer.selectProject')" style="width: 250px" @change="onProjectChange">
        <el-option v-for="p in projectList" :key="p.id" :label="p.name" :value="p.id" />
      </el-select>
      <el-select v-model="methodFilter" :placeholder="$t('mockServer.filterMethod')" clearable style="width: 120px; margin-left: 12px" @change="loadRoutes">
        <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH','OPTIONS','HEAD','ANY']" :key="m" :label="m" :value="m" />
      </el-select>
    </div>

    <!-- 路由列表 -->
    <el-table :data="routes" v-loading="loading" stripe>
      <el-table-column prop="name" :label="$t('mockServer.routeName')" min-width="160" />
      <el-table-column prop="method" :label="$t('mockServer.method')" width="90">
        <template #default="{ row }">
          <el-tag :type="methodTagType(row.method)" size="small" effect="dark">{{ row.method }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="path" :label="$t('mockServer.path')" min-width="200" />
      <el-table-column prop="status_code" :label="$t('mockServer.statusCode')" width="100">
        <template #default="{ row }">
          <el-tag :type="statusCodeTagType(row.status_code)" size="small">{{ row.status_code }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="content_type" :label="$t('mockServer.contentType')" width="120">
        <template #default="{ row }">{{ contentTypeLabel(row.content_type) }}</template>
      </el-table-column>
      <el-table-column prop="latency_ms" :label="$t('mockServer.latency')" width="90">
        <template #default="{ row }">{{ row.latency_ms }}ms</template>
      </el-table-column>
      <el-table-column prop="is_active" :label="$t('mockServer.isActive')" width="80">
        <template #default="{ row }">
          <el-switch v-model="row.is_active" @change="toggleActive(row)" />
        </template>
      </el-table-column>
      <el-table-column prop="priority" :label="$t('mockServer.priority')" width="80" />
      <el-table-column :label="$t('common.actions')" width="200" fixed="right">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="editRoute(row)">
            <el-icon><Edit /></el-icon> {{ $t('common.edit') }}
          </el-button>
          <el-button size="small" text type="info" @click="testMatch(row)">
            <el-icon><Aim /></el-icon> {{ $t('mockServer.testMatch') }}
          </el-button>
          <el-button size="small" text type="danger" @click="deleteRoute(row)">
            <el-icon><Delete /></el-icon> {{ $t('common.delete') }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 创建/编辑弹窗 -->
    <el-dialog v-model="dialogVisible" :title="isEdit ? $t('common.edit') : $t('common.create')" width="600px" :close-on-click-modal="false">
      <el-form ref="formRef" :model="formData" :rules="formRules" label-width="120px">
        <el-form-item :label="$t('mockServer.routeName')" prop="name">
          <el-input v-model="formData.name" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.selectProject')" prop="project">
          <el-select v-model="formData.project" style="width: 100%">
            <el-option v-for="p in projectList" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('mockServer.method')" prop="method">
          <el-select v-model="formData.method" style="width: 100%">
            <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH','OPTIONS','HEAD','ANY']" :key="m" :label="m" :value="m" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('mockServer.path')" prop="path">
          <el-input v-model="formData.path" :placeholder="$t('mockServer.pathPlaceholder')" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.statusCode')" prop="status_code">
          <el-input-number v-model="formData.status_code" :min="100" :max="599" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.contentType')">
          <el-select v-model="formData.content_type" style="width: 100%">
            <el-option v-for="ct in contentTypes" :key="ct.value" :label="ct.label" :value="ct.value" />
          </el-select>
        </el-form-item>
        <el-form-item :label="$t('mockServer.responseHeaders')">
          <el-input v-model="formData.response_headers_str" type="textarea" :rows="3" :placeholder='{"X-Custom": "value"}' />
          <div class="form-tip">{{ $t('mockServer.headersTip') }}</div>
        </el-form-item>
        <el-form-item :label="$t('mockServer.responseBody')">
          <el-input v-model="formData.response_body" type="textarea" :rows="6" :placeholder="$t('mockServer.bodyPlaceholder')" />
          <div class="form-tip">{{ $t('mockServer.bodyTip') }}</div>
        </el-form-item>
        <el-form-item :label="$t('mockServer.latency')">
          <el-input-number v-model="formData.latency_ms" :min="0" :max="30000" :step="100" />
          <span style="margin-left: 8px">ms</span>
        </el-form-item>
        <el-form-item :label="$t('mockServer.priority')">
          <el-input-number v-model="formData.priority" :min="0" :max="100" />
          <div class="form-tip">{{ $t('mockServer.priorityTip') }}</div>
        </el-form-item>
        <el-form-item :label="$t('mockServer.description')">
          <el-input v-model="formData.description" type="textarea" :rows="2" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">{{ $t('common.cancel') }}</el-button>
        <el-button type="primary" @click="submitForm">{{ $t('common.confirm') }}</el-button>
      </template>
    </el-dialog>

    <!-- 测试匹配弹窗 -->
    <el-dialog v-model="testDialogVisible" :title="$t('mockServer.testMatch')" width="400px">
      <el-form label-width="80px">
        <el-form-item :label="$t('mockServer.testPath')">
          <el-input v-model="testData.path" placeholder="/users/42" />
        </el-form-item>
        <el-form-item :label="$t('mockServer.testMethod')">
          <el-select v-model="testData.method" style="width: 100%">
            <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH']" :key="m" :label="m" :value="m" />
          </el-select>
        </el-form-item>
      </el-form>
      <div v-if="testResult" class="test-result">
        <el-result :icon="testResult.matches ? 'success' : 'error'" :title="testResult.matches ? '匹配成功' : '不匹配'">
          <template #extra>
            <div v-if="testResult.matches">
              <p>路径参数: {{ JSON.stringify(testResult.path_params) }}</p>
            </div>
            <div>
              <p>方法匹配: {{ testResult.matches_method ? '✓' : '✗' }}</p>
              <p>路径匹配: {{ testResult.matches_path ? '✓' : '✗' }}</p>
            </div>
          </template>
        </el-result>
      </div>
      <template #footer>
        <el-button @click="testDialogVisible = false">{{ $t('common.close') }}</el-button>
        <el-button type="primary" @click="runTest">{{ $t('mockServer.runTest') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, computed } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  getMockProjects, getMockRoutes, createMockRoute, updateMockRoute,
  deleteMockRoute, toggleRouteActive, testRouteMatch
} from '@/api/mock-server'

const router = useRouter()
const route = useRoute()
const routes = ref([])
const projectList = ref([])
const loading = ref(false)
const projectId = ref(null)
const methodFilter = ref('')
const dialogVisible = ref(false)
const testDialogVisible = ref(false)
const isEdit = ref(false)
const formRef = ref(null)
const currentRouteId = ref(null)

const contentTypes = [
  { value: 'application/json', label: 'JSON' },
  { value: 'text/html', label: 'HTML' },
  { value: 'text/plain', label: '纯文本' },
  { value: 'application/xml', label: 'XML' },
  { value: 'application/javascript', label: 'JavaScript' },
]

const formData = reactive({
  project: null,
  name: '',
  path: '/api/',
  method: 'GET',
  status_code: 200,
  content_type: 'application/json',
  response_headers_str: '{}',
  response_body: '{"message": "success"}',
  latency_ms: 0,
  priority: 0,
  description: '',
})

const testData = reactive({ path: '', method: 'GET' })
const testResult = ref(null)

const formRules = {
  name: [{ required: true, message: '请输入路由名称', trigger: 'blur' }],
  project: [{ required: true, message: '请选择项目', trigger: 'change' }],
  path: [{ required: true, message: '请输入路径', trigger: 'blur' }],
}

const currentProject = computed(() => projectList.value.find(p => p.id === projectId.value))

function methodTagType(method) {
  const map = { GET: 'success', POST: 'warning', PUT: '', DELETE: 'danger', PATCH: 'info', ANY: '' }
  return map[method] || ''
}

function statusCodeTagType(code) {
  if (code >= 200 && code < 300) return 'success'
  if (code >= 300 && code < 400) return 'warning'
  if (code >= 400) return 'danger'
  return ''
}

function contentTypeLabel(ct) {
  const found = contentTypes.find(c => c.value === ct)
  return found ? found.label : ct
}

async function loadProjects() {
  try {
    const res = await getMockProjects()
    projectList.value = res.data?.results || res.data || []
    if (!projectId.value && route.query.project) {
      projectId.value = parseInt(route.query.project)
    }
  } catch (e) { ElMessage.error('加载项目失败') }
}

async function loadRoutes() {
  if (!projectId.value) { routes.value = []; return }
  loading.value = true
  try {
    const params = { project: projectId.value }
    if (methodFilter.value) params.method = methodFilter.value
    const res = await getMockRoutes(params)
    routes.value = res.data?.results || res.data || []
  } catch (e) { ElMessage.error('加载路由失败') }
  loading.value = false
}

function onProjectChange() { loadRoutes() }

function showCreateDialog() {
  isEdit.value = false
  formData.project = projectId.value
  formData.name = ''
  formData.path = '/api/'
  formData.method = 'GET'
  formData.status_code = 200
  formData.content_type = 'application/json'
  formData.response_headers_str = '{}'
  formData.response_body = '{"message": "success"}'
  formData.latency_ms = 0
  formData.priority = 0
  formData.description = ''
  dialogVisible.value = true
}

function editRoute(row) {
  isEdit.value = true
  currentRouteId.value = row.id
  formData.project = row.project
  formData.name = row.name
  formData.path = row.path
  formData.method = row.method
  formData.status_code = row.status_code
  formData.content_type = row.content_type
  formData.response_headers_str = JSON.stringify(row.response_headers || {}, null, 2)
  formData.response_body = row.response_body || ''
  formData.latency_ms = row.latency_ms
  formData.priority = row.priority
  formData.description = row.description || ''
  dialogVisible.value = true
}

async function submitForm() {
  await formRef.value.validate()
  try {
    const data = { ...formData }
    try {
      data.response_headers = JSON.parse(data.response_headers_str || '{}')
    } catch (je) {
      ElMessage.error('响应头格式错误：必须为合法 JSON')
      return
    }
    delete data.response_headers_str
    if (isEdit.value) {
      await updateMockRoute(currentRouteId.value, data)
      ElMessage.success('更新成功')
    } else {
      await createMockRoute(data)
      ElMessage.success('创建成功')
    }
    dialogVisible.value = false
    loadRoutes()
  } catch (e) {
    ElMessage.error(isEdit.value ? '更新失败' : '创建失败')
  }
}

async function toggleActive(row) {
  try {
    await toggleRouteActive(row.id)
    ElMessage.success('状态切换成功')
  } catch (e) { ElMessage.error('切换失败') }
}

function testMatch(row) {
  currentRouteId.value = row.id
  testData.path = row.path
  testData.method = row.method
  testResult.value = null
  testDialogVisible.value = true
}

async function runTest() {
  try {
    const res = await testRouteMatch(currentRouteId.value, testData)
    testResult.value = res.data
  } catch (e) { ElMessage.error('测试失败') }
}

async function deleteRoute(row) {
  try {
    await ElMessageBox.confirm(`确定删除路由 "${row.name}"？`, '确认删除', { type: 'danger' })
    await deleteMockRoute(row.id)
    ElMessage.success('删除成功')
    loadRoutes()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error('删除失败')
  }
}

function goBack() { router.push('/mock-server/projects') }

onMounted(async () => {
  await loadProjects()
  if (projectId.value) await loadRoutes()
})
</script>

<style scoped>
.mock-route-management { padding: 20px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; }
.project-badge { color: #909399; font-size: 14px; margin-left: 8px; }
.filter-bar { margin-bottom: 16px; display: flex; }
.form-tip { font-size: 12px; color: #909399; line-height: 1.4; margin-top: 4px; }
.test-result { margin-top: 16px; }
</style>
