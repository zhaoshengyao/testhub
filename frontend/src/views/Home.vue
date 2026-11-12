<template>
  <div class="home-container">
    <div class="content-wrapper">
      <div class="header-actions">
        <el-dropdown @command="handleLanguageChange" class="language-dropdown">
          <span class="el-dropdown-link">
            <span class="language-icon">{{ currentLanguage === 'zh-cn' ? '🇨🇳' : '🇺🇸' }}</span>
            <span class="language-text">{{ $t('home.language.current') }}</span>
            <el-icon class="el-icon--right"><arrow-down /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="zh-cn" :disabled="currentLanguage === 'zh-cn'">
                <span class="dropdown-flag">🇨🇳</span> {{ $t('home.language.zhCN') }}
              </el-dropdown-item>
              <el-dropdown-item command="en" :disabled="currentLanguage === 'en'">
                <span class="dropdown-flag">🇺🇸</span> {{ $t('home.language.en') }}
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>

        <el-dropdown @command="handleCommand">
          <span class="el-dropdown-link">
            <el-avatar :size="32" :icon="UserFilled" />
            <span class="username">{{ userStore.user?.username || $t('home.user') }}</span>
            <el-icon class="el-icon--right"><arrow-down /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="logout">{{ $t('home.logout') }}</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
      <h1 class="main-title">{{ $t('home.title') }}</h1>
      <p class="subtitle">{{ $t('home.subtitle') }}</p>

      <div class="cards-container">
        <!-- 第一行 -->
        <!-- 智能测试用例 -->
        <div class="nav-card" @click="handleNavigate('ai')" role="button" tabindex="0">
          <div class="card-icon ai-icon">
            <el-icon><MagicStick /></el-icon>
          </div>
          <h3>{{ $t('home.aiCaseGeneration') }}</h3>
          <p>{{ $t('home.aiCaseGenerationDesc') }}</p>
        </div>

        <!-- AI 探索测试（已合并 AI 测试流水线入口） -->
        <div class="nav-card" @click="handleNavigate('ai-intelligent')" role="button" tabindex="0">
          <div class="card-icon ai-intelligent-icon">
            <el-icon><Cpu /></el-icon>
          </div>
          <h3>{{ $t('menu.aiIntelligentTesting') }}</h3>
          <p>{{ $t('home.aiIntelligentModeDesc') }}</p>
        </div>

        <!-- AI助手 -->
        <div class="nav-card" @click="handleNavigate('assistant')" role="button" tabindex="0">
          <div class="card-icon assistant-icon">
            <el-icon><ChatDotRound /></el-icon>
          </div>
          <h3>{{ $t('home.aiEvaluator') }}</h3>
          <p>{{ $t('home.aiEvaluatorDesc') }}</p>
        </div>

        <!-- 用例与缺陷管理 -->
        <div class="nav-card" @click="handleNavigate('testcases')" role="button" tabindex="0">
          <div class="card-icon testcase-icon">
            <el-icon><Document /></el-icon>
          </div>
          <h3>{{ $t('home.testCaseAndDefectManagement') }}</h3>
          <p>{{ $t('home.testCaseAndDefectManagementDesc') }}</p>
        </div>

        <!-- 配置中心 -->
        <div class="nav-card" @click="handleNavigate('config')" role="button" tabindex="0">
          <div class="card-icon config-icon">
            <el-icon><Setting /></el-icon>
          </div>
          <h3>{{ $t('home.configCenter') }}</h3>
          <p>{{ $t('home.configCenterDesc') }}</p>
        </div>

        <!-- 第二行 -->
        <!-- 接口测试 -->
        <div class="nav-card" @click="handleNavigate('api')" role="button" tabindex="0">
          <div class="card-icon api-icon">
            <el-icon><Link /></el-icon>
          </div>
          <h3>{{ $t('home.apiTesting') }}</h3>
          <p>{{ $t('home.apiTestingDesc') }}</p>
        </div>

        <!-- UI自动化测试 -->
        <div class="nav-card" @click="handleNavigate('ui')" role="button" tabindex="0">
          <div class="card-icon ui-icon">
            <el-icon><Monitor /></el-icon>
          </div>
          <h3>{{ $t('home.uiAutomation') }}</h3>
          <p>{{ $t('home.uiAutomationDesc') }}</p>
        </div>

        <!-- APP自动化测试 -->
        <div class="nav-card" @click="handleNavigate('app')" role="button" tabindex="0">
          <div class="card-icon app-icon">
            <el-icon><Cellphone /></el-icon>
          </div>
          <h3>{{ $t('home.appAutomation') }}</h3>
          <p>{{ $t('home.appAutomationDesc') }}</p>
        </div>

        <!-- Mock服务器 -->
        <div class="nav-card" @click="handleNavigate('mock-server')" role="button" tabindex="0">
          <div class="card-icon mock-icon">
            <el-icon><Connection /></el-icon>
          </div>
          <h3>{{ $t('home.mockServer') }}</h3>
          <p>{{ $t('home.mockServerDesc') }}</p>
        </div>

        <!-- 数据工厂 -->
        <div class="nav-card" @click="handleNavigate('data')" role="button" tabindex="0">
          <div class="card-icon data-icon">
            <el-icon><DataLine /></el-icon>
          </div>
          <h3>{{ $t('home.dataFactory') }}</h3>
          <p>{{ $t('home.dataFactoryDesc') }}</p>
        </div>

        <!-- 性能测试 -->
        <div class="nav-card" @click="handleNavigate('perf')" role="button" tabindex="0">
          <div class="card-icon perf-icon">
            <el-icon><Odometer /></el-icon>
          </div>
          <h3>{{ $t('home.perfTesting') }}</h3>
          <p>{{ $t('home.perfTestingDesc') }}</p>
        </div>

        <!-- 安全扫描 -->
        <div class="nav-card" @click="handleNavigate('security')" role="button" tabindex="0">
          <div class="card-icon security-icon">
            <el-icon><WarningFilled /></el-icon>
          </div>
          <h3>{{ $t('home.securityTesting') }}</h3>
          <p>{{ $t('home.securityTestingDesc') }}</p>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useUserStore } from '@/stores/user'
import { useAppStore } from '@/stores/app'
import { ElMessage, ElMessageBox } from 'element-plus'
import { MagicStick, Link, Monitor, DataLine, Cpu, Setting, ChatDotRound, UserFilled, ArrowDown, Cellphone, Document, Connection, Odometer, WarningFilled } from '@element-plus/icons-vue'

const router = useRouter()
const { t } = useI18n()
const userStore = useUserStore()
const appStore = useAppStore()

// 当前语言
const currentLanguage = computed(() => appStore.language)

// 语言切换（无刷新）
const handleLanguageChange = (lang) => {
  appStore.setLanguage(lang)
}

const handleCommand = (command) => {
  if (command === 'logout') {
    handleLogout()
  }
}

const handleLogout = () => {
  ElMessageBox.confirm(t('home.logoutConfirm'), t('common.tips'), {
    confirmButtonText: t('common.confirm'),
    cancelButtonText: t('common.cancel'),
    type: 'warning'
  }).then(() => {
    userStore.logout()
    router.push('/login')
    ElMessage.success(t('home.logoutSuccess'))
  }).catch(() => {})
}

const handleNavigate = (type) => {
  const routes = {
    'ai': '/ai-generation/requirement-analysis',
    'testcases': '/testcases/list',
    'api': '/api-testing/dashboard',
    'ui': '/ui-automation/dashboard',
    'app': '/app-automation/dashboard',
    'ai-intelligent': '/ai-intelligent-mode/testing',
    'assistant': '/assistant/chat',
    'config': '/configuration/ai-model',
    'data': '/data-factory',
    'mock-server': '/projects?category=mock',
    'perf': '/perf-testing/scenarios',
    'security': '/security-testing/tasks'
  }

  if (routes[type]) {
    const routeData = router.resolve({ path: routes[type] })
    window.open(routeData.href, '_blank', 'noopener')
  }
}
</script>

<style scoped lang="scss">
.home-container {
  min-height: 100vh;
  background: linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%);
  display: flex;
  justify-content: center;
  align-items: center;
  padding: 20px;
}

.content-wrapper {
  text-align: center;
  max-width: 1500px;
  width: 100%;
  position: relative;
}

.header-actions {
  position: absolute;
  top: 0;
  right: 0;
  padding: 10px;
  display: flex;
  align-items: center;
  gap: 20px;

  .language-dropdown {
    .el-dropdown-link {
      display: flex;
      align-items: center;
      cursor: pointer;
      color: #5e6d82;
      transition: color 0.3s;
      outline: none;

      &:focus {
        outline: none;
      }

      .language-icon {
        font-size: 18px;
        margin-right: 5px;
        line-height: 1;
      }

      .language-text {
        margin: 0 5px;
        font-size: 14px;
      }

      &:hover {
        color: #409eff;
      }
    }
  }

  .el-dropdown-link {
    display: flex;
    align-items: center;
    cursor: pointer;
    color: #5e6d82;
    transition: color 0.3s;
    outline: none;

    &:focus {
      outline: none;
    }

    .username {
      margin: 0 8px;
      font-size: 14px;
    }

    &:hover {
      color: #409eff;
    }
  }
}

.dropdown-flag {
  font-size: 16px;
  margin-right: 5px;
}

.main-title {
  font-size: 3.5rem;
  color: #2c3e50;
  margin-bottom: 1rem;
  font-weight: 700;
  letter-spacing: 2px;
}

.subtitle {
  font-size: 1.5rem;
  color: #5e6d82;
  margin-bottom: 4rem;
}

.cards-container {
  display: grid;
  /* 大屏一行展示五个入口；窄屏由下方媒体查询降级为自动流式布局 */
  grid-template-columns: repeat(5, 1fr);
  gap: 28px;
  padding: 16px;
}

.nav-card {
  background: rgba(255, 255, 255, 0.9);
  border-radius: 16px;
  padding: 40px 20px;
  cursor: pointer;
  transition: all 0.3s ease;
  box-shadow: 0 4px 6px rgba(0, 0, 0, 0.05);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  /* 关键：必须用固定 height 而非 min-height——卡片内容本身约 280px 会撑过 min-height，
     导致 min-height 形同虚设、卡片高度仍由内容决定而不齐。固定 height + 标题单行
     + 描述限 2 行 + 内容垂直居中，保证 10 个卡片尺寸完全一致 */
  height: 320px;
  box-sizing: border-box;
  /* 防止 grid 子元素因内容 min-content 把所在列撑宽：默认 grid item min-width:auto
     会被内容拉大，导致“中间列更宽”。min-width:0 让 1fr 等分真正生效 */
  min-width: 0;
  padding: 48px 24px;

  &:hover {
    transform: translateY(-10px);
    box-shadow: 0 20px 30px rgba(0, 0, 0, 0.1);
    background: #fff;
  }

  h3 {
    font-size: 1.6rem;
    color: #2c3e50;
    margin: 24px 0 12px;
    line-height: 1.5;
    /* 标题强制单行：过长 ellipsis，不换行不撑高 */
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 100%;
  }

  p {
    color: #7f8c8d;
    line-height: 1.5;
    margin: 0;
    font-size: 1rem;
    /* 描述固定 2 行：再多就 ellipsis，避免单卡片异常撑高 */
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
}

.card-icon {
  width: 96px;
  height: 96px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 48px;
  margin-bottom: 12px;
  transition: all 0.3s ease;

  &.ai-icon {
    background: #e8f4ff;
    color: #409eff;
  }

  &.testcase-icon {
    background: #f6ffed;
    color: #52c41a;
  }

  &.api-icon {
    background: #f0f9eb;
    color: #67c23a;
  }

  &.ui-icon {
    background: #fdf6ec;
    color: #e6a23c;
  }

  &.data-icon {
    background: #e8f4ff;
    color: #409eff;
  }

  &.app-icon {
    background: #f9f0ff;
    color: #722ed1;
  }

  &.ai-intelligent-icon {
    background: #f0f5ff;
    color: #2f54eb;
  }

  &.config-icon {
    background: #e6fffb;
    color: #13c2c2;
  }

  &.assistant-icon {
    background: #fff7e6;
    color: #fa8c16;
  }

  &.mock-icon {
    background: #fde2e2;
    color: #f5222d;
  }

  &.perf-icon {
    background: #f3e5f5;
    color: #7b1fa2;
  }

  &.security-icon {
    background: #fef0f0;
    color: #f56c6c;
  }
}

.nav-card:hover .card-icon {
  transform: scale(1.1);
}

@media screen and (max-width: 1920px) {
  .main-title {
    font-size: 3.2rem;
  }
  
  .subtitle {
    font-size: 1.4rem;
  }
  
  .cards-container {
    gap: 28px;
    padding: 18px;
  }
}

@media screen and (max-width: 1600px) {
  .main-title {
    font-size: 3rem;
  }

  .subtitle {
    font-size: 1.3rem;
  }

  .cards-container {
    gap: 24px;
    padding: 16px;
    grid-template-columns: repeat(5, 1fr);
  }

  .nav-card {
    padding: 40px 20px;
    height: 300px;
  }
}

@media screen and (max-width: 1440px) {
  .main-title {
    font-size: 2.8rem;
  }

  .subtitle {
    font-size: 1.2rem;
  }

  .cards-container {
    gap: 22px;
    padding: 14px;
    grid-template-columns: repeat(5, 1fr);
  }

  .nav-card {
    padding: 36px 18px;
    height: 290px;

    h3 {
      font-size: 1.5rem;
    }
  }

  .card-icon {
    width: 80px;
    height: 80px;
    font-size: 40px;
  }
}

@media screen and (max-width: 1366px) {
  .main-title {
    font-size: 2.6rem;
  }

  .subtitle {
    font-size: 1.1rem;
  }

  .cards-container {
    gap: 20px;
    padding: 12px;
    grid-template-columns: repeat(5, 1fr);
  }

  .nav-card {
    padding: 34px 16px;
    height: 280px;

    h3 {
      font-size: 1.4rem;
    }
  }

  .card-icon {
    width: 72px;
    height: 72px;
    font-size: 36px;
  }
}

@media screen and (max-width: 1280px) {
  .main-title {
    font-size: 2.4rem;
  }

  .subtitle {
    font-size: 1rem;
  }

  .cards-container {
    gap: 18px;
    padding: 12px;
    grid-template-columns: repeat(5, 1fr);
  }

  .nav-card {
    padding: 36px 18px;
    height: 290px;

    h3 {
      font-size: 1.4rem;
    }
  }

  .card-icon {
    width: 76px;
    height: 76px;
    font-size: 38px;
  }
}

@media screen and (max-width: 1024px) {
  .home-container {
    padding: 15px;
  }

  .main-title {
    font-size: 2.2rem;
  }

  .subtitle {
    font-size: 1rem;
    margin-bottom: 3rem;
  }

  .cards-container {
    gap: 16px;
    padding: 10px;
    grid-template-columns: repeat(5, 1fr);
  }

  .nav-card {
    padding: 24px 12px;
    height: 240px;

    h3 {
      font-size: 1.2rem;
    }

    p {
      font-size: 0.9rem;
    }
  }

  .card-icon {
    width: 60px;
    height: 60px;
    font-size: 30px;
  }

  .header-actions {
    padding: 8px;
  }
}

@media screen and (max-width: 768px) {
  .home-container {
    padding: 10px;
  }

  .content-wrapper {
    max-width: 100%;
  }

  .main-title {
    font-size: 1.8rem;
    letter-spacing: 1px;
  }

  .subtitle {
    font-size: 0.9rem;
    margin-bottom: 2rem;
  }

  .cards-container {
    gap: 14px;
    padding: 8px;
    grid-template-columns: repeat(3, 1fr);
  }

  .nav-card {
    padding: 22px 10px;
    border-radius: 12px;
    height: 220px;

    h3 {
      font-size: 1.1rem;
      margin: 18px 0 10px;
    }

    p {
      font-size: 0.85rem;
      line-height: 1.4;
    }
  }

  .card-icon {
    width: 56px;
    height: 56px;
    font-size: 28px;
  }

  .header-actions {
    padding: 5px;

    .username {
      display: none;
    }
  }
}

@media screen and (max-width: 480px) {
  .home-container {
    padding: 8px;
  }

  .main-title {
    font-size: 1.5rem;
  }

  .subtitle {
    font-size: 0.8rem;
    margin-bottom: 1.5rem;
  }

  .cards-container {
    gap: 10px;
    padding: 6px;
    grid-template-columns: repeat(2, 1fr);
  }

  .nav-card {
    padding: 18px 8px;
    border-radius: 10px;
    height: 200px;

    h3 {
      font-size: 1rem;
      margin: 14px 0 8px;
    }

    p {
      font-size: 0.8rem;
      line-height: 1.3;
    }
  }

  .card-icon {
    width: 50px;
    height: 50px;
    font-size: 26px;
  }

  .header-actions {
    padding: 3px;
  }
}
</style>
