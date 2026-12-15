<template>
  <div class="page-container">
    <!-- 统计概览（点击筛选）+ 项目筛选 -->
    <div class="stat-row">
      <div
        v-for="card in statusCards"
        :key="card.key"
        class="stat-card"
        :class="{ active: statusFilter === card.key }"
        @click="toggleFilter(card.key)"
      >
        <el-icon class="stat-icon" :size="20"
          ><component :is="card.icon"
        /></el-icon>
        <div class="stat-meta">
          <div class="stat-num">{{ card.num }}</div>
          <div class="stat-label">
            {{ $t(`automationFlow.${card.labelKey}`) }}
          </div>
        </div>
      </div>
      <el-select
        v-model="projectFilter"
        clearable
        :placeholder="$t('automationFlow.allProjects')"
        class="project-select"
        @change="onFilterChange"
      >
        <el-option
          v-for="p in projects"
          :key="p.id"
          :label="p.name"
          :value="p.id"
        />
      </el-select>
    </div>

    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>{{ $t("automationFlow.flowList") }}</span>
          <div class="header-actions">
            <el-button
              link
              type="primary"
              :icon="AlarmClock"
              @click="openSchedules(null)"
            >
              {{ $t("automationFlow.scheduleTitle") }}
            </el-button>
            <el-button link type="primary" @click="$router.push('/testcases')">
              {{ $t("automationFlow.noFlowsTip") }}
            </el-button>
          </div>
        </div>
      </template>

      <el-table v-loading="loading" :data="flows" :row-class-name="rowClass">
        <!-- 序号：跨页连续编号 -->
        <el-table-column
          type="index"
          :index="indexMethod"
          :label="$t('automationFlow.seq')"
          width="60"
        />
        <!-- 编排：轮次徽章 + 项目名 / 短ID · 创建人 -->
        <el-table-column :label="$t('automationFlow.flowId')" min-width="220">
          <template #default="{ row }">
            <div class="flow-cell">
              <div class="flow-title">
                <span class="round-badge">{{
                  $t("automationFlow.roundLabel", { n: row.round_no })
                }}</span>
                <el-link
                  type="primary"
                  class="project-name"
                  @click="
                    $router.push(`/ai-generation/automation-flows/${row.id}`)
                  "
                >
                  {{ row.project_name }}
                </el-link>
              </div>
              <div class="flow-sub">
                #{{ row.id.slice(0, 8) }} · {{ row.creator_name }}
              </div>
            </div>
          </template>
        </el-table-column>

        <!-- 状态：图标 tag，运行中附进度 -->
        <el-table-column :label="$t('automationFlow.flowStatus')" width="130">
          <template #default="{ row }">
            <el-tag
              :type="statusTagType(row.status)"
              size="small"
              class="status-tag"
              effect="light"
            >
              <el-icon v-if="isActiveStatus(row.status)" class="spin"
                ><Loading
              /></el-icon>
              <el-icon v-else-if="row.status === 'awaiting_confirmation'"
                ><WarningFilled
              /></el-icon>
              <el-icon v-else-if="row.status === 'completed'"
                ><CircleCheckFilled
              /></el-icon>
              <el-icon v-else-if="row.status === 'failed'"
                ><CircleCloseFilled
              /></el-icon>
              <el-icon v-else-if="row.status === 'cancelled'"
                ><RemoveFilled
              /></el-icon>
              {{ $t(`automationFlow.status.${row.status}`) }}
            </el-tag>
            <el-progress
              v-if="isActiveStatus(row.status)"
              :percentage="row.progress || 0"
              :stroke-width="4"
              :show-text="false"
              class="mini-progress"
            />
          </template>
        </el-table-column>

        <!-- 执行结果：通过率 + 双色条 -->
        <el-table-column
          :label="$t('automationFlow.execResult')"
          min-width="180"
        >
          <template #default="{ row }">
            <div v-if="isActiveStatus(row.status)" class="exec-running">
              <el-icon class="spin"><Loading /></el-icon>
              {{ $t("automationFlow.execRunning") }}
            </div>
            <div v-else-if="execOf(row)" class="exec-cell">
              <div class="exec-head">
                <span class="pass-num">{{ execOf(row).passed }}</span>
                <span class="sep">/</span>
                <span class="fail-num">{{ execOf(row).failed }}</span>
                <span class="sep">/</span>
                <span class="total-num">{{ execOf(row).total }}</span>
                <span class="pass-rate">{{ passRate(execOf(row)) }}</span>
              </div>
              <div class="exec-bar">
                <div
                  class="seg pass"
                  :style="{ width: segW(execOf(row), 'passed') }"
                />
                <div
                  class="seg fail"
                  :style="{ width: segW(execOf(row), 'failed') }"
                />
              </div>
            </div>
            <span v-else class="exec-none">-</span>
          </template>
        </el-table-column>

        <!-- 用例资产：总数 / 生成 / 待绑定 -->
        <el-table-column
          :label="$t('automationFlow.caseAssets')"
          min-width="170"
        >
          <template #default="{ row }">
            <div class="asset-cell">
              <span class="asset-main"
                >{{ (row.source_case_ids || []).length }}
                {{ $t("automationFlow.assetCases") }}</span
              >
              <span class="asset-sub">
                {{ $t("automationFlow.assetGenerated") }}
                <b>{{ generatedCount(row) }}</b>
              </span>
              <span v-if="needsBinding(row) > 0" class="asset-bind">
                <el-icon><WarningFilled /></el-icon>
                {{ $t("automationFlow.assetBinding") }} {{ needsBinding(row) }}
              </span>
            </div>
          </template>
        </el-table-column>

        <!-- 创建时间：相对时间 -->
        <el-table-column
          prop="created_at"
          :label="$t('automationFlow.createdAt')"
          width="130"
        >
          <template #default="{ row }">
            <span :title="formatTime(row.created_at)">{{
              formatRelative(row.created_at)
            }}</span>
          </template>
        </el-table-column>

        <el-table-column
          :label="$t('automationFlow.actions')"
          width="160"
          fixed="right"
        >
          <template #default="{ row }">
            <el-tooltip
              :content="$t('automationFlow.viewDetail')"
              placement="top"
            >
              <el-button
                link
                type="primary"
                size="small"
                @click="
                  $router.push(`/ai-generation/automation-flows/${row.id}`)
                "
              >
                <el-icon><View /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip
              :content="$t('automationFlow.scheduleFromFlow')"
              placement="top"
            >
              <el-button link size="small" @click="openSchedules(row)">
                <el-icon><AlarmClock /></el-icon>
              </el-button>
            </el-tooltip>
            <el-popconfirm
              :title="$t('automationFlow.retryConfirm')"
              @confirm="retryFlow(row)"
            >
              <template #reference>
                <el-button
                  link
                  type="warning"
                  size="small"
                  :disabled="!isRerunnable(row)"
                >
                  <el-icon><RefreshRight /></el-icon>
                </el-button>
              </template>
            </el-popconfirm>
            <el-popconfirm
              :title="$t('automationFlow.deleteConfirm')"
              @confirm="deleteFlow(row)"
            >
              <template #reference>
                <el-button link type="danger" size="small">
                  <el-icon><Delete /></el-icon>
                </el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>

      <div class="pagination-wrapper">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[10, 25, 50, 100]"
          :total="total"
          layout="total, sizes, prev, pager, next"
          @current-change="fetchFlows"
          @size-change="onSizeChange"
        />
      </div>
    </el-card>

    <!-- WP7：编排定时调度面板 -->
    <SchedulePanel
      v-model="scheduleVisible"
      :flow="scheduleFlow"
      @triggered="onScheduleTriggered"
    />
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { useI18n } from "vue-i18n";
import {
  Loading,
  WarningFilled,
  CircleCheckFilled,
  CircleCloseFilled,
  RemoveFilled,
  Files,
  View,
  RefreshRight,
  Delete,
  AlarmClock,
} from "@element-plus/icons-vue";
import {
  deleteFlow as deleteFlowApi,
  getFlows,
  retryFlow as retryFlowApi,
  statusTagType,
  isActiveStatus,
} from "@/api/automationFlow";
import { getProjects } from "@/api/projects";
import SchedulePanel from "./SchedulePanel.vue";

const { t } = useI18n();
const flows = ref([]);
const loading = ref(false);
const page = ref(1);
const pageSize = ref(10);
const total = ref(0);
const statusFilter = ref("");
const projectFilter = ref(null);
const projects = ref([]);
// 统计快照：仅无状态筛选请求时刷新，避免筛选后其他卡片计数归零
const overview = ref({
  all: 0,
  active: 0,
  awaiting: 0,
  completed: 0,
  failed: 0,
});

const statusCards = computed(() => [
  { key: "", icon: Files, labelKey: "statAll", num: overview.value.all },
  {
    key: "active",
    icon: Loading,
    labelKey: "statActive",
    num: overview.value.active,
  },
  {
    key: "awaiting_confirmation",
    icon: WarningFilled,
    labelKey: "statAwaiting",
    num: overview.value.awaiting,
  },
  {
    key: "completed",
    icon: CircleCheckFilled,
    labelKey: "statCompleted",
    num: overview.value.completed,
  },
  {
    key: "failed",
    icon: CircleCloseFilled,
    labelKey: "statFailed",
    num: overview.value.failed,
  },
]);

const isRerunnable = (row) =>
  ["failed", "cancelled", "completed"].includes(row.status);

const execOf = (row) => {
  const s = row.latest_summary;
  return s && s.total > 0 ? s : null;
};

const passRate = (s) =>
  s.total ? `${Math.round((s.passed / s.total) * 100)}%` : "-";

const segW = (s, key) => `${((s[key] || 0) / s.total) * 100}%`;

const generatedCount = (row) => row.ui_generated || 0;

const needsBinding = (row) => row.needs_manual_binding || 0;

const formatTime = (ts) => {
  if (!ts) return "-";
  return String(ts).replace("T", " ").slice(0, 19);
};

const formatRelative = (ts) => {
  if (!ts) return "-";
  const d = new Date(String(ts).replace(" ", "T"));
  const diffMin = Math.floor((Date.now() - d.getTime()) / 60000);
  if (diffMin < 1) return t("automationFlow.relJustNow");
  if (diffMin < 60) return t("automationFlow.relMinutesAgo", { n: diffMin });
  const h = Math.floor(diffMin / 60);
  if (h < 24) return t("automationFlow.relHoursAgo", { n: h });
  const days = Math.floor(h / 24);
  if (days < 30) return t("automationFlow.relDaysAgo", { n: days });
  return String(ts).slice(0, 10);
};

const rowClass = ({ row }) => (isActiveStatus(row.status) ? "row-active" : "");

// 跨页连续序号：第 N 页第 M 行 = (N-1)*每页条数 + M
const indexMethod = (index) => (page.value - 1) * pageSize.value + index + 1;

const onFilterChange = () => {
  page.value = 1;
  fetchFlows();
};

const onSizeChange = () => {
  page.value = 1;
  fetchFlows();
};

const toggleFilter = (key) => {
  statusFilter.value = statusFilter.value === key ? "" : key;
  onFilterChange();
};

const refreshOverview = () => {
  const f = flows.value;
  overview.value = {
    all: total.value,
    active: f.filter((x) => isActiveStatus(x.status)).length,
    awaiting: f.filter((x) => x.status === "awaiting_confirmation").length,
    completed: f.filter((x) => x.status === "completed").length,
    failed: f.filter((x) => x.status === "failed").length,
  };
};

async function fetchFlows() {
  loading.value = true;
  try {
    const params = { page: page.value, page_size: pageSize.value };
    if (statusFilter.value) params.status = statusFilter.value;
    if (projectFilter.value) params.project = projectFilter.value;
    const res = await getFlows(params);
    flows.value = res.data.results || res.data || [];
    total.value = res.data.count ?? flows.value.length;
    if (!statusFilter.value) refreshOverview();
  } catch (e) {
    console.error("fetch flows failed", e);
  } finally {
    loading.value = false;
  }
}

async function fetchProjects() {
  try {
    const res = await getProjects({ page_size: 100 });
    projects.value = res.data.results || res.data || [];
  } catch (e) {
    console.error("fetch projects failed", e);
  }
}

async function retryFlow(row) {
  try {
    await retryFlowApi(row.id);
    ElMessage.success(t("automationFlow.started"));
    fetchFlows();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
}

async function deleteFlow(row) {
  try {
    await deleteFlowApi(row.id);
    ElMessage.success(t("common.deleteSuccess") || "删除成功");
    fetchFlows();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
}

// ---------- WP7 定时调度 ----------

const scheduleVisible = ref(false);
// 从编排行打开时作为触发配置快照模板；工具栏打开时为 null
const scheduleFlow = ref(null);

function openSchedules(row) {
  scheduleFlow.value = row;
  scheduleVisible.value = true;
}

function onScheduleTriggered(flowId) {
  ElMessage.success(t("automationFlow.scheduleTriggered"));
  if (flowId) {
    fetchFlows();
  }
}

onMounted(() => {
  fetchFlows();
  fetchProjects();
});
</script>

<style scoped>
.page-container {
  padding: 20px;
}

/* 统计概览卡 */
.stat-row {
  display: flex;
  gap: 12px;
  margin-bottom: 16px;
  align-items: stretch;
}

.stat-card {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 18px;
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
  transition: all 0.2s;
  user-select: none;
}

.stat-card:hover {
  border-color: #c0c4cc;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.06);
}

.stat-card.active {
  border-color: #409eff;
  box-shadow: 0 0 0 1px #409eff inset;
}

.stat-icon {
  color: #909399;
}

.stat-card.active .stat-icon {
  color: #409eff;
}

.stat-num {
  font-size: 22px;
  font-weight: 600;
  line-height: 1.2;
  color: #303133;
}

.stat-label {
  font-size: 12px;
  color: #909399;
  margin-top: 2px;
}

.project-select {
  width: 180px;
  flex-shrink: 0;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

/* 编排列 */
.flow-cell {
  display: flex;
  flex-direction: column;
}

.flow-title {
  display: flex;
  align-items: center;
  gap: 8px;
  line-height: 20px;
}

.round-badge {
  flex-shrink: 0;
  display: inline-block;
  padding: 0 8px;
  height: 20px;
  line-height: 20px;
  border-radius: 10px;
  background: #ecf5ff;
  color: #409eff;
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.project-name {
  font-weight: 600;
}

.flow-sub {
  font-size: 12px;
  color: #909399;
  line-height: 18px;
  margin-top: 2px;
}

/* 状态列 */
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.mini-progress {
  margin-top: 4px;
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

/* 执行结果列 */
.exec-running {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #909399;
  font-size: 13px;
}

.exec-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.exec-head {
  display: flex;
  align-items: baseline;
  gap: 4px;
  font-size: 14px;
}

.pass-num {
  color: #67c23a;
  font-weight: 600;
}
.fail-num {
  color: #f56c6c;
  font-weight: 600;
}
.total-num {
  color: #909399;
}
.sep {
  color: #dcdfe6;
}

.pass-rate {
  margin-left: auto;
  font-size: 15px;
  font-weight: 600;
  color: #303133;
}

.exec-bar {
  display: flex;
  height: 6px;
  border-radius: 3px;
  overflow: hidden;
  background: #ebeef5;
}

.seg.pass {
  background: #67c23a;
}
.seg.fail {
  background: #f56c6c;
}

.exec-none {
  color: #c0c4cc;
}

/* 用例资产列 */
.asset-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
}

.asset-main {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}

.asset-sub {
  color: #909399;
}

.asset-sub b {
  color: #606266;
}

.asset-bind {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  color: #e6a23c;
  font-weight: 600;
}

.pagination-wrapper {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

:deep(.row-active) {
  background: #f0f7ff;
}
</style>
