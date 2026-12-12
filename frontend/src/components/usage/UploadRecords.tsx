import { useState } from 'react'
import type { Period, Person, Source, UploadedFile } from '../../api/usage'
import { formatBytes } from '../../lib/terms'
import { Button, Dialog, Icon, Select } from '../ui'
import { valueText } from './metrics'
import { ActorName, Facts, Figures, personName, RecordBody, RecordControls, timeOf, Timestamp, uploadSources, useRecordFilter, useRecords } from './records'

function FileName({ file }: { file: UploadedFile }) {
  const ext = file.file_name?.split('.').at(-1)?.toLowerCase()
  const kind = /^(jpg|jpeg|png|gif|webp|tiff?|heic|svg)$/.test(ext || '') ? 'image' : 'file'
  return <div className="usage-file"><i className={kind}><Icon name={kind} /></i><div>
    <b title={file.file_name || undefined}>{file.file_name || '历史文件名未保留'}</b>
    <small>{formatBytes(file.size)} · {uploadSources[file.category]}</small>
  </div></div>
}

export function UploadRecords({ period, team, person, select }: {
  period: Period; team: boolean; person?: Person; select: (person?: Person) => void
}) {
  const { filter, setPage, keyword, changed, reset } = useRecordFilter(period, person)
  const [category, setCategory] = useState<Source | ''>('')
  const [file, setFile] = useState<UploadedFile>()
  const query = useRecords('uploads', { ...filter, scope: team ? 'team' : 'self', category: category || undefined })
  const clear = () => { setCategory(''); reset(); select() }
  const changePerson = (person?: Person) => {
    select(person && { user_id: person.user_id, username: person.username, display_name: person.display_name })
    setPage(1)
  }
  return <section className="ui-panel record-panel" aria-label="上传记录">
    <RecordControls query={query} person={person} clearPerson={() => changePerson()} reset={changed || category || person ? clear : undefined}>
      {keyword(team ? '搜索姓名、文件、批次或项目' : '搜索文件、批次或项目')}
      <Select aria-label="上传来源" value={category} onChange={event => {setCategory(event.target.value as Source | ''); setPage(1)}}>
        <option value="">全部上传来源</option>{Object.entries(uploadSources).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </Select>
    </RecordControls>
    <RecordBody query={query} setPage={setPage} empty="没有符合条件的上传记录">{data => <>
      <Figures items={[[team ? '上传人数' : '新项目文件', team ? data.users : data.new_files, team ? 'users' : 'folder'],
        ['上传文件', data.total, 'file'], ['上传容量', formatBytes(data.bytes), 'upload'], ['已识别批次', data.batches, 'list']]} />
      {data.untimed_files > 0 && <p className="record-note">其中 {valueText(data.untimed_files)} 个历史文件只记录了日期。
        {data.unknown_files > 0 && `有 ${valueText(data.unknown_files)} 个文件无法核实所属批次，仍计入文件数和容量。`}</p>}
      {team && !person && data.people.length > 1 && <div className="record-people" aria-label="按上传人筛选">
        <span>上传人</span>{data.people.slice(0, 5).map(row => <button key={row.user_id} type="button" onClick={() => changePerson(row)}
          title={row.username + ' · ' + formatBytes(row.bytes)}>{personName(row)} <b>{valueText(row.files)}</b></button>)}
        {data.people.length > 5 && <Select aria-label="选择其他上传人" value="" onChange={e => changePerson(data.people.find(row => row.user_id === Number(e.target.value)))}>
          <option value="">更多成员</option>{data.people.slice(5).map(row => <option key={row.user_id} value={row.user_id}>{personName(row)} · {row.username}</option>)}</Select>}
      </div>}
      <table className="record-table upload-table" aria-label="上传文件明细">
        <thead><tr><th>上传时间</th>{team && <th>上传人</th>}<th>文件 / 来源</th><th>企业 / 项目</th><th>批次 / 当前状态</th><th>详情</th></tr></thead>
        <tbody>{data.items.map((row, i) => <tr key={i}>
          <td data-label="上传时间"><Timestamp date={row.day} ts={row.uploaded_at}/></td>
          {team && <td data-label="上传人"><ActorName person={row}/></td>}
          <td data-label="文件"><FileName file={row}/></td>
          <td data-label="企业 / 项目"><b>{[row.company_name, row.project_name].filter(Boolean).join(' · ') || '项目信息未保留'}</b>
            <small>{row.project_code || '—'}</small></td>
          <td data-label="批次"><b>{row.batch_no || '批次未核实'}</b><small>{row.batch_status || '状态未知'}</small></td>
          <td><button type="button" className="ui-link" aria-label={'查看文件 ' + (row.file_name || i + 1)} onClick={() => setFile(row)}>查看</button></td>
        </tr>)}</tbody>
      </table>
      {file && <Dialog title="上传详情" open onClose={() => setFile(undefined)}>
        <div className="record-detail">
          <FileName file={file}/>
          <Facts rows={[[ '上传人', <ActorName person={file}/> ], ['上传时间', file.day + (file.uploaded_at ? ' ' + timeOf(file.uploaded_at) + ' · 北京时间' : ' · 仅记录日期')],
            ['上传来源', uploadSources[file.category]], ['文件大小', valueText(file.size) + ' 字节'], ['项目内路径', file.rel_path],
            ['企业名称', file.company_name], ['项目名称', file.project_name], ['项目编号', file.project_code],
            ['上传批次', file.batch_no], ['批次当前状态', file.batch_status]]}/>
          <div className="flex flex-wrap gap-2">
            {team && !person && <Button primary={false} onClick={() => { changePerson(file); setFile(undefined) }}>只看此人上传</Button>}
            {team && file.batch_id && <a className="ui-button ui-secondary" href={'/batches/' + file.batch_id} target="_blank" rel="noopener noreferrer">查看批次<Icon name="right"/></a>}
          </div>
        </div>
      </Dialog>}
    </>}</RecordBody>
  </section>
}
