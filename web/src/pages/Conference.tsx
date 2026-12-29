/** 会议专栏：历年 CCF-A（人工智能类）会议的 Best Paper / Oral / Spotlight。
 *
 * 数据来自两处（见 scripts/venue_pool.py）：
 * - 每周按会议 × 年份检索 arXiv 的 comment 字段，把作者自己写下的录用信息
 *   收进池子；
 * - 每天从池子里取 3 条上线一期，latest.json 是最新一期，往期按日期分片。
 *
 * 这里不展示 accepted/workshop：前者每期 arXiv 有上百条，后者门槛太低，收进来
 * 就成了第二个 arXiv 列表。卡片直链 arXiv，不做 L2 解读——专栏的定位是"看到
 * 值得读的顶会工作"，不是再生成一份摘要。
 */
import { useMemo } from 'react'
import { useListPosition, useListState } from '../lib/listState'
import type { ReactNode } from 'react'
import { Link as RouterLink } from 'react-router-dom'
import type { ConferenceEntry, ConferenceEdition, VenueStatus } from '../types'
import { loadConferenceDay, loadConferenceIndex, loadConferenceLatest } from '../lib/data'
import { useAsync } from '../lib/hooks'
import { Chip, Empty, Loading, VenueBadge } from '../components/ui'

const FILTERS: { key: VenueStatus | null; label: string }[] = [
  { key: null, label: '全部' },
  { key: 'best_paper', label: 'Best Paper' },
  { key: 'oral', label: 'Oral' },
  { key: 'spotlight', label: 'Spotlight' },
]

const dateOnly = (iso?: string | null) => (iso ? iso.slice(0, 10) : '')
const shortDate = (iso: string) => iso.slice(5)

export default function Conference() {
  const { data: latest, loading } = useAsync(loadConferenceLatest, [])
  const { data: index } = useAsync(loadConferenceIndex, [])
  const [selected, setSelected] = useListState<string | null>('selected', null)
  const { data: past, loading: pastLoading } = useAsync(
    () => (selected ? loadConferenceDay(selected) : Promise.resolve(null)),
    [selected],
  )
  const [status, setStatus] = useListState<VenueStatus | null>('status', null)

  const edition: ConferenceEdition | null = (selected ? past : latest) ?? null
  useListPosition(!!edition && !loading && !pastLoading)
  const counts = useMemo(() => {
    const out: Record<string, number> = {}
    for (const entry of edition?.items || []) {
      out[entry.venue.status] = (out[entry.venue.status] || 0) + 1
    }
    return out
  }, [edition])
  const shown = useMemo(
    () => (edition?.items || []).filter((entry) => !status || entry.venue.status === status),
    [edition, status],
  )

  if (loading) return <Loading what="会议专栏" />
  if (selected && pastLoading) return <Loading what="往期栏目" />
  if (!edition) {
    return (
      <Empty>
        会议精选还没有上线。等下一期流水线跑完，或先手动跑一次
        <code className="mx-1">python -m scripts.venue_pool --harvest</code>
        检索历年会议。历年全部录用论文见
        <RouterLink to="/conference/catalog" className="mx-1 text-accent hover:underline">
          会议总览
        </RouterLink>
        。
      </Empty>
    )
  }

  const editions = (index?.editions || []).slice(0, 10)

  return (
    <>
      <div className="space-y-3 px-4 pt-2">
        <div>
          <h1 className="text-[20px] font-bold text-body">会议精选</h1>
          <p className="mt-1 text-[13px] leading-relaxed text-muted">
            历年 CCF-A（人工智能类）会议的 Best Paper / Oral / Spotlight。录用信息取自
            作者在 arXiv 备注里写下的报告形式，每天上线 3 篇，卡片直链原文。
          </p>
          <RouterLink
            to="/conference/catalog"
            className="mt-1.5 inline-block text-xs text-accent hover:underline"
          >
            查看历年全部录用论文（会议总览）→
          </RouterLink>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {FILTERS.filter((f) => !f.key || counts[f.key]).map((f) => (
            <Chip key={f.label} on={status === f.key} onClick={() => setStatus(f.key)}>
              {f.label}
              {f.key ? ` ${counts[f.key] || 0}` : ` ${edition.count}`}
            </Chip>
          ))}
        </div>

        <p className="text-xs text-muted">
          {selected ? `${selected} 期` : `最新一期（${edition.batch}）`} · 共 {edition.count} 条
          {edition.released_at && ` · ${dateOnly(edition.released_at)} 上线`}
        </p>

        {editions.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <Chip on={!selected} onClick={() => setSelected(null)}>最新</Chip>
            {editions
              .filter((row) => row.date !== latest?.batch)
              .map((row) => (
                <Chip
                  key={row.date}
                  on={selected === row.date}
                  onClick={() => setSelected(row.date)}
                >
                  {shortDate(row.date)}（{row.count}）
                </Chip>
              ))}
          </div>
        )}
      </div>

      {shown.map((entry) => (
        <ConferenceCard key={entry.id} entry={entry} />
      ))}
      {!shown.length && <Empty>这一期没有该级别的条目，换个筛选看看。</Empty>}
    </>
  )
}

function ConferenceCard({ entry }: { entry: ConferenceEntry }) {
  const links = entry.links || {}
  return (
    <article className="mx-3 mb-2.5 rounded-xl border border-line bg-surface px-4 py-3.5 shadow-sm">
      <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
        <VenueBadge venue={entry.venue} />
        {entry.ccf && entry.ccf !== '-' && (
          <span className="rounded border border-line px-1.5 py-0.5 text-xs text-muted">
            CCF-{entry.ccf}
          </span>
        )}
      </div>
      <h3 className="text-[17px] font-bold leading-snug text-body">{entry.title}</h3>
      {!!entry.authors?.length && (
        <p className="mt-1 line-clamp-1 text-[13px] text-faint">
          {entry.authors.slice(0, 5).join('、')}
          {entry.authors.length > 5 ? ' 等' : ''}
        </p>
      )}
      {entry.abstract && (
        <p className="mt-2 line-clamp-3 text-[14px] leading-relaxed text-muted">
          {entry.abstract}
        </p>
      )}
      {entry.comment && (
        <p className="mt-1.5 line-clamp-1 text-xs text-faint" title="arXiv 作者备注">
          备注：{entry.comment}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
        {links.paper && <Link href={links.paper}>arXiv</Link>}
        {links.pdf && <Link href={links.pdf}>PDF</Link>}
        {links.code && <Link href={links.code}>代码</Link>}
        {entry.arxiv_id && <span className="text-faint">{entry.arxiv_id}</span>}
        {entry.published_at && (
          <span className="text-faint">发布 {dateOnly(entry.published_at)}</span>
        )}
      </div>
    </article>
  )
}

function Link({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="text-accent hover:underline"
    >
      {children}
    </a>
  )
}
