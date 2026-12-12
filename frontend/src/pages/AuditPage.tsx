import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'
import { Button, Dialog, Panel } from '../components/ui'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { changePath, claimAudit, confirmAuditProduct, getAudit, passAudit, rejectAudit, releaseAudit, savePins, type AuditData, type PinInput } from '../api/audit'
import { OperationDiff } from '../components/ops/OperationDiff'
import { SupplementAuditComparison } from '../components/ops/SupplementComparison'
import { OperationExecution } from '../components/ops/OperationExecution'
import { useAuthStore } from '../stores/auth'
import { AssetPreview } from '../components/AssetPreview'
import { IngestPanel } from '../components/IngestPanel'
import { ImageViewer } from '../components/review/ImageViewer'
import { ProductList, RoundHistory } from '../components/review/ProductList'
import { TagForm } from '../components/review/TagForm'
import { Thumb } from '../components/review/Thumb'
import { PathPicker } from '../components/audit/PathPicker'

const message = (reason: unknown) => reason instanceof Error ? reason.message : '操作未完成，请重试'
const stageNames = { first: '初审', final: '终审' }
const Row = ({ label, children }: { label: string; children: React.ReactNode }) => <div className="grid grid-cols-[76px_minmax(0,1fr)] gap-2 border-b border-slate-400/15 py-2.5 text-sm"><dt className="text-slate-500">{label}</dt><dd className="min-w-0">{children}</dd></div>

export function AuditPage() {
  const id = Number(useParams().id)
  const valid = Number.isInteger(id) && id > 0
  const user = useAuthStore(state => state.user)
  const client = useQueryClient()
  const key = useMemo(() => ['audit', id], [id])
  const available = useFeatureVisibility()
  const audit = useQuery({ queryKey: key, queryFn: () => getAudit(id), enabled: valid, retry: false, refetchInterval: 30000 })
  const [current, setCurrent] = useState<number | null>(null)
  const [displayed, setDisplayed] = useState('')
  const [previewAttempt, setPreviewAttempt] = useState(0)
  const [tab, setTab] = useState<'info' | 'tags'>('info')
  const [sideBySide, setSideBySide] = useState(false)
  const [compareOriginal, setCompareOriginal] = useState(true)
  const [checks, setChecks] = useState<Record<string, boolean>>({})
  const [selectingAll, setSelectingAll] = useState(false)
  const [pins, setPins] = useState<PinInput[]>([])
  const [editingPath, setEditingPath] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [comment, setComment] = useState('')
  const [deleteCode, setDeleteCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState('')
  const pinQueue = useRef(Promise.resolve())
  const data = audit.data
  const reviewPaused = !!data?.pauses?.review || !!data?.stage && !available(`audit.${data.stage}`)
  const confirmedProducts = new Set(data?.confirmed_product_ids)
  const remainingProducts = data?.review.products.filter(product => !confirmedProducts.has(product.id)) ?? []
  const allProductsConfirmed = remainingProducts.length === 0
  // 服务端的暂存钉点只在首次加载和换批次时灌入本地，之后以本地编辑为准。
  const loaded = data ? `${data.review.batch.id}:${data.review.batch.round}:${data.stage}:${data.claimed_by_me}:${data.version}` : ''
  useEffect(() => { setChecks({}); setRejecting(false); setComment(''); setDeleteCode(''); setEditingPath(false); if (data) setPins(data.pins.map(pin => ({ batch_product_id: pin.batch_product_id, x: pin.x, y: pin.y, text: pin.text }))) }, [loaded])
  useEffect(() => { setSelectingAll(false) }, [loaded, reviewPaused, allProductsConfirmed])
  useEffect(() => { if (!allProductsConfirmed) setChecks({}) }, [allProductsConfirmed])

  if (!valid) return <Panel><p role="alert">批次编号不正确</p></Panel>
  if (audit.isPending) return <Panel><p>正在加载审核页…</p></Panel>
  if (audit.isError || !data) return <Panel><p role="alert" className="text-red-800">{audit.error?.message ?? '审核页加载失败'}</p><Link to="/" className="mt-4 inline-block text-sm text-blue-700 underline underline-offset-4">返回首页</Link></Panel>

  const { review, path, stage } = data
  const { batch, fields, products } = review
  const selected = products.find(product => product.id === current) ?? products[0]
  const previewKey = `${loaded}:${selected?.id}:${selected?.batch_file_id}:${selected?.fingerprint}:${previewAttempt}`
  const waitingForImage = !!selected && !confirmedProducts.has(selected.id) && displayed !== previewKey
  const selectProduct = (productId: number) => { if (productId !== selected?.id) setDisplayed(''); setCurrent(productId) }
  const operation = data.operation
  const assignment = operation?.kind === 'supplement' && selected
    ? operation.params.products?.find(row => row.id === selected.id && 'existing_product_id' in row)
    : undefined
  const original = assignment && 'existing_product_id' in assignment
    ? operation?.before.products.find(row => row.id === assignment.existing_product_id) : undefined
  const comparing = !!original && compareOriginal
  const comparingSet = selected?.kind === 'set' && sideBySide && !comparing
  const items = products.filter(product => product.kind === 'item')
  const mine = data.claimed_by_me
  const pathPaused = !!data.pauses?.path || !available('audit.destination_edit') || !!operation && !available('postop.move')
  const immediateDelete = operation?.kind === 'void' && !!operation.params.immediate_delete
  const confirmDelete = immediateDelete && stage === 'final'
  const confirmLabel = operation?.purge?.confirm_label
  const passPaused = !!data.pauses?.pass || stage === 'final' && (operation
    ? (operation.kind === 'purge' || immediateDelete) && !available('postop.purge')
    : !available('ingest.publish'))
  const checklist = Object.entries(data.checklist)
  const allChecked = checklist.every(([item]) => checks[item])
  const canSelectAll = !!stage && mine && !reviewPaused && !busy && allProductsConfirmed && !allChecked
  const reviewScope = immediateDelete ? '本次申请包含立即物理删除，请核对删除清单、历史副本及操作原因。' : operation ? '本次审核覆盖本批次的变更清单。' : `本次审核覆盖本批次全部 ${products.length} 张主图及资料。`
  const pathBlocked = stage === 'final' && !path.effective && !data.operation
  const pinCounts = pins.reduce<Record<number, number>>((counts, pin) => ({ ...counts, [pin.batch_product_id]: (counts[pin.batch_product_id] ?? 0) + 1 }), {})
  const run = async (action: () => Promise<AuditData>, after?: (result: AuditData) => void) => {
    setBusy(true); setError('')
    try {
      const result = await action()
      await client.cancelQueries({ queryKey: key, exact: true })
      client.setQueryData(key, result)
      void client.invalidateQueries({ queryKey: ['queue'] }); void client.invalidateQueries({ queryKey: ['todos'] })
      after?.(result)
    } catch (reason: unknown) { setError(message(reason)); setChecks({}); void audit.refetch() } finally { setBusy(false) }
  }
  const storePins = (next: PinInput[]) => { setPins(next); pinQueue.current = pinQueue.current.then(() => savePins(id, data.version, next)).then(() => undefined).catch((reason: unknown) => setError(message(reason))) }
  const selectedPins = selected ? pins.map((pin, index) => ({ ...pin, index })).filter(pin => pin.batch_product_id === selected.id) : []
  const relationDraft = selected ? selected.relation_items.map(item => item.batch_product_id) : []
  const accepted = operation?.kind === 'supplement' && selected?.kind === 'set'
    ? operation.params.batch_set_items?.[String(selected.id)] ?? [] : []
  const catalogMembers = operation?.before.products.filter(p => accepted.includes(p.id)) ?? []

  return <div className="space-y-4">
    <div className="ui-panel px-6 py-4"><div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-0"><h1 className="truncate text-lg font-semibold">{stage ? stageNames[stage] : '审核记录'} · {batch.project_code} {batch.company_name} {batch.project_name}</h1>
        <p className="mt-1.5 text-xs text-slate-500">{batch.batch_no} · {batch.status} · 第 {batch.round} 轮 · 责任人 {batch.owner_name}
          <Link to={stage === 'final' ? '/final-review' : '/first-review'} className="ml-3 text-blue-700 underline underline-offset-4">返回队列</Link></p>
        <p data-testid="claim-state" className="mt-2 text-sm">{!stage ? `批次当前为「${batch.status}」，不在待审状态，仅供查看。` : mine ? '你已领取本批次，可以审核。' :
          data.blocked ? '你已完成本轮初审，请由另一位有终审权限的用户终审。' : data.claimed_by ? `已由 ${data.claimed_by.name} 领取。` : data.can_claim ? '尚未领取。领取后才能钉意见、通过或驳回。' : '当前账号没有这一级的审核权限，仅供查看。'}</p>
        {reviewPaused && <UnderConstruction>仍可查看审核记录及释放领取</UnderConstruction>}
        {done && <p role="status" className="mt-1 text-sm text-emerald-800">{done}</p>}
        {error && !rejecting && <p role="alert" className="mt-1 text-sm text-red-800">{error}</p>}</div>
      <div className="flex shrink-0 flex-wrap gap-2" data-testid="review-actions">{!reviewPaused && data.can_claim && <Button disabled={busy} onClick={() => void run(() => claimAudit(id, data.version))}>领取</Button>}
        {stage && data.claimed_by && (mine || user?.roles.includes('admin')) && <Button primary={false} disabled={busy} onClick={() => void run(() => releaseAudit(id, data.version))}>释放领取</Button>}
        {stage && !reviewPaused && <Button danger disabled={busy || !mine}
          title={!mine ? '只有本轮领取人可以驳回' : undefined}
          onClick={() => { setError(''); setRejecting(true) }}>驳回</Button>}
      </div>
    </div></div>

    {['入库中', '入库异常', '已入库'].includes(batch.status) && (data.operation
      ? <OperationExecution batchId={id} projectId={data.operation.before.project.id} kind={data.operation.kind} />
      : <IngestPanel batchId={id} />)}
    {!!data.operation?.external_replacements?.length && <section role="alert" className="space-y-2 rounded-lg bg-amber-50 p-4 text-sm text-amber-950">
      <h2 className="font-semibold">请核对外部覆盖的文件</h2>
      <p>以下原件已被覆盖。通过两级审核后将接纳与巡检结果一致的上传文件，保留旧版指纹和覆盖记录，旧版原件无法从覆盖件恢复。</p>
      {data.operation.external_replacements.map(row => <div key={row.file_id} className="break-all">
        <strong>{row.rel_path} · 巡检记录 #{row.finding_id}</strong>
        <p>原 SHA-256 {row.original}</p><p>待接纳 SHA-256 {row.fingerprint}</p>
      </div>)}
    </section>}
    {data.supplement && <SupplementAuditComparison comparison={data.supplement} batchId={batch.id} version={batch.review_snapshot_hash} />}
    {data.operation && <OperationDiff operation={data.operation} />}

    <div className={data.operation && !products.length ? "grid grid-cols-1" : "editor-layout review-layout"}>
      {(!data.operation || products.length > 0) && <div className="ui-panel min-h-0 min-w-0 overflow-hidden p-3"><div data-testid="product-list" className="editor-list h-full overflow-y-auto pr-1">
        <ProductList batchId={batch.id} products={products} fields={fields} selectedId={selected?.id} onSelect={selectProduct} pinCounts={pinCounts}
          auditConfirmations={mine && stage ? confirmedProducts : undefined} /></div></div>}

      {(!data.operation || products.length > 0) && <div className="ui-panel min-h-0 min-w-0 overflow-hidden p-3">{selected ? <div className="flex h-full flex-col">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-sm"><span className="truncate font-medium">{selected.display_name}</span>
          {original && <label className="flex items-center gap-2 text-xs text-slate-600"><input type="checkbox" checked={compareOriginal}
            onChange={event => setCompareOriginal(event.target.checked)} />对比原主图</label>}
          {selected.kind === 'set' && !comparing && <label className="flex items-center gap-2 text-xs text-slate-600"><input type="checkbox" checked={sideBySide} onChange={event => setSideBySide(event.target.checked)} />并排显示包含的单品</label>}</div>
        {mine && stage && !reviewPaused && <div className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-blue-50 px-3 py-2">
          <p role="status" className="text-sm text-slate-700">本级已确认 {products.length - remainingProducts.length}/{products.length} 张主图</p>
          {waitingForImage && <div className="flex items-center gap-2 text-sm">主图显示后可确认<Button primary={false} onClick={() => setPreviewAttempt(value => value + 1)}>重新加载主图</Button></div>}
          <Button primary={!confirmedProducts.has(selected.id)} disabled={busy || waitingForImage}
            onClick={() => void run(() => confirmAuditProduct(id, data.version, selected.id, !confirmedProducts.has(selected.id)))}>
            {confirmedProducts.has(selected.id) ? '撤销本图确认' : '确认当前主图'}
          </Button>
        </div>}
        <div className={`review-preview min-h-0 flex-1 ${comparing || comparingSet ? 'grid grid-cols-2 gap-3' : ''}`}>
          {comparing && original && <section className="min-h-0 min-w-0 overflow-y-auto rounded-2xl bg-slate-50 p-2" aria-label="原主图">
            <h3 className="mb-2 break-words text-xs font-medium">原主图 · {original.product_code}</h3>
            <AssetPreview key={original.file_id} fileId={original.file_id} name={original.display_name} verifiedOnly compact />
          </section>}
          <div className="flex min-h-0 min-w-0 flex-col">
            {comparing && <h3 className="mb-2 break-words p-2 text-xs font-medium">待审新主图 · {selected.display_name}</h3>}
            <div className="min-h-0 flex-1"><ImageViewer key={previewKey} onDisplay={ready => setDisplayed(ready ? previewKey : '')} batchId={batch.id} fileId={selected.batch_file_id} version={selected.fingerprint ?? ''} name={selected.display_name} pins={selectedPins}
            onPin={mine && !reviewPaused ? (x, y) => { storePins([...pins, { batch_product_id: selected.id, x, y, text: '' }]); setTab('info') } : undefined} /></div>
          </div>
          {comparingSet && <div className="min-h-0 overflow-y-auto rounded-2xl bg-slate-50 p-2"><div className="grid grid-cols-2 gap-2">{items.filter(item => relationDraft.includes(item.id)).map(item =>
            <button type="button" key={item.id} className="rounded-xl bg-slate-50 p-1.5 text-left hover:bg-slate-50" onClick={() => selectProduct(item.id)}>
              <Thumb batchId={batch.id} fileId={item.batch_file_id} version={item.fingerprint ?? ''} size={1024} alt={`${item.display_name} 图片`} className="aspect-square w-full" />
              <span className="mt-1 block truncate text-xs">{item.display_name}</span></button>)}
            {catalogMembers.map(item => <section key={item.product_code} className="min-w-0 rounded-xl p-1.5">
              <AssetPreview fileId={item.file_id} name={item.display_name} verifiedOnly compact />
              <p className="mt-1 break-words text-xs">{item.product_code} · {item.display_name}</p>
            </section>)}</div></div>}
        </div></div> : <p className="p-6 text-sm text-slate-500">本批次没有主图。</p>}</div>}

      <div className="ui-panel min-h-0 min-w-0 overflow-hidden p-3"><div className="flex h-full flex-col">
        <div role="tablist" className="mb-2 flex gap-1 rounded-lg bg-slate-100 p-1 text-sm">{([['info', '审核信息'], ['tags', '标签（只读）']] as const).map(([value, label]) =>
          <button key={value} type="button" role="tab" aria-selected={tab === value} className={`flex-1 rounded-md py-1.5 ${tab === value ? 'bg-white font-medium' : 'text-slate-600'}`} onClick={() => setTab(value)}>{label}</button>)}</div>
        <div className="min-h-0 flex-1 overflow-y-auto pr-1">{tab === 'tags' ? selected ?
          <TagForm key={selected.id} supplement={operation?.kind === 'supplement'} batchId={batch.id} product={selected} fields={fields} items={items} editable={false} busy onChange={() => undefined} onRetry={() => undefined} onRemove={() => undefined}
            relationDraft={relationDraft} onRelationDraft={() => undefined} onConfirmRelations={() => undefined} /> : <p className="text-sm text-slate-500">没有主图。</p> :
          <div data-testid="audit-info"><dl>
            {!operation && <Row label="上传名称">{path.company_name}</Row>}
            <Row label="存放位置">{path.effective ? <span className="break-all">{path.effective.split('/').join(' / ')}</span> :
              <span className="text-amber-900">归属待定，终审时请选择归属企业。</span>}
              {path.final && path.recommended && path.final !== path.recommended && <p className="mt-1 text-xs text-slate-500">原推荐位置：{path.recommended.split('/').join(' / ')}</p>}
              {pathPaused && mine && stage === 'final' && !reviewPaused && <UnderConstruction>仍可查看存放位置</UnderConstruction>}
              {!reviewPaused && !pathPaused && data.can_edit_path && !editingPath && <div className="mt-2"><Button primary={!path.effective} disabled={busy} onClick={() => setEditingPath(true)}>{path.effective ? '修改存放位置' : '选择归属企业'}</Button></div>}
              {!reviewPaused && !pathPaused && data.can_edit_path && editingPath && <PathPicker won={batch.won} rawName={path.company_name} busy={busy} onCancel={() => setEditingPath(false)} onSave={(won, company) => void run(() => changePath(id, data.version, won, company), () => setEditingPath(false))} />}</Row>
            <Row label="预检提醒">{data.acks.length ? data.acks.map(item => <p key={item}>{item}</p>) : '无'}</Row>
            <Row label="核对记录">人工修改 {data.stats.manual_edits} 处 · 确认 AI 值 {data.stats.ai_confirmed} 处 · 明确留空 {data.stats.confirmed_unknown} 项 · 追加 {data.stats.appended} 张 · 移除 {data.stats.removed} 张</Row>
            <Row label="套装关系">{data.relations.length ? data.relations.map(item => <p key={item.set_id}>{item.set_name} → {item.items.join('、') || '（不含单品）'}
              <span className="text-xs text-slate-500">（AI 推荐 {item.ai_count}，人工补 {item.manual_count}）</span></p>) : '没有套装图'}</Row>
            <Row label="上传人备注">{data.note ? <span className="whitespace-pre-wrap">“{data.note}”</span> : '无'}</Row>
            <Row label="资料夹">{data.folder_counts.map(item => `${item.name} ${item.count} 个`).join(' · ')}</Row>
          </dl>
          {mine && <section className="mt-3"><h3 className="text-sm font-medium">钉图意见（随驳回发出，通过则作废）</h3>
            {!pins.length && <p className="mt-1 text-xs text-slate-500">在大图左下角点「钉意见」，再点图片上的位置。</p>}
            <ul className="mt-2 space-y-2">{pins.map((pin, index) => <li key={index} className="flex items-start gap-2 text-xs">
              <button type="button" className="mt-1.5 shrink-0 rounded-full bg-red-600 px-1.5 text-white" title="查看这张图" onClick={() => selectProduct(pin.batch_product_id)}>{products.find(product => product.id === pin.batch_product_id)?.display_name ?? '图'}</button>
              <input aria-label={`第 ${index + 1} 条钉图意见`} className="field !rounded-xl !px-2.5 !py-1.5 text-xs" maxLength={500} placeholder="写下这里的问题" value={pin.text}
                onChange={event => setPins(pins.map((item, position) => position === index ? { ...item, text: event.target.value } : item))} onBlur={() => storePins(pins)} disabled={reviewPaused} />
              <button type="button" aria-label={`删除第 ${index + 1} 条钉图意见`} className="mt-1.5 shrink-0 text-slate-500 hover:text-red-700" disabled={reviewPaused} onClick={() => storePins(pins.filter((_, position) => position !== index))}>删除</button></li>)}</ul></section>}
          <section className="mt-4"><h3 className="mb-2 text-sm font-medium">历次意见</h3><RoundHistory history={data.history} /></section>
          {mine && !reviewPaused && <section className="mt-4 rounded-xl bg-slate-50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium">整批审核清单</h3>
              <Button primary={false} className="!border-blue-200 !text-blue-700" disabled={!canSelectAll}
                onClick={() => setSelectingAll(true)}>一键全选清单</Button>
            </div>
            <p className="mt-1 text-xs text-slate-600">{reviewScope}</p>
            {!allProductsConfirmed && <p className="mt-2 rounded-lg bg-amber-50 p-2 text-sm text-amber-900">
              还有 {remainingProducts.length} 张主图待确认。逐张确认后可勾选整批清单。
            </p>}
            <div className="mt-2 grid grid-cols-2 gap-x-3 gap-y-2">{checklist.map(([item, label]) => <label key={item} className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={!!checks[item]} disabled={busy || !allProductsConfirmed}
                onChange={event => setChecks(current => ({ ...current, [item]: event.target.checked }))} />{label}</label>)}</div>
            {pathBlocked && <p data-testid="path-blocked" className="mt-3 text-xs text-amber-900">{pathPaused ? '位置待定，核定位置后才能通过。' : '请先在上方点击「选择归属企业」，选定分部或子项目所属的企业，再提交整批审核。'}</p>}
            {confirmDelete && !passPaused && <label className="mt-3 block rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-900">
              输入编号 <strong>{confirmLabel}</strong> 确认终审通过后立即物理删除
              <input className="field mt-2" value={deleteCode} disabled={busy} onChange={event => setDeleteCode(event.target.value)} autoComplete="off" />
            </label>}
            {passPaused ? <UnderConstruction>已保留审核状态</UnderConstruction> :
            <div className="mt-3 flex gap-3"><Button danger={confirmDelete} disabled={busy || !allProductsConfirmed || !allChecked || pathBlocked || confirmDelete && (!confirmLabel || deleteCode.trim() !== confirmLabel)}
              title={!allProductsConfirmed ? '请逐张确认主图' : !allChecked ? '审核清单未全部勾选' : undefined}
              onClick={() => void run(() => passAudit(id, data.version, checks, confirmDelete ? deleteCode.trim() : undefined), () => {
                setChecks({})
                setDone(confirmDelete ? '终审已通过，物理删除已提交执行。' : stage === 'final' ? '终审已通过，已安排入库。' : '初审已通过，批次进入「待终审」。')
              })}>{confirmDelete ? '终审通过并执行物理删除' : '整批通过'}</Button>
            </div>}</section>}
          </div>}</div>
      </div></div>
    </div>

    <Dialog open={selectingAll && canSelectAll} title="确认全选审核清单" closeLabel="返回核对"
      onClose={() => setSelectingAll(false)}
      action={<Button onClick={() => {
        setChecks(Object.fromEntries(checklist.map(([item]) => [item, true])))
        setSelectingAll(false)
      }}>确认全选</Button>}>
      <p className="text-sm text-slate-700">你是否已经逐项仔细核对本批次，并确认全部 {checklist.length} 项无误？</p>
      <p className="mt-2 text-sm font-medium text-slate-700">{reviewScope}</p>
      <p className="mt-2 text-sm text-slate-600">确认全选会勾选清单。点击「整批通过」才会提交审核。</p>
    </Dialog>

    <Dialog open={rejecting && !reviewPaused} title="驳回批次" onClose={() => setRejecting(false)}>
      <p className="text-sm text-slate-500">整包驳回，退回上传人；修改后重新提交会从初审重新开始。{pins.length ? `将连同 ${pins.length} 条钉图意见一起发出。` : ''}</p>
      <textarea aria-label="总体意见" rows={5} maxLength={2000} className="field mt-4 text-sm" placeholder="总体意见（必填）" value={comment} onChange={event => setComment(event.target.value)} />
      {error && <p role="alert" className="mt-3 text-sm text-red-800">{error}</p>}
      <div className="mt-5"><Button danger disabled={busy || !mine || !comment.trim()} onClick={() => void run(async () => { await pinQueue.current; return rejectAudit(id, data.version, comment, pins) }, () => { setRejecting(false); setComment(''); setDone('已驳回，批次退回上传人。') })}>确认驳回</Button></div>
    </Dialog>
  </div>
}
