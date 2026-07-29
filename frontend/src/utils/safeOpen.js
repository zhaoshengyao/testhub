/**
 * 安全打开外部/后端返回的 URL（review P3-14）。
 * 仅允许 http(s):// 绝对地址与站内相对路径，拦截 javascript: / data: 等危险 scheme。
 */
import { ElMessage } from 'element-plus'

export function isSafeUrl(url) {
  if (!url || typeof url !== 'string') return false
  const trimmed = url.trim()
  // 相对路径（站内）
  if (trimmed.startsWith('/') && !trimmed.startsWith('//')) return true
  return /^https?:\/\//i.test(trimmed)
}

export function safeOpenUrl(url, target = '_blank', features = 'noopener') {
  if (!isSafeUrl(url)) {
    ElMessage.error('链接地址不合法，已阻止打开')
    return null
  }
  return window.open(url, target, features)
}

export default safeOpenUrl
