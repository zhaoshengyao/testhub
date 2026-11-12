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

// 编辑流水线配置（仅终态可编辑：failed / created / completed）
export function updatePipelineRun(id, data) {
  return request({ url: `/pipeline/runs/${id}/`, method: 'put', data })
}

export function deletePipelineRun(id) {
  return request({ url: `/pipeline/runs/${id}/`, method: 'delete' })
}

// 重新运行（重跑）失败 / 卡住的流水线
export function retryPipelineRun(id) {
  return request({ url: `/pipeline/runs/${id}/retry/`, method: 'post' })
}

// 探测 Celery Worker 与 Redis Broker 健康状态
export function getPipelineHealth() {
  return request({ url: '/pipeline/runs/health/', method: 'get' })
}

// 探测站点常见路径下的 Swagger/OpenAPI 规范文档（导入入口「自动探测」）
export function discoverSwagger(baseUrl) {
  return request({ url: '/requests/discover-swagger/', method: 'post', data: { base_url: baseUrl } })
}
