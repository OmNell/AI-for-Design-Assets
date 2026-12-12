import { useState } from 'react'
import type { EventCategory, Period, Person, SensitiveEvent } from '../../api/usage'
import { Button, Dialog, Icon, Select, type IconName } from '../ui'
import { valueText } from './metrics'
import { ActorName, dateOf, eventCategories, Facts, personName, RecordBody, RecordControls, timeOf, Timestamp, useRecordFilter, useRecords } from './records'

const symbols: Record<EventCategory, IconName> = { access: 'users', config: 'settings', asset: 'folder', transfer: 'download', recovery: 'refresh' }

export function Result({ event }: { event: SensitiveEvent }) {
  return <span className={'event-result is-' + event.result}><i/>{event.result_label}</span>
}

function EventDetail({ event, onClose, select }: { event: SensitiveEvent; onClose: () => void; select: (person: Person) => void }) {
  const { user_id, username, display_name } = event
  return <Dialog title="敏感操作详情" open onClose={onClose}>
    <div className="record-detail">
      <div className="event-detail-title"><strong>{event.action}</strong><Result event={event}/></div>
      <p>{event.summary}</p>
      <Facts rows={[[ '操作人', <ActorName person={event}/> ], ['发生时间', dateOf(event.ts) + ' ' + timeOf(event.ts) + ' · 北京时间'],
        ['操作类别', eventCategories[event.category]], ['操作对象', event.target], ['关注程度', event.level === 'high' ? '重点关注' : '常规'],
        ['日志编号', '#' + event.id]]}/>
      {user_id && username && <Button primary={false} onClick={() => { select({ user_id, username, display_name }); onClose() }}>
        只看此人操作</Button>}
    </div>
  </Dialog>
}

export function SensitiveRecords({ period, person, select }: {
  period: Period; person?: Person; select: (person?: Person) => void
}) {
  const { filter, setPage, keyword, changed, reset } = useRecordFilter(period, person)
  const [level, setLevel] = useState<SensitiveEvent['level'] | ''>('')
  const [result, setResult] = useState<SensitiveEvent['result'] | ''>('')
  const [category, setCategory] = useState<EventCategory | ''>('')
  const [event, setEvent] = useState<SensitiveEvent>()
  const query = useRecords('sensitive', { ...filter, category: category || undefined, result: result || undefined, level: level || undefined })
  const clear = () => { setCategory(''); setLevel(''); setResult(''); select(); reset() }
  const data = query.isError ? undefined : query.data
  return <section className="ui-panel record-panel" aria-label="敏感操作日志">
    <RecordControls query={query} person={person} clearPerson={() => {select(); setPage(1)}}
      reset={changed || category || level || result || person ? clear : undefined}>
      {keyword('搜索操作人、操作名或对象编号')}
      <Select aria-label="操作类别" value={category} onChange={e => { setCategory(e.target.value as EventCategory | ''); setPage(1) }}>
        <option value="">全部类别</option>
        {Object.entries(eventCategories).map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </Select>
      <Select aria-label="执行结果" value={result} onChange={e => { setResult(e.target.value as typeof result); setPage(1) }}>
        <option value="">全部结果</option><option value="success">成功或已处理</option><option value="failed">失败或中断</option><option value="pending">待核实或处理中</option>
      </Select>
      <button type="button" className="event-high-toggle" aria-pressed={level === 'high'} onClick={() => {setLevel(level ? '' : 'high'); setPage(1)}}>
        <Icon name="flag" />只看重点</button>
    </RecordControls>
    {data && <div className="event-summary">
      <span>共 <b>{valueText(data.total)}</b> 条</span>
      <span className="event-priority"><Icon name="flag"/>重点关注 <b>{valueText(data.high)}</b></span>
      <span className="event-failed">失败或中断 <b>{valueText(data.failed)}</b></span>
      <small>重点标识按操作影响划分，与执行结果分别统计。</small>
    </div>}
    <RecordBody query={query} setPage={setPage} empty="没有符合条件的敏感操作">{page => <>
      <table className="record-table event-table" aria-label="敏感操作记录">
        <thead><tr><th>操作时间</th><th>操作人</th><th>操作 / 对象</th><th>变更摘要</th><th>执行结果</th><th>详情</th></tr></thead>
        <tbody>{page.items.map(row => <tr key={row.id}>
          <td data-label="操作时间"><Timestamp date={dateOf(row.ts)} ts={row.ts}/></td>
          <td data-label="操作人"><ActorName person={row}/></td>
          <td data-label="操作 / 对象"><div className="event-action">
            <i className={row.level === 'high' ? 'high' : undefined}><Icon name={symbols[row.category]}/></i>
            <div><b>{row.action}</b><small>{row.level === 'high' && <em>重点 · </em>}{row.target}</small></div></div></td>
          <td data-label="摘要"><span className="event-desc">{row.summary}</span></td>
          <td data-label="执行结果"><Result event={row}/></td>
          <td><button type="button" className="ui-link" aria-label={`查看操作 #${row.id} ${personName(row)}`} onClick={() => setEvent(row)}>查看</button></td>
        </tr>)}</tbody>
      </table>
      {event && <EventDetail event={event} onClose={() => setEvent(undefined)} select={row => { select(row); setPage(1) }}/>}
    </>}</RecordBody>
  </section>
}
