import { useState } from 'react'
import type { Member, Period } from '../../api/usage'
import { formatBytes } from '../../lib/terms'
import { Button, Dialog, Icon, Select } from '../ui'
import { valueText, withUnit } from './metrics'
import { ActorName, Facts, Figures, type Investigate, personName, RecordBody, RecordControls, useRecordFilter, useRecords } from './records'

export function MemberRecords({ period, open }: { period: Period; open: Investigate }) {
  const { filter, setPage, keyword, reset, changed } = useRecordFilter(period)
  const [order, setOrder] = useState('files')
  const [person, setPerson] = useState<Member>()
  const query = useRecords('members', { ...filter, order })
  const sorts = { files: '上传数量', bytes: '上传容量', searches: '检索次数', projects: '入库项目', active_days: '活跃天数', last_active: '最近活跃' }
  return <section className="ui-panel record-panel" aria-label="团队成员">
    <RecordControls query={query} reset={changed || order !== 'files' ? () => { reset(); setOrder('files') } : undefined}>
      {keyword('搜索成员姓名或账号')}
      <Select aria-label="成员排序" value={order} onChange={event => { setOrder(event.target.value); setPage(1) }}>
        {Object.entries(sorts).map(([key, text]) => <option key={key} value={key}>{text} ↓</option>)}
      </Select>
    </RecordControls>
    <RecordBody query={query} setPage={setPage} empty="没有符合条件的成员记录">{data => <>
      <Figures items={[[ '活跃人数', data.active, 'users'], ['上传人数', data.uploaders, 'upload'], ['搜索次数', data.searches, 'search'], ['新增入库项目', data.projects, 'folder']]} />
      <table className="record-table member-table" aria-label="成员使用明细">
        <thead><tr><th>成员</th><th>活跃天数</th><th>上传文件</th><th>上传容量</th><th>搜索次数</th><th>新增入库</th><th>详情</th></tr></thead>
        <tbody>{data.items.map(row => <tr key={row.user_id}>
          <td data-label="成员"><ActorName person={row}/></td>
          <td data-label="活跃天数">{valueText(row.active_days)} 天<small>{row.last_active && '最近 ' + row.last_active.slice(5)}</small></td>
          <td data-label="上传文件">{row.files ? <button type="button" className="member-bar" aria-label={`查看${personName(row)}上传的 ${row.files} 个文件`}
            onClick={() => open('uploads', row)}>{valueText(row.files)} 个<Icon name="right"/>
            <span><i style={{ width: row.files / data.max_files * 100 + '%' }} /></span></button> : '0 个'}</td>
          <td data-label="上传容量">{formatBytes(row.bytes)}</td><td data-label="搜索次数">{valueText(row.searches)} 次</td>
          <td data-label="新增入库">{valueText(row.projects)} 个</td>
          <td><button type="button" className="ui-link" aria-label={'查看成员 ' + row.username} onClick={() => setPerson(row)}>查看</button></td>
        </tr>)}</tbody>
      </table>
      {person && <Dialog title="成员使用详情" open onClose={() => setPerson(undefined)}>
        <div className="record-detail"><ActorName person={person}/>
          <Facts rows={[['统计区间', period.start === period.end ? period.end : period.start + ' 至 ' + period.end],
            ['活跃天数', withUnit(person.active_days, '天')], ['最近活跃', person.last_active],
            ['上传', withUnit(person.files, '个文件') + ' · ' + formatBytes(person.bytes)],
            ['上传来源', `新项目 ${person.new_files} · 补充 ${person.extra_files} · 追加主图 ${person.main_files}`],
            ['首次入库', withUnit(person.projects, '个项目')], ['搜索方式', `快速 ${person.quick} 次 · 智能 ${person.semantic} 次`],
            ['搜索结果', `有结果 ${person.searches - person.zero - person.failed - person.pending} · 零结果 ${person.zero} · 失败 ${person.failed} · 待回执 ${person.pending}`]]}/>
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => open('uploads', person)} disabled={!person.files}>查看上传文件</Button>
            <Button primary={false} onClick={() => open('sensitive', person)}>查看敏感操作</Button>
          </div>
        </div>
      </Dialog>}
    </>}</RecordBody>
  </section>
}
