import request from '@/utils/api'

// 仪表盘相关API
export function getDashboardStats() {
  return request({
    url: '/api-testing/dashboard/stats/',
    method: 'get'
  })
}

// 一键执行采集集合并生成 Allure 报告（Phase 2 闭环，异步）
// environmentId 可选：指定执行环境（含 verify_ssl 开关）；不传则后端回退到项目已激活环境
export function executeCollectionAndReport(collectionId, environmentId) {
  return request({
    url: `/api-testing/collections/${collectionId}/execute-and-report/`,
    method: 'post',
    data: environmentId ? { environment_id: environmentId } : {}
  })
}

// 轮询采集集合异步执行结果（返回 TestExecution 详情，含 status / report_url）
export function getTestExecution(id) {
  return request({
    url: `/api-testing/test-executions/${id}/`,
    method: 'get'
  })
}

// 获取定时任务列表
export function getScheduledTasks(params) {
  return request({
    url: '/api-testing/scheduled-tasks/',
    method: 'get',
    params
  })
}

// 创建定时任务
export function createScheduledTask(data) {
  return request({
    url: '/api-testing/scheduled-tasks/',
    method: 'post',
    data
  })
}

// 更新定时任务
export function updateScheduledTask(id, data) {
  return request({
    url: `/api-testing/scheduled-tasks/${id}/`,
    method: 'patch',
    data
  })
}

// 删除定时任务
export function deleteScheduledTask(id) {
  return request({
    url: `/api-testing/scheduled-tasks/${id}/`,
    method: 'delete'
  })
}

// 立即执行定时任务
export function runScheduledTask(id) {
  return request({
    url: `/api-testing/scheduled-tasks/${id}/run_now/`,
    method: 'post'
  })
}

// 获取执行日志
export function getExecutionLogs(taskId, params = {}) {
  return request({
    url: `/api-testing/scheduled-tasks/${taskId}/execution_logs/`,
    method: 'get',
    params
  })
}

// 获取测试套件列表
export function getTestSuites(params) {
  return request({
    url: '/api-testing/test-suites/',
    method: 'get',
    params
  })
}

// 获取API请求列表
export function getApiRequests(params) {
  return request({
    url: '/api-testing/requests/',
    method: 'get',
    params
  })
}

// 获取环境列表
export function getEnvironments(params) {
  return request({
    url: '/api-testing/environments/',
    method: 'get',
    params
  })
}

// 获取项目列表（方案 B：API 项目已并入统一主项目表 /projects/；返回全部项目，前端按类型分组）
export function getApiProjects(params) {
  return request({
    url: '/projects/',
    method: 'get',
    params: { ...params }
  })
}

// 获取集合列表
export function getApiCollections(params) {
  return request({
    url: '/api-testing/collections/',
    method: 'get',
    params
  })
}

// 执行测试套件
export function executeTestSuite(id, data) {
  return request({
    url: `/api-testing/test-suites/${id}/execute/`,
    method: 'post',
    data
  })
}

// 执行API请求
export function executeApiRequest(id, data) {
  return request({
    url: `/api-testing/api-requests/${id}/execute/`,
    method: 'post',
    data
  })
}

// 获取执行结果
export function getExecutionResult(id) {
  return request({
    url: `/api-testing/executions/${id}/`,
    method: 'get'
  })
}

// 获取请求历史
export function getRequestHistory(params) {
  return request({
    url: '/api-testing/histories/',
    method: 'get',
    params
  })
}

// 删除请求历史
export function deleteRequestHistory(id) {
  return request({
    url: `/api-testing/histories/${id}/`,
    method: 'delete'
  })
}

// 批量删除请求历史
export function batchDeleteRequestHistory(ids) {
  return request({
    url: '/api-testing/histories/batch-delete/',
    method: 'post',
    data: { ids }
  })
}

// 获取用户列表
export function getUsers(params) {
  return request({
    url: '/users/',
    method: 'get',
    params
  })
}
// 获取操作日志
export function getOperationLogs(params) {
  return request({
    url: '/api-testing/operation-logs/',
    method: 'get',
    params
  })
}

// 获取通知列表
export function getNotificationLogs(params) {
  return request({
    url: '/api-testing/notification-logs/',
    method: 'get',
    params
  })
}

// 获取通知详情
export function getNotificationLogDetail(id) {
  return request({
    url: `/api-testing/notification-logs/${id}/detail/`,
    method: 'get'
  })
}

// 批量导入预览
export const importPreview = (data) => request.post('/api-testing/requests/import-preview/', data)

// 批量导入确认
export const importBatchConfirm = (data) => request.post('/api-testing/requests/import-batch/', data)

// 性能监控 API
export const getPerformanceOverview = (params) => request.get('/api-testing/performance-stats/overview/', { params })
export const getPerformanceTrend = (params) => request.get('/api-testing/performance-stats/trend/', { params })
export const getPerformanceByEndpoint = (params) => request.get('/api-testing/performance-stats/by-endpoint/', { params })
