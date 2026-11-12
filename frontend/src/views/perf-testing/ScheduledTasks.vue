<template>
  <div class="scheduled-tasks">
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
            @change="loadTasks"
          >
            <ProjectOptions :projects="projectList" />
          </el-select>
        </el-col>
        <el-col :span="4">
          <el-select
            v-model="statusFilter"
            placeholder="状态筛选"
            clearable
            style="width: 100%"
            @change="loadTasks"
          >
            <el-option label="激活" value="ACTIVE" />
            <el-option label="暂停" value="PAUSED" />
            <el-option label="已完成" value="COMPLETED" />
            <el-option label="失败" value="FAILED" />
          </el-select>
        </el-col>
        <el-col :span="15" class="text-right">
          <el-button @click="loadTasks">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" @click="openCreate">
            <el-icon><Plus /></el-icon>
            新建定时任务
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <!-- 任务列表 -->
    <el-card class="table-card" shadow="never">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
        title="定时任务由后台调度器按 60 秒粒度检查触发；同一项目同时只允许一个压测在执行，撞上时会记「跳过」而不是失败。"
      />

      <el-table v-loading="loading" :data="tasks" stripe style="width: 100%">
        <el-table-column prop="name" label="任务名称" min-width="160" />
        <el-table-column label="场景" min-width="140">
          <template #default="{ row }">{{ row.scenario_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="环境" width="120">
          <template #default="{ row }">{{ row.environment_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="触发规则" width="180">
          <template #default="{ row }">
            <el-tag size="small">{{ row.trigger_type_display || row.trigger_type }}</el-tag>
            <span class="rule-text">{{ ruleText(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusType(row.status)" size="small">
              {{ row.status_display || row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="下次执行" width="160">
          <template #default="{ row }">{{ formatDateTime(row.next_run_time) }}</template>
        </el-table-column>
        <el-table-column label="上次执行" width="160">
          <template #default="{ row }">{{ formatDateTime(row.last_run_time) }}</template>
        </el-table-column>
        <el-table-column label="成功 / 失败 / 跳过" width="150">
          <template #default="{ row }">
            <span class="ok-text">{{ row.successful_runs }}</span> /
            <span class="fail-text">{{ row.failed_runs }}</span> /
            <el-tooltip v-if="row.skipped_runs" :content="skipReason(row)" placement="top">
              <span class="skip-text">{{ row.skipped_runs }}</span>
            </el-tooltip>
            <span v-else>{{ row.skipped_runs }}</span>
          </template>
        </el-table-column>
        <el-table-column label="最近结果" width="120">
          <template #default="{ row }">
            <el-tooltip v-if="resultText(row)" :content="resultText(row)" placement="top">
              <el-tag :type="resultType(row)" size="small">{{ row.last_result?.status || '-' }}</el-tag>
            </el-tooltip>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="250" fixed="right">
          <template #default="{ row }">
            <el-button
              type="primary"
              size="small"
              text
              :loading="row._running"
              @click="runNow(row)"
            >
              立即执行
            </el-button>
            <el-button
              v-if="row.status === 'ACTIVE'"
              size="small"
              text
              @click="toggle(row, 'pause')"
            >
              暂停
            </el-button>
            <el-button
              v-else
              size="small"
              text
              @click="toggle(row, 'activate')"
            >
              启用
            </el-button>
            <el-button size="small" text @click="openEdit(row)">编辑</el-button>
            <el-button type="danger" size="small" text @click="handleDelete(row)">删除</el-button>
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
          @size-change="loadTasks"
          @current-change="loadTasks"
        />
      </div>
    </el-card>

    <!-- 新建 / 编辑 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑定时任务' : '新建定时任务'"
      width="640px"
      :close-on-click-modal="false"
      @close="resetForm"
    >
      <el-form label-width="110px">
        <el-form-item label="所属项目" required>
          <el-select
            v-model="form.project"
            placeholder="选择项目"
            filterable
            style="width: 100%"
            @change="onProjectChange"
          >
            <ProjectOptions :projects="projectList" />
          </el-select>
        </el-form-item>

        <el-form-item label="任务名称" required>
          <el-input v-model="form.name" placeholder="如：每日凌晨回归压测" maxlength="200" />
        </el-form-item>

        <el-form-item label="压测场景" required>
          <el-select
            v-model="form.scenario"
            placeholder="先选项目，再选场景"
            filterable
            style="width: 100%"
            :disabled="!form.project"
            @change="onScenarioChange"
          >
            <el-option
              v-for="s in scenarios"
              :key="s.id"
              :label="`${s.name}（${s.mode_display}）`"
              :value="s.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="目标环境" :required="scenarioMode === 'form'">
          <el-select
            v-model="form.environment"
            placeholder="表单模式必选 —— 压测 host 由环境决定"
            clearable
            filterable
            style="width: 100%"
            :disabled="!form.project"
          >
            <el-option
              v-for="env in environments"
              :key="env.id"
              :label="`${env.name}（${env.base_url}）`"
              :value="env.id"
            />
          </el-select>
        </el-form-item>

        <el-form-item label="执行参数">
          <el-switch v-model="useDefaultParams" active-text="使用场景默认" />
          <div v-if="!useDefaultParams" class="param-row">
            <el-input-number v-model="form.users" :min="1" :max="10000" placeholder="并发用户数" />
            <el-input-number v-model="form.spawn_rate" :min="1" :max="1000" placeholder="每秒启动" />
            <el-input v-model="form.run_time" placeholder="时长 如 1m" style="width: 120px" />
          </div>
          <div v-else class="param-hint">留空即用场景默认并发 / 启动速率 / 时长</div>
        </el-form-item>

        <el-form-item label="触发方式" required>
          <el-radio-group v-model="form.trigger_type">
            <el-radio value="CRON">Cron 表达式</el-radio>
            <el-radio value="INTERVAL">固定间隔</el-radio>
            <el-radio value="ONCE">单次执行</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="form.trigger_type === 'CRON'" label="Cron 表达式" required>
          <el-input v-model="form.cron_expression" placeholder="如：0 3 * * *（每天 03:00）" />
          <el-tooltip raw-content placement="top">
            <template #content>
              <div style="line-height: 1.6">
                <div>格式：分 时 日 月 周</div>
                <div>0 3 * * *　每天 03:00</div>
                <div>0 * * * *　每小时整点</div>
                <div>0 9 * * 1　每周一 09:00</div>
              </div>
            </template>
            <span class="cron-help">格式说明</span>
          </el-tooltip>
        </el-form-item>

        <el-form-item v-if="form.trigger_type === 'INTERVAL'" label="间隔秒数" required>
          <el-input-number v-model="form.interval_seconds" :min="60" :step="60" />
          <span class="unit">秒（最小 60，调度器 60 秒粒度）</span>
        </el-form-item>

        <el-form-item v-if="form.trigger_type === 'ONCE'" label="执行时间" required>
          <el-date-picker
            v-model="form.execute_at"
            type="datetime"
            placeholder="必须晚于当前时间"
            value-format="YYYY-MM-DDTHH:mm:ss"
          />
        </el-form-item>

        <el-form-item label="描述">
          <el-input v-model="form.description" type="textarea" :rows="2" placeholder="可选" />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Plus } from '@element-plus/icons-vue'
import {
  getScheduledTasks,
  createScheduledTask,
  updateScheduledTask,
  deleteScheduledTask,
  activateScheduledTask,
  pauseScheduledTask,
  runScheduledTaskNow,
  getScenarios,
  getProjectEnvironments,
} from '@/api/perfTesting'
import { getProjects } from '@/api/projects'
import ProjectOptions from '@/components/ProjectOptions.vue'

const loading = ref(false)
const submitting = ref(false)
const tasks = ref([])
const projectList = ref([])
const scenarios = ref([])
const environments = ref([])

const projectFilter = ref(null)
const statusFilter = ref('')
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)

const dialogVisible = ref(false)
const editingId = ref(null)
const useDefaultParams = ref(true)
const scenarioMode = ref('')

const emptyForm = () => ({
  project: null,
  name: '',
  scenario: null,
  environment: null,
  users: null,
  spawn_rate: null,
  run_time: '',
  trigger_type: 'INTERVAL',
  cron_expression: '0 3 * * *',
  interval_seconds: 3600,
  execute_at: '',
  description: '',
})
const form = ref(emptyForm())

// --------------------------------------------------------------------- 列表
const loadTasks = async () => {
  loading.value = true
  try {
    const params = { page: currentPage.value, page_size: pageSize.value }
    if (projectFilter.value) params.project = projectFilter.value
    if (statusFilter.value) params.status = statusFilter.value
    const res = await getScheduledTasks(params)
    tasks.value = res.data.results || []
    total.value = res.data.count || 0
  } catch (error) {
    ElMessage.error('加载定时任务失败: ' + (error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

const ruleText = (row) => {
  if (row.trigger_type === 'CRON') return row.cron_expression || ''
  if (row.trigger_type === 'INTERVAL') return `每 ${row.interval_seconds}秒`
  return row.execute_at ? formatDateTime(row.execute_at) : ''
}

const statusType = (status) => {
  const map = { ACTIVE: 'success', PAUSED: 'warning', COMPLETED: 'info', FAILED: 'danger' }
  return map[status] || 'info'
}

const resultType = (row) => {
  const map = { launched: 'success', skipped: 'warning', failed: 'danger' }
  return map[row.last_result?.status] || 'info'
}

const resultText = (row) => {
  const r = row.last_result || {}
  if (!r.status) return ''
  if (r.status === 'launched') return `已发起压测 run #${r.run_id}`
  if (r.status === 'skipped') return `跳过原因：${r.reason || '-'}`
  return `失败：${r.error || row.error_message || '-'}`
}

const skipReason = (row) => row.last_result?.reason || '（无跳过原因记录）'

// --------------------------------------------------------------------- 表单
const loadScenarios = async (projectId) => {
  scenarios.value = []
  if (!projectId) return
  try {
    const res = await getScenarios({ project: projectId, page_size: 200 })
    scenarios.value = res.data.results || []
  } catch (e) {
    scenarios.value = []
  }
}

const loadEnvironments = async (projectId) => {
  environments.value = []
  if (!projectId) return
  try {
    const res = await getProjectEnvironments(projectId, { page_size: 100 })
    environments.value = res.data.results || res.data || []
  } catch (e) {
    environments.value = []
  }
}

const onProjectChange = async (projectId) => {
  form.value.scenario = null
  form.value.environment = null
  scenarioMode.value = ''
  await Promise.all([loadScenarios(projectId), loadEnvironments(projectId)])
}

const onScenarioChange = (scenarioId) => {
  const found = scenarios.value.find((s) => s.id === scenarioId)
  scenarioMode.value = found?.mode || ''
  if (!useDefaultParams.value && found) {
    form.value.users = found.default_users
    form.value.spawn_rate = found.default_spawn_rate
    form.value.run_time = found.default_run_time
  }
}

const openCreate = () => {
  editingId.value = null
  form.value = emptyForm()
  useDefaultParams.value = true
  scenarioMode.value = ''
  scenarios.value = []
  environments.value = []
  dialogVisible.value = true
}

const openEdit = async (row) => {
  editingId.value = row.id
  form.value = {
    project: row.project,
    name: row.name,
    scenario: row.scenario,
    environment: row.environment || null,
    users: row.users ?? null,
    spawn_rate: row.spawn_rate ?? null,
    run_time: row.run_time || '',
    trigger_type: row.trigger_type,
    cron_expression: row.cron_expression || '0 3 * * *',
    interval_seconds: row.interval_seconds || 3600,
    execute_at: row.execute_at || '',
    description: row.description || '',
  }
  useDefaultParams.value = row.users === null && row.spawn_rate === null && !row.run_time
  dialogVisible.value = true
  await Promise.all([loadScenarios(row.project), loadEnvironments(row.project)])
  const found = scenarios.value.find((s) => s.id === row.scenario)
  scenarioMode.value = found?.mode || ''
}

const resetForm = () => {
  form.value = emptyForm()
  editingId.value = null
  scenarioMode.value = ''
}

const submit = async () => {
  if (!form.value.project) return ElMessage.warning('请选择所属项目')
  if (!form.value.name) return ElMessage.warning('请填写任务名称')
  if (!form.value.scenario) return ElMessage.warning('请选择压测场景')
  if (scenarioMode.value === 'form' && !form.value.environment) {
    return ElMessage.warning('表单模式场景必须选择目标环境（压测 host 由环境决定）')
  }
  if (form.value.trigger_type === 'ONCE' && !form.value.execute_at) {
    return ElMessage.warning('请选择单次执行时间')
  }

  const payload = {
    project: form.value.project,
    name: form.value.name,
    scenario: form.value.scenario,
    environment: form.value.environment || null,
    trigger_type: form.value.trigger_type,
    description: form.value.description || '',
    // 「留空 = 用场景默认」是**合法**值：发 null / ''，绝不能改成 0
    users: useDefaultParams.value ? null : form.value.users,
    spawn_rate: useDefaultParams.value ? null : form.value.spawn_rate,
    run_time: useDefaultParams.value ? '' : (form.value.run_time || ''),
    cron_expression: form.value.trigger_type === 'CRON' ? form.value.cron_expression : '',
    interval_seconds: form.value.trigger_type === 'INTERVAL' ? form.value.interval_seconds : null,
    execute_at: form.value.trigger_type === 'ONCE' ? form.value.execute_at : null,
  }

  submitting.value = true
  try {
    if (editingId.value) {
      await updateScheduledTask(editingId.value, payload)
      ElMessage.success('已保存')
    } else {
      await createScheduledTask(payload)
      ElMessage.success('已创建')
    }
    dialogVisible.value = false
    loadTasks()
  } catch (error) {
    ElMessage.error('保存失败: ' + extractError(error))
  } finally {
    submitting.value = false
  }
}

const extractError = (error) => {
  const data = error.response?.data
  if (!data) return error.message || '未知错误'
  if (typeof data === 'string') return data
  if (data.detail) return data.detail
  return Object.entries(data).map(([k, v]) => `${k}: ${[].concat(v).join(' ')}`).join('；')
}

// --------------------------------------------------------------------- 行操作
const runNow = async (row) => {
  row._running = true
  try {
    const res = await runScheduledTaskNow(row.id)
    ElMessage.success(`已发起压测 run #${res.data.id}`)
    loadTasks()
  } catch (error) {
    ElMessage.warning(extractError(error))
    loadTasks()
  } finally {
    row._running = false
  }
}

const toggle = async (row, action) => {
  try {
    if (action === 'pause') {
      await pauseScheduledTask(row.id)
      ElMessage.success('已暂停')
    } else {
      await activateScheduledTask(row.id)
      ElMessage.success('已启用')
    }
    loadTasks()
  } catch (error) {
    ElMessage.error(extractError(error))
  }
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(`确定要删除定时任务「${row.name}」吗？`, '确认删除', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch (e) {
    return
  }
  try {
    await deleteScheduledTask(row.id)
    ElMessage.success('已删除')
    loadTasks()
  } catch (error) {
    ElMessage.error('删除失败: ' + extractError(error))
  }
}

const formatDateTime = (value) => {
  if (!value) return '-'
  return String(value).replace('T', ' ').slice(0, 19)
}

onMounted(() => {
  getProjects({ page_size: 100 })
    .then((res) => {
      projectList.value = res.data.results || res.data || []
    })
    .catch(() => {})
  loadTasks()
})
</script>

<style scoped lang="scss">
.scheduled-tasks {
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

.rule-text {
  margin-left: 6px;
  color: #606266;
  font-size: 12px;
}

.ok-text {
  color: #67c23a;
}

.fail-text {
  color: #f56c6c;
}

.skip-text {
  color: #e6a23c;
  font-weight: 600;
}

.param-row {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}

.param-hint {
  color: #909399;
  font-size: 12px;
  margin-top: 4px;
}

.cron-help {
  margin-left: 8px;
  cursor: pointer;
  color: #409eff;
  font-size: 12px;
}

.unit {
  margin-left: 8px;
  color: #606266;
}
</style>
