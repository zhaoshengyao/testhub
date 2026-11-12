<template>
  <div class="baselines">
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
            @change="onProjectFilterChange"
          >
            <ProjectOptions :projects="projectList" />
          </el-select>
        </el-col>
        <el-col :span="19" class="text-right">
          <el-button @click="loadBaselines">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" @click="openCreate">
            <el-icon><Plus /></el-icon>
            新建基线
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <!-- 基线列表 -->
    <el-card class="table-card" shadow="never">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
        title="基线把某一次「成功执行」钉成对照点，之后的执行与它比 —— 对比结果是实时算出来的，不额外落库。同一场景可以有多条基线（如「P95 基线」「大促基线」）。"
      />

      <el-table v-loading="loading" :data="baselines" stripe style="width: 100%">
        <el-table-column prop="name" label="基线名称" min-width="160" />
        <el-table-column label="场景" min-width="140">
          <template #default="{ row }">{{ row.scenario_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="基准执行" min-width="240">
          <template #default="{ row }">
            <template v-if="row.baseline_run_summary">
              <span class="mono">#{{ row.baseline_run_summary.id }}</span>
              <span class="muted"> · {{ formatDateTime(row.baseline_run_summary.finished_at) }}</span>
              <span class="muted"> · {{ row.baseline_run_summary.environment_name || '无环境' }}</span>
              <div class="metric-line">
                P95
                <b>{{ fmtNum(row.baseline_run_summary.p95) }}</b> ms ·
                RPS <b>{{ fmtNum(row.baseline_run_summary.rps) }}</b> ·
                失败率 <b>{{ fmtRatio(row.baseline_run_summary.fail_ratio) }}</b>
              </div>
            </template>
            <span v-else class="muted">基准执行已被删除（不可再对比）</span>
          </template>
        </el-table-column>
        <el-table-column label="阈值规则" min-width="200">
          <template #default="{ row }">
            <span v-if="thresholdText(row.threshold_rules)">{{ thresholdText(row.threshold_rules) }}</span>
            <span v-else class="muted">未设阈值（只比变化方向）</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="{ row }">
            <el-button
              type="primary"
              size="small"
              text
              :disabled="!row.baseline_run"
              @click="openCompare(row)"
            >
              对比执行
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
          @size-change="loadBaselines"
          @current-change="loadBaselines"
        />
      </div>
    </el-card>

    <!-- 新建 / 编辑 -->
    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑基线' : '新建基线'"
      width="640px"
      :close-on-click-modal="false"
      @close="resetForm"
    >
      <el-form label-width="120px">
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

        <el-form-item label="压测场景" required>
          <el-select
            v-model="form.scenario"
            placeholder="先选项目，再选场景"
            filterable
            style="width: 100%"
            :disabled="!form.project"
            @change="onScenarioChange"
          >
            <el-option v-for="s in scenarios" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
        </el-form-item>

        <el-form-item label="基准执行" required>
          <el-select
            v-model="form.baseline_run"
            placeholder="从该场景的成功执行里选一条"
            filterable
            style="width: 100%"
            :disabled="!form.scenario"
            :loading="runsLoading"
          >
            <el-option
              v-for="r in successRuns"
              :key="r.id"
              :label="runLabel(r)"
              :value="r.id"
            />
          </el-select>
          <div class="hint">只有<strong>成功</strong>且有统计汇总的执行能作为基准（服务端强制校验）。</div>
        </el-form-item>

        <el-form-item label="基线名称" required>
          <el-input v-model="form.name" placeholder="如：P95 基线 2026-10" maxlength="200" />
        </el-form-item>

        <el-divider content-position="left">阈值（留空即不判该项）</el-divider>

        <el-form-item label="P95 上限">
          <el-input-number v-model="form.p95_ms" :min="0" :controls="false" placeholder="ms" />
          <span class="unit">ms</span>
        </el-form-item>
        <el-form-item label="P99 上限">
          <el-input-number v-model="form.p99_ms" :min="0" :controls="false" placeholder="ms" />
          <span class="unit">ms</span>
        </el-form-item>
        <el-form-item label="失败率上限">
          <el-input-number v-model="form.fail_ratio_pct" :min="0" :max="100" :precision="2" :controls="false" placeholder="%" />
          <span class="unit">%</span>
        </el-form-item>
        <el-form-item label="RPS 下限">
          <el-input-number v-model="form.rps_min" :min="0" :controls="false" placeholder="req/s" />
          <span class="unit">req/s</span>
        </el-form-item>
        <el-form-item label="允许恶化">
          <el-input-number v-model="form.regression_pct" :min="0" :max="500" :precision="1" :controls="false" placeholder="%" />
          <span class="unit">%（相对基线允许变差的百分比上限）</span>
        </el-form-item>

        <el-form-item label="备注">
          <el-input v-model="form.note" type="textarea" :rows="2" placeholder="可选" />
        </el-form-item>
      </el-form>

      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">保存</el-button>
      </template>
    </el-dialog>

    <!-- 对比：选一条执行 → 与服务端现算的结果并排展示 -->
    <el-dialog v-model="compareVisible" title="与基线对比" width="860px">
      <el-form label-width="90px" class="cmp-form">
        <el-form-item label="基线">
          <span class="baseline-name">{{ compareBaselineRow?.name }}</span>
        </el-form-item>
        <el-form-item label="目标执行">
          <el-select
            v-model="compareRunId"
            placeholder="选择该场景的一次执行"
            filterable
            style="width: 100%"
            :loading="compareRunsLoading"
          >
            <el-option
              v-for="r in compareRuns"
              :key="r.id"
              :label="compareRunLabel(r)"
              :value="r.id"
            />
          </el-select>
          <el-button
            type="primary"
            class="cmp-btn"
            :loading="comparing"
            :disabled="!compareRunId"
            @click="runCompare"
          >
            开始对比
          </el-button>
        </el-form-item>
      </el-form>

      <template v-if="compareResult">
        <el-divider />

        <div class="verdict-bar">
          <el-tag :type="verdictType(compareResult.verdict)" effect="dark" size="large">
            {{ verdictText(compareResult.verdict) }}
          </el-tag>
          <span class="verdict-desc">{{ compareDesc(compareResult) }}</span>
        </div>

        <el-alert
          v-for="(w, i) in compareResult.warnings"
          :key="i"
          type="warning"
          :closable="false"
          show-icon
          class="warn-item"
          :title="w"
        />

        <el-table :data="compareResult.metrics" size="small" stripe class="cmp-table">
          <el-table-column label="指标" min-width="140">
            <template #default="{ row }">
              {{ row.label }}
              <el-tag v-if="row.informational" size="small" type="info" effect="plain">参考</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="基线" width="110" align="right">
            <template #default="{ row }">{{ fmtMetric(row, 'baseline') }}</template>
          </el-table-column>
          <el-table-column label="本次" width="110" align="right">
            <template #default="{ row }">{{ fmtMetric(row, 'target') }}</template>
          </el-table-column>
          <el-table-column label="Δ" width="110" align="right">
            <template #default="{ row }">
              <span :class="dirClass(row)">{{ fmtDelta(row) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="Δ%" width="100" align="right">
            <template #default="{ row }">
              <span :class="dirClass(row)">{{ fmtPct(row) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="判定" width="150">
            <template #default="{ row }">
              <el-tag v-if="row.direction === 'n/a'" size="small" type="info">不可比</el-tag>
              <template v-else>
                <el-tag :type="dirTagType(row.direction)" size="small">{{ dirText(row.direction) }}</el-tag>
                <el-tag v-if="row.breached" type="danger" size="small" effect="dark" class="breach-tag">越阈</el-tag>
              </template>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
/**
 * 性能基线管理（P4-b）。
 *
 * 对比是**纯计算**：服务端读两份 `stats_summary` 现算，返回 Δ / Δ% / direction /
 * breached / verdict。前端只负责把它渲染出来 —— 不再自己判一次"变好还是变坏"
 * （方向语义只在服务端一处定义，避免两份实现分叉）。
 */
import { ref, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Plus } from '@element-plus/icons-vue'
import {
  getBaselines,
  createBaseline,
  updateBaseline,
  deleteBaseline,
  compareBaseline,
  getScenarios,
  getRuns,
} from '@/api/perfTesting'
import { getProjects } from '@/api/projects'
import ProjectOptions from '@/components/ProjectOptions.vue'

const loading = ref(false)
const submitting = ref(false)
const runsLoading = ref(false)
const baselines = ref([])
const projectList = ref([])
const scenarios = ref([])
const runs = ref([])

const projectFilter = ref(null)
const currentPage = ref(1)
const pageSize = ref(20)
const total = ref(0)

const dialogVisible = ref(false)
const editingId = ref(null)

const compareVisible = ref(false)
const compareResult = ref(null)
const compareBaselineRow = ref(null)
const compareRunId = ref(null)
const compareRuns = ref([])
const compareRunsLoading = ref(false)
const comparing = ref(false)

const emptyForm = () => ({
  project: null,
  scenario: null,
  baseline_run: null,
  name: '',
  p95_ms: null,
  p99_ms: null,
  fail_ratio_pct: null,
  rps_min: null,
  regression_pct: null,
  note: '',
})
const form = ref(emptyForm())

// 只有成功执行能当基准（与后端校验一致；服务端仍是权威）
const successRuns = computed(() => runs.value.filter((r) => r.status === 'success'))

// --------------------------------------------------------------------- 列表
const loadBaselines = async () => {
  loading.value = true
  try {
    const params = { page: currentPage.value, page_size: pageSize.value }
    if (projectFilter.value) params.project = projectFilter.value
    const res = await getBaselines(params)
    baselines.value = res.data.results || []
    total.value = res.data.count || 0
  } catch (error) {
    ElMessage.error('加载基线失败: ' + (error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

const onProjectFilterChange = () => {
  currentPage.value = 1
  loadBaselines()
}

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

const loadRuns = async (scenarioId) => {
  runs.value = []
  if (!scenarioId) return
  runsLoading.value = true
  try {
    const res = await getRuns({ scenario: scenarioId, page_size: 200 })
    runs.value = res.data.results || []
  } catch (e) {
    runs.value = []
  } finally {
    runsLoading.value = false
  }
}

const runLabel = (r) =>
  `#${r.id} · ${formatDateTime(r.finished_at)} · ${r.environment_name || '无环境'}（P95 ${fmtNum(r.stats_summary?.p95)} ms）`

const onProjectChange = async (projectId) => {
  form.value.scenario = null
  form.value.baseline_run = null
  runs.value = []
  await loadScenarios(projectId)
}

const onScenarioChange = async (scenarioId) => {
  form.value.baseline_run = null
  await loadRuns(scenarioId)
}

const openCreate = () => {
  editingId.value = null
  form.value = emptyForm()
  scenarios.value = []
  runs.value = []
  dialogVisible.value = true
}

const openEdit = async (row) => {
  editingId.value = row.id
  const rules = row.threshold_rules || {}
  form.value = {
    project: row.project,
    scenario: row.scenario,
    baseline_run: row.baseline_run,
    name: row.name,
    p95_ms: rules.p95_ms ?? null,
    p99_ms: rules.p99_ms ?? null,
    fail_ratio_pct: rules.fail_ratio != null ? rules.fail_ratio * 100 : null,
    rps_min: rules.rps_min ?? null,
    regression_pct: rules.regression_pct != null ? rules.regression_pct * 100 : null,
    note: row.note || '',
  }
  dialogVisible.value = true
  await Promise.all([loadScenarios(row.project), loadRuns(row.scenario)])
}

const resetForm = () => {
  form.value = emptyForm()
  editingId.value = null
}

const submit = async () => {
  if (!form.value.project) return ElMessage.warning('请选择所属项目')
  if (!form.value.scenario) return ElMessage.warning('请选择压测场景')
  if (!form.value.baseline_run) return ElMessage.warning('请选择一次成功执行作为基准')
  if (!form.value.name) return ElMessage.warning('请填写基线名称')

  const rules = {}
  if (form.value.p95_ms != null) rules.p95_ms = form.value.p95_ms
  if (form.value.p99_ms != null) rules.p99_ms = form.value.p99_ms
  if (form.value.fail_ratio_pct != null) rules.fail_ratio = form.value.fail_ratio_pct / 100
  if (form.value.rps_min != null) rules.rps_min = form.value.rps_min
  if (form.value.regression_pct != null) rules.regression_pct = form.value.regression_pct / 100

  const payload = {
    project: form.value.project,
    scenario: form.value.scenario,
    baseline_run: form.value.baseline_run,
    name: form.value.name,
    threshold_rules: rules,
    note: form.value.note || '',
  }

  submitting.value = true
  try {
    if (editingId.value) {
      await updateBaseline(editingId.value, payload)
      ElMessage.success('已保存')
    } else {
      await createBaseline(payload)
      ElMessage.success('已创建')
    }
    dialogVisible.value = false
    loadBaselines()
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

// --------------------------------------------------------------------- 对比
const compareRunLabel = (r) =>
  `#${r.id} · ${formatDateTime(r.finished_at)} · ${r.status_display || r.status} · ${r.environment_name || '无环境'}`

const openCompare = async (row) => {
  compareBaselineRow.value = row
  compareResult.value = null
  compareRunId.value = null
  compareVisible.value = true

  // 目标执行：该场景的**全部**执行（含失败/未完成 —— 服务端会判 incomparable，
  // 前端不预先过滤，免得"看着有执行却选不到"）
  compareRuns.value = []
  compareRunsLoading.value = true
  try {
    const res = await getRuns({ scenario: row.scenario, page_size: 200 })
    compareRuns.value = res.data.results || []
    if (compareRuns.value.length) compareRunId.value = compareRuns.value[0].id
  } catch (e) {
    compareRuns.value = []
  } finally {
    compareRunsLoading.value = false
  }
}

const runCompare = async () => {
  if (!compareRunId.value) return ElMessage.warning('请选择要对比的执行记录')
  comparing.value = true
  try {
    const res = await compareBaseline(compareBaselineRow.value.id, compareRunId.value)
    compareResult.value = res.data
  } catch (error) {
    ElMessage.error('对比失败: ' + extractError(error))
  } finally {
    comparing.value = false
  }
}

const verdictType = (v) => {
  const map = { improved: 'success', unchanged: 'info', regressed: 'danger', incomparable: 'warning' }
  return map[v] || 'info'
}
const verdictText = (v) => {
  const map = { improved: '整体改善', unchanged: '基本持平', regressed: '整体恶化', incomparable: '不可比' }
  return map[v] || v
}
const verdictDesc = (result) => {
  const bad = result.metrics.filter((m) => m.breached).map((m) => m.label)
  if (result.verdict === 'incomparable') return '两端缺少可用的统计汇总，无法给出结论'
  if (bad.length) return `越阈指标：${bad.join('、')}`
  return '所有可对比指标均在阈值内'
}

const dirText = (d) => ({ worse: '变差', better: '变好', same: '持平' }[d] || d)
const dirTagType = (d) => ({ worse: 'danger', better: 'success', same: 'info' }[d] || 'info')
const dirClass = (row) => (row.direction === 'worse' ? 'v-worse' : row.direction === 'better' ? 'v-better' : '')

const fmtNum = (v) => (v === null || v === undefined ? '-' : Number(v).toFixed(2))
const fmtRatio = (v) => (v === null || v === undefined ? '-' : (Number(v) * 100).toFixed(2) + '%')

const fmtMetric = (row, side) => {
  const v = row[side]
  if (v === null || v === undefined) return '-'
  if (row.key === 'fail_ratio') return fmtRatio(v)
  if (row.key === 'total_requests') return Number(v).toLocaleString()
  return Number(v).toFixed(2)
}

const fmtDelta = (row) => {
  if (row.delta === null || row.delta === undefined) return '-'
  const v = Number(row.delta)
  return (v > 0 ? '+' : '') + v.toFixed(2)
}

const fmtPct = (row) => {
  if (row.delta_pct === null || row.delta_pct === undefined) return '-'
  const v = Number(row.delta_pct) * 100
  return (v > 0 ? '+' : '') + v.toFixed(1) + '%'
}

// --------------------------------------------------------------------- 行操作
const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(`确定要删除基线「${row.name}」吗？`, '确认删除', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch (e) {
    return
  }
  try {
    await deleteBaseline(row.id)
    ElMessage.success('已删除')
    loadBaselines()
  } catch (error) {
    ElMessage.error('删除失败: ' + extractError(error))
  }
}

const thresholdText = (rules) => {
  const r = rules || {}
  const parts = []
  if (r.p95_ms != null) parts.push(`P95 ≤ ${r.p95_ms}ms`)
  if (r.p99_ms != null) parts.push(`P99 ≤ ${r.p99_ms}ms`)
  if (r.fail_ratio != null) parts.push(`失败率 ≤ ${(r.fail_ratio * 100).toFixed(2)}%`)
  if (r.rps_min != null) parts.push(`RPS ≥ ${r.rps_min}`)
  if (r.regression_pct != null) parts.push(`允许恶化 ≤ ${(r.regression_pct * 100).toFixed(0)}%`)
  return parts.join(' · ')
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
  loadBaselines()
})
</script>

<style scoped lang="scss">
.baselines {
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

.metric-line {
  font-size: 12px;
  color: #606266;
  margin-top: 2px;
}

.mono {
  font-family: Consolas, Monaco, 'Courier New', monospace;
  font-size: 12px;
}

.muted {
  color: #909399;
}

.hint {
  font-size: 12px;
  color: #909399;
  margin-top: 4px;
}

.unit {
  margin-left: 8px;
  color: #606266;
}

.verdict-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;

  .verdict-desc {
    color: #606266;
    font-size: 13px;
  }
}

.warn-item {
  margin-bottom: 8px;
}

.cmp-desc {
  margin-bottom: 12px;
}

.cmp-table {
  margin-top: 4px;
}

.cmp-form {
  .baseline-name {
    font-weight: 600;
    color: #303133;
  }

  .cmp-btn {
    margin-left: 8px;
  }
}

.breach-tag {
  margin-left: 6px;
}

.v-worse {
  color: #f56c6c;
  font-weight: 600;
}

.v-better {
  color: #67c23a;
  font-weight: 600;
}
</style>
