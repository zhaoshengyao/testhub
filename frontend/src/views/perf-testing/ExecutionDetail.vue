<template>
  <div class="execution-detail">
    <!-- 顶部：概要 + 操作 -->
    <el-card class="summary-card" shadow="never" v-loading="loading">
      <template v-if="run">
        <div class="summary-head">
          <div class="summary-title">
            <el-button text @click="$router.push('/perf-testing/executions')">
              <el-icon><ArrowLeft /></el-icon>
            </el-button>
            <span class="title-text">{{ run.scenario_name || `执行 #${run.id}` }}</span>
            <el-tag :type="statusType(run.status)" size="small">
              {{ run.status_display || run.status }}
            </el-tag>
          </div>
          <div class="summary-actions">
            <el-button
              v-if="['pending', 'running'].includes(run.status)"
              type="warning"
              @click="handleCancel"
            >
              取消执行
            </el-button>
            <el-button @click="loadAll" :loading="loading">
              <el-icon><Refresh /></el-icon>
              刷新
            </el-button>
            <el-button v-if="run.report_url" type="primary" @click="openReport()">
              <el-icon><Document /></el-icon>
              HTML 报告
            </el-button>
            <el-dropdown v-if="run.report_url" @command="openReportFile">
              <el-button>
                下载 CSV<el-icon class="el-icon--right"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="locust_stats.csv">接口统计 (stats)</el-dropdown-item>
                  <el-dropdown-item command="locust_stats_history.csv">时序采样 (history)</el-dropdown-item>
                  <el-dropdown-item command="locust_failures.csv">失败明细 (failures)</el-dropdown-item>
                  <el-dropdown-item command="locust_exceptions.csv">异常明细 (exceptions)</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>

        <el-descriptions :column="4" border size="small" class="summary-desc">
          <el-descriptions-item label="项目">{{ run.project_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="目标环境">
            {{ run.environment_name || run.config?.host || '-' }}
          </el-descriptions-item>
          <el-descriptions-item label="并发用户">{{ run.config?.users ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="启动速率">{{ run.config?.spawn_rate ?? '-' }}/s</el-descriptions-item>
          <el-descriptions-item label="计划时长">{{ run.config?.run_time || '-' }}</el-descriptions-item>
          <el-descriptions-item label="实际耗时">{{ formatDuration(run.duration) }}</el-descriptions-item>
          <el-descriptions-item label="触发方式">
            {{ run.trigger_type_display || run.trigger_type }}
          </el-descriptions-item>
          <el-descriptions-item label="执行人">{{ run.created_by_name || '-' }}</el-descriptions-item>
          <el-descriptions-item label="开始时间">{{ formatDateTime(run.started_at) }}</el-descriptions-item>
          <el-descriptions-item label="结束时间">{{ formatDateTime(run.finished_at) }}</el-descriptions-item>
        </el-descriptions>

        <el-alert
          v-if="stalePendingMinutes(run)"
          type="error"
          :closable="false"
          show-icon
          class="error-alert"
        >
          <template #title>
            任务已等待 {{ stalePendingMinutes(run) }} 分钟仍未被 worker 领取
          </template>
          请确认 longrun worker 已启动（<code>start_dev.bat status</code>），
          否则压测任务会一直停在"等待中"且不会报错。可运行
          <code>manage.py check_external_tools --check-longrun</code> 自检。
        </el-alert>
        <el-alert
          v-else-if="staleHeartbeatMinutes(run)"
          type="warning"
          :closable="false"
          show-icon
          class="error-alert"
        >
          <template #title>
            已 {{ staleHeartbeatMinutes(run) }} 分钟无心跳，任务可能已中断
          </template>
          后端会在超过判定阈值后自动改判为失败；如确认已中断，可手动取消后重新执行。
        </el-alert>

        <el-alert
          v-if="run.error_message"
          type="error"
          :closable="false"
          show-icon
          class="error-alert"
        >
          <template #title>执行错误</template>
          <pre class="error-pre">{{ run.error_message }}</pre>
        </el-alert>
      </template>
    </el-card>

    <!-- KPI 卡片 -->
    <el-row :gutter="12" class="kpi-row">
      <el-col :span="4">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">总请求数</div>
          <div class="kpi-value">{{ fmtInt(kpi.total_requests) }}</div>
        </el-card>
      </el-col>
      <el-col :span="4">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">失败请求</div>
          <div class="kpi-value" :class="{ 'kpi-bad': kpi.total_failures > 0 }">
            {{ fmtInt(kpi.total_failures) }}
          </div>
        </el-card>
      </el-col>
      <el-col :span="4">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">失败率</div>
          <div class="kpi-value" :class="{ 'kpi-bad': kpi.fail_ratio > 0 }">
            {{ fmtRatio(kpi.fail_ratio) }}
          </div>
        </el-card>
      </el-col>
      <el-col :span="4">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">平均 RPS</div>
          <div class="kpi-value">{{ fmt(kpi.avg_rps) }}</div>
        </el-card>
      </el-col>
      <el-col :span="4">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">P95 响应</div>
          <div class="kpi-value">{{ kpi.p95 == null ? '-' : Math.round(kpi.p95) + ' ms' }}</div>
        </el-card>
      </el-col>
      <el-col :span="4">
        <el-card shadow="never" class="kpi-card">
          <div class="kpi-label">并发峰值</div>
          <div class="kpi-value">{{ fmtInt(kpi.peak_users) }}</div>
        </el-card>
      </el-col>
    </el-row>

    <!-- 基线对比与趋势（P4-b） -->
    <el-card v-if="run && run.scenario" shadow="never" class="baseline-card">
      <template #header>
        <div class="card-header">
          <span>基线对比与趋势</span>
          <div class="header-right">
            <el-tag v-if="trendPoints.length" type="info" size="small">
              最近 {{ trendPoints.length }} 次成功执行
            </el-tag>
            <el-button text type="primary" size="small" @click="goBaselines">
              <el-icon><TrendCharts /></el-icon>
              管理基线
            </el-button>
          </div>
        </div>
      </template>

      <el-row :gutter="16">
        <el-col :span="14">
          <div class="sub-title">该场景历史趋势（P95 延迟 / 吞吐 RPS）</div>
          <el-empty
            v-if="!trendPoints.length"
            description="该场景还没有成功的执行记录"
            :image-size="70"
          />
          <div v-show="trendPoints.length" ref="trendChartRef" class="trend-box" />
        </el-col>

        <el-col :span="10">
          <div class="sub-title">与基线对比</div>
          <el-form label-width="60px" size="small" class="cmp-form">
            <el-form-item label="基线">
              <el-select
                v-model="selectedBaselineId"
                placeholder="选择该场景的基线"
                clearable
                filterable
                style="width: 100%"
              >
                <el-option v-for="b in baselines" :key="b.id" :label="b.name" :value="b.id" />
              </el-select>
            </el-form-item>
            <el-form-item>
              <el-button
                type="primary"
                size="small"
                :loading="comparing"
                :disabled="!selectedBaselineId || !isComparableStatus"
                @click="doCompare"
              >
                与本次执行对比
              </el-button>
              <span v-if="!isComparableStatus" class="muted">仅 success 的执行可对比</span>
            </el-form-item>
          </el-form>

          <el-empty
            v-if="!baselines.length"
            description="该场景还没有基线（可在「性能基线」页创建）"
            :image-size="60"
          />

          <template v-else-if="compareResult">
            <div class="verdict-bar">
              <el-tag :type="verdictType(compareResult.verdict)" effect="dark">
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

            <el-table :data="compareResult.metrics" size="small" stripe>
              <el-table-column label="指标" min-width="110">
                <template #default="{ row }">
                  {{ row.label }}
                  <el-tag v-if="row.informational" size="small" type="info" effect="plain">参考</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="基线" width="90" align="right">
                <template #default="{ row }">{{ cmpMetric(row, 'baseline') }}</template>
              </el-table-column>
              <el-table-column label="本次" width="90" align="right">
                <template #default="{ row }">{{ cmpMetric(row, 'target') }}</template>
              </el-table-column>
              <el-table-column label="Δ%" width="80" align="right">
                <template #default="{ row }">
                  <span :class="cmpClass(row)">{{ cmpPct(row) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="判定" width="130">
                <template #default="{ row }">
                  <el-tag v-if="row.direction === 'n/a'" size="small" type="info">不可比</el-tag>
                  <template v-else>
                    <el-tag :type="cmpDirType(row.direction)" size="small">
                      {{ cmpDirText(row.direction) }}
                    </el-tag>
                    <el-tag v-if="row.breached" type="danger" size="small" effect="dark" class="breach-tag">
                      越阈
                    </el-tag>
                  </template>
                </template>
              </el-table-column>
            </el-table>
          </template>
        </el-col>
      </el-row>
    </el-card>

    <!-- 实时曲线 -->
    <el-card shadow="never" class="chart-card">
      <template #header>
        <div class="card-header">
          <span>实时曲线</span>
          <div class="header-right">
            <el-tag v-if="live" type="success" size="small" effect="dark">
              <el-icon class="blink"><Loading /></el-icon>
              实时采集中
            </el-tag>
            <el-tag v-else-if="samples.length" type="info" size="small">
              共 {{ samples.length }} 个采样点（渲染 {{ renderedSamples.length }} 点）
            </el-tag>
            <el-tag v-else type="info" size="small">暂无采样数据</el-tag>
          </div>
        </div>
      </template>

      <el-empty v-if="!samples.length" description="暂无采样数据" :image-size="80" />

      <el-row v-else :gutter="12">
        <el-col :span="12">
          <div ref="rpsChartRef" class="chart-box" />
        </el-col>
        <el-col :span="12">
          <div ref="rtChartRef" class="chart-box" />
        </el-col>
        <el-col :span="12">
          <div ref="usersChartRef" class="chart-box" />
        </el-col>
        <el-col :span="12">
          <div ref="failChartRef" class="chart-box" />
        </el-col>
      </el-row>
    </el-card>

    <!-- 接口明细 -->
    <el-card v-if="endpoints.length" shadow="never" class="endpoint-card">
      <template #header>
        <span>接口明细（最终统计）</span>
      </template>
      <el-table :data="endpoints" size="small" stripe max-height="320">
        <el-table-column prop="method" label="方法" width="80" />
        <el-table-column prop="name" label="接口" min-width="220" show-overflow-tooltip />
        <el-table-column prop="requests" label="请求数" width="100" align="right" />
        <el-table-column prop="failures" label="失败数" width="90" align="right">
          <template #default="{ row }">
            <span :class="{ 'fail-text': row.failures > 0 }">{{ row.failures }}</span>
          </template>
        </el-table-column>
        <el-table-column label="失败率" width="100" align="right">
          <template #default="{ row }">
            <span :class="{ 'fail-text': row.fail_ratio > 0 }">{{ fmtRatio(row.fail_ratio) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="rps" label="RPS" width="90" align="right">
          <template #default="{ row }">{{ fmt(row.rps) }}</template>
        </el-table-column>
        <el-table-column label="平均(ms)" width="100" align="right">
          <template #default="{ row }">{{ fmt(row.avg_ms) }}</template>
        </el-table-column>
        <el-table-column label="P95(ms)" width="100" align="right">
          <template #default="{ row }">{{ row.p95 == null ? '-' : Math.round(row.p95) }}</template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 本次压测接口清单（form 模式：执行那一刻从接口库现读） -->
    <el-card v-if="taskSnapshot.length" shadow="never" class="task-card">
      <template #header>
        <div class="card-header">
          <span>本次压测接口清单</span>
          <div class="header-right">
            <el-tag type="info" size="small">共 {{ taskSnapshot.length }} 个接口</el-tag>
            <el-tag v-if="snapshotAt" type="success" size="small">
              执行时现读 · {{ formatDateTime(snapshotAt) }}
            </el-tag>
          </div>
        </div>
      </template>

      <el-alert type="info" :closable="false" show-icon class="task-note">
        <template #title>请求内容在执行那一刻从接口库现读，所以每次执行都可能不同</template>
        压测场景里只保存<strong>接口引用 + 权重</strong>（<code>request_id</code> /
        <code>weight</code>），方法、路径、请求头、参数、请求体、断言均在
        <strong>发起执行时</strong>从「接口管理」重新读取。下表是本次执行
        <strong>实际使用</strong>的内容 —— 接口此后被改动，本表也不会变，可作为本次结果的证据。
      </el-alert>

      <el-table :data="taskSnapshot" size="small" stripe>
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="task-detail">
              <el-descriptions :column="1" border size="small">
                <el-descriptions-item label="接口来源">
                  <span class="mono">{{ row.source_url || '-' }}</span>
                  <span class="muted">（压测只用其中的路径部分，host 由目标环境提供）</span>
                </el-descriptions-item>
                <el-descriptions-item label="请求头">
                  <el-table
                    v-if="countOf(row.headers)"
                    :data="pairsOf(row.headers)"
                    size="small"
                    border
                    class="kv-table"
                  >
                    <el-table-column prop="key" label="名称" width="260" />
                    <el-table-column prop="value" label="值" show-overflow-tooltip />
                  </el-table>
                  <span v-else class="muted">无</span>
                </el-descriptions-item>
                <el-descriptions-item label="查询参数">
                  <el-table
                    v-if="countOf(row.query)"
                    :data="pairsOf(row.query)"
                    size="small"
                    border
                    class="kv-table"
                  >
                    <el-table-column prop="key" label="名称" width="260" />
                    <el-table-column prop="value" label="值" show-overflow-tooltip />
                  </el-table>
                  <span v-else class="muted">无</span>
                </el-descriptions-item>
                <el-descriptions-item label="请求体">
                  <pre
                    v-if="row.body?.data !== undefined && row.body?.data !== null"
                    class="code-pre"
                  >{{ prettyJson(row.body.data) }}</pre>
                  <span v-else class="muted">
                    {{ row.body?.kind && row.body.kind !== 'none' ? '（空）' : '无' }}
                  </span>
                </el-descriptions-item>
                <el-descriptions-item label="鉴权">
                  <span v-if="row.auth?.type" class="mono">{{ authText(row.auth) }}</span>
                  <span v-else class="muted">无</span>
                </el-descriptions-item>
                <el-descriptions-item label="断言">
                  <template v-if="countOf(row.assertions)">
                    <el-tag
                      v-for="(a, i) in row.assertions"
                      :key="i"
                      size="small"
                      type="warning"
                      effect="plain"
                      class="assert-tag"
                    >
                      {{ assertionText(a) }}
                    </el-tag>
                  </template>
                  <span v-else class="muted">无</span>
                </el-descriptions-item>
              </el-descriptions>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="方法" width="86">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" :type="methodTagType(row.method)">
              {{ row.method }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="接口" min-width="200" show-overflow-tooltip />
        <el-table-column prop="collection_name" label="所属集合" width="150" show-overflow-tooltip />
        <el-table-column label="压测路径" min-width="230" show-overflow-tooltip>
          <template #default="{ row }">
            <span class="mono">{{ fullPath(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="请求头" width="80" align="right">
          <template #default="{ row }">{{ countOf(row.headers) }}</template>
        </el-table-column>
        <el-table-column label="参数" width="70" align="right">
          <template #default="{ row }">{{ countOf(row.query) }}</template>
        </el-table-column>
        <el-table-column label="请求体" width="86">
          <template #default="{ row }">
            <el-tag
              v-if="row.body?.kind && row.body.kind !== 'none'"
              size="small"
              type="warning"
              effect="plain"
            >
              {{ row.body.kind }}
            </el-tag>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="鉴权" width="86">
          <template #default="{ row }">
            <el-tag v-if="row.auth?.type" size="small" type="danger" effect="plain">
              {{ row.auth.type }}
            </el-tag>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="断言" width="70" align="right">
          <template #default="{ row }">{{ countOf(row.assertions) }}</template>
        </el-table-column>
        <el-table-column label="权重" width="74" align="right">
          <template #default="{ row }">
            <el-tag size="small" effect="dark" type="primary">{{ row.weight }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="86" align="center">
          <template #default>
            <el-button text type="primary" size="small" @click="openInterface">
              查看接口
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="taskSnapshotRefs.length" class="ref-foot">
        场景里保存的引用（执行那一刻的取值，之后不会随接口变化）：
        <span class="mono">
          {{ taskSnapshotRefs.map((r) => `#${r.request_id}(权重 ${r.weight})`).join('、') }}
        </span>
      </div>
    </el-card>

    <!-- 实时日志（S0 共享面板） -->
    <el-card shadow="never" class="log-card">
      <TaskLogPanel
        module="perf"
        :run-id="runId"
        @sample="onSample"
        @done="onDone"
        @status="onStatus"
      />
    </el-card>
  </div>
</template>

<script setup>
/**
 * 性能压测执行详情页（方案 §5.4 / P3）。
 *
 * 数据来源两条：
 *  1) 历史采样 —— REST `/perf-testing/samples/?run=<id>`（分页上限 1000，循环取全）
 *  2) 实时采样 —— WS（TaskLogPanel 转发 `sample` 事件，来自 locust stats_history.csv tail）
 *
 * 曲线按 elapsed 秒为横轴；采样点超过 MAX_RENDER_POINTS 时等距降采样，
 * 避免长压测（1 小时 ≈ 3600 行）把 ECharts 拖垮。
 */
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowLeft, ArrowDown, Refresh, Document, Loading, TrendCharts } from '@element-plus/icons-vue'
import * as echarts from 'echarts'
import { getRun, getSamples, cancelRun, getBaselines, compareBaseline, getScenarioTrend } from '@/api/perfTesting'
import { safeOpenUrl } from '@/utils/safeOpen'
import TaskLogPanel from '@/components/TaskLogPanel.vue'
import { staleHeartbeatMinutes, stalePendingMinutes } from '@/utils/taskHealth'

// ECharts 渲染点数上限：超出等距抽稀，秒级精度对曲线无意义
const MAX_RENDER_POINTS = 600
// 历史采样分页上限（后端 page_size 上限 1000），最多取 5 页防止死循环
const SAMPLE_PAGE_SIZE = 1000
const SAMPLE_MAX_PAGES = 5

const route = useRoute()
const router = useRouter()
const runId = computed(() => route.params.id)

const loading = ref(false)
const run = ref(null)
const samples = ref([])
const live = ref(false)

const rpsChartRef = ref(null)
const rtChartRef = ref(null)
const usersChartRef = ref(null)
const failChartRef = ref(null)
const trendChartRef = ref(null)
let charts = {}
let renderTimer = null
let pollTimer = null

// --------------------------------------------------------------------------- //
// 基线对比与趋势（P4-b）
//
// 趋势只取该场景**成功**的执行（服务端过滤 + 升序返回）；
// 对比是**纯计算**（服务端现算 Δ / Δ% / direction / breached / verdict），
// 前端只渲染，不再自己判一次"变好还是变坏"。
// --------------------------------------------------------------------------- //
const trendPoints = ref([])
const baselines = ref([])
const selectedBaselineId = ref(null)
const compareResult = ref(null)
const comparing = ref(false)

const isComparableStatus = computed(() => run.value?.status === 'success')

// 性能模块主色（方案视觉基线：性能紫）
const COLOR_PRIMARY = '#722ed1'
const COLOR_FAIL = '#f56c6c'

const statusType = (status) => {
  const map = {
    pending: 'info',
    running: 'primary',
    success: 'success',
    failed: 'danger',
    cancelled: 'info',
  }
  return map[status] || 'info'
}

const endpoints = computed(() => run.value?.stats_summary?.endpoints || [])

// --------------------------------------------------------------------------- //
// 本次压测接口清单（form 模式）
//
// 「永远跟着接口走」的可视化落点：场景只存 [{request_id, weight}]，真正的请求内容由
// 后端在执行那一刻从接口库现读，并双写进 Run.config：
//   config.form_config      —— 本次**实际压的**任务快照（本表的数据源）
//   config.form_config_refs —— 场景里存的引用（执行那一刻的取值）
// script 模式没有这两项，本卡片自然不渲染。
// --------------------------------------------------------------------------- //
const taskSnapshot = computed(() => run.value?.config?.form_config?.tasks || [])
const snapshotAt = computed(() => run.value?.config?.form_config?.snapshot_at || null)
const taskSnapshotRefs = computed(() => run.value?.config?.form_config_refs?.tasks || [])

/** 请求头 / query 在快照里是 dict，转成表格用的 [{key, value}] */
function pairsOf(obj) {
  if (!obj || typeof obj !== 'object') return []
  return Object.entries(obj).map(([key, value]) => ({
    key,
    value: value === null || value === undefined ? '' : String(value),
  }))
}

const countOf = (v) => (Array.isArray(v) ? v.length : v && typeof v === 'object' ? Object.keys(v).length : 0)

/** 压测实际请求的路径（path + 已拆出的 query），host 由环境提供 */
function fullPath(task) {
  const qs = pairsOf(task.query)
    .map((p) => `${p.key}=${p.value}`)
    .join('&')
  return qs ? `${task.path}?${qs}` : task.path || '-'
}

function prettyJson(data) {
  try {
    return JSON.stringify(data, null, 2)
  } catch (e) {
    return String(data)
  }
}

const methodTagType = (method) => {
  const map = { GET: 'success', POST: 'primary', PUT: 'warning', PATCH: 'warning', DELETE: 'danger' }
  return map[String(method || '').toUpperCase()] || 'info'
}

/** 鉴权只展示**方式**，不回显真实凭据（快照里可能含 token/密码，前端不展开） */
function authText(auth) {
  const t = auth?.type
  if (t === 'bearer') return `Bearer ${auth.token ? '（已配置）' : '（空）'}`
  if (t === 'basic') return `Basic ${auth.username ? auth.username : '（无用户名）'}（密码已配置）`
  if (t === 'apikey') return `API Key「${auth.key || ''}」${auth.in === 'query' ? '（query）' : '（header）'}`
  return t || ''
}

function assertionText(a) {
  if (a?.type === 'status_code') return `状态码 = ${a.expected}`
  if (a?.type === 'json_path') return `${a.json_path} = ${JSON.stringify(a.expected)}`
  if (a?.type === 'header') return `${a.header_name} = ${JSON.stringify(a.expected_value)}`
  if (a?.type === 'response_time') return `响应耗时 ≤ ${a.expected} ms`
  if (a?.type === 'contains') return `响应体包含 ${JSON.stringify(a.expected)}`
  if (a?.type === 'equals') return `响应体等于 ${JSON.stringify(a.expected)}`
  return a?.name || a?.type || '断言'
}

/** 深链到接口管理并定位到本项目（接口管理支持 ?projectId=） */
function openInterface() {
  const pid = run.value?.config?.project_id || run.value?.project
  router.push({ name: 'ApiInterfaces', query: pid ? { projectId: String(pid) } : {} })
}

/** 深链到「性能基线」页；带上场景筛选，落地即看到本场景的基线 */
function goBaselines() {
  router.push({
    name: 'PerfBaselines',
    query: run.value?.project ? { project: String(run.value.project) } : {},
  })
}

const renderedSamples = computed(() => downsample(samples.value, MAX_RENDER_POINTS))

/** 等距降采样，并强制保留最后一个点（最新状态不能被抽掉） */
function downsample(list, max) {
  if (list.length <= max) return list
  const step = Math.ceil(list.length / max)
  const out = []
  for (let i = 0; i < list.length; i += step) out.push(list[i])
  if (out[out.length - 1] !== list[list.length - 1]) out.push(list[list.length - 1])
  return out
}

const kpi = computed(() => {
  const s = run.value?.stats_summary || {}
  const last = samples.value.length ? samples.value[samples.value.length - 1] : null
  const rpsList = samples.value.map((x) => x.rps || 0).filter((x) => x > 0)
  return {
    total_requests: s.total_requests ?? last?.total_requests ?? null,
    total_failures: s.total_failures ?? last?.total_failures ?? null,
    fail_ratio: s.fail_ratio ?? last?.fail_ratio ?? null,
    avg_rps: s.rps ?? (rpsList.length ? rpsList.reduce((a, b) => a + b, 0) / rpsList.length : null),
    p95: s.p95 ?? last?.p95 ?? null,
    peak_users: samples.value.length
      ? Math.max(...samples.value.map((x) => x.user_count || 0))
      : (run.value?.config?.users ?? null),
  }
})

// --------------------------------------------------------------------------- //
// 数据加载
// --------------------------------------------------------------------------- //

const loadRun = async () => {
  const res = await getRun(runId.value)
  run.value = res.data
}

const loadSamples = async () => {
  // 取全量铁律：后端默认 20 条，必须显式 page_size 并按 page 循环（带页数上限）
  const all = []
  for (let page = 1; page <= SAMPLE_MAX_PAGES; page++) {
    const res = await getSamples({ run: runId.value, page, page_size: SAMPLE_PAGE_SIZE })
    const rows = res.data.results || []
    all.push(...rows)
    if (!res.data.count || all.length >= res.data.count) break
  }
  samples.value = all.sort((a, b) => a.elapsed - b.elapsed)
}

const loadAll = async () => {
  loading.value = true
  try {
    await loadRun()
    await loadSamples()
    await Promise.all([loadTrend(), loadBaselines()])
    scheduleRender()
    await nextTick()
    renderTrendChart()
    charts.trend?.resize()
  } catch (error) {
    ElMessage.error('加载执行详情失败: ' + (error.message || '未知错误'))
  } finally {
    loading.value = false
  }
}

/** 该场景最近 20 次成功执行的 P95 / RPS 序列（服务端升序返回，可直接喂 ECharts）。 */
const loadTrend = async () => {
  const scenarioId = run.value?.scenario
  trendPoints.value = []
  if (!scenarioId) return
  try {
    const res = await getScenarioTrend(scenarioId, 20)
    trendPoints.value = res.data.points || []
  } catch (e) {
    trendPoints.value = []
  }
}

/** 该场景的基线列表（同场景才默认可比）。 */
const loadBaselines = async () => {
  const scenarioId = run.value?.scenario
  baselines.value = []
  if (!scenarioId) return
  try {
    const res = await getBaselines({ scenario: scenarioId, page_size: 100 })
    baselines.value = res.data.results || []
    if (baselines.value.length && !selectedBaselineId.value) {
      selectedBaselineId.value = baselines.value[0].id
    }
  } catch (e) {
    baselines.value = []
  }
}

const doCompare = async () => {
  if (!selectedBaselineId.value) return
  comparing.value = true
  try {
    const res = await compareBaseline(selectedBaselineId.value, runId.value)
    compareResult.value = res.data
  } catch (error) {
    const detail = error.response?.data?.detail || error.message || '未知错误'
    ElMessage.error('对比失败: ' + detail)
  } finally {
    comparing.value = false
  }
}

// ---- 对比结果展示（只消费服务端给的方向/判定，不重复判定） ----
const cmpMetric = (row, side) => {
  const v = row[side]
  if (v === null || v === undefined) return '-'
  if (row.key === 'fail_ratio') return (Number(v) * 100).toFixed(2) + '%'
  if (row.key === 'total_requests') return Number(v).toLocaleString()
  return Number(v).toFixed(2)
}

const cmpPct = (row) => {
  if (row.delta_pct === null || row.delta_pct === undefined) return '-'
  const v = Number(row.delta_pct) * 100
  return (v > 0 ? '+' : '') + v.toFixed(1) + '%'
}

const cmpClass = (row) =>
  row.direction === 'worse' ? 'v-worse' : row.direction === 'better' ? 'v-better' : ''

const cmpDirType = (d) => ({ worse: 'danger', better: 'success', same: 'info' }[d] || 'info')
const cmpDirText = (d) => ({ worse: '变差', better: '变好', same: '持平' }[d] || d)

const verdictType = (v) => {
  const map = { improved: 'success', unchanged: 'info', regressed: 'danger', incomparable: 'warning' }
  return map[v] || 'info'
}
const verdictText = (v) => {
  const map = { improved: '整体改善', unchanged: '基本持平', regressed: '整体恶化', incomparable: '不可比' }
  return map[v] || v
}
const compareDesc = (result) => {
  const bad = result.metrics.filter((m) => m.breached).map((m) => m.label)
  if (result.verdict === 'incomparable') return '两端缺少可用的统计汇总'
  if (bad.length) return `越阈：${bad.join('、')}`
  return '所有可对比指标均在阈值内'
}

const handleCancel = async () => {
  try {
    await ElMessageBox.confirm('确定要取消该压测吗？', '确认取消', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch (e) {
    return
  }
  try {
    await cancelRun(runId.value)
    ElMessage.success('已请求取消')
    loadAll()
  } catch (error) {
    const detail = error.response?.data?.detail || error.message || '未知错误'
    ElMessage.error('取消失败: ' + detail)
  }
}

// --------------------------------------------------------------------------- //
// WS 事件
// --------------------------------------------------------------------------- //

/** WS 推送的采样点：按 elapsed 去重（CSV 同一秒可能重复 tail 到同一行） */
function onSample(evt) {
  const s = evt?.data
  if (!s || s.elapsed === undefined) return
  live.value = true
  const list = samples.value
  if (list.length && list[list.length - 1].elapsed === s.elapsed) {
    list[list.length - 1] = s
  } else if (!list.length || s.elapsed > list[list.length - 1].elapsed) {
    list.push(s)
  }
  scheduleRender()
}

function onStatus(evt) {
  if (run.value && evt?.status) run.value.status = evt.status
}

/** 任务结束：重新拉一次权威数据（WS 的 summary 不含接口明细） */
function onDone() {
  live.value = false
  loadAll()
}

// --------------------------------------------------------------------------- //
// 图表
// --------------------------------------------------------------------------- //

function fmtElapsed(sec) {
  const s = Math.max(0, Math.round(sec || 0))
  const m = Math.floor(s / 60)
  return m > 0 ? `${m}:${String(s % 60).padStart(2, '0')}` : `${s}s`
}

function baseOption(legend, yName) {
  return {
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'cross' },
      confine: true,
    },
    legend: { data: legend, top: 0, textStyle: { fontSize: 11 } },
    grid: { left: 56, right: 24, top: 32, bottom: 28 },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: renderedSamples.value.map((s) => fmtElapsed(s.elapsed)),
      axisLabel: { fontSize: 10, hideOverlap: true },
    },
    yAxis: { type: 'value', name: yName, nameTextStyle: { fontSize: 10 } },
  }
}

function lineSeries(name, key, color, opts = {}) {
  return {
    name,
    type: 'line',
    showSymbol: false,
    smooth: false,
    data: renderedSamples.value.map((s) => s[key]),
    lineStyle: { width: 1.6, color },
    itemStyle: { color },
    areaStyle: opts.area ? { opacity: 0.12, color } : undefined,
    connectNulls: true,
    ...opts.extra,
  }
}

function renderCharts() {
  if (!samples.value.length) return

  // RPS + 失败/s（双 y 轴：量级差异大，同轴会把失败数压成直线）
  charts.rps?.setOption(
    {
      ...baseOption(['RPS', '失败/s'], 'req/s'),
      yAxis: [
        { type: 'value', name: 'req/s', nameTextStyle: { fontSize: 10 } },
        { type: 'value', name: '失败/s', nameTextStyle: { fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        lineSeries('RPS', 'rps', COLOR_PRIMARY, { area: true }),
        { ...lineSeries('失败/s', 'fail_rps', COLOR_FAIL), yAxisIndex: 1 },
      ],
    },
    { notMerge: true }
  )

  // 响应时间
  charts.rt?.setOption(
    {
      ...baseOption(['平均', 'P50', 'P95', 'P99'], 'ms'),
      series: [
        lineSeries('平均', 'avg_ms', '#409EFF'),
        lineSeries('P50', 'p50', '#67c23a'),
        lineSeries('P95', 'p95', '#e6a23c'),
        lineSeries('P99', 'p99', COLOR_FAIL),
      ],
    },
    { notMerge: true }
  )

  // 并发用户
  charts.users?.setOption(
    {
      ...baseOption(['并发用户'], 'users'),
      series: [lineSeries('并发用户', 'user_count', COLOR_PRIMARY, { area: true })],
    },
    { notMerge: true }
  )

  // 失败率
  charts.fail?.setOption(
    {
      ...baseOption(['失败率'], '%'),
      yAxis: {
        type: 'value',
        name: '%',
        nameTextStyle: { fontSize: 10 },
        axisLabel: { fontSize: 10, formatter: (v) => (v * 100).toFixed(1) },
      },
      series: [
        lineSeries('失败率', 'fail_ratio', COLOR_FAIL, {
          area: true,
          extra: {
            markLine: {
              silent: true,
              symbol: 'none',
              data: [{ yAxis: 0.01, lineStyle: { color: '#e6a23c', type: 'dashed' }, label: { formatter: '1%', fontSize: 10 } }],
            },
          },
        }),
      ],
    },
    { notMerge: true }
  )
}

/** 该场景历史趋势：P95（左轴，ms） + RPS（右轴）—— 量级差异大，必须双轴 */
function renderTrendChart() {
  const chart = charts.trend
  if (!chart || !trendPoints.value.length) return
  const labels = trendPoints.value.map((p) =>
    p.finished_at ? String(p.finished_at).replace('T', ' ').slice(5, 16) : `#${p.run_id}`
  )
  chart.setOption(
    {
      tooltip: {
        trigger: 'axis',
        confine: true,
        formatter: (params) => {
          const idx = params[0]?.dataIndex ?? 0
          const p = trendPoints.value[idx] || {}
          const lines = [`执行 #${p.run_id}`]
          params.forEach((s) => lines.push(`${s.seriesName}：${s.data === null ? '-' : s.data}`))
          return lines.join('<br/>')
        },
      },
      legend: { data: ['P95 (ms)', 'RPS'], top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 56, right: 56, top: 32, bottom: 28 },
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: labels,
        axisLabel: { fontSize: 10, hideOverlap: true },
      },
      yAxis: [
        { type: 'value', name: 'ms', nameTextStyle: { fontSize: 10 } },
        { type: 'value', name: 'req/s', nameTextStyle: { fontSize: 10 }, splitLine: { show: false } },
      ],
      series: [
        {
          name: 'P95 (ms)',
          type: 'line',
          symbolSize: 6,
          data: trendPoints.value.map((p) => p.p95),
          lineStyle: { width: 1.6, color: '#e6a23c' },
          itemStyle: { color: '#e6a23c' },
          connectNulls: true,
        },
        {
          name: 'RPS',
          type: 'line',
          yAxisIndex: 1,
          symbolSize: 6,
          data: trendPoints.value.map((p) => p.rps),
          lineStyle: { width: 1.6, color: COLOR_PRIMARY },
          itemStyle: { color: COLOR_PRIMARY },
          connectNulls: true,
        },
      ],
    },
    { notMerge: true }
  )
}

/** WS 每秒一个采样点，直接 setOption 会过于频繁 —— 300ms 合并刷新 */
function scheduleRender() {
  if (renderTimer) return
  renderTimer = setTimeout(() => {
    renderTimer = null
    renderCharts()
  }, 300)
}

function initCharts() {
  charts = {
    rps: echarts.init(rpsChartRef.value),
    rt: echarts.init(rtChartRef.value),
    users: echarts.init(usersChartRef.value),
    fail: echarts.init(failChartRef.value),
  }
  renderCharts()
  // 趋势图只在 run 有场景时渲染（卡片带 v-if）—— ref 可能为空
  if (trendChartRef.value) {
    charts.trend = echarts.init(trendChartRef.value)
    renderTrendChart()
  }
}

function handleResize() {
  Object.values(charts).forEach((c) => c?.resize())
}

// --------------------------------------------------------------------------- //
// 报告下载
// --------------------------------------------------------------------------- //

/** 报告端点统一走签名 token；HTML 是默认文件，CSV 追加 file 参数 */
function openReport(file) {
  if (!run.value?.report_url) {
    ElMessage.warning('该记录没有可访问的报告')
    return
  }
  safeOpenUrl(file ? `${run.value.report_url}&file=${file}` : run.value.report_url)
}

const openReportFile = (cmd) => openReport(cmd)

// --------------------------------------------------------------------------- //
// 格式化
// --------------------------------------------------------------------------- //

const fmt = (v) => (v === null || v === undefined ? '-' : Number(v).toFixed(2))
const fmtInt = (v) => (v === null || v === undefined ? '-' : Number(v).toLocaleString())
const fmtRatio = (v) => (v === null || v === undefined ? '-' : (Number(v) * 100).toFixed(2) + '%')

const formatDuration = (seconds) => {
  if (!seconds) return '-'
  if (seconds < 60) return `${Math.floor(seconds)}秒`
  const minutes = Math.floor(seconds / 60)
  const secs = Math.floor(seconds % 60)
  return `${minutes}分${secs}秒`
}

const formatDateTime = (value) => {
  if (!value) return '-'
  return value.replace('T', ' ').slice(0, 19)
}

// --------------------------------------------------------------------------- //
// 生命周期
// --------------------------------------------------------------------------- //

onMounted(async () => {
  await loadAll()
  // WS 未连上时（ASGI 未起 / Redis 不可用）仍需看到状态推进 —— 运行中每 5s 兜底轮询
  if (run.value && ['pending', 'running'].includes(run.value.status)) {
    live.value = true
    pollTimer = setInterval(async () => {
      try {
        await loadRun()
        if (!['pending', 'running'].includes(run.value.status)) {
          live.value = false
          clearInterval(pollTimer)
          pollTimer = null
          await loadSamples()
          scheduleRender()
        }
      } catch (e) {
        /* 轮询失败静默，下一轮重试 */
      }
    }, 5000)
  }
  await nextTick()
  initCharts()
  window.addEventListener('resize', handleResize)
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
  if (renderTimer) clearTimeout(renderTimer)
  window.removeEventListener('resize', handleResize)
  Object.values(charts).forEach((c) => c?.dispose())
  charts = {}
})
</script>

<style scoped lang="scss">
.execution-detail {
  padding: 20px;
}

.summary-card {
  margin-bottom: 12px;

  .summary-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 16px;
  }

  .summary-title {
    display: flex;
    align-items: center;
    gap: 8px;

    .title-text {
      font-size: 18px;
      font-weight: 600;
      color: #303133;
    }
  }

  .summary-actions {
    display: flex;
    gap: 8px;
  }

  .error-alert {
    margin-top: 12px;

    .error-pre {
      margin: 4px 0 0;
      max-height: 180px;
      overflow: auto;
      white-space: pre-wrap;
      font-size: 12px;
      line-height: 1.5;
    }
  }
}

.kpi-row {
  margin-bottom: 12px;
}

.kpi-card {
  text-align: center;

  :deep(.el-card__body) {
    padding: 14px 8px;
  }

  .kpi-label {
    font-size: 12px;
    color: #909399;
    margin-bottom: 6px;
  }

  .kpi-value {
    font-size: 20px;
    font-weight: 600;
    color: #303133;
  }

  .kpi-bad {
    color: #f56c6c;
  }
}

.chart-card {
  margin-bottom: 12px;

  .card-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 8px;
  }
}

.chart-box {
  height: 260px;
  width: 100%;
}

.endpoint-card {
  margin-bottom: 12px;
}

.baseline-card {
  margin-bottom: 12px;

  .card-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  .sub-title {
    font-size: 13px;
    font-weight: 600;
    color: #606266;
    margin-bottom: 8px;
  }

  .trend-box {
    height: 300px;
    width: 100%;
  }

  .cmp-form {
    margin-bottom: 8px;
  }

  .verdict-bar {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 8px;

    .verdict-desc {
      color: #606266;
      font-size: 12px;
    }
  }

  .warn-item {
    margin-bottom: 8px;
  }

  .breach-tag {
    margin-left: 6px;
  }
}

.v-worse {
  color: #f56c6c;
  font-weight: 600;
}

.v-better {
  color: #67c23a;
  font-weight: 600;
}

.task-card {
  margin-bottom: 12px;

  .card-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  .task-note {
    margin-bottom: 12px;

    :deep(.el-alert__content) {
      line-height: 1.7;
    }
  }

  .task-detail {
    padding: 4px 12px 12px;
  }

  .kv-table {
    max-width: 760px;
  }

  .code-pre {
    margin: 0;
    max-height: 220px;
    overflow: auto;
    padding: 8px 10px;
    background: #f5f7fa;
    border-radius: 4px;
    font-size: 12px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-break: break-all;
  }

  .assert-tag {
    margin: 0 6px 4px 0;
  }

  .ref-foot {
    margin-top: 10px;
    font-size: 12px;
    color: #909399;
    line-height: 1.7;
  }
}

.mono {
  font-family: Consolas, Monaco, 'Courier New', monospace;
  font-size: 12px;
}

.muted {
  color: #c0c4cc;
}

.log-card {
  :deep(.el-card__body) {
    padding: 12px;
  }
}

.fail-text {
  color: #f56c6c;
  font-weight: 600;
}

.blink {
  animation: rotating 1.2s linear infinite;
  margin-right: 4px;
}

@keyframes rotating {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}
</style>
