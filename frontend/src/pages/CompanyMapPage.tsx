import { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { getCompanyMap, saveCompanyMap } from '../api/audit'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import { FeatureAvailability, useFeatureVisibility } from '../components/FeatureVisibility'
import { Button, Dialog, EmptyState, ErrorState, Icon, IconButton, Input, LoadingState, Panel, Select } from '../components/ui'
import { branches, deletedIds, findMatches, makeDraft, toUpdate, validateDraft,
  type Draft, type DraftCompany, type DraftIndustry, type Target } from './companyMapDraft'
import './company-map.css'

const two = (value: number | null | undefined) => value ? String(value).padStart(2, '0') : '新'
interface Removal { kind: '行业' | '企业'; row: DraftIndustry | DraftCompany; draft: Draft }

function DeleteButton({ kind, name, onClick }: { kind: string; name: string; onClick: () => void }) {
  return <IconButton label={`删除${kind} ${name || '未命名'}`} onClick={onClick}
    className="relative !border-transparent !bg-transparent !text-slate-500 hover:!bg-red-50 hover:!text-red-700">
    <Icon name="trash" /><span className="sr-only">删除{kind}</span>
  </IconButton>
}

export function CompanyMapPage() {
  const available = useFeatureVisibility()
  const canEdit = available('ops.company_map_edit')
  const recovery = useContext(FeatureAvailability)?.['ops.company_map_edit'] === 'recovery_read_only'
  const client = useQueryClient()
  const query = useQuery({ queryKey: ['company-map'], queryFn: getCompanyMap, retry: false })
  const loaded = useMemo(() => query.data && makeDraft(query.data), [query.data])
  // 草稿只在当前账号的工作台内存中短暂保留，退出登录会随查询缓存一起清除。
  const userId = useAuthStore(state => state.user?.id)
  const draftKey = ['company-map-draft', userId]
  const [edited, setEdited] = useState(() => client.getQueryData<Draft>(draftKey) ?? null)
  const [removal, setRemoval] = useState<Removal | null>(null)
  const nextId = useRef(0)
  if (nextId.current === 0) nextId.current = edited
    ? Math.min(0, ...edited.industries.map(row => row.id), ...edited.companies.map(row => row.id)) - 1 : -1
  const allocateId = () => nextId.current--
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<{ error?: string; ok?: string; stale?: boolean }>({})
  const [filter, setFilter] = useState<ReturnType<typeof findMatches> | null>(null)
  const [expanded, setExpanded] = useState<Record<number, boolean>>({})
  const [target, setTarget] = useState<Target | null>(null)
  const form = canEdit ? edited ?? removal?.draft ?? loaded : loaded
  const saveDisabled = !canEdit || !edited || busy || status.stale

  useLayoutEffect(() => {
    if (!target) return
    const input = document.getElementById(target.field)
    input?.focus({ preventScroll: true })
    input?.scrollIntoView?.({ block: 'center' })
    setTarget(null)
  }, [target])

  const dirty = !!edited
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])

  if (!form) return <Panel><h1 className="text-2xl font-semibold">企业对照表</h1>
    {query.isError ? <ErrorState retry={() => void query.refetch()}>{query.error.message}</ErrorState> : <LoadingState>正在加载对照表…</LoadingState>}
  </Panel>

  const { industries, companies, base } = form
  const removedIndustries = deletedIds(base.industries, industries)
  const removedCompanies = deletedIds(base.companies, companies)
  const groups = branches(form).flatMap(group => {
    if (!filter || filter.industries.has(group.industry.id)) return [group]
    const children = group.children.filter(row => filter.companies.has(row.company.id))
    return children.length ? [{ ...group, children }] : []
  })
  const isOpen = (id: number) => expanded[id] ?? (!!filter || id <= 0 || companies.length <= 40 || id === industries[0]?.id)
  const allOpen = groups.every(group => isOpen(group.industry.id))
  const search = (text: string) => {
    setFilter(text ? findMatches(form, text) : null)
    setExpanded({})
  }
  const reveal = (next: Target) => {
    setFilter(null)
    setExpanded(prev => ({ ...prev, [next.parent]: true }))
    setTarget(next)
  }
  const edit = (next: Draft) => {
    setEdited(next)
    client.setQueryData(draftKey, next)
    if (!status.stale) setStatus({})
  }
  const newCompany = (industry_id: number): DraftCompany => ({ id: allocateId(), name: '', industry_id, aliases: [], aliasText: '' })
  const addIndustry = (withCompany = false) => {
    const id = allocateId()
    const rows = withCompany ? [...companies, newCompany(id)] : companies
    edit({ ...form, industries: [...industries, { id, name: '' }], companies: rows })
    reveal({ parent: id, field: 'industry-' + id })
  }
  const addCompany = (parent: number) => {
    const company = newCompany(parent)
    edit({ ...form, companies: [...companies, company] })
    reveal({ parent, field: 'company-' + company.id })
  }
  const move = (company: DraftCompany, value: string) => {
    const create = value === 'new'
    const parent = create ? allocateId() : Number(value)
    edit({ ...form, industries: create ? [...industries, { id: parent, name: '' }] : industries,
      companies: companies.map(row => row === company ? { ...row, industry_id: parent } : row) })
    reveal({ parent, field: create ? 'industry-' + parent : 'company-' + company.id })
  }
  const linked = removal?.kind === '行业' ? removal.draft.companies.filter(item => item.industry_id === removal.row.id) : []
  const remove = () => {
    if (!removal || linked.length) return
    const { draft, kind, row } = removal
    edit(kind === '企业' ? { ...draft, companies: draft.companies.filter(item => item.id !== row.id) }
      : { ...draft, industries: draft.industries.filter(item => item.id !== row.id) })
    setRemoval(null)
  }
  const reset = () => {
    setEdited(null)
    client.removeQueries({ queryKey: draftKey, exact: true })
    setExpanded({})
    setFilter(null)
    setStatus({})
  }
  const save = async () => {
    if (!edited || saveDisabled) return
    const issue = validateDraft(edited)
    if (issue) { reveal(issue); setStatus({ error: issue.message }); return }
    setBusy(true); setStatus({})
    try {
      await client.cancelQueries({ queryKey: ['company-map'] })
      const saved = await saveCompanyMap(toUpdate(edited))
      if (useAuthStore.getState().user?.id !== userId) return
      client.setQueryData(['company-map'], saved)
      reset()
      void client.invalidateQueries({ queryKey: ['catalog-tree'] })
      void client.invalidateQueries({ queryKey: ['todos'] })
      // 保存后临时 ID 已由服务端分配，仍让正在操作的行业保持展开。
      const opened = new Set(industries.filter(row => isOpen(row.id)).map(row => row.name.trim()))
      setExpanded(Object.fromEntries(saved.industries.map(row => [row.id, opened.has(row.name)])))
      setStatus({ ok: '对照表已保存' })
    } catch (reason) {
      const stale = reason instanceof ApiError && reason.code === 'company_map_changed'
      setStatus({ stale, error: stale ? '对照表已被其他人更新。当前草稿已保留，请先复制需要保留的内容，再载入最新版。'
        : reason instanceof Error ? reason.message : '保存失败，请重试' })
    } finally { setBusy(false) }
  }
  const discard = async () => {
    if (!status.stale) { reset(); return }
    setBusy(true)
    try {
      await query.refetch({ throwOnError: true })
      reset()
      setStatus({ ok: '已载入最新对照表' })
    } catch (reason) {
      setStatus({ stale: true, error: reason instanceof Error ? reason.message : '读取失败，请重试' })
    } finally { setBusy(false) }
  }
  const title = removal ? `「${removal.row.name.trim() || '未命名' + removal.kind}」` : ''
  const originalParents = new Map(base.companies.map(row => [row.id, row.industry_id]))
  return <Panel className="company-map">
    <fieldset disabled={busy}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="map-title flex flex-wrap items-center gap-x-4 gap-y-1">
          <h1 className="text-2xl font-semibold">企业对照表</h1>
          <span className="text-sm text-slate-500">{industries.length} 个行业 · {companies.length} 家企业</span>
        </div>
        {canEdit && <Button onClick={() => addIndustry()}><Icon name="plus" />新增行业</Button>}
      </div>
      <p className="mb-5 mt-2 text-sm leading-relaxed text-slate-500">
        {canEdit && '点击名称即可编辑，多个改动可一起保存。'}序号只增不重排，已有 NAS 文件夹保持原样。
      </p>
      {!canEdit && <p role="status" className="mb-4 rounded-lg bg-amber-50 px-3 py-2 text-amber-900">
        {recovery ? '系统恢复期间，' : '企业对照表暂停编辑，'}当前仅可查看和搜索。
      </p>}
      {(industries.length > 0 || companies.length > 0 || filter) && <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="relative min-w-0 max-w-sm flex-[1_1_15rem]">
          <Icon name="search" className="pointer-events-none absolute left-3 top-2.5 text-slate-400" />
          <Input type="search" className="!pl-9" aria-label="搜索行业、企业或别名" placeholder="搜索行业、企业或别名"
            value={filter?.text ?? ''} onChange={event => search(event.target.value)} />
        </div>
        {filter && <button type="button" className="ui-link" onClick={() => search('')}>清空搜索</button>}
        {groups.length > 0 && <button type="button" className="ml-auto inline-flex items-center gap-1 py-2 text-slate-600 hover:text-blue-700"
          onClick={() => setExpanded(Object.fromEntries(groups.map(group => [group.industry.id, !allOpen])))}>
          <Icon name={allOpen ? 'down' : 'right'} />{allOpen ? '收起全部' : '展开全部'}
        </button>}
      </div>}
      {!groups.length && (filter ? <EmptyState title="没有匹配的行业或企业">试试企业别名或更短的关键词。</EmptyState>
        : <EmptyState title="还没有行业和企业">{canEdit && <><p>可同时填写行业和第一家企业，统一保存。</p>
          <Button primary={false} className="mt-3" onClick={() => addIndustry(true)}><Icon name="plus" />新增企业</Button></>}</EmptyState>)}
      <ul aria-label="行业与企业" className="space-y-3">{groups.map(({ industry, index, children }) => {
        const id = industry.id
        const open = isOpen(id)
        const label = industry.name || '未命名行业'
        return <li key={id} data-industry={id} className="rounded-xl border border-slate-200">
          <div className="map-branch">
            <button type="button" className="flex items-center gap-1 rounded-md p-1 text-blue-700 hover:bg-blue-100"
              aria-expanded={open} aria-label={`${open ? '收起' : '展开'}${label}`} onClick={() => setExpanded({ ...expanded, [id]: !open })}>
              <Icon name={open ? 'down' : 'right'} /><Icon name="folder" className="size-5" />
            </button>
            {id !== 0 && <span className="text-xs tabular-nums text-slate-500">{two(industry.seq)}</span>}
            {id && canEdit ? <label className="relative min-w-0 max-w-[14rem] flex-1">
              <Input id={'industry-' + id} aria-label={`行业 ${index + 1} 名称`} className="map-name !pr-8 font-semibold" placeholder="填写行业名称"
                value={industry.name} onChange={event => edit({ ...form, industries: industries.map(row => row === industry ? { ...row, name: event.target.value } : row) })} />
              <Icon name="pencil" className="pointer-events-none absolute right-2 top-2.5 text-slate-400" />
            </label> : <span className="font-semibold">{label}</span>}
            <span className="shrink-0 rounded-md bg-slate-200/70 px-2 py-1 text-xs text-slate-600">{filter && '匹配 '}{children.length} 家</span>
            {id !== 0 && canEdit && <div className="ml-auto flex items-center gap-2">
              <Button primary={false} className="!border-blue-200 !text-blue-700" title={`在${label}下新增企业`} onClick={() => addCompany(id)}><Icon name="plus" />新增企业</Button>
              <DeleteButton kind="行业" name={industry.name} onClick={() => setRemoval({ kind: '行业', row: industry, draft: form })} />
            </div>}
          </div>
          {open && (!children.length ? <p className="px-6 py-4 text-sm text-slate-500">该行业下还没有企业。</p>
            : <ul aria-label={label + '的企业'}>{children.map(({ company, index: position }) => {
              const update = (patch: Partial<DraftCompany>) => edit({ ...form, companies: companies.map(row => row === company ? { ...row, ...patch } : row) })
              const prefix = `企业 ${position + 1} `
              const moved = originalParents.get(company.id) !== company.industry_id
              return <li key={company.id} data-company={company.id} className="map-company">
                <div className="map-seq"><Icon name="building" />{moved ? '新' : two(company.seq)}</div>
                <label><span>标准名（2～10 字）</span>
                  <Input id={'company-' + company.id} aria-label={prefix + '标准名'} readOnly={!canEdit} value={company.name}
                    placeholder="填写企业标准名" onChange={event => update({ name: event.target.value })} /></label>
                <label><span>别名（顿号分隔）</span>
                  <Input id={'aliases-' + company.id} aria-label={prefix + '别名'} readOnly={!canEdit} value={company.aliasText}
                    placeholder={canEdit ? '选填，多个别名用顿号分隔' : '无'} onChange={event => update({ aliasText: event.target.value })} /></label>
                {canEdit && <><label><span>所属行业</span>
                  <Select id={'parent-' + company.id} aria-label={prefix + '所属行业'} value={company.industry_id ?? ''} onChange={event => move(company, event.target.value)}>
                    <option value="" disabled>选择行业</option>
                    {industries.map((row, i) => <option key={row.id} value={row.id}>{row.name.trim() || `未命名行业 ${i + 1}`}</option>)}
                    <option value="new">＋ 新建行业</option>
                  </Select></label>
                  <DeleteButton kind="企业" name={company.name} onClick={() => setRemoval({ kind: '企业', row: company, draft: form })} /></>}
              </li>
            })}</ul>)}
        </li>
      })}</ul>
      {canEdit && <div className="map-actions sticky bottom-0 z-10 mt-5 flex flex-wrap items-center justify-end gap-2 border-t border-slate-200 bg-white py-3">
        <div className="mr-auto text-sm">
          {!edited && !status.ok && !status.error && <p className="text-xs text-slate-500">标准名和别名用于匹配上传项目的归属企业。</p>}
          {edited && !status.error && <p role="status" className="text-amber-800">{removedCompanies.length || removedIndustries.length
            ? `待保存删除：${[removedCompanies.length && `${removedCompanies.length} 家企业`, removedIndustries.length && `${removedIndustries.length} 个行业`].filter(Boolean).join('、')}` : '有未保存的修改'}</p>}
          {status.ok && <p role="status" className="text-emerald-800">{status.ok}</p>}
          {status.error && <p role="alert" className="text-red-800">{status.error}</p>}
        </div>
        {edited && <Button primary={false} onClick={() => void discard()}>{status.stale ? '放弃修改并载入最新版' : '撤销本次修改'}</Button>}
        <Button disabled={saveDisabled} loading={busy} onClick={() => void save()}>保存对照表</Button>
      </div>}
    </fieldset>
    {removal && canEdit && <Dialog open title={linked.length ? `${title}下还有企业` : `删除${removal.kind}${title}？`}
      onClose={() => setRemoval(null)} closeLabel={linked.length ? '返回调整' : '取消'}
      action={!linked.length && <Button danger onClick={remove}>确认删除</Button>}>
      {linked.length ? <><p>请先为以下企业更改所属行业，或逐家删除企业。</p>
        <ul className="mt-3 max-h-48 list-disc space-y-1 overflow-y-auto pl-6">{linked.map(company => <li key={company.id}>{company.name || '未命名企业'}</li>)}</ul></>
        : <p>{removal.row.id > 0 ? `点击「保存对照表」后，归档时将无法选择${title}。历史项目和 NAS 文件夹会保留。` : '这条新增记录将从当前表单移除。'}</p>}
    </Dialog>}
  </Panel>
}
