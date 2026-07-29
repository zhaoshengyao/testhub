/**
 * 安全的 localStorage 封装
 *
 * 在以下场景 localStorage 可能抛出异常：
 * - Safari 隐私模式
 * - 配额已满（~5MB）
 * - 用户禁用 Cookie/Storage
 */
const isStorageAvailable = (() => {
  try {
    const testKey = '__test__'
    localStorage.setItem(testKey, '1')
    localStorage.removeItem(testKey)
    return true
  } catch {
    return false
  }
})()

export const safeLocalStorage = {
  getItem(key) {
    if (!isStorageAvailable) return null
    try {
      return localStorage.getItem(key)
    } catch (e) {
      console.warn(`[safeLocalStorage] getItem failed for key "${key}":`, e)
      return null
    }
  },

  setItem(key, value) {
    if (!isStorageAvailable) return
    try {
      localStorage.setItem(key, value)
    } catch (e) {
      if (e.name === 'QuotaExceededError' || e.code === 22) {
        console.warn(`[safeLocalStorage] Quota exceeded when setting "${key}", clearing old data`)
        // 尝试清理非关键数据腾出空间
        const keys = Object.keys(localStorage)
        // 只清理非认证相关的 key
        for (const k of keys) {
          if (!['access_token', 'refresh_token', 'token_expires_at', 'user', 'app-lang'].includes(k)) {
            localStorage.removeItem(k)
            break
          }
        }
        try {
          localStorage.setItem(key, value)
        } catch (retryErr) {
          console.error(`[safeLocalStorage] setItem failed after cleanup:`, retryErr)
        }
      } else {
        console.error(`[safeLocalStorage] setItem failed for key "${key}":`, e)
      }
    }
  },

  removeItem(key) {
    if (!isStorageAvailable) return
    try {
      localStorage.removeItem(key)
    } catch (e) {
      console.warn(`[safeLocalStorage] removeItem failed for key "${key}":`, e)
    }
  },

  clear() {
    if (!isStorageAvailable) return
    try {
      localStorage.clear()
    } catch (e) {
      console.error('[safeLocalStorage] clear failed:', e)
    }
  },
}

export default safeLocalStorage
