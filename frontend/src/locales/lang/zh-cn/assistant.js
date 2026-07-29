export default {
  // 侧边栏
  newChat: '新会话',
  historyChat: '历史会话',
  noProvider: '未配置AI',
  noProviderHint: '请先在配置中心配置AI Provider',

  // 欢迎页
  title: 'AI 智能助手',
  subtitle: '我是您的专业测试助手，有什么可以帮您？',
  chatInputPlaceholder: '输入消息，按回车发送...',

  // 建议提示
  suggestions: {
    apiTest: '接口测试用例',
    apiTestQuestion: '如何设计登录接口的测试用例？',
    performancePlan: '性能测试计划',
    performancePlanQuestion: '帮我生成一份性能测试计划模板',
    testTheory: '测试理论',
    testTheoryQuestion: '解释一下边界值分析法',
    automationDebug: '自动化调试',
    automationDebugQuestion: 'Python Selenium 元素定位失败怎么办？'
  },

  // 对话
  aiDisclaimer: '内容由 AI 生成，请仔细甄别',

  // 操作
  deleteSessionConfirm: '确定删除此会话吗？',
  confirm: '确定',
  cancel: '取消',

  // 消息提示
  messages: {
    loadMessageFailed: '加载消息失败',
    sessionDeleted: '会话已删除',
    deleteSessionFailed: '删除会话失败',
    sendFailed: '发送失败，请重试',
    loadHistoryFailed: '加载历史失败'
  },

  // 配置页面
  config: {
    title: 'AI 助手配置',
    description: '配置 AI Provider 以启用智能助手对话功能',
    currentStatus: '当前状态',
    activeProvider: '激活的 Provider',
    model: '模型',
    noActiveProvider: '暂无激活的 AI Provider',
    providerList: 'Provider 配置列表',
    addProvider: '新增配置',
    supportedProviders: '支持的 AI Providers',
    configName: '配置名称',
    providerType: 'Provider 类型',
    modelName: '模型名称',
    apiUrl: 'API URL',
    apiKey: 'API Key',
    status: '状态',
    actions: '操作',
    enabled: '已启用',
    disabled: '已禁用',
    activate: '激活',
    testConnection: '测试连接',
    delete: '删除',
    editProvider: '编辑配置',
    extraConfig: '额外配置',
    temperature: 'Temperature',
    maxTokens: 'Max Tokens',
    validation: {
      providerRequired: '请选择 Provider 类型',
      nameRequired: '请输入配置名称',
      urlRequired: '请输入 API URL',
      keyRequired: '请输入 API Key',
    },
    messages: {
      activateSuccess: '激活成功',
      activateFailed: '激活失败',
      testSuccess: '连接测试成功！',
      testFailed: '连接测试失败',
      saveSuccess: '保存成功',
      saveFailed: '保存失败',
      deleteConfirm: '确定删除此配置吗？',
      deleteSuccess: '删除成功',
      deleteFailed: '删除失败',
    }
  }
}
