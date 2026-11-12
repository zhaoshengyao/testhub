<template>
  <div class="page-container">
    <div class="page-title">
      扫描任务
      <el-button @click="$router.push('/security-testing/runs')" style="float: right; margin-left: 8px">
        执行记录
      </el-button>
      <el-button type="primary" @click="$router.push('/security-testing/tasks/new')" style="float: right">
        新建任务
      </el-button>
    </div>

    <el-card v-loading="loading">
      <el-table :data="rows" stripe>
        <el-table-column label="名称" prop="name" min-width="200" show-overflow-tooltip />
        <el-table-column label="项目" prop="project_name" width="160" show-overflow-tooltip />
        <el-table-column label="目标类型" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.target_type === 'api' ? 'warning' : 'primary'">
              {{ row.target_type_display }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="启用引擎" min-width="240">
          <template #default="{ row }">
            <el-tag v-for="e in row.engines" :key="e" size="small" style="margin-right: 4px">
              {{ engineLabel(e) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="创建人" prop="created_by_name" width="120" />
        <el-table-column label="更新时间" width="170">
          <template #default="{ row }">{{ formatDate(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="280" fixed="right">
          <template #default="{ row }">
            <el-button text type="primary" @click="runTask(row)" :loading="running[row.id]">执行</el-button>
            <el-button text @click="$router.push(`/security-testing/tasks/${row.id}/edit`)">编辑</el-button>
            <el-button text type="danger" @click="del(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[20, 50, 100]"
        :total="total"
        layout="total, sizes, prev, pager, next"
        @current-change="load"
        @size-change="load"
        style="margin-top: 16px; text-align: right"
      />
    </el-card>

    <!-- 接口安全测试的执行确认：目标环境可达性与生产环境拦截必须在这里讲清楚 -->
    <el-dialog v-model="execDialog.visible" title="执行接口安全测试" width="580px">
      <el-descriptions v-if="execDialog.task" :column="1" size="small" border>
        <el-descriptions-item label="任务">{{ execDialog.task.name }}</el-descriptions-item>
        <el-descriptions-item label="目标环境">
          <span>{{ execDialog.environmentName || '未设置' }}</span>
          <el-tag v-if="execDialog.isProduction" type="danger" size="small" style="margin-left: 8px">生产</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="待测接口">
          {{ execDialog.task.config?.api_request_ids?.length || 0 }} 个
        </el-descriptions-item>
        <el-descriptions-item label="规则范围">
          {{ execDialog.task.config?.rule_ids?.length
            ? `指定 ${execDialog.task.config.rule_ids.length} 条` : '全部启用的适用规则' }}
        </el-descriptions-item>
      </el-descriptions>

      <el-alert
        v-if="!execDialog.environmentName"
        type="error"
        :closable="false"
        show-icon
        style="margin-top: 12px"
        title="任务未指定目标环境"
        description="请先编辑任务并选择目标环境，否则接口请求无法确定 base_url。"
      />
      <el-alert
        v-else-if="execDialog.isProduction"
        type="error"
        :closable="false"
        show-icon
        style="margin-top: 12px"
        title="目标是生产环境"
        description="注入类测试会对生产数据产生真实请求，请确认已获得授权后再放行。"
      />

      <el-form label-width="120px" style="margin-top: 16px">
        <el-form-item v-if="execDialog.isProduction" label="允许生产环境">
          <el-switch v-model="allowProduction" />
          <span class="hint" style="margin-left: 8px">不勾选将被后端拒绝</span>
        </el-form-item>
        <el-form-item label="允许危险规则">
          <el-switch v-model="allowDangerous" />
          <span class="hint" style="margin-left: 8px">放行标记为「危险」的规则（可能写数据）</span>
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="execDialog.visible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="execDialog.running"
          :disabled="!execDialog.environmentName || (execDialog.isProduction && !allowProduction)"
          @click="confirmRun"
        >开始执行</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { secApi } from '@/api/securityTesting'

const router = useRouter()
const loading = ref(false)
const rows = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const running = ref({})

const allowProduction = ref(false)
const allowDangerous = ref(false)
const execDialog = reactive({
  visible: false, running: false, task: null, environmentName: '', isProduction: false
})

const engineLabel = (e) => ({
  semgrep: 'Semgrep', bandit: 'Bandit', detect_secrets: 'detect-secrets',
  pip_audit: 'pip-audit', npm_audit: 'npm audit', api_security: '接口安全'
}[e] || e)
const formatDate = (d) => d ? new Date(d).toLocaleString('zh-CN', { hour12: false }) : ''

const load = async () => {
  loading.value = true
  try {
    const { data } = await secApi.listScanTasks({ page: page.value, page_size: pageSize.value })
    rows.value = data.results || data
    total.value = data.count || rows.value.length
  } finally {
    loading.value = false
  }
}

const startRun = async (row, payload) => {
  running.value[row.id] = true
  try {
    const { data } = await secApi.executeScanTask(row.id, payload)
    ElMessage.success(`已启动，ScanRun #${data.id}`)
    router.push(`/security-testing/runs/${data.id}`)
  } catch (e) {
    console.error(e)
    ElMessage.error(e?.response?.data?.detail || '执行失败')
  } finally {
    running.value[row.id] = false
  }
}

const runTask = async (row) => {
  // 接口安全：需要先确认目标环境与危险规则，不能一键静默开跑
  if (row.target_type === 'api') {
    allowProduction.value = !!row.config?.allow_production
    allowDangerous.value = !!row.config?.allow_dangerous
    execDialog.task = row
    execDialog.environmentName = row.environment_name || ''
    execDialog.isProduction = false
    execDialog.visible = true
    if (row.project) {
      try {
        const { data } = await secApi.listProjectEnvironments(row.project)
        const list = data.results || data || []
        const env = list.find((e) => e.id === row.environment)
        execDialog.environmentName = env?.name || ''
        execDialog.isProduction = !!env?.is_production
      } catch (e) {
        console.error(e)
      }
    }
    return
  }

  running.value[row.id] = true
  try {
    await ElMessageBox.confirm(
      `将启动扫描任务「${row.name}」，引擎：${row.engines.map(engineLabel).join(', ')}`,
      '确认执行',
      { confirmButtonText: '执行', cancelButtonText: '取消', type: 'warning' }
    )
    await startRun(row, {})
  } catch (e) {
    if (e !== 'cancel') console.error(e)
  } finally {
    running.value[row.id] = false
  }
}

const confirmRun = async () => {
  execDialog.running = true
  try {
    await startRun(execDialog.task, {
      environment_id: execDialog.task.environment,
      allow_production: allowProduction.value,
      allow_dangerous: allowDangerous.value
    })
    execDialog.visible = false
  } finally {
    execDialog.running = false
  }
}

const del = async (row) => {
  try {
    await ElMessageBox.confirm(`确认删除任务「${row.name}」？`, '删除确认', {
      confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning'
    })
    await secApi.deleteScanTask(row.id)
    ElMessage.success('已删除')
    load()
  } catch (e) {
    if (e !== 'cancel') console.error(e)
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
.hint { font-size: 12px; color: #909399; }
</style>
