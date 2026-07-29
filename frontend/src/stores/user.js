import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import api from '@/utils/api'
import { safeLocalStorage } from '@/utils/storage'

export const useUserStore = defineStore('user', () => {
  const user = ref(null)
  // 令牌仅存于内存，持久化交由后端写入的 httpOnly Cookie 承担（避免明文落 localStorage 被 XSS 窃取）
  const accessToken = ref('')
  const refreshToken = ref('')
  const tokenExpiresAt = ref(0)
  // 非敏感登录标志：用于页面刷新后判断是否仍持有会话（令牌本身不落 localStorage）
  const loggedIn = ref(safeLocalStorage.getItem('logged_in') === 'true')

  // token刷新定时器
  let refreshTimer = null

  // 已登录 = 内存中持有 access token，或（持有登录标志且已加载用户）
  const isAuthenticated = computed(() => !!accessToken.value || (loggedIn.value && !!user.value))

  // 检查token是否即将过期（5分钟内）
  const isTokenExpiringSoon = computed(() => {
    if (!tokenExpiresAt.value) return false
    const now = Date.now()
    const timeLeft = tokenExpiresAt.value - now
    return timeLeft < 5 * 60 * 1000 // 5分钟
  })

  // 检查token是否已过期
  const isTokenExpired = computed(() => {
    if (!tokenExpiresAt.value) return false
    return Date.now() > tokenExpiresAt.value
  })

  // 启动自动刷新token定时器
  const startAutoRefresh = () => {
    // 清除现有定时器
    if (refreshTimer) {
      clearInterval(refreshTimer)
    }

    // 每2分钟检查一次token是否需要刷新
    refreshTimer = setInterval(async () => {
      if (refreshToken.value && isTokenExpiringSoon.value && accessToken.value) {
        console.log('自动刷新token...')
        try {
          await refreshAccessToken()
          console.log('自动刷新token成功')
        } catch (error) {
          console.error('自动刷新token失败:', error)
          // 刷新失败会自动logout，不需要额外处理
        }
      }
    }, 2 * 60 * 1000) // 2分钟检查一次
  }

  // 停止自动刷新定时器
  const stopAutoRefresh = () => {
    if (refreshTimer) {
      clearInterval(refreshTimer)
      refreshTimer = null
    }
  }

  const login = async (credentials) => {
    try {
      const response = await api.post('/auth/login/', credentials)

      // 保存双token
      accessToken.value = response.data.access
      refreshToken.value = response.data.refresh
      user.value = response.data.user

      // 计算过期时间（当前时间 + 30分钟）
      const expiresAt = Date.now() + 30 * 60 * 1000
      tokenExpiresAt.value = expiresAt

      // 持久化非敏感登录标志与用户展示信息；令牌本身不写 localStorage（存于内存 + httpOnly Cookie）
      safeLocalStorage.setItem('logged_in', 'true')
      safeLocalStorage.setItem('user', JSON.stringify(user.value))

      // 启动自动刷新
      startAutoRefresh()

      return response.data
    } catch (error) {
      throw error
    }
  }

  const register = async (userData) => {
    try {
      // 临时使用测试接口
      const response = await api.post('/auth/test-register/', userData)

      // 注册成功后不自动登录，不保存token和用户信息
      // 让用户手动登录
      return response.data
    } catch (error) {
      throw error
    }
  }

  // 添加一个标记防止logout过程中的循环调用
  let isLoggingOut = false

  const logout = async () => {
    // 防止重复调用logout
    if (isLoggingOut) {
      return
    }
    isLoggingOut = true

    // 停止自动刷新定时器
    stopAutoRefresh()

    try {
      // 只有当access token未过期时，才尝试调用logout API将refresh token加入黑名单
      // 如果token已过期，直接清除本地状态即可，避免401死循环
      if (refreshToken.value && !isTokenExpired.value) {
        try {
          await api.post('/auth/logout/', { refresh: refreshToken.value })
        } catch (apiError) {
          // logout API调用失败不影响本地清除操作
          console.error('Logout API调用失败:', apiError)
        }
      }
    } finally {
      // 清除所有认证信息
      accessToken.value = ''
      refreshToken.value = ''
      user.value = null
      tokenExpiresAt.value = 0

      safeLocalStorage.removeItem('logged_in')
      safeLocalStorage.removeItem('user')

      // 重置标记
      isLoggingOut = false

      window.location.href = '/login'
    }
  }

  // 刷新access token
  const refreshAccessToken = async () => {
    try {
      // 完全依赖后端写入的 httpOnly refresh_token Cookie（axios withCredentials 自动携带），
      // 不再在请求体附带内存 refreshToken —— 避免「混合模型」在页面刷新后内存清空而失效
      // （review P2-7）。后端 CookieTokenRefreshView 优先读 Cookie，回退请求体以兼容 API 客户端。
      const response = await api.post('/auth/token/refresh/')

      // 更新access token和过期时间
      accessToken.value = response.data.access
      const expiresAt = Date.now() + 30 * 60 * 1000
      tokenExpiresAt.value = expiresAt

      // 如果返回了新的refresh token（启用了ROTATE_REFRESH_TOKENS）
      if (response.data.refresh) {
        refreshToken.value = response.data.refresh
      }
      // 令牌仅存于内存与 httpOnly Cookie，不写 localStorage（降低 XSS 窃取风险）

      return response.data.access
    } catch (error) {
      // 刷新失败，清除所有认证信息
      console.error('Token refresh failed:', error)
      await logout()
      throw error
    }
  }

  const fetchUser = async () => {
    try {
      const response = await api.get('/users/me/')
      user.value = response.data
      safeLocalStorage.setItem('user', JSON.stringify(user.value))
    } catch (error) {
      await logout()
      throw error
    }
  }

  const fetchProfile = async () => {
    try {
      const response = await api.get('/users/me/')
      user.value = response.data
      safeLocalStorage.setItem('user', JSON.stringify(user.value))
      return response.data
    } catch (error) {
      if (error.response?.status === 401) {
        await logout()
      }
      throw error
    }
  }

  const initAuth = async () => {
    console.log('initAuth 开始:', {
      hasAccessToken: !!accessToken.value,
      hasRefreshToken: !!refreshToken.value,
      hasUser: !!user.value,
      isExpired: isTokenExpired.value
    })

    // 从localStorage恢复用户信息
    if (!user.value) {
      const savedUser = safeLocalStorage.getItem('user')
      if (savedUser) {
        try {
          user.value = JSON.parse(savedUser)
        } catch (e) {
          console.error('解析用户信息失败:', e)
        }
      }
    }

    if (loggedIn.value) {
      // 检查token是否过期
      if (isTokenExpired.value && refreshToken.value) {
        console.log('Token已过期，尝试刷新...')
        try {
          await refreshAccessToken()
          console.log('Token刷新成功')
        } catch (error) {
          console.error('Token刷新失败:', error)
          return
        }
      }

      // 获取用户信息
      if (!user.value) {
        try {
          console.log('获取用户信息...')
          await fetchProfile()
          console.log('用户信息获取成功:', user.value?.username)
        } catch (error) {
          console.error('获取用户信息失败:', error)
          await logout()
        }
      } else {
        console.log('用户信息已存在，跳过获取')
      }

      // 启动自动刷新定时器
      startAutoRefresh()
    } else {
      console.log('未登录，跳过认证初始化')
    }
  }

  return {
    user,
    accessToken,
    refreshToken,
    tokenExpiresAt,
    loggedIn,
    isAuthenticated,
    isTokenExpiringSoon,
    isTokenExpired,
    login,
    register,
    logout,
    refreshAccessToken,
    fetchProfile,
    initAuth,
    startAutoRefresh,
    stopAutoRefresh
  }
})
