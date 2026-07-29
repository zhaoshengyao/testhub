/**
 * 运行时配置常量
 *
 * 集中维护前端运行期使用的环境相关默认值，避免硬编码地址散落在各组件。
 * 优先读取构建期注入的环境变量 VITE_RUNTIME_BACKEND_URL。
 */

/** 运行时后端 API 基地址兜底值（优先环境变量 VITE_RUNTIME_BACKEND_URL） */
export const DEFAULT_RUNTIME_BASE_URL =
  import.meta.env.VITE_RUNTIME_BACKEND_URL || 'http://127.0.0.1:8000'
