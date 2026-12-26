import type { Mark, MarkSnapshot } from './store'

export const FAVORITES_PATH = 'data/favorites.json'
const REPO = 'https://api.github.com/repos/fdchen24/daily-ai-insight'
const FILE = `${REPO}/contents/${FAVORITES_PATH}`
const BRANCH = 'data'

// 旧版收藏只有 favorite_at。用独立的取消时间让离线设备也能识别删除。
export function newerFavorite(a: Mark, b: Mark): Mark {
  const time = (m: Mark) => Date.parse(m.favorite_at || m.favorite_removed_at || '') || 0
  const delta = time(b) - time(a)
  return delta > 0 || (delta === 0 && b.favorite_removed_at && a.favorite_at) ? b : a
}

function invalid(): never {
  throw new Error('收藏数据格式异常，已停止同步，请检查 JSON。')
}

// 仅允许这些字段进入公开仓库。已读、进度、任意导入字段和取消前的快照均不上传。
function favorite(mark: Mark): Mark {
  if (!mark || typeof mark.id !== 'string' || !mark.id) invalid()
  const { id, favorite_at, favorite_removed_at, snapshot } = mark
  const at = favorite_at || favorite_removed_at
  if (typeof at !== 'string' || !Number.isFinite(Date.parse(at)) ||
      (favorite_at && favorite_removed_at)) invalid()
  if (!favorite_at) return { id, favorite_at: null, favorite_removed_at: at }
  if (!snapshot) return { id, favorite_at }
  const { title, title_zh, type, announce_date } = snapshot
  if (typeof title !== 'string' || (title_zh != null && typeof title_zh !== 'string') ||
      !['frontier', 'survey', 'classic', 'github'].includes(type) ||
      (announce_date != null && (typeof announce_date !== 'string' ||
        !/^\d{4}-\d{2}-\d{2}$/.test(announce_date)))) invalid()
  const clean: MarkSnapshot = { title, type }
  if (title_zh) clean.title_zh = title_zh
  if (announce_date) clean.announce_date = announce_date
  return { id, favorite_at, snapshot: clean }
}

function parseFile(content: string): Mark[] {
  const bytes = Uint8Array.from(atob(content), (ch) => ch.charCodeAt(0))
  const json = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
  if (json?.app !== 'daily-ai-insight' || json.version !== 1 || !Array.isArray(json.marks)) invalid()
  const marks: Mark[] = json.marks.map(favorite)
  if (new Set(marks.map((m) => m.id)).size !== marks.length) invalid()
  return marks
}

function encodeFile(marks: Mark[]): string {
  const json = JSON.stringify({
    app: 'daily-ai-insight', version: 1, exported_at: new Date().toISOString(), marks,
  }, null, 2) + '\n'
  const bytes = new TextEncoder().encode(json)
  let binary = ''
  for (let i = 0; i < bytes.length; i += 8192) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 8192))
  }
  return btoa(binary)
}

function check(response: Response) {
  if (response.ok) return
  if (response.status === 401) throw new Error('令牌无效或已过期，请重新连接。')
  if (response.status === 403 || response.status === 404)
    throw new Error('请检查令牌对该仓库的 Contents 读写权限和 GitHub 请求额度。')
  throw new Error(`GitHub 请求失败（${response.status}），请稍后重试。`)
}

// 每次都读取最新内容和文件 SHA。并发写入时重新合并，不能直接重发旧的 PUT。
export async function syncFavorites(
  token: string, local: Mark[], signal: AbortSignal,
): Promise<Mark[]> {
  const headers = { Accept: 'application/vnd.github+json', Authorization: `Bearer ${token}` }
  const request = (url: string, body?: string) => fetch(url, {
    method: body ? 'PUT' : 'GET', body, signal, cache: 'no-store', redirect: 'error',
    headers: body ? { ...headers, 'Content-Type': 'application/json' } : headers,
  })
  for (let attempt = 0; attempt < 3; attempt++) {
    const response = await request(`${FILE}?ref=${BRANCH}`)
    let sha: string | undefined
    let remote: Mark[] = []
    if (response.status !== 404) {
      check(response)
      let file = await response.json()
      if (file?.type !== 'file' || typeof file.sha !== 'string' || !file.sha) invalid()
      sha = file.sha
      // 超过 1 MB 时 Contents API 只给 SHA，按同一版本读取 blob。
      if (file.encoding === 'none') {
        const blob = await request(`${REPO}/git/blobs/${encodeURIComponent(file.sha)}`)
        check(blob)
        file = await blob.json()
      }
      if (file.encoding !== 'base64' || typeof file.content !== 'string') invalid()
      remote = parseFile(file.content)
    }
    const merged = new Map(remote.map((m) => [m.id, m]))
    let changed = !sha
    for (const mark of local) {
      const old = merged.get(mark.id)
      if (!mark.favorite_at && !(old && mark.favorite_removed_at)) continue
      const next = favorite(mark)
      if (!old || newerFavorite(old, next) === next) {
        merged.set(mark.id, next)
        changed = true
      }
    }
    const marks = Array.from(merged.values())
    if (!changed) return marks
    const saved = await request(FILE, JSON.stringify({
      branch: BRANCH, sha, message: 'sync: update favorites', content: encodeFile(marks),
    }))
    if (saved.status === 409 || (!sha && saved.status === 422)) continue
    check(saved)
    return marks
  }
  throw new Error('多台设备同时更新了收藏，请重新同步。')
}
