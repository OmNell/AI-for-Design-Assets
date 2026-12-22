import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { sendReport, type Content, type Delivery, type Detail, type Metric, type Settings, type Summary } from '../../api/briefings'
import { formatBytes } from '../../lib/terms'
import { Badge, Button, Dialog, ErrorState, Icon, LoadingState, Select, Table } from '../ui'
import { kinds, pending, targetName, timestamp } from './format'
import { MemberActions } from './MemberActions'

const modes = { ai: 'AI 总结', local: '本地汇总', fallback: 'AI 未完成 · 本地汇总', rule: '规则告警' }
const states = { queued: '排队中', running: '生成中', ready: '已生成', failed: '生成失败' }
const deliveryLabels = { queued: '等待发送', sending: '发送中', sent: '已受理', failed: '发送失败', unknown: '结果未知' }
const sources = { manual: '手动生成', scheduled: '定时生成', alert: '自动触发' }
const primaryKeys = ['active', 'logins', 'files', 'projects', 'searches']

export function ReportStatus({ report }: { report: Summary }) {
  return <Badge tone={report.status === 'failed' ? 'danger' : pending(report) ? 'warning' : report.kind === 'alert' ? 'warning' : 'info'}>
    {kinds[report.kind]}{report.status !== 'ready' && ' · ' + states[report.status]}
  </Badge>
}

interface ReportProps { report: Detail; settings: Settings; onUpdate: (item: Detail) => void }

export function Report({ report, settings, onUpdate }: ReportProps) {
  const { data, deliveries } = report
  return <article className="ui-panel space-y-5 p-4 [overflow-wrap:anywhere] sm:p-5">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <ReportStatus report={report} />
          {report.mode && <Badge tone={report.mode === 'fallback' ? 'warning' : 'neutral'}>{modes[report.mode]}</Badge>}
          <span className="text-xs text-slate-500">{sources[report.source]} · #{report.id}</span>
        </div>
        <h2 className="text-lg font-semibold">{report.title}</h2>
        <p className="mt-1 text-xs text-slate-500">{report.completed_at ? '完成于 ' + timestamp(report.completed_at) : '创建于 ' + timestamp(report.created_at)}</p>
      </div>
      {data && report.status === 'ready' && <SendPreview key={settings.revision} report={report} settings={settings} onUpdate={onUpdate} />}
    </header>
    {pending(report) && <LoadingState>{report.status === 'queued' ? '已加入队列' : '正在生成简报'}，完成后自动更新。</LoadingState>}
    {report.status === 'failed' && <ErrorState>{report.error || '无法生成简报，请稍后重新生成。'}</ErrorState>}
    {data && <>
      {(data.coverage !== 'complete' || data.notes.length > 0) && <aside className="space-y-1 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
        {data.coverage !== 'complete' && <p className="font-medium">{data.coverage === 'partial' ? '仅覆盖部分时段' : '缺少可用数据'}，缺失数据不计为零。</p>}
        {data.notes.map((note, i) => <p key={i}>{note}</p>)}
      </aside>}
      <Metrics items={data.metrics.filter(m => primaryKeys.includes(m.key))} main />
      <section className="rounded-lg bg-slate-50 p-4">
        <h3 className="mb-2 flex items-center gap-2 font-semibold"><Icon name="file" />{report.kind === 'alert' ? '告警内容' : '运营摘要'}</h3>
        <p className="whitespace-pre-wrap leading-7 text-slate-700">{data.summary}</p>
      </section>
      {data.people && data.people.length > 0 && <MemberActions people={data.people} />}
      <Breakdown data={data} />
    </>}
    {deliveries.length > 0 && <section className="space-y-3 border-t border-slate-200 pt-4">
      <h3 className="font-semibold">钉钉推送记录</h3>
      {deliveries.map(item => <DeliveryRow key={item.id} item={item} />)}
    </section>}
  </article>
}

function DeliveryRow({ item }: { item: Delivery }) {
  return <div className="space-y-1 text-slate-600">
    <div className="flex flex-wrap items-center gap-2">
      <Badge tone={item.status === 'sent' ? 'success' : item.status === 'failed' ? 'danger' : 'warning'}>{deliveryLabels[item.status]}</Badge>
      <span className="font-medium">{item.label}</span>
      <span className="text-xs text-slate-500">尝试 {item.attempts} 次 · {timestamp(item.updated_at)}</span>
    </div>
    {item.message && <p>{item.message}</p>}
    {item.status === 'unknown' && <p>请先到钉钉核实送达情况。为避免重复，已禁用重发。</p>}
  </div>
}

function Metrics({ items, main = false }: { items: Metric[]; main?: boolean }) {
  if (!items.length) return null
  function value(n: number | null, unit: string) {
    return n == null ? '—' : unit === 'B' ? formatBytes(n) : n.toLocaleString('zh-CN') + ' ' + unit
  }
  return <dl className="briefing-metrics">
    {items.map(m => <div key={m.key} className={main ? 'rounded-lg border border-slate-200 p-3' : 'rounded-lg bg-slate-50 p-3'}>
      <dt className="text-xs text-slate-500">{m.label}</dt>
      <dd className={'my-1 font-semibold tabular-nums ' + (main ? 'text-xl' : 'text-base')}>{value(m.value, m.unit)}</dd>
      {m.previous !== null && <dd className="text-xs tabular-nums text-slate-500">上期 {value(m.previous, m.unit)}</dd>}
    </div>)}
  </dl>
}

function Breakdown({ data }: { data: Content }) {
  if (!data.sections.length) return null
  return <section>
    <div className="mb-2 flex flex-wrap items-center gap-2">
      <h3 className="font-semibold">分项明细</h3>
      <Badge><span className="inline-flex items-center gap-1"><Icon name="shield" />仅站内可见</span></Badge>
    </div>
    {data.sections.map(section => {
      const metrics = data.metrics.filter(m => m.section === section.key)
      return <details key={section.key} className="group border-b border-slate-200 last:border-b-0">
        <summary className="flex cursor-pointer list-none items-center gap-2 py-3 font-medium hover:text-blue-700">
          <Icon name="right" className="size-4 shrink-0 text-slate-500 group-open:rotate-90" />{section.title}
          <span className="ml-auto text-xs font-normal text-slate-500">{metrics.length > 0 && metrics.length + ' 项指标 · '}{section.rows.length} 条明细</span>
        </summary>
        <div className="briefing-table space-y-3 pb-4">
          <Metrics items={metrics} />
          {section.note && <p className="whitespace-pre-wrap text-xs leading-5 text-slate-500">{section.note}</p>}
          {section.rows.length > 0 && <Table label={section.title}>
            <thead><tr>{section.columns.map((column, i) => <th scope="col" key={i}>{column}</th>)}</tr></thead>
            <tbody>{section.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{cell ?? '—'}</td>)}</tr>)}</tbody>
          </Table>}
        </div>
      </details>
    })}
  </section>
}

function SendPreview({ report, settings, onUpdate }: ReportProps) {
  const [step, setStep] = useState<'closed' | 'preview' | 'confirm'>('closed')
  const [recipient, setRecipient] = useState('')
  const send = useMutation({
    mutationFn: ({ index, retry }: { index: number; retry: boolean }) => sendReport(report.id, settings.revision, index, retry),
    onSuccess: item => { setStep('closed'); onUpdate(item) },
  })
  const targets = settings.targets.map((target, index) => ({
    target, index, sent: report.deliveries.find(d => d.target_index === index),
  })).filter(({ target }) => report.kind === 'alert' ? target.alerts : target.reports)
  const choice = targets.find(entry => String(entry.index) === recipient)
  const retry = choice?.sent?.status === 'failed'
  const available = report.data?.coverage !== 'unavailable'
  const personal = !!(report.data?.ding_people && report.data.people?.length)
  const blocked = personal && (!settings.ding_people || report.data?.sections.some(s => !settings.sections.includes(s.key)))
  const enabled = available && settings.allow_external && settings.ding_enabled && !blocked
  const allowed = enabled && choice && (!choice.sent || retry)
  const confirming = step === 'confirm'
  const verb = retry ? '重试发送' : '发送'
  return <>
    <Button primary={false} onClick={() => { setRecipient(''); send.reset(); setStep('preview') }}><Icon name="file" />钉钉预览</Button>
    <Dialog open={step !== 'closed'} title={confirming ? '确认推送到钉钉' : '钉钉消息预览'}
      closeLabel={confirming ? '取消发送' : '关闭'} onClose={() => { if (!send.isPending) setStep('closed') }}
      action={enabled && targets.length > 0 && <Button loading={send.isPending} disabled={!allowed} onClick={() => {
        if (!allowed) return
        if (!confirming) setStep('confirm')
        else send.mutate({ index: choice.index, retry })
      }}>{confirming ? '确认' + verb : verb + '到钉钉'}</Button>}>
      <div className="space-y-4 [overflow-wrap:anywhere]">
        {personal ? <p className="rounded-lg bg-amber-50 p-3 text-amber-900">这条消息含成员姓名和操作记录，请核对下方内容和接收范围。</p>
          : <p className="text-slate-600">仅发送下方汇总内容。
            {settings.ding_people && !report.data?.ding_people && report.kind !== 'alert' && '这份简报生成时未启用成员操作，重新生成后生效。'}</p>}
        <p className="max-h-[50vh] overflow-auto whitespace-pre-wrap rounded-lg bg-slate-50 p-4 leading-6">{report.data?.preview}</p>
        {!enabled || !targets.length ? <p className="text-slate-500">
          {blocked ? '成员操作推送已关闭或统计范围已缩小，请按当前设置重新生成简报。'
            : !available ? '本期没有采集记录，无法投递。' : !settings.allow_external ? '当前环境禁止钉钉外发。' : '请在简报设置中启用钉钉并为该类型添加接收人。'}
        </p> : confirming && choice ? <p className="rounded-lg bg-amber-50 p-3 text-amber-900">
          将向「{targetName(choice.target)}」发送一条真实消息。请核对接收 ID 和消息内容。<br />{choice.target.id}
        </p> : <label className="block">接收人
          <Select value={recipient} onChange={e => setRecipient(e.target.value)} className="mt-1">
            <option value="">请选择一个接收人</option>
            {targets.map(({ index, target, sent }) => <option key={index} value={index} disabled={!!sent && sent.status !== 'failed'}>
              {targetName(target)}{sent && ' · ' + deliveryLabels[sent.status]}
            </option>)}
          </Select>
        </label>}
        {send.error && <ErrorState>{send.error.message}</ErrorState>}
      </div>
    </Dialog>
  </>
}
