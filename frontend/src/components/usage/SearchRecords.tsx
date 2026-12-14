import { useQuery } from '@tanstack/react-query'
import { focusLabels, searchTiers } from '../../api/search'
import { getSearchUsage, type Period, type SearchFrequency } from '../../api/usage'
import { useAuthStore } from '../../stores/auth'
import { ErrorState, LoadingState, Panel } from '../ui'
import { valueText, withUnit } from './metrics'
import { Figures, RecordControls } from './records'

function Ranking({ title, rows, total, note }: { title: string; rows: SearchFrequency[]; total: number; note?: string }) {
  return <Panel>
    <header className="usage-panel-head"><h2>{title}</h2><small>次数</small></header>
    {note && <p className="mt-1 text-xs text-slate-500">{note}</p>}
    {!rows.length && <p className="py-6 text-center text-sm text-slate-500">本时段暂无记录</p>}
    <ol className="mt-2 divide-y divide-slate-100 text-sm tabular-nums">
      {rows.map(({ name, count }, index) => <li key={name} className="flex items-baseline gap-3 py-2.5">
        <span className="w-4 shrink-0 text-xs text-slate-500">{index + 1}</span>
        <div className="min-w-0 flex-1">
          <p>{name}</p>
          <div aria-hidden="true" className="mt-1.5 h-1 overflow-hidden rounded-full bg-slate-100">
            <div className="h-full rounded-full bg-blue-500" style={{ width: count / Math.max(1, total) * 100 + '%' }}/>
          </div>
        </div>
        <strong className="shrink-0 text-blue-800">{valueText(count)}</strong>
      </li>)}
    </ol>
  </Panel>
}

export function SearchRecords({ period }: { period: Period }) {
  const id = useAuthStore(state => state.user?.id)
  const query = useQuery({
    queryKey: ['usage-records', id, 'search', period],
    queryFn: ({ signal }) => getSearchUsage(period, signal),
    retry: false, gcTime: 0, refetchInterval: 60_000, refetchOnWindowFocus: true,
  })
  if (query.isError) return <ErrorState retry={() => void query.refetch()}>{query.error.message}</ErrorState>
  if (!query.data) return <LoadingState>正在加载检索统计…</LoadingState>
  const data = query.data
  const labels: Record<string, string> = focusLabels
  return <>
    <section className="ui-panel record-panel">
      <RecordControls query={query}>
        <div className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-3 gap-y-1">
          <h2 className="font-semibold">AI 检索统计</h2>
          <p className="text-xs text-slate-500">同一次搜索的字段调整、翻页和展开合并统计。条形长度表示占全部搜索的比例。</p>
        </div>
      </RecordControls>
      <Figures items={[
        ['搜索次数', data.searches, 'search'], ['人工指定重点', data.manual, 'flag'],
        ['降级搜索', data.degraded, 'activity'], ['平均耗时', withUnit(data.searches ? data.avg_ms : null, '毫秒'), 'clock'],
      ]} />
      <div className="flex flex-wrap items-baseline gap-x-5 gap-y-1 border-t border-slate-100 px-5 py-4 text-sm text-slate-700">
        <h3 className="font-medium">AI 调用成本</h3>
        <span>模型调用 {withUnit(data.calls, '次')}</span>
        <span>输入 {withUnit(data.input_tokens, 'Token')}</span>
        <span>输出 {withUnit(data.output_tokens, 'Token')}</span>
        <small className="text-slate-500">实际费用以百炼账单为准</small>
      </div>
    </section>
    <div className="grid grid-cols-[repeat(auto-fit,minmax(clamp(40%,23rem,100%),1fr))] gap-4">
      <Ranking title="热门搜索词" total={data.searches} rows={data.popular} />
      <Ranking title="人工重点字段" total={data.searches} rows={data.fields.map(row => ({ ...row, name: labels[row.name] ?? row.name }))} />
      <Ranking title="零结果搜索" total={data.searches} rows={data.zero} />
      <Ranking title="高频低匹配搜索" total={data.searches} rows={data.low} note={`有商品结果，最高匹配度低于 ${searchTiers[1]}%。`} />
    </div>
  </>
}
