import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'
import { useRemixAvailable } from '../components/remix/RemixEntry'
import { changeIndex, searchModeLabels } from '../api/search'
import { Button, Dialog, Panel, Table as DataTable } from '../components/ui'
import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router'
import {
  ackFinding, getJobs, backupDownload, createRepairs, executeCleanup, exportLogs, getBackups, getBackupSchedule, getCleanup, getErrors,
  getFindings, getOpsLogs, getRepairs, getRuns, getSearchLogs, getSystem, previewCleanup, rebuildThumbs,
  retrySystem, runMaintenance, saveSystem, type CleanupPreview, type SystemJob, type SystemParameters,
} from '../api/maintenance'
import { getAdminBatches, type BatchSummary } from '../api/upload'
import { operationHref, operationLabels } from '../api/operations'
import { changeOwner } from '../api/review'
import { OwnerModal } from '../components/review/ReviewModals'
import { AdminLinks } from '../components/AdminLinks'
import { formatBytes } from '../lib/terms'
import { UploadControls, UploadMonitor, validUploadThresholds } from '../components/UploadControls'

const linkClass = 'text-sm text-blue-700 underline underline-offset-4'
const tabs = { inspection: '巡检报告', backup: '备份', cleanup: '临时区清理', batches: '批次管理', jobs: '后台任务', errors: '异常任务', logs: '操作日志', search: '搜索日志', settings: '系统参数', tools: '维护工具' }
const kindNames: Record<string, string> = { moved: '违规移动', modified: '内容变化', unregistered: '未登记', missing: '文件丢失',
  thumb: '批次缩略图', ai_tag_batch: '批次打标', postop: '正式资产变更', ingest: '入库', asset_recovery: '资产恢复',
  briefing_collect: '运营简报统计', briefing_analyze: '简报分析', briefing_send: '钉钉投递',
  archive_broken: '档案异常', inspection: '巡检', backup: '备份', catalog_thumb: '缩略图重建',
  embed_index: '向量候选索引', field_index: '独立字段向量', embedding: '商品向量', ai_stalled: 'AI 处理停滞', ai_tag_product: 'AI 识图', review_submit: '提交审核核验', remix_prompt: '二创提示词生成' }
const time = (value: string | null, timeZone?: string) => value ?
  new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z').toLocaleString('zh-CN', { timeZone }) : '—'
const message = (reason: unknown) => reason instanceof Error ? reason.message : '操作失败，请稍后重试'

function Load({ loading, error, children }: { loading: boolean; error: unknown; children: ReactNode }) {
  if (loading) return <p role="status" className="text-sm">正在读取…</p>
  if (error) return <p role="alert" className="text-red-800">{message(error)}</p>
  return <>{children}</>
}
function Table({ columns, children }: { columns: string[]; children: ReactNode }) {
  return <DataTable><thead><tr>{columns.map(label => <th key={label}>{label}</th>)}</tr></thead>
    <tbody>{children}</tbody></DataTable>
}
function Quiet({ children }: { children: ReactNode }) { return <p className="text-sm text-slate-600">{children}</p> }

function Trigger({ kind }: { kind: SystemJob }) {
  const available = useFeatureVisibility()
  const cache = useQueryClient()
  const job = useMutation({ mutationFn: () => runMaintenance(kind),
    onSuccess: () => { void cache.invalidateQueries({ queryKey: ['maintenance'] }) } })
  return <div className="flex items-center gap-3">
    {available(`ops.${kind}_manual`, false) && <Button disabled={job.isPending} onClick={() => job.mutate()}>立即{kind === 'backup' ? '备份' : '巡检'}</Button>}
    {job.isSuccess && <span role="status" className="text-sm">任务已进入队列</span>}
    {job.error && <span role="alert" className="text-sm text-red-800">{message(job.error)}</span>}
  </div>
}

function Inspection() {
  const available = useFeatureVisibility()
  const [run, setRun] = useState('')
  const [kind, setKind] = useState('')
  const [project, setProject] = useState('')
  const [state, setState] = useState('all')
  const [page, setPage] = useState(1)
  const [runPage, setRunPage] = useState(1)
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const invalidDates = !!start && !!end && start > end
  const cache = useQueryClient()
  const dates = new URLSearchParams()
  if (start) dates.set('start_date', start)
  if (end) dates.set('end_date', end)
  const runParams = new URLSearchParams(dates)
  runParams.set('page', String(runPage))
  const runs = useQuery({ queryKey: ['maintenance', 'runs', runParams.toString()],
    queryFn: () => getRuns(runParams.toString()), enabled: !invalidDates, refetchInterval: 4000 })
  const params = new URLSearchParams(dates)
  params.set('status', state)
  params.set('page', String(page))
  if (run) params.set('run_id', run)
  if (kind) params.set('kind', kind)
  if (project) params.set('project', project)
  const findings = useQuery({ queryKey: ['maintenance', 'findings', params.toString()], queryFn: () => getFindings(params.toString()),
    enabled: !invalidDates, refetchInterval: runs.data?.some(row => ['running', 'queued'].includes(row.status)) ? 4000 : false })
  const ack = useMutation({ mutationFn: ackFinding, onSuccess: () => { void cache.invalidateQueries({ queryKey: ['maintenance', 'findings'] }); void cache.invalidateQueries({ queryKey: ['todos'] }) } })
  return <div className="space-y-4">
    <Trigger kind="inspection" />
    <div className="flex flex-wrap items-end gap-3">
      <label className="text-sm">巡检开始日期<input className="field" type="date" value={start}
        onChange={event => { setStart(event.target.value); setRun(''); setRunPage(1); setPage(1) }} /></label>
      <label className="text-sm">巡检结束日期<input className="field" type="date" value={end}
        onChange={event => { setEnd(event.target.value); setRun(''); setRunPage(1); setPage(1) }} /></label>
      <p className="text-xs text-slate-500">北京时间，含起止日</p>
    </div>
    {invalidDates ? <p role="alert" className="text-sm text-red-800">巡检开始日期不能晚于结束日期。</p> : <>
    <Load loading={runs.isPending} error={runs.error}>
      <Table columns={['运行', '状态', '扫描项目／文件', '异常／自动纠正', '耗时', '失败原因']}>
        {runs.data?.map(row => <tr key={row.id}><td><button className={linkClass} onClick={() => { setRun(String(row.id)); setPage(1) }}>#{row.id} {time(row.started_at)}</button></td>
          <td>{row.status}</td><td>{row.summary.projects ?? '—'}／{row.summary.files ?? '—'}</td>
          <td>{row.summary.count ?? '—'}／{row.summary.auto_fixed ?? '—'}
            {!!row.summary.kinds && <small className="block">{Object.entries(row.summary.kinds).map(([key, count]) => `${kindNames[key] ?? key} ${count}`).join(' · ')}</small>}</td>
          <td>{row.summary.elapsed_ms ? `${row.summary.elapsed_ms} ms` : '—'}</td><td>{row.error ?? '—'}</td></tr>)}
      </Table>{runs.data?.length === 0 && <Quiet>没有符合日期条件的巡检报告。</Quiet>}
      <Pager page={runPage} setPage={setRunPage} more={runs.data?.length === 100} />
    </Load>
    <div className="grid grid-cols-4 gap-2">
      <label className="text-sm">巡检批次<select className="field" value={run} onChange={event => { setRun(event.target.value); setPage(1) }}>
        <option value="">全部批次</option>{run && !runs.data?.some(row => String(row.id) === run) && <option value={run}>#{run}</option>}
        {runs.data?.map(row => <option key={row.id} value={row.id}>#{row.id}</option>)}</select></label>
      <label className="text-sm">异常类型<select className="field" value={kind} onChange={event => { setKind(event.target.value); setPage(1) }}>
        <option value="">全部类型</option>{['moved', 'modified', 'unregistered', 'missing', 'archive_broken'].map(value => <option key={value} value={value}>{kindNames[value]}</option>)}</select></label>
      <label className="text-sm">项目 ID<input className="field" type="number" min={1} value={project} onChange={event => { setProject(event.target.value); setPage(1) }} /></label>
      <label className="text-sm">处理状态<select className="field" value={state} onChange={event => { setState(event.target.value); setPage(1) }}>
        <option value="all">全部</option><option value="open">待知悉</option><option value="ack">已知悉</option><option value="repaired">已修复</option></select></label>
    </div>
    <Load loading={findings.isPending} error={findings.error}>
      <Table columns={['时间与类型', '实际路径', '详情与处理记录', '操作']}>{findings.data?.map(item => <tr key={item.id}>
        <td>{time(item.created_at)}<br />{kindNames[item.kind] ?? item.kind}</td><td className="break-all">{item.path}</td>
        <td><details><summary className="cursor-pointer">{item.auto_fixed ? '已纠正实际路径' : item.resolved_at ? '已修复' : item.acknowledged_at ? '已知悉' : '查看详情'}</summary>
          <p className="break-all">{item.detail}</p>{item.acknowledged_at && <p>账号 #{item.acknowledged_by} · {time(item.acknowledged_at)}</p>}</details></td>
        <td>{item.project_id && <Link className={linkClass} to={`/projects/${item.project_id}`}>项目</Link>}
          {!item.resolved_at && item.kind === 'archive_broken' && available('ops.archive_repair') &&
            <Link className="ui-button ui-secondary" to="/archive/repairs">申请双审修复</Link>}
          {!item.resolved_at && item.kind === 'modified' && item.project_id && item.file_id &&
            available('postop.supplement') && available('postop.replace') &&
            <div className="mt-2 text-xs text-slate-600">
              对有效文件，可上传与巡检结果一致的同名文件并选择替换，提交两级审核。
              <Link className="ui-button ui-secondary" to={`/upload?project=${item.project_id}`}>发起补充替换</Link>
            </div>}
          {available('ops.findings_ack', false) && !item.acknowledged_at && !item.resolved_at && <Button primary={false} disabled={ack.isPending} onClick={() => ack.mutate(item.id)}>标记已知悉</Button>}</td>
      </tr>)}</Table>
      {findings.data?.length === 0 && <Quiet>没有符合筛选条件的发现。</Quiet>}
      <Pager page={page} setPage={setPage} more={findings.data?.length === 100} />
    </Load></>}
    {ack.error && <p role="alert" className="text-red-800">{message(ack.error)}</p>}
  </div>
}

function Backups() {
  const available = useFeatureVisibility()
  const backups = useQuery({ queryKey: ['maintenance', 'backup'], queryFn: getBackups, refetchInterval: 5000 })
  const schedule = useQuery({ queryKey: ['maintenance', 'backup-schedule'], queryFn: getBackupSchedule, refetchInterval: 5000 })
  return <div className="space-y-4">
    {schedule.data?.write_blocked_reason
      ? <p role="status" className="rounded-lg bg-amber-50 p-3 text-sm text-amber-900">{schedule.data.write_blocked_reason}</p>
      : <Trigger kind="backup" />}
    <Load loading={schedule.isPending} error={schedule.error}>
      {schedule.data && <dl className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
        <div><dt className="text-slate-600">上次成功备份</dt><dd>{time(schedule.data.last_success_at, 'Asia/Shanghai')}</dd></div>
        <div><dt className="text-slate-600">下次计划备份（北京时间）</dt><dd>{time(schedule.data.next_scheduled_at, 'Asia/Shanghai')}
          {(schedule.data.paused || !available('ops.backup_schedule', false)) && '（定时备份已暂停）'}</dd></div>
        <div><dt className="text-slate-600">定时备份开关</dt><dd>{available('ops.backup_schedule', false) ? '开启' : '关闭'}</dd></div>
        <div><dt className="text-slate-600">实际执行状态</dt>
          <dd>{schedule.data.paused || !available('ops.backup_schedule', false) ? '已暂停' : '可按计划执行'}</dd></div>
      </dl>}
    </Load>
    <Quiet>归档包含用于恢复的密钥。仅授权管理员可下载，请存放于受限位置。</Quiet>
    <Load loading={backups.isPending} error={backups.error}>
      <Table columns={['备份包', '大小', '状态', '验证时间', '下载']}>{backups.data?.map(row => <tr key={row.id}>
        <td>{row.name}</td><td>{row.size === null ? '—' : formatBytes(row.size)}</td><td>{row.error ?? row.status}</td><td>{time(row.verified_at)}</td>
        <td>{available('ops.backup_download', false) && row.verified_at && <a className="ui-button ui-secondary" href={backupDownload(row.id)}>下载已验证备份</a>}</td></tr>)}</Table>
      {backups.data?.length === 0 && <Quiet>尚无备份记录。</Quiet>}
    </Load></div>
}

function cleanupSummary(plan: CleanupPreview) {
  const directories = plan.entries.filter(row => row.kind === 'directory')
  const files = plan.entries.length - directories.length
  const hasRoot = directories.some(row => row.path === plan.target)
  return hasRoot ? `${files} 个文件、${directories.length - 1} 个子目录及批次目录` : `${files} 个文件`
}

function Cleanup() {
  const available = useFeatureVisibility()
  const cache = useQueryClient()
  const [code, setCode] = useState('')
  const [plan, setPlan] = useState<CleanupPreview | null>(null)
  const targets = useQuery({ queryKey: ['maintenance', 'cleanup'], queryFn: getCleanup })
  const preview = useMutation({ mutationFn: previewCleanup, onSuccess: value => { setCode(''); setPlan(value) } })
  const execute = useMutation({
    mutationFn: (confirmed: CleanupPreview) => executeCleanup(confirmed.id, code),
    onSettled: () => {
      setPlan(null)
      setCode('')
      void cache.invalidateQueries({ queryKey: ['maintenance', 'cleanup'] })
      void cache.invalidateQueries({ queryKey: ['maintenance', 'oplog'] })
    },
  })
  return <div className="space-y-4">
    <Quiet>终态批次可清理清单内的文件、子目录及批次目录。孤儿文件按单个文件核对，使用当前管理员的 NAS 权限执行。</Quiet>
    {execute.isSuccess && <p role="status" className="text-sm text-emerald-800">{execute.data.target} 清理完成。已移除{cleanupSummary(execute.data)}。</p>}
    {execute.error && <p role="alert" className="text-red-800">{execute.variables?.target} · {message(execute.error)}</p>}
    {preview.error && <p role="alert" className="text-red-800">{message(preview.error)}</p>}
    <Load loading={targets.isPending} error={targets.error}><Table columns={['批次／文件', '项目及责任人', '状态', '占用', '批次最后活动', '最近清理时间', '操作']}>
      {targets.data?.map(row => {
        const emptyBatch = row.batch_id != null && row.files === 0
        return <tr key={row.key}><td>{row.label}<br /><span className="text-xs text-slate-600">{row.kind}</span></td>
          <td>{row.project_code ?? '—'} · {row.owner ?? '—'}</td><td>{row.status}</td>
          <td>{emptyBatch ? '仅剩空目录' : `${row.files} 个文件 · ${formatBytes(row.size)}`}
            {row.batch_id != null && <small className="block">{row.directories} 个子目录</small>}</td>
          <td>{time(row.updated_at)}</td><td>{time(row.last_cleanup_at)}</td>
          <td><Button primary={false} disabled={!row.eligible || preview.isPending || execute.isPending} onClick={() => {
            execute.reset()
            preview.mutate(row.key)
          }}>{emptyBatch && available('ops.cleanup_execute', false) ? '清理空目录' : '核对清单'}</Button></td>
        </tr>
      })}</Table>
      {targets.data?.length === 0 && <Quiet>临时区没有可显示的批次或文件。</Quiet>}
    </Load>
    {plan && <Dialog open title="核对临时区清理清单" closeLabel="关闭" onClose={() => setPlan(null)}
      action={available('ops.cleanup_execute', false) && <Button danger disabled={code !== plan.target} loading={execute.isPending}
        onClick={() => execute.mutate(plan)}>确认清理</Button>}>
      <p className="break-all font-semibold">{plan.target}</p>
      <p className="my-2 text-sm">将移除{cleanupSummary(plan)}，文件合计 {formatBytes(plan.entries.reduce((total, row) => total + row.size, 0))}。</p>
      <ul className="max-h-56 overflow-auto rounded border p-2 text-sm">{plan.entries.map(row =>
        <li key={row.path} className="flex gap-2 py-1"><span className="shrink-0 text-slate-600">
          {row.kind === 'directory' ? row.path === plan.target ? '批次目录' : '子目录' : '文件'}</span>
          <span className="break-all">{row.path}{row.kind !== 'directory' && ` · ${formatBytes(row.size)}`}</span></li>)}</ul>
      {available('ops.cleanup_execute', false) ? <label className="mt-4 block text-sm">输入 <strong>{plan.target}</strong> 二次确认
        <input className="field mt-2" value={code} disabled={execute.isPending} onChange={event => setCode(event.target.value)} /></label>
        : <UnderConstruction>仍可核对清单</UnderConstruction>}
    </Dialog>}
  </div>
}

function Pager({ page, setPage, more }: { page: number; setPage: (page: number) => void; more?: boolean }) {
  return <div className="mt-3 flex items-center gap-3 text-sm">
    <Button primary={false} disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</Button>
    <span>第 {page} 页</span><Button primary={false} disabled={!more} onClick={() => setPage(page + 1)}>下一页</Button>
  </div>
}

function Logs({ search }: { search: boolean }) {
  const available = useFeatureVisibility()
  const [values, setValues] = useState<Record<string, string>>({})
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [page, setPage] = useState(1)
  const parameters = new URLSearchParams({ ...filters, page: String(page) })
  const ops = useQuery({ queryKey: ['maintenance', 'oplog', parameters.toString()], queryFn: () => getOpsLogs(parameters.toString()), enabled: !search })
  const searches = useQuery({ queryKey: ['maintenance', 'search-logs', parameters.toString()], queryFn: () => getSearchLogs(parameters.toString()), enabled: search })
  const state = search ? searches : ops
  const fields: Array<[string, string, string]> = [['since', '开始时间', 'datetime-local'], ['until', '结束时间', 'datetime-local'], ['user_id', '操作人 ID', 'number']]
  if (!search) fields.push(['submission_id', '送审单号', 'number'], ['action', '动作', 'text'], ['object_type', '对象类型', 'text'], ['object_id', '对象 ID', 'text'], ['result', '结果', 'text'])
  const submit = (event: FormEvent) => {
    event.preventDefault()
    setFilters(Object.fromEntries(Object.entries(values).filter(([, value]) => value).map(([key, value]) =>
      [key, ['since', 'until'].includes(key) ? new Date(value).toISOString() : value])))
    setPage(1)
  }
  return <div className="space-y-4">
    <form onSubmit={submit} className="grid grid-cols-2 items-end gap-3 2xl:grid-cols-4">{fields.map(([key, label, type]) =>
      <label className="text-sm" key={key}>{label}<input className="field mt-1" type={type} min={key === 'submission_id' ? 1 : undefined} value={values[key] ?? ''} onChange={event => setValues({ ...values, [key]: event.target.value })} /></label>)}
      {search && <label className="text-sm"><input type="checkbox" checked={values.unclicked === 'true'} onChange={event => setValues({ ...values, unclicked: event.target.checked ? 'true' : '' })} /> 只看无点击记录</label>}
      <div className="flex items-center gap-3"><Button type="submit">查询</Button>{available(search ? 'ops.searchlog_export' : 'ops.oplog_export', false) && <a className="ui-button ui-secondary" href={exportLogs(search, parameters.toString())}>{search ? '导出无点击查询' : '导出 CSV'}</a>}</div>
    </form>
    {search && <Quiet>无点击记录可用于整理检索题目，单凭这一项无法判断检索质量。</Quiet>}
    <Load loading={state.isPending} error={state.error}>
      {search ? <Table columns={['查询时间', '账号', '查询', '检索模式', '结果／点击', '耗时', '降级提示']}>{searches.data?.items.map(row => <tr key={row.id}>
        <td>{time(row.ts)}</td><td>{row.username ?? row.user_id}</td><td>{row.query}</td><td>{searchModeLabels[row.mode]}</td><td>{row.result_count}／{row.clicks}</td>
        <td>{row.duration_ms} ms</td><td>{row.warnings.join('、') || '—'}</td></tr>)}</Table>
        : <Table columns={['操作时间', '账号／角色', '动作', '对象', '回执', '结果／来源', '详情']}>{ops.data?.items.map(row => <tr key={row.id}>
          <td>{time(row.ts)}</td><td>{row.username ?? row.user_id ?? '系统'}／{row.role}</td><td>{row.action}</td>
          <td>{row.object_type} #{row.object_id ?? '—'}</td>
          <td>{row.submission_id ? <button type="button" className="rounded border border-blue-200 px-2 py-1 text-blue-800" onClick={() => {
            const next = { submission_id: String(row.submission_id) }
            setValues(next); setFilters(next); setPage(1)
          }}>送审单 #{row.submission_id}</button> : row.request_receipt_id ? `请求回执 #${row.request_receipt_id}` : '—'}</td>
          <td>{row.result}／{row.client_host}{row.result_message && <p className="mt-1 break-words text-sm text-slate-700">{row.result_message}</p>}</td>
          <td><details><summary>查看</summary><pre className="max-w-sm whitespace-pre-wrap break-all text-xs">{JSON.stringify({ 变更前: row.before, 变更后: row.after }, null, 2)}</pre></details></td></tr>)}</Table>}
      <p className="mt-2 text-sm">共 {state.data?.total ?? 0} 条</p>
      <Pager page={page} setPage={setPage} more={page * 50 < (state.data?.total ?? 0)} />
    </Load>
  </div>
}

function Errors() {
  const available = useFeatureVisibility()
  const remixAvailable = useRemixAvailable()
  const cache = useQueryClient()
  const [source, setSource] = useState('all')
  const [page, setPage] = useState(1)
  const errors = useQuery({ queryKey: ['maintenance', 'errors', source, page], queryFn: () => getErrors(source, page) })
  const retry = useMutation({ mutationFn: retrySystem, onSuccess: () => { void cache.invalidateQueries({ queryKey: ['maintenance'] }) } })
  const retryVector = useMutation({
    mutationFn: ({ generation, productId }: { generation: number; productId?: number }) => changeIndex(generation, 'retry', productId),
    onSuccess: () => { void cache.invalidateQueries({ queryKey: ['maintenance', 'errors'] }); void cache.invalidateQueries({ queryKey: ['vector-indexes'] }) },
  })
  return <div><label className="text-sm">异常来源<select className="field ml-2" value={source} onChange={event => { setSource(event.target.value); setPage(1) }}>
    {Object.entries({ all: '全部', jobs: '后台任务', alerts: 'AI 停滞', batches: '异常批次', vectors: '向量', findings: '巡检发现' }).map(([key, label]) =>
      <option key={key} value={key}>{label}</option>)}</select></label>
    <Load loading={errors.isPending} error={errors.error}>
    <Table columns={['异常', '原因', '相关对象', '处理入口']}>{errors.data?.items.map((row, index) => <tr key={`${row.kind}-${row.object_id}-${index}`}>
      <td>{kindNames[row.kind] ?? row.kind}</td><td className="break-all">{row.reason}{row.kind === 'thumb' && (row.retry === 'system' ? <ThumbRetryHelp /> : <Quiet>此任务已失效，请查看批次最新状态。</Quiet>)}</td>
      <td>{row.batch_id ? <Link className={linkClass} to={`/batches/${row.batch_id}`}>批次 #{row.batch_id}</Link> : `#${row.object_id}`}</td>
      <td>{available('ops.job_retry', false) && row.retry === 'system' && row.job_id &&
        (row.retry_features ?? []).every(feature => available(feature, false)) &&
        <Button primary={false} disabled={retry.isPending} onClick={() => retry.mutate(row.job_id!)}>重试后台任务</Button>}
        {available('ops.vector_rebuild', false) && (row.retry === 'formal_vector' || row.retry === 'vector_index') && row.generation !== null &&
          <Button primary={false} disabled={retryVector.isPending} onClick={() => retryVector.mutate({
            generation: row.generation!, productId: row.retry === 'formal_vector' ? row.object_id : undefined,
          })}>{row.retry === 'formal_vector' ? '重试此商品向量' : '重试此索引代次'}</Button>}
        {row.retry === 'candidate' && <Link className="ui-button ui-secondary" to="/settings">{row.kind === 'field_index' ? '检查字段索引' : '检查候选索引'}</Link>}
        {row.kind === 'remix_prompt' && remixAvailable && <span>由方案本人在二创页面重试</span>}
        {row.retry === 'actor' && row.batch_id && <Link className="ui-button ui-secondary" to={`/batches/${row.batch_id}`}>{row.kind === 'review_submit' ? '查看原批次送审回执' : '由原操作人继续'}</Link>}
        {row.kind === 'archive_broken' && <Link className="ui-button ui-secondary" to="/archive/repairs">修复申请列表</Link>}</td>
    </tr>)}</Table>{errors.data?.total === 0 && <Quiet>暂无待处理异常。</Quiet>}
    {retry.error && <p role="alert" className="text-red-800">{message(retry.error)}</p>}
    {retry.isSuccess && <p role="status">任务已重新排队，请在后台任务中查看执行结果。</p>}
    {retryVector.error && <p role="alert" className="text-red-800">{message(retryVector.error)}</p>}
    {retryVector.isSuccess && <p role="status">已提交向量重试。</p>}
    <p className="mt-2 text-sm">共 {errors.data?.total} 条</p>
    <Pager page={page} setPage={setPage} more={page * 50 < (errors.data?.total ?? 0)} />
  </Load></div>
}

function ParametersForm({ initial }: { initial: SystemParameters }) {
  const available = useFeatureVisibility()
  const canEdit = available('ops.system_settings_edit', false)
  const [value, setValue] = useState(initial)
  const cache = useQueryClient()
  const save = useMutation({ mutationFn: saveSystem, onSuccess: result => { setValue(result); cache.setQueryData(['maintenance', 'system'], result) } })
  const counters = { session_hours: '登录会话小时数', overdue_days: '审核超期工作日', cooling_days: '普通作废后删除的冷静期（天）' } as const
  const locked = !canEdit || save.isPending
  const canSave = !locked && (!value.upload_policy || validUploadThresholds(value.upload_policy))
  return <form className="grid grid-cols-3 gap-4" onSubmit={event => { event.preventDefault(); if (canSave) save.mutate(value) }}
    onChange={() => { if (save.isSuccess || save.isError) save.reset() }}>
    <UploadControls value={value} saved={initial.upload_policy} onChange={setValue} disabled={locked} />
    {(Object.keys(counters) as Array<keyof typeof counters>).map(key => <label className="text-sm" key={key}>{counters[key]}
      <input disabled={locked} className="field mt-1" min={key === 'cooling_days' ? 30 : 1} required type="number" value={value[key]}
        onChange={event => setValue({ ...value, [key]: Number(event.target.value) })} /></label>)}
    <label className="text-sm">每日巡检时间<input disabled={locked} className="field mt-1" required type="time" value={value.inspection_time}
      onChange={event => setValue({ ...value, inspection_time: event.target.value })} /></label>
    <label className="text-sm">每日备份时间<input disabled={locked} className="field mt-1" required type="time" value={value.backup_time}
      onChange={event => setValue({ ...value, backup_time: event.target.value })} /></label>
    <div className="col-span-3 flex items-center gap-4"><span className="text-sm">中国标准时间（Asia/Shanghai，UTC+08:00）</span>
      {canEdit ? <Button disabled={!canSave} type="submit">保存系统参数</Button> : <UnderConstruction>仍可查看系统参数</UnderConstruction>}
      {save.isSuccess && <span role="status">已保存</span>}</div>
    {save.error && <p role="alert" className="col-span-3 text-red-800">{message(save.error)}</p>}
  </form>
}
function Parameters() {
  const data = useQuery({ queryKey: ['maintenance', 'system'], queryFn: getSystem })
  return <Load loading={data.isPending} error={data.error}>{data.data && <div className="space-y-5">
    {data.data.upload_policy && <UploadMonitor names={kindNames} />}
    <ParametersForm key={data.data.upload_policy ? 'policy' : 'legacy'} initial={data.data} />
  </div>}</Load>
}
function Tools() {
  const available = useFeatureVisibility()
  const [ids, setIds] = useState('')
  const submit = useMutation({ mutationFn: () => rebuildThumbs(ids.split(/[、，,\s]+/).filter(Boolean).map(Number)) })
  return <div className="space-y-4">
    {available('ops.thumbnail_rebuild', false) && <form className="flex items-end gap-3" onSubmit={event => { event.preventDefault(); submit.mutate() }}>
      <label className="text-sm">商品 ID（可填写多个）<input className="field mt-1" required value={ids} onChange={event => setIds(event.target.value)} /></label>
      <Button type="submit" disabled={submit.isPending}>重建缩略图</Button>
    </form>}
    {submit.isSuccess && <p role="status">正在使用本次登录的 NAS 权限重建缓存。</p>}
    {submit.error && <p role="alert" className="text-red-800">{message(submit.error)}</p>}
    <Link className={linkClass} to="/settings">模型与蓝绿向量索引管理</Link>
  </div>
}

export function MaintenancePage() {
  const [params, setParams] = useSearchParams()
  const key = params.get('tab') ?? 'inspection'
  const selected = Object.hasOwn(tabs, key) ? key as keyof typeof tabs : 'inspection'
  return <Panel><div className="space-y-5">
    <AdminLinks /><h1 className="text-2xl font-semibold">运营管理</h1>
    <nav aria-label="维护分类" className="flex flex-wrap gap-2">{(Object.keys(tabs) as Array<keyof typeof tabs>).map(tab =>
      <Button key={tab} onClick={() => setParams({ tab })} primary={selected === tab}>{tabs[tab]}</Button>)}</nav>
    {selected === 'inspection' && <Inspection />}
    {selected === 'backup' && <Backups />}
    {selected === 'cleanup' && <Cleanup />}
    {selected === 'batches' && <BatchManagement />}
    {selected === 'jobs' && <BackgroundJobs />}
    {selected === 'errors' && <Errors />}
    {selected === 'logs' && <Logs key="ops" search={false} />}
    {selected === 'search' && <Logs key="search" search />}
    {selected === 'settings' && <Parameters />}
    {selected === 'tools' && <Tools />}
  </div></Panel>
}

export function ArchiveRepairsPage() {
  const available = useFeatureVisibility()
  const cache = useQueryClient()
  const list = useQuery({ queryKey: ['archive-repairs'], queryFn: getRepairs, retry: false })
  const create = useMutation({ mutationFn: createRepairs, onSuccess: () => { void cache.invalidateQueries({ queryKey: ['archive-repairs'] }) } })
  return <Panel><div className="space-y-4">
    <h1 className="text-2xl font-semibold">档案修复申请</h1>
    <Quiet>为项目创建独立草稿。确认修复清单后提交初审，终审通过后由本轮终审本人执行。</Quiet>
    {available('ops.archive_repair') ? <Button disabled={create.isPending || !list.data?.some(row => row.ready)} onClick={() => create.mutate([])}>为全部可申请项目创建草稿</Button> : <UnderConstruction>仍可查看待修复记录</UnderConstruction>}
    <Load loading={list.isPending} error={list.error}>
      <Table columns={['项目', '原因', '操作']}>{list.data?.map(row => <tr key={row.project_id}><td>{row.project_code} · {row.project_name}</td><td>{row.detail}</td>
        <td>{available('ops.archive_repair') && <Button disabled={!row.ready || create.isPending} onClick={() => create.mutate([row.project_id])}>{row.ready ? '创建修复草稿' : '项目已有活动批次'}</Button>}</td></tr>)}</Table>
      {list.data?.length === 0 && <Quiet>暂无可访问的待修复项目。</Quiet>}
    </Load>
    {create.data?.map(row => <p className="text-sm" key={row.project_id}>{row.error ?? <Link className="ui-button ui-secondary" to={`/batches/${row.batch_id}/operation`}>打开修复草稿 #{row.batch_id}</Link>}</p>)}
    {create.error && <p role="alert" className="text-red-800">{message(create.error)}</p>}
  </div></Panel>
}

const batchStates = ['待核对', '已驳回', '待初审', '待终审', '上传中', '上传中断', '已暂存', 'AI 处理中',
  'AI 处理失败', '入库中', '入库异常', '已入库', '已终止', '已撤回']

function BatchManagement() {
  const available = useFeatureVisibility()
  const cache = useQueryClient()
  const [status, setStatus] = useState('待核对')
  const [filter, setFilter] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<BatchSummary>()
  const batches = useQuery({ queryKey: ['maintenance', 'batches', status], queryFn: ({ signal }) => getAdminBatches(status, signal) })
  const change = useMutation({
    mutationFn: (user: number) => changeOwner(selected!.id, user),
    onSuccess: () => {
      setSelected(undefined)
      void cache.invalidateQueries({ queryKey: ['maintenance', 'batches'] })
      for (const key of ['batch', 'batches', 'todos', 'operation', 'review']) void cache.invalidateQueries({ queryKey: [key] })
    },
  })
  const needle = filter.trim().toLowerCase()
  const rows = (batches.data ?? []).filter(row =>
    [row.batch_no, row.folder_name, row.owner_name].some(field => field?.toLowerCase().includes(needle)))
  const current = Math.min(page, Math.max(1, Math.ceil(rows.length / 50)))
  return <div className="space-y-4">
    <div className="flex flex-wrap items-end gap-3">
      <label className="text-sm">批次状态<select className="field ml-2" value={status}
        onChange={event => { setStatus(event.target.value); setPage(1) }}>
        <option value="">全部状态</option>{batchStates.map(state => <option key={state}>{state}</option>)}</select></label>
      <label className="text-sm">查找批次<input className="field ml-2" type="search" placeholder="批次号、文件夹或责任人"
        value={filter} onChange={event => { setFilter(event.target.value); setPage(1) }} /></label>
      <Button primary={false} disabled={batches.isFetching} onClick={() => void batches.refetch()}>刷新批次</Button>
    </div>
    <Load loading={batches.isPending} error={batches.error}>
      <Table columns={['批次号与文件夹', '类型与进度', '责任人', '最近更新', '操作']}>
        {rows.slice((current - 1) * 50, current * 50).map(row => {
          const pending = ['待核对', '已驳回'].includes(row.status)
          return <tr key={row.id}>
            <td className="break-all"><Link className={linkClass} to={`/batches/${row.id}`}>{row.batch_no}</Link><p>{row.folder_name}</p></td>
            <td>{row.kind === 'ingest' ? '首次入库' : operationLabels[row.kind]} · {row.display_status}</td>
            <td>{row.owner_name ?? '—'}</td><td>{time(row.updated_at)}</td>
            <td><div className="flex flex-wrap items-center gap-3">
              {pending && <Link className={linkClass} to={operationHref(row.id, row.kind, row.status)}>查看核对</Link>}
              {pending && row.owner_id && available('ops.owner_change', false) &&
                <Button primary={false} onClick={() => { change.reset(); setSelected(row) }}>更换责任人</Button>}
              {['待初审', '待终审'].includes(row.status) &&
                <Link className={linkClass} to={`/review/${row.id}`}>查看审核与释放领取</Link>}
            </div></td></tr>
        })}
      </Table>
      <Quiet>{rows.length ? `共 ${rows.length} 个批次` : '没有符合条件的批次。'}</Quiet>
      <Pager page={current} setPage={setPage} more={current * 50 < rows.length} />
    </Load>
    {selected?.owner_id && <OwnerModal ownerId={selected.owner_id} busy={change.isPending}
      onSave={user => change.mutate(user)} error={change.error ? message(change.error) : ''}
      onClose={() => { if (!change.isPending) setSelected(undefined) }} />}
    {change.isSuccess && <p role="status">责任人已更换为 {change.data.owner_name}。</p>}
  </div>
}

function ThumbRetryHelp() {
  return <Quiet>临时读取失败可重试。原会话失效时请原操作人重新登录。若图片损坏，请上传人重新提供可解码的原图。</Quiet>
}

const jobStates: Record<string, string> = { queued: '排队中', running: '执行中', failed: '失败', done: '已完成', paused: '已暂停' }

function BackgroundJobs() {
  const available = useFeatureVisibility()
  const cache = useQueryClient()
  const [status, setStatus] = useState('')
  const [kind, setKind] = useState('')
  const [page, setPage] = useState(1)
  const jobs = useQuery({ queryKey: ['maintenance', 'jobs'], queryFn: ({ signal }) => getJobs(signal),
    refetchInterval: query => query.state.data?.some(job => job.status === 'running' || (job.status === 'queued' && !job.pause_reason)) ? 5000 : false })
  const retry = useMutation({ mutationFn: retrySystem, onSuccess: () => { void cache.invalidateQueries({ queryKey: ['maintenance'] }) } })
  const rows = (jobs.data ?? []).filter(job => (!status || (job.pause_reason ? 'paused' : job.status) === status) && (!kind || job.kind === kind))
  const current = Math.min(page, Math.max(1, Math.ceil(rows.length / 50)))
  return <div className="space-y-4">
    <div className="flex flex-wrap items-center gap-3">
      <label className="text-sm">任务类型<select className="field ml-2" value={kind}
        onChange={event => { setKind(event.target.value); setPage(1) }}>
        <option value="">全部类型</option>{[...new Set(jobs.data?.map(job => job.kind))].map(key =>
          <option key={key} value={key}>{kindNames[key] ?? key}</option>)}</select></label>
      <label className="text-sm">任务状态<select className="field ml-2" value={status}
        onChange={event => { setStatus(event.target.value); setPage(1) }}>
        <option value="">全部状态</option>{Object.entries(jobStates).map(([key, label]) =>
          <option key={key} value={key}>{label}</option>)}</select></label>
      <Button primary={false} disabled={jobs.isFetching} onClick={() => void jobs.refetch()}>刷新任务</Button>
    </div>
    <Load loading={jobs.isPending} error={jobs.error}>
      <Table columns={['任务', '状态', '尝试次数', '最近更新', '原因', '处理入口']}>
        {rows.slice((current - 1) * 50, current * 50).map(job => <tr key={job.id}>
          <td>#{job.id} · {kindNames[job.kind] ?? job.kind}
            {job.batch_id && <p><Link className={linkClass} to={`/batches/${job.batch_id}`}>批次 #{job.batch_id}</Link></p>}</td>
          <td>{job.pause_reason ? '已暂停' : jobStates[job.status] ?? job.status}</td>
          <td>{job.attempts}</td><td>{time(job.updated_at)}</td>
          <td className="max-w-sm break-all">{job.pause_reason || job.error || '—'}
            {job.kind === 'thumb' && job.status === 'failed' && (job.retry_features ? <ThumbRetryHelp /> : <Quiet>此任务已失效，请查看批次最新状态。</Quiet>)}</td>
          <td>{job.status === 'failed' && job.retry_features && (available('ops.job_retry', false) &&
            job.retry_features.every(key => available(key, false))
            ? <Button primary={false} disabled={retry.isPending} onClick={() => retry.mutate(job.id)}>重试后台任务</Button>
            : <Quiet>重试已暂停</Quiet>)}</td>
        </tr>)}
      </Table>
      <Quiet>{rows.length ? `共 ${rows.length} 个任务` : '没有符合条件的任务。'}</Quiet>
      <Pager page={current} setPage={setPage} more={current * 50 < rows.length} />
    </Load>
    {retry.error && <p role="alert" className="text-red-800">{message(retry.error)}</p>}
    {retry.isSuccess && <p role="status">任务 #{retry.variables} 已重新排队。</p>}
  </div>
}
