import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { featureAvailabilityKey, featureSettingsKey, getFeatureSettings, previewFeatures, saveFeatures,
  type Feature, type FeaturePreview } from '../api/features'
import { Badge, Button, Checkbox, Dialog, EmptyState, ErrorState, Input, LoadingState, Panel, Textarea } from '../components/ui'

const packages = [
  '工作台入口', 'NAS 接入', '登录与角色', '分片上传', '批次缩略图', 'AI 打标', '人工核对',
  '双级审核', '正式入库', '资产访问', '检索', '入库后操作', '运维', '资产恢复',
]
const status = (enabled: boolean) => enabled ? '开启' : '暂停'
const revisionChanged = (error: unknown) => error instanceof ApiError && error.code === 'feature_settings_changed'
const time = (value: string) => new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z')
  .toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })

function ExecutionScope({ deletions, backup, enabled }: FeaturePreview) {
  return <>
    {deletions && (deletions.length ? <ul className="mt-1 list-disc space-y-1 pl-5 text-slate-600">
      {deletions.map(row => <li key={row.batch_no}>{row.batch_no} · {row.status} · 已删除 {row.completed_files} 个文件
        {row.remaining_files === null ? ' · 删除清单待提交' : ` · ${enabled ? '剩余' : '将暂停'} ${row.remaining_files} 个文件`}</li>)}
    </ul> : <p className="mt-1 text-slate-600">没有在途物理删除批次。</p>)}
    {backup && (backup.verified_downloads === null ? <div className="mt-1 space-y-1 text-slate-600">
      <p>已完成 {backup.completed} 次 · 执行中 {backup.running} 次 · {enabled ? '等待执行' : '将暂停'} {backup.waiting} 次</p>
      {backup.last_success_at && <p>上次成功备份 {time(backup.last_success_at)}</p>}
      {backup.next_scheduled_at && <p>下次计划备份 {time(backup.next_scheduled_at)}（北京时间）
        {!enabled && ' · 暂停期间不执行'}</p>}
      {backup.publication_pending && <p>有发布后备份待入队{enabled ? '，符合条件后入队' : '，暂停期间保留'}</p>}
    </div> : <p className="mt-1 text-slate-600">已核验备份 {backup.verified_downloads} 份
      {!enabled && ' · 暂停期间关闭下载'}</p>)}
  </>
}

export function FeatureFlagsPage() {
  const query = useQueryClient()
  const settings = useQuery({ queryKey: featureSettingsKey, queryFn: getFeatureSettings })
  const [filter, setFilter] = useState('')
  const [pausedOnly, setPausedOnly] = useState(false)
  const [draft, setDraft] = useState<Record<string, boolean>>({})
  const [revision, setRevision] = useState<number>()
  const [preview, setPreview] = useState<FeaturePreview[]>()
  const [reason, setReason] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  if (settings.isPending) return <LoadingState>正在读取功能开关…</LoadingState>
  if (settings.isError) return <ErrorState retry={() => void settings.refetch()}>{settings.error.message}</ErrorState>

  const data = settings.data
  const labels = Object.fromEntries(data.flags.map(row => [row.key, row.label]))
  const previous = Object.fromEntries(data.flags.map(row => [row.key, row]))
  const term = filter.trim().toLowerCase()
  const visible = data.flags.filter(row => (!pausedOnly || row.blocked_by !== null)
    && `${row.label} ${row.key} ${packages[row.package - 1]}`.toLowerCase().includes(term))
  const count = Object.keys(draft).length

  function change(rows: Feature[], enabled: boolean) {
    setRevision(revision ?? data.revision)
    setNotice('')
    setDraft(current => {
      const next = { ...current }
      for (const row of rows) {
        if (row.enabled === enabled) delete next[row.key]
        else next[row.key] = enabled
      }
      return next
    })
  }

  function discard() {
    setDraft({})
    setRevision(undefined)
    setPreview(undefined)
    setReason('')
    setError('')
  }

  async function review() {
    setPending(true)
    setError('')
    try { setPreview(await previewFeatures({ revision: revision ?? data.revision, changes: draft })) }
    catch (err: unknown) {
      if (revisionChanged(err)) { discard(); await settings.refetch() }
      setError(err instanceof Error ? err.message : '无法查看变更影响')
    }
    finally { setPending(false) }
  }

  async function save() {
    setPending(true)
    setError('')
    try {
      const saved = await saveFeatures({ revision: revision ?? data.revision, changes: draft, reason: reason.trim() })
      query.setQueryData(featureSettingsKey, saved)
      query.setQueryData(featureAvailabilityKey, Object.fromEntries(
        saved.flags.flatMap(row => row.blocked_by ? [[row.key, row.blocked_by]] : [])))
      void query.invalidateQueries({ queryKey: featureAvailabilityKey })
      discard()
      setNotice(`已保存 ${count} 项变更，当前修订号 ${saved.revision}`)
    } catch (err: unknown) {
      if (revisionChanged(err)) { discard(); await settings.refetch() }
      setError(err instanceof Error ? err.message : '保存失败，请重试')
    } finally { setPending(false) }
  }

  return <div className="max-w-6xl space-y-4">
    <header className="flex flex-wrap items-end justify-between gap-3">
      <div><h1 className="text-2xl font-semibold">功能开关</h1>
        <p className="mt-1 text-sm text-slate-600">修订号 {data.revision < 0 ? '待修复' : data.revision}
          {data.updated_at && ` · 更新于 ${new Date(data.updated_at).toLocaleString('zh-CN')}`}</p></div>
      <div className="flex gap-2">
        {count > 0 && <Button primary={false} disabled={pending} onClick={discard}>清除待保存变更</Button>}
        <Button loading={pending && !preview} disabled={!count} onClick={() => void review()}>预览并保存{count ? `（${count} 项）` : ''}</Button>
      </div>
    </header>
    {notice && <p role="status" className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p>}
    {error && !preview && <ErrorState>{error}</ErrorState>}
    {data.revision === -1 && <ErrorState>设置读取失败，已暂停可控功能。请选择需要恢复的功能后保存。</ErrorState>}
    <Panel className="flex flex-wrap items-center gap-4">
      <Input className="max-w-sm" type="search" aria-label="搜索功能" placeholder="搜索功能或工作包" value={filter} onChange={event => setFilter(event.target.value)} />
      <label className="flex items-center gap-2 text-sm"><Checkbox checked={pausedOnly} onChange={event => setPausedOnly(event.target.checked)} />仅显示暂停项</label>
    </Panel>
    {!visible.length && <Panel><EmptyState title="没有符合条件的功能" /></Panel>}
    <div className="space-y-2">{packages.map((label, index) => {
      const rows = visible.filter(row => row.package === index + 1)
      if (!rows.length) return null
      return <details key={label} open={term || pausedOnly ? true : undefined} className="rounded-lg border border-slate-200 bg-white">
        <summary className="cursor-pointer rounded-lg px-4 py-3 font-medium focus-visible:outline-blue-600">
          WP{String(index + 1).padStart(2, '0')} {label}
          <span className="ml-3 text-sm font-normal text-slate-500">{rows.length} 项 · {rows.filter(row => row.blocked_by).length} 项暂停</span>
        </summary>
        <div className="flex flex-wrap justify-end gap-2 border-t border-slate-100 px-4 py-2">
          <Button primary={false} disabled={pending} onClick={() => change(rows, true)}>开启本组显示项</Button>
          <Button primary={false} disabled={pending} onClick={() => change(rows, false)}>暂停本组显示项</Button>
        </div>
        <ul className="divide-y divide-slate-100">{rows.map(row => <li key={row.key} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="min-w-0 max-w-2xl flex-1 basis-64">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{row.label}</span>
              <Badge tone={row.blocked_by ? 'warning' : 'success'}>{!row.blocked_by ? '可用' :
                row.blocked_by === row.key ? '已暂停' : `依赖暂停 · ${labels[row.blocked_by]}`}</Badge>
              {row.key in draft && <Badge tone="info">待保存</Badge>}
            </div>
            <p className="mt-1 text-xs leading-5 text-slate-600">{row.impact}</p>
            {row.waiting > 0 && <p className="mt-1 text-xs text-slate-600">{row.waiting} 个待执行任务</p>}
          </div>
          <label className="flex items-center gap-2 text-sm">
            <Checkbox role="switch" aria-label={row.label} checked={draft[row.key] ?? row.enabled} disabled={pending}
              onChange={event => change([row], event.target.checked)} />{status(draft[row.key] ?? row.enabled)}
          </label>
        </li>)}</ul>
      </details>
    })}</div>
    <Panel className="space-y-2 text-sm text-slate-600">
      <h2 className="font-semibold text-slate-900">常驻与部署能力</h2>
      <p>健康检查、退出登录、已有批次状态、受控续传、审计记录和开关恢复始终保留。普通物理删除遵守冷静期。随作废申请立即删除须通过双审并核对文件指纹。</p>
      <p>工作台 {data.version}{data.read_only_recovery ? ' · 只读恢复模式' : ''}。Windows 安装、升级和离线还原通过部署工具执行。</p>
    </Panel>
    <Panel className="space-y-3">
      <h2 className="font-semibold">最近变更</h2>
      {data.history.length === 0 && <p className="text-sm text-slate-500">暂无变更记录</p>}
      <ul className="divide-y divide-slate-100">{data.history.map(row => <li className="py-3 text-sm" key={row.id}>
        <p className="font-medium">修订 {row.after.revision} · {new Date(row.ts).toLocaleString('zh-CN')}</p>
        <p className="mt-1 break-words text-slate-700">{row.after.reason}</p>
        <p className="mt-1 text-slate-500">{Object.entries(row.after.flags).map(([key, enabled]) =>
          `${labels[key] ?? key} ${status(row.before.flags[key] ?? true)} → ${status(enabled)}`).join(' · ')}</p>
      </li>)}</ul>
    </Panel>
    <Dialog open={Boolean(preview)} title="确认功能开关变更" onClose={() => { if (!pending) { setPreview(undefined); setError('') } }}>
      <form className="space-y-4" onSubmit={event => { event.preventDefault(); void save() }}>
        {error && <ErrorState>{error}</ErrorState>}
        <ul className="max-h-72 space-y-3 overflow-auto text-sm">{preview?.map(row => <li key={row.key} className="rounded-lg bg-slate-50 p-3">
          <p className="font-medium">{row.label} · {row.key in draft
            ? `${status(previous[row.key].enabled)} → ${status(row.enabled)}`
            : (row.blocked_by ? '依赖暂停' : '依赖恢复')}</p>
          {row.blocked_by && row.blocked_by !== row.key &&
            <p className="mt-1 text-amber-900">受「{labels[row.blocked_by]}」暂停影响，当前不可用。</p>}
          <p className="mt-1 text-slate-600">{row.impact}</p>
          <p className="mt-1 text-slate-600">排队或暂停任务 {row.waiting} · 执行中 {row.running} · 当前阶段批次 {row.batches}</p>
          <ExecutionScope {...row} enabled={row.enabled && !row.blocked_by} />
        </li>)}</ul>
        <label className="block space-y-1 text-sm"><span>变更原因</span>
          <Textarea required rows={3} maxLength={500} value={reason} disabled={pending} onChange={event => setReason(event.target.value)} />
        </label>
        <Button type="submit" loading={pending} disabled={!reason.trim()}>确认保存</Button>
      </form>
    </Dialog>
  </div>
}
