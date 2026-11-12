<template>
  <div class="page-container">
    <div class="page-title">
      漏洞列表
      <el-button type="primary" plain @click="load" style="float: right">刷新</el-button>
    </div>

    <el-card v-loading="loading">
      <!-- 两种视图语义（C 方案）：默认「问题清单」= 按指纹聚合；
           带 run 参数 = 单次执行快照，不做聚合 -->
      <el-alert
        v-if="filter.run"
        type="info"
        :closable="false"
        show-icon
        style="margin-bottom: 12px"
      >
        <template #title>
          当前为<b>单次执行结果</b>视图（该次扫描发现的全部条目，未按问题聚合）
          <el-button text type="primary" size="small" @click="clearRunFilter">返回问题清单</el-button>
        </template>
      </el-alert>

      <!-- 概览 -->
      <el-row :gutter="12" class="stats-row">
        <el-col :span="4">
          <div class="stat-box">
            <div class="num">{{ stats.total || 0 }}</div>
            <div class="label">
              {{ filter.run ? '本次发现' : '问题总数' }}
              <span
                v-if="!filter.run && stats.raw_total > stats.total"
                class="hint"
                :title="`同一问题每次扫描各存一条观测记录，原始共 ${stats.raw_total} 条`"
              >（{{ stats.raw_total }} 条观测）</span>
            </div>
          </div>
        </el-col>
        <el-col :span="4" v-for="sev in severities" :key="sev">
          <div class="stat-box" :class="`severity-${sev}`">
            <div class="num">{{ stats.by_severity?.[sev] || 0 }}</div>
            <div class="label">{{ severityLabel(sev) }}</div>
          </div>
        </el-col>
      </el-row>

      <!-- 筛选 -->
      <el-form inline class="filter-form">
        <el-form-item label="项目">
          <ProjectOptions v-model="filter.project" style="width: 180px" />
        </el-form-item>
        <el-form-item label="引擎">
          <el-select v-model="filter.engine" placeholder="全部" clearable style="width: 140px">
            <el-option v-for="e in engineOptions" :key="e" :label="engineLabel(e)" :value="e" />
          </el-select>
        </el-form-item>
        <el-form-item label="严重度">
          <el-select v-model="filter.severity" placeholder="全部" clearable style="width: 120px">
            <el-option v-for="s in severities" :key="s" :label="severityLabel(s)" :value="s" />
          </el-select>
        </el-form-item>
        <el-form-item label="搜索">
          <el-input v-model="filter.search" placeholder="标题/位置/规则ID" clearable style="width: 200px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="onSearch">查询</el-button>
        </el-form-item>
      </el-form>

      <el-table :data="rows" stripe>
        <el-table-column label="严重度" width="100">
          <template #default="{ row }">
            <el-tag :type="severityType(row.severity)" size="small">
              {{ severityLabel(row.severity) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="引擎" width="120">
          <template #default="{ row }">
            <span>{{ engineLabel(row.engine) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="标题" prop="title" show-overflow-tooltip min-width="280" />
        <el-table-column label="位置" prop="location" show-overflow-tooltip min-width="240" />
        <el-table-column label="CWE/CVE" width="140">
          <template #default="{ row }">
            <span>{{ row.cwe || '-' }}</span>
            <span v-if="row.cve" style="margin-left: 8px; color: #f56c6c">{{ row.cve }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.status === 'open' ? 'danger' : 'info'">
              {{ statusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="出现次数" width="100" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.seen_count > 1" size="small" type="warning">
              {{ row.seen_count }} 次
            </el-tag>
            <span v-else style="color: #909399">1</span>
          </template>
        </el-table-column>
        <el-table-column :label="filter.run ? '本次发现时间' : '首次发现'" width="170">
          <template #default="{ row }">
            {{ formatDate(discoveryTime(row)) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <el-button text type="primary" @click="goDetail(row)">详情</el-button>
            <el-button v-if="row.status === 'open'" text type="warning" @click="ignoreFinding(row)">忽略</el-button>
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
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { secApi } from '@/api/securityTesting'
import ProjectOptions from '@/components/ProjectOptions.vue'
import { askIgnoreReason } from '@/utils/findingReason'

const route = useRoute()
const router = useRouter()
const loading = ref(false)
const rows = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

const filter = reactive({ project: null, engine: null, severity: null, search: '', run: null })
const stats = ref({ total: 0, by_severity: {} })

const severities = ['critical', 'high', 'medium', 'low', 'info']
const engineOptions = ['semgrep', 'bandit', 'detect_secrets', 'pip_audit', 'npm_audit', 'api_security']

const severityLabel = (s) => ({ critical: '严重', high: '高危', medium: '中危', low: '低危', info: '提示' }[s] || s)
const severityType = (s) => ({ critical: 'danger', high: 'danger', medium: 'warning', low: 'info', info: 'info' }[s] || '')
const engineLabel = (e) => ({ semgrep: 'Semgrep', bandit: 'Bandit', detect_secrets: 'detect-secrets', pip_audit: 'pip-audit', npm_audit: 'npm audit', api_security: '接口安全' }[e] || e)
const statusLabel = (s) => ({ open: '待处理', ignored: '已忽略', fixed: '已修复' }[s] || s)
const formatDate = (d) => d ? new Date(d).toLocaleString('zh-CN', { hour12: false }) : ''

// 问题清单视图：用组内**最早**一次发现时间（行级 first_seen_at 对代表行而言是"最近一次观测"）
// 单次执行视图：用该行自己的观测时间，避免显示成一个早于本次扫描的时间让人困惑
const discoveryTime = (row) => (
  filter.run ? row.first_seen_at : (row.group_first_seen_at || row.first_seen_at)
)

const load = async () => {
  loading.value = true
  try {
    const params = { page: page.value, page_size: pageSize.value }
    if (filter.project) params.project = filter.project
    if (filter.engine) params.engine = filter.engine
    if (filter.severity) params.severity = filter.severity
    if (filter.search) params.search = filter.search
    if (filter.run) params.run = filter.run
    const statParams = {}
    if (filter.project) statParams.project = filter.project
    if (filter.run) statParams.run = filter.run
    const [{ data: list }, { data: st }] = await Promise.all([
      secApi.listFindings(params),
      secApi.findingStatistics(statParams)
    ])
    rows.value = list.results || list
    total.value = list.count || rows.value.length
    stats.value = st
  } finally {
    loading.value = false
  }
}

const onSearch = () => { page.value = 1; load() }
const goDetail = (row) => router.push(`/security-testing/findings/${row.id}`)

const ignoreFinding = async (row) => {
  try {
    const { value: reason } = await ElMessageBox.prompt('请选择忽略原因', '加入白名单', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputValue: 'false_positive',
      inputOptions: [
        { value: 'false_positive', label: '误报' },
        { value: 'accepted', label: '风险已接受' },
        { value: 'fixed', label: '已修复' }
      ]
    })
    await secApi.ignoreFinding(row.id, { reason })
    ElMessage.success('已加入白名单')
    load()
  } catch (e) {
    if (e !== 'cancel') console.error(e)
  }
}

onMounted(() => {
  // 支持从执行详情页带条件跳转：/findings?run=<id>
  if (route.query.run) filter.run = route.query.run
  if (route.query.project) filter.project = Number(route.query.project)
  load()
})
</script>

<style scoped>
.page-title {
  font-size: 24px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 16px;
}
.stats-row { margin-bottom: 16px; }
.stat-box {
  background: #f5f7fa;
  padding: 14px;
  border-radius: 8px;
  text-align: center;
}
.stat-box .num { font-size: 22px; font-weight: 600; color: #303133; }
.stat-box .label { font-size: 12px; color: #909399; margin-top: 4px; }
.stat-box .hint { color: #c0c4cc; cursor: help; }
.stat-box.severity-critical .num { color: #f56c6c; }
.stat-box.severity-high .num { color: #e6a23c; }
.stat-box.severity-medium .num { color: #e6a23c; }
.filter-form { margin-bottom: 12px; }
</style>