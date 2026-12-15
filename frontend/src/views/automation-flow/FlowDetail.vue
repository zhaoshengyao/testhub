<template>
  <div v-loading="loading" class="page-container">
    <el-card shadow="never" class="mb16">
      <template #header>
        <div class="card-header">
          <el-button
            link
            @click="$router.push('/ai-generation/automation-flows')"
          >
            ← {{ $t("automationFlow.back") }}
          </el-button>
          <div class="header-actions">
            <el-tag :type="statusTagType(flow.status)">
              {{ $t(`automationFlow.status.${flow.status}`) }}
            </el-tag>
            <el-button
              v-if="canRetry && canOperate"
              link
              type="warning"
              @click="retry"
              >{{ $t("automationFlow.retry") }}</el-button
            >
            <el-button
              v-if="canGenerateFinal && canOperate"
              type="primary"
              size="small"
              @click="generateFinal"
              >{{ $t("automationFlow.generateFinal") }}</el-button
            >
          </div>
        </div>
      </template>

      <!-- 阶段进度 -->
      <el-steps
        :active="activeStep"
        finish-status="success"
        align-center
        class="mb16"
      >
        <el-step v-for="s in STAGES" :key="s.key" :title="s.label" />
      </el-steps>

      <el-descriptions :column="3" border size="small">
        <el-descriptions-item :label="$t('automationFlow.projectName')">{{
          flow.project_name
        }}</el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.creator')">{{
          flow.creator_name
        }}</el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.progress')">
          {{ flow.progress || 0 }}%
          <span v-if="flow.progress_detail" class="progress-detail">{{
            flow.progress_detail
          }}</span>
        </el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.uiBaseUrl')" :span="2">
          {{ flow.ui_base_url || "-" }}
        </el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.apiEnvironment')">
          {{ flow.api_environment_name || "-" }}
        </el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.createdAt')">{{
          formatTime(flow.created_at)
        }}</el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.completedAt')">{{
          formatTime(flow.completed_at)
        }}</el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.needsBinding')">
          <span
            :class="{
              'binding-warn': (flow.artifacts?.needs_manual_binding || 0) > 0,
            }"
          >
            {{ flow.artifacts?.needs_manual_binding || 0 }}
          </span>
        </el-descriptions-item>
      </el-descriptions>
      <el-alert
        v-if="flow.error_message"
        :title="flow.error_message"
        type="error"
        :closable="false"
        class="mt8"
      />
    </el-card>

    <!-- 用例映射 -->
    <el-card shadow="never" class="mb16">
      <template #header>
        <div class="card-header">
          <span>{{ $t("automationFlow.caseMap") }}</span>
          <el-tooltip
            :content="$t('automationFlow.caseMapTip')"
            placement="top"
          >
            <el-icon class="tip-icon"><InfoFilled /></el-icon>
          </el-tooltip>
        </div>
      </template>
      <el-table :data="caseMapRows" stripe size="small" max-height="320">
        <el-table-column
          type="index"
          :label="$t('automationFlow.seq')"
          width="60"
        />
        <el-table-column
          prop="core_id"
          :label="$t('automationFlow.uiCases') + ' ID'"
          width="110"
        />
        <el-table-column
          prop="title"
          :label="$t('automationFlow.caseTitle')"
          min-width="200"
          show-overflow-tooltip
        >
          <template #default="{ row }">{{ row.title || "-" }}</template>
        </el-table-column>
        <el-table-column
          prop="status"
          :label="$t('automationFlow.flowStatus')"
          width="120"
        >
          <template #default="{ row }">
            <el-tag
              size="small"
              :type="
                row.status === 'generated'
                  ? 'success'
                  : row.status === 'skipped'
                    ? 'info'
                    : 'warning'
              "
            >
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="ui_case_id" label="UI Case ID" width="120" />
        <el-table-column
          prop="steps"
          :label="$t('automationFlow.caseCount')"
          width="90"
        />
        <el-table-column
          prop="needs_binding"
          :label="$t('automationFlow.needsBinding')"
          width="110"
        >
          <template #default="{ row }">
            <span :class="{ 'binding-warn': row.needs_binding > 0 }">{{
              row.needs_binding || 0
            }}</span>
          </template>
        </el-table-column>
        <el-table-column
          prop="reason"
          label="Reason"
          min-width="180"
          show-overflow-tooltip
        />
      </el-table>
    </el-card>

    <!-- 人工绑定 -->
    <el-card shadow="never" class="mb16">
      <template #header>
        <div class="card-header">
          <span
            >{{ $t("automationFlow.bindingPanel") }}（{{
              bindingItems.length
            }}）</span
          >
          <el-button
            v-if="canOperate && bindingItems.length"
            type="primary"
            size="small"
            :loading="bindingSaving"
            @click="saveAllBindings"
            >{{ $t("automationFlow.bindAll") }}</el-button
          >
        </div>
      </template>
      <el-alert
        :title="$t('automationFlow.bindingPanelTip')"
        type="info"
        :closable="false"
        class="mb8"
      />
      <el-empty
        v-if="!bindingItems.length"
        :description="$t('automationFlow.noBindingItems')"
        :image-size="60"
      />
      <el-table v-else :data="bindingItems" stripe size="small">
        <el-table-column
          prop="case_title"
          :label="$t('automationFlow.caseTitle')"
          min-width="180"
          show-overflow-tooltip
        />
        <el-table-column
          prop="step_number"
          :label="$t('automationFlow.stepNo')"
          width="80"
        />
        <el-table-column
          prop="description"
          :label="$t('automationFlow.stepDesc')"
          min-width="220"
          show-overflow-tooltip
        />
        <el-table-column
          :label="$t('automationFlow.suggestedElement')"
          width="160"
        >
          <template #default="{ row }">
            <span v-if="row.suggested_element_id"
              >{{ elementName(row.suggested_element_id) }}（{{
                row.confidence
              }}）</span
            >
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column
          :label="$t('automationFlow.bindElement')"
          min-width="230"
        >
          <template #default="{ row }">
            <el-select
              v-model="row.selected_element_id"
              filterable
              size="small"
              :placeholder="$t('automationFlow.bindElementPlaceholder')"
              style="width: 100%"
            >
              <el-option
                v-for="el in bindingElements"
                :key="el.id"
                :label="`${el.name}（${el.page || '-'}）`"
                :value="el.id"
              />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column :label="$t('automationFlow.reportActions')" width="90">
          <template #default="{ row }">
            <el-button
              size="small"
              type="primary"
              link
              :disabled="!row.selected_element_id"
              :loading="row.saving"
              @click="saveBinding(row)"
              >{{ $t("automationFlow.bindSave") }}</el-button
            >
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- 执行与产物 -->
    <el-card v-if="flow.artifacts?.ui_execution_id" shadow="never" class="mb16">
      <template #header>{{ $t("automationFlow.uiExecution") }}</template>
      <el-descriptions :column="4" border size="small">
        <el-descriptions-item label="ID">
          <el-link
            type="primary"
            @click="
              $router.push(
                `/ui-automation/executions/${flow.artifacts.ui_execution_id}`,
              )
            "
          >
            {{ flow.artifacts.ui_execution_id }}
          </el-link>
        </el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.flowStatus')">
          {{ flow.artifacts.ui_execution_stats?.status || "-" }}
        </el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.summaryPassed')">
          {{ flow.artifacts.ui_execution_stats?.passed ?? "-" }}
        </el-descriptions-item>
        <el-descriptions-item :label="$t('automationFlow.summaryFailed')">
          {{ flow.artifacts.ui_execution_stats?.failed ?? "-" }}
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- 缺陷确认（B4） -->
    <el-card
      v-if="flow.status === 'awaiting_confirmation'"
      shadow="never"
      class="mb16"
    >
      <template #header>
        <div class="card-header">
          <span>{{ $t("automationFlow.defectPanel") }}</span>
          <el-button
            v-if="canOperate"
            type="primary"
            size="small"
            :disabled="!defectRows.length"
            @click="confirmDefects"
            >{{ $t("automationFlow.confirmDefects") }}</el-button
          >
        </div>
      </template>
      <el-alert
        :title="$t('automationFlow.defectPanelTip')"
        type="warning"
        :closable="false"
        class="mb8"
      />
      <el-alert
        v-if="!canOperate"
        :title="$t('automationFlow.defectReadonlyTip')"
        type="info"
        :closable="false"
        class="mb8"
      />
      <el-table
        :data="defectRows"
        stripe
        size="small"
        @selection-change="(val) => (defectSelection = val)"
      >
        <el-table-column v-if="canOperate" type="selection" width="46" />
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column
          prop="kind"
          :label="$t('automationFlow.defectKind')"
          width="90"
        >
          <template #default="{ row }">
            {{
              row.kind === "api"
                ? $t("automationFlow.defectKindApi")
                : $t("automationFlow.defectKindUi")
            }}
          </template>
        </el-table-column>
        <el-table-column
          prop="name"
          :label="$t('automationFlow.defectName')"
          min-width="160"
          show-overflow-tooltip
        />
        <el-table-column
          prop="message"
          :label="$t('automationFlow.defectMessage')"
          min-width="220"
          show-overflow-tooltip
        />
        <el-table-column
          prop="source_case_id"
          :label="$t('automationFlow.defectSource')"
          width="100"
        >
          <template #default="{ row }">{{
            row.source_case_id ? "#" + row.source_case_id : "-"
          }}</template>
        </el-table-column>
        <el-table-column
          prop="status"
          :label="$t('automationFlow.flowStatus')"
          width="100"
        />
      </el-table>
      <el-input
        v-if="canOperate"
        v-model="defectComment"
        type="textarea"
        :rows="2"
        maxlength="500"
        :placeholder="$t('automationFlow.defectCommentPlaceholder')"
        class="mt8"
      />
    </el-card>

    <!-- 报告 -->
    <el-card shadow="never" class="mb16">
      <template #header>{{ $t("automationFlow.reports") }}</template>
      <div v-if="!reports.length" class="empty-text">
        {{ $t("automationFlow.noReports") }}
      </div>
      <div v-else class="report-tabs">
        <el-tabs v-model="activeReport">
          <el-tab-pane
            v-for="r in reports"
            :key="r.version"
            :name="String(r.version)"
            :label="
              r.version === 1
                ? $t('automationFlow.reportInitial')
                : $t('automationFlow.reportFinal')
            "
          >
            <el-descriptions :column="4" border size="small" class="mb8">
              <el-descriptions-item
                :label="$t('automationFlow.summaryGenerated')"
              >
                {{ r.summary?.generated ?? "-" }}
              </el-descriptions-item>
              <el-descriptions-item
                :label="$t('automationFlow.summarySkipped')"
              >
                {{ r.summary?.skipped ?? "-" }}
              </el-descriptions-item>
              <el-descriptions-item
                :label="$t('automationFlow.summaryNeedsBinding')"
              >
                {{ r.summary?.needs_manual_binding ?? "-" }}
              </el-descriptions-item>
              <el-descriptions-item :label="$t('automationFlow.summaryFailed')">
                {{ r.summary?.executions?.[0]?.failed ?? "-" }}
              </el-descriptions-item>
            </el-descriptions>
            <el-descriptions
              v-if="r.summary?.defect_stats"
              :column="4"
              border
              size="small"
              class="mb8"
            >
              <el-descriptions-item
                :label="$t('automationFlow.defectStatsAuto')"
              >
                {{ r.summary.defect_stats.auto_total ?? "-" }}
              </el-descriptions-item>
              <el-descriptions-item
                :label="$t('automationFlow.defectStatsConfirmed')"
              >
                {{ r.summary.defect_stats.confirmed ?? "-" }}
              </el-descriptions-item>
              <el-descriptions-item
                :label="$t('automationFlow.defectStatsDismissed')"
              >
                {{ r.summary.defect_stats.dismissed ?? "-" }}
              </el-descriptions-item>
              <el-descriptions-item
                :label="$t('automationFlow.defectStatsComment')"
              >
                {{ r.content?.confirm_comment || "-" }}
              </el-descriptions-item>
            </el-descriptions>
            <!-- 执行结果 -->
            <div
              v-if="(r.summary?.executions || []).length"
              class="report-section-title"
            >
              {{ $t("automationFlow.reportExecResults") }}
            </div>
            <el-table
              v-if="(r.summary?.executions || []).length"
              :data="r.summary.executions"
              stripe
              size="small"
              class="mb8"
            >
              <el-table-column
                :label="$t('automationFlow.reportSource')"
                width="90"
              >
                <template #default="{ row }">{{
                  row.source === "ui" ? "UI" : "API"
                }}</template>
              </el-table-column>
              <el-table-column prop="id" label="ID" width="90" />
              <el-table-column
                prop="status"
                :label="$t('automationFlow.flowStatus')"
                width="120"
              />
              <el-table-column
                prop="passed"
                :label="$t('automationFlow.summaryPassed')"
                width="90"
              />
              <el-table-column
                prop="failed"
                :label="$t('automationFlow.summaryFailed')"
                width="90"
              />
              <el-table-column
                :label="$t('automationFlow.failureBreakdown')"
                min-width="240"
              >
                <template #default="{ row }">
                  <template v-if="row.failure_breakdown">
                    <el-tag
                      v-for="b in breakdownEntries(row.failure_breakdown)"
                      :key="b.key"
                      size="small"
                      :type="b.type"
                      style="margin-right: 4px"
                      >{{ b.label }} {{ b.count }}</el-tag
                    >
                    <span v-if="!breakdownEntries(row.failure_breakdown).length"
                      >-</span
                    >
                  </template>
                  <span v-else>-</span>
                </template>
              </el-table-column>
              <el-table-column
                prop="total"
                :label="$t('automationFlow.reportTotal')"
                width="90"
              />
              <el-table-column
                :label="$t('automationFlow.reportActions')"
                min-width="120"
              >
                <template #default="{ row }">
                  <el-link
                    v-if="row.source === 'ui'"
                    type="primary"
                    @click="$router.push(`/ui-automation/executions/${row.id}`)"
                    >{{ $t("automationFlow.viewUiExecution") }}</el-link
                  >
                  <span v-else>{{
                    row.allure ? $t("automationFlow.reports") : "-"
                  }}</span>
                </template>
              </el-table-column>
            </el-table>

            <!-- 用例明细 -->
            <div class="report-section-title">
              {{ $t("automationFlow.reportCaseDetail") }}
            </div>
            <el-table
              :data="caseMapReportRows(r)"
              stripe
              size="small"
              max-height="320"
              class="mb8"
            >
              <el-table-column
                type="index"
                :label="$t('automationFlow.seq')"
                width="60"
              />
              <el-table-column
                prop="core_id"
                :label="$t('automationFlow.uiCases') + ' ID'"
                width="110"
              />
              <el-table-column
                prop="title"
                :label="$t('automationFlow.caseTitle')"
                min-width="200"
                show-overflow-tooltip
              >
                <template #default="{ row }">{{ row.title || "-" }}</template>
              </el-table-column>
              <el-table-column
                prop="status"
                :label="$t('automationFlow.flowStatus')"
                width="110"
              >
                <template #default="{ row }">
                  <el-tag
                    size="small"
                    :type="
                      row.status === 'generated'
                        ? 'success'
                        : row.status === 'skipped'
                          ? 'info'
                          : 'warning'
                    "
                  >
                    {{ row.status }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column
                prop="ui_case_id"
                label="UI Case ID"
                width="110"
              />
              <el-table-column
                prop="steps"
                :label="$t('automationFlow.caseCount')"
                width="90"
              />
              <el-table-column
                prop="needs_binding"
                :label="$t('automationFlow.needsBinding')"
                width="110"
              >
                <template #default="{ row }">
                  <span :class="{ 'binding-warn': row.needs_binding > 0 }">{{
                    row.needs_binding || 0
                  }}</span>
                </template>
              </el-table-column>
            </el-table>

            <!-- 原始数据（折叠） -->
            <el-collapse class="report-raw">
              <el-collapse-item
                :title="$t('automationFlow.reportRawJson')"
                name="raw"
              >
                <pre class="report-json">{{ JSON.stringify(r, null, 2) }}</pre>
              </el-collapse-item>
            </el-collapse>
          </el-tab-pane>
        </el-tabs>

        <!-- 自愈审计：AI 自动登记/复用元素的历史，可回滚 -->
        <div class="report-section-title heal-audit-title">
          {{ $t("automationFlow.selfHealAudit") }}
        </div>
        <el-table
          :data="healAuditRows"
          stripe
          size="small"
          max-height="320"
          class="mb8"
        >
          <el-table-column
            prop="created_at"
            :label="$t('automationFlow.selfHealTime')"
            width="160"
          >
            <template #default="{ row }">{{
              formatTime(row.created_at)
            }}</template>
          </el-table-column>
          <el-table-column
            prop="action"
            :label="$t('automationFlow.selfHealAction')"
            width="90"
          >
            <template #default="{ row }">
              <el-tag
                size="small"
                :type="row.action === 'create' ? 'warning' : 'info'"
              >
                {{
                  row.action === "create"
                    ? $t("automationFlow.selfHealCreate")
                    : $t("automationFlow.selfHealReuse")
                }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column
            prop="step_desc"
            :label="$t('automationFlow.selfHealStep')"
            min-width="200"
            show-overflow-tooltip
          />
          <el-table-column
            :label="$t('automationFlow.selfHealLocator')"
            min-width="180"
            show-overflow-tooltip
          >
            <template #default="{ row }"
              >{{ row.strategy }}: {{ row.locator_value }}</template
            >
          </el-table-column>
          <el-table-column
            prop="page_path"
            :label="$t('automationFlow.selfHealPage')"
            width="140"
            show-overflow-tooltip
          />
          <el-table-column
            :label="$t('automationFlow.selfHealStatus')"
            width="90"
          >
            <template #default="{ row }">
              <el-tag size="small" :type="row.reverted ? 'info' : 'success'">
                {{
                  row.reverted
                    ? $t("automationFlow.selfHealReverted")
                    : $t("automationFlow.selfHealActive")
                }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="$t('automationFlow.operation')" width="90">
            <template #default="{ row }">
              <el-button
                v-if="!row.reverted"
                link
                type="danger"
                size="small"
                @click="onRevertHeal(row)"
              >
                {{ $t("automationFlow.selfHealRevert") }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-card>

    <!-- 阶段日志 -->
    <el-card shadow="never">
      <template #header>{{ $t("automationFlow.stageLogs") }}</template>
      <div class="stage-log-scroll">
        <el-timeline>
          <el-timeline-item
            v-for="(log, i) in flow.stage_logs || []"
            :key="i"
            :type="
              log.level === 'error'
                ? 'danger'
                : log.level === 'warning'
                  ? 'warning'
                  : 'primary'
            "
            :timestamp="log.ts"
          >
            {{ log.message }}
          </el-timeline-item>
        </el-timeline>
      </div>
      <div v-if="!(flow.stage_logs || []).length" class="empty-text">-</div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { useI18n } from "vue-i18n";
import {
  bindSteps,
  confirmFlowDefects,
  generateFinalReport,
  getBindingItems,
  getFlowDefects,
  getFlowDetail,
  getFlowReports,
  getSelfHealAudits,
  isActiveStatus,
  revertSelfHeal,
  retryFlow,
  statusTagType,
} from "@/api/automationFlow";
import { connectFlow } from "@/utils/taskSocket";

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const flow = ref({});
const reports = ref([]);
const loading = ref(false);
const activeReport = ref("1");
// B4 缺陷确认面板
const defectRows = ref([]);
const defectSelection = ref([]);
const defectComment = ref("");
// 人工绑定面板
const bindingItems = ref([]);
const bindingElements = ref([]);
// 自愈审计面板：AI 自动登记/复用元素的历史
const healAuditRows = ref([]);

// 失败分布：按错误类型分桶展示（与 services._FAILURE_CLASS_RULES 桶一致）
const FAILURE_BUCKETS = [
  { key: "assertion", labelKey: "fbAssertion", type: "danger" },
  { key: "element_missing", labelKey: "fbElementMissing", type: "warning" },
  { key: "llm", labelKey: "fbLlm", type: "info" },
  { key: "timeout", labelKey: "fbTimeout", type: "warning" },
  { key: "other", labelKey: "fbOther", type: "info" },
];
const breakdownEntries = (bd) =>
  FAILURE_BUCKETS.filter((b) => (bd[b.key] || 0) > 0).map((b) => ({
    ...b,
    label: t(`automationFlow.${b.labelKey}`),
    count: bd[b.key],
  }));
const bindingSaving = ref(false);
// B5：操作权限（后端 retrieve 注入 can_operate = 创建人/管理员）
const canOperate = computed(() => flow.value.can_operate !== false);
// B5：WS 实时推送（断线自动回退 5s 轮询）
const wsConnected = ref(false);
let taskSocket = null;
let refreshTimer = null;

const STAGES = computed(() => [
  { key: "allocating", label: t("automationFlow.status.allocating") },
  { key: "generating_ui", label: t("automationFlow.status.generating_ui") },
  { key: "executing", label: t("automationFlow.status.executing") },
  {
    key: "reporting_initial",
    label: t("automationFlow.status.reporting_initial"),
  },
  { key: "completed", label: t("automationFlow.status.completed") },
]);

// 状态 → 显示节点索引（STAGES 共 5 节点；completed=5 表示越过末节点使全部亮绿）
const STAGE_INDEX = {
  created: 0,
  queued: 0,
  allocating: 0,
  generating_ui: 1,
  generating_api: 1,
  executing: 2,
  reporting_initial: 3,
  awaiting_confirmation: 3,
  reporting_final: 4,
  completed: 5,
};

const activeStep = computed(() => {
  const idx = STAGE_INDEX[flow.value.status] ?? 0;
  if (flow.value.status === "failed" || flow.value.status === "cancelled") {
    return STAGE_INDEX[flow.value.current_stage] ?? 0;
  }
  return Math.min(Math.max(0, idx), STAGES.value.length);
});

const canRetry = computed(() =>
  ["failed", "cancelled", "completed"].includes(flow.value.status),
);
// B4：终版报告仅待确认状态可生成（后端同约束）
const canGenerateFinal = computed(
  () => flow.value.status === "awaiting_confirmation",
);

const caseMapRows = computed(() => {
  const cm = flow.value.artifacts?.case_map || {};
  return Object.entries(cm).map(([coreId, v]) => ({
    core_id: coreId,
    title: v.title || "",
    status: v.status,
    ui_case_id: v.ui_case_id || "-",
    steps: v.steps ?? "-",
    needs_binding: v.needs_binding ?? 0,
    reason: v.reason || "",
  }));
});

// 报告用例明细：content.case_map 优先，title 缺失时从 artifacts（detail API 已兜底）合并
const caseMapReportRows = (r) => {
  const cm = r.content?.case_map || {};
  const artifactMap = flow.value.artifacts?.case_map || {};
  return Object.entries(cm).map(([coreId, v]) => ({
    core_id: coreId,
    title: v.title || artifactMap[coreId]?.title || "",
    status: v.status,
    ui_case_id: v.ui_case_id || "-",
    steps: v.steps ?? "-",
    needs_binding: v.needs_binding ?? 0,
  }));
};

const formatTime = (ts) => {
  if (!ts) return "-";
  return String(ts).replace("T", " ").slice(0, 19);
};

let timer = null;

async function fetchFlow() {
  try {
    const res = await getFlowDetail(route.params.id);
    flow.value = res.data;
    fetchDefects();
    fetchBindingItems();
    fetchSelfHealAudits();
  } catch (e) {
    // B5：不可见/不存在时给出明确提示并回列表（此前只 console.error）
    const code = e?.response?.status;
    if (code === 404 || code === 403) {
      ElMessage.error(t("automationFlow.flowNotFound"));
      router.replace("/ai-generation/automation-flows");
      return;
    }
    console.error("fetch flow failed", e);
  }
}

// B4：待确认状态下拉取缺陷清单（已拉取过则不重复拉）
async function fetchDefects(force = false) {
  if (flow.value.status !== "awaiting_confirmation") return;
  if (!force && defectRows.value.length) return;
  try {
    const res = await getFlowDefects(route.params.id);
    defectRows.value = res.data || [];
    defectSelection.value = [];
  } catch (e) {
    console.error("fetch defects failed", e);
  }
}

// 人工绑定：拉取待绑定步骤 + 项目元素候选
async function fetchBindingItems() {
  if (!flow.value.artifacts?.ui_case_ids?.length) return;
  try {
    const res = await getBindingItems(route.params.id);
    bindingItems.value = (res.data.items || []).map((it) => ({
      ...it,
      selected_element_id: it.suggested_element_id || null,
    }));
    bindingElements.value = res.data.elements || [];
  } catch (e) {
    console.error("fetch binding items failed", e);
  }
}

const elementName = (id) =>
  bindingElements.value.find((e) => e.id === id)?.name || `#${id}`;

// 自愈审计：拉取 AI 自动登记/复用元素的记录
async function fetchSelfHealAudits() {
  try {
    const res = await getSelfHealAudits(route.params.id);
    healAuditRows.value = res.data || [];
  } catch (e) {
    console.error("fetch self-heal audits failed", e);
  }
}

// 自愈审计：回滚一条自愈回写（元素回待绑定，create 且无引用的元素删除）
async function onRevertHeal(row) {
  try {
    await ElMessageBox.confirm(
      t("automationFlow.selfHealRevertConfirm"),
      t("automationFlow.selfHealRevert"),
      { type: "warning" },
    );
  } catch {
    return;
  }
  try {
    await revertSelfHeal(route.params.id, row.id);
    ElMessage.success(t("automationFlow.selfHealRevertDone"));
    await fetchSelfHealAudits();
    fetchFlow();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
}

// 人工绑定：单行保存
async function saveBinding(row) {
  row.saving = true;
  try {
    const res = await bindSteps(route.params.id, [
      { step_id: row.step_id, element_id: row.selected_element_id },
    ]);
    const data = res.data || {};
    if (data.errors?.length) {
      ElMessage.error(data.errors[0]?.detail || String(data.errors[0]));
    } else {
      ElMessage.success(t("automationFlow.bindDone"));
    }
    await fetchBindingItems();
    fetchFlow();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  } finally {
    row.saving = false;
  }
}

// 人工绑定：批量保存（选中推荐/手选元素的行一起提交）
async function saveAllBindings() {
  const rows = bindingItems.value.filter((r) => r.selected_element_id);
  if (!rows.length) return;
  bindingSaving.value = true;
  try {
    const res = await bindSteps(
      route.params.id,
      rows.map((r) => ({
        step_id: r.step_id,
        element_id: r.selected_element_id,
      })),
    );
    const data = res.data || {};
    if (data.errors?.length) {
      ElMessage.warning(
        t("automationFlow.bindPartial", {
          ok: data.bound,
          err: data.errors.length,
        }),
      );
    } else {
      ElMessage.success(t("automationFlow.bindAllDone", { n: data.bound }));
    }
    await fetchBindingItems();
    fetchFlow();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  } finally {
    bindingSaving.value = false;
  }
}

// B4：确认缺陷（勾选=有效并转 open，未勾选=删除）
async function confirmDefects() {
  const selected = defectSelection.value.length;
  const rest = defectRows.value.length - selected;
  try {
    await ElMessageBox.confirm(
      t("automationFlow.defectConfirmTip", { n: selected, rest }),
      { type: "warning" },
    );
  } catch {
    return;
  }
  try {
    const ids = defectSelection.value.map((row) => row.id);
    await confirmFlowDefects(route.params.id, ids, defectComment.value);
    ElMessage.success(t("automationFlow.defectConfirmed"));
    defectComment.value = "";
    await fetchDefects(true);
    fetchFlow();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
}

async function fetchReports() {
  try {
    const res = await getFlowReports(route.params.id);
    reports.value = res.data || [];
    if (reports.value.length) {
      activeReport.value = String(
        Math.max(...reports.value.map((r) => r.version)),
      );
    }
  } catch (e) {
    console.error("fetch reports failed", e);
  }
}

async function retry() {
  try {
    await ElMessageBox.confirm(t("automationFlow.retryConfirm"), {
      type: "warning",
    });
  } catch {
    return;
  }
  try {
    await retryFlow(route.params.id);
    ElMessage.success(t("automationFlow.started"));
    fetchFlow();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
}

// B5：WS 事件 → 实时更新（log 追加 timeline；status/progress 节流拉详情；done 加刷报告）
function handleWsEvent(evt) {
  const type = evt?.type;
  if (type === "log") {
    if (!Array.isArray(flow.value.stage_logs)) flow.value.stage_logs = [];
    flow.value.stage_logs.push({
      ts: evt.ts || new Date().toISOString().slice(0, 19).replace("T", " "),
      level: evt.level || "info",
      message: evt.message || "",
    });
    return;
  }
  if (type === "progress") {
    // 实时进度：直接更新本地 percent + detail（不必等节流拉详情）
    if (typeof evt.percent === "number")
      flow.value.progress = Math.round(evt.percent);
    if (evt.detail) flow.value.progress_detail = evt.detail;
    scheduleRefresh(false);
    return;
  }
  if (type === "status") scheduleRefresh(false);
  if (type === "done") scheduleRefresh(true);
}

function scheduleRefresh(withReports) {
  if (refreshTimer) return;
  refreshTimer = setTimeout(async () => {
    refreshTimer = null;
    await fetchFlow();
    if (withReports) fetchReports();
  }, 400);
}

async function generateFinal() {
  try {
    await generateFinalReport(route.params.id);
    ElMessage.success(t("automationFlow.finalReportGenerated"));
    fetchFlow();
    fetchReports();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
}

onMounted(() => {
  loading.value = true;
  Promise.all([fetchFlow(), fetchReports()]).finally(() => {
    loading.value = false;
  });
  // B5：WS 实时推送；断线时自动回退 5s 轮询（轮询逻辑保留作保底）
  taskSocket = connectFlow(route.params.id, {
    onOpen: () => {
      wsConnected.value = true;
    },
    onClose: () => {
      wsConnected.value = false;
    },
    onEvent: handleWsEvent,
  });
  timer = setInterval(() => {
    if (!wsConnected.value && isActiveStatus(flow.value.status)) {
      fetchFlow();
    }
  }, 5000);
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
  if (refreshTimer) clearTimeout(refreshTimer);
  if (taskSocket) taskSocket.close();
});
</script>

<style scoped>
.page-container {
  padding: 20px;
}

.mb16 {
  margin-bottom: 16px;
}

.mb8 {
  margin-bottom: 8px;
}

.mt8 {
  margin-top: 8px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.binding-warn {
  color: #e6a23c;
  font-weight: 600;
}

.progress-detail {
  margin-left: 8px;
  color: #909399;
  font-size: 12px;
}

.stage-log-scroll {
  max-height: 420px;
  overflow-y: auto;
}

.report-json {
  background: #f5f7fa;
  padding: 12px;
  border-radius: 4px;
  font-size: 12px;
  max-height: 400px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}

.report-section-title {
  font-weight: 600;
  margin: 8px 0;
}

.report-raw {
  margin-top: 8px;
}

.empty-text {
  color: #909399;
  text-align: center;
  padding: 16px;
}
</style>
