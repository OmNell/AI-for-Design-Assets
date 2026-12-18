import { useState } from 'react'
import { Link } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { getUsageDashboard, usageExportUrl, type UsageDay, type UsageRange, type UsageView, type Person } from '../api/usage'
import { Button, Dialog, EmptyState, ErrorState, Icon, LoadingState, Pagination, type IconName } from '../components/ui'
import { DayStatus, UsageDetails } from '../components/usage/UsageDetails'
import { UsageTrend } from '../components/usage/UsageTrend'
import { metrics, previousDay, sources, valueText, withUnit, type Metric } from '../components/usage/metrics'
import { formatBytes } from '../lib/terms'
import { useAuthStore } from '../stores/auth'
import { UploadRecords } from '../components/usage/UploadRecords'
import { MemberRecords } from '../components/usage/MemberRecords'
import { SensitiveRecords } from '../components/usage/SensitiveRecords'
import { SearchRecords } from '../components/usage/SearchRecords'
import { RecentRecords } from '../components/usage/RecentRecords'
import '../components/usage/usage.css'
import '../components/usage/records.css'

const sections: { key: UsageView; label: string; icon: IconName; admin?: boolean }[] = [
  {key: 'overview', label: '数据概览', icon: 'chart'},
  {key: 'members', label: '成员明细', icon: 'users', admin: true},
  {key: 'uploads', label: '上传明细', icon: 'upload'},
  {key: 'search', label: '检索分析', icon: 'search', admin: true},
  {key: 'sensitive', label: '敏感操作', icon: 'shield', admin: true},
]

function startOfPeriod(end: string, count: number) {
  const instant = new Date(end + 'T00:00:00Z')
  instant.setUTCDate(instant.getUTCDate() - count + 1)
  return instant.getUTCFullYear() < 2 ? '0002-01-01' : instant.toISOString().slice(0, 10)
}

function UploadComposition({ day, onInspect }: { day: UsageDay; onInspect: () => void }) {
  const total = day.files
  let start = 0
  const sections = sources.map(source => {
    const count = day[source.key]
    const share = total == null || count == null || total === 0 ? null : count / total * 100
    const from = start
    start += share ?? 0
    return { ...source, count, share, stop: `${source.color} ${from}% ${start}%` }
  })
  const available = sections.every(s => s.share != null)
  return <section className="ui-panel usage-composition">
    <header className="usage-panel-head"><h2>上传构成</h2><small>{day.date}</small></header>
    <div className="usage-composition-body">
      <div className="usage-ring" aria-hidden="true" style={available ? {background: 'conic-gradient(' + sections.map(s => s.stop).join(',') + ')'} : undefined}>
        <span><strong>{valueText(total)}</strong>个文件</span></div>
      <ul>{sections.map(s => <li key={s.key}><i style={{ backgroundColor: s.color }}/><span>{s.label}</span><b>{withUnit(s.count,'个')}</b><small>{s.share == null ? '—' : s.share.toFixed(1) + '%'}</small></li>)}</ul>
    </div>
    <Button primary={false} onClick={onInspect}>查看当日明细<Icon name="right"/></Button>
  </section>
}

export function UsageDashboardPage() {
  const [date, setDate] = useState('')
  const [range, setRange] = useState<UsageRange>(7)
  const [metric, setMetric] = useState<Metric>('active')
  const [detail, setDetail] = useState<string | null>(null)
  const [rules, setRules] = useState(false)
  const [page, setPage] = useState(1)
  const [section, setSection] = useState<UsageView>('overview')
  const [person, setPerson] = useState<Person>()
  const [span, setSpan] = useState(1)
  const user = useAuthStore(state => state.user)
  const open = (view: UsageView, member?: Person) => {
    if (section === 'overview') setSpan(1)
    setDetail(null)
    setSection(view)
    setPerson(member && {user_id:member.user_id, username:member.username, display_name:member.display_name})
    document.getElementById('usage-title')?.scrollIntoView?.({block: 'start'})
  }
  const query = useQuery({ queryKey: ['usage-dashboard', user?.id, date, range],
    queryFn: ({ signal }) => getUsageDashboard(date, range, signal), refetchInterval: 60_000 })
  const denied = query.error instanceof ApiError && (query.error.status === 401 || query.error.status === 403)
  const data = denied ? undefined : query.data
  const team = !!user?.roles.includes('admin') && !denied && data?.can_view_team !== false
  const available = sections.filter(item => (!item.admin || team) && (item.key !== 'search' || data?.can_view_team))
  const view = available.some(item => item.key === section) ? section : 'overview'
  const days = [...(data?.days ?? [])].sort((a,b) => a.date.localeCompare(b.date))
  const selected = days.find(day => day.date === data?.selected_date)
  const currentDetail = days.find(day => day.date === detail)
  const today = data?.today
  const end = data?.selected_date
  const displayedDate = date || end || ''
  const clock = data && new Intl.DateTimeFormat('zh-CN',{ timeZone: data.timezone, hour:'2-digit', minute:'2-digit', hourCycle:'h23' })
  const asOf = data && clock?.format(new Date(data.as_of))
  const start = data && data.coverage_start + ' ' + clock?.format(new Date(data.coverage_started_at))
  const selectDate = (v: string) => { setDate(v === today ? '' : v); setPage(1); setDetail(null) }
  const pages = Math.max(1, Math.ceil(days.length / 5))
  const currentPage = Math.min(page, pages)
  const rows = [...days].reverse().slice((currentPage - 1) * 5, currentPage * 5)
  const period = { start: end ? startOfPeriod(end, span) : '', end: end ?? '' }
  const recordsKey = [user?.id, team, period.start, period.end].join('-')
  return <div className="usage-board">
    <header className="usage-heading"><div><h1 id="usage-title">使用看板</h1>
      <p>北京时间{end && ' · ' + (view !== 'overview' && span > 1 ? period.start + ' 至 ' : '') + end}{selected && (end === today ? ' · 截至 ' + asOf : view === 'overview' && selected.status === 'complete' ? ' · 全日统计' : '')}</p>
    </div><div className="usage-controls max-w-full flex-wrap">
      {team && data?.can_view_team && <Link className="ui-button ui-secondary" to="/admin/briefings"><Icon name="file" />AI 运营简报</Link>}
      <div className="usage-toggle" role="group" aria-label="快捷日期"><button type="button" aria-pressed={!date || date===today} onClick={() => selectDate('')}>今天</button>
        <button type="button" aria-pressed={!!today && date === previousDay(today)} disabled={!today} onClick={() => today && selectDate(previousDay(today))}>昨天</button></div>
      <input className="field" aria-label="选择统计日期" title={view === 'overview' ? '统计日期' : '明细截止日期'} min="0002-01-01" type="date" value={displayedDate} max={today} onChange={event => {
        if (event.target.validity.valid) selectDate(event.target.value)
      }}/>
    </div></header>
    <nav className="usage-sections" aria-label="看板视图">{available.map(item =>
      <button type="button" key={item.key} aria-pressed={view === item.key} onClick={() => open(item.key)}>
        <Icon name={item.icon}/>{item.key === 'uploads' && !team ? '我的上传' : item.label}
      </button>)}</nav>
    {query.error && <ErrorState retry={() => void query.refetch()}>{query.error.message}</ErrorState>}
    {query.isPending && <LoadingState>正在加载使用数据…</LoadingState>}
    {data && !selected && <EmptyState title="所选日期暂无统计记录"/>}
    {data && selected && view !== 'overview' && <>
      <div className="record-period">
        <div className="usage-toggle" role="group" aria-label="明细时间范围">
          {[1,7,30].map(n => <button type="button" key={n} aria-pressed={span === n}
            onClick={() => setSpan(n)}>{n === 1 ? '当日' : '近 ' + n + ' 天'}</button>)}
        </div>
        <label>起始日期<input type="date" aria-label="明细起始日期" className="field" value={period.start} min={startOfPeriod(period.end, 90)} max={period.end}
          onChange={event => {
            if (event.target.value && event.target.validity.valid)
              setSpan(Math.round((Date.parse(period.end) - Date.parse(event.target.value)) / 86400000) + 1)
          }} /></label>
        <span>至 {period.end}</span>
      </div>
      {view !== 'sensitive' && period.start <= data.coverage_start && <p className="usage-note">
        {period.end < data.coverage_start ? '所选时段未采集使用数据。' : '仅显示已采集时段的记录。'} 自 {start} 起采集。
      </p>}
      {view === 'sensitive' && team && <SensitiveRecords key={recordsKey} period={period} person={person} select={setPerson}/>}
      {period.end >= data.coverage_start && view === 'search' && team && <SearchRecords key={recordsKey} period={period}/>}
      {period.end >= data.coverage_start && view === 'members' && team && <MemberRecords key={recordsKey} period={period} open={open}/>}
      {period.end >= data.coverage_start && view === 'uploads' && <UploadRecords key={recordsKey} period={period}
        team={team} person={team ? person : undefined} select={setPerson}/>}
    </>}
    {data && selected && view === 'overview' && <>
      {(selected.status === 'partial' || selected.status === 'unavailable') && <p className="usage-note">
        {selected.status === 'partial' ? '当天仅覆盖部分时段，以下为已采集的数据。' : '所选日期缺少统计覆盖。'} 自 {start} 起采集。
      </p>}
      <section className="usage-cards" aria-label="当日指标">{metrics.map(m => {
        const note = {active:'当天去重账号', files: '合计 ' + (selected.bytes == null ? '—' : formatBytes(selected.bytes)),
          searches: '零结果 ' + withUnit(selected.zero, '次') + ' · 失败 ' + withUnit(selected.failed, '次'), projects:'首次正式入库'}[m.key]
        return <button type="button" key={m.key} className={'usage-kpi usage-' + m.key} aria-label={`查看${m.label}趋势，当日${withUnit(selected[m.key], m.unit)}`}
          aria-pressed={metric === m.key} onClick={() => setMetric(m.key)}>
          <span className="usage-kpi-head">{m.label}<i><Icon name={m.icon}/></i></span>
          <span className="usage-value"><strong>{valueText(selected[m.key])}</strong>{selected[m.key] != null && <small>{m.unit}</small>}</span>
          <span className="usage-caption">{note}</span>
        </button>
      })}</section>
      <div className="usage-charts"><UsageTrend days={days} today={data.today} range={range} metric={metric} onInspect={setDetail}
        onMetric={setMetric} onRange={n => { setRange(n); setPage(1) }}/>
        <UploadComposition day={selected} onInspect={() => setDetail(selected.date)}/></div>
      {team && data.can_view_team && <RecentRecords date={selected.date} covered={selected.status !== 'unavailable'} open={open}/>}
      <section className="ui-panel usage-history"><header className="usage-panel-head"><h2>每日记录</h2>
        <div className="flex flex-wrap gap-2"><Button primary={false} onClick={() => setRules(true)}>统计口径</Button>
        {team && <a className="ui-button ui-secondary" href={usageExportUrl(selected.date, range)} download><Icon name="download"/>导出 CSV</a>}</div></header>
        <table aria-label="每日记录"><thead><tr><th>日期</th>{metrics.map(m => <th key={m.key}>{m.label}</th>)}<th>统计状态</th><th><span className="sr-only">操作</span></th></tr></thead>
          <tbody>{rows.map(row => <tr key={row.date}><th scope="row">{row.date}</th>
            {metrics.map(m => <td key={m.key} data-label={m.label}>{valueText(row[m.key])}</td>)}
            <td><DayStatus day={row}/></td><td><Button primary={false} aria-label={`查看 ${row.date} 明细`} onClick={() => setDetail(row.date)}>明细</Button></td></tr>)}</tbody></table>
        <Pagination page={currentPage} pages={pages} total={days.length} onChange={setPage}/>
      </section>
      {currentDetail && <UsageDetails day={currentDetail} today={data.today} asOf={asOf!} team={team} open={view => {selectDate(currentDetail.date); open(view)}} onClose={() => setDetail(null)}/>}
    </>}
    <Dialog open={rules} title="统计口径" onClose={() => setRules(false)}><div className="usage-detail">
      <p>按北京时间自然日汇总{data && `，自 ${start} 起采集`}。</p>
      {metrics.map(m => <section key={m.key}><h3>{m.label}</h3><p>{m.rule}</p></section>)}
      <p>“—”表示该时段缺少数据。0 表示采集期间确实没有相应操作。</p>
    </div></Dialog>
  </div>
}
