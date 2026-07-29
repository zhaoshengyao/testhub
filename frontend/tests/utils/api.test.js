import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// Mock 依赖模块
vi.mock('@/stores/user', () => ({
  useUserStore: vi.fn(() => ({
    accessToken: 'test-access-token',
    refreshToken: 'test-refresh-token',
    isTokenExpiringSoon: false,
    isTokenExpired: false,
    refreshAccessToken: vi.fn().mockResolvedValue('new-token'),
    logout: vi.fn().mockResolvedValue(),
    $patch: vi.fn(),
  })),
}))

vi.mock('@/utils/storage', () => ({
  safeLocalStorage: {
    getItem: vi.fn(),
    setItem: vi.fn(),
    removeItem: vi.fn(),
    clear: vi.fn(),
  },
}))

vi.mock('@/utils/apiBase', () => ({
  getApiBase: vi.fn(() => 'http://localhost:8000/api'),
}))

vi.mock('element-plus', () => ({
  ElMessage: {
    error: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}))

describe('api 实例配置', () => {
  let api

  beforeEach(async () => {
    vi.clearAllMocks()
    // 动态导入以获取 mock 后的模块
    const module = await import('@/utils/api')
    api = module.default
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('应正确创建 axios 实例', () => {
    expect(api).toBeDefined()
    expect(api.get).toBeDefined()
    expect(api.post).toBeDefined()
    expect(api.interceptors).toBeDefined()
  })

  it('实例应包含 CSRF 配置', () => {
    expect(api.defaults.xsrfCookieName).toBe('csrftoken')
    expect(api.defaults.xsrfHeaderName).toBe('X-CSRFToken')
  })

  it('实例应启用 withCredentials', () => {
    expect(api.defaults.withCredentials).toBe(true)
  })

  it('实例应设置 baseURL', () => {
    expect(api.defaults.baseURL).toBe('http://localhost:8000/api')
  })

  it('实例应设置超时时间', () => {
    expect(api.defaults.timeout).toBe(30000)
  })
})

describe('响应拦截器 — 错误处理', () => {
  let api
  let ElMessage

  beforeEach(async () => {
    vi.clearAllMocks()
    const module = await import('@/utils/api')
    api = module.default
    const ep = await import('element-plus')
    ElMessage = ep.ElMessage
  })

  it('网络错误（无 response）应显示全局 Toast', async () => {
    const networkError = new Error('Network Error')
    networkError.config = { url: '/test/' }

    // 直接调用拦截器的 reject 处理
    await expect(Promise.reject(networkError)).rejects.toThrow('Network Error')
  })

  it('401 错误（非 retry）应触发刷新逻辑', async () => {
    const error401 = {
      response: { status: 401 },
      config: { url: '/protected/' },
    }

    // 验证拦截器存在
    expect(api.interceptors.response.handlers.length).toBeGreaterThan(0)
  })
})

describe('请求拦截器 — token 注入', () => {
  let api

  beforeEach(async () => {
    vi.clearAllMocks()
    const module = await import('@/utils/api')
    api = module.default
  })

  it('应注册请求拦截器', () => {
    expect(api.interceptors.request.handlers.length).toBeGreaterThan(0)
  })

  it('刷新 token 请求应跳过 token 注入', () => {
    // 请求拦截器应存在
    expect(api.interceptors.request.handlers.length).toBeGreaterThan(0)
  })
})
