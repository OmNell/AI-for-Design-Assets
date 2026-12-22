import { UnderConstruction, useFeatureVisibility } from '../FeatureVisibility'
import { Button, Panel } from '../ui'
import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { updateOperation, type OperationData, type OperationInput, type SupplementFile } from '../../api/operations'
import { confirmBatch, getBatch, getPreDescriptions } from '../../api/upload'
import type { ReviewProduct } from '../../api/review'
import { formatBytes } from '../../lib/terms'
import { supportsPreview } from '../../lib/filePreview'
import { TerminateBatchButton } from '../TerminateBatchButton'
import { Thumb } from '../review/Thumb'
import { AssetPreview } from '../AssetPreview'
import { SupplementPictures } from './SupplementComparison'

const conflictNames = { new: '新增', duplicate: '相同，跳过', conflict: '同路径不同内容' }
const choiceNames = { replace: '替换原文件', keep_both: '另存为新文件（自动命名）' }
const linkClass = 'text-sm text-blue-700 underline underline-offset-4'
type ConflictChoice = NonNullable<SupplementFile['choice']>
const toggle = (values: number[], id: number, checked: boolean) => checked ? [...values, id] : values.filter(value => value !== id)

function ConflictFiles({ data, choices, onChoice, replacedMains = new Set<number>(), version }: {
  data: OperationData; choices: Record<number, ConflictChoice>; replacedMains?: Set<number>; version?: string | null
  onChoice?: (id: number, choice: ConflictChoice | '') => void
}) {
  const available = useFeatureVisibility()
  const canReplace = available('postop.replace')
  const oldFiles = new Map(data.before.files.map(file => [file.id, file]))
  const replaced = data.conflicts.filter(row => row.conflict !== 'duplicate' &&
    (choices[row.id] === 'replace' || replacedMains.has(row.id))).length
  const keptBoth = data.conflicts.filter(row => choices[row.id] === 'keep_both').length
  const added = data.conflicts.filter(row => row.conflict === 'new' && !replacedMains.has(row.id)).length + keptBoth
  const rows = data.status === '已暂存' ? data.conflicts : data.conflicts.filter(row => row.conflict === 'conflict')
  return <div className="space-y-3">
    <p className="text-sm text-slate-600">新增 {added} · 替换 {replaced} · 跳过 {data.conflicts.filter(row => row.conflict === 'duplicate').length}
      {keptBoth > 0 && `（新增含另存 ${keptBoth}）`}</p>
    {rows.map(row => {
      const old = row.file_id ? oldFiles.get(row.file_id) : undefined
      const mainImage = /^(套装|单品)\/[^/]+\.(jpe?g|png)$/i.test(row.rel_path)
      return <section key={row.id} className="rounded-xl bg-slate-50 p-3">
        <h3 className="break-all text-sm font-medium">{row.rel_path} · {row.conflict ? conflictNames[row.conflict] : '尚未核对'}</h3>
        {row.external_change && <p role="alert" className="mt-2 rounded-lg bg-amber-50 p-2 text-sm text-amber-900">
          巡检发现此文件被外部覆盖。如需接纳当前 NAS 文件，请上传相同内容并选择替换。双审通过后保留原指纹和覆盖记录，无法从覆盖件还原原件。
        </p>}
        {row.conflict === 'conflict' && <div className="mt-3 grid grid-cols-2 gap-3 text-xs text-slate-600">
          <div className="min-w-0"><p>当前文件 {old ? formatBytes(old.size) : '—'}{old?.mtime && ` · ${new Date(old.mtime).toLocaleString('zh-CN')}`}</p>
            <p className="mt-1 break-all">SHA-256 {old?.fingerprint || '—'}</p>
            {old && <Link to={`/files/${old.id}`} className={linkClass}>打开当前文件</Link>}
            {mainImage && old && <details className="mt-2"><summary className="cursor-pointer">预览当前主图</summary><AssetPreview fileId={old.id} name={old.rel_path} /></details>}</div>
          <div className="min-w-0"><p>上传文件 {row.size !== undefined ? formatBytes(row.size) : '—'}{row.mtime !== undefined && ` · ${new Date(row.mtime).toLocaleString('zh-CN')}`}</p>
            <p className="mt-1 break-all">SHA-256 {row.fingerprint || '—'}</p>
            {mainImage && <Thumb batchId={data.batch_id} fileId={row.id} version={row.fingerprint ?? ''} size={300} alt={`新主图 ${row.rel_path}`} className="mt-2 max-h-36 max-w-48" />}</div>
        </div>}
        {row.conflict === 'conflict' && old && !mainImage && supportsPreview(row.rel_path)
          && (!version || choices[row.id] === 'replace') &&
          <SupplementPictures key={version ?? 'draft'} batchId={data.batch_id} version={version} original={old} uploaded={row} />}
        {row.conflict === 'conflict' && (onChoice ? <label className="mt-3 block text-sm">冲突处理
          <select className="field mt-1" value={choices[row.id] ?? ''} onChange={event => onChoice(row.id, event.target.value as ConflictChoice | '')}>
            <option value="">请选择</option>
            {(canReplace || choices[row.id] === 'replace') && <option value="replace" disabled={!canReplace}>替换原文件</option>}
            <option value="keep_both">另存为新文件（自动命名）</option>
          </select>
        </label> : <p className="mt-2 text-sm text-slate-600">{choiceNames[choices[row.id]] ?? '未选择处理方式'}</p>)}
      </section>
    })}
  </div>
}

export function SupplementWorkspace({ data }: { data: OperationData }) {
  const available = useFeatureVisibility()
  const editable = data.editable && available('postop.supplement')
  const id = data.batch_id
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const cache = useQueryClient()
  const batch = useQuery({ queryKey: ['batch', id], queryFn: () => getBatch(id), retry: false })
  const [choices, setChoices] = useState<Record<number, ConflictChoice>>(() => Object.fromEntries(data.conflicts.flatMap(row => row.choice ? [[row.id, row.choice]] : [])))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(data.revision)
  const ready = (available('postop.replace') || !Object.values(choices).includes('replace')) && !!data.conflicts.length && data.conflicts.every(row => row.conflict && (row.conflict !== 'conflict' || choices[row.id]))
  const replace = Number(params.get('replace'))
  const action = async () => {
    if (busy || !ready) return
    setBusy(true); setError('')
    try {
      const saved = await updateOperation(id, { ...data.params, files: Object.entries(choices).map(([id, choice]) => ({ id: Number(id), choice })) }, revision)
      setRevision(saved.revision)
      const descriptions = await getPreDescriptions(id)
      if (descriptions.products.length) {
        cache.setQueryData(['pre-descriptions', id], descriptions)
        await cache.invalidateQueries({ queryKey: ['operation', id] })
        navigate('/batches/' + id + '/pre-descriptions' + (replace > 0 ? '?replace=' + replace : ''))
        return
      }
      const value = await confirmBatch(id)
      cache.setQueryData(['batch', id], value)
      await cache.invalidateQueries({ queryKey: ['operation', id] })
      navigate(value.status === '待核对' ? `/batches/${id}/review${replace > 0 ? `?replace=${replace}` : ''}`
        : `/batches/${id}${replace > 0 ? `?replace=${replace}` : ''}`)
    } catch (reason) { setError(reason instanceof Error ? reason.message : '无法提交补充文件') }
    finally { setBusy(false) }
  }
  if (data.status !== '已暂存') return <Panel><p className="mb-4 text-sm">补充批次 · {data.status}</p>
    <Link className={linkClass} to={`/batches/${id}`}>查看批次详情</Link></Panel>
  return <Panel><div className="space-y-4">
    <div className="flex items-center justify-between gap-3"><h1 className="text-2xl font-semibold">核对补充文件</h1>
      <Link className={linkClass} to={`/batches/${id}`}>返回批次详情</Link></div>
    <p className="text-sm text-slate-600">{data.before.project.project_code} · {data.before.project.project_name}</p>
    <ConflictFiles data={data} choices={choices} onChoice={editable ? (id, choice) => setChoices(current => {
      const values = { ...current }
      if (choice) values[id] = choice
      else delete values[id]
      return values
    }) : undefined} />
    {error && <p role="alert" className="text-sm text-red-800">{error}</p>}
    {data.editable && <div className="flex gap-2">
      {editable ? <Button disabled={!ready || busy} onClick={() => void action()}>确认文件并继续核对</Button> : <UnderConstruction />}
      {!!batch.data && <TerminateBatchButton id={id} disabled={busy} onTerminated={() => navigate(`/batches/${id}`)} />}
    </div>}
  </div></Panel>
}

export function SupplementReviewPanel({ data, products, editable, busy, preferredProduct, save, onDirty, version }: {
  data: OperationData; products: ReviewProduct[]; editable: boolean; busy: boolean; preferredProduct: number | null; version: string | null
  save: (input: OperationInput) => Promise<void>; onDirty: (dirty: boolean) => void
}) {
  const available = useFeatureVisibility()
  const canReplace = available('postop.replace')
  const [choices, setChoices] = useState<OperationInput>(data.params)
  const [pendingMembers, setPendingMembers] = useState<Record<number, number[]>>({})
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const assignments = (choices.products ?? []) as { id: number; existing_product_id: number | null }[]
  const saved = (data.params.products ?? []) as typeof assignments
  const identityChanged = saved.length !== assignments.length || assignments.some(row =>
    !saved.some(previous => previous.id === row.id && (previous.existing_product_id ?? null) === (row.existing_product_id ?? null)))
  const fileChoices = Object.fromEntries((choices.files ?? []).map(row => [row.id, row.choice]))
  const replacedMains = new Set(products.filter(product => assignments.some(row => row.id === product.id && row.existing_product_id))
    .map(product => product.batch_file_id))
  const replacementBlocked = !canReplace && (Object.values(fileChoices).includes('replace') || replacedMains.size > 0)
  const oldProducts = data.before.products
  const oldItems = oldProducts.filter(row => row.kind === 'item' && row.status === 'active')
  const selectableItems = oldItems.filter(row => !assignments.some(choice => choice.existing_product_id === row.id))
  const newItems = products.filter(row => row.kind === 'item' && !assignments.some(a => a.id === row.id && a.existing_product_id))
  const sets = products.filter(row => row.kind === 'set')
  const required = data.required_relation_reviews ?? []
  const choose = (patch: OperationInput) => { setChoices(current => ({ ...current, ...patch })); onDirty(true); setMessage('') }
  const apply = async () => {
    setSaving(true); setMessage('')
    try { await save(choices); onDirty(false); setMessage('补充核对已保存') }
    catch (error) { setMessage(error instanceof Error ? error.message : '无法保存补充核对') }
    finally { setSaving(false) }
  }
  const oldSetItems = (id: number) => data.before.relations?.filter(row => row.set_product_id === id && row.status === 'active').map(row => row.item_product_id) ?? []
  const confirmedRelations = (id: number) => choices.relation_reviews?.[String(id)]
  const newSetOldItems = (id: number) => choices.batch_set_items?.[String(id)]
  const oldSetNewItems = (id: number) => choices.relation_batch_items?.[String(id)] ?? []
  const updateOldSet = (id: number, items: number[]) => choose({ relation_reviews: { ...choices.relation_reviews, [id]: items } })
  return <Panel><details open><summary className="cursor-pointer text-lg font-semibold">补充文件与商品身份核对</summary>
    <div className="mt-4 space-y-4">
      <ConflictFiles data={data} choices={fileChoices} replacedMains={replacedMains} version={version}
        onChoice={editable && !busy && !saving ? (id, choice) => {
          const files = (choices.files ?? []).filter(row => row.id !== id)
          choose({ files: choice ? [...files, { id, choice }] : files })
        } : undefined} />
      {!!products.length && <p className="text-sm text-slate-600">为每张主图选择新增商品或具体的替换目标。保存替换目标后，原标签与新识别值会出现在右侧核对面板。</p>}
      {preferredProduct && <p className="text-sm text-slate-600">从「{oldProducts.find(row => row.id === preferredProduct)?.display_name ?? '商品'}」的替换入口进入，请在相应主图中手动选择商品。</p>}
      <fieldset disabled={!editable || busy || saving} className="space-y-3">
        {products.map(product => {
          const assignment = assignments.find(row => row.id === product.id)
          return <label key={product.id} className="block text-sm">{product.display_name} 的商品身份
            <select className="field mt-1" value={assignment ? assignment.existing_product_id ?? 'new' : ''} onChange={event => {
              const value = event.target.value
              setPendingMembers({})
              choose({ products: [...assignments.filter(row => row.id !== product.id), ...(value ? [{ id: product.id, existing_product_id: value === 'new' ? null : Number(value) }] : [])],
                batch_set_items: {}, relation_reviews: {}, relation_batch_items: {} })
            }}>
              <option value="">请选择</option><option value="new">作为新增商品</option>
              {oldProducts.filter(row => row.status === 'active' && row.kind === product.kind && (canReplace || row.id === assignment?.existing_product_id)).map(row =>
                <option key={row.id} value={row.id} disabled={!canReplace || assignments.some(choice => choice.id !== product.id && choice.existing_product_id === row.id)}>{row.id === preferredProduct ? '入口商品 · ' : ''}替换 {row.product_code} {row.display_name}</option>)}
            </select>
          </label>
        })}
        {identityChanged && (sets.length > 0 || required.length > 0) && <p role="status" className="text-sm text-amber-900">
          商品身份已更改，请先保存补充核对，再按新身份重新确认关联关系。
        </p>}
        {sets.map(set => {
          const assignment = assignments.find(row => row.id === set.id)
          const previousId = assignment?.existing_product_id
          const previous = previousId && oldProducts.find(row => row.id === previousId)
          const recommended = new Set(set.recommended_existing_item_ids ?? [])
          const defaults = previousId ? new Set(oldSetItems(previousId)) : assignment ? recommended : new Set<number>()
          const proposed = pendingMembers[set.id] ?? newSetOldItems(set.id) ?? selectableItems.filter(row => defaults.has(row.id)).map(row => row.id)
          const confirmed = !pendingMembers[set.id] && !!newSetOldItems(set.id)
          return <fieldset key={set.id} disabled={identityChanged || !assignment} className="rounded-xl bg-slate-50 p-3">
            <h3 className="font-medium">{set.display_name} · 已入库单品关系{previous && ` · 替换 ${previous.product_code} ${previous.display_name}`}</h3>
            <p className="text-sm text-slate-600">本批次单品可在右侧关系编辑区选择。</p>
            {selectableItems.map(row =>
              <label key={row.id} className="mt-1 flex items-center gap-2 text-sm"><input type="checkbox" checked={proposed.includes(row.id)}
                onChange={event => {
                  setPendingMembers({ ...pendingMembers, [set.id]: toggle(proposed, row.id, event.target.checked) })
                  onDirty(true); setMessage('')
                }} />{row.product_code} {row.display_name}
                {previousId && defaults.has(row.id) && <span className="text-xs text-slate-600">原有关联</span>}
                {recommended.has(row.id) && <span className="text-xs text-blue-700">AI 推荐</span>}</label>)}
            <button type="button" className="ui-button ui-secondary mt-2" onClick={() => {
              const pending = { ...pendingMembers }
              delete pending[set.id]
              setPendingMembers(pending)
              choose({ batch_set_items: { ...choices.batch_set_items, [set.id]: proposed } })
            }}>{confirmed ? '已选，重新确认关系' : proposed.length ? '确认已入库单品关系' : '确认无已入库单品关系'}</button>
          </fieldset>
        })}
        {!identityChanged && required.map(id => {
          const row = oldProducts.find(row => row.id === id)
          if (!row) return null
          const proposed = confirmedRelations(id) ?? oldSetItems(id)
          const newIds = oldSetNewItems(id)
          return <div key={id} className="rounded-xl bg-amber-100/70 p-3">
            <h3 className="font-medium">复核关联 · {row.product_code} {row.display_name}</h3>
            {[...oldItems.map(item => ({ ...item, fresh: false })), ...newItems.map(item => ({ ...item, product_code: '待入库', fresh: true }))].map(item =>
              <label key={`${item.fresh ? 'batch' : 'catalog'}:${item.id}`} className="mt-1 flex items-center gap-2 text-sm">
                <input type="checkbox" checked={(item.fresh ? newIds : proposed).includes(item.id)} onChange={event => item.fresh
                  ? choose({ relation_batch_items: { ...choices.relation_batch_items, [id]: toggle(newIds, item.id, event.target.checked) } })
                  : updateOldSet(id, toggle(proposed, item.id, event.target.checked))} />{item.product_code} {item.display_name}</label>)}
            <button type="button" className="ui-button ui-secondary mt-2" onClick={() => updateOldSet(id, proposed)}>{confirmedRelations(id) ? '已复核，重新确认' : '确认关联关系'}</button>
          </div>
        })}
        {editable && replacementBlocked && <UnderConstruction>替换已暂停，请改为另存或新增商品。</UnderConstruction>}
        {!!Object.keys(pendingMembers).length && <p role="status" className="text-sm text-amber-900">请先确认修改过的已入库单品关系。</p>}
        {editable && <Button primary={false} disabled={busy || saving || replacementBlocked || !!Object.keys(pendingMembers).length} onClick={() => void apply()}>保存补充核对</Button>}
      </fieldset>
      {message && <p role="status" className="text-sm">{message}</p>}
    </div></details></Panel>
}
