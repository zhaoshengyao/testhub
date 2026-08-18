<template>
  <div class="performance-dashboard">
    <!-- 工具栏 -->
    <div class="toolbar">
      <div class="toolbar-left">
        <el-select v-model="projectId" :placeholder="t('apiTesting.performance.projectFilter')" clearable style="width: 200px" @change="fetchAllData">
          <el-option :label="t('apiTesting.performance.allProjects')" value="" />
          <ProjectOptions :projects="projects" />
        </el-select>
        <el-select v-model="timeRange" :placeholder="t('apiTesting.performance.timeRange')" style="width: 160px; margin-left: 12px" @change="fetchAllData">
          <el-option :label="t('apiTesting.performance.last1h')" value="1h" />
          <el-option :label="t('apiTesting.performance.last6h')" value="6h" />
          <el-option :label="t('apiTesting.performance.last24h')" value="24h" />
          <el-option :label="t('apiTesting.performance.last7d')" value="7d" />
          <el-option :label="t('apiTesting.performance.last30d')" value="30d" />
          <el-option :label="t('apiTesting.performance.last90d')" value="90d" />
        </el-select>
      </div>
      <el-button :icon="Refresh" circle @click="fetchAllData" />
    </div>

    <!-- 概览卡片 -->
    <div class="overview-cards" v-if="overview">
      <el-card shadow="hover" class="stat-card">
        <div class="stat-label">{{ t('apiTesting.performance.totalRequests') }}</div>
        <div class="stat-value">{{ overview.total_requests ?? 0 }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card">
        <div class="stat-label">{{ t('apiTesting.performance.avgResponseTime') }}</div>
        <div class="stat-value">{{ formatMs(overview.avg_response_time) }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card">
        <div class="stat-label">{{ t('apiTesting.performance.p50') }}</div>
        <div class="stat-value">{{ formatMs(overview.p50) }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card">
        <div class="stat-label">{{ t('apiTesting.performance.p90') }}</div>
        <div class="stat-value">{{ formatMs(overview.p90) }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card">
        <div class="stat-label">{{ t('apiTesting.performance.p95') }}</div>
        <div class="stat-value">{{ formatMs(overview.p95) }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card">
        <div class="stat-label">{{ t('apiTesting.performance.p99') }}</div>
        <div class="stat-value">{{ formatMs(overview.p99) }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card accent-error">
        <div class="stat-label">{{ t('apiTesting.performance.errorRate') }}</div>
        <div class="stat-value">{{ formatPercent(overview.error_rate) }}</div>
      </el-card>
      <el-card shadow="hover" class="stat-card accent-error">
        <div class="stat-label">{{ t('apiTesting.performance.errorCount') }}</div>
        <div class="stat-value">{{ overview.error_count ?? 0 }}</div>
      </el-card>
    </div>

    <!-- 无数据提示 -->
    <el-empty v-if="!overview && !loading" :description="t('apiTesting.performance.noData')" />

    <!-- 图表区域 -->
    <div class="charts-row" v-if="overview">
      <el-card shadow="hover" class="chart-card">
        <template #header>
          <span>{{ t('apiTesting.performance.trend') }}</span>
        </template>
        <div ref="trendChartRef" class="chart-container" />
      </el-card>
      <el-card shadow="hover" class="chart-card">
        <template #header>
          <span>{{ t('apiTesting.performance.byEndpoint') }}</span>
        </template>
        <div ref="endpointChartRef" class="chart-container" />
      </el-card>
    </div>

    <!-- 慢接口表格 -->
    <el-card shadow="hover" v-if="endpointData.length" class="table-card">
      <template #header>
        <span>{{ t('apiTesting.performance.byEndpoint') }}</span>
      </template>
      <el-table :data="endpointData" stripe max-height="500" style="width: 100%">
        <el-table-column prop="endpoint_name" :label="t('apiTesting.performance.endpointName')" min-width="200" show-overflow-tooltip />
        <el-table-column prop="method" :label="t('apiTesting.performance.method')" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="methodTagType(row.method)">{{ row.method }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="avg_time" :label="t('apiTesting.performance.avgTime')" width="120">
          <template #default="{ row }">{{ formatMs(row.avg_time) }}</template>
        </el-table-column>
        <el-table-column prop="max_time" :label="t('apiTesting.performance.maxTime')" width="120">
          <template #default="{ row }">{{ formatMs(row.max_time) }}</template>
        </el-table-column>
        <el-table-column prop="min_time" :label="t('apiTesting.performance.minTime')" width="120">
          <template #default="{ row }">{{ formatMs(row.min_time) }}</template>
        </el-table-column>
        <el-table-column prop="count" :label="t('apiTesting.performance.count')" width="100" />
        <el-table-column prop="error_rate" :label="t('apiTesting.performance.endpointErrorRate')" width="120">
          <template #default="{ row }">
            <span :class="{ 'error-rate-high': row.error_rate > 5 }">{{ formatPercent(row.error_rate) }}</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { Refresh } from '@element-plus/icons-vue'
import * as echarts from 'echarts'
import ProjectOptions from '@/components/ProjectOptions.vue'
import {
  getPerformanceOverview,
  getPerformanceTrend,
  getPerformanceByEndpoint,
  getApiProjects
} from '@/api/api-testing'

const { t } = useI18n()

const projectId = ref('')
const timeRange = ref('24h')
const loading = ref(false)
const overview = ref(null)
const trendData = ref([])
const endpointData = ref([])
const projects = ref([])

const trendChartRef = ref(null)
const endpointChartRef = ref(null)
let trendChart = null
let endpointChart = null
let refreshTimer = null

function formatMs(val) {
  if (val === null || val === undefined) return '-'
  return Number(val).toFixed(2) + ' ms'
}

function formatPercent(val) {
  if (val === null || val === undefined) return '-'
  return Number(val).toFixed(2) + '%'
}

function methodTagType(method) {
  const map = { GET: '', POST: 'success', PUT: 'warning', DELETE: 'danger', PATCH: 'info' }
  return map[method] || 'info'
}

function buildParams() {
  const params = { time_range: timeRange.value }
  if (projectId.value) params.project_id = projectId.value
  return params
}

async function fetchProjects() {
  try {
    const res = await getApiProjects()
    projects.value = res.data?.results || res.data || []
  } catch { projects.value = [] }
}

async function fetchOverview() {
  try {
    const res = await getPerformanceOverview(buildParams())
    overview.value = res.data || null
  } catch { overview.value = null }
}

async function fetchTrend() {
  try {
    const res = await getPerformanceTrend(buildParams())
    trendData.value = res.data || []
  } catch { trendData.value = [] }
}

async function fetchEndpoint() {
  try {
    const res = await getPerformanceByEndpoint(buildParams())
    endpointData.value = res.data || []
  } catch { endpointData.value = [] }
}

async function fetchAllData() {
  loading.value = true
  await Promise.all([fetchOverview(), fetchTrend(), fetchEndpoint()])
  loading.value = false
  await nextTick()
  renderTrendChart()
  renderEndpointChart()
}

function renderTrendChart() {
  if (!trendChartRef.value) return
  if (!trendChart) {
    trendChart = echarts.init(trendChartRef.value)
  }
  if (!trendData.value.length) {
    trendChart.clear()
    return
  }
  const times = trendData.value.map(d => d.time || d.timestamp)
  const p50 = trendData.value.map(d => d.p50 ?? null)
  const p90 = trendData.value.map(d => d.p90 ?? null)
  const p95 = trendData.value.map(d => d.p95 ?? null)
  trendChart.setOption({
    tooltip: { trigger: 'axis' },
    legend: { data: ['P50', 'P90', 'P95'] },
    grid: { left: 60, right: 20, top: 40, bottom: 30 },
    xAxis: { type: 'category', data: times, boundaryGap: false },
    yAxis: { type: 'value', name: t('apiTesting.performance.responseTimeMs') },
    series: [
      { name: 'P50', type: 'line', data: p50, smooth: true, itemStyle: { color: '#5470C6' } },
      { name: 'P90', type: 'line', data: p90, smooth: true, itemStyle: { color: '#91CC75' } },
      { name: 'P95', type: 'line', data: p95, smooth: true, itemStyle: { color: '#EE6666' } },
    ]
  })
}

function renderEndpointChart() {
  if (!endpointChartRef.value) return
  if (!endpointChart) {
    endpointChart = echarts.init(endpointChartRef.value)
  }
  const top20 = endpointData.value.slice(0, 20)
  if (!top20.length) {
    endpointChart.clear()
    return
  }
  const names = top20.map(d => truncate(d.endpoint_name || d.name, 30))
  const rates = top20.map(d => d.error_rate ?? 0)
  endpointChart.setOption({
    tooltip: { trigger: 'axis', formatter: params => {
      const p = params[0]
      return `${p.name}<br/>${t('apiTesting.performance.endpointErrorRate')}: ${p.value}%`
    }},
    grid: { left: 120, right: 20, top: 20, bottom: 30 },
    xAxis: { type: 'value', name: '%', max: 100 },
    yAxis: { type: 'category', data: names },
    series: [{
      type: 'bar',
      data: rates.map(v => ({
        value: v,
        itemStyle: { color: v > 5 ? '#EE6666' : '#91CC75' }
      }))
    }]
  })
}

function truncate(str, len) {
  if (!str) return ''
  return str.length > len ? str.slice(0, len) + '...' : str
}

function handleResize() {
  trendChart?.resize()
  endpointChart?.resize()
}

onMounted(async () => {
  await fetchProjects()
  await fetchAllData()
  window.addEventListener('resize', handleResize)
  refreshTimer = setInterval(fetchAllData, 30000)
})

onUnmounted(() => {
  trendChart?.dispose()
  endpointChart?.dispose()
  trendChart = null
  endpointChart = null
  window.removeEventListener('resize', handleResize)
  if (refreshTimer) {
    clearInterval(refreshTimer)
    refreshTimer = null
  }
})
</script>

<style lang="scss" scoped>
.performance-dashboard {
  padding: 0;
}

.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;

  .toolbar-left {
    display: flex;
    align-items: center;
  }
}

.overview-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.stat-card {
  .stat-label {
    font-size: 13px;
    color: #909399;
    margin-bottom: 4px;
  }
  .stat-value {
    font-size: 22px;
    font-weight: 600;
    color: #303133;
  }

  &.accent-error .stat-value {
    color: #F56C6C;
  }
}

.charts-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
  margin-bottom: 16px;
}

.chart-card {
  .chart-container {
    height: 320px;
  }
}

.table-card {
  margin-bottom: 16px;
}

.error-rate-high {
  color: #F56C6C;
  font-weight: 600;
}

@media screen and (max-width: 1200px) {
  .charts-row {
    grid-template-columns: 1fr;
  }
}

@media screen and (max-width: 768px) {
  .overview-cards {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
