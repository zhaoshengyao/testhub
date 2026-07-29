import { describe, it, expect, vi, beforeEach } from 'vitest'
import { getApiBase, getUiAutomationApiBase } from '@/utils/apiBase'

describe('apiBase', () => {
  const originalWindow = global.window

  beforeEach(() => {
    vi.resetModules()
  })

  describe('getApiBase', () => {
    it('无环境变量时应返回 /api', () => {
      vi.stubEnv('VITE_API_BASE_URL', '')
      const result = getApiBase()
      // 默认值 /api，在浏览器环境会拼接 origin
      expect(result).toMatch(/\/api$/)
    })

    it('环境变量为 /api 时应返回 origin + /api', () => {
      vi.stubEnv('VITE_API_BASE_URL', '/api')
      const result = getApiBase()
      expect(result).toMatch(/\/api$/)
    })

    it('环境变量为 http:// 开头的绝对 URL 应直接返回（去除尾部斜杠）', () => {
      vi.stubEnv('VITE_API_BASE_URL', 'http://localhost:8000/api/')
      const result = getApiBase()
      expect(result).toBe('http://localhost:8000/api')
    })

    it('环境变量为 https:// 开头的绝对 URL 应直接返回（去除尾部斜杠）', () => {
      vi.stubEnv('VITE_API_BASE_URL', 'https://api.example.com/api///')
      const result = getApiBase()
      expect(result).toBe('https://api.example.com/api')
    })

    it('环境变量为相对路径（无 / 前缀）应自动补 /', () => {
      vi.stubEnv('VITE_API_BASE_URL', 'api')
      const result = getApiBase()
      expect(result).toMatch(/\/api$/)
    })

    it('环境变量为空格时应回退到 /api', () => {
      vi.stubEnv('VITE_API_BASE_URL', '   ')
      const result = getApiBase()
      expect(result).toMatch(/\/api$/)
    })
  })

  describe('getUiAutomationApiBase', () => {
    it('应在 getApiBase 基础上追加 /ui-automation', () => {
      vi.stubEnv('VITE_API_BASE_URL', '/api')
      const result = getUiAutomationApiBase()
      expect(result).toMatch(/\/api\/ui-automation$/)
    })

    it('绝对 URL 也应正确追加', () => {
      vi.stubEnv('VITE_API_BASE_URL', 'http://localhost:8000/api')
      const result = getUiAutomationApiBase()
      expect(result).toBe('http://localhost:8000/api/ui-automation')
    })
  })
})
