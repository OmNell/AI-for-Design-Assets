import type { UsageDay } from '../../api/usage'
import { formatBytes } from '../../lib/terms'
import { Badge, Button, Dialog } from '../ui'
import { metrics, searchWithResults, sources, statusLabels, valueText, withUnit } from './metrics'

export function DayStatus({ day }: { day: UsageDay }) {
  const tones = { live: 'info', complete: 'success', partial: 'warning', unavailable: 'neutral' } as const
  return <Badge tone={tones[day.status]}>{statusLabels[day.status]}</Badge>
}

export function UsageDetails({ day, asOf, today, onClose, open, team }: { team: boolean; open: (view: 'uploads' | 'members' | 'sensitive') => void; day: UsageDay; asOf: string; today: string; onClose: () => void }) {
  const results = [
    ['有结果', searchWithResults(day)], ['零结果', day.zero], ['失败', day.failed], ['待回执', day.pending],
  ] as const
  return <Dialog open title={day.date + ' 使用明细'} onClose={onClose}>
    <div className="usage-detail">
      <div className="usage-period"><DayStatus day={day}/><span>北京时间 · {day.date === today ? '截至 ' + asOf : '按自然日统计'}</span></div>
      {day.status === 'partial' && <p className="usage-note">部分时段已采集，以下展示已记录的数量。</p>}
      {day.status === 'unavailable' && <p className="usage-note">当天缺少采集记录。</p>}
      <dl className="usage-facts">{metrics.map(m => <div key={m.key}><dt>{m.label}</dt><dd>{withUnit(day[m.key], m.unit)}</dd></div>)}</dl>
      <div className="usage-detail-grid"><section><h3>上传来源</h3><dl>
        {sources.map(s => <div key={s.key}><dt>{s.label}</dt><dd>{withUnit(day[s.key],'个')}</dd></div>)}
        <div><dt>上传容量</dt><dd>{day.bytes == null ? '—' : formatBytes(day.bytes)}</dd></div>
      </dl></section><section><h3>搜索方式</h3><dl>
        <div><dt>快速搜索</dt><dd>{withUnit(day.quick,'次')}</dd></div>
        <div><dt>智能搜索</dt><dd>{withUnit(day.semantic,'次')}</dd></div>
      </dl></section></div>
      <h3>搜索结果</h3><dl className="usage-facts">{results.map(([label,n]) => <div key={label}><dt>{label}</dt><dd>{withUnit(n,'次')}</dd>
        {n != null && day.searches != null && day.searches > 0 && <small>占 {valueText(Math.round(n / day.searches * 1000) / 10)}%</small>}</div>)}</dl>
      <div className="flex flex-wrap gap-2">
        {day.status !== 'unavailable' && <Button onClick={() => open('uploads')}>{team ? '查看上传文件' : '我的上传'}</Button>}
        {team && day.status !== 'unavailable' && <Button primary={false} onClick={() => open('members')}>成员明细</Button>}
        {team && <Button primary={false} onClick={() => open('sensitive')}>敏感操作</Button>}
      </div>
    </div>
  </Dialog>
}
