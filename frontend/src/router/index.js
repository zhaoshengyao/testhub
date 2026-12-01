import { createRouter, createWebHistory } from 'vue-router'
import { useUserStore } from '@/stores/user'
import i18n from '@/locales'

// 静态导入常用组件来避免动态导入问题
import Login from '@/views/auth/Login.vue'
import Register from '@/views/auth/Register.vue'
import Layout from '@/layout/index.vue'
import Home from '@/views/Home.vue'

/** @type {import('vue-router').RouteRecordRaw[]} */
const routes = [
  {
    path: '/',
    redirect: '/home'
  },
  {
    path: '/home',
    name: 'Home',
    component: Home,
    meta: { requiresAuth: true, title: '首页' }
  },
  {
    // 方案 B 统一项目入口：所有测试类型（api/ui/app/mock/core）项目统一管理于此，
    // 通过 ?category=xxx 预筛。各业务模块旧 /xxx/projects 路由现已重定向至此。
    path: '/projects',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        name: 'Projects',
        component: () => import('@/views/projects/ProjectList.vue'),
        meta: { title: '项目管理' }
      },
      {
        path: ':id',
        name: 'ProjectDetail',
        component: () => import('@/views/projects/ProjectDetail.vue'),
        meta: { title: '项目详情' }
      }
    ]
  },
  {
    path: '/login',
    name: 'Login',
    component: Login,
    meta: { requiresGuest: true, title: '登录' }
  },
  {
    path: '/register',
    name: 'Register',
    component: Register,
    meta: { requiresGuest: true, title: '注册' }
  },
  {
    path: '/ai-generation/assistant',
    redirect: '/assistant/chat'
  },
  {
    path: '/assistant',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'chat'
      },
      {
        path: 'chat',
        name: 'Assistant',
        component: () => import('@/views/assistant/AssistantView.vue'),
        meta: { title: 'AI助手' }
      },
      {
        path: 'config',
        name: 'AssistantConfig',
        component: () => import('@/views/assistant/AssistantConfig.vue'),
        meta: { title: 'AI助手配置' }
      }
    ]
  },
  {
    path: '/ai-generation',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'requirement-analysis'
      },
      {
        path: 'requirement-analysis',
        name: 'RequirementAnalysis',
        component: () => import('@/views/requirement-analysis/RequirementAnalysisView.vue'),
        meta: { title: '智能测试用例' }
      },
      {
        path: 'versions',
        name: 'Versions',
        component: () => import('@/views/versions/VersionList.vue'),
        meta: { title: '版本管理' }
      },
      {
        path: 'reviews',
        name: 'Reviews',
        component: () => import('@/views/reviews/ReviewList.vue'),
        meta: { title: '评审管理' }
      },
      {
        path: 'reviews/create',
        name: 'CreateReview',
        component: () => import('@/views/reviews/ReviewForm.vue'),
        meta: { title: '创建评审' }
      },
      {
        path: 'reviews/:id',
        name: 'ReviewDetail',
        component: () => import('@/views/reviews/ReviewDetail.vue'),
        meta: { title: '评审详情' }
      },
      {
        path: 'reviews/:id/edit',
        name: 'EditReview',
        component: () => import('@/views/reviews/ReviewForm.vue'),
        meta: { title: '编辑评审' }
      },
      {
        path: 'review-templates',
        name: 'ReviewTemplates',
        component: () => import('@/views/reviews/ReviewTemplateList.vue'),
        meta: { title: '评审模板' }
      },
      {
        path: 'automation-flows',
        name: 'AutomationFlows',
        component: () => import('@/views/automation-flow/FlowList.vue'),
        meta: { title: '自动化编排' }
      },
      {
        path: 'automation-flows/:id',
        name: 'AutomationFlowDetail',
        component: () => import('@/views/automation-flow/FlowDetail.vue'),
        meta: { title: '编排详情' }
      },
      {
        path: 'testsuites',
        name: 'TestSuites',
        component: () => import('@/views/testsuites/TestSuiteList.vue'),
        meta: { title: '测试套件' }
      },
      {
        path: 'executions',
        name: 'Executions',
        component: () => import('@/views/executions/ExecutionListView.vue'),
        meta: { title: '执行记录' }
      },
      {
        path: 'executions/:id',
        name: 'ExecutionDetail',
        component: () => import('@/views/executions/ExecutionDetailView.vue'),
        meta: { title: '执行详情' }
      },
      {
        path: 'reports',
        name: 'AiTestReport',
        component: () => import('@/views/reports/AiTestReport.vue'),
        meta: { title: '测试报告' }
      },
      {
        path: 'generated-testcases',
        name: 'GeneratedTestCases',
        component: () => import('@/views/requirement-analysis/GeneratedTestCaseList.vue'),
        meta: { title: 'AI生成用例记录' }
      },
      {
        path: 'task-detail/:taskId',
        name: 'TaskDetail',
        component: () => import('@/views/requirement-analysis/TaskDetail.vue'),
        meta: { title: '任务详情' }
      },
      {
        path: 'profile',
        name: 'Profile',
        component: () => import('@/views/profile/UserProfile.vue'),
        meta: { title: '个人设置' }
      }
    ]
  },
  {
    path: '/testcases',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: '/testcases/list'
      },
      {
        path: 'list',
        name: 'TestCases',
        component: () => import('@/views/testcases/TestCaseList.vue'),
        meta: { title: '测试用例' }
      },
      {
        path: 'create',
        name: 'CreateTestCase',
        component: () => import('@/views/testcases/TestCaseForm.vue'),
        meta: { title: '创建测试用例' }
      },
      {
        path: ':id',
        name: 'TestCaseDetail',
        component: () => import('@/views/testcases/TestCaseDetail.vue'),
        meta: { title: '测试用例详情' }
      },
      {
        path: ':id/edit',
        name: 'EditTestCase',
        component: () => import('@/views/testcases/TestCaseEdit.vue'),
        meta: { title: '编辑测试用例' }
      },
      {
        path: 'defects',
        name: 'DefectList',
        component: () => import('@/views/defects/DefectList.vue'),
        meta: { title: '缺陷管理', requiresAuth: true }
      },
      {
        path: 'defects/create',
        name: 'CreateDefect',
        component: () => import('@/views/defects/DefectForm.vue'),
        meta: { title: '新建缺陷', requiresAuth: true }
      },
      {
        path: 'defects/:id',
        name: 'DefectDetail',
        component: () => import('@/views/defects/DefectDetail.vue'),
        meta: { title: '缺陷详情', requiresAuth: true }
      },
      {
        path: 'defects/:id/edit',
        name: 'EditDefect',
        component: () => import('@/views/defects/DefectForm.vue'),
        meta: { title: '编辑缺陷', requiresAuth: true }
      }
    ]
  },
  {
    path: '/api-testing',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'dashboard'
      },
      {
        path: 'dashboard',
        name: 'ApiDashboard',
        component: () => import('@/views/api-testing/Dashboard.vue'),
        meta: { title: '数据看板' }
      },
      {
        path: 'projects',
        name: 'ApiProjects',
        component: () => import('@/views/api-testing/ProjectManagement.vue'),
        meta: { title: '项目管理' }
      },
      {
        path: 'interfaces',
        name: 'ApiInterfaces',
        component: () => import('@/views/api-testing/InterfaceManagement.vue'),
        meta: { title: '接口管理' }
      },
      {
        path: 'automation',
        name: 'ApiAutomation',
        component: () => import('@/views/api-testing/AutomationTesting.vue'),
        meta: { title: '自动化测试' }
      },
      {
        path: 'history',
        name: 'ApiHistory',
        component: () => import('@/views/api-testing/RequestHistory.vue'),
        meta: { title: '请求历史' }
      },
      {
        path: 'environments',
        name: 'ApiEnvironments',
        component: () => import('@/views/api-testing/EnvironmentManagement.vue'),
        meta: { title: '环境管理' }
      },
      {
        path: 'reports',
        name: 'ApiReports',
        component: () => import('@/views/api-testing/ReportView.vue'),
        meta: { title: '测试报告' }
      },
      {
        path: 'scheduled-tasks',
        name: 'ApiScheduledTasks',
        component: () => import('@/views/api-testing/ScheduledTasks.vue'),
        meta: { title: '定时任务' }
      },
      {
        path: 'ai-service-config',
        name: 'ApiAIServiceConfig',
        component: () => import('@/views/api-testing/AIServiceConfig.vue'),
        meta: { title: 'AI服务配置' }
      },
      {
        path: 'notification-logs',
        name: 'ApiNotificationLogs',
        component: () => import('@/views/notification/NotificationLogs.vue'),
        meta: { title: '通知列表' }
      },
      {
        path: 'notification-configs',
        name: 'ApiNotificationConfigs',
        component: () => import('@/views/notification/NotificationConfigs.vue'),
        meta: { title: '通知配置' }
      },
      {
        path: 'performance',
        name: 'ApiPerformanceDashboard',
        component: () => import('@/views/api-testing/PerformanceDashboard.vue'),
        meta: { title: '性能监控' }
      }
    ]
  },
  {
    path: '/ui-automation',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'dashboard'
      },
      {
        path: 'dashboard',
        name: 'UiDashboard',
        component: () => import('@/views/ui-automation/dashboard/Dashboard.vue'),
        meta: { title: '数据看板' }
      },
      {
        path: 'projects',
        name: 'UiProjects',
        component: () => import('@/views/ui-automation/projects/ProjectList.vue'),
        meta: { title: '项目管理' }
      },
      {
        path: 'elements-enhanced',
        name: 'UiElementsEnhanced',
        component: () => import('@/views/ui-automation/elements/ElementManagerEnhanced.vue'),
        meta: { title: '元素管理' }
      },
      {
        path: 'test-cases',
        name: 'UiTestCases',
        component: () => import('@/views/ui-automation/test-cases/TestCaseManager.vue'),
        meta: { title: '用例管理' }
      },
      {
        path: 'scripts-enhanced',
        name: 'UiScriptsEnhanced',
        component: () => import('@/views/ui-automation/scripts/ScriptEditorEnhanced.vue'),
        meta: { title: '脚本生成' }
      },
      {
        path: 'scripts/editor',
        name: 'UiScriptEditor',
        component: () => import('@/views/ui-automation/scripts/ScriptEditorEnhanced.vue'),
        meta: { title: '脚本编辑器' }
      },
      {
        path: 'scripts',
        name: 'UiScripts',
        component: () => import('@/views/ui-automation/scripts/ScriptList.vue'),
        meta: { title: '脚本列表' }
      },
      {
        path: 'suites',
        name: 'UiSuites',
        component: () => import('@/views/ui-automation/suites/SuiteList.vue'),
        meta: { title: '套件管理' }
      },
      {
        path: 'executions',
        name: 'UiExecutions',
        component: () => import('@/views/ui-automation/executions/ExecutionList.vue'),
        meta: { title: '执行记录' }
      },
      {
        path: 'reports',
        name: 'UiReports',
        component: () => import('@/views/ui-automation/reports/ReportList.vue'),
        meta: { title: '测试报告' }
      },
      {
        path: 'scheduled-tasks',
        name: 'UiScheduledTasks',
        component: () => import('@/views/ui-automation/scheduled-tasks/ScheduledTasks.vue'),
        meta: { title: '定时任务' }
      },
      {
        path: 'notification-logs',
        name: 'UiNotificationLogs',
        component: () => import('@/views/ui-automation/notification/NotificationLogs.vue'),
        meta: { title: '通知列表' }
      }
    ]
  },
  {
    path: '/ai-intelligent-mode',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'testing'
      },
      {
        path: 'testing',
        name: 'AITesting',
        component: () => import('@/views/ui-automation/ai/AITesting.vue'),
        meta: { title: 'AI 探索测试' }
      },
      {
        path: 'cases',
        name: 'AICaseList',
        component: () => import('@/views/ui-automation/ai/AICaseList.vue'),
        meta: { title: 'AI探索用例' }
      },
      {
        path: 'execution-records',
        name: 'AIExecutionRecords',
        component: () => import('@/views/ui-automation/ai/AIExecutionRecords.vue'),
        meta: { title: 'AI测试报告' }
      }
    ]
  },
  {
    path: '/data-factory',
    name: 'DataFactory',
    component: () => import('@/views/data-factory/DataFactory.vue'),
    meta: { requiresAuth: true, title: '数据工厂' }
  },
  {
    path: '/configuration',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        component: () => import('@/views/configuration/ConfigurationCenter.vue'),
        meta: { title: '配置中心' },
        children: [
          {
            path: '',
            redirect: 'ai-model'
          },
          {
            path: 'ai-model',
            name: 'ConfigAIModel',
            component: () => import('@/views/requirement-analysis/AIModelConfig.vue'),
            meta: { title: '智能测试用例模型配置' }
          },
          {
            path: 'prompt-config',
            name: 'ConfigPromptConfig',
            component: () => import('@/views/requirement-analysis/PromptConfig.vue'),
            meta: { title: '提示词配置' }
          },
          {
            path: 'generation-config',
            name: 'ConfigGenerationConfig',
            component: () => import('@/views/requirement-analysis/GenerationConfigView.vue'),
            meta: { title: '生成行为配置' }
          },
          {
            path: 'ui-env',
            name: 'ConfigUIEnv',
            component: () => import('@/views/configuration/UIEnvironmentConfig.vue'),
            meta: { title: 'UI环境配置' }
          },
          {
            path: 'app-env',
            name: 'ConfigAppEnv',
            component: () => import('@/views/app-automation/settings/AppSettings.vue'),
            meta: { title: 'APP环境配置' }
          },
          {
            path: 'ai-mode',
            name: 'ConfigAIMode',
            component: () => import('@/views/configuration/AIIntelligentModeConfig.vue'),
            meta: { title: 'AI 探索测试配置' }
          },
          {
            path: 'ui-self-heal',
            name: 'ConfigUiSelfHeal',
            component: () => import('@/views/configuration/UiSelfHealConfig.vue'),
            meta: { title: 'UI 自愈定位配置' }
          },
          {
            path: 'dify',
            name: 'DifyConfig',
            component: () => import('@/views/assistant/AssistantConfig.vue'),
            meta: { title: 'AI助手配置' }
          },
          {
            path: 'variables',
            name: 'VariableManagement',
            component: () => import('@/views/variables/VariableManagement.vue'),
            meta: { title: '变量管理' }
          },
          {
            path: 'variable-groups',
            name: 'VariableGroupManagement',
            component: () => import('@/views/variables/VariableGroupManagement.vue'),
            meta: { title: '变量组管理' }
          },
          {
            path: 'notification-configs',
            name: 'ConfigNotificationConfigs',
            component: () => import('@/views/notification/NotificationConfigs.vue'),
            meta: { title: '通知配置' }
          },
        ]
      }
    ]
  },
  // APP自动化测试路由
  {
    path: '/app-automation',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'dashboard'
      },
      {
        path: 'dashboard',
        name: 'AppAutomationDashboard',
        component: () => import('@/views/app-automation/dashboard/Dashboard.vue'),
        meta: { title: '数据看板' }
      },
      {
        path: 'projects',
        name: 'AppProjectList',
        component: () => import('@/views/app-automation/projects/ProjectList.vue'),
        meta: { title: '项目管理' }
      },
      {
        path: 'devices',
        name: 'AppDeviceList',
        component: () => import('@/views/app-automation/devices/DeviceList.vue'),
        meta: { title: '设备管理' }
      },
      {
        path: 'packages',
        name: 'AppPackageList',
        component: () => import('@/views/app-automation/packages/PackageList.vue'),
        meta: { title: '应用包管理' }
      },
      {
        path: 'elements',
        name: 'AppElementList',
        component: () => import('@/views/app-automation/elements/ElementList.vue'),
        meta: { title: '元素管理' }
      },
      {
        path: 'scene-builder',
        name: 'AppSceneBuilder',
        component: () => import('@/views/app-automation/test-cases/SceneBuilder.vue'),
        meta: { title: '用例编排' }
      },
      {
        path: 'test-cases',
        name: 'AppTestCaseList',
        component: () => import('@/views/app-automation/test-cases/TestCaseList.vue'),
        meta: { title: '用例管理' }
      },
      {
        path: 'test-suites',
        name: 'AppTestSuiteList',
        component: () => import('@/views/app-automation/suites/SuiteList.vue'),
        meta: { title: '套件管理' }
      },
      {
        path: 'scheduled-tasks',
        name: 'AppScheduledTasks',
        component: () => import('@/views/app-automation/scheduled-tasks/ScheduledTasks.vue'),
        meta: { title: '定时任务' }
      },
      {
        path: 'notification-logs',
        name: 'AppNotificationLogs',
        component: () => import('@/views/app-automation/notification/NotificationLogs.vue'),
        meta: { title: '通知列表' }
      },
      {
        path: 'executions',
        name: 'AppExecutionList',
        component: () => import('@/views/app-automation/executions/ExecutionList.vue'),
        meta: { title: '执行记录' }
      },
      {
        path: 'executions/:id',
        name: 'AppExecutionDetail',
        component: () => import('@/views/app-automation/executions/ExecutionDetail.vue'),
        meta: { title: '执行详情' }
      },
      {
        path: 'reports',
        name: 'AppReportList',
        component: () => import('@/views/app-automation/reports/ReportList.vue'),
        meta: { title: '测试报告' }
      }
    ]
  },
  // 性能测试（Locust 压测）
  {
    path: '/perf-testing',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'scenarios'
      },
      {
        path: 'scenarios',
        name: 'PerfScenarioList',
        component: () => import('@/views/perf-testing/ScenarioList.vue'),
        meta: { title: '压测场景' }
      },
      {
        path: 'scenarios/new',
        name: 'PerfScenarioCreate',
        component: () => import('@/views/perf-testing/ScenarioEditor.vue'),
        meta: { title: '新建压测场景' }
      },
      {
        path: 'scenarios/:id/edit',
        name: 'PerfScenarioEdit',
        component: () => import('@/views/perf-testing/ScenarioEditor.vue'),
        meta: { title: '编辑压测场景' }
      },
      {
        path: 'executions',
        name: 'PerfExecutionList',
        component: () => import('@/views/perf-testing/ExecutionList.vue'),
        meta: { title: '压测执行记录' }
      },
      {
        path: 'executions/:id',
        name: 'PerfExecutionDetail',
        component: () => import('@/views/perf-testing/ExecutionDetail.vue'),
        meta: { title: '压测执行详情' }
      },
      {
        path: 'scheduled-tasks',
        name: 'PerfScheduledTasks',
        component: () => import('@/views/perf-testing/ScheduledTasks.vue'),
        meta: { title: '压测定时任务' }
      },
      {
        path: 'baselines',
        name: 'PerfBaselines',
        component: () => import('@/views/perf-testing/Baselines.vue'),
        meta: { title: '性能基线' }
      }
    ]
  },
  // 安全扫描（SAST/SCA/密钥泄露）
  {
    path: '/security-testing',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'tasks'
      },
      {
        path: 'tasks',
        name: 'SecScanTaskList',
        component: () => import('@/views/security-testing/ScanTaskList.vue'),
        meta: { title: '扫描任务' }
      },
      {
        path: 'tasks/new',
        name: 'SecScanTaskCreate',
        component: () => import('@/views/security-testing/ScanTaskEditor.vue'),
        meta: { title: '新建扫描任务' }
      },
      {
        path: 'tasks/:id/edit',
        name: 'SecScanTaskEdit',
        component: () => import('@/views/security-testing/ScanTaskEditor.vue'),
        meta: { title: '编辑扫描任务' }
      },
      {
        path: 'runs',
        name: 'SecScanRunList',
        component: () => import('@/views/security-testing/ScanRunList.vue'),
        meta: { title: '执行记录' }
      },
      {
        path: 'runs/:id',
        name: 'SecScanRunDetail',
        component: () => import('@/views/security-testing/ScanRunDetail.vue'),
        meta: { title: '执行详情' }
      },
      {
        path: 'findings',
        name: 'SecFindingList',
        component: () => import('@/views/security-testing/FindingList.vue'),
        meta: { title: '漏洞列表' }
      },
      {
        path: 'findings/:id',
        name: 'SecFindingDetail',
        component: () => import('@/views/security-testing/FindingDetail.vue'),
        meta: { title: '漏洞详情' }
      },
      {
        path: 'rules',
        name: 'SecApiSecurityRuleList',
        component: () => import('@/views/security-testing/ApiSecurityRuleList.vue'),
        meta: { title: '接口规则库' }
      },
      {
        path: 'tools',
        name: 'SecToolHealth',
        component: () => import('@/views/security-testing/ToolHealth.vue'),
        meta: { title: '工具健康' }
      }
    ]
  },
  // AI 测试流水线路由
  {
    path: '/pipeline',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'runs'
      },
      {
        path: 'runs',
        name: 'PipelineList',
        component: () => import('@/views/pipeline/PipelineList.vue'),
        meta: { title: '流水线列表' }
      },
      {
        path: 'runs/:id',
        name: 'PipelineDetail',
        component: () => import('@/views/pipeline/PipelineDetail.vue'),
        meta: { title: '流水线详情' }
      }
    ]
  },
  // Mock服务器路由
  {
    path: '/mock-server',
    component: Layout,
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        redirect: 'projects'
      },
      {
        path: 'projects',
        name: 'MockProjects',
        component: () => import('@/views/mock-server/ProjectManagement.vue'),
        meta: { title: 'Mock项目管理' }
      },
      {
        path: 'routes',
        name: 'MockRoutes',
        component: () => import('@/views/mock-server/RouteManagement.vue'),
        meta: { title: 'Mock路由管理' }
      },
      {
        path: 'logs',
        name: 'MockLogs',
        component: () => import('@/views/mock-server/RequestLogs.vue'),
        meta: { title: '请求日志' }
      }
    ]
  },
  // 404 兜底路由
  {
    path: '/:pathMatch(.*)*',
    name: 'NotFound',
    component: () => import('@/views/NotFound.vue'),
    meta: { title: '页面不存在' }
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

// 全局处理 NavigationDuplicated 错误（用户快速点击同一菜单项时触发）
const originalPush = router.push
router.push = function push(location) {
  return originalPush.call(this, location).catch((err) => {
    if (err.name !== 'NavigationDuplicated') throw err
  })
}
const originalReplace = router.replace
router.replace = function replace(location) {
  return originalReplace.call(this, location).catch((err) => {
    if (err.name !== 'NavigationDuplicated') throw err
  })
}

router.beforeEach(async (to, from, next) => {
  const userStore = useUserStore()

  console.log('路由守卫:', {
    to: to.path,
    from: from.path,
    hasToken: userStore.loggedIn,
    hasUser: !!userStore.user,
    isAuthenticated: userStore.isAuthenticated
  })

  // 只在应用初始化或从登录页面导航时初始化认证（令牌存于 httpOnly Cookie，用 loggedIn 标志判断）
  if (!userStore.user && userStore.loggedIn) {
    try {
      console.log('初始化认证...')
      await userStore.initAuth()
      console.log('认证初始化完成:', {
        hasUser: !!userStore.user,
        isAuthenticated: userStore.isAuthenticated
      })
    } catch (error) {
      console.error('认证初始化失败:', error)
      next('/login')
      return
    }
  }

  if (to.meta.requiresAuth && !userStore.isAuthenticated) {
    console.log('需要认证但未认证，跳转到登录页')
    next('/login')
  } else if (to.meta.requiresGuest && userStore.isAuthenticated) {
    console.log('访客页面但已认证，跳转到项目页')
    next('/home')
  } else {
    console.log('路由守卫通过，继续导航')
    next()
  }
})

router.afterEach((to, from) => {
  console.log(`Navigated from ${from.path} to ${to.path}`)
  
  // 设置浏览器标题
  const defaultTitle = 'TestHub'
  if (to.meta.title) {
    document.title = `${to.meta.title} - ${defaultTitle}`
  } else {
    document.title = defaultTitle
  }
})

export default router