/** 会议总览：历年 CCF-A（人工智能类）主会录用论文的统计与检索。
 *
 * 数据来自 scripts/venue_catalog.py：按会议 × 年份检索 arXiv 的 comment，
 * 保留作者自己写了该会录用的论文（workshop 不计入），每月刷新一次。
 * 分片按会议-年份存放，页面只拉当前选中的那一个（几百 KB），不做全量下载。
 *
 * 与「会议精选」的分工：精选只收 Best Paper / Oral / Spotlight，每天 3 条；
 * 这里是完整底账，accepted 也能查到，但不带摘要——摘要回 arXiv 看。
 */
import { useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { Link as RouterLink } from 'react-router-dom'
import type { CatalogItem, VenueStatsRow, VenueStatus } from '../types'
import { loadCatalogShard, loadVenueStats } from '../lib/data'
import { useAsync } from '../lib/hooks'
import { Chip, Empty, Loading, VenueBadge } from '../components/ui'

// 展示顺序按会议影响力排，配置里新增的会议追加在后面
const PREFERRED = ['NeurIPS', 'ICML', 'CVPR', 'ICCV', 'AAAI', 'ACL']
const FILTERS: { key: VenueStatus | null; label: string }[] = [
  { key: null, label: '全部' },
  { key: 'best_paper', label: 'Best Paper' },
  { key: 'runner_up', label: 'Runner-up' },
  { key: 'oral', label: 'Oral' },
  { key: 'spotlight', label: 'Spotlight' },
  { key: 'accepted', label: 'Accepted' },
]
const PAGE = 120

const dateOnly = (iso?: string | null) => (iso ? iso.slice(0, 10) : '')

export default function ConferenceCatalog() {
  const { data: stats, loading } = useAsync(loadVenueStats, [])

  const rows = useMemo(() => stats?.rows || [], [stats])
  const years = useMemo(
    () => [...new Set(rows.map((row) => row.year))].sort((a, b) => b - a),
    [rows],
  )
  const conferences = useMemo(() => {
    const seen = new Set(rows.map((row) => row.conference))
    const ordered = PREFERRED.filter((name) => seen.has(name))
    return [...ordered, ...[...seen].filter((name) => !PREFERRED.includes(name)).sort()]
  }, [rows])
  const byCell = useMemo(() => {
    const out = new Map<string, VenueStatsRow>()
    for (const row of rows) out.set(`${row.conference}-${row.year}`, row)
    return out
  }, [rows])

  const [confSel, setConfSel] = useState<string | null>(null)
  const [yearSel, setYearSel] = useState<number | null>(null)
  const conference = confSel ?? conferences[0] ?? null
  const year = yearSel ?? years[0] ?? null

  const { data: shard, loading: shardLoading, error } = useAsync(
    () =>
      conference && year
        ? loadCatalogShard(conference, year)
        : Promise.resolve(null),
    [conference, year],
  )

  const [status, setStatus] = useState<VenueStatus | null>(null)
  const [query, setQuery] = useState('')
  const [limit, setLimit] = useState(PAGE)

  const items = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return (shard?.items || []).filter(
      (item) =>
        (!status || item.venue.status === status) &&
        (!needle || item.title.toLowerCase().includes(needle)),
    )
  }, [shard, status, query])

  /** 切换会议/年份时重置筛选与分页，避免旧关键词在新分片里"凭空"筛空。 */
  function select(nextConf: string | null, nextYear: number | null) {
    setConfSel(nextConf)
    setYearSel(nextYear)
    setStatus(null)
    setQuery('')
    setLimit(PAGE)
  }

  if (loading) return <Loading what="会议总览" />
  if (!stats || !rows.length) {
    return (
      <Empty>
        会议总览还没有数据。先手动跑一次
        <code className="mx-1">python -m scripts.venue_catalog</code>
        检索历年录用论文。
      </Empty>
    )
  }

  const counts = shard?.by_status || {}
  const total = shard?.count || 0

  return (
    <>
      <div className="space-y-3 px-4 pt-4">
        <div>
          <div className="flex items-start justify-between gap-2">
            <h1 className="text-[20px] font-bold text-body">会议总览</h1>
            <RouterLink
              to="/conference"
              className="shrink-0 pt-1 text-xs text-accent hover:underline"
            >
              会议精选 →
            </RouterLink>
          </div>
          <p className="mt-1 text-[13px] leading-relaxed text-muted">
            近年 CCF-A（人工智能类）主会录用论文的统计与检索。数字取自作者在 arXiv
            备注里写下的录用信息，不是官方接收名单；workshop 不计入，摘要回 arXiv 看。
          </p>
        </div>

        <StatsTable
          conferences={conferences}
          years={years}
          byCell={byCell}
          selected={{ conference, year }}
          onPick={select}
        />
      </div>

      <div className="mt-4 space-y-3 border-t border-line px-4 pt-4">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {conferences.map((name) => (
            <Chip key={name} on={name === conference} onClick={() => select(name, year)}>
              {name}
            </Chip>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {years.map((value) => (
            <Chip key={value} on={value === year} onClick={() => select(conference, value)}>
              {value}
            </Chip>
          ))}
        </div>

        <input
          value={query}
          onChange={(event) => {
            setQuery(event.target.value)
            setLimit(PAGE)
          }}
          placeholder="按标题过滤…"
          className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-body outline-none placeholder:text-faint focus:border-accent"
        />

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {FILTERS.filter((f) => !f.key || counts[f.key]).map((f) => (
            <Chip key={f.label} on={status === f.key} onClick={() => setStatus(f.key)}>
              {f.label}
              {f.key ? ` ${counts[f.key] || 0}` : ` ${total}`}
            </Chip>
          ))}
        </div>

        {shard && (
          <p className="text-xs text-muted">
            {shard.conference} {shard.year} · 收录 {shard.count} 条
            {shard.arxiv_total != null && ` · arXiv 命中 ${shard.arxiv_total}`}
            {shard.updated_at && ` · ${dateOnly(shard.updated_at)} 更新`}
          </p>
        )}
      </div>

      {shardLoading && <Loading what="目录" />}
      {error && <Empty>{error}</Empty>}
      {!!shard && !items.length && <Empty>没有匹配的条目，换个筛选或关键词。</Empty>}

      {items.slice(0, limit).map((item) => (
        <CatalogCard key={item.id} item={item} />
      ))}
      {items.length > limit && (
        <div className="px-4 pt-1 pb-4 text-center">
          <button
            type="button"
            onClick={() => setLimit((value) => value + PAGE * 2)}
            className="rounded-full border border-line px-4 py-2 text-sm text-muted hover:border-accent hover:text-accent"
          >
            再显示 {Math.min(PAGE * 2, items.length - limit)} 条（共 {items.length}）
          </button>
        </div>
      )}
    </>
  )
}

function StatsTable({
  conferences, years, byCell, selected, onPick,
}: {
  conferences: string[]
  years: number[]
  byCell: Map<string, VenueStatsRow>
  selected: { conference: string | null; year: number | null }
  onPick: (conference: string, year: number) => void
}) {
  return (
    <div className="overflow-x-auto rounded-xl border border-line bg-surface">
      <table className="w-full min-w-[420px] border-collapse text-left text-xs">
        <thead>
          <tr className="border-b border-line text-faint">
            <th className="sticky left-0 bg-surface px-3 py-2 font-medium">会议</th>
            {years.map((year) => (
              <th key={year} className="px-2 py-2 text-right font-medium">
                {year}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {conferences.map((name) => (
            <tr key={name} className="border-b border-line/60 last:border-0">
              <th className="sticky left-0 bg-surface px-3 py-1.5 font-semibold text-body">
                {name}
              </th>
              {years.map((year) => {
                const row = byCell.get(`${name}-${year}`)
                const on = selected.conference === name && selected.year === year
                return (
                  <td key={year} className="px-1 py-1 text-right">
                    {row ? (
                      <button
                        type="button"
                        onClick={() => onPick(name, year)}
                        title={`${name} ${year}：收录 ${row.count}，arXiv 命中 ${row.arxiv_total ?? '—'}`}
                        className={`w-full rounded px-2 py-1 tabular-nums ${
                          on ? 'bg-accent text-white' : 'text-muted hover:bg-raised'
                        }`}
                      >
                        {row.count.toLocaleString()}
                      </button>
                    ) : (
                      <span className="px-2 text-faint">—</span>
                    )}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function CatalogCard({ item }: { item: CatalogItem }) {
  const paper = item.links?.paper
  return (
    <article className="mx-3 mb-2 rounded-xl border border-line bg-surface px-4 py-3 shadow-sm">
      <div className="mb-1 flex flex-wrap items-center gap-1.5">
        <VenueBadge venue={item.venue} />
        {item.venue.status === 'accepted' && (
          <span className="rounded border border-line px-1.5 py-0.5 text-xs text-muted">
            Accepted
          </span>
        )}
        {item.venue.year && (
          <span className="text-xs text-faint">{item.venue.year}</span>
        )}
        {item.primary_category && (
          <span className="text-xs text-faint">{item.primary_category}</span>
        )}
      </div>
      {paper ? (
        <a
          href={paper}
          target="_blank"
          rel="noreferrer"
          className="text-[15px] font-bold leading-snug text-body hover:text-accent"
        >
          {item.title}
        </a>
      ) : (
        <span className="text-[15px] font-bold leading-snug text-body">{item.title}</span>
      )}
      {!!item.authors?.length && (
        <p className="mt-1 line-clamp-1 text-[13px] text-faint">
          {item.authors.slice(0, 4).join('、')}
          {item.authors.length > 4 ? ' 等' : ''}
        </p>
      )}
      {item.comment && (
        <p className="mt-1 line-clamp-1 text-xs text-faint" title="arXiv 作者备注">
          备注：{item.comment}
        </p>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
        {paper && <ExternalLink href={paper}>arXiv</ExternalLink>}
        {item.links?.pdf && <ExternalLink href={item.links.pdf}>PDF</ExternalLink>}
        {item.arxiv_id && <span className="text-faint">{item.arxiv_id}</span>}
        {item.published_at && (
          <span className="text-faint">发布 {dateOnly(item.published_at)}</span>
        )}
      </div>
    </article>
  )
}

function ExternalLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className="text-accent hover:underline">
      {children}
    </a>
  )
}
