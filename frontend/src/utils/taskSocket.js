// 自动化编排 WS 客户端（B5）：本项目首个 WebSocket 工具。
// 协议见 apps/core/ws_protocol.py：浏览器直接收到内层业务事件
// `{"type": "log"|"status"|"progress"|"sample"|"done", ...}`。
// 特性：同源 ws(s) 地址、指数退避自动重连（1s 起、30s 封顶）、close() 幂等。

export function connectFlow(flowId, { onEvent, onOpen, onClose } = {}) {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const url = `${proto}://${window.location.host}/ws/automation-flow/flow/${flowId}/`

  let socket = null
  let closed = false
  let retryTimer = null
  let attempt = 0

  const clearRetry = () => {
    if (retryTimer) {
      clearTimeout(retryTimer)
      retryTimer = null
    }
  }

  const connect = () => {
    if (closed) return
    clearRetry()
    socket = new WebSocket(url)
    socket.onopen = () => {
      attempt = 0
      if (onOpen) onOpen()
    }
    socket.onmessage = (evt) => {
      try {
        const payload = JSON.parse(evt.data)
        if (payload && payload.type && onEvent) onEvent(payload)
      } catch {
        // 非 JSON 帧忽略
      }
    }
    socket.onclose = () => {
      if (onClose) onClose()
      if (closed) return
      attempt += 1
      const delay = Math.min(1000 * 2 ** (attempt - 1), 30000)
      retryTimer = setTimeout(connect, delay)
    }
    socket.onerror = () => {
      try { socket.close() } catch { /* noop */ }
    }
  }

  connect()

  return {
    close() {
      if (closed) return
      closed = true
      clearRetry()
      if (socket) {
        try { socket.close() } catch { /* noop */ }
      }
    },
  }
}
