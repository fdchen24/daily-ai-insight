import { syncFavorites } from './favorites.ts'
import { allMarks, applyCloudFavorites, onFavoriteChange } from './store.ts'

const KEY = 'daily-ai-insight:github-token'
type Status = { enabled: boolean; busy: boolean; error?: string; syncedAt?: Date }
let status: Status = { enabled: false, busy: false }
const listeners = new Set<() => void>()
export const getSyncStatus = () => status
export function subscribeSync(fn: () => void) {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}
function update(next: Status) {
  status = next
  listeners.forEach((fn) => fn())
}

let token = ''
let active: AbortController | undefined
let pending = false
let timer: number | undefined

export async function syncNow() {
  if (!token) return
  window.clearTimeout(timer)
  if (active) {
    pending = true
    return
  }
  const controller = new AbortController()
  active = controller
  const timeout = window.setTimeout(() => controller.abort(), 30000)
  update({ enabled: true, busy: true })
  try {
    const local = Object.values(await allMarks())
    if (controller.signal.aborted) throw new Error('已取消')
    const marks = await syncFavorites(token, local, controller.signal)
    if (controller.signal.aborted) throw new Error('已取消')
    await applyCloudFavorites(marks)
    if (active === controller) update({ enabled: true, busy: false, syncedAt: new Date() })
  } catch (err) {
    if (active !== controller) return
    const error = controller.signal.aborted ? '同步超时，请稍后重试。'
      : err instanceof TypeError ? '暂时无法连接 GitHub，联网后会重试。'
      : err instanceof SyntaxError ? '收藏 JSON 无法解析，已停止同步。'
      : err instanceof Error ? err.message : '同步失败，请重试。'
    update({ enabled: true, busy: false, error })
  } finally {
    window.clearTimeout(timeout)
    if (active === controller) {
      active = undefined
      if (pending) {
        pending = false
        void syncNow()
      }
    }
  }
}

function stop() {
  window.clearTimeout(timer)
  active?.abort()
  active = undefined
  pending = false
  token = ''
}

export function configureSync(value: string, remember = false) {
  stop()
  try {
    sessionStorage.removeItem(KEY)
    localStorage.removeItem(KEY)
    if (value) (remember ? localStorage : sessionStorage).setItem(KEY, value)
  } catch {
    update({ enabled: false, busy: false, error: '浏览器阻止了存储，请检查站点权限。' })
    return
  }
  token = value
  if (token) void syncNow()
  else update({ enabled: false, busy: false })
}

export function startFavoriteSync() {
  const restore = () => {
    stop()
    try {
      token = sessionStorage.getItem(KEY) || localStorage.getItem(KEY) || ''
    } catch { /* 禁用 Web Storage 时保留本机模式 */ }
    if (token) void syncNow()
    else update({ enabled: false, busy: false })
  }
  const refresh = () => {
    if (document.visibilityState === 'visible') void syncNow()
  }
  const storage = (event: StorageEvent) => {
    if (event.key === KEY || event.key === null) restore()
  }
  const unsubscribe = onFavoriteChange(() => {
    if (!token) return
    window.clearTimeout(timer)
    timer = window.setTimeout(syncNow, 500)
  })
  restore()
  window.addEventListener('storage', storage)
  window.addEventListener('online', refresh)
  document.addEventListener('visibilitychange', refresh)
  const interval = window.setInterval(refresh, 120000)
  return () => {
    stop()
    unsubscribe()
    window.clearInterval(interval)
    window.removeEventListener('storage', storage)
    window.removeEventListener('online', refresh)
    document.removeEventListener('visibilitychange', refresh)
  }
}
