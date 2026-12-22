import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router'
import { generate, getReport, getReports, getSettings, type Detail, type Kind, type Period, type Settings } from '../api/briefings'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import { AdminLinks } from '../components/AdminLinks'
import { Badge, Button, EmptyState, ErrorState, Icon, Input, LoadingState, Panel, Select } from '../components/ui'
import { BriefingSettings } from '../components/briefings/BriefingSettings'
import { Report, ReportStatus } from '../components/briefings/Report'
import { kinds, pending, periodLabel, periods, timestamp, todayInChina } from '../components/briefings/format'
import '../components/briefings/briefings.css'

export function BriefingsPage() {
  const user = useAuthStore(state => state.user)
  if (!user?.roles.includes('admin')) return <ErrorState>只有管理员可以查看运营简报。</ErrorState>
  return <Workspace key={user.id} userId={user.id} />
}

function Workspace({ userId }: { userId: number }) {
  const cache = useQueryClient()
  const [editing, setEditing] = useState(false)
  const queryKey = ['briefings', userId, 'settings']
  const { data, isPending, error, refetch } = useQuery({
    queryKey, queryFn: ({ signal }) => getSettings(signal), gcTime: 0, refetchOnWindowFocus: !editing,
  })
  return <>
    <AdminLinks />
    <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold">{editing ? '简报设置' : 'AI 运营简报'}</h1>
        <p className="mt-1 text-slate-500">按北京时间汇总<Link className="ui-link mx-1" to="/usage">使用看板</Link>记录，可按成员查看操作并预览钉钉消息。</p>
      </div>
      {!editing && data && !error && <Button primary={false} onClick={() => setEditing(true)}><Icon name="settings" />简报设置</Button>}
    </div>
    {isPending ? <LoadingState /> : error ? <ErrorState retry={refetch}>{error.message}</ErrorState>
      : editing ? <BriefingSettings initial={data} onClose={() => setEditing(false)}
        onSaved={settings => {
          cache.setQueryData(queryKey, settings)
          void cache.invalidateQueries({ queryKey: ['briefings', userId, 'report'] })
        }} />
        : <Library settings={data} userId={userId} />}
  </>
}

function Library({ settings, userId }: { settings: Settings; userId: number }) {
  const cache = useQueryClient()
  const [params, changeParams] = useSearchParams()
  const [page, setPage] = useState(1)
  const [filter, setFilter] = useState<Kind | ''>('')
  const [kind, setKind] = useState<Period>('daily')
  const today = todayInChina()
  const [date, setDate] = useState(today)
  const historyKey = ['briefings', userId, 'history']
  const history = useQuery({
    queryKey: [...historyKey, page, filter], queryFn: ({ signal }) => getReports(page, filter, signal), gcTime: 0,
    refetchInterval: query => query.state.data?.items.some(pending) ? 2500 : 60000,
  })
  const requested = Number(params.get('report'))
  const active = Number.isSafeInteger(requested) && requested > 0 ? requested : history.data?.items[0]?.id
  const reportKey = (id?: number) => ['briefings', userId, 'report', id, settings.revision]
  const report = useQuery({
    queryKey: reportKey(active), queryFn: ({ signal }) => getReport(active!, signal), enabled: !!active, gcTime: 0,
    refetchInterval: query => {
      const item = query.state.data
      return item && (pending(item) || item.deliveries.some(d => d.status === 'sending' || d.status === 'queued')) ? 2000 : 60000
    },
  })
  function update(report: Detail) {
    cache.setQueryData(reportKey(report.id), report)
    void cache.invalidateQueries({ queryKey: historyKey })
  }
  const create = useMutation({
    mutationFn: () => generate(kind, date),
    onSuccess: item => {
      setPage(1)
      setFilter('')
      changeParams({ report: String(item.id) })
      update(item)
    },
  })
  function selectPage(page: number, kind: Kind | '' = filter) {
    setPage(page)
    setFilter(kind)
    changeParams({}, { replace: true })
  }
  const plans = periods.filter(p => settings[p].enabled)
  const pages = history.data ? Math.ceil(history.data.total / history.data.page_size) : 0
  const denied = [history.error, report.error].find(error => error instanceof ApiError && [401, 403].includes(error.status))
  if (denied) return <ErrorState retry={() => { void history.refetch(); if (active) void report.refetch() }}>{denied.message}</ErrorState>

  return <div className="grid min-w-0 grid-cols-1 gap-4">
    <Panel className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-1 font-semibold">手动生成</h2>
        <Badge tone={settings.ai_enabled && settings.ai_ready ? 'info' : 'neutral'}>
          {settings.ai_enabled ? settings.ai_ready ? 'AI 总结 · ' + settings.ai_model : 'AI 未就绪 · 本地汇总' : '本地汇总'}
        </Badge>
        <Badge>{plans.length ? '定时' + plans.map(p => kinds[p]).join('、') : '未设定时任务'}</Badge>
        {settings.alerts_enabled && <Badge tone="warning">规则告警已开启</Badge>}
        <Badge tone={settings.ding_enabled && settings.allow_external ? 'success' : 'neutral'}>
          {!settings.allow_external ? '当前环境禁止钉钉外发' : settings.ding_enabled ? '钉钉已启用' : '钉钉未启用'}
        </Badge>
        <Badge tone={settings.ding_people ? 'warning' : 'neutral'}>{settings.ding_people ? '钉钉简报含成员操作' : '钉钉简报仅含汇总'}</Badge>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <div role="group" aria-label="简报周期" className="flex rounded-lg bg-slate-100 p-1">
          {periods.map(p => <button type="button" key={p} aria-pressed={kind === p} disabled={create.isPending} onClick={() => setKind(p)}
            className={'rounded-md px-4 py-1.5 font-medium ' + (kind === p ? 'bg-white text-blue-700 shadow-sm' : 'text-slate-600')}>{kinds[p]}</button>)}
        </div>
        <Input type="date" aria-label="统计日期" min="2000-01-01" max={today} value={date} disabled={create.isPending}
          className="!w-auto" onChange={event => setDate(event.target.value)} />
        <span className="grow text-slate-600">{periodLabel(kind, date, today)}</span>
        <Button disabled={!date || date < '2000-01-01' || date > today} loading={create.isPending} onClick={() => create.mutate()}>
          {!create.isPending && <Icon name="plus" />}生成{kinds[kind]}
        </Button>
      </div>
      <p className="text-xs leading-5 text-slate-500">选择周期内任一天。每次生成会保留新版本，手动生成的简报不会自动发送。
        {settings.ai_enabled && settings.ai_ready && ' AI 仅接收脱敏统计。'}</p>
      {create.error && <ErrorState>{create.error.message}</ErrorState>}
    </Panel>
    <div className="briefing-library">
      <Panel className="space-y-3 !p-3">
        <div className="flex flex-wrap items-center justify-between gap-2 px-1">
          <h2 className="font-semibold">历史记录</h2>
          <Select aria-label="筛选历史记录" className="!w-auto !py-1" value={filter} onChange={e => selectPage(1, e.target.value as Kind | '')}>
            <option value="">全部类型</option>
            {Object.entries(kinds).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </Select>
        </div>
        {history.error ? <ErrorState retry={history.refetch}>{history.error.message}</ErrorState>
          : !history.data ? <LoadingState /> : !history.data.total ? <p className="p-3 text-slate-500">暂无{filter ? kinds[filter] : '记录'}</p>
            : <div className="briefing-history">
              {history.data.items.map(item => {
                const current = item.id === active
                const shown = current && report.data || item
                return <button type="button" key={item.id} aria-current={current ? 'true' : undefined}
                  onClick={() => changeParams({ report: String(item.id) })}
                  className={'rounded-lg border p-3 text-left ' + (current ? 'border-blue-300 bg-blue-50' : 'border-slate-200 hover:bg-slate-50')}>
                  <span className="flex items-center justify-between gap-1"><ReportStatus report={shown} />
                    <span className="text-xs text-slate-500">{shown.delivery}</span></span>
                  <span className="my-1 block break-words font-medium">{item.title}</span>
                  <span className="text-xs tabular-nums text-slate-500">{timestamp(item.created_at)} · #{item.id}</span>
                </button>
              })}
            </div>}
        {pages > 1 && <div className="flex items-center justify-between px-1">
          <Button primary={false} disabled={page <= 1} onClick={() => selectPage(page - 1)}>上一页</Button>
          <span className="text-xs text-slate-500">{page} / {pages}</span>
          <Button primary={false} disabled={page >= pages} onClick={() => selectPage(page + 1)}>下一页</Button>
        </div>}
      </Panel>
      {history.error && !requested ? null : !active ? history.data &&
        <Panel><EmptyState title={filter ? '暂无' + kinds[filter] : '还没有运营简报'}>
          {filter === 'alert' ? '在简报设置中开启规则告警后，可在这里查看触发记录。' : '从上方选择日期并生成简报，无需先接入钉钉。'}
        </EmptyState></Panel> : report.error ? <ErrorState retry={report.refetch}>{report.error.message}</ErrorState>
          : !report.data ? <LoadingState /> : <Report key={active} report={report.data} settings={settings} onUpdate={update} />}
    </div>
  </div>
}
