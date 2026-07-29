import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { safeLocalStorage } from '@/utils/storage'

describe('safeLocalStorage', () => {
  let store

  beforeEach(() => {
    // 用内存对象模拟 localStorage
    store = {}
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation((key, value) => {
      store[key] = String(value)
    })
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation((key) => store[key] ?? null)
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation((key) => {
      delete store[key]
    })
    vi.spyOn(Storage.prototype, 'clear').mockImplementation(() => {
      store = {}
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('setItem / getItem', () => {
    it('应正确存储和读取字符串值', () => {
      safeLocalStorage.setItem('key1', 'value1')
      expect(safeLocalStorage.getItem('key1')).toBe('value1')
    })

    it('应正确存储和读取 JSON 字符串', () => {
      const obj = { name: 'admin', id: 1 }
      safeLocalStorage.setItem('user', JSON.stringify(obj))
      const result = JSON.parse(safeLocalStorage.getItem('user'))
      expect(result.name).toBe('admin')
      expect(result.id).toBe(1)
    })

    it('读取不存在的 key 应返回 null', () => {
      expect(safeLocalStorage.getItem('nonexistent')).toBeNull()
    })
  })

  describe('removeItem', () => {
    it('应正确删除指定 key', () => {
      safeLocalStorage.setItem('key1', 'value1')
      safeLocalStorage.removeItem('key1')
      expect(safeLocalStorage.getItem('key1')).toBeNull()
    })

    it('删除不存在的 key 不应报错', () => {
      expect(() => safeLocalStorage.removeItem('nonexistent')).not.toThrow()
    })
  })

  describe('clear', () => {
    it('应清空所有存储', () => {
      safeLocalStorage.setItem('key1', 'value1')
      safeLocalStorage.setItem('key2', 'value2')
      safeLocalStorage.clear()
      expect(safeLocalStorage.getItem('key1')).toBeNull()
      expect(safeLocalStorage.getItem('key2')).toBeNull()
    })
  })

  describe('QuotaExceededError 处理', () => {
    it('配额超限时应尝试清理非关键数据后重试', () => {
      let callCount = 0
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation((key, value) => {
        callCount++
        if (callCount === 1) {
          // 先放一些非关键数据
          store['temp_data'] = 'old'
          const err = new Error('Quota exceeded')
          err.name = 'QuotaExceededError'
          throw err
        }
        store[key] = String(value)
      })

      safeLocalStorage.setItem('access_token', 'tok123')
      expect(safeLocalStorage.getItem('access_token')).toBe('tok123')
    })

    it('认证相关 key 不应被配额清理删除', () => {
      // 预置认证数据
      store['access_token'] = 'tok'
      store['refresh_token'] = 'ref'
      store['temp_data'] = 'temp'

      let callCount = 0
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation((key, value) => {
        callCount++
        if (callCount === 1) {
          const err = new Error('Quota exceeded')
          err.name = 'QuotaExceededError'
          throw err
        }
        store[key] = String(value)
      })

      safeLocalStorage.setItem('new_data', 'val')
      // access_token 和 refresh_token 应仍然存在
      expect(store['access_token']).toBe('tok')
      expect(store['refresh_token']).toBe('ref')
    })
  })

  describe('异常降级', () => {
    it('setItem 抛出非配额异常时不应崩溃', () => {
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('SecurityError')
      })
      expect(() => safeLocalStorage.setItem('key', 'val')).not.toThrow()
    })

    it('getItem 抛出异常时应返回 null', () => {
      vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new Error('SecurityError')
      })
      expect(safeLocalStorage.getItem('key')).toBeNull()
    })

    it('removeItem 抛出异常时不应崩溃', () => {
      vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
        throw new Error('SecurityError')
      })
      expect(() => safeLocalStorage.removeItem('key')).not.toThrow()
    })
  })
})
