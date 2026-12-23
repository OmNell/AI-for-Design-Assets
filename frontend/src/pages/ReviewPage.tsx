import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'
import { Button, Panel } from '../components/ui'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams, useNavigate, useSearchParams } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { appendProduct, bulkUpdate, changeOwner, getReview, patchProduct, removeProduct, retryProductAi, setRelations,
  type DraftValue, type Pending, type ProductPatch, type ProductUpdate, type ReviewData, type ReviewProduct } from '../api/review'
import { getOperation, updateOperation, type OperationInput } from '../api/operations'
import { SupplementReviewPanel } from '../components/ops/SupplementWorkspace'
import { AssetPreview } from '../components/AssetPreview'
import { clearDraft, draftKey, draftValues, readDraft, recoveryFields, sendDraft, type ReviewDraft } from '../lib/reviewDrafts'
import { DraftSaver, type SaveStatus } from '../lib/draftSaver'
import { formatBytes, splitTerms } from '../lib/terms'
import { useAuthStore } from '../stores/auth'
import { BatchThumbnailContext, useBatchThumbnails } from '../lib/useBatchThumbnails'
import { SubmissionStatus, useSubmission } from '../components/review/SubmissionStatus'
import { ProductList, RoundHistory } from '../components/review/ProductList'
import { TerminateBatchButton } from '../components/TerminateBatchButton'
import { Thumb } from '../components/review/Thumb'
import { ImageViewer } from '../components/review/ImageViewer'
import { TagForm } from '../components/review/TagForm'
import { AppendModal, BulkModal, OwnerModal, RemoveModal } from '../components/review/ReviewModals'

export function mergePatch(older: ProductPatch, newer: ProductPatch): ProductPatch {
  const confirmations = { ...older.confirmations }
  for (const key of Object.keys(newer.tags ?? {})) delete confirmations[key]
  return { tags: { ...older.tags, ...newer.tags }, free_text: newer.free_text ?? older.free_text,
    confirmations: { ...confirmations, ...newer.confirmations },
    resolve_flags: [...new Set([...(older.resolve_flags ?? []), ...(newer.resolve_flags ?? [])])] }
}
/** 把尚未保存的修改先显示在界面上；计数等以服务端返回为准。 */
export function applyPatch(product: ReviewProduct, patch: ProductPatch): ReviewProduct {
  const tags = { ...product.tags }
  for (const [key, value] of Object.entries(patch.tags ?? {})) {
    const old = tags[key]
    if (old ? old.value === value : !value.trim()) continue
    tags[key] = { ...old, confirmation_status: 'pending', value, terms: splitTerms(value), source: 'manual', ai_value: old?.ai_value ?? '', flag: null }
  }
  for (const [key, status] of Object.entries(patch.confirmations ?? {})) {
    const old = tags[key]
    if (!old) continue
    const value = status === 'confirmed_unknown' ? '' : old.value
    tags[key] = { ...old, value, terms: splitTerms(value), confirmation_status: status, flag: null,
      source: old.source === 'manual' || old.value !== value ? 'manual' : 'ai_confirmed' }
  }
  const text = patch.free_text
  return { ...product, tags, flags: product.flags.filter(flag => !(patch.resolve_flags ?? []).includes(flag)),
    ...(text !== undefined && text !== product.free_text ? { free_text: text, free_text_source: 'manual' } : {}) }
}
const message = (reason: unknown) => reason instanceof Error ? reason.message : '操作未完成，请重试'
const saveLabels: Record<SaveStatus, string> = { saved: '所有修改已保存', dirty: '有未保存的修改…', saving: '正在保存…', error: '保存失败' }

function describeDraftValue(field: string, state: DraftValue) {
  if (field.startsWith('flag:')) return state.value === '1' ? '待核对' : '已处理'
  const status = state.status && { pending: '未确认', confirmed_value: '已确认具体值', confirmed_unknown: '已确认留空' }[state.status]
  return (state.value || '（空）') + (status ? ' · ' + status : '')
}

function pendingText(pending: Pending): string[] {
  return [pending.fields_unconfirmed ? `标签未确认 ${pending.fields_unconfirmed} 项` : '', pending.invalid_files ? `文件未就绪 ${pending.invalid_files} 项` : '',
    pending.missing_main_image ? '缺少有效主图' : '', pending.yellow ? `黄色 ${pending.yellow} 项` : '', pending.relations_unconfirmed ? `套装关系未确认 ${pending.relations_unconfirmed} 个` : '',
    pending.failed ? `打标失败 ${pending.failed} 张` : '', pending.processing ? `正在打标 ${pending.processing} 张` : ''].filter(Boolean)
}
type Modal = 'bulk' | 'append' | 'remove' | 'owner' | null

export function ReviewPage() {
  const id = Number(useParams().id)
  const userId = useAuthStore(state => state.user?.id)
  return <ReviewWorkspace key={`${userId}:${id}`} id={id} />
}

function ReviewWorkspace({ id }: { id: number }) {
  const available = useFeatureVisibility()
  const submitEnabled = available('review.submit')
  const bulkEnabled = available('review.bulk_edit')
  const appendEnabled = available('review.append_image')
  const ownerEnabled = available('ops.owner_change', false)
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const preferredProduct = Number(params.get('replace')) || null
  const valid = Number.isInteger(id) && id > 0
  const user = useAuthStore(state => state.user)
  const client = useQueryClient()
  const key = useMemo(() => ['review', id, user?.id], [id, user?.id])
  const [save, setSave] = useState<{ state: SaveStatus; message?: string }>({ state: 'saved' })
  const [supplementDirty, setSupplementDirty] = useState(false)
  const [compareOriginal, setCompareOriginal] = useState(false)
  const [current, setCurrent] = useState<number | null>(null)
  const [checked, setChecked] = useState<Set<number>>(new Set())
  const [drafts, setDrafts] = useState<Record<number, number[]>>({})
  const [sideBySide, setSideBySide] = useState(false)
  const [modal, setModal] = useState<Modal>(null)
  const [working, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState(() => { try { return localStorage.getItem(`review-note-${user?.id}-${id}`) ?? '' } catch { return '' } })
  // 每次服务端确认一次写入就加一，用来丢弃在写入之前发出的旧查询结果。
  const writes = useRef(0)
  const localEdits = useRef(new Map<number, ReviewDraft>())
  const [storageWarning, setStorageWarning] = useState(false)
  const [handledDrafts, setHandledDrafts] = useState(false)
  const [recoveryChoices, setRecoveryChoices] = useState<Record<string, 'local' | 'server'>>({})
  const active = useRef(true)
  const hiding = useRef(false)
  const saver = useMemo(() => new DraftSaver<ProductPatch, ProductUpdate>({ delay: 600, merge: mergePatch,
    send: productId => sendDraft(id, localEdits.current.get(productId)!, hiding.current),
    saved: (productId, result, newer) => {
      if (!active.current) return
      if (!newer) localEdits.current.delete(productId)
      writes.current++
      client.setQueryData<ReviewData>(key, data => data && { ...data, pending: result.pending,
        products: data.products.map(product => product.id === productId ? newer ? applyPatch(result.product, newer) : result.product : product) })
    },
    status: (state, text) => setSave({ state, message: text }) }), [id, client, key])
  const review = useQuery({ queryKey: key, enabled: valid, retry: false,
    queryFn: async () => {
      let data: ReviewData
      let mark: number
      do { mark = writes.current; data = await getReview(id) } while (mark !== writes.current)
      return { ...data, products: data.products.map(product => { const waiting = saver.pending(product.id); return waiting ? applyPatch(product, waiting) : product }) }
    },
    refetchInterval: result => result.state.data?.pending.processing ? 1500 : false })
  useEffect(() => {
    // 离开页面时把还没发出的草稿用 keepalive 请求送出，避免丢失最后几百毫秒的输入。
    active.current = true
    const leave = () => {
      for (const [productId] of saver.drain()) {
        const entry = localEdits.current.get(productId)!
        void sendDraft(id, entry, true).catch(() => { /* 未确认的修改保留在本机草稿中。 */ })
      }
    }
    const hide = () => { hiding.current = true; void saver.flush() }
    const show = () => { hiding.current = false }
    window.addEventListener('pagehide', hide)
    window.addEventListener('pageshow', show)
    return () => {
      active.current = false
      window.removeEventListener('pagehide', hide)
      window.removeEventListener('pageshow', show)
      leave()
      saver.dispose()
    }
  }, [saver, id])
  useEffect(() => { try { if (note) localStorage.setItem(`review-note-${user?.id}-${id}`, note); else localStorage.removeItem(`review-note-${user?.id}-${id}`) } catch { /* 存储不可用时备注只保留在本页。 */ } }, [note, id, user?.id])

  const data = review.data
  const [imageRefresh, setImageRefresh] = useState(0)
  const thumbnails = useBatchThumbnails(id, data?.batch.status, data?.products, imageRefresh)
  const submission = useSubmission(id, valid, receipt => {
    if (receipt.status === 'succeeded') {
      if (data?.batch.status !== '已驳回' || receipt.round > data.batch.round) setNote('')
      for (const queryKey of [['batches'], ['batch', id], ['todos']]) void client.invalidateQueries({ queryKey })
    }
    void client.invalidateQueries({ queryKey: key })
  })
  const busy = working || submission.sending || submission.processing
  const isSupplement = data?.batch.kind === 'supplement'
  const supplement = useQuery({ queryKey: ['operation', id, user?.id], queryFn: () => getOperation(id), enabled: isSupplement, retry: false })
  const supplementData = supplement.data
  const assignments = (supplementData?.params.products ?? []) as { id: number; existing_product_id: number | null }[]
  const products = data?.products ?? []
  const selected = products.find(product => product.id === current) ?? products[0]
  const items = useMemo(() => products.filter(product => product.kind === 'item'), [products])

  if (!valid) return <Panel><p role="alert">批次编号不正确</p></Panel>
  if (review.isPending) return <Panel><p>正在加载核对页…</p></Panel>
  if (review.isError || !data) return <Panel><p role="alert" className="text-red-800">{review.error?.message ?? '核对页加载失败'}</p><Link to="/" className="mt-4 inline-block text-sm text-blue-700 underline underline-offset-4">返回首页</Link></Panel>

  const { batch, fields, pending } = data
  const editable = batch.editable
  const unsavedRelations = products.some(p => {
    const draft = drafts[p.id]
    return draft && (draft.length !== p.relation_items.length || p.relation_items.some(r => !draft.includes(r.batch_product_id)))
  })
  const supplementaryTodo = !isSupplement ? [] : [
    !supplementData ? '等待载入补充核对' : '',
    supplementDirty ? '保存补充核对' : '',
    !available('postop.replace') && (supplementData?.params.files?.some(row => row.choice === 'replace') ||
      assignments.some(row => row.existing_product_id != null)) ? '替换已暂停，请调整补充方案' : '',
    supplementData?.conflicts.some(file => file.conflict === 'conflict' &&
      !supplementData.params.files?.some(choice => choice.id === file.id)) ? '选择同名文件处理方式' : '',
    supplementData && products.some(product => !assignments.some(item => item.id === product.id)) ? '为每张补充主图选择商品身份' : '',
    supplementData && products.some(p => p.kind === 'set' && (p.recommended_existing_item_ids?.length ||
      assignments.some(a => a.id === p.id && a.existing_product_id != null)) &&
      supplementData.params.batch_set_items?.[String(p.id)] === undefined) ? '确认套装与已入库单品的关系' : '',
    supplementData?.required_relation_reviews?.some(id => supplementData.params.relation_reviews?.[String(id)] === undefined) ? '原套装关系待复核' : '',
  ].filter(Boolean)
  const todo = [...pendingText(pending), ...supplementaryTodo, ...(unsavedRelations ? ['请保存已调整的套装关系'] : [])]
  const change = (productId: number) => (patch: ProductPatch, immediate = false) => {
    client.setQueryData<ReviewData>(key, value => value && { ...value, products: value.products.map(product => product.id === productId ? applyPatch(product, patch) : product) })
    const product = products.find(item => item.id === productId)!
    const waiting = saver.pending(productId)
    const entry: ReviewDraft = { key: draftKey(user!.id, id, batch.round, productId, product.fingerprint),
      baseline: { ...draftValues(product, patch), ...localEdits.current.get(productId)?.baseline },
      productId, patch: waiting ? mergePatch(waiting, patch) : patch,
      revision: Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-') }
    localEdits.current.set(productId, entry)
    try { localStorage.setItem(entry.key, JSON.stringify(entry)) } catch { setStorageWarning(true) }
    setHandledDrafts(true)
    saver.change(productId, patch)
    if (immediate) void saver.flush()
  }
  // 整页类操作先把草稿存完，再用服务端返回的整页数据替换。
  const run = async (action: () => Promise<ReviewData>, done?: (result: ReviewData) => void) => {
    setBusy(true); setError('')
    try {
      if (!(await saver.flush())) throw new Error('还有修改没有保存成功，请先重试保存')
      const result = await action()
      writes.current++
      client.setQueryData(key, result)
      if (isSupplement && (products.length !== result.products.length ||
        products.some((product, index) => result.products[index]?.id !== product.id))) {
        await client.invalidateQueries({ queryKey: ['operation', id] })
      }
      done?.(result)
    } catch (reason: unknown) { setError(message(reason)) } finally { setBusy(false) }
  }
  const runProduct = async (action: () => Promise<ProductUpdate>, done?: () => void) => {
    setBusy(true); setError('')
    try {
      if (!(await saver.flush())) throw new Error('还有修改没有保存成功，请先重试保存')
      const result = await action()
      writes.current++
      client.setQueryData<ReviewData>(key, value => value && { ...value, pending: result.pending, products: value.products.map(product => product.id === result.product.id ? result.product : product) })
      done?.()
    } catch (reason: unknown) { setError(message(reason)) } finally { setBusy(false) }
  }
  const saveSupplement = async (input: OperationInput) => {
    if (!(await saver.flush())) throw new Error('还有修改没有保存成功，请先重试保存')
    const operation = await updateOperation(id, input, supplementData?.revision)
    await client.cancelQueries({ queryKey: key })
    client.setQueryData(['operation', id, user?.id], operation)
    writes.current++
    client.setQueryData(key, await getReview(id))
    setDrafts({})
  }
  const original = selected ? supplementData?.before.products.find(product => product.id === assignments.find(item => item.id === selected.id)?.existing_product_id) : undefined
  const openImageChange = (mode: 'append' | 'remove') => {
    if (supplementDirty) { setError('请先保存补充核对，再调整主图。'); return }
    setError(''); setModal(mode)
  }
  const close = () => { setModal(null); setError('') }
  const draft = selected ? drafts[selected.id] ?? selected.relation_items.map(item => item.batch_product_id) : []
  const toggle = (productId: number, on: boolean) => setChecked(value => { const next = new Set(value); if (on) next.add(productId); else next.delete(productId); return next })
  const selection = products.filter(product => checked.has(product.id)).map(product => product.id)
  // 最近一次驳回（本轮）：横幅、列表标记与大图钉点都来自它。
  const history = data.history ?? []
  const rejection = batch.status === '已驳回' ? history.find(item => item.decision === 'reject') : undefined
  const rejectPins = rejection?.pins ?? []
  const pinCounts = rejectPins.reduce<Record<number, number>>((counts, pin) => ({ ...counts, [pin.batch_product_id]: (counts[pin.batch_product_id] ?? 0) + 1 }), {})
  const recoverable = editable && user && !handledDrafts ? products.flatMap(product => {
    const entry = readDraft(draftKey(user.id, id, batch.round, product.id, product.fingerprint))
    return entry ? [{ entry, product, rows: recoveryFields(entry, product).map(row => ({
      ...row, choiceKey: JSON.stringify([entry.revision, row.field, row.server.value, row.server.status]),
    })) }] : []
  }) : []
  if (recoverable.length) return <Panel><h2 className="font-semibold">发现尚未保存到服务器的核对草稿</h2>
    <p className="my-3 text-sm">共 {recoverable.length} 张主图。遇到版本冲突时，请为每个字段选择要保留的值。</p>
    {recoverable.map(({ entry, product, rows }) => rows.filter(row => row.conflict).map(row => {
      const label = row.field === 'free_text' ? '自由描述' : row.field === 'flag:multi_object' ? '一图多物'
        : row.field === 'flag:description_conflict' ? '描述差异' : fields.find(field => 'tag:' + field.key === row.field)?.label ?? row.field
      return <fieldset key={entry.key + row.field} disabled={busy} className="mb-3 rounded-lg border border-amber-300 p-3">
        <legend className="px-1 font-semibold">{product.display_name} · {label}</legend>
        <div className="grid gap-2 sm:grid-cols-2">{(['server', 'local'] as const).map(side =>
          <label key={side} className="flex items-start gap-2 rounded border p-2 text-sm">
            <input type="radio" name={row.choiceKey} checked={recoveryChoices[row.choiceKey] === side}
              onChange={() => setRecoveryChoices(previous => ({ ...previous, [row.choiceKey]: side }))} />
            <span className="break-words">{side === 'local' ? '使用本机值' : '保留服务器值'}：{describeDraftValue(row.field, row[side])}</span>
          </label>)}</div>
      </fieldset>
    }))}
    {error && <p role="alert" className="mb-2 text-red-800">{error}</p>}
    <div className="flex gap-2"><Button disabled={busy || review.isFetching || recoverable.some(({ rows }) =>
      rows.some(row => row.conflict && !recoveryChoices[row.choiceKey]))} onClick={async () => {
      setBusy(true); setError('')
      try {
        for (const { entry, product, rows } of recoverable) {
          const selectedRows = rows.filter(row => !row.conflict || recoveryChoices[row.choiceKey] === 'local')
          if (!selectedRows.length) { clearDraft(entry); continue }
          const patch = selectedRows.reduce((all, row) => mergePatch(all, row.edit), {} as ProductPatch)
          patch.recovery_expected = { round: batch.round, fingerprint: product.fingerprint,
            fields: Object.fromEntries(selectedRows.map(row => [row.field, row.server])) }
          const result = await sendDraft(id, { ...entry, patch }, false)
          writes.current++
          client.setQueryData<ReviewData>(key, value => value && { ...value, pending: result.pending,
            products: value.products.map(item => item.id === product.id ? result.product : item) })
        }
        setHandledDrafts(true)
      } catch (reason) {
        setError(message(reason))
        await review.refetch()
      } finally { setBusy(false) }
    }}>恢复并保存草稿</Button><Button primary={false} disabled={busy} onClick={() => {
      recoverable.forEach(({ entry }) => clearDraft(entry)); setHandledDrafts(true)
    }}>放弃草稿，使用服务器版本</Button></div></Panel>
  const submit = async () => {
    setError('')
    try {
      if (!(await saver.flush())) throw new Error('还有修改没有保存成功，请先重试保存')
      await submission.submit({ note, expected_revision: isSupplement ? supplementData?.revision ?? undefined : undefined })
    } catch (reason) {
      setError(message(reason))
      if (isSupplement) await supplement.refetch()
      await review.refetch()
    }
  }
  const isUploader = user?.id === batch.uploader_id
  return <div className="space-y-4">
    {storageWarning && <p role="alert">浏览器无法保存本机草稿，请等到所有修改已保存后再离开。</p>}
    {batch.status === '已驳回' && <div data-testid="reject-banner" role="status" className="rounded-2xl border border-red-300/70 bg-red-100/70 px-5 py-3 text-sm text-red-900">
      <div className="flex items-start justify-between gap-4"><div className="min-w-0">
        <p className="font-medium">本批次已被驳回（第 {batch.round} 轮）{rejection ? ` · ${rejection.stage === 'final' ? '终审' : '初审'} ${rejection.reviewer_name}` : ''}。请按意见修改后重新提交，将从初审重新开始。</p>
        {rejection?.comment && <p className="mt-1 whitespace-pre-wrap">总体意见：{rejection.comment}</p>}
        {!!rejectPins.length && <p className="mt-1 text-xs">有 {rejectPins.length} 条意见钉在图片上，列表中带「钉」标记的图选中后可在大图上查看。</p>}</div>
        {isUploader && <TerminateBatchButton id={batch.id} disabled={busy} onTerminated={() => { void client.invalidateQueries({queryKey:['batches']}); navigate('/') }} />}</div>
      {history.length > 1 && <details className="mt-2"><summary className="cursor-pointer text-xs">查看历次意见（{history.length}）</summary><div className="mt-2"><RoundHistory history={history} /></div></details>}</div>}
    <div className="ui-panel px-6 py-4">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0"><h1 className="truncate text-lg font-semibold">{batch.project_code} {batch.company_name} {batch.project_name}
          <span className="ml-3 text-sm font-normal text-slate-600">· {batch.recommended_path ? '推荐位置：' + batch.recommended_path : '归属待终审核定'}</span></h1>
          <p className="mt-1.5 text-xs text-slate-500">{batch.batch_no} · {batch.status} · 责任人 {batch.owner_name}
            {ownerEnabled && ['待核对', '已驳回'].includes(batch.status) && user?.roles.includes('admin') && <button type="button" className="ui-button ui-secondary ml-2" disabled={busy} onClick={() => setModal('owner')}>更换责任人</button>}
            <Link to={`/batches/${batch.id}`} className="ml-3 text-blue-700 underline underline-offset-4">批次详情</Link></p>
          <p data-testid="pending" className={`mt-2 text-sm ${todo.length ? 'text-amber-900' : 'text-emerald-800'}`}>{submission.processing || submission.sending ? '请查看本轮送审进度。' : todo.length ? `待处理：${todo.join(' · ')}` : editable ? '待处理项已清零，可以提交审核。' : `第 ${batch.round} 轮 · ${batch.status}`}</p>
          <SubmissionStatus state={submission} />
          {editable && (!submitEnabled || !available('review.edit')) && <UnderConstruction>仍可查看核对内容</UnderConstruction>}
          {!editable && batch.note_to_reviewer && <p className="mt-2 text-sm">给审核的备注：{batch.note_to_reviewer}</p>}
          {!editable && <p className="mt-1 text-xs text-slate-500">{['待核对', '已驳回'].includes(batch.status) ? '只有当前批次责任人可以修改，当前为只读。' : `批次状态为「${batch.status}」，当前为只读。`}</p>}
        </div>
        {editable && <div className="flex w-full max-w-80 flex-col items-end gap-2">
          {submitEnabled && <textarea disabled={busy} aria-label="给审核的备注" rows={2} maxLength={2000} className="field !rounded-xl !px-3 !py-2 text-sm" placeholder="给审核的备注（可不填；对存放位置有异议写在这里）" value={note} onChange={event => setNote(event.target.value)} />}
          <div className="flex items-center gap-3">
            <span role="status" data-testid="save-status" className={`text-xs ${save.state === 'error' ? 'text-red-800' : 'text-slate-500'}`}>{saveLabels[save.state]}{save.state === 'error' && save.message ? `：${save.message}` : ''}
              {save.state === 'error' && <button type="button" className="ui-button ui-secondary ml-2" onClick={() => void saver.flush()}>重试</button>}</span>
            {submitEnabled && <Button disabled={busy || submission.loading || !!submission.error || submission.receipt?.status === 'succeeded' || !pending.can_submit || supplementaryTodo.length > 0 || unsavedRelations || save.state !== 'saved'} title={todo.length ? `提交前还需处理：${todo.join('、')}` : undefined}
              onClick={() => void submit()}>{submission.sending ? '正在发送…' : submission.processing ? '送审处理中' : submission.retryable ? '重新提交审核' : '提交审核'}</Button>}</div>
        </div>}
      </div>
      {error && !modal && <p role="alert" className="mt-2 text-sm text-red-800">{error}</p>}
    </div>

    {isSupplement && supplement.isError && <Panel><p role="alert" className="text-red-800">{supplement.error.message}</p></Panel>}
    {supplementData && <SupplementReviewPanel key={supplementData.revision ?? id} data={supplementData} products={products} editable={editable && available('postop.supplement')} busy={busy}
      preferredProduct={preferredProduct} version={editable ? null : batch.review_snapshot_hash} save={saveSupplement} onDirty={setSupplementDirty} />}

    <BatchThumbnailContext.Provider value={thumbnails}>
    <div className="editor-layout review-layout">
      <div className="ui-panel min-h-0 min-w-0 overflow-hidden p-3"><div className="flex h-full flex-col">
        <div data-testid="product-list" className="editor-list min-h-0 flex-1 overflow-y-auto pr-1"><ProductList batchId={batch.id}
          products={products} fields={fields} selectedId={selected?.id} onSelect={setCurrent} checked={editable && bulkEnabled ? checked : undefined}
          onToggle={toggle} savingConfirmations={productId => saver.pending(productId)?.confirmations} pinCounts={pinCounts} /></div>
        {editable && (bulkEnabled || appendEnabled) && <div className="mt-2 border-t border-slate-400/20 pt-2">
          {bulkEnabled && <div className="mb-2 flex items-center justify-between text-xs text-slate-500"><span>已选 {selection.length} 张</span>
            <span className="inline-flex flex-wrap gap-2"><button type="button" className="ui-button ui-secondary" onClick={() => setChecked(new Set(items.map(item => item.id)))}>全选单品</button>
              <button type="button" className="ui-button ui-secondary" onClick={() => setChecked(new Set())}>取消勾选</button></span></div>}
          <div className="flex flex-wrap gap-2">{bulkEnabled && <Button primary={false} disabled={busy || !selection.length} onClick={() => setModal('bulk')}>批量修改</Button>}
            {appendEnabled && <Button primary={false} disabled={busy} onClick={() => openImageChange('append')}>追加主图</Button>}</div></div>}
      </div></div>

      <div className="ui-panel min-h-0 min-w-0 overflow-hidden p-3">{selected ? <div className="flex h-full flex-col">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-sm"><span className="truncate font-medium">{selected.display_name}</span>
          {original && <label className="flex items-center gap-2 text-xs text-slate-600"><input type="checkbox" checked={compareOriginal} onChange={event => setCompareOriginal(event.target.checked)} />对比原主图</label>}
          {selected.kind === 'set' && <label className="flex items-center gap-2 text-xs text-slate-600"><input type="checkbox" checked={sideBySide} onChange={event => setSideBySide(event.target.checked)} />并排显示包含的单品</label>}</div>
        <div className={`review-preview min-h-0 flex-1 ${original && compareOriginal || selected.kind === 'set' && sideBySide ? 'grid grid-cols-2 gap-3' : ''}`}>
          <ImageViewer key={`${selected.id}:${imageRefresh}`} batchId={batch.id} fileId={selected.batch_file_id} version={selected.fingerprint ?? ''} name={selected.display_name}
            pins={rejectPins.filter(pin => pin.batch_product_id === selected.id)} onRetry={() => setImageRefresh(value => value + 1)} />
          {original && compareOriginal && <div className="min-h-0 overflow-y-auto rounded-2xl bg-slate-50 p-2">
            <p className="mb-2 text-xs text-slate-600">原主图 · {original.product_code}</p><AssetPreview fileId={original.file_id} name={original.display_name} />
          </div>}
          {selected.kind === 'set' && sideBySide && !(original && compareOriginal) && <div data-testid="side-items" className="min-h-0 overflow-y-auto rounded-2xl bg-slate-50 p-2">
            <div className="grid grid-cols-2 gap-2">{items.filter(item => draft.includes(item.id)).map(item => <button type="button" key={item.id} className="rounded-xl bg-slate-50 p-1.5 text-left hover:bg-slate-50" onClick={() => setCurrent(item.id)}>
              <Thumb batchId={batch.id} fileId={item.batch_file_id} version={item.fingerprint ?? ''} size={1024} alt={`${item.display_name} 图片`} className="aspect-square w-full" />
              <span className="mt-1 block truncate text-xs">{item.display_name}</span></button>)}</div>
            {!draft.length && <p className="p-4 text-sm text-slate-500">还没有勾选包含的单品。</p>}</div>}
        </div></div> : <p className="p-6 text-sm text-slate-500">本批次没有主图。可以在左侧追加。</p>}</div>

      <div className="ui-panel min-h-0 min-w-0 overflow-hidden p-3"><div data-testid="tag-form" className="h-full overflow-y-auto pr-1">{selected ?
        <TagForm key={selected.id} supplement={isSupplement} batchId={batch.id} product={selected} fields={fields} items={items} editable={editable} busy={busy} onChange={change(selected.id)}
          savingConfirmations={saver.pending(selected.id)?.confirmations}
          onBulkConfirm={bulk_confirmation => void runProduct(() => patchProduct(id, selected.id, { bulk_confirmation }))}
          descriptionHref={'/batches/' + id + '/pre-descriptions?product=' + selected.id + (preferredProduct ? '&replace=' + preferredProduct : '')}
          onRetry={() => void runProduct(() => retryProductAi(id, selected.id), () => void client.invalidateQueries({ queryKey: key }))} onRemove={() => openImageChange('remove')}
          relationDraft={draft} onRelationDraft={ids => setDrafts(value => ({ ...value, [selected.id]: ids }))}
          onConfirmRelations={() => void runProduct(() => setRelations(id, selected.id, draft), () => setDrafts(value => { const next = { ...value }; delete next[selected.id]; return next }))} /> :
        <p className="p-3 text-sm text-slate-500">选择左侧主图后在这里核对标签。</p>}</div></div>
    </div>
    </BatchThumbnailContext.Provider>

    <div className="ui-panel px-5 py-3"><details data-testid="folders"><summary className="cursor-pointer select-none text-sm font-medium">资料夹文件清单（{data.folders.reduce((sum, folder) => sum + folder.files.length, 0)} 个文件，核对阶段不能增减）</summary>
      <div className="mt-3 grid grid-cols-2 gap-4 xl:grid-cols-5">{data.folders.map(folder => <section key={folder.name} className="min-w-0"><h3 className="mb-2 text-xs font-semibold text-slate-600">{folder.name}（{folder.files.length}）</h3>
        <ul className="max-h-56 space-y-1 overflow-y-auto text-xs">{folder.files.map(file => <li key={file.name} className="flex justify-between gap-2"><span className="truncate" title={file.name}>{file.name}</span><span className="shrink-0 text-slate-500">{formatBytes(file.size)}</span></li>)}
          {!folder.files.length && <li className="text-slate-400">空</li>}</ul></section>)}</div></details></div>

    {bulkEnabled && modal === 'bulk' && <BulkModal fields={fields} count={selection.length} busy={busy} error={error} onClose={close}
      onApply={tags => void run(() => bulkUpdate(id, selection, tags), () => setModal(null))} />}
    {appendEnabled && modal === 'append' && <AppendModal busy={busy} error={error} onClose={close}
      onAppend={(kind, file, name) => void run(() => appendProduct(id, kind, file, name), result => { setModal(null); setDrafts({}); const added = result.products.find(product => product.file_name === name && product.kind === kind); if (added) setCurrent(added.id) })} />}
    {available('review.remove_image') && modal === 'remove' && selected && <RemoveModal name={selected.display_name} isItem={selected.kind === 'item'} busy={busy} error={error} onClose={close}
      onConfirm={() => void run(() => removeProduct(id, selected.id), () => { setModal(null); setCurrent(null); setDrafts({}); toggle(selected.id, false) })} />}
    {ownerEnabled && modal === 'owner' && <OwnerModal ownerId={batch.owner_id} busy={busy} error={error} onClose={close}
      onSave={userId => { setBusy(true); setError(''); changeOwner(id, userId).then(() => { setModal(null); return client.invalidateQueries({ queryKey: key }) }).catch((reason: unknown) => setError(message(reason))).finally(() => setBusy(false)) }} />}
  </div>
}
