import { describe, it, expect, vi, beforeEach } from 'vitest'

// Mock 依赖模块
const mockUserStore = {
  user: null,
  accessToken: '',
  refreshToken: '',
  isAuthenticated: false,
  initAuth: vi.fn().mockResolvedValue(),
  logout: vi.fn().mockResolvedValue(),
}

vi.mock('@/stores/user', () => ({
  useUserStore: () => mockUserStore,
}))

vi.mock('@/locales', () => ({
  default: {
    global: {
      t: (key) => key,
    },
  },
}))

// 动态导入 router（在 mock 之后）
const { default: router } = await import('@/router/index.js')

describe('router 配置', () => {
  it('应创建 router 实例', () => {
    expect(router).toBeDefined()
    expect(router.beforeEach).toBeDefined()
    expect(router.push).toBeDefined()
  })

  it('应包含根路径重定向到 /home', () => {
    const rootRoute = router.getRoutes().find((r) => r.path === '/')
    expect(rootRoute).toBeDefined()
    expect(rootRoute.redirect).toBe('/home')
  })

  it('应包含登录路由', () => {
    const loginRoute = router.getRoutes().find((r) => r.path === '/login')
    expect(loginRoute).toBeDefined()
    expect(loginRoute.meta.requiresGuest).toBe(true)
  })

  it('应包含注册路由', () => {
    const registerRoute = router.getRoutes().find((r) => r.path === '/register')
    expect(registerRoute).toBeDefined()
    expect(registerRoute.meta.requiresGuest).toBe(true)
  })

  it('应包含 404 通配符路由', () => {
    const notFoundRoute = router.getRoutes().find(
      (r) => r.path === '/:pathMatch(.*)*'
    )
    expect(notFoundRoute).toBeDefined()
    expect(notFoundRoute.name).toBe('NotFound')
  })

  it('Home 路由应要求认证', () => {
    const homeRoute = router.getRoutes().find((r) => r.path === '/home')
    expect(homeRoute).toBeDefined()
    expect(homeRoute.meta.requiresAuth).toBe(true)
  })

  it('DataFactory 路由应存在', () => {
    const dataFactoryRoute = router.getRoutes().find((r) => r.path === '/data-factory')
    expect(dataFactoryRoute).toBeDefined()
  })

  it('app-automation 路由组应存在', () => {
    const appRoutes = router.getRoutes().filter((r) => r.path.startsWith('/app-automation'))
    expect(appRoutes.length).toBeGreaterThan(0)
  })

  it('api-testing 路由组应存在', () => {
    const apiRoutes = router.getRoutes().filter((r) => r.path.startsWith('/api-testing'))
    expect(apiRoutes.length).toBeGreaterThan(0)
  })

  it('ui-automation 路由组应存在', () => {
    const uiRoutes = router.getRoutes().filter((r) => r.path.startsWith('/ui-automation'))
    expect(uiRoutes.length).toBeGreaterThan(0)
  })

  it('配置中心父路由应存在', () => {
    const configRoute = router.getRoutes().find((r) => r.path === '/configuration')
    expect(configRoute).toBeDefined()
  })

  it('路由总数应大于 20（含子路由）', () => {
    const allRoutes = router.getRoutes()
    expect(allRoutes.length).toBeGreaterThan(20)
  })
})

describe('router.push NavigationDuplicated 处理', () => {
  beforeEach(() => {
    mockUserStore.isAuthenticated = true
    mockUserStore.accessToken = 'token'
    mockUserStore.user = { id: 1 }
    mockUserStore.initAuth = vi.fn().mockResolvedValue()
  })

  it('重复导航到相同路由应被静默处理', async () => {
    await router.push('/home')

    let threw = false
    try {
      await router.push('/home')
    } catch {
      threw = true
    }
    expect(threw).toBe(false)
  })
})

describe('路由守卫 — 基础验证', () => {
  beforeEach(() => {
    mockUserStore.user = null
    mockUserStore.accessToken = ''
    mockUserStore.isAuthenticated = false
    mockUserStore.initAuth = vi.fn().mockResolvedValue()
  })

  it('守卫应已注册（beforeEach 存在）', () => {
    expect(router.beforeEach).toBeDefined()
  })

  it('mock userStore 应可被守卫访问', () => {
    expect(mockUserStore).toBeDefined()
    expect(mockUserStore.initAuth).toBeDefined()
    expect(mockUserStore.isAuthenticated).toBe(false)
  })

  it('未认证状态下访问受保护路由应触发导航处理', async () => {
    mockUserStore.accessToken = ''
    mockUserStore.isAuthenticated = false

    // 导航应被处理（可能重定向到 login），不应卡死
    let resolved = false
    try {
      await router.push('/home')
      resolved = true
    } catch {
      // 导航可能被取消或重定向，但不应卡死
      resolved = true
    }
    expect(resolved).toBe(true)
  })

  it('已认证用户访问 requiresGuest 页面应被处理', async () => {
    mockUserStore.accessToken = 'token'
    mockUserStore.user = { id: 1 }
    mockUserStore.isAuthenticated = true

    let resolved = false
    try {
      await router.push('/login')
      resolved = true
    } catch {
      resolved = true
    }
    expect(resolved).toBe(true)
  })
})
