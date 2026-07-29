/**
 * AI 测试流水线模块 API
 */
import request from '@/utils/api'

// ==================== 流水线运行 ====================

export function getPipelineRuns(params) {
  return request({ url: '/pipeline/runs/', method: 'get', params })
}

export function getPipelineRunDetail(id) {
  return request({ url: `/pipeline/runs/${id}/`, method: 'get' })
}

export function createPipelineRun(data) {
  return request({ url: '/pipeline/runs/', method: 'post', data })
}

export function deletePipelineRun(id) {
  return request({ url: `/pipeline/runs/${id}/`, method: 'delete' })
}

// 探测站点常见路径下的 Swagger/OpenAPI 规范文档（导入入口「自动探测」）
export function discoverSwagger(baseUrl) {
  return request({ url: '/api-testing/projects/discover-swagger/', method: 'post', data: { base_url: baseUrl } })
}
