import { defineStore } from 'pinia'
import { ref } from 'vue'
import i18n from '@/locales'
import { safeLocalStorage } from '@/utils/storage'

export const useAppStore = defineStore('app', () => {
  // 状态：当前语言
  const language = ref(safeLocalStorage.getItem('app-lang') || 'zh-cn')

  // 状态：全局选中的环境 ID（跨页面共享）
  const globalEnvironmentId = ref(
    safeLocalStorage.getItem('global_environment_id')
      ? parseInt(safeLocalStorage.getItem('global_environment_id'))
      : null
  )

  // 动作：切换语言
  const setLanguage = (lang) => {
    language.value = lang
    i18n.global.locale.value = lang
    safeLocalStorage.setItem('app-lang', lang)
    document.querySelector('html')?.setAttribute('lang', lang)
  }

  // 动作：设置全局环境
  const setGlobalEnvironment = (envId) => {
    globalEnvironmentId.value = envId
    if (envId) {
      safeLocalStorage.setItem('global_environment_id', envId.toString())
    } else {
      safeLocalStorage.removeItem('global_environment_id')
    }
  }

  return { language, globalEnvironmentId, setLanguage, setGlobalEnvironment }
})
