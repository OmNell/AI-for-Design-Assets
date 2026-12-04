import { useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getCompanyMap, saveCompanyMap, type Company, type CompanyMap, type Industry } from '../api/audit'
import { ApiError } from '../api/client'
import { AdminLinks } from '../components/AdminLinks'
import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'
import { Button, Dialog, Panel } from '../components/ui'

const two = (value: number | null | undefined) => value ? String(value).padStart(2, '0') : '新'
const removeStyle = 'shrink-0 whitespace-nowrap !border-red-200 !text-red-700 hover:!border-red-300 hover:!bg-red-50'

interface DraftCompany extends Company { aliasText: string }
interface Draft { base: CompanyMap; industries: Industry[]; companies: DraftCompany[] }
interface Removal { kind: '行业' | '企业'; row: Industry | Company; draft: Draft }

function deletedIds(original: { id?: number }[], rows: { id?: number }[]) {
  const remaining = new Set(rows.map(row => row.id))
  return original.flatMap(row => row.id && !remaining.has(row.id) ? [row.id] : [])
}

export function CompanyMapPage() {
  const available = useFeatureVisibility()
  const canEdit = available('ops.company_map_edit', false)
  const client = useQueryClient()
  const query = useQuery({ queryKey: ['company-map'], queryFn: getCompanyMap, retry: false })
  const loaded = useMemo(() => query.data && { base: query.data, industries: query.data.industries,
    companies: query.data.companies.map(item => ({ ...item, aliasText: item.aliases.join('、') })) }, [query.data])
  const [edited, setEdited] = useState<Draft | null>(null)
  const [removal, setRemoval] = useState<Removal | null>(null)
  const nextDraftId = useRef(-1)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<{ error?: string; ok?: string; stale?: boolean }>({})
  const form = edited ?? removal?.draft ?? loaded
  const industries = form?.industries ?? []
  const companies = form?.companies ?? []
  const saveDisabled = !edited || busy || status.stale

  function edit(next: Draft) {
    setEdited(next)
    if (!status.stale) setStatus({})
  }

  const removedIndustries = form ? deletedIds(form.base.industries, industries) : []
  const removedCompanies = form ? deletedIds(form.base.companies, companies) : []
  const linked = removal?.kind === '行业' ? removal.draft.companies.filter(company => company.industry_id
    ? company.industry_id === removal.row.id : company.industry_name && company.industry_name === removal.row.name) : []
  const remove = () => {
    if (!removal || linked.length) return
    const { draft, kind, row } = removal
    edit(kind === '企业' ? { ...draft, companies: draft.companies.filter(item => item.id !== row.id) }
      : { ...draft, industries: draft.industries.filter(item => item.id !== row.id) })
    setRemoval(null)
  }
  const save = async () => {
    if (!edited || saveDisabled) return
    setBusy(true); setStatus({})
    try {
      const names = new Map(industries.map(item => [item.id, item.name.trim()]))
      const saved = await saveCompanyMap({ revision: edited.base.revision, deleted_company_ids: removedCompanies, deleted_industry_ids: removedIndustries,
        industries: industries.map(item => ({ ...(item.id && item.id > 0 ? { id: item.id } : {}), name: item.name.trim() })),
        companies: companies.map(item => ({ ...(item.id && item.id > 0 ? { id: item.id } : {}), name: item.name.trim(),
          aliases: item.aliasText.split(/[、，,]/).map(value => value.trim()).filter(Boolean),
          industry_name: item.industry_id ? names.get(item.industry_id) : item.industry_name?.trim() })) })
      client.setQueryData(['company-map'], saved); setEdited(null)
      void client.invalidateQueries({ queryKey: ['catalog-tree'] }); void client.invalidateQueries({ queryKey: ['todos'] })
      setStatus({ ok: '对照表已保存' })
    } catch (reason) {
      setStatus({ error: reason instanceof Error ? reason.message : '保存失败，请重试',
        stale: reason instanceof ApiError && reason.code === 'company_map_changed' })
    } finally { setBusy(false) }
  }
  const discard = async () => {
    if (!status.stale) { setEdited(null); setStatus({}); return }
    setBusy(true)
    try {
      await query.refetch({ throwOnError: true })
      setEdited(null); setStatus({ ok: '已载入最新对照表' })
    } catch (reason) {
      setStatus({ stale: true, error: reason instanceof Error ? reason.message : '读取失败，请重试' })
    } finally { setBusy(false) }
  }
  const title = removal ? `「${removal.row.name.trim() || '未命名' + removal.kind}」` : ''
  return <Panel><AdminLinks /><h1 className="text-2xl font-semibold">企业→行业对照表</h1>
    <p className="mb-6 mt-3 text-sm text-slate-500">这里维护归档时可选的企业和行业。一个企业可归集多个分部和子项目。序号由系统分配，只增不重排。保存对照表只更新推荐位置和可选目录，已有 NAS 文件夹保持原样。</p>
    {!canEdit && <UnderConstruction>仍可查看对照表</UnderConstruction>}
    {!form ? query.isError ? <p role="alert" className="text-red-800">{query.error.message}</p> : <p>正在加载对照表…</p> : <fieldset disabled={busy} className="min-w-0">
      <h2 className="text-lg font-semibold">行业</h2>
      <ul className="mt-3 space-y-2">{industries.map((item, index) => <li key={item.id} className="flex items-center gap-3">
        <span className="w-10 shrink-0 text-sm tabular-nums text-slate-500">{two(item.seq)}</span>
        <input aria-label={`行业 ${index + 1} 名称`} className="field min-w-0 max-w-xs !py-2 text-sm" readOnly={!canEdit} value={item.name}
          onChange={event => edit({ ...form, industries: industries.map(row => row === item ? { ...row, name: event.target.value } : row) })} />
        {canEdit && <Button primary={false} className={removeStyle} aria-label={`删除行业 ${item.name || '未命名'}`}
          onClick={() => setRemoval({ kind: '行业', row: item, draft: form })}>删除行业</Button>}</li>)}</ul>
      {canEdit && <div className="mt-3"><Button primary={false} onClick={() => edit({ ...form, industries: [...industries, { id: nextDraftId.current--, name: '' }] })}>新增行业</Button></div>}
      <h2 className="mt-8 text-lg font-semibold">企业</h2>
      <p className="mt-2 text-sm text-slate-600">别名可选。例如给「茅台」填写「茅台文旅」后，上传名称唯一匹配这个别名时，会自动归到茅台。其他分部或子项目也可以在上传或终审时选择归属企业。</p>
      <div className="ui-table-scroll mt-3"><table className="w-full min-w-[36rem] text-left text-sm"><thead className="text-xs text-slate-500"><tr><th className="p-2">序号</th><th className="p-2">标准名（2～10 字）</th><th className="p-2">别名（顿号分隔）</th><th className="p-2">所属行业</th>{canEdit && <th className="p-2">操作</th>}</tr></thead>
        <tbody>{companies.map((item, index) => {
          const update = (patch: Partial<DraftCompany>) => edit({ ...form, companies: companies.map(row => row === item ? { ...row, ...patch } : row) })
          return <tr key={item.id}><td className="p-2 tabular-nums text-slate-500">{two(item.seq)}</td>
            <td className="p-2"><input aria-label={`企业 ${index + 1} 标准名`} className="field !py-2 text-sm" maxLength={10} readOnly={!canEdit} value={item.name} onChange={event => update({ name: event.target.value })} /></td>
            <td className="p-2"><input aria-label={`企业 ${index + 1} 别名`} className="field !py-2 text-sm" readOnly={!canEdit} value={item.aliasText} onChange={event => update({ aliasText: event.target.value })} /></td>
            <td className="p-2"><select aria-label={`企业 ${index + 1} 所属行业`} className="field !py-2 text-sm" disabled={!canEdit} value={item.industry_id ?? ''}
              onChange={event => { const chosen = industries.find(row => String(row.id) === event.target.value); update({ industry_id: chosen?.id ?? null, industry_name: chosen?.name ?? '' }) }}>
              <option value="">选择行业</option>{industries.filter(row => row.name.trim()).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></td>
            {canEdit && <td className="p-2"><Button primary={false} className={removeStyle} aria-label={`删除企业 ${item.name || '未命名'}`}
              onClick={() => setRemoval({ kind: '企业', row: item, draft: form })}>删除企业</Button></td>}</tr>
        })}</tbody></table></div>
      {canEdit && <div className="mt-3"><Button primary={false} onClick={() => edit({ ...form, companies: [...companies, { id: nextDraftId.current--, name: '', aliases: [], aliasText: '', industry_name: '' }] })}>新增企业</Button></div>}
      <div className="sticky bottom-0 mt-6 flex flex-wrap items-center gap-3 border-t border-slate-200 bg-white py-3">
        {canEdit && <Button disabled={saveDisabled} onClick={() => void save()}>保存对照表</Button>}
        {canEdit && edited && <Button primary={false} onClick={() => void discard()}>{status.stale ? '放弃修改并载入最新版' : '撤销本次修改'}</Button>}
        {edited && !status.error && <p role="status" className="text-sm text-amber-800">{removedCompanies.length || removedIndustries.length
          ? `待保存删除：${[removedCompanies.length && `${removedCompanies.length} 家企业`, removedIndustries.length && `${removedIndustries.length} 个行业`].filter(Boolean).join('、')}` : '有未保存的修改'}</p>}
        {status.ok && <p role="status" className="text-sm text-emerald-800">{status.ok}</p>}{status.error && <p role="alert" className="text-sm text-red-800">{status.error}</p>}</div></fieldset>}
    {removal && canEdit && <Dialog open title={linked.length ? `${title}下还有企业` : `删除${removal.kind}${title}？`}
      onClose={() => setRemoval(null)} closeLabel={linked.length ? '返回调整' : '取消'}
      action={!linked.length && <Button className="!border-red-700 !bg-red-700 hover:!bg-red-800" onClick={remove}>确认删除</Button>}>
      {linked.length ? <><p>请先为以下企业更改所属行业，或逐家删除企业。</p>
        <ul className="mt-3 max-h-48 list-disc space-y-1 overflow-y-auto pl-6">{linked.map(company => <li key={company.id}>{company.name || '未命名企业'}</li>)}</ul></>
        : <p>{removal.row.id && removal.row.id > 0 ? `点击「保存对照表」后，归档时将无法选择${title}。历史项目和 NAS 文件夹会保留。` : '这条新增记录将从当前表单移除。'}</p>}
    </Dialog>}
  </Panel>
}
