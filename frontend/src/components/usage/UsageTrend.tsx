import { useId, useState } from 'react'
import type { UsageDay, UsageRange } from '../../api/usage'
import { metrics, statusLabels, withUnit, type Metric } from './metrics'

interface Props {
  days: UsageDay[]
  metric: Metric
  range: UsageRange
  today: string
  onMetric: (metric: Metric) => void
  onRange: (range: UsageRange) => void
  onInspect: (date: string) => void
}

export function UsageTrend({ days, metric, range, today, onMetric, onRange, onInspect }: Props) {
  const [inspected, setInspected] = useState<string | null>(null)
  const gradientId = useId()
  const definition = metrics.find(item => item.key === metric)!
  const peak = Math.max(1, ...days.map(day => day[metric] ?? 0))
  const magnitude = 10 ** Math.floor(Math.log10(Math.max(1, peak / 4)))
  const step = [1, 2, 5, 10].map(n => n * magnitude).find(n => n * 4 >= peak)!
  const maximum = step * 4
  const activeIndex = days.findIndex(day => day.date === inspected)
  const active = days[activeIndex]
  const x = (i: number) => days.length === 1 ? 50 : i * 100 / (days.length - 1)
  const y = (v: number) => 100 - 100 * v / maximum
  const hasData = days.some(day => day[metric] != null)
  const current = days.some((day, i) => day.date === today && day[metric] != null && i > 0 && days[i-1][metric] != null)
  const labelled = new Set(Array.from({ length: Math.min(5, days.length) }, (_, i) => Math.round(i * (days.length - 1) / Math.max(1, Math.min(4, days.length - 1)))))
  const ticks = Array.from(labelled)
  const lastIndex = days.length - 1

  return <section className="ui-panel usage-chart">
    <header className="usage-panel-head"><h2>使用趋势</h2>
      <div className="usage-toggle" role="group" aria-label="趋势时间范围">{([7, 30] as const).map(n =>
        <button key={n} type="button" aria-pressed={range === n} onClick={() => onRange(n)}>近 {n} 天</button>)}</div></header>
    <div className="usage-chart-legend">
      <label><i aria-hidden="true" /><select value={metric} aria-label="趋势指标" onChange={e => onMetric(e.target.value as Metric)}>
        {metrics.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}</select></label>
      <small>{current && days.length > 1 && '虚线为当日累计　'}单位 · {definition.unit}</small>
    </div>
    {hasData ? <div className="usage-plot">
      <div className="usage-y-labels" aria-hidden="true">{[4, 3, 2, 1, 0].map(n => <span key={n} style={{ top: (4 - n) * 25 + '%' }}>{(step * n).toLocaleString('zh-CN')}</span>)}</div>
      <div className="usage-graph" tabIndex={0} role="button" aria-label={`${definition.label}趋势图。左右方向键选择日期，回车查看明细。`}
        onFocus={() => setInspected(days[lastIndex]?.date)} onBlur={() => setInspected(null)}
        onKeyDown={event => {
          const index = activeIndex < 0 ? lastIndex : activeIndex
          if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
            event.preventDefault()
            setInspected(days[Math.max(0, Math.min(lastIndex, index + (event.key === 'ArrowLeft' ? -1 : 1)))].date)
          } else if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onInspect(days[index].date) }
        }}
        onPointerMove={event => {
          if (event.pointerType === 'touch') return
          const bounds = event.currentTarget.getBoundingClientRect()
          const i = Math.min(lastIndex, Math.max(0, Math.round((event.clientX - bounds.left) / bounds.width * lastIndex)))
          setInspected(days[i].date)
        }}
        onPointerLeave={() => setInspected(null)}
        onClick={event => {
          const bounds = event.currentTarget.getBoundingClientRect()
          const i = Math.min(lastIndex, Math.max(0, Math.round((event.clientX - bounds.left) / bounds.width * lastIndex)))
          onInspect(days[i].date)
        }}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <defs><linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1"><stop stopColor="#5484e7" stopOpacity=".24"/><stop offset="1" stopColor="#b9ceff" stopOpacity=".025"/></linearGradient></defs>
          {[0, 25, 50, 75, 100].map(v => <line key={v} x1="0" x2="100" y1={v} y2={v} stroke="#dce4ef" strokeDasharray="3 4" vectorEffect="non-scaling-stroke" />)}
          {days.slice(1).map((day, i) => {
            const prior = days[i][metric], next = day[metric]
            if (prior == null || next == null) return null
            const dashed = day.date === today
            return <g key={day.date}><polygon points={`${x(i)},100 ${x(i)},${y(prior)} ${x(i+1)},${y(next)} ${x(i+1)},100`} fill={`url(#${gradientId})`}/>
              <line x1={x(i)} x2={x(i+1)} y1={y(prior)} y2={y(next)} stroke="#3869de" strokeWidth="2.5" vectorEffect="non-scaling-stroke" strokeDasharray={dashed ? '5 4' : undefined}/></g>
          })}
        </svg>
        {days.map((day, i) => day[metric] != null && <i key={day.date} className="usage-point" style={{ left: x(i) + '%', top: y(day[metric]) + '%' }}/>)}
        {active && <div role="status" className={'usage-tip ' + (activeIndex / Math.max(1,lastIndex) > .55 ? 'align-left' : '')} style={{ left: x(activeIndex) + '%' }}>
          {active.date} · {statusLabels[active.status]}<strong>{definition.label}　{withUnit(active[metric], definition.unit)}</strong></div>}
      </div>
      <div className="usage-x-labels" aria-hidden="true">{ticks.map((i, index) => <span key={i} className={index > 0 && index < ticks.length - 1 && index !== Math.floor(ticks.length / 2) ? 'usage-extra-tick' : undefined}
        style={{ left: x(i) + '%' }}>{days[i].date.slice(5).replace('-', '/')}</span>)}</div>
    </div> : <p className="usage-no-plot">所选时段暂无可用的{definition.label}记录</p>}
  </section>
}
