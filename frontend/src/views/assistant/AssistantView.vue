<template>
  <div class="assistant-container">
    <!-- 顶部工具栏 -->
    <div class="chat-toolbar">
      <div class="toolbar-left">
        <el-select
          v-model="currentSessionId"
          placeholder="选择会话"
          class="session-select"
          @change="switchToSession"
          clearable
        >
          <el-option
            v-for="session in sessions"
            :key="session.id"
            :label="session.title || $t('assistant.newChat')"
            :value="session.id"
          />
        </el-select>
        <el-button type="primary" :icon="Plus" @click="startNewChat" size="small">
          {{ $t('assistant.newChat') }}
        </el-button>
      </div>
      <div class="toolbar-right">
        <el-tag v-if="providerInfo.active" type="success" size="small">
          {{ providerInfo.provider_display || providerInfo.provider }}
          {{ providerInfo.model ? `· ${providerInfo.model}` : '' }}
        </el-tag>
        <el-tag v-else type="danger" size="small">{{ $t('assistant.noProvider') }}</el-tag>
        <el-button :icon="Delete" size="small" @click="confirmDeleteSession" :disabled="!currentSessionId" />
      </div>
    </div>

    <!-- 消息区域 -->
    <div class="messages-area" ref="messagesArea">
      <!-- 新会话欢迎页 -->
      <div v-if="!currentSessionId && messages.length === 0" class="welcome-section">
        <div class="welcome-content">
          <div class="logo-circle">
            <el-icon><Cpu /></el-icon>
          </div>
          <h2>{{ $t('assistant.title') }}</h2>
          <p>{{ $t('assistant.subtitle') }}</p>
          <div class="suggestion-chips">
            <div class="chip" @click="useSuggestion($t('assistant.suggestions.apiTestQuestion'))">
              {{ $t('assistant.suggestions.apiTest') }}
            </div>
            <div class="chip" @click="useSuggestion($t('assistant.suggestions.performancePlanQuestion'))">
              {{ $t('assistant.suggestions.performancePlan') }}
            </div>
            <div class="chip" @click="useSuggestion($t('assistant.suggestions.testTheoryQuestion'))">
              {{ $t('assistant.suggestions.testTheory') }}
            </div>
            <div class="chip" @click="useSuggestion($t('assistant.suggestions.automationDebugQuestion'))">
              {{ $t('assistant.suggestions.automationDebug') }}
            </div>
          </div>
        </div>
      </div>

      <!-- 聊天消息列表 -->
      <div v-for="(message, index) in messages" :key="message.id || index"
           :class="['message-item', message.role]">
        <div class="avatar">
          <el-avatar v-if="message.role === 'user'" :size="36" class="user-avatar">
            <el-icon><User /></el-icon>
          </el-avatar>
          <el-avatar v-else :size="36" class="ai-avatar">
            <el-icon><Cpu /></el-icon>
          </el-avatar>
        </div>
        <div class="message-bubble">
          <div class="message-content" v-html="renderMarkdown(message.content)"></div>
          <div v-if="message.isStreaming" class="streaming-indicator">
            <span class="dot-anim"></span>
            <span class="dot-anim"></span>
            <span class="dot-anim"></span>
          </div>
        </div>
      </div>
    </div>

    <!-- 输入区域 -->
    <div class="input-area">
      <div class="input-box">
        <el-input
          v-model="inputMessage"
          type="textarea"
          :autosize="{ minRows: 1, maxRows: 4 }"
          :placeholder="$t('assistant.chatInputPlaceholder')"
          resize="none"
          @keydown.enter.exact.prevent="handleEnter"
          :disabled="sending"
        />
        <el-button
          type="primary"
          class="send-btn"
          :icon="Promotion"
          :disabled="!inputMessage.trim() || sending"
          @click="sendMessage"
          circle
        />
      </div>
      <div class="input-footer">{{ $t('assistant.aiDisclaimer') }}</div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, nextTick, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Delete, ChatDotRound, User, Cpu, Promotion } from '@element-plus/icons-vue'
import {
  getSessions, createSession, deleteSession, getSessionMessages,
  sendMessage as apiSendMessage, sendMessageStream,
  getProviderStatus
} from '@/api/assistant'

const { t } = useI18n()

// ==================== 状态 ====================
const sessions = ref([])
const currentSessionId = ref(null)
const currentSession = ref(null)
const messages = ref([])
const inputMessage = ref('')
const sending = ref(false)
const messagesArea = ref(null)
const providerInfo = ref({ active: false, provider: null, provider_display: '', model: '' })
const abortController = ref(null)

// ==================== Markdown 渲染 ====================
const renderMarkdown = (content) => {
  if (!content) return ''
  // HTML 转义防 XSS
  let text = content
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')

  // 代码块
  text = text.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    return `<pre class="code-block"><code>${code.trim()}</code></pre>`
  })
  // 行内代码
  text = text.replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>')
  // 加粗
  text = text.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  // 斜体
  text = text.replace(/\*(.+?)\*/g, '<em>$1</em>')
  // 换行
  text = text.replace(/\n/g, '<br>')
  return text
}

// ==================== 滚动到底部 ====================
const scrollToBottom = () => {
  nextTick(() => {
    if (messagesArea.value) {
      messagesArea.value.scrollTop = messagesArea.value.scrollHeight
    }
  })
}

// ==================== Provider 状态 ====================
const loadProviderStatus = async () => {
  try {
    const res = await getProviderStatus()
    providerInfo.value = res.data
  } catch (e) {
    console.error('Load provider status failed:', e)
  }
}

// ==================== 会话管理 ====================
const loadSessions = async () => {
  try {
    const res = await getSessions()
    sessions.value = res.data.results || res.data || []
  } catch (e) {
    console.error('Load sessions failed:', e)
  }
}

const startNewChat = () => {
  currentSessionId.value = null
  currentSession.value = null
  messages.value = []
  inputMessage.value = ''
}

const switchToSession = async (sessionId) => {
  if (!sessionId) {
    startNewChat()
    return
  }
  try {
    const session = sessions.value.find(s => s.id === sessionId)
    if (session) {
      currentSession.value = { ...session }
      currentSessionId.value = sessionId
    }
    const res = await getSessionMessages(sessionId)
    messages.value = res.data || []
    scrollToBottom()
  } catch (e) {
    console.error('Switch session failed:', e)
    ElMessage.error(t('assistant.messages.loadMessageFailed'))
  }
}

const confirmDeleteSession = () => {
  if (!currentSessionId.value) return
  ElMessageBox.confirm(t('assistant.deleteSessionConfirm'), t('assistant.confirm'), {
    confirmButtonText: t('assistant.confirm'),
    cancelButtonText: t('assistant.cancel'),
    type: 'warning'
  }).then(async () => {
    try {
      await deleteSession(currentSessionId.value)
      sessions.value = sessions.value.filter(s => s.id !== currentSessionId.value)
      ElMessage.success(t('assistant.messages.sessionDeleted'))
      startNewChat()
    } catch (e) {
      ElMessage.error(t('assistant.messages.deleteSessionFailed'))
    }
  }).catch(() => {})
}

// ==================== 发送消息 ====================
const useSuggestion = (text) => {
  inputMessage.value = text
  sendMessage()
}

const handleEnter = (e) => {
  if (!e.shiftKey && !sending.value) {
    sendMessage()
  }
}

const sendMessage = async () => {
  const text = inputMessage.value.trim()
  if (!text || sending.value) return

  if (!providerInfo.value.active) {
    ElMessage.warning(t('assistant.noProviderHint'))
    return
  }

  inputMessage.value = ''
  sending.value = true

  // 立即上屏用户消息
  messages.value.push({
    role: 'user',
    content: text,
    created_at: new Date().toISOString(),
  })

  // 添加流式占位消息
  const streamMsgIndex = messages.value.length
  messages.value.push({
    role: 'assistant',
    content: '',
    isStreaming: true,
  })
  scrollToBottom()

  try {
    // 如果是新会话，先创建
    let sessionId = currentSession.value?.session_id
    if (!sessionId) {
      const newSessionId = `session_${Date.now()}_${Math.random().toString(36).substring(2, 15)}`
      const title = text.length > 20 ? text.substring(0, 20) + '...' : text
      const res = await createSession({
        session_id: newSessionId,
        title: title,
      })
      currentSession.value = res.data
      sessionId = res.data.session_id
      currentSessionId.value = res.data.id
      sessions.value.unshift(res.data)
    } else {
      sessionId = currentSession.value.session_id
    }

    // 使用流式模式发送
    abortController.value = new AbortController()
    const response = await sendMessageStream({
      session_id: sessionId,
      message: text,
    })

    if (!response.ok) {
      // 流式请求失败，回退到阻塞模式
      const blockRes = await apiSendMessage({
        session_id: sessionId,
        message: text,
      })
      // 移除占位消息
      messages.value.splice(streamMsgIndex, 1)
      messages.value.push(blockRes.data.assistant_message)
      scrollToBottom()
      return
    }

    // 读取 SSE 流
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let fullContent = ''
    let buffer = ''

    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() // 保留不完整的行

      for (const line of lines) {
        if (!line.startsWith('data: ')) continue
        try {
          const event = JSON.parse(line.substring(6))
          if (event.type === 'token') {
            fullContent += event.content || ''
            messages.value[streamMsgIndex].content = fullContent
            scrollToBottom()
          } else if (event.type === 'done') {
            fullContent = event.content || fullContent
            messages.value[streamMsgIndex].content = fullContent
            messages.value[streamMsgIndex].isStreaming = false
            messages.value[streamMsgIndex].id = event.message_id || Date.now()
            messages.value[streamMsgIndex].provider_name = event.provider || ''
            messages.value[streamMsgIndex].model_name = event.model || ''
            scrollToBottom()
          } else if (event.type === 'error') {
            messages.value[streamMsgIndex].content = `❌ ${event.content}`
            messages.value[streamMsgIndex].isStreaming = false
            ElMessage.error(event.content || t('assistant.messages.sendFailed'))
          }
        } catch (e) {
          // 忽略解析错误
        }
      }
    }

    // 处理剩余 buffer
    if (buffer.startsWith('data: ')) {
      try {
        const event = JSON.parse(buffer.substring(6))
        if (event.type === 'done') {
          messages.value[streamMsgIndex].content = event.content || fullContent
          messages.value[streamMsgIndex].isStreaming = false
        }
      } catch (e) {}
    }

    // 确保停止 streaming 状态
    if (messages.value[streamMsgIndex]?.isStreaming) {
      messages.value[streamMsgIndex].isStreaming = false
    }

    // 刷新会话列表（更新 updated_at）
    await loadSessions()

  } catch (error) {
    console.error('Send failed:', error)
    // 移除占位消息
    const streamMsg = messages.value[streamMsgIndex]
    if (streamMsg?.isStreaming) {
      messages.value.splice(streamMsgIndex, 1)
    }
    ElMessage.error(error.message || t('assistant.messages.sendFailed'))
  } finally {
    sending.value = false
    abortController.value = null
  }
}

// ==================== 生命周期 ====================
onMounted(() => {
  loadSessions()
  loadProviderStatus()
  startNewChat()
})

onUnmounted(() => {
  // 取消正在进行的流式请求
  if (abortController.value) {
    abortController.value.abort()
  }
})
</script>

<style scoped lang="scss">
.assistant-container {
  display: flex;
  flex-direction: column;
  height: calc(100vh - 120px);  /* 减去 header + padding */
  background: #fff;
  border-radius: 8px;
  overflow: hidden;
}

/* 顶部工具栏 */
.chat-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid #f0f2f5;
  flex-shrink: 0;

  .toolbar-left {
    display: flex;
    align-items: center;
    gap: 8px;

    .session-select {
      width: 240px;
    }
  }

  .toolbar-right {
    display: flex;
    align-items: center;
    gap: 8px;
  }
}

/* 消息区域 */
.messages-area {
  flex: 1;
  overflow-y: auto;
  padding: 16px;

  &::-webkit-scrollbar {
    width: 6px;
  }
  &::-webkit-scrollbar-thumb {
    background: #c0c4cc;
    border-radius: 3px;
  }
}

/* 欢迎页 */
.welcome-section {
  display: flex;
  justify-content: center;
  align-items: center;
  height: 100%;

  .welcome-content {
    text-align: center;

    .logo-circle {
      width: 60px;
      height: 60px;
      background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      margin: 0 auto 16px;

      .el-icon {
        font-size: 30px;
        color: white;
      }
    }

    h2 {
      font-size: 20px;
      color: #303133;
      margin: 0 0 8px;
    }

    p {
      color: #909399;
      font-size: 14px;
      margin: 0 0 24px;
    }

    .suggestion-chips {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      justify-content: center;

      .chip {
        padding: 6px 14px;
        background: #f5f7fa;
        border-radius: 16px;
        font-size: 13px;
        color: #606266;
        cursor: pointer;
        transition: all 0.2s;

        &:hover {
          background: #e6f1fc;
          color: #409eff;
        }
      }
    }
  }
}

/* 消息项 */
.message-item {
  display: flex;
  gap: 12px;
  margin-bottom: 16px;

  &.user {
    flex-direction: row-reverse;

    .message-bubble {
      background: #409eff;
      color: white;
      border-radius: 12px 12px 0 12px;

      :deep(.code-block) {
        background: rgba(0, 0, 0, 0.15);
      }
      :deep(.inline-code) {
        background: rgba(0, 0, 0, 0.15);
        color: #fff;
      }
    }
  }

  &.assistant {
    .message-bubble {
      background: #f5f7fa;
      color: #303133;
      border-radius: 12px 12px 12px 0;

      :deep(.code-block) {
        background: #282c34;
        color: #abb2bf;
        padding: 12px;
        border-radius: 8px;
        overflow-x: auto;
        margin: 8px 0;
        font-size: 13px;
        line-height: 1.5;
      }
      :deep(.inline-code) {
        background: #f0f0f0;
        color: #c7254e;
        padding: 2px 6px;
        border-radius: 4px;
        font-size: 13px;
      }
      :deep(strong) {
        font-weight: 600;
      }
      :deep(em) {
        font-style: italic;
      }
    }
  }

  .avatar {
    flex-shrink: 0;
    margin-top: 2px;

    .user-avatar {
      background: #c0c4cc;
    }
    .ai-avatar {
      background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    }
  }

  .message-bubble {
    max-width: 70%;
    padding: 10px 14px;
    font-size: 14px;
    line-height: 1.6;
    word-wrap: break-word;
  }
}

/* 流式指示器 */
.streaming-indicator {
  display: inline-flex;
  gap: 4px;
  margin-top: 4px;

  .dot-anim {
    width: 6px;
    height: 6px;
    background: #909399;
    border-radius: 50%;
    animation: dotBounce 1.4s infinite ease-in-out;

    &:nth-child(1) { animation-delay: -0.32s; }
    &:nth-child(2) { animation-delay: -0.16s; }
    &:nth-child(3) { animation-delay: 0s; }
  }
}

@keyframes dotBounce {
  0%, 80%, 100% { transform: scale(0.6); opacity: 0.4; }
  40% { transform: scale(1); opacity: 1; }
}

/* 输入区域 */
.input-area {
  padding: 12px 16px;
  border-top: 1px solid #f0f2f5;
  flex-shrink: 0;

  .input-box {
    position: relative;
    border: 1px solid #e4e7ed;
    border-radius: 12px;
    padding: 6px;
    background: #fff;
    transition: all 0.3s;

    &:focus-within {
      border-color: #409eff;
      box-shadow: 0 0 0 2px rgba(64, 158, 255, 0.1);
    }

    :deep(.el-textarea__inner) {
      border: none;
      box-shadow: none;
      padding: 8px 44px 8px 8px;
      background: transparent;
      font-size: 14px;
    }

    .send-btn {
      position: absolute;
      right: 8px;
      bottom: 8px;
      width: 32px;
      height: 32px;
    }
  }

  .input-footer {
    text-align: center;
    font-size: 12px;
    color: #c0c4cc;
    margin-top: 6px;
  }
}
</style>
