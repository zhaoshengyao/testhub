import { createRouter, createWebHistory } from 'vue-router'
import { useUserStore } from '@/stores/user'
import i18n from '@/locales'

// 静态导入常用组件来避免动态导入问题
import Login from '@/views/auth/Login.vue'
import Register from '@/views/auth/Register.vue'
import Layout from '@/layout/index.vue'
import ProjectList from '@/views/projects/ProjectList.vue'
import Home from '@/views/Home.vue'
import DataFactory from '@/views/data-factory/DataFactory.vue'
import ApiDashboard from '@/views/api-testing/Dashboard.vue'
import ApiProjectManagement from '@/views/api-testing/ProjectManagement.vue'
import ApiInterfaceManagement from '@/views/api-testing/InterfaceManagement.vue'
import ApiAutomationTesting from '@/views/api-testing/AutomationTesting.vue'
import ApiRequestHistory from '@/views/api-testing/RequestHistory.vue'
import ApiEnvironmentManagement from '@/views/api-testing/EnvironmentManagement.vue'
import ApiReportView from '@/views/api-testing/ReportView.vue'
import ApiScheduledTasks from '@/views/api-testing/ScheduledTasks.vue'
import ApiAIServiceConfig from '@/views/api-testing/AIServiceConfig.vue'
import NotificationLogs from '@/views/notification/NotificationLogs.vue'
import UiDashboard from '@/views/ui-automation/dashboard/Dashboard.vue'
import UiProjectList from '@/views/ui-automation/projects/ProjectList.vue'
import UiElementManagerEnhanced from '@/views/ui-automation/elements/ElementManagerEnhanced.vue'
import UiTestCaseManager from '@/views/ui-automation/test-cases/TestCaseManager.vue'
import UiScriptEditorEnhanced from '@/views/ui-automation/scripts/ScriptEditorEnhanced.vue'
import UiScriptList from '@/views/ui-automation/scripts/ScriptList.vue'
import UiSuiteList from '@/views/ui-automation/suites/SuiteList.vue'
import UiExecutionList from '@/views/ui-automation/executions/ExecutionList.vue'
import UiReportList from '@/views/ui-automation/reports/ReportList.vue'
import UiScheduledTasks from '@/views/ui-automation/scheduled-tasks/ScheduledTasks.vue'
import UiNotificationLogs from '@/views/ui-automation/notification/NotificationLogs.vue'
import UiAITesting from '@/views/ui-automation/ai/AITesting.vue'
import UiAICaseList from '@/views/ui-automation/ai/AICaseList.vue'
import UiAIExecutionRecords from '@/views/ui-automation/ai/AIExecutionRecords.vue'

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
    name: 'Assistant',
    component: () => import('@/views/assistant/AssistantView.vue'),
    meta: { requiresAuth: true, title: 'AI助手' }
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
        meta: { title: 'AI用例生成' }
      },
      {
        path: 'projects',
        name: 'Projects',
        component: ProjectList,
        meta: { title: '项目管理' }
      },
      {
        path: 'projects/:id',
        name: 'ProjectDetail',
        component: () => import('@/views/projects/ProjectDetail.vue'),
        meta: { title: '项目详情' }
      },
      {
        path: 'testcases',
        name: 'TestCases',
        component: () => import('@/views/testcases/TestCaseList.vue'),
        meta: { title: '测试用例' }
      },
      {
        path: 'testcases/create',
        name: 'CreateTestCase',
        component: () => import('@/views/testcases/TestCaseForm.vue'),
        meta: { title: '创建测试用例' }
      },
      {
        path: 'testcases/:id',
        name: 'TestCaseDetail',
        component: () => import('@/views/testcases/TestCaseDetail.vue'),
        meta: { title: '测试用例详情' }
      },
      {
        path: 'testcases/:id/edit',
        name: 'EditTestCase',
        component: () => import('@/views/testcases/TestCaseEdit.vue'),
        meta: { title: '编辑测试用例' }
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
        component: ApiDashboard,
        meta: { title: '数据看板' }
      },
      {
        path: 'projects',
        name: 'ApiProjects',
        component: ApiProjectManagement,
        meta: { title: '项目管理' }
      },
      {
        path: 'interfaces',
        name: 'ApiInterfaces',
        component: ApiInterfaceManagement,
        meta: { title: '接口管理' }
      },
      {
        path: 'automation',
        name: 'ApiAutomation',
        component: ApiAutomationTesting,
        meta: { title: '自动化测试' }
      },
      {
        path: 'history',
        name: 'ApiHistory',
        component: ApiRequestHistory,
        meta: { title: '请求历史' }
      },
      {
        path: 'environments',
        name: 'ApiEnvironments',
        component: ApiEnvironmentManagement,
        meta: { title: '环境管理' }
      },
      {
        path: 'reports',
        name: 'ApiReports',
        component: ApiReportView,
        meta: { title: '测试报告' }
      },
      {
        path: 'scheduled-tasks',
        name: 'ApiScheduledTasks',
        component: ApiScheduledTasks,
        meta: { title: '定时任务' }
      },
      {
        path: 'ai-service-config',
        name: 'ApiAIServiceConfig',
        component: ApiAIServiceConfig,
        meta: { title: 'AI服务配置' }
      },
      {
        path: 'notification-logs',
        name: 'ApiNotificationLogs',
        component: NotificationLogs,
        meta: { title: '通知列表' }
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
        component: UiDashboard,
        meta: { title: '数据看板' }
      },
      {
        path: 'projects',
        name: 'UiProjects',
        component: UiProjectList,
        meta: { title: '项目管理' }
      },
      {
        path: 'elements-enhanced',
        name: 'UiElementsEnhanced',
        component: UiElementManagerEnhanced,
        meta: { title: '元素管理' }
      },
      {
        path: 'test-cases',
        name: 'UiTestCases',
        component: UiTestCaseManager,
        meta: { title: '用例管理' }
      },
      {
        path: 'scripts-enhanced',
        name: 'UiScriptsEnhanced',
        component: UiScriptEditorEnhanced,
        meta: { title: '脚本生成' }
      },
      {
        path: 'scripts/editor',
        name: 'UiScriptEditor',
        component: UiScriptEditorEnhanced,
        meta: { title: '脚本编辑器' }
      },
      {
        path: 'scripts',
        name: 'UiScripts',
        component: UiScriptList,
        meta: { title: '脚本列表' }
      },
      {
        path: 'suites',
        name: 'UiSuites',
        component: UiSuiteList,
        meta: { title: '套件管理' }
      },
      {
        path: 'executions',
        name: 'UiExecutions',
        component: UiExecutionList,
        meta: { title: '执行记录' }
      },
      {
        path: 'reports',
        name: 'UiReports',
        component: UiReportList,
        meta: { title: '测试报告' }
      },
      {
        path: 'scheduled-tasks',
        name: 'UiScheduledTasks',
        component: UiScheduledTasks,
        meta: { title: '定时任务' }
      },
      {
        path: 'notification-logs',
        name: 'UiNotificationLogs',
        component: UiNotificationLogs,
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
        component: UiAITesting,
        meta: { title: 'AI 智能测试' }
      },
      {
        path: 'cases',
        name: 'AICaseList',
        component: UiAICaseList,
        meta: { title: 'AI 用例管理' }
      },
      {
        path: 'execution-records',
        name: 'AIExecutionRecords',
        component: UiAIExecutionRecords,
        meta: { title: 'AI测试报告' }
      }
    ]
  },
  {
    path: '/data-factory',
    name: 'DataFactory',
    component: DataFactory,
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
            meta: { title: '用例模型配置' }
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
            meta: { title: 'AI智能模式配置' }
          },
          {
            path: 'scheduled-task',
            name: 'ConfigScheduledTask',
            component: () => import('@/views/ui-automation/notification/NotificationConfigs.vue'),
            meta: { title: '定时任务配置' }
          },
          {
            path: 'dify',
            name: 'DifyConfig',
            component: () => import('@/views/configuration/DifyConfig.vue'),
            meta: { title: 'AI评测师配置' }
          }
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
        path: 'reports',
        name: 'AppReportList',
        component: () => import('@/views/app-automation/reports/ReportList.vue'),
        meta: { title: '测试报告' }
      }
    ]
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

router.beforeEach(async (to, from, next) => {
  const userStore = useUserStore()

  console.log('路由守卫:', {
    to: to.path,
    from: from.path,
    hasToken: !!userStore.accessToken,
    hasUser: !!userStore.user,
    isAuthenticated: userStore.isAuthenticated
  })

  // 只在应用初始化或从登录页面导航时初始化认证
  if (!userStore.user && userStore.accessToken) {
    try {
      console.log('初始化认证...')
      await userStore.initAuth()
      console.log('认证初始化完成:', {
        hasUser: !!userStore.user,
        isAuthenticated: userStore.isAuthenticated
      })
    } catch (error) {
      console.error('认证初始化失败:', error)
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