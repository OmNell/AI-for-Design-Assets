// @vitest-environment jsdom
import { act, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { OperationData, OperationInput, OperationManifest, OperationProduct } from '../../api/operations'
import type { ReviewProduct } from '../../api/review'
import { ScopeForm } from '../../pages/OperationPage'
import { SupplementReviewPanel } from './SupplementWorkspace'

const product = (id: number, kind: 'item' | 'set'): OperationProduct => ({
  id, file_id: id + 10, kind, status: 'active', product_code: 'P-00' + id, display_name: '商品' + id,
})
const before: OperationManifest = {
  project: { id: 1, project_code: 'P', project_name: '示例项目', company_name: '示例企业', won: true, status: 'active' },
  files: [], products: [product(1, 'item'), product(2, 'item'), product(3, 'set'), product(4, 'set')],
  relations: [{ set_product_id: 3, item_product_id: 1, status: 'active' }, { set_product_id: 4, item_product_id: 2, status: 'active' }],
}
const data: OperationData = {
  kind: 'supplement', batch_id: 12, project_id: 1, editable: true, status: '待核对', conflicts: [], before, params: {},
}
const set: ReviewProduct = {
  id: 9, batch_file_id: 90, kind: 'set', display_name: '新礼盒', file_name: '新礼盒.jpg',
  fingerprint: 'a', thumb_status: 'done', thumb_error: null, ai_status: 'done', ai_error: null,
  visual_ai_succeeded: true, tags: {}, free_text: '', free_text_source: 'ai', ai_free_text: '',
  flags: [], relation_items: [], relation_confirmed: false, relation_confirm_kind: 'pending',
  recommended_existing_item_ids: [1],
}
let root: Root
let host: HTMLDivElement
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(() => {
  act(() => root.unmount())
  host.remove()
  vi.unstubAllGlobals()
})
const boxes = () => [...host.querySelectorAll<HTMLInputElement>('input[type=checkbox]')]
const button = (label: string) => [...host.querySelectorAll('button')].find(b => b.textContent === label)!

function mount(params: OperationInput) {
  const writes: OperationInput[] = []
  function Form() {
    const [saved, change] = useState(params)
    return <SupplementReviewPanel data={{ ...data, params: saved }} products={[set]} editable busy={false}
      preferredProduct={null} version={null} onDirty={() => {}} save={async input => { writes.push(input); change(input) }} />
  }
  act(() => root.render(<Form />))
  return writes
}

it('切换替换对象清除旧套装的确认，优先显示新目标原有关联，再单独保存复核结果', async () => {
  const writes = mount({ products: [{ id: 9, existing_product_id: 3 }], batch_set_items: { 9: [1] } })
  const select = host.querySelector('select')!
  act(() => { select.value = '4'; select.dispatchEvent(new Event('change', { bubbles: true })) })
  expect(boxes().map(box => box.checked)).toEqual([false, true])
  expect(host.textContent).toContain('AI 推荐')
  expect(host.textContent).toContain('原有关联')
  expect(host.textContent).toContain('先保存补充核对')
  await act(async () => button('保存补充核对').click())
  expect(writes[0].batch_set_items).toEqual({})
  expect(writes[0].products).toEqual([{ id: 9, existing_product_id: 4 }])
  act(() => button('确认已入库单品关系').click())
  await act(async () => button('保存补充核对').click())
  expect(writes[1].batch_set_items).toEqual({ 9: [2] })
})

it('新套装仅预选推荐值，调整后须明确确认，确认空关系后不恢复默认值', async () => {
  const writes = mount({ products: [{ id: 9, existing_product_id: null }] })
  expect(boxes().map(box => box.checked)).toEqual([true, false])
  await act(async () => button('保存补充核对').click())
  expect(writes[0].batch_set_items).toBeUndefined()
  act(() => boxes()[0].click())
  expect(button('保存补充核对').disabled).toBe(true)
  act(() => button('确认无已入库单品关系').click())
  await act(async () => button('保存补充核对').click())
  expect(writes[1].batch_set_items).toEqual({ 9: [] })
  expect(boxes().map(box => box.checked)).toEqual([false, false])
})

it('兼容旧草稿省略新增商品的替换目标，允许改选其他单品，推荐标记保留在原项', async () => {
  const writes = mount({ products: [{ id: 9 }] })
  expect(boxes()[0].parentElement?.textContent).toContain('AI 推荐')
  expect(boxes()[1].parentElement?.textContent).not.toContain('AI 推荐')
  act(() => boxes()[0].click())
  act(() => boxes()[1].click())
  act(() => button('确认已入库单品关系').click())
  await act(async () => button('保存补充核对').click())
  expect(writes[0].batch_set_items).toEqual({ 9: [2] })
  expect(boxes().map(box => box.checked)).toEqual([false, true])
  expect(boxes()[0].parentElement?.textContent).toContain('AI 推荐')
})

it('普通作废不能同时选中套装及其关联单品，其他商品仍可选', () => {
  function Form() {
    const [plan, change] = useState<OperationInput>({})
    return <ScopeForm data={{ ...data, kind: 'void' }} plan={plan} change={change} />
  }
  act(() => root.render(<Form />))
  act(() => boxes()[2].click())
  expect(boxes().map(box => box.disabled)).toEqual([true, false, false, false])
  act(() => boxes()[2].click())
  act(() => boxes()[0].click())
  expect(boxes().map(box => box.disabled)).toEqual([false, false, true, false])
})
