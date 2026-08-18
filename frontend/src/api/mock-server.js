import request from '@/utils/api'

// ============================================================
// Mock项目管理
// ============================================================

// 方案 B：Mock 项目已统一到主项目表 /projects/；返回全部项目，前端按类型分组；
// toggle/regenerate/clear_logs/stats 等 Mock 专属动作仍走 /mock-server/projects/。
export function getMockProjects(params) {
  return request({ url: '/projects/', method: 'get', params: { ...(params || {}) } })
}

export function createMockProject(data) {
  return request({ url: '/projects/', method: 'post', data: { ...(data || {}), category: 'mock' } })
}

export function updateMockProject(id, data) {
  return request({ url: `/projects/${id}/`, method: 'patch', data })
}

export function deleteMockProject(id) {
  return request({ url: `/projects/${id}/`, method: 'delete' })
}

export function regenerateProjectKey(id) {
  return request({ url: `/mock-server/projects/${id}/regenerate_key/`, method: 'post' })
}

export function toggleProjectStatus(id) {
  return request({ url: `/mock-server/projects/${id}/toggle_status/`, method: 'post' })
}

export function clearProjectLogs(id) {
  return request({ url: `/mock-server/projects/${id}/clear_logs/`, method: 'delete' })
}

export function getProjectStats(id) {
  return request({ url: `/mock-server/projects/${id}/stats/`, method: 'get' })
}

// ============================================================
// Mock路由管理
// ============================================================

export function getMockRoutes(params) {
  return request({ url: '/mock-server/routes/', method: 'get', params })
}

export function createMockRoute(data) {
  return request({ url: '/mock-server/routes/', method: 'post', data })
}

export function updateMockRoute(id, data) {
  return request({ url: `/mock-server/routes/${id}/`, method: 'patch', data })
}

export function deleteMockRoute(id) {
  return request({ url: `/mock-server/routes/${id}/`, method: 'delete' })
}

export function toggleRouteActive(id) {
  return request({ url: `/mock-server/routes/${id}/toggle_active/`, method: 'post' })
}

export function testRouteMatch(id, data) {
  return request({ url: `/mock-server/routes/${id}/test_match/`, method: 'post', data })
}

export function getRoutesByProject(projectId) {
  return request({ url: '/mock-server/routes/by_project/', method: 'get', params: { project_id: projectId } })
}

// ============================================================
// Mock日志查看
// ============================================================

export function getMockLogs(params) {
  return request({ url: '/mock-server/logs/', method: 'get', params })
}

export function getMockLogDetail(id) {
  return request({ url: `/mock-server/logs/${id}/`, method: 'get' })
}

// ============================================================
// 全局统计
// ============================================================

export function getMockStats() {
  return request({ url: '/mock-server/stats/', method: 'get' })
}
