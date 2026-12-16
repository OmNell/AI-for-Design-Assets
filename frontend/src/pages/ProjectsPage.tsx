import { categoryLabel, categoryKey } from '../lib/projectCategory'
import { useFeatureVisibility } from '../components/FeatureVisibility'
import { RemixProjectLink } from '../components/remix/RemixEntry'
import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { getProjects, type ProjectQuery } from '../api/catalog'
import { classificationSearch, DirectoryTree, type Classification } from '../components/catalog/DirectoryTree'
import { ProjectDetails, useAssetOperations } from '../components/catalog/AssetDetails'
import { projectOpenPath } from '../lib/permanentLinks'
import { Badge, Button, ContextPane, EmptyState, ErrorState, FileIcon, Input, LoadingState, Pagination, Select, Table, ViewSwitch } from '../components/ui'

export const statusNames: Record<string, string> = { active: '有效', voided: '已作废', deleted: '已删除', ingesting: '入库中' }

export function ProjectsPage({ embedded = false, remixPicker = false }: { embedded?: boolean; remixPicker?: boolean }) {
  const permanentLinks = useFeatureVisibility()('catalog.permanent_links')
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const won = params.get('won')
  const classification: Classification = { won: categoryKey(won), industry: params.get('industry') ?? '', company: params.get('company') ?? '' }
  const [filters, setFilters] = useState({ q: '', page: 1, sort: 'newest' })
  const [text, setText] = useState('')
  const canOperate = useAssetOperations()
  const [choosingProject, setChoosingProject] = useState(false)
  const [picked, setPicked] = useState<number>()
  const [view, setView] = useState<'list' | 'grid'>('list')
  const query: ProjectQuery = { ...classification, ...filters, only_with_products: remixPicker || undefined }
  const list = useQuery({ queryKey: ['projects', query], queryFn: () => getProjects(query), placeholderData: keepPreviousData })
  const rows = list.isPlaceholderData ? [] : list.data?.items ?? []
  const selected = rows.find(item => item.id === picked)
  const selectProject = (id: number) => {
    if (choosingProject && canOperate) navigate(`/projects/${id}/operations`)
    else setPicked(id)
  }
  const update = (patch: Partial<typeof filters>) => { setFilters(current => ({ ...current, ...patch, page: patch.page ?? 1 })); setPicked(undefined) }
  const classify = (value: Classification) => { setParams(classificationSearch(value)); update({}) }

  return <div className="min-w-0 space-y-4">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div>{!embedded && <h1 className="text-2xl font-semibold tracking-tight">{remixPicker ? '产品二创' : '全部资产'}</h1>}
        <p className="mt-1 text-slate-500">{remixPicker ? '选择已入库项目，再选择一张商品图片开始二创。' : '按项目分类、行业或企业浏览已入库项目。'}</p>
      </div>
      {!remixPicker && <div className="flex flex-wrap items-center gap-2">
        {canOperate && (selected ? <Link to={`/projects/${selected.id}/operations`} className="ui-button ui-primary" title={`变更「${selected.project_name}」`}>资产变更</Link>
          : <Button onClick={() => setChoosingProject(true)}>资产变更</Button>)}
        <Link to="/projects/voided" className="ui-button ui-secondary">查看作废项目</Link>
      </div>}
    </header>
    {!remixPicker && canOperate && choosingProject && <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-blue-50 px-4 py-2 text-blue-900">
      <span role="status">点击要变更的项目，进入该项目的资产操作页。</span>
      <Button primary={false} onClick={() => setChoosingProject(false)}>取消选择</Button>
    </div>}
    <div className={remixPicker ? undefined : "browse-layout"} data-context={Boolean(selected)}>
      {!remixPicker && <DirectoryTree value={classification} onChange={classify} />}
      <section className="ui-panel min-w-0 overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 p-3">
          <form className="flex min-w-0 flex-1 flex-wrap items-center gap-2" onSubmit={event => { event.preventDefault(); update({ q: text.trim() }) }}>
            <Input aria-label="搜索项目" className="min-w-[10rem] flex-1" placeholder="立项编号 / 项目名 / 企业名" value={text} onChange={event => setText(event.target.value)} />
            <Button type="submit">查找</Button>
          </form>
          <div className="flex flex-wrap items-center gap-2"><Select aria-label="排序" className="!w-auto" value={filters.sort} onChange={event => update({ sort: event.target.value })}>
            <option value="newest">最近入库</option><option value="oldest">最早入库</option><option value="code">按编号</option><option value="name">按项目名</option>
          </Select>{!remixPicker && <ViewSwitch view={view} onChange={setView} />}</div>
        </div>
        {(list.isPending || list.isPlaceholderData) ? <LoadingState>正在加载项目…</LoadingState> : list.isError ? <ErrorState retry={() => void list.refetch()}>{list.error.message}</ErrorState> :
          remixPicker ? (rows.length ? <ul className="divide-y divide-slate-200">{rows.map(row =>
            <li key={row.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
              <Link className="flex min-w-0 items-center gap-3 hover:text-blue-700" to={`/projects/${row.id}?remix=1`}>
                <FileIcon folder /><span className="min-w-0"><span className="block break-words font-medium">{row.project_name}</span>
                  <span className="text-sm text-slate-500">{row.project_code} · {row.company_name} · {row.products} 件商品</span></span>
              </Link>
              <RemixProjectLink project={row.id} />
            </li>)}</ul> : <EmptyState title={filters.q ? '未找到含商品图片的匹配项目' : '暂无可二创的商品图片'} />) :
          !rows.length ? <EmptyState title={embedded && !filters.q && !classification.won && !classification.industry && !classification.company ? "暂无已入库项目" : "没有找到项目"} /> : view === 'list' ?
            <Table label="项目列表"><thead><tr><th>项目</th><th>企业</th><th>项目分类</th><th>文件</th><th>操作</th></tr></thead>
              <tbody>{rows.map(item => <tr key={item.id} className={picked === item.id ? 'bg-blue-50' : ''} onClick={() => selectProject(item.id)} onDoubleClick={() => navigate(projectOpenPath(item, permanentLinks))}>
                <td className="min-w-0"><button type="button" className="flex w-full min-w-0 items-center gap-2 text-left">
                  <FileIcon folder /><span className="min-w-0"><span className="block break-words font-medium">{item.project_name}</span><span className="text-xs text-slate-500">{item.project_code}</span></span>
                </button></td><td className="min-w-0 break-words text-slate-600">{item.company_name}<p className="text-xs text-slate-500">{item.industry_name}</p></td>
                <td><Badge tone={item.won === true ? 'success' : 'neutral'}>{categoryLabel(item.won)}</Badge></td><td>{item.files}</td>
                <td><Link onClick={event => event.stopPropagation()} className="ui-link whitespace-nowrap" to={projectOpenPath(item, permanentLinks)}>打开</Link></td>
              </tr>)}</tbody></Table> :
            <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,10rem),1fr))] gap-3 p-3">{rows.map(item =>
              <div key={item.id} className={`min-w-0 rounded-lg border p-3 ${picked === item.id ? 'border-blue-300 bg-blue-50' : 'border-slate-200'}`}>
                <button type="button" className="w-full text-left" onClick={() => selectProject(item.id)} onDoubleClick={() => navigate(projectOpenPath(item, permanentLinks))}>
                  <FileIcon folder /><span className="mt-2 block break-words font-medium">{item.project_name}</span><span className="text-xs text-slate-500">{item.project_code}</span>
                </button><Link className="ui-link mt-2 block text-xs" to={projectOpenPath(item, permanentLinks)}>打开项目</Link>
              </div>)}</div>}
        {list.data && list.data.total > 0 && <Pagination total={list.data.total} page={filters.page} pages={Math.ceil(list.data.total / list.data.page_size)} onChange={page => update({ page })} />}
      </section>
      {!remixPicker && selected && <ContextPane title="项目详情" onClose={() => setPicked(undefined)}><ProjectDetails row={selected} /></ContextPane>}
    </div>
  </div>
}
