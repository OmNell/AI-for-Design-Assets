import { Icon, ErrorState, LoadingState } from '../ui'
import { type Investigate, personName, timeOf, useRecords } from './records'
import { Result } from './SensitiveRecords'

export function RecentRecords({ date, open, covered }: { date: string; open: Investigate; covered: boolean }) {
  const period = { start: date, end: date, page: 1, page_size: 3 }
  const uploads = useRecords('uploads', { ...period, scope: 'team' }, covered)
  const events = useRecords('sensitive', period)
  return <div className="record-recent">
    <section className="ui-panel">
      <header className="usage-panel-head"><h2>最近上传</h2>
        {covered && <button className="ui-link" type="button" onClick={() => open('uploads')}>全部上传<Icon name="right"/></button>}</header>
      {!covered ? <p>当日尚未开始采集上传记录</p> : uploads.isError ? <ErrorState retry={() => void uploads.refetch()}>{uploads.error.message}</ErrorState>
        : uploads.isPending ? <LoadingState/> : uploads.data.total ? <ul>{uploads.data.items.map((row, i) => <li key={i}>
          <time>{row.uploaded_at ? timeOf(row.uploaded_at) : '仅日期'}</time>
          <div><b>{row.file_name || '历史文件名未保留'}</b><small>{personName(row)} · {row.project_name || row.batch_no || '批次未核实'}</small></div>
          <button type="button" className="ui-link" onClick={() => open('uploads', row)}>此人上传</button>
        </li>)}</ul> : <p>当日没有上传记录</p>}
    </section>
    <section className="ui-panel">
      <header className="usage-panel-head"><h2>敏感操作</h2>
        <button className="ui-link" type="button" onClick={() => open('sensitive')}>查看记录<Icon name="right"/></button></header>
      {events.isError ? <ErrorState retry={() => void events.refetch()}>{events.error.message}</ErrorState>
        : events.isPending ? <LoadingState/> : events.data.total ? <ul>{events.data.items.map(row => <li key={row.id}>
          <time>{timeOf(row.ts)}</time>
          <div><b>{row.level === 'high' && <em>重点 · </em>}{row.action}</b><small>{personName(row)} · {row.target}</small></div>
          <Result event={row}/>
        </li>)}</ul> : <p>当日没有记录到敏感操作</p>}
    </section>
  </div>
}
