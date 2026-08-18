#!/usr/bin/env node
/**
 * i18n key 一致性检查
 *
 * 背景：vue-i18n 在 key 缺失时既不报错也不告警，只会把 key 原样回显到界面上
 * （例如页面直接显示 "common.actions"）。这类问题只能靠人眼在页面上发现，
 * 极易遗漏。本脚本把这个检查自动化。
 *
 * 检查三件事：
 *   1. 源码里 $t('x.y') 用到、但语言包里不存在的 key（会导致界面回显 key 字面量）
 *   2. zh-cn 与 en 两份语言包之间互相缺失的 key
 *   3. 语言包里定义了、但源码中从未使用的 key（仅提示，不计为失败）
 *
 * 用法：
 *   node scripts/check-i18n.mjs            # 报告模式
 *   node scripts/check-i18n.mjs --strict   # 存在缺失 key 时以退出码 1 结束（供 CI 使用）
 *   node scripts/check-i18n.mjs --unused   # 额外列出未使用的 key
 */

import { readFileSync, writeFileSync, unlinkSync, existsSync, mkdirSync } from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { dirname, resolve, relative } from 'node:path'
import { globSync } from 'node:fs'
import { build } from 'esbuild'

const __dirname = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(__dirname, '..')
const SRC = resolve(ROOT, 'src')
const LOCALES = resolve(SRC, 'locales/lang')
const TMP = resolve(ROOT, 'node_modules/.cache/i18n-check')

const args = process.argv.slice(2)
const STRICT = args.includes('--strict')
const SHOW_UNUSED = args.includes('--unused')

/** 把嵌套对象拍平成 'a.b.c' 形式的 key 集合 */
function flatten(obj, prefix = '', out = new Set()) {
  for (const [k, v] of Object.entries(obj || {})) {
    const key = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === 'object' && !Array.isArray(v)) {
      flatten(v, key, out)
    } else {
      out.add(key)
    }
  }
  return out
}

/**
 * 语言包源码是 ESM，而 package.json 未声明 type:module，
 * 直接 import .js 会被 node 当作 CJS 解析而失败。
 * 这里先用 esbuild 打包成单个 .mjs（element-plus 的语言包与本项目 key 无关，标记为 external）。
 */
async function loadLocale(lang) {
  if (!existsSync(TMP)) mkdirSync(TMP, { recursive: true })
  const entry = resolve(LOCALES, lang, 'index.js')
  const outfile = resolve(TMP, `${lang}.mjs`)
  await build({
    entryPoints: [entry],
    outfile,
    bundle: true,
    format: 'esm',
    platform: 'neutral',
    logLevel: 'silent',
    external: ['element-plus', 'element-plus/*'],
  })
  const mod = await import(pathToFileURL(outfile).href + `?t=${Date.now()}`)
  return mod.default
}

/** 收集所有待扫描的源码文件 */
function collectSourceFiles() {
  const files = globSync('**/*.{vue,js,ts}', { cwd: SRC })
  return files
    .filter((f) => !f.startsWith('locales/'))
    .map((f) => resolve(SRC, f))
}

/**
 * 提取源码中的 i18n key。
 *
 * 覆盖 $t('x') / t('x') / i18n.global.t('x') / te('x') / tc('x')，单双引号皆可。
 * 刻意不匹配模板字符串与变量拼接（如 t(`a.${x}`)）——这类动态 key 无法静态判定，
 * 强行匹配只会产生噪音。
 */
const KEY_CALL = /(?:\$t|\bt|\bte|\btc|global\.t)\(\s*(['"])([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\1/g
/** 动态 key：用于提示人工复核，不计入缺失 */
const DYNAMIC_CALL = /(?:\$t|\bt)\(\s*[`]/g

function extractKeys(files) {
  const used = new Map() // key -> Set<file:line>
  const dynamic = [] // 动态拼接的调用点
  for (const file of files) {
    const text = readFileSync(file, 'utf8')
    const rel = relative(ROOT, file).replace(/\\/g, '/')

    KEY_CALL.lastIndex = 0
    let m
    while ((m = KEY_CALL.exec(text)) !== null) {
      const key = m[2]
      const line = text.slice(0, m.index).split('\n').length
      if (!used.has(key)) used.set(key, new Set())
      used.get(key).add(`${rel}:${line}`)
    }

    DYNAMIC_CALL.lastIndex = 0
    while ((m = DYNAMIC_CALL.exec(text)) !== null) {
      const line = text.slice(0, m.index).split('\n').length
      dynamic.push(`${rel}:${line}`)
    }
  }
  return { used, dynamic }
}

/**
 * key 命中判定。
 *
 * 需要考虑父级命中的情况：语言包里若存在 `a.b` 且其值为对象，
 * 源码用 t('a.b') 取整个对象通常是误用；但 t('a.b.c') 命中叶子才算正常。
 * 这里直接用叶子 key 集合判断，父级不算命中。
 */
function report(zh, en, used, dynamic) {
  const zhKeys = flatten(zh)
  const enKeys = flatten(en)

  const missingBoth = []
  const missingZh = []
  const missingEn = []

  for (const [key, locs] of used) {
    const inZh = zhKeys.has(key)
    const inEn = enKeys.has(key)
    if (!inZh && !inEn) missingBoth.push([key, locs])
    else if (!inZh) missingZh.push([key, locs])
    else if (!inEn) missingEn.push([key, locs])
  }

  // 两份语言包互相之间的差异（与源码是否使用无关）
  const onlyInZh = [...zhKeys].filter((k) => !enKeys.has(k))
  const onlyInEn = [...enKeys].filter((k) => !zhKeys.has(k))

  const sortByKey = (a, b) => a[0].localeCompare(b[0])
  missingBoth.sort(sortByKey)
  missingZh.sort(sortByKey)
  missingEn.sort(sortByKey)

  const line = '─'.repeat(72)
  console.log(`\n${line}`)
  console.log('  i18n key 一致性检查')
  console.log(line)
  console.log(`  语言包 key 数量：zh-cn ${zhKeys.size} / en ${enKeys.size}`)
  console.log(`  源码引用 key 数量：${used.size}`)
  if (dynamic.length) {
    console.log(`  动态拼接调用：${dynamic.length} 处（无法静态校验，需人工确认）`)
  }

  const section = (title, rows, hint) => {
    console.log(`\n${line}`)
    console.log(`  ${title}：${rows.length}`)
    if (hint && rows.length) console.log(`  ${hint}`)
    console.log(line)
    if (!rows.length) {
      console.log('  （无）')
      return
    }
    for (const [key, locs] of rows) {
      const list = [...locs]
      const shown = list.slice(0, 3).join(', ')
      const more = list.length > 3 ? ` …等 ${list.length} 处` : ''
      console.log(`  ✗ ${key}`)
      console.log(`      ${shown}${more}`)
    }
  }

  section(
    '源码使用但两份语言包都缺失',
    missingBoth,
    '↑ 这些会直接在界面上回显 key 字面量'
  )
  section('源码使用但 zh-cn 缺失', missingZh)
  section('源码使用但 en 缺失', missingEn)

  console.log(`\n${line}`)
  console.log(`  语言包互相缺失：zh-cn 独有 ${onlyInZh.length} / en 独有 ${onlyInEn.length}`)
  console.log(line)
  const preview = (arr, label) => {
    if (!arr.length) return
    console.log(`  【仅 ${label} 存在】`)
    arr.slice(0, 30).forEach((k) => console.log(`      ${k}`))
    if (arr.length > 30) console.log(`      …还有 ${arr.length - 30} 个`)
  }
  preview(onlyInZh, 'zh-cn')
  preview(onlyInEn, 'en')

  if (SHOW_UNUSED) {
    const unused = [...zhKeys].filter((k) => !used.has(k))
    console.log(`\n${line}`)
    console.log(`  语言包中定义但源码未引用：${unused.length}`)
    console.log('  （可能通过动态 key 使用，删除前请确认）')
    console.log(line)
    unused.slice(0, 80).forEach((k) => console.log(`      ${k}`))
    if (unused.length > 80) console.log(`      …还有 ${unused.length - 80} 个`)
  }

  const failCount = missingBoth.length + missingZh.length + missingEn.length
  console.log(`\n${line}`)
  if (failCount === 0) {
    console.log('  ✓ 源码引用的 key 全部存在于两份语言包中')
  } else {
    console.log(`  ✗ 共 ${failCount} 个 key 存在缺失`)
  }
  console.log(`${line}\n`)

  return { failCount, missingBoth, missingZh, missingEn, onlyInZh, onlyInEn }
}

async function main() {
  const [zh, en] = await Promise.all([loadLocale('zh-cn'), loadLocale('en')])
  const files = collectSourceFiles()
  const { used, dynamic } = extractKeys(files)
  const result = report(zh, en, used, dynamic)

  // 输出机器可读结果，便于后续脚本消费
  const jsonPath = resolve(TMP, 'report.json')
  writeFileSync(
    jsonPath,
    JSON.stringify(
      {
        missingBoth: result.missingBoth.map(([k, v]) => ({ key: k, locations: [...v] })),
        missingZh: result.missingZh.map(([k, v]) => ({ key: k, locations: [...v] })),
        missingEn: result.missingEn.map(([k, v]) => ({ key: k, locations: [...v] })),
        onlyInZh: result.onlyInZh,
        onlyInEn: result.onlyInEn,
      },
      null,
      2
    ),
    'utf8'
  )
  console.log(`  详细结果：${relative(ROOT, jsonPath).replace(/\\/g, '/')}\n`)

  if (STRICT && result.failCount > 0) process.exit(1)
}

main().catch((e) => {
  console.error('检查失败：', e)
  process.exit(2)
})
