/**
 * AI 测试流水线模块 API
 */
import request from '@/utils/api'

// 单一活跃状态来源：列表轮询、详情轮询、健康轮询、步骤条共用。
// 后端 services.py 实际写入的状态；api_scanning / api_importing 已弃用，仅保留兼容旧记录。
export const ACTIVE_STATUSES = [
  'created', 'queued', 'analyzing', 'writing_cases', 'browser_exploring',
  'generating_ui_cases', 'api_analyzing', 'reviewing',
  'api_scanning', 'api_importing',
]

export const isActiveStatus = (status) => ACTIVE_STATUSES.includes(status)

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

// 强制终止运行中的流水线（worker 在下一阶段边界停止）
export function cancelPipelineRun(id) {
  return request({ url: `/pipeline/runs/${id}/cancel/`, method: 'post' })
}

// 探测 Celery Worker 与 Redis Broker 健康状态
export function getPipelineHealth() {
  return request({ url: '/pipeline/runs/health/', method: 'get' })
}

// 探测站点常见路径下的 Swagger/OpenAPI 规范文档（导入入口「自动探测」）
export function discoverSwagger(baseUrl) {
  return request({ url: '/requests/discover-swagger/', method: 'post', data: { base_url: baseUrl } })
}
