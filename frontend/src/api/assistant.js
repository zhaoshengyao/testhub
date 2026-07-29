/**
 * AI 助手 API 模块
 */
import api from '@/utils/api'
import { useUserStore } from '@/stores/user'

// ==================== 会话管理 ====================

/** 获取会话列表 */
export const getSessions = () => api.get('/assistant/sessions/')

/** 创建新会话 */
export const createSession = (data) => api.post('/assistant/sessions/', data)

/** 获取会话详情 */
export const getSessionDetail = (id) => api.get(`/assistant/sessions/${id}/`)

/** 更新会话 */
export const updateSession = (id, data) => api.patch(`/assistant/sessions/${id}/`, data)

/** 删除会话 */
export const deleteSession = (id) => api.delete(`/assistant/sessions/${id}/`)

/** 获取会话消息列表 */
export const getSessionMessages = (id) => api.get(`/assistant/sessions/${id}/messages/`)

// ==================== 聊天功能 ====================

/** 发送消息（阻塞模式） */
export const sendMessage = (data) => api.post('/assistant/chat/send_message/', data, { timeout: 60000 })

/** 发送消息（流式模式） - 返回原始 fetch Response 以便读取流 */
export const sendMessageStream = async (data) => {
  const userStore = useUserStore()
  const token = userStore.accessToken
  const baseURL = (api.defaults.baseURL || '').replace(/\/$/, '')
  const response = await fetch(`${baseURL}/assistant/chat/send_message_stream/`, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(data),
  })
  return response
}

// ==================== AI Provider 配置 ====================

/** 获取 Provider 配置列表 */
export const getProviderConfigs = () => api.get('/assistant/config/providers/')

/** 获取当前激活的配置 */
export const getActiveProviderConfig = () => api.get('/assistant/config/providers/active/')

/** 创建 Provider 配置 */
export const createProviderConfig = (data) => api.post('/assistant/config/providers/', data)

/** 更新 Provider 配置 */
export const updateProviderConfig = (id, data) => api.patch(`/assistant/config/providers/${id}/`, data)

/** 删除 Provider 配置 */
export const deleteProviderConfig = (id) => api.delete(`/assistant/config/providers/${id}/`)

/** 激活指定配置 */
export const activateProviderConfig = (id) => api.post('/assistant/config/providers/activate/', { id })

/** 测试 Provider 连接 */
export const testProviderConnection = (data) => api.post('/assistant/config/providers/test_connection/', data)

/** 获取支持的 Provider 列表 */
export const getSupportedProviders = () => api.get('/assistant/config/providers/supported_providers/')

/** 获取 Provider 状态 */
export const getProviderStatus = () => api.get('/assistant/config/providers/provider_status/')
