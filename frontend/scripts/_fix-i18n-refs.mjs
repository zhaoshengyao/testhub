/**
 * 一次性脚本：把源码中指向"不存在的嵌套 key"的 i18n 调用，
 * 改为指向语言包中已存在的等价 key。
 *
 * 背景：语言包里早已有完整中英文案（扁平命名，如 messages.saveSuccess），
 * 但源码曾被改成嵌套风格（save.success）且语言包未同步，导致界面回显 key 字面量。
 * 这里以语言包为准回归，避免同一句话维护两份文案。
 *
 * 另外 testCase.run / testCase.runMode 在语言包中已是字符串，
 * 无法同时作为对象容纳 run.start / runMode.headless，此冲突一并消除。
 */
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')

const P = 'uiAutomation.testCase.'
const M = 'uiAutomation.testCase.messages.'

/** 旧 key -> 语言包中已存在的等价 key */
const MAP = {
  // 保存
  [`${P}save.success`]: `${M}saveSuccess`,
  [`${P}save.failed`]: `${M}saveFailed`,
  // 执行
  [`${P}run.start`]: `${M}startExecution`,
  [`${P}run.success`]: `${M}executionSuccess`,
  [`${P}run.failed`]: `${M}executionFailed`,
  [`${P}run.failedWithMessage`]: `${M}executionFailedWithMessage`, // 新增，带 {message}
  [`${P}runMode.headless`]: `${P}headlessMode`,
  [`${P}runMode.headed`]: `${P}headedMode`,
  // 删除
  [`${P}delete.confirm`]: `${M}deleteConfirm`,
  [`${P}delete.title`]: `${M}confirmDelete`,
  [`${P}delete.success`]: `${M}deleteSuccess`,
  // 复制
  [`${P}copy.confirm`]: `${M}copyConfirm`,
  [`${P}copy.title`]: `${M}confirmCopy`,
  [`${P}copy.success`]: `${M}copySuccess`,
  // 表单 / 增改
  [`${P}form.nameRequired`]: `${M}enterCaseName`,
  [`${P}create.success`]: `${M}createSuccess`,
  [`${P}update.success`]: `${M}updateSuccess`,
}

// actionType.* 与 actionText.* 两套映射语义一致，统一指向已有的 actionXxx
for (const a of ['click', 'fill', 'getText', 'waitFor', 'hover', 'scroll', 'screenshot', 'assert', 'wait']) {
  const flat = `${P}action${a[0].toUpperCase()}${a.slice(1)}`
  MAP[`${P}actionType.${a}`] = flat
  MAP[`${P}actionText.${a}`] = flat
}

const FILES = ['src/views/ui-automation/test-cases/TestCaseManager.vue']

let total = 0
for (const rel of FILES) {
  const file = resolve(ROOT, rel)
  let text = readFileSync(file, 'utf8')
  let n = 0
  for (const [oldKey, newKey] of Object.entries(MAP)) {
    // 只替换被引号包裹的完整 key，避免误伤前缀相同的其它 key
    for (const q of ["'", '"']) {
      const needle = `${q}${oldKey}${q}`
      const parts = text.split(needle)
      if (parts.length > 1) {
        n += parts.length - 1
        text = parts.join(`${q}${newKey}${q}`)
      }
    }
  }
  writeFileSync(file, text, 'utf8')
  console.log(`${rel}: 替换 ${n} 处`)
  total += n
}
console.log(`合计 ${total} 处`)
