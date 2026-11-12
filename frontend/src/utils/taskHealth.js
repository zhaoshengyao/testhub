/**
 * 长任务健康判据（R14 静默堆积 / R15 僵尸任务）。
 *
 * 后端已把「是否真的卡死」落库（`mark_zombie_runs` 会改判为 failed），
 * 前端只负责**显式提示**：让用户不必等后端兜底就知道"点了没反应"。
 * 判据全部在前端按时间计算，不引入新接口、不引入新定时器（复用各页已有的轮询）。
 */

/** pending 超过该时长仍未开始 → 视为未被 worker 领取 */
export const PENDING_STALE_MS = 3 * 60 * 1000
/** running 心跳超过该时长未刷新 → 视为任务可能已中断 */
export const HEARTBEAT_STALE_MS = 10 * 60 * 1000

/** 距离给定时间过了多少分钟（无效输入返回 null） */
function minutesSince(iso, now) {
  if (!iso) return null
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return null
  return Math.max(0, Math.floor((now - t) / 60000))
}

/**
 * pending 但迟迟没被 worker 领取 —— 最常见的"点了没反应还不知道为什么"。
 * @returns {number|null} 已等待分钟数；不满足条件返回 null
 */
export function stalePendingMinutes(row, now = Date.now()) {
  if (!row || row.status !== 'pending') return null
  const waited = minutesSince(row.created_at, now)
  return waited !== null && waited * 60000 >= PENDING_STALE_MS ? waited : null
}

/**
 * running 但心跳停了 —— 任务可能已中断（worker 崩溃 / 被强杀 / 机器重启）。
 * @returns {number|null} 无心跳分钟数；不满足条件返回 null
 */
export function staleHeartbeatMinutes(row, now = Date.now()) {
  if (!row || row.status !== 'running' || !row.last_heartbeat) return null
  const gap = minutesSince(row.last_heartbeat, now)
  return gap !== null && gap * 60000 >= HEARTBEAT_STALE_MS ? gap : null
}

export const PENDING_HINT =
  '未被 worker 领取：请确认 longrun worker 已启动（start_dev.bat status）'

export const heartbeatHint = (min) => `已 ${min} 分钟无心跳，任务可能已中断`
