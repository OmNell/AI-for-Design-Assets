import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { acknowledgeTodos, getTodos, type Todo, type TodoEvent } from '../api/audit'
import { isVisible, navigation } from '../app/navigation'
import { useAuthStore } from '../stores/auth'
import { useFeatureVisibility } from './FeatureVisibility'
import { Badge, Button, EmptyState, ErrorState, LoadingState } from './ui'

export const workbenchUpdates = { refetchInterval: 5000, refetchOnWindowFocus: true }

export function useWorkbenchTodos() {
  const userId = useAuthStore(state => state.user?.id)
  const client = useQueryClient()
  const queryKey = ['todos', userId]
  const list = useQuery({ queryKey, queryFn: ({ signal }) => getTodos(signal), ...workbenchUpdates })
  const read = useMutation({
    mutationFn: ({ key, tokens }: { key: string; tokens: string[] }) => acknowledgeTodos(key, tokens),
    onSuccess: () => client.invalidateQueries({ queryKey }),
  })
  return { list, read }
}

type TodosState = ReturnType<typeof useWorkbenchTodos>
const linkStyle = 'flex w-full cursor-pointer items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm hover:border-blue-200 hover:bg-blue-50'

function TodoCard({ item, state }: { item: Todo; state: TodosState }) {
  const available = useFeatureVisibility()
  const route = navigation.find(entry => entry.path === item.link)
  const paused = route && !isVisible(route, available)
  const events = item.events ?? []
  const count = <Badge tone={item.count ? 'info' : 'neutral'}>{item.count}</Badge>
  if (paused && !item.count) return null
  if (!events.length) {
    if (item.link !== '/') return <Link to={item.link} className={linkStyle}><span>{item.label}{paused && ' · 正在建设中'}</span>{count}</Link>
    return <details><summary className={linkStyle}>{item.label}{count}</summary>
      <ul className="space-y-1 px-2 py-2">{item.batches.map(batch =>
        <li key={batch.id}><Link to={batch.link} className="ui-link break-words">{batch.label}</Link></li>)}</ul></details>
  }
  const { read } = state
  const acknowledge = (shown: TodoEvent[]) => read.mutate({ key: item.key, tokens: shown.map(event => event.token) })
  const eventRow = (event: TodoEvent) => <li key={event.token} className="flex flex-wrap items-center justify-between gap-2 py-1">
    <Link to={event.link} className="ui-link min-w-0 break-words text-xs">{event.label}</Link>
    <Button primary={false} className="shrink-0 !px-2 !py-1 text-xs" disabled={read.isPending}
      aria-label={`确认已阅：${event.label}`} onClick={() => acknowledge([event])}>确认已阅</Button>
  </li>
  return <section className="min-w-0 rounded-lg border border-slate-200 bg-white px-3 py-2">
    <div className="flex items-start justify-between gap-2 text-sm font-medium"><span>{item.label}</span>{count}</div>
    {events.length === 1 ? <ul className="mt-2">{eventRow(events[0])}</ul> : <>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        {item.link !== '/' && <Link to={item.link} className="ui-link text-xs">查看详情</Link>}
        <Button primary={false} className="!px-2 !py-1 text-xs" disabled={read.isPending}
          onClick={() => acknowledge(events)}>全部标为已阅（{events.length}）</Button>
      </div>
      <details className="mt-2"><summary className="cursor-pointer text-xs text-slate-600">逐条查看与确认</summary>
        <ul className="mt-1 divide-y divide-slate-100">{events.map(eventRow)}</ul></details>
    </>}
    {read.isError && read.variables.key === item.key && <p role="alert" className="mt-2 text-xs text-red-800">{read.error.message}</p>}
  </section>
}

export function WorkbenchTodos({ state, compact = false }: { state: TodosState; compact?: boolean }) {
  const { list } = state
  if (list.isError) return <ErrorState retry={() => void list.refetch()}>{list.error.message}</ErrorState>
  if (list.isPending) return <LoadingState>正在读取待办…</LoadingState>
  const items = compact ? list.data.filter(item => item.count > 0) : list.data
  return items.length ? <nav aria-label={compact ? '需要关注' : '待办'} data-testid={compact ? 'attention' : 'todos'}
    className={compact ? 'space-y-2' : 'grid items-start gap-2 sm:grid-cols-2'}>
    {items.map(item => <TodoCard key={item.key} item={item} state={state} />)}
  </nav> : compact ? <p className="text-sm text-slate-500">暂无待处理事项</p> : <EmptyState title="目前没有待办" />
}
