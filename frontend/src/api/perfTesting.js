import request from '@/utils/api'

// ---------------------------------------------------------------------------
// 压测场景
// ---------------------------------------------------------------------------
export function getScenarios(params) {
  return request({ url: '/perf-testing/scenarios/', method: 'get', params })
}

export function getScenario(id) {
  return request({ url: `/perf-testing/scenarios/${id}/`, method: 'get' })
}

export function createScenario(data) {
  return request({ url: '/perf-testing/scenarios/', method: 'post', data })
}

export function updateScenario(id, data) {
  return request({ url: `/perf-testing/scenarios/${id}/`, method: 'patch', data })
}

export function deleteScenario(id) {
  return request({ url: `/perf-testing/scenarios/${id}/`, method: 'delete' })
}

// 发起压测执行（异步，longrun 队列）
export function executeScenario(id, data) {
  return request({ url: `/perf-testing/scenarios/${id}/execute/`, method: 'post', data })
}

// 保存前的任务预览：把 [{request_id, weight}] 交给服务端解析成"将压测的请求"。
// 由服务端判断接口是否用了暂不支持的能力 —— 前端不重复实现该判断。
export function previewScenarioTasks(data) {
  return request({ url: '/perf-testing/scenarios/preview_tasks/', method: 'post', data })
}

// 可压测的接口来源：当前项目的接口列表（「接口测试 → 接口管理」下的接口）
// ⚠️ 全局分页默认 20 条，不传 page_size 会被静默截断 → 显式传大页（≤1000）
export function getProjectApiRequests(projectId, params = {}) {
  return request({
    url: '/api-testing/requests/',
    method: 'get',
    params: { project: projectId, page_size: 500, ...params }
  })
}

// ---------------------------------------------------------------------------
// 压测执行记录
// ---------------------------------------------------------------------------
export function getRuns(params) {
  return request({ url: '/perf-testing/runs/', method: 'get', params })
}

export function getRun(id) {
  return request({ url: `/perf-testing/runs/${id}/`, method: 'get' })
}

export function cancelRun(id) {
  return request({ url: `/perf-testing/runs/${id}/cancel/`, method: 'post' })
}

// ---------------------------------------------------------------------------
// 实时采样点（执行详情曲线数据源）
// ---------------------------------------------------------------------------
export function getSamples(params) {
  return request({ url: '/perf-testing/samples/', method: 'get', params })
}

// ---------------------------------------------------------------------------
// 项目环境（复用 projects.ProjectEnvironment，非 api_testing.Environment）
// ---------------------------------------------------------------------------
export function getProjectEnvironments(projectId, params = {}) {
  return request({ url: `/projects/${projectId}/environments/`, method: 'get', params })
}

// ---------------------------------------------------------------------------
// 定时任务（P4-a）
//
// ⚠️ 调度入口不是 Celery Beat（本项目没有 beat）—— 真调度器是
// `manage.py run_all_scheduled_tasks` 的 60s 主循环（由 start_dev.bat 拉起）。
// 这里的接口只负责**建表数据**，触发与执行分别由主循环和 longrun 队列完成。
// ---------------------------------------------------------------------------
export function getScheduledTasks(params) {
  return request({ url: '/perf-testing/scheduled-tasks/', method: 'get', params })
}

export function createScheduledTask(data) {
  return request({ url: '/perf-testing/scheduled-tasks/', method: 'post', data })
}

export function updateScheduledTask(id, data) {
  return request({ url: `/perf-testing/scheduled-tasks/${id}/`, method: 'patch', data })
}

export function deleteScheduledTask(id) {
  return request({ url: `/perf-testing/scheduled-tasks/${id}/`, method: 'delete' })
}

// 启用 / 暂停：服务端会同步维护 next_run_time（暂停置空、启用重算）
export function activateScheduledTask(id) {
  return request({ url: `/perf-testing/scheduled-tasks/${id}/activate/`, method: 'post' })
}

export function pauseScheduledTask(id) {
  return request({ url: `/perf-testing/scheduled-tasks/${id}/pause/`, method: 'post' })
}

// 立即执行一次（走任务自己的计数口径，不绕到场景的 execute 端点）
export function runScheduledTaskNow(id) {
  return request({ url: `/perf-testing/scheduled-tasks/${id}/run_now/`, method: 'post' })
}

// ---------------------------------------------------------------------------
// 基线对比与趋势（P4-b）
//
// 对比是**纯计算**（服务端读两份 stats_summary 现算），不落库、无独立结果表；
// 趋势只取该场景**成功**的执行，服务端保证升序返回（可直接喂 ECharts）。
// ---------------------------------------------------------------------------
export function getBaselines(params) {
  return request({ url: '/perf-testing/baselines/', method: 'get', params })
}

export function createBaseline(data) {
  return request({ url: '/perf-testing/baselines/', method: 'post', data })
}

export function updateBaseline(id, data) {
  return request({ url: `/perf-testing/baselines/${id}/`, method: 'patch', data })
}

export function deleteBaseline(id) {
  return request({ url: `/perf-testing/baselines/${id}/`, method: 'delete' })
}

// 与一次执行对比：body { run_id }
export function compareBaseline(id, runId) {
  return request({
    url: `/perf-testing/baselines/${id}/compare/`,
    method: 'post',
    data: { run_id: runId }
  })
}

// 该场景最近 N 次成功执行的指标序列（服务端升序返回）
export function getScenarioTrend(scenarioId, limit = 20) {
  return request({
    url: `/perf-testing/scenarios/${scenarioId}/trend/`,
    method: 'get',
    params: { limit }
  })
}
