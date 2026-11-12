// 漏洞白名单「忽略原因」选择器（列表页与详情页共用）
//
// ⚠️ 历史缺陷：两处都在用 `ElMessageBox.prompt(..., { inputOptions: [...] })` 想做下拉，
// 但 **Element Plus 2.13.1 并不支持 `inputOptions`**（只有 inputType / inputPlaceholder /
// inputPattern / inputValidator）。于是它一直渲染成一个**纯文本框**：
// 默认值 `false_positive` 能提交成功，但用户一旦按界面提示填中文（"误报"）就会被后端
// 以「非法的原因值」400 拒掉。
//
// 这里改成「编号选择 + 校验 + 映射」：不依赖不存在的 API，也不给用户手打枚举值的机会。
import { ElMessageBox } from 'element-plus'

export const REASON_CHOICES = [
  { key: 'false_positive', label: '误报' },
  { key: 'accepted', label: '风险已接受' },
  { key: 'fixed', label: '已修复' }
]

const KEYS = REASON_CHOICES.map((c) => c.key)

/**
 * 弹窗询问忽略原因。
 * @returns {Promise<string|null>} 后端接受的 reason 枚举值；用户取消时返回 null
 */
export async function askIgnoreReason() {
  const menu = REASON_CHOICES.map((c, i) => `${i + 1}. ${c.label}`).join('　')
  try {
    const { value } = await ElMessageBox.prompt(menu, '加入白名单', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputValue: '1',
      inputValidator: (v) => /^[123]$/.test(String(v ?? '').trim()) || '请填 1 / 2 / 3'
    })
    const idx = parseInt(String(value).trim(), 10) - 1
    return KEYS[idx] || null
  } catch (e) {
    return null // 取消
  }
}

/**
 * 弹窗询问白名单有效期。
 * @returns {Promise<{cancelled: boolean, expiresAt: string|null}>}
 *          留空或 0 = 长期有效（后端 expires_at 到期后不再压制漏洞）
 */
export async function askIgnoreExpiry() {
  try {
    const { value } = await ElMessageBox.prompt(
      '有效期天数（留空或 0 = 长期有效）', '白名单有效期',
      { confirmButtonText: '确定', cancelButtonText: '取消', inputValue: '' }
    )
    const n = parseInt(String(value ?? '').trim(), 10)
    if (!Number.isFinite(n) || n <= 0) return { cancelled: false, expiresAt: null }
    return { cancelled: false, expiresAt: new Date(Date.now() + n * 86400000).toISOString() }
  } catch (e) {
    // 取消有效期这一步 = 采用长期有效，而不是放弃整个加白动作（原因那一步才是真取消）
    return { cancelled: false, expiresAt: null }
  }
}
