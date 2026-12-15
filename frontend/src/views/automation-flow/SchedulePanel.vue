<template>
  <el-dialog
    :model-value="modelValue"
    :title="t('automationFlow.scheduleTitle')"
    width="920px"
    destroy-on-close
    @update:model-value="(v) => emit('update:modelValue', v)"
    @open="fetchList"
  >
    <!-- 工具行 -->
    <div class="schedule-toolbar">
      <el-button type="primary" :icon="Plus" @click="openCreate">
        {{ t("automationFlow.scheduleCreate") }}
      </el-button>
      <span class="schedule-hint">
        {{ t("automationFlow.scheduleHint") }}
      </span>
    </div>

    <el-table v-loading="loading" :data="rows" size="default" border>
      <el-table-column
        prop="name"
        :label="t('automationFlow.scheduleName')"
        min-width="140"
        show-overflow-tooltip
      />
      <el-table-column
        :label="t('automationFlow.scheduleCadence')"
        min-width="150"
      >
        <template #default="{ row }">{{ cadenceText(row) }}</template>
      </el-table-column>
      <el-table-column :label="t('automationFlow.scheduleStatus')" width="90">
        <template #default="{ row }">
          <el-tag
            :type="row.status === 'ACTIVE' ? 'success' : 'info'"
            size="small"
          >
            {{
              row.status === "ACTIVE"
                ? t("automationFlow.scheduleActive")
                : t("automationFlow.schedulePaused")
            }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column
        :label="t('automationFlow.scheduleNextRun')"
        min-width="150"
      >
        <template #default="{ row }">{{ fmtTime(row.next_run_time) }}</template>
      </el-table-column>
      <el-table-column
        :label="t('automationFlow.scheduleStats')"
        min-width="130"
      >
        <template #default="{ row }">
          <span class="schedule-stats">
            {{
              t("automationFlow.scheduleStatsLine", {
                total: row.total_runs || 0,
                ok: row.successful_runs || 0,
                fail: row.failed_runs || 0,
              })
            }}
          </span>
        </template>
      </el-table-column>
      <el-table-column
        :label="t('automationFlow.scheduleLastFlow')"
        min-width="110"
      >
        <template #default="{ row }">
          <el-tag
            v-if="row.last_flow_status"
            :type="statusTagType(row.last_flow_status)"
            size="small"
          >
            {{ flowStatusText(row.last_flow_status) }}
          </el-tag>
          <span v-else class="schedule-muted">—</span>
        </template>
      </el-table-column>
      <el-table-column
        :label="t('automationFlow.scheduleActions')"
        width="220"
        fixed="right"
      >
        <template #default="{ row }">
          <el-button
            link
            type="primary"
            size="small"
            :loading="row._busy"
            @click="onTrigger(row)"
          >
            {{ t("automationFlow.scheduleTriggerNow") }}
          </el-button>
          <el-button
            v-if="row.status === 'ACTIVE'"
            link
            type="warning"
            size="small"
            @click="onPause(row)"
          >
            {{ t("automationFlow.schedulePause") }}
          </el-button>
          <el-button
            v-else
            link
            type="success"
            size="small"
            @click="onResume(row)"
          >
            {{ t("automationFlow.scheduleResume") }}
          </el-button>
          <el-button link size="small" @click="openEdit(row)">
            {{ t("automationFlow.scheduleEdit") }}
          </el-button>
          <el-button link type="danger" size="small" @click="onDelete(row)">
            {{ t("automationFlow.scheduleDelete") }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 新建 / 编辑表单 -->
    <el-dialog
      v-model="formVisible"
      :title="
        editingId
          ? t('automationFlow.scheduleEditTitle')
          : t('automationFlow.scheduleCreateTitle')
      "
      width="520px"
      append-to-body
    >
      <el-form :model="form" label-width="110px">
        <el-form-item :label="t('automationFlow.scheduleName')" required>
          <el-input
            v-model="form.name"
            :placeholder="t('automationFlow.scheduleNamePh')"
            maxlength="60"
          />
        </el-form-item>
        <el-form-item :label="t('automationFlow.scheduleCadenceType')" required>
          <el-radio-group v-model="form.trigger_type">
            <el-radio-button label="DAILY">
              {{ t("automationFlow.scheduleDaily") }}
            </el-radio-button>
            <el-radio-button label="WEEKLY">
              {{ t("automationFlow.scheduleWeekly") }}
            </el-radio-button>
            <el-radio-button label="INTERVAL">
              {{ t("automationFlow.scheduleInterval") }}
            </el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item
          v-if="form.trigger_type !== 'INTERVAL'"
          :label="t('automationFlow.scheduleTime')"
          required
        >
          <el-time-select
            v-model="form.time"
            start="00:00"
            end="23:59"
            step="00:30"
            style="width: 160px"
          />
          <el-select
            v-if="form.trigger_type === 'WEEKLY'"
            v-model="form.weekday"
            style="width: 120px; margin-left: 8px"
          >
            <el-option
              v-for="d in 7"
              :key="d - 1"
              :value="d - 1"
              :label="weekdayText(d - 1)"
            />
          </el-select>
        </el-form-item>
        <el-form-item
          v-else
          :label="t('automationFlow.scheduleHours')"
          required
        >
          <el-input-number v-model="form.hours" :min="1" :max="168" />
          <span class="schedule-hint" style="margin-left: 8px">
            {{ t("automationFlow.scheduleHoursUnit") }}
          </span>
        </el-form-item>
        <el-form-item
          v-if="!props.flow"
          :label="t('automationFlow.scheduleProject')"
          required
        >
          <el-select
            v-model="form.project"
            :placeholder="t('automationFlow.allProjects')"
            style="width: 220px"
            @change="onProjectChange"
          >
            <el-option
              v-for="p in projects"
              :key="p.id"
              :label="p.name"
              :value="p.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item
          v-if="!props.flow"
          :label="t('automationFlow.scheduleTemplateFlow')"
          required
        >
          <el-select
            v-model="form.template_run"
            filterable
            :placeholder="t('automationFlow.scheduleTemplateFlowPh')"
            style="width: 100%"
          >
            <el-option
              v-for="f in templateFlows"
              :key="f.id"
              :label="`${f.project_name} · #${String(f.id).slice(0, 8)} · ${t('automationFlow.roundLabel', { n: f.round_no })}`"
              :value="f.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item
          v-if="props.flow && !editingId"
          :label="t('automationFlow.scheduleTemplate')"
        >
          <el-switch v-model="form.useTemplate" />
          <span class="schedule-hint" style="margin-left: 8px">
            {{ templateHint }}
          </span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="formVisible = false">
          {{ t("common.cancel") }}
        </el-button>
        <el-button type="primary" :loading="saving" @click="onSave">
          {{ t("common.confirm") }}
        </el-button>
      </template>
    </el-dialog>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Plus } from "@element-plus/icons-vue";
import { useI18n } from "vue-i18n";
import {
  createFlowSchedule,
  deleteFlowSchedule,
  getFlows,
  getFlowSchedules,
  pauseFlowSchedule,
  resumeFlowSchedule,
  statusTagType,
  triggerFlowScheduleNow,
  updateFlowSchedule,
} from "@/api/automationFlow";
import { getProjects } from "@/api/projects";

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // 从编排行打开时传入该行：用作触发配置快照模板
  flow: { type: Object, default: null },
});
const emit = defineEmits(["update:modelValue", "triggered"]);

const { t } = useI18n();
const rows = ref([]);
const loading = ref(false);
const formVisible = ref(false);
const saving = ref(false);
const editingId = ref(null);
const projects = ref([]);
const templateFlows = ref([]);
const form = ref(emptyForm());

function emptyForm() {
  return {
    name: "",
    project: null,
    template_run: null,
    trigger_type: "DAILY",
    time: "09:00",
    weekday: 0,
    hours: 24,
    useTemplate: true,
  };
}

const templateHint = computed(() => {
  if (props.flow)
    return t("automationFlow.scheduleTemplateFrom", { name: props.flow.id });
  return t("automationFlow.scheduleTemplateNone");
});

const cadenceText = (row) => {
  const cfg = row.trigger_config || {};
  if (row.trigger_type === "DAILY") {
    return t("automationFlow.scheduleCadenceDaily", {
      time: cfg.time || "09:00",
    });
  }
  if (row.trigger_type === "WEEKLY") {
    return t("automationFlow.scheduleCadenceWeekly", {
      day: weekdayText(cfg.weekday ?? 0),
      time: cfg.time || "09:00",
    });
  }
  return t("automationFlow.scheduleCadenceInterval", {
    hours: cfg.hours || 24,
  });
};

const weekdayText = (weekday) => t(`automationFlow.scheduleWeekday${weekday}`);

const fmtTime = (value) => {
  if (!value) return "—";
  return String(value).replace("T", " ").slice(0, 19);
};

const flowStatusText = (status) => t(`automationFlow.status.${status}`);

const fetchProjects = async () => {
  if (projects.value.length || props.flow) return;
  try {
    const { data } = await getProjects();
    projects.value = data.results || data || [];
  } catch (e) {
    console.error("fetch projects failed", e);
  }
};

// 模板编排下拉：选定项目后拉取该项目最近的编排（最多 20 条）
const onProjectChange = async (projectId) => {
  templateFlows.value = [];
  form.value.template_run = null;
  if (!projectId) return;
  try {
    const { data } = await getFlows({ project: projectId, page_size: 20 });
    templateFlows.value = data.results || data || [];
  } catch (e) {
    console.error("fetch flows failed", e);
  }
};

const fetchList = async () => {
  loading.value = true;
  fetchProjects();
  try {
    const params = {};
    if (props.flow?.project) params.project = props.flow.project;
    const { data } = await getFlowSchedules(params);
    rows.value = (data.results || data || []).map((r) => ({
      ...r,
      _busy: false,
    }));
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  } finally {
    loading.value = false;
  }
};

const openCreate = () => {
  editingId.value = null;
  form.value = emptyForm();
  formVisible.value = true;
};

const openEdit = (row) => {
  editingId.value = row.id;
  const cfg = row.trigger_config || {};
  form.value = {
    name: row.name,
    trigger_type: row.trigger_type,
    time: cfg.time || "09:00",
    weekday: cfg.weekday ?? 0,
    hours: cfg.hours || 24,
    useTemplate: false,
  };
  formVisible.value = true;
};

const buildTriggerConfig = () => {
  if (form.value.trigger_type === "INTERVAL") {
    return { hours: form.value.hours };
  }
  const cfg = { time: form.value.time || "09:00" };
  if (form.value.trigger_type === "WEEKLY") cfg.weekday = form.value.weekday;
  return cfg;
};

const onSave = async () => {
  if (!form.value.name) {
    ElMessage.warning(t("automationFlow.scheduleNameRequired"));
    return;
  }
  if (!props.flow && !editingId.value && !form.value.project) {
    ElMessage.warning(t("automationFlow.scheduleProjectRequired"));
    return;
  }
  if (!props.flow && !editingId.value && !form.value.template_run) {
    ElMessage.warning(t("automationFlow.scheduleTemplateRequired"));
    return;
  }
  saving.value = true;
  try {
    if (editingId.value) {
      await updateFlowSchedule(editingId.value, {
        name: form.value.name,
        trigger_type: form.value.trigger_type,
        trigger_config: buildTriggerConfig(),
      });
      ElMessage.success(t("automationFlow.scheduleSaved"));
    } else {
      const payload = {
        name: form.value.name,
        trigger_type: form.value.trigger_type,
        trigger_config: buildTriggerConfig(),
      };
      if (props.flow) {
        payload.project = props.flow.project;
        if (form.value.useTemplate) payload.template_run = props.flow.id;
      } else {
        payload.project = form.value.project;
        payload.template_run = form.value.template_run;
      }
      await createFlowSchedule(payload);
      ElMessage.success(t("automationFlow.scheduleCreated"));
    }
    formVisible.value = false;
    fetchList();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  } finally {
    saving.value = false;
  }
};

const withBusy = async (row, fn, successMsg) => {
  row._busy = true;
  try {
    const { data } = await fn(row.id);
    if (successMsg) ElMessage.success(successMsg);
    return data;
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
    return null;
  } finally {
    row._busy = false;
  }
};

const onTrigger = async (row) => {
  const data = await withBusy(
    row,
    triggerFlowScheduleNow,
    t("automationFlow.scheduleTriggered"),
  );
  if (data?.flow_id) {
    emit("triggered", data.flow_id);
    fetchList();
  }
};

const onPause = async (row) => {
  await withBusy(row, pauseFlowSchedule, t("automationFlow.schedulePausedMsg"));
  fetchList();
};

const onResume = async (row) => {
  await withBusy(
    row,
    resumeFlowSchedule,
    t("automationFlow.scheduleResumedMsg"),
  );
  fetchList();
};

const onDelete = async (row) => {
  try {
    await ElMessageBox.confirm(
      t("automationFlow.scheduleDeleteConfirm"),
      t("common.tip"),
      { type: "warning" },
    );
  } catch {
    return;
  }
  try {
    await deleteFlowSchedule(row.id);
    ElMessage.success(t("common.deleteSuccess"));
    fetchList();
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || String(e));
  }
};
</script>

<style scoped>
.schedule-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}
.schedule-hint {
  color: #909399;
  font-size: 12px;
}
.schedule-stats {
  font-size: 12px;
}
.schedule-muted {
  color: #c0c4cc;
}
</style>
