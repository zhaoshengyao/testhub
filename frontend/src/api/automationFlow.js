/**
 * 自动化编排模块 API（方案 v3 B1+B2）
 */
import request from "@/utils/api";

// 运行中状态（列表轮询/详情轮询共用）
export const ACTIVE_STATUSES = [
  "created",
  "queued",
  "allocating",
  "generating_ui",
  "generating_api",
  "executing",
  "reporting_initial",
  "reporting_final",
];

export const isActiveStatus = (status) => ACTIVE_STATUSES.includes(status);

export function getFlows(params) {
  return request({ url: "/automation-flow/flows/", method: "get", params });
}

export function getFlowDetail(id) {
  return request({ url: `/automation-flow/flows/${id}/`, method: "get" });
}

export function createFlow(data) {
  return request({ url: "/automation-flow/flows/", method: "post", data });
}

export function cancelFlow(id) {
  return request({
    url: `/automation-flow/flows/${id}/cancel/`,
    method: "post",
  });
}

export function retryFlow(id) {
  return request({
    url: `/automation-flow/flows/${id}/retry/`,
    method: "post",
  });
}

export function deleteFlow(id) {
  return request({ url: `/automation-flow/flows/${id}/`, method: "delete" });
}

export function getFlowReports(id) {
  return request({
    url: `/automation-flow/flows/${id}/reports/`,
    method: "get",
  });
}

export function confirmFlowDefects(id, defectIds, comment = "") {
  return request({
    // DRF @action 路由为方法名原样（下划线），不能用横线
    url: `/automation-flow/flows/${id}/confirm_defects/`,
    method: "post",
    data: { defect_ids: defectIds, comment },
  });
}

// B4：待确认缺陷清单
export function getFlowDefects(id) {
  return request({
    url: `/automation-flow/flows/${id}/defects/`,
    method: "get",
  });
}

export function generateFinalReport(id) {
  return request({
    url: `/automation-flow/flows/${id}/generate_final_report/`,
    method: "post",
  });
}

// 人工绑定：待绑定步骤 + 元素候选
export function getBindingItems(id) {
  return request({
    url: `/automation-flow/flows/${id}/binding_items/`,
    method: "get",
  });
}

// 人工绑定：批量绑定元素到 UI 步骤
export function bindSteps(id, bindings) {
  return request({
    url: `/automation-flow/flows/${id}/bind_steps/`,
    method: "post",
    data: { bindings },
  });
}

// 自愈审计：AI 自动登记/复用元素的记录清单
export function getSelfHealAudits(id) {
  return request({
    url: `/automation-flow/flows/${id}/self_heal_audits/`,
    method: "get",
  });
}

// 自愈审计：回滚一条自愈回写
export function revertSelfHeal(id, auditId) {
  return request({
    url: `/automation-flow/flows/${id}/revert_self_heal/`,
    method: "post",
    data: { audit_id: auditId },
  });
}

// 状态 → 展示类型（Element tag type）
export const statusTagType = (status) => {
  if (status === "completed") return "success";
  if (status === "failed") return "danger";
  if (status === "cancelled") return "info";
  if (status === "awaiting_confirmation") return "warning";
  return "primary";
};
