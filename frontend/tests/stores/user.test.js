import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import { useUserStore } from '@/stores/user'

// Mock api 模块
vi.mock('@/utils/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

// 导入 mock 后的 api
import api from '@/utils/api'

describe('useUserStore', () => {
  let store

  beforeEach(() => {
    setActivePinia(createPinia())
    store = useUserStore()

    // 手动重置 store 状态
    store.user = null
    store.accessToken = ''
    store.refreshToken = ''
    store.tokenExpiresAt = 0

    // 重置 localStorage
    localStorage.clear()

    // 重置 mock
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('初始状态', () => {
    it('无 token 时 isAuthenticated 应为 false', () => {
      expect(store.accessToken).toBe('')
      expect(store.user).toBeNull()
      expect(store.isAuthenticated).toBe(false)
    })

    it('有 access token 时 isAuthenticated 应为 true（内存持牌即认证）', () => {
      store.accessToken = 'some-token'
      expect(store.isAuthenticated).toBe(true)
    })

    it('有 token 和 user 时 isAuthenticated 应为 true', () => {
      store.accessToken = 'some-token'
      store.user = { id: 1, username: 'admin' }
      expect(store.isAuthenticated).toBe(true)
    })
  })

  describe('isTokenExpired', () => {
    it('tokenExpiresAt 为 0 时应返回 false', () => {
      store.tokenExpiresAt = 0
      expect(store.isTokenExpired).toBe(false)
    })

    it('过期时间在过去时应返回 true', () => {
      store.tokenExpiresAt = Date.now() - 10000
      expect(store.isTokenExpired).toBe(true)
    })

    it('过期时间在未来时应返回 false', () => {
      store.tokenExpiresAt = Date.now() + 100000
      expect(store.isTokenExpired).toBe(false)
    })
  })

  describe('isTokenExpiringSoon', () => {
    it('tokenExpiresAt 为 0 时应返回 false', () => {
      store.tokenExpiresAt = 0
      expect(store.isTokenExpiringSoon).toBe(false)
    })

    it('5 分钟内过期应返回 true', () => {
      store.tokenExpiresAt = Date.now() + 3 * 60 * 1000 // 3 分钟后
      expect(store.isTokenExpiringSoon).toBe(true)
    })

    it('超过 5 分钟后过期应返回 false', () => {
      store.tokenExpiresAt = Date.now() + 10 * 60 * 1000 // 10 分钟后
      expect(store.isTokenExpiringSoon).toBe(false)
    })
  })

  describe('login', () => {
    it('登录成功应保存 token 和用户信息', async () => {
      const mockResponse = {
        data: {
          access: 'access-token',
          refresh: 'refresh-token',
          user: { id: 1, username: 'admin' },
        },
      }
      api.post.mockResolvedValue(mockResponse)

      const result = await store.login({ username: 'admin', password: 'admin123' })

      expect(api.post).toHaveBeenCalledWith('/auth/login/', {
        username: 'admin',
        password: 'admin123',
      })
      expect(store.accessToken).toBe('access-token')
      expect(store.refreshToken).toBe('refresh-token')
      expect(store.user).toEqual({ id: 1, username: 'admin' })
      expect(store.isAuthenticated).toBe(true)
      expect(result.access).toBe('access-token')
    })

    it('登录成功应持久化登录标志与用户信息（令牌不落 localStorage）', async () => {
      api.post.mockResolvedValue({
        data: {
          access: 'access-token',
          refresh: 'refresh-token',
          user: { id: 1, username: 'admin' },
        },
      })

      await store.login({ username: 'admin', password: 'admin123' })

      expect(localStorage.getItem('logged_in')).toBe('true')
      expect(JSON.parse(localStorage.getItem('user'))).toEqual({ id: 1, username: 'admin' })
      // 令牌仅存内存 + httpOnly Cookie，不落 localStorage（XSS 防护）
      expect(localStorage.getItem('access_token')).toBeNull()
      expect(localStorage.getItem('refresh_token')).toBeNull()
    })

    it('登录失败应抛出错误', async () => {
      api.post.mockRejectedValue(new Error('Login failed'))

      await expect(store.login({ username: 'admin', password: 'wrong' })).rejects.toThrow(
        'Login failed'
      )
      expect(store.accessToken).toBe('')
    })
  })

  describe('fetchProfile', () => {
    it('应调用 /users/me/ 端点获取用户信息', async () => {
      api.get.mockResolvedValue({
        data: { id: 1, username: 'admin', email: 'admin@test.com' },
      })

      const result = await store.fetchProfile()

      expect(api.get).toHaveBeenCalledWith('/users/me/')
      expect(store.user).toEqual({ id: 1, username: 'admin', email: 'admin@test.com' })
      expect(result.username).toBe('admin')
    })

    it('401 错误应触发 logout', async () => {
      store.accessToken = 'some-token'
      store.refreshToken = 'some-refresh'
      api.get.mockRejectedValue({
        response: { status: 401 },
      })
      // mock window.location.href 赋值
      delete window.location
      window.location = { href: '' }

      await expect(store.fetchProfile()).rejects.toEqual({ response: { status: 401 } })
    })
  })

  describe('logout 防重入', () => {
    it('并发调用 logout 应只执行一次', async () => {
      store.refreshToken = 'refresh-token'
      api.post.mockResolvedValue({ data: {} })

      // mock window.location
      delete window.location
      window.location = { href: '' }

      // 同时调用两次 logout
      await Promise.all([store.logout(), store.logout()])

      // logout API 应只被调用一次
      expect(api.post).toHaveBeenCalledTimes(1)
    })
  })

  describe('token 刷新', () => {
    it('refreshAccessToken 成功应更新 access token', async () => {
      store.refreshToken = 'old-refresh'
      api.post.mockResolvedValue({
        data: {
          access: 'new-access',
          refresh: 'new-refresh',
        },
      })

      const result = await store.refreshAccessToken()

      // 安全改造后刷新依赖 httpOnly Cookie，请求不再携带请求体（后端 CookieTokenRefreshView 回退兼容 body）
      expect(api.post).toHaveBeenCalledWith('/auth/token/refresh/')
      expect(store.accessToken).toBe('new-access')
      expect(store.refreshToken).toBe('new-refresh')
      expect(result).toBe('new-access')
    })

    it('refreshAccessToken 失败应触发 logout', async () => {
      store.refreshToken = 'old-refresh'
      store.accessToken = 'old-access'
      api.post.mockRejectedValue(new Error('Refresh failed'))

      delete window.location
      window.location = { href: '' }

      await expect(store.refreshAccessToken()).rejects.toThrow()
      expect(store.accessToken).toBe('')
    })
  })
})
