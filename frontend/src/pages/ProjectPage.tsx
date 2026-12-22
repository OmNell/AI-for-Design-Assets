import { useFeatureVisibility } from '../components/FeatureVisibility'
import { useEffect, useId, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { getProject, getProjectFiles, getProjectLogs, thumbUrl, type FileRow, type ProjectDetail } from '../api/catalog'
import { classificationSearch, allClasses, DirectoryTree } from '../components/catalog/DirectoryTree'
import { FileDetails, ProductDetails, ProjectDetails, useAssetOperations } from '../components/catalog/AssetDetails'
import { Badge, Breadcrumb, Button, Checkbox, ContextPane, EmptyState, ErrorState, FileIcon, FileThumbnail, Icon, LoadingState, Panel, Select, Table, ViewSwitch } from '../components/ui'
import { CopyLink } from '../components/CopyLink'
import { PreviewButton } from '../components/AssetPreview'
import { GroupCheckbox, useBundleDownload } from '../components/BundleDownload'
import { RemixEntry, RemixProjectFileEntry, useRemixAvailable } from '../components/remix/RemixEntry'
import { formatBytes } from '../lib/terms'
import { describeError, downloadFile, sequentialDownload, type BatchTransfer } from '../lib/download'

type Mode = 'files' | 'products' | 'history'
type Sort = 'name' | 'size' | 'recent'
type Pick = { kind: 'project' } | { kind: 'file'; row: FileRow } | { kind: 'product'; id: number } |
  { kind: 'history'; row: ProjectDetail['history'][number] }
const tabs: { key: Mode; title: string }[] = [{ key: 'files', title: '全部文件' }, { key: 'products', title: '商品资产' }, { key: 'history', title: '历史版本' }]

function fileOrder(a: FileRow, b: FileRow, order: Sort) {
  return order === 'size' ? b.size - a.size : order === 'recent' ? b.mtime - a.mtime : a.name.localeCompare(b.name, 'zh-CN', { numeric: true })
}

function ProjectLogs({ data }: { data: ProjectDetail }) {
  const [cursors, setCursors] = useState<number[]>([])
  const before = cursors.at(-1)
  const page = useQuery({ queryKey: ['project-logs', data.project.id, before],
    enabled: before !== undefined, queryFn: () => getProjectLogs(data.project.id, before!) })
  const rows = before === undefined ? data.logs : page.data?.items
  const next = before === undefined ? data.log_next_before_id : page.data?.next_before_id
  const total = page.data?.total ?? data.log_total ?? data.logs.length
  return <Panel><details><summary className="cursor-pointer font-semibold">操作记录（共 {total} 条）</summary>
    {rows ? <><p className="mt-2 text-sm">第 {cursors.length + 1} 页 · 本页 {rows.length} 条</p>
      <ul className="my-3 space-y-2 text-sm">{rows.map((row, index) => <li key={row.id ?? index}>{new Date(row.ts).toLocaleString('zh-CN')} · {row.user} · {row.action} · {row.result}</li>)}</ul></>
      : page.isError ? <ErrorState retry={() => void page.refetch()}>{page.error.message}</ErrorState> : <LoadingState>正在读取操作记录…</LoadingState>}
    <div className="flex gap-2">{before !== undefined && <Button primary={false} onClick={() => setCursors(value => value.slice(0, -1))}>上一页</Button>}
      {next && <Button primary={false} onClick={() => setCursors([...cursors, next])}>查看更早记录</Button>}</div>
  </details></Panel>
}

function ProjectBrowser({ data }: { data: ProjectDetail }) {
  const available = useFeatureVisibility()
  const canDownload = available('catalog.download')
  const canPreview = available('catalog.preview')
  const id = data.project.id
  const navigate = useNavigate()
  const operations = useAssetOperations()
  const tabId = useId()
  const remixAvailable = useRemixAvailable()
  const canRemix = remixAvailable && data.project.status === 'active'
  const [params, setParams] = useSearchParams()
  const selectingImage = canRemix && params.get('remix') === '1'
  const tab = params.get('tab')
  const mode: Mode = selectingImage ? 'products' : tab === 'products' || tab === 'history' ? tab : 'files'
  const [views, setViews] = useState<Record<Exclude<Mode, 'history'>, 'list' | 'grid'>>({ files: 'list', products: 'grid' })
  const [folder, setFolder] = useState('')
  const [sort, setSort] = useState<Sort>('name')
  const [selected, setSelected] = useState(() => new Set<number>())
  const bundle = useBundleDownload()
  const [pick, setPick] = useState<Pick>()
  const [busy, setBusy] = useState(false)
  const [transfer, setTransfer] = useState<BatchTransfer>()
  const [error, setError] = useState('')
  const files = useQuery({ queryKey: ['project-files', id], queryFn: () => getProjectFiles(id), enabled: mode === 'files' })
  const focusedFile = pick?.kind === 'file' ? files.data?.find(row => row.id === pick.row.id) : undefined
  const productById = new Map(data.products_list.map(item => [item.id, item]))
  const path = folder ? folder.split('/') : []
  const prefix = folder ? folder + '/' : ''
  const listed = (files.data ?? []).flatMap(row => {
    if (!row.rel_path.startsWith(prefix)) return []
    const rest = row.rel_path.slice(prefix.length)
    return rest && !rest.includes('/') ? [row] : []
  }).sort((a, b) => fileOrder(a, b, sort))
  const childFolders = new Map<string, number[]>()
  if (!folder) for (const item of data.folders) childFolders.set(item.name, [])
  for (const file of listed) childFolders.delete(file.name)
  const inFolder: number[] = []
  for (const row of files.data ?? []) {
    if (!row.rel_path.startsWith(prefix)) continue
    inFolder.push(row.id)
    const rest = row.rel_path.slice(prefix.length)
    if (rest.includes('/')) {
      const child = rest.split('/')[0]
      if (!childFolders.has(child)) childFolders.set(child, [])
      childFolders.get(child)!.push(row.id)
    }
  }
  const directories = [...childFolders.keys()].sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  const selection = (files.data ?? []).filter(row => selected.has(row.id)).map(row => row.id)
  const toggle = (ids: number[], checked: boolean) => setSelected(previous => {
    const next = new Set(previous)
    for (const fileId of ids) {
      if (checked) next.add(fileId)
      else next.delete(fileId)
    }
    return next
  })
  const group = (name?: string, className?: string) => canDownload && <GroupCheckbox
    ids={name ? childFolders.get(name)! : inFolder} label={name ? `选择资料夹 ${name}` : '选择全部文件'}
    selected={selected} onChange={toggle} className={className} />
  const enter = (next: string) => { setFolder(next); setError(''); setPick(undefined) }
  useEffect(() => {
    setPick(undefined)
    setSelected(new Set())
    setError('')
    setTransfer(undefined)
  }, [mode, selectingImage])
  const changeMode = (next: Mode, chooseImage = false) => {
    const target = new URLSearchParams(params)
    if (chooseImage) target.set('remix', '1')
    else target.delete('remix')
    if (next === 'files' || chooseImage) target.delete('tab')
    else target.set('tab', next)
    if (target.toString() !== params.toString()) setParams(target)
  }
  const download = async (fileId?: number) => {
    setBusy(true); setError(''); setTransfer(undefined)
    try {
      if (fileId !== undefined) await downloadFile(fileId)
      else await sequentialDownload(selection, setTransfer)
    } catch (reason) { setError(describeError(reason)) }
    finally { setBusy(false) }
  }
  const downloadZip = (whole: boolean) => {
    setTransfer(undefined)
    setError('')
    void bundle.start(whole ? { kind: 'project', project_id: id } : { kind: 'selection', project_id: id, file_ids: selection })
  }
  const contextTitle = pick?.kind === 'product' ? '商品详情' : pick?.kind === 'file' || pick?.kind === 'history' ? '文件详情' : '项目信息'
  return <div className="min-w-0 space-y-4">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0"><Breadcrumb><Link to="/projects" className="ui-link">全部资产</Link><Icon name="right" />
        <button type="button" className="min-w-0 break-words text-left text-slate-700 hover:text-blue-700" onClick={() => setPick({ kind: 'project' })}>{data.project.project_code} · {data.project.company_name}</button>
      </Breadcrumb><h1 className="mt-2 break-words text-2xl font-semibold">{data.project.project_name}</h1></div>
      <div className="flex flex-wrap items-center gap-2">
        {canRemix && data.products_list.length > 0 && <Button onClick={() => { changeMode('products', true); document.getElementById(`${tabId}-products`)?.focus() }}><Icon name="remix" />选图二创</Button>}
        {canDownload && <Button primary={false} disabled={busy || bundle.busy || !data.project.files}
          title="打包当前项目全部在库文件并保留目录结构，历史版本请单独下载" onClick={() => downloadZip(true)}>
          <Icon name="download" />下载整个项目</Button>}
        <Button primary={false} onClick={() => setPick({ kind: 'project' })}>项目信息</Button>
        <CopyLink url={data.project.link_url} asset="项目" />
        {operations && <Link className="ui-button ui-secondary" to={`/projects/${id}/operations`}>资产操作与作废记录</Link>}</div>
    </header>
    {bundle.notice}
    <div className="browse-layout" data-context={Boolean(pick)}>
      <DirectoryTree value={allClasses} active={data.project} onChange={value => navigate({ pathname: '/projects', search: classificationSearch(value).toString() })} />
      <div className="min-w-0 space-y-4">
        <section className="ui-panel min-w-0 overflow-hidden">
          <div role="tablist" aria-label="项目内容" className="flex flex-wrap gap-1 border-b border-slate-200 px-3 pt-2">
            {tabs.map((tab, i) => <button type="button" role="tab" key={tab.key} id={`${tabId}-${tab.key}`} aria-selected={mode === tab.key}
              aria-controls={`${tabId}-content`} tabIndex={mode === tab.key ? 0 : -1} onClick={() => changeMode(tab.key)}
              onKeyDown={event => {
                const index = event.key === 'ArrowRight' ? (i + 1) % tabs.length : event.key === 'ArrowLeft' ? (i + tabs.length - 1) % tabs.length :
                  event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : -1
                if (index >= 0) { event.preventDefault(); changeMode(tabs[index].key); document.getElementById(`${tabId}-${tabs[index].key}`)?.focus() }
              }}
              className="border-b-2 border-transparent px-3 py-2 text-sm font-medium text-slate-500 aria-selected:border-blue-600 aria-selected:text-blue-700">{tab.title}</button>)}
          </div>
          <div role="tabpanel" id={`${tabId}-content`} aria-labelledby={`${tabId}-${mode}`} className="min-w-0">
            {mode === 'files' && <>
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 p-3">
                <Breadcrumb><button type="button" onClick={() => enter('')} className="ui-link">项目根目录</button>
                  {path.map((part, i) => <span key={i} className="flex min-w-0 items-center gap-2"><Icon name="right" /><button type="button" onClick={() => enter(path.slice(0, i + 1).join('/'))} className="min-w-0 break-all text-left hover:text-blue-700">{part}</button></span>)}
                </Breadcrumb><div className="flex flex-wrap items-center gap-2">
                  <Select aria-label="文件排序" className="!w-auto" value={sort} onChange={event => setSort(event.target.value as Sort)}><option value="name">文件名</option><option value="recent">修改时间</option><option value="size">大小</option></Select>
                  <ViewSwitch view={views.files} onChange={value => setViews({ ...views, files: value })} />
                  {canDownload && <Button disabled={busy || bundle.busy || !selection.length} title="下载为一个 ZIP，保留原目录结构" onClick={() => downloadZip(false)}>
                    <Icon name="download" />下载所选文件{selection.length ? `（${selection.length}）` : ''}</Button>}
                </div>
              </div>
              {canDownload && selection.length > 0 && <div className="flex flex-wrap items-center gap-3 bg-blue-50 px-3 py-2 text-sm text-blue-900">
                <span>已选 {selection.length} 个文件 · 可跨目录选择，默认打包为 ZIP</span>
                <button type="button" className="ui-link" disabled={busy || bundle.busy} onClick={() => void download()}>逐个下载</button>
                <button type="button" className="ui-link" onClick={() => setSelected(new Set())}>清空选择</button>
              </div>}
              {error && <div className="px-3 py-2"><ErrorState>{error}</ErrorState></div>}
              {transfer && <div aria-live="polite" className="m-3 rounded-lg bg-slate-50 p-3 text-sm">
                <p>共 {transfer.total} 个 · 已发送 {transfer.sent} 个 · 失败 {transfer.failed.length} 个</p>
                {busy && transfer.current && <p className="break-words">正在处理 {transfer.current}</p>}
                {transfer.failed.map((row, i) => <p key={i} className="break-words text-red-800">{row.name} · {row.message}</p>)}
              </div>}
              {files.isPending ? <LoadingState>正在读取文件…</LoadingState> : files.isError ? <ErrorState retry={() => void files.refetch()}>{files.error.message}</ErrorState> :
                !listed.length && !directories.length ? <EmptyState title="此资料夹暂无文件" /> : <>
                {canDownload && views.files === 'grid' && inFolder.length > 0 && <label className="m-3 flex items-center gap-2 text-sm">{group()}全选当前目录及子目录</label>}
                {views.files === 'list' ? <div className="asset-file-table"><Table label="项目文件"><thead><tr>
                  <th className="w-10" title="全选当前目录及子目录">{group()}</th>
                  <th>名称</th><th data-file-size>大小</th><th data-file-time>修改时间</th><th data-file-actions>操作</th></tr></thead><tbody>
                  {directories.map(name => <tr key={name}><td>{group(name)}</td><td><button type="button" className="flex w-full min-w-0 items-center gap-2 text-left font-medium" onClick={() => enter(prefix + name)}><FileIcon folder /><span className="min-w-0 break-all">{name}</span></button></td><td data-file-size>—</td><td data-file-time>—</td><td /></tr>)}
                  {listed.map(row => <tr key={row.id} className={pick?.kind === 'file' && pick.row.id === row.id ? 'bg-blue-50' : ''}
                    onClick={() => setPick({ kind: 'file', row })} onDoubleClick={canDownload ? () => navigate(`/files/${row.id}`) : undefined}>
                    <td onClick={event => event.stopPropagation()}>{canDownload && <Checkbox aria-label={`选择 ${row.name}`} checked={selected.has(row.id)} onChange={event => toggle([row.id], event.target.checked)} />}</td>
                    <td className="max-w-[25rem]"><button type="button" onClick={() => setPick({ kind: 'file', row })} className="flex w-full min-w-0 items-center gap-2 text-left"><FileIcon name={row.name} /><span title={row.name} className="line-clamp-2 min-w-0 break-all font-medium">{row.name}</span></button></td>
                    <td data-file-size className="whitespace-nowrap text-xs">{formatBytes(row.size)}</td><td data-file-time className="whitespace-nowrap text-xs text-slate-500">{new Date(row.mtime).toLocaleString('zh-CN')}</td>
                    <td><div className="flex flex-wrap items-center gap-2 whitespace-nowrap">
                      <PreviewButton inList fileId={row.id} name={row.name} declared={row.can_preview} />
                      {canDownload && <><Link to={`/files/${row.id}`} className="ui-link">打开</Link><button type="button" disabled={busy} className="ui-button ui-secondary" onClick={event => { event.stopPropagation(); void download(row.id) }}>下载</button></>}
                    </div></td>
                  </tr>)}
                </tbody></Table></div> : <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,9.5rem),1fr))] gap-3 p-3">
                  {directories.map(name => <div key={name} className="relative min-w-0 rounded-lg border border-slate-200 hover:bg-blue-50">
                    {group(name, 'absolute left-4 top-4')}
                    <button type="button" className="h-full w-full p-3 text-left" onClick={() => enter(prefix + name)}>
                      <span className="grid place-items-center"><FileIcon folder /></span><span className="mt-2 block break-all">{name}</span></button>
                  </div>)}
                  {listed.map(row => <div key={row.id} className={`relative min-w-0 rounded-lg border p-2 ${pick?.kind === 'file' && pick.row.id === row.id ? 'border-blue-300 bg-blue-50' : 'border-slate-200'}`}>
                    {canDownload && <Checkbox aria-label={`选择 ${row.name}`} checked={selected.has(row.id)} onChange={event => toggle([row.id], event.target.checked)} className="absolute left-4 top-4" />}
                    <button type="button" className="w-full text-left" onClick={() => setPick({ kind: 'file', row })} onDoubleClick={canDownload ? () => navigate(`/files/${row.id}`) : undefined}>
                      <FileThumbnail name={row.name} /><span className="mt-2 block break-all font-medium">{row.name}</span><span className="text-xs text-slate-500">{formatBytes(row.size)}</span></button>
                    <div className="mt-2 flex flex-wrap gap-3 text-xs">
                      <PreviewButton inList fileId={row.id} name={row.name} declared={row.can_preview} />
                      {canDownload && <Link to={`/files/${row.id}`} className="ui-link">打开详情</Link>}
                    </div>
                  </div>)}
                </div>}
                </>}
            </>}
            {mode === 'products' && <>
              {selectingImage && data.products_list.length > 0 && <p role="status" className="border-b border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
                请选择商品主图，点击「基于此图二创」开始。要使用项目共享图片，请到「全部文件」选中图片。
              </p>}
              <div className="flex items-center justify-between gap-3 border-b border-slate-200 p-3"><span className="text-slate-500">共 {data.products_list.length} 件商品</span>
                <ViewSwitch view={views.products} onChange={value => setViews({ ...views, products: value })} /></div>
              {!data.products_list.length ? <EmptyState title="暂无有效商品" /> :
                <ul className={views.products === 'grid' ? 'grid grid-cols-[repeat(auto-fill,minmax(min(100%,10rem),1fr))] gap-3 p-3' : 'divide-y divide-slate-100'}>
                  {data.products_list.map(item => {
                    const members = item.kind === 'set' ? item.related.flatMap(id => {
                      const member = productById.get(id)
                      return member?.kind === 'item' ? [member] : []
                    }) : []
                    return <li key={item.id} className={`min-w-0 p-3 ${views.products === 'grid' ? 'rounded-lg border border-slate-200' : ''} ${pick?.kind === 'product' && pick.id === item.id ? 'bg-blue-50' : ''}`}>
                      <button type="button" onClick={() => setPick({ kind: 'product', id: item.id })} onDoubleClick={() => navigate(`/products/${item.id}`)} className={`w-full min-w-0 text-left ${views.products === 'list' ? 'flex items-center gap-3' : ''}`}>
                        <div className={views.products === 'list' ? 'w-14 shrink-0' : 'mb-2'}><FileThumbnail src={canPreview ? thumbUrl(item.id) : undefined} name={item.display_name} /></div>
                        <span className="min-w-0"><span className="block break-words font-medium">{item.display_name}</span><span className="text-xs text-slate-500">{item.product_code} · {item.kind === 'set' ? '套装' : '单品'}</span></span>
                      </button>
                      <div className="mt-2 flex flex-wrap gap-1">{item.tags.slice(0, 3).map((tag, index) => <Badge key={index}>{tag}</Badge>)}</div>
                      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                        {canRemix && item.status === 'active' && item.file_id > 0 &&
                          <RemixEntry product={item.id} file={item.file_id} />}
                        <Link to={`/products/${item.id}`} className="ui-link">打开商品</Link>
                        <CopyLink url={item.link_url} asset="商品" />
                      </div>
                      {item.kind === 'set' && <details className="mt-2 break-words text-xs">
                        <summary className="cursor-pointer">包含的单品（{members.length}）</summary>
                        {members.length ? <ul className="mt-2 space-y-1">{members.map(member => <li key={member.id}>
                          <Link to={`/products/${member.id}`} className="ui-link">{member.display_name}</Link>
                        </li>)}</ul> : <p className="mt-2 text-slate-500">无关联单品</p>}
                      </details>}
                    </li>
                  })}
                </ul>}
            </>}
            {mode === 'history' && (data.history.length ? <Table label="历史版本">
              <thead><tr><th>历史文件</th><th>变更原因</th><th>时间</th><th>操作</th></tr></thead><tbody>
                {data.history.map(row => <tr key={row.id} className={pick?.kind === 'history' && pick.row.id === row.id ? 'bg-blue-50' : ''}>
                  <td className="break-all">{row.reason === 'external_replacement' ? row.old_rel_path :
                    <button type="button" className="text-left font-medium" onClick={() => setPick({ kind: 'history', row })} onDoubleClick={canDownload ? () => navigate(`/files/${row.file_id}`) : undefined}>{row.old_rel_path}</button>}</td>
                  <td className="break-words">{row.reason === 'external_replacement' ? '外部覆盖已通过双审，原件不可用' : row.reason}</td><td className="whitespace-nowrap">{new Date(row.created_at).toLocaleDateString('zh-CN')}</td>
                  <td><div className="flex flex-wrap items-center gap-2">
                    {row.reason !== 'external_replacement' && <PreviewButton inList fileId={row.file_id} name={row.old_rel_path} declared={row.can_preview} />}
                    {canDownload && row.reason !== 'external_replacement' && <Link to={`/files/${row.file_id}`} className="ui-link whitespace-nowrap">打开</Link>}
                    {operations && <Link to={`/projects/${id}/operations?file=${row.file_id}`} className="ui-button ui-secondary">版本操作</Link>}
                  </div></td>
                </tr>)}
              </tbody></Table> : <EmptyState title="暂无历史版本" />)}
          </div>
        </section>
        {data.logs.length > 0 && <ProjectLogs data={data} />}
      </div>
      {pick && <ContextPane title={contextTitle} onClose={() => setPick(undefined)}>
        {pick.kind === 'project' ? <ProjectDetails row={data.project} /> : pick.kind === 'product' ? <ProductDetails id={pick.id} /> :
          pick.kind === 'file' ? <div key={pick.row.id} className="space-y-3">
            {canRemix && focusedFile?.status === 'active' && <RemixProjectFileEntry file={focusedFile} products={data.products_list} />}
            <FileDetails id={pick.row.id} row={pick.row} />
          </div> :
            <FileDetails key={pick.row.id} id={pick.row.file_id} historyPreviewable={pick.row.can_preview} history={`${pick.row.reason} · ${pick.row.old_rel_path}`} />}
      </ContextPane>}
    </div>
  </div>
}

export function ProjectPage() {
  const id = Number(useParams().id)
  const valid = Number.isSafeInteger(id) && id > 0
  const detail = useQuery({ queryKey: ['project', id], queryFn: () => getProject(id), enabled: valid })
  if (!valid) return <ErrorState>项目编号不正确</ErrorState>
  if (detail.isPending) return <LoadingState>正在读取项目…</LoadingState>
  if (detail.isError) return <Panel><ErrorState retry={() => void detail.refetch()}>{detail.error.message}</ErrorState><Link to="/projects" className="ui-link mt-3 inline-block">返回项目列表</Link></Panel>
  return <ProjectBrowser key={id} data={detail.data} />
}
