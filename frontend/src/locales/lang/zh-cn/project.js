export default {
  project: {
    // List page
    projectManagement: '项目管理',
    newProject: '新建项目',
    searchPlaceholder: '搜索项目名称',
    statusFilter: '状态筛选',
    categoryFilter: '类型筛选',
    categoryAll: '全部类型',
    categoryCore: '通用',
    categoryApi: '接口测试',
    categoryUi: 'UI自动化',
    categoryApp: 'APP自动化',
    categoryMock: 'Mock服务',
    // 各类型专属字段（方案 B 统一项目表单）
    projectType: '接口类型',
    uiBaseUrl: 'UI基础URL',
    mockBaseUrl: 'Mock基础URL',
    corsEnabled: '允许CORS',
    isPublic: '公开访问',
    projectKey: '项目标识',
    projectName: '项目名称',
    description: '描述',
    status: '状态',
    owner: '负责人',
    createdAt: '创建时间',
    actions: '操作',

    // Status
    active: '进行中',
    paused: '已暂停',
    completed: '已完成',
    archived: '已归档',

    // Dialog
    editProject: '编辑项目',
    createProject: '新建项目',
    projectNamePlaceholder: '请输入项目名称',
    projectDescription: '项目描述',
    projectDescriptionPlaceholder: '请输入项目描述',
    selectStatus: '请选择状态',
    category: '项目类型',
    selectCategory: '请选择类型',
    update: '更新',
    create: '创建',

    // Validation
    projectNameRequired: '请输入项目名称',
    projectNameLength: '项目名称长度在 2 到 200 个字符',
    projectStatusRequired: '请选择项目状态',

    // Messages
    fetchListFailed: '获取项目列表失败',
    updateSuccess: '项目更新成功',
    createSuccess: '项目创建成功',
    updateFailed: '项目更新失败',
    createFailed: '项目创建失败',
    deleteConfirm: '确定要删除这个项目吗？',
    deleteSuccess: '项目删除成功',
    deleteFailed: '项目删除失败',

    // Detail page
    projectDetail: '项目详情',
    projectInfo: '项目信息',
    noDescription: '暂无描述',
    projectMembers: '项目成员',
    addMember: '添加成员',
    username: '用户名',
    email: '邮箱',
    role: '角色',
    joinedAt: '加入时间',
    removeMember: '删除',
    environments: '环境配置',
    addEnvironment: '添加环境',
    environmentName: '环境名称',
    baseUrl: '基础URL',
    defaultEnvironment: '默认环境',
    yes: '是',
    no: '否',
    fetchDetailFailed: '获取项目详情失败',
    memberDeleteSuccess: '成员删除成功',
    memberDeleteFailed: '删除成员失败'
  },
  home: {
    // Header
    user: '用户',
    logout: '退出登录',
    logoutConfirm: '确定要退出登录吗？',
    logoutSuccess: '已退出登录',

    // Language
    language: {
      current: '中文',
      zhCN: '简体中文',
      en: 'English'
    },

    // Title
    title: 'TestHub 测试平台',
    subtitle: '一站式智能化测试解决方案',

    // Cards
    aiCaseGeneration: '智能测试用例',
    aiCaseGenerationDesc: '智能分析需求，自动生成测试用例',
    testCaseManagement: '用例与缺陷管理',
    testCaseManagementDesc: '测试用例与缺陷的全生命周期管理',
    testCaseAndDefectManagement: '用例与缺陷管理',
    testCaseAndDefectManagementDesc: '测试用例与缺陷的全生命周期管理',
    apiTesting: '接口测试',
    apiTestingDesc: '高效的接口自动化测试与管理',
    uiAutomation: 'UI自动化测试',
    uiAutomationDesc: '可视化的Web/App UI自动化测试',
    dataFactory: '数据工厂',
    dataFactoryDesc: '灵活的测试数据构造与管理',
    aiIntelligentMode: 'AI 探索测试',
    aiIntelligentModeDesc: '基于自然语言的智能化测试执行',
    aiEvaluator: 'AI助手',
    aiEvaluatorDesc: '支持 Provider 智能对话',
    configCenter: '配置中心',
    configCenterDesc: '系统环境、AI模型及通知配置',
    mockServer: 'Mock服务器',
    mockServerDesc: '模拟接口响应，支持路径参数、模板变量与代理转发',
    appAutomation: 'APP自动化测试',
    appAutomationDesc: '基于Airtest的Android APP自动化测试',
    perfTesting: '性能测试',
    perfTestingDesc: '基于 Locust 的接口性能压测',
    securityTesting: '安全扫描',
    securityTestingDesc: 'Semgrep/Bandit SAST、依赖 CVE 与密钥泄露扫描',
    pipeline: 'AI测试流水线',
    pipelineDesc: '需求→用例→评审全链路自动化，一键执行',

    // Messages
    featureInDevelopment: '功能正在开发中......'
  },
  profile: {
    // Page
    title: '个人设置',
    basicInfo: '基本信息',
    changePassword: '修改密码',

    // Basic Info
    username: '用户名',
    email: '邮箱',
    name: '姓名',
    department: '部门',
    position: '职位',

    // Password
    currentPassword: '当前密码',
    newPassword: '新密码',
    confirmPassword: '确认密码',
    changePasswordButton: '修改密码'
  }
}
