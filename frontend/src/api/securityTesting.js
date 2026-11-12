// 安全扫描 API（/api/security-testing/）
import api from '@/utils/api'

const PREFIX = '/security-testing/'

export const secApi = {
  // 扫描任务
  listScanTasks: (params) => api.get(PREFIX + 'scan-tasks/', { params }),
  getScanTask: (id) => api.get(PREFIX + `scan-tasks/${id}/`),
  createScanTask: (data) => api.post(PREFIX + 'scan-tasks/', data),
  updateScanTask: (id, data) => api.patch(PREFIX + `scan-tasks/${id}/`, data),
  deleteScanTask: (id) => api.delete(PREFIX + `scan-tasks/${id}/`),
  executeScanTask: (id, data) => api.post(PREFIX + `scan-tasks/${id}/execute/`, data),

  // 执行记录
  listScanRuns: (params) => api.get(PREFIX + 'scan-runs/', { params }),
  getScanRun: (id) => api.get(PREFIX + `scan-runs/${id}/`),
  cancelScanRun: (id) => api.post(PREFIX + `scan-runs/${id}/cancel/`),

  // 漏洞
  listFindings: (params) => api.get(PREFIX + 'findings/', { params }),
  getFinding: (id) => api.get(PREFIX + `findings/${id}/`),
  patchFinding: (id, data) => api.patch(PREFIX + `findings/${id}/`, data),
  ignoreFinding: (id, data) => api.post(PREFIX + `findings/${id}/ignore/`, data),
  findingStatistics: (params) => api.get(PREFIX + 'findings/statistics/', { params }),

  // 白名单
  listIgnores: (params) => api.get(PREFIX + 'finding-ignores/', { params }),
  deleteIgnore: (id) => api.delete(PREFIX + `finding-ignores/${id}/`),

  // 工具健康
  toolHealth: (probe = true) => api.get(PREFIX + 'tools/', { params: { probe } }),

  // 接口安全规则库
  listApiSecurityRules: (params) => api.get(PREFIX + 'api-security-rules/', { params }),
  getApiSecurityRule: (id) => api.get(PREFIX + `api-security-rules/${id}/`),
  createApiSecurityRule: (data) => api.post(PREFIX + 'api-security-rules/', data),
  updateApiSecurityRule: (id, data) => api.patch(PREFIX + `api-security-rules/${id}/`, data),
  deleteApiSecurityRule: (id) => api.delete(PREFIX + `api-security-rules/${id}/`),

  // --- 接口安全测试的目标来源（借用其它模块的只读列表） ---

  // 待测接口：api_testing 的接口集合，按项目过滤
  // ⚠️ 全局分页默认 20 条，不传 page_size 会静默截断 → 显式传大页
  listApiRequests: (params) => api.get('/api-testing/requests/', { params }),

  // 目标环境：统一用 projects.ProjectEnvironment（不是 api_testing.Environment）
  // 该端点无 update/delete，但含 is_production 字段，用于生产环境硬拦截提示
  listProjectEnvironments: (projectId) => api.get(`/projects/${projectId}/environments/`)
}

export default secApi