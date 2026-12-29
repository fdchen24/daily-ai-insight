/** 收藏可跨设备同步。阅读记录只留在本机，所以仍提供完整备份和导出提醒。 */
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Link } from 'react-router-dom'
import { useListPosition } from '../lib/listState'
import { useMarks } from '../lib/hooks'
import { TYPE_LABEL } from '../lib/fields'
import { exportBackup, getMeta, importBackup, toggleFavorite, type MarkSnapshot } from '../lib/store'
import { FAVORITES_PATH } from '../lib/favorites'
import { configureSync, getSyncStatus, subscribeSync, syncNow } from '../lib/favoriteSync'
import { Empty, SectionTitle, StarButton } from '../components/ui'

const DAY = 24 * 60 * 60 * 1000

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'application/json' }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  URL.revokeObjectURL(url)
}

function FavoriteSync() {
  const { enabled, busy, error, syncedAt } = useSyncExternalStore(subscribeSync, getSyncStatus)
  const [showSetup, setShowSetup] = useState(false)
  const [remember, setRemember] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const button = 'rounded-full px-3 py-1.5 text-sm font-medium ring-1 ring-line hover:bg-raised'
  return (
    <section className="mt-3 rounded-xl border border-line bg-surface px-4 py-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">收藏云同步</h2>
        <span role="status" className="text-xs text-muted">
          {busy ? '正在同步…' : syncedAt ? `已同步 · ${syncedAt.toLocaleTimeString()}`
            : enabled ? '未同步' : '仅本机'}
        </span>
      </div>
      <p className="text-[13px] text-muted">GitHub · data 分支 · {FAVORITES_PATH}</p>
      {error && <p role="alert" className="mt-2 text-amber-800 dark:text-amber-200">{error} 本机记录已保留。</p>}
      {enabled ? (
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" className={button} disabled={busy} onClick={() => void syncNow()}>立即同步</button>
          <button type="button" className={button} onClick={() => configureSync('')}>断开并移除令牌</button>
        </div>
      ) : !showSetup ? (
        <button type="button" className="mt-2 font-semibold text-accent" onClick={() => setShowSetup(true)}>
          连接 GitHub
        </button>
      ) : (
        <form className="mt-2 space-y-2" onSubmit={(event) => {
          event.preventDefault()
          const value = input.current?.value.trim()
          if (!value) return
          setShowSetup(false)
          configureSync(value, remember)
          setRemember(false)
        }}>
          <p className="text-[13px]">
            开启后会合并现有收藏，自动同步收藏和取消操作。仓库公开，任何人都能查看收藏、时间和提交历史。
            已读和进度只留在本机。
          </p>
          <p className="text-[13px] text-muted">
            <a className="text-accent underline" href="https://github.com/settings/personal-access-tokens/new"
              target="_blank" rel="noopener noreferrer">创建细粒度令牌</a>
            ，仅选择 fdchen24/daily-ai-insight，授予 Contents 读写权限。
          </p>
          <input type="password" required ref={input} aria-label="GitHub 令牌" autoComplete="off"
            placeholder="GitHub 令牌" className="w-full rounded-lg border border-line bg-page px-3 py-2" />
          <label className="flex items-center gap-2 text-[13px]">
            <input type="checkbox" checked={remember} onChange={(event) => setRemember(event.target.checked)} />
            在这台可信设备上记住令牌
          </label>
          <p className="text-xs text-muted">
            {remember ? '令牌将长期保存在此浏览器，同源网页脚本也能读取。' : '默认仅在当前标签页会话中保存令牌。'}
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="submit" className="rounded-full bg-accent px-3 py-1.5 font-semibold text-white">开启并合并收藏</button>
            <button type="button" className={button} onClick={() => { setShowSetup(false); setRemember(false) }}>取消</button>
          </div>
        </form>
      )}
    </section>
  )
}

export default function Saved() {
  const { marks, ready } = useMarks()
  useListPosition(ready)
  const [lastExport, setLastExport] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    getMeta<string>('last_export_at').then((value) => setLastExport(value ?? null))
  }, [marks])

  const rows = Object.values(marks)
  const favorites = rows
    .filter((mark) => mark.favorite_at)
    .sort((a, b) => (b.favorite_at || '').localeCompare(a.favorite_at || ''))
  const recent = rows
    .filter((mark) => mark.read_at)
    .sort((a, b) => (b.read_at || '').localeCompare(a.read_at || ''))
    .slice(0, 20)

  const overdue =
    favorites.length >= 10 &&
    (!lastExport || Date.now() - Date.parse(lastExport) > 14 * DAY)

  async function onExport() {
    const backup = await exportBackup()
    download(`daily-ai-insight-收藏-${backup.exported_at.slice(0, 10)}.json`, JSON.stringify(backup, null, 2))
    setMessage(`已导出 ${backup.marks.length} 条记录`)
  }

  async function onImport(file: File) {
    try {
      const count = await importBackup(JSON.parse(await file.text()))
      setMessage(`已合并 ${count} 条记录（同条目取较新的时间）`)
    } catch (err) {
      setMessage(`导入失败：${(err as Error).message}`)
    }
  }

  if (!ready) return <Empty>正在读本机记录…</Empty>

  return (
    <>
      <div className="px-4 pt-4">
        <h1 className="text-xl font-bold tracking-tight">收藏与阅读记录</h1>
        <FavoriteSync />
        <p
          className={`mt-2 rounded-md px-3 py-2 text-[13px] ${
            overdue
              ? 'bg-amber-100 text-amber-900 dark:bg-amber-950/60 dark:text-amber-100'
              : 'border border-line bg-raised text-muted'
          }`}
        >
          完整备份包含收藏、已读和阅读进度。
          {lastExport ? `上次导出 ${lastExport.slice(0, 10)}。` : '还没有导出过。'}
          {overdue && ' 已超过 14 天未导出，现在导一份。'}
        </p>

        <div className="mt-3 flex gap-2">
          <button
            type="button"
            onClick={onExport}
            className="rounded-full bg-accent px-3.5 py-2 text-sm font-semibold text-white hover:opacity-90"
          >
            导出 JSON
          </button>
          <button
            type="button"
            onClick={() => fileInput.current?.click()}
            className="rounded-full px-3.5 py-2 text-sm font-medium text-body ring-1 ring-line"
          >
            导入备份
          </button>
          <input
            ref={fileInput}
            type="file"
            accept="application/json,.json"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) void onImport(file)
              event.target.value = ''
            }}
          />
        </div>
        {message && <p className="mt-2 text-xs text-muted">{message}</p>}
      </div>

      <SectionTitle count={favorites.length}>收藏</SectionTitle>
      {favorites.map((mark) => (
        <SavedRow
          key={mark.id}
          id={mark.id}
          snapshot={mark.snapshot}
          at={mark.favorite_at}
          favorite
        />
      ))}
      {!favorites.length && <Empty>还没有收藏。在条目右上角点 ☆ 即可。</Empty>}

      <SectionTitle count={recent.length}>最近阅读</SectionTitle>
      {recent.map((mark) => (
        <SavedRow
          key={mark.id}
          id={mark.id}
          snapshot={mark.snapshot}
          at={mark.read_at}
          progress={mark.progress}
        />
      ))}
      {!recent.length && <Empty>还没有阅读记录。</Empty>}
    </>
  )
}

function SavedRow({ id, snapshot, at, favorite, progress }: {
  id: string
  snapshot?: MarkSnapshot
  at?: string | null
  favorite?: boolean
  progress?: number
}) {
  const date = snapshot?.announce_date
  const title = snapshot?.title_zh || snapshot?.title || id
  return (
    <div className="flex items-start gap-2 mx-3 mb-2 rounded-xl border border-line bg-surface px-4 py-3.5">
      <div className="min-w-0 flex-1">
        {date ? (
          <Link
            to={`/p/${date}/${encodeURIComponent(id)}`}
            className="font-semibold text-body hover:text-accent"
          >
            {title}
          </Link>
        ) : (
          <span className="font-medium">{title}</span>
        )}
        <p className="mt-0.5 text-xs text-muted">
          {snapshot?.type ? TYPE_LABEL[snapshot.type as keyof typeof TYPE_LABEL] : ''}
          {date ? ` · ${date}` : ''}
          {at ? ` · ${at.slice(0, 10)}` : ''}
          {progress != null ? ` · 读到 ${Math.round(progress * 100)}%` : ''}
        </p>
      </div>
      {favorite && <StarButton on onClick={() => toggleFavorite(id, false)} />}
    </div>
  )
}
