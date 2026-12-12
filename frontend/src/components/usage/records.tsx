import { useEffect, useState, type ReactNode } from 'react'
import { useQuery, type UseQueryResult } from '@tanstack/react-query'
import { getRecords, type Person, type Period, type RecordFilter, type RecordPages, type UsageView } from '../../api/usage'
import { useAuthStore } from '../../stores/auth'
import { Button, EmptyState, ErrorState, Icon, IconButton, Input, LoadingState, Pagination, type IconName } from '../ui'
import { valueText } from './metrics'

export const eventCategories = { access: '账号与权限', config: '系统配置', asset: '资产变更', transfer: '下载与导出', recovery: '备份与恢复' }
export const uploadSources = { new: '新项目上传', extra: '补充上传', main: '追加主图' }
export const timeOf = (ts: string) => new Date(ts).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hourCycle: 'h23' })
export const dateOf = (ts: string) => new Date(ts).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
export type Investigate = (view: UsageView, person?: Person) => void
type Actor = { display_name: string | null; username: string | null }
export const personName = (person: Actor) => person.display_name || person.username || '身份未核实'

export function ActorName({ person }: { person: Actor }) {
  const name = personName(person)
  return <div className="usage-actor"><span aria-hidden="true">{Array.from(name)[0]}</span>
    <div><b>{name}</b>{person.username && person.username !== name && <small>{person.username}</small>}</div>
  </div>
}

export function useRecords<T extends keyof RecordPages>(view: T, filter: RecordFilter, enabled = true) {
  const id = useAuthStore(s => s.user?.id)
  return useQuery<RecordPages[T]>({
    queryKey: ['usage-records', id, view, filter],
    queryFn: ({ signal }) => getRecords(view, filter, signal),
    enabled, retry: false, gcTime: 0, refetchInterval: 60_000, refetchOnWindowFocus: true,
  })
}

export function useRecordFilter(period: Period, person?: Person) {
  const [page, updatePage] = useState(1)
  const setPage = (next: number) => {
    if (page !== next) document.getElementById('usage-title')?.scrollIntoView?.({block: 'start'})
    updatePage(next)
  }
  const [q, setQuery] = useState('')
  const [text, setText] = useState('')
  const search = (value: string) => { setQuery(value.trim()); setPage(1) }
  useEffect(() => {
    if (text.trim() === q) return
    const timer = window.setTimeout(() => search(text), 320)
    return () => window.clearTimeout(timer)
  }, [text, q])
  const filter = { ...period, q, page, page_size: 15, user_id: person?.user_id }
  const keyword = (label: string) => <form className="record-keyword" role="search" onSubmit={event => {
    event.preventDefault(); search(text)
  }}>
    <Icon name="search" /><Input type="search" aria-label={label} placeholder={label} maxLength={160}
      value={text} onChange={e => setText(e.target.value)} />
  </form>
  const reset = () => { search(''); setText('') }
  return { filter, setPage, keyword, reset, changed: !!text || !!q }
}

export function RecordControls({ query, children, reset, person, clearPerson }: {
  query: UseQueryResult<unknown>; children: ReactNode; reset?: () => void; person?: Person; clearPerson?: () => void
}) {
  return <div className="record-controls">
    {!query.isError && person && <button type="button" className="record-person" onClick={clearPerson} aria-label={'取消筛选 ' + personName(person)}>
      <Icon name="users" />{personName(person)}<Icon name="close" /></button>}
    {children}
    {reset && <button type="button" className="ui-link" onClick={reset}>重置筛选</button>}
    <IconButton label="刷新明细" className="ml-auto" onClick={() => void query.refetch()} disabled={query.isFetching}>
      <Icon name="refresh" className={query.isFetching ? 'animate-spin' : ''} /></IconButton>
  </div>
}

export function RecordBody<T extends { page: number; page_size: number; total: number }>({ query, setPage, empty, children }: {
  query: UseQueryResult<T>; setPage: (page: number) => void; empty: string; children: (data: T) => ReactNode
}) {
  if (query.isError) return <ErrorState retry={() => void query.refetch()}>{query.error.message}</ErrorState>
  if (!query.data) return <LoadingState>正在读取明细…</LoadingState>
  const { total, page, page_size } = query.data
  const pages = Math.max(1, Math.ceil(total / page_size))
  if (page > pages) return <EmptyState title="当前页已没有记录"><Button onClick={() => setPage(1)}>返回第一页</Button></EmptyState>
  return <>{total > 0 ? children(query.data) : <EmptyState title={empty}>可调整日期或筛选条件。</EmptyState>}
    {total > 0 && <Pagination total={total} page={page} pages={pages} onChange={setPage}/>}</>
}

export function Figures({ items }: { items: [string, number | string, IconName][] }) {
  return <dl className="record-figures">{items.map(([label, value, icon]) =>
    <div key={label}><dt><Icon name={icon} />{label}</dt>
      <dd>{typeof value === 'number' ? valueText(value) : value}</dd></div>)}</dl>
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return <dl className="record-facts">{rows.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value ?? '—'}</dd></div>)}</dl>
}

export function Timestamp({ date, ts }: { date: string; ts: string | null }) {
  return <time dateTime={ts || date}><b>{ts ? timeOf(ts) : '仅日期'}</b><small>{date}</small></time>
}
