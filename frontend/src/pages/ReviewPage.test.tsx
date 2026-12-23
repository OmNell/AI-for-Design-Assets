// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ReviewPage, applyPatch, mergePatch } from './ReviewPage'
import { FeatureAvailability } from '../components/FeatureVisibility'
import type { OperationData, OperationInput } from '../api/operations'
import { useAuthStore } from '../stores/auth'
import type { SubmissionReceipt } from '../api/submission'
import type { Pending, ProductPatch, ReviewData, ReviewProduct } from '../api/review'

let root: Root
let host: HTMLDivElement
let query: QueryClient
let calls: { url: string; method: string; body: unknown }[]
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const tag = (value: string, extra: Partial<ReviewProduct['tags'][string]> = {}) => ({ value, terms: value ? value.split('、') : [], source: 'ai', ai_value: value, flag: null, ...extra })
const product = (id: number, name: string, kind: 'set' | 'item' = 'item', extra: Partial<ReviewProduct> = {}): ReviewProduct => ({ id, batch_file_id: id + 100, kind, display_name: name, file_name: `${name}.jpg`,
  fingerprint: 'f', thumb_status: 'done', thumb_error: null, ai_status: 'done', ai_error: null, visual_ai_succeeded: true,
  tags: { category: tag('保温杯'), material: tag('陶瓷') }, free_text: 'AI 描述', free_text_source: 'ai', ai_free_text: 'AI 描述', flags: [], relation_items: [], relation_confirmed: false, relation_confirm_kind: "pending", ...extra })
const clean: Pending = { fields_unconfirmed: 0, missing_main_image: false, invalid_files: 0, yellow: 0, relations_unconfirmed: 0, failed: 0, processing: 0, can_submit: true }
const review = (products: ReviewProduct[], pending: Partial<Pending> = {}, batch: Partial<ReviewData['batch']> = {}): ReviewData => ({
  batch: { id: 1, batch_no: 'B20261116-000001', project_code: 'P2026-0012', folder_name: 'P2026-0012_泸州老窖_中秋礼盒', company_name: '泸州老窖', project_name: '中秋礼盒', status: '待核对', won: true, round: 1,
    owner_id: 1, owner_name: 'one', uploader_id: 1, recommended_path: null, note_to_reviewer: null, editable: true, review_snapshot_hash: null, ...batch },
  fields: [{ key: 'category', label: '品类', hint: '这是什么东西' }, { key: 'material', label: '材质', hint: '主要材料' }],
  products, pending: { ...clean, ...pending },
  folders: ['01定稿文件', '02设计方案', '03拍摄照片及视频', '04授权文件', '05 详情页'].map((name, index) => ({ name, files: index ? [] : [{ name: '终稿.ai', size: 2048 }] })) })

/** 模拟服务端：保存 PATCH 的标签，其他写接口原样回传当前数据。 */
function serve(state: ReviewData) {
  let receipt: SubmissionReceipt | null = null
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit = {}) => {
    const method = options.method ?? 'GET'
    if (url.includes('/thumbs/')) return response({ code: 'thumbnail_failed', message: '', detail: { retryable: false } }, 404)
    if (url.startsWith('/api/tag-values')) { calls.push({ url, method, body: null }); return response([{ term: '胡桃木', count: 3 }, { term: '陶瓷', count: 2 }]) }
    const body: unknown = typeof options.body === 'string' ? JSON.parse(options.body) : null
    if (method !== 'GET') calls.push({ url, method, body })
    const matched = /\/products\/(\d+)/.exec(url)
    const target = matched ? state.products.find(value => value.id === Number(matched[1])) : undefined
    if (method === 'PATCH' && target) {
      const patch = body as ProductPatch
      Object.assign(target, applyPatch(target, { ...patch, tags: Object.fromEntries(Object.entries(patch.tags ?? {}).map(([key, value]) => [key, value.trim()])) }))
      if (patch.bulk_confirmation?.status === 'confirmed_value') {
        const confirmations = Object.fromEntries(patch.bulk_confirmation.fields.map(key => [key, 'confirmed_value' as const]))
        Object.assign(target, applyPatch(target, { confirmations }))
      }
      if (patch.bulk_confirmation?.status === 'pending') {
        for (const key of patch.bulk_confirmation.fields) target.tags[key] = { ...target.tags[key], confirmation_status: 'pending' }
      }
      return response({ product: target, pending: state.pending })
    }
    if (method === 'PUT' && target) {
      target.relation_items = (body as { item_ids: number[] }).item_ids.map(id => ({ batch_product_id: id, source: 'manual' }))
      target.relation_confirmed = true
      state.pending = clean
      return response({ product: target, pending: state.pending })
    }
    if (url.endsWith('/submission')) {
      if (method === 'POST') {
        state.batch = { ...state.batch, status: '待初审', editable: false }
        receipt = { id: 7, batch_id: 1, round: 1, status: 'succeeded', requests: 1, files_checked: 2, files_total: 2, message: '', error_code: null }
      }
      return response(receipt)
    }
    return response(state)
  }))
}
const settle = async (ms = 10) => { await act(async () => { await new Promise(resolve => setTimeout(resolve, ms)) }) }
async function until(condition: () => boolean) {
  for (let index = 0; index < 200; index++) { await settle(); if (condition()) return }
  throw new Error('界面没有完成预期更新')
}
function mount(paused?: Record<string, string>) {
  act(() => root.render(<QueryClientProvider client={query}><MemoryRouter initialEntries={['/batches/1/review']}>
    <FeatureAvailability.Provider value={paused}>
      <Routes><Route path="/batches/:id/review" element={<ReviewPage />} /></Routes>
    </FeatureAvailability.Provider></MemoryRouter></QueryClientProvider>))
}
function remount() {
  act(() => root.unmount()); query.clear()
  root = createRoot(host); mount()
}
const button = (label: string, scope: ParentNode = document) => [...scope.querySelectorAll('button')].find(value => value.textContent === label)!
const field = (key: string) => host.querySelector<HTMLElement>(`[data-field="${key}"]`)!
const input = (key: string) => field(key).querySelector<HTMLInputElement>('input:not([type="checkbox"])')!
function type(element: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const prototype = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  act(() => { Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(element, value); element.dispatchEvent(new Event('input', { bubbles: true })) })
}
const ready = () => until(() => !!host.querySelector('[data-testid="pending"]'))

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value: function (this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value: function (this: HTMLDialogElement) { this.open = false } })
  localStorage.clear()
  sessionStorage.clear()
  calls = []
  query = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })
  useAuthStore.getState().setUser({ id: 1, username: 'one', display_name: null, roles: ['uploader'], enabled: true })
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => { act(() => root.unmount()); query.clear(); host.remove(); vi.unstubAllGlobals(); useAuthStore.getState().clear() })

it.each(['待核对', '已驳回'])('%s时核对页共用一组进度查询，生成超过 32 秒后列表和大图仍自动出现', async status => {
  const items = [1, 2].map(id => product(id, '追加主图' + id, 'item', { thumb_status: 'pending' }))
  const state = review(items, { can_submit: false }, { status })
  let ready = false
  let polls = 0
  const images: string[] = []
  vi.stubGlobal('URL', class extends URL { static createObjectURL = () => 'blob:image'; static revokeObjectURL = vi.fn() })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/submission')) return response(null)
    if (url.endsWith('/thumbnail-status')) {
      polls++
      return response({ files: items.map(item => ({ id: item.batch_file_id, thumb_status: ready ? 'done' : 'running' })) })
    }
    if (url.includes('/thumbs/')) { images.push(url); return new Response('image') }
    return response(state)
  }))
  vi.useFakeTimers()
  try {
    mount()
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    await act(async () => { await vi.advanceTimersByTimeAsync(35_000) })
    expect(polls).toBe(4)
    expect(images).toHaveLength(0)
    ready = true
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(host.querySelectorAll('img[alt$="缩略图"]')).toHaveLength(2)
    expect(host.querySelector('img[alt="追加主图1 大图"]')).not.toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(images).toHaveLength(3)
    expect(polls).toBe(5)
  } finally { vi.useRealTimers() }
})

it('核对页缩略图查询连续失败后可手动恢复，无需刷新核对内容', async () => {
  const item = product(1, '主图', 'item', { thumb_status: 'pending' })
  const state = review([item])
  let polls = 0
  let loads = 0
  vi.stubGlobal('URL', class extends URL { static createObjectURL = () => 'blob:image'; static revokeObjectURL = vi.fn() })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/submission')) return response(null)
    if (url.endsWith('/thumbnail-status')) {
      if (++polls <= 3) throw new Error('断网')
      return response({ files: [{ id: item.batch_file_id, thumb_status: 'done' }] })
    }
    if (url.includes('/thumbs/')) return new Response('image')
    if (url.endsWith('/products')) loads++
    return response(state)
  }))
  vi.useFakeTimers()
  try {
    mount()
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(polls).toBe(3)
    act(() => button('重新加载预览').click())
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(host.querySelector('img[alt="主图 大图"]')).not.toBeNull()
    expect(loads).toBe(1)
  } finally { vi.useRealTimers() }
})

it.each(['待核对', '已驳回'])('替换暂停后可在%s页面改为另存并提交', async status => {
  const state = review([], {}, { kind: 'supplement', status })
  const operation: OperationData = {
    batch_id: 1, project_id: 1, kind: 'supplement', status, editable: true,
    before: { project: { id: 1, project_code: 'P1', project_name: '项目', company_name: '企业', won: true, status: 'active' },
      files: [], products: [] },
    params: { files: [{ id: 7, choice: 'replace' }] },
    conflicts: [{ id: 7, rel_path: '01定稿文件/终稿.ai', conflict: 'conflict', choice: 'replace' }],
  }
  serve(state)
  const fetchReview = fetch
  vi.stubGlobal('fetch', vi.fn((url: string, options?: RequestInit) => {
    if (!url.endsWith('/operation')) return fetchReview(url, options)
    if (options?.method === 'PUT') operation.params = JSON.parse(options.body as string).params as OperationInput
    return Promise.resolve(response(operation))
  }))
  mount({ 'postop.replace': 'postop.replace' })
  await until(() => !!host.querySelector('select'))
  const choice = host.querySelector('select')!
  expect(choice.value).toBe('replace')
  expect(choice.selectedOptions[0].disabled).toBe(true)
  expect(button('提交审核').disabled).toBe(true)
  act(() => { choice.value = 'keep_both'; choice.dispatchEvent(new Event('change', { bubbles: true })) })
  act(() => button('保存补充核对').click())
  await until(() => !button('提交审核').disabled)
  expect(operation.params.files).toEqual([{ id: 7, choice: 'keep_both' }])
  act(() => button('提交审核').click())
  await until(() => calls.some(call => call.url.endsWith('/submission')))
})

it('顶部显示项目、待终审核定的归属和剩余核对项', async () => {
  serve(review([product(1, '礼盒', 'set'), product(2, '酒瓶'), product(3, '月饼盒', 'item', { ai_status: 'failed', ai_error: '假模型调用失败', tags: {} })],
    { yellow: 5, relations_unconfirmed: 1, failed: 1, can_submit: false }))
  mount(); await ready()
  expect(host.textContent).toContain('P2026-0012 泸州老窖 中秋礼盒')
  expect(host.textContent).toContain('归属待终审核定')
  expect(host.querySelector('[data-testid="pending"]')!.textContent).toBe('待处理：黄色 5 项 · 套装关系未确认 1 个 · 打标失败 1 张')
  const submit = button('提交审核')
  expect(submit.disabled).toBe(true)
  expect(submit.title).toBe('提交前还需处理：黄色 5 项、套装关系未确认 1 个、打标失败 1 张')
  expect(host.querySelector('[data-testid="reject-banner"]')).toBeNull()
  const list = host.querySelector('[data-testid="product-list"]')!
  expect(list.textContent).toContain('套装（1）')
  expect(list.textContent).toContain('单品（2）')
  expect(list.querySelector('[title="月饼盒"]')!.closest('li')!.textContent).toContain('打标失败')
  expect(list.querySelector('[title="礼盒"]')!.closest('li')!.textContent).toContain('未确认')
  expect(list.querySelector('[title="酒瓶"]')!.closest('li')!.textContent).toContain('未确认')
  expect(host.querySelector('[data-testid="folders"]')!.textContent).toContain('终稿.ai2.0 KB')
  expect(host.querySelector('[data-testid="folders"]')!.textContent).toContain('05 详情页（0）')
})

it('修改字段后防抖自动保存，悬停可见 AI 原值，刷新后修改仍在', async () => {
  const state = review([product(2, '酒瓶')])
  serve(state); mount(); await ready()
  expect(field('material').querySelector('[data-source]')!.textContent).toBe('AI')
  type(input('material'), '竹、 胡桃木 ')
  expect(host.querySelector('[data-testid="save-status"]')!.textContent).toBe('有未保存的修改…')
  expect(calls.filter(call => call.method === 'PATCH')).toHaveLength(0)
  await until(() => host.querySelector('[data-testid="save-status"]')!.textContent === '所有修改已保存' && calls.some(call => call.method === 'PATCH'))
  expect(calls.filter(call => call.method === 'PATCH')).toEqual([{ url: '/api/batches/1/products/2', method: 'PATCH', body: { tags: { material: '竹、 胡桃木 ' } } }])
  const badge = field('material').querySelector<HTMLElement>('[data-source]')!
  expect(badge.textContent).toBe('已改')
  expect(badge.title).toBe('AI 原值：陶瓷 → 人工值：竹、 胡桃木')
  expect([...field('material').querySelectorAll('li')].map(item => item.firstChild!.textContent)).toEqual(['竹', '胡桃木'])
  remount(); await ready()
  expect(input('material').value).toBe('竹、 胡桃木')
  expect(field('material').querySelector<HTMLElement>('[data-source]')!.title).toContain('AI 原值：陶瓷')
})

it('小标签可删除，自由描述可修改，输入时提示库里用过的说法', async () => {
  serve(review([product(2, '酒瓶', 'item', { tags: { category: tag('保温杯'), material: tag('陶瓷、竹') } })]))
  mount(); await ready()
  act(() => field('material').querySelector<HTMLButtonElement>('[aria-label="删除 陶瓷"]')!.click())
  expect(input('material').value).toBe('竹')
  type(host.querySelector('textarea[maxlength="5000"]') as HTMLTextAreaElement, '人工描述')
  await until(() => calls.some(call => call.method === 'PATCH'))
  expect(calls.find(call => call.method === 'PATCH')!.body).toEqual({ tags: { material: '竹' }, free_text: '人工描述', confirmations: {}, resolve_flags: [] })
  act(() => { input('material').focus() })
  type(input('material'), '竹、胡')
  await until(() => !!host.querySelector('[role="listbox"]'))
  expect(calls.some(call => call.url === `/api/tag-values?field=material&q=${encodeURIComponent('胡')}&batch_id=1`)).toBe(true)
  const option = [...host.querySelectorAll('[role="option"]')].find(value => value.textContent!.includes('胡桃木'))!
  expect(option.textContent).toContain('3 次')
  act(() => { option.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true })) })
  expect(input('material').value).toBe('竹、胡桃木')
})

it('显式确认无法判断并刷新，空值仍能与未确认区别', async () => {
  serve(review([product(2, '酒瓶', 'item', { tags: { category: tag('', { ai_value: '无法判断', flag: 'uncertain' }), material: tag('陶瓷') } })], { fields_unconfirmed: 2, yellow: 1, can_submit: false }))
  mount(); await ready()
  expect(field('category').dataset.flag).toBe('uncertain')
  expect(field('category').textContent).toContain('未确认')
  act(() => button('确认无法判断（留空）', field('category')).click())
  await until(() => calls.some(call => call.method === 'PATCH'))
  expect(calls.find(call => call.method === 'PATCH')!.body).toEqual({ confirmations: { category: 'confirmed_unknown' } })
  remount(); await ready()
  expect(input('category').value).toBe('')
  expect(field('category').textContent).toContain('已确认无法判断')
  expect(field('material').textContent).toContain('未确认')
})

it('全选可取消单项，批量通过只保存具体值，待确认保留内容', async () => {
  const state = review([product(2, '酒瓶', 'item', {
    tags: { category: tag('酒瓶'), material: tag('陶瓷'), color: tag('银'), festival: tag('', { flag: 'uncertain' }) },
  }), product(3, '水杯')], { fields_unconfirmed: 4, can_submit: false })
  state.fields.push({ key: 'color', label: '主色', hint: '' }, { key: 'festival', label: '节日', hint: '' })
  serve(state); mount(); await ready()
  const toolbar = host.querySelector('[aria-label="当前主图标签批量核对"]')!
  expect(button('批量通过', toolbar).disabled).toBe(true)
  expect(button('确认具体值', field('category')).classList.contains('ui-primary')).toBe(true)
  act(() => button('全选', toolbar).click())
  expect(toolbar.textContent).toContain('已勾选 4/4')
  expect(toolbar.textContent).toContain('需单独确认')
  act(() => field('color').querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  act(() => button('批量通过', toolbar).click())
  await until(() => field('category').textContent!.includes('已确认具体值'))
  expect(calls.filter(call => call.method === 'PATCH')).toEqual([{
    url: '/api/batches/1/products/2', method: 'PATCH',
    body: { bulk_confirmation: { fields: ['category', 'material'], status: 'confirmed_value' } },
  }])
  expect(field('color').textContent).toContain('未确认')
  expect(field('festival').textContent).toContain('未确认')
  act(() => button('批量设为待确认', toolbar).click())
  await until(() => field('category').textContent!.includes('未确认'))
  expect(calls.at(-1)?.body).toEqual({ bulk_confirmation: { fields: ['category', 'material'], status: 'pending' } })
  expect(input('category').value).toBe('酒瓶')
  expect(input('material').value).toBe('陶瓷')
  act(() => host.querySelector('[data-testid="product-list"] [title="水杯"]')!.closest('button')!.click())
  expect(host.querySelector('[aria-label="当前主图标签批量核对"]')?.textContent).toContain('已勾选 0/4')
})

it('批量修改暂停时隐藏标签批量入口，单项确认仍可用', async () => {
  serve(review([product(2, '酒瓶')]))
  mount({ 'review.bulk_edit': 'review.bulk_edit' }); await ready()
  expect(host.querySelector('[aria-label="当前主图标签批量核对"]')).toBeNull()
  expect(button('确认具体值', field('category')).disabled).toBe(false)
})

it('未确认筛选能找出没有识别提示的空白字段，批量操作只作用于可见字段', async () => {
  const state = review([product(2, '酒瓶', 'item', { tags: {
    category: tag('酒瓶', { confirmation_status: 'confirmed_value' }),
    material: tag('', { confirmation_status: 'confirmed_unknown' }),
    festival: tag(''),
    size: tag('', { flag: 'uncertain' }),
  } })])
  state.fields.push({ key: 'festival', label: '节日场景', hint: '' }, { key: 'size', label: '尺寸', hint: '' })
  serve(state); mount(); await ready()
  expect(host.textContent).toContain('标签未确认 2 项')
  expect(host.textContent).toContain('节日场景、尺寸')
  expect(field('festival').dataset.flag).toBe('')
  expect(field('festival').classList.contains('ring-amber-400')).toBe(true)
  expect([...field('festival').querySelectorAll('span')].some(span => span.textContent?.trim() === '未确认')).toBe(true)
  expect(field('material').classList.contains('ring-amber-400')).toBe(false)

  const bulk = host.querySelector('[aria-label="当前主图标签批量核对"]')!
  act(() => button('全选', bulk).click())
  act(() => button('只看未确认').click())
  expect(host.querySelector('[data-field="category"]')).toBeNull()
  expect(host.querySelector('[data-field="material"]')).toBeNull()
  expect(bulk.textContent).toContain('已勾选 2/2')
  expect(button('批量设为待确认', bulk).disabled).toBe(true)
  act(() => button('确认无法判断（留空）', field('festival')).click())
  await until(() => !host.querySelector('[data-field="festival"]'))
  expect(host.textContent).toContain('标签未确认 1 项')
  act(() => button('显示全部标签').click())
  expect(field('festival').textContent).toContain('已确认无法判断')
})

it('筛选时保留尚未保存成功的字段，重试成功后才移出', async () => {
  serve(review([product(2, '酒瓶', 'item', { tags: {
    category: tag('', { confirmation_status: 'confirmed_unknown' }), material: tag('陶瓷'),
  } })]))
  const baseFetch = fetch
  let fail = true
  vi.stubGlobal('fetch', (url: string, options?: RequestInit) => {
    if (options?.method === 'PATCH' && fail) return Promise.resolve(response({ code: 'failed', message: '暂时无法保存' }, 503))
    return baseFetch(url, options)
  })
  mount(); await ready()
  act(() => button('只看未确认').click())
  act(() => button('确认具体值', field('material')).click())
  await until(() => host.querySelector('[data-testid="save-status"]')!.textContent!.includes('保存失败'))
  expect(field('material').textContent).toContain('待保存')
  expect(host.textContent).toContain('标签未确认 1 项')
  expect(host.querySelector('[data-testid="product-list"]')?.textContent).toContain('未确认')
  fail = false
  act(() => button('重试', host.querySelector('[data-testid="save-status"]')!).click())
  await until(() => !host.querySelector('[data-field="material"]'))
  expect(host.textContent).toContain('标签已全部确认')
})

it('左侧主图状态跟随标签批量通过和设回待确认', async () => {
  serve(review([product(2, '水杯'), product(3, '礼盒', 'set', {
    tags: {
      category: tag('套装', { confirmation_status: 'confirmed_value' }),
      material: tag('', { confirmation_status: 'confirmed_unknown' }),
    },
  })]))
  mount(); await ready()
  const list = host.querySelector('[data-testid="product-list"]')!
  const cup = list.querySelector('[title="水杯"]')!.closest('li')!
  const set = list.querySelector('[title="礼盒"]')!.closest('li')!
  expect(cup.textContent).toContain('未确认')
  expect(set.querySelector('[title="套装关系未确认"]')?.textContent).toBe('未确认')
  act(() => list.querySelector('[title="水杯"]')!.closest('button')!.click())
  const toolbar = host.querySelector('[aria-label="当前主图标签批量核对"]')!
  act(() => button('全选', toolbar).click())
  act(() => button('批量通过', toolbar).click())
  await until(() => cup.textContent!.includes('已确认'))
  act(() => button('批量设为待确认', toolbar).click())
  await until(() => cup.textContent!.includes('未确认'))
  expect(set.textContent).toContain('未确认')
})

it('套装图勾选包含的单品并确认关系，可切换并排视图', async () => {
  const state = review([product(1, '礼盒', 'set', { relation_items: [{ batch_product_id: 2, source: 'ai' }] }), product(2, '酒瓶'), product(3, '月饼盒')], { relations_unconfirmed: 1, can_submit: false })
  serve(state); mount(); await ready()
  const relations = host.querySelector('[data-testid="relations"]')!
  const boxes = [...relations.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')]
  expect(boxes.map(box => box.checked)).toEqual([true, false])
  expect(relations.textContent).toContain('AI 推荐的已勾选，请核对后确认')
  act(() => boxes[1].click())
  act(() => [...host.querySelectorAll('label')].find(label => label.textContent === '并排显示包含的单品')!.querySelector('input')!.click())
  expect([...host.querySelectorAll('[data-testid="side-items"] button')].map(item => item.lastChild!.textContent)).toEqual(['酒瓶', '月饼盒'])
  act(() => button('确认关系', relations).click())
  await until(() => calls.some(call => call.method === 'PUT'))
  expect(calls.find(call => call.method === 'PUT')).toEqual({ url: '/api/batches/1/products/1/relations', method: 'PUT', body: { item_ids: [2, 3], confirm_kind: 'confirmed_members' } })
  await until(() => host.querySelector('[data-testid="relations"]')!.textContent!.includes('关系已确认'))
  expect(button('提交审核').disabled).toBe(false)
})

it('多选三个单品后批量把材质改为同一个值', async () => {
  serve(review([product(1, '礼盒', 'set', { relation_confirmed: true }), product(2, '酒瓶'), product(3, '月饼盒'), product(4, '酒杯')]))
  mount(); await ready()
  expect(button('批量修改').disabled).toBe(true)
  act(() => button('全选单品').click())
  expect(host.textContent).toContain('已选 3 张')
  act(() => button('批量修改').click())
  const dialog = document.querySelector('dialog')!
  expect(dialog.textContent).toContain('批量修改 · 已选 3 张')
  const row = [...dialog.querySelectorAll('label')].find(label => label.textContent === '材质')!
  act(() => row.querySelector('input')!.click())
  type(dialog.querySelector<HTMLInputElement>('[aria-label="批量设置材质"]')!, '304 不锈钢')
  act(() => button('应用到 3 张图', dialog).click())
  await until(() => calls.some(call => call.url.endsWith('/bulk')))
  expect(calls.find(call => call.url.endsWith('/bulk'))!.body).toEqual({ product_ids: [2, 3, 4], tags: { material: '304 不锈钢' } })
  await until(() => !document.querySelector('dialog'))
})

it('失败的图可单张重试；移除主图需要确认', async () => {
  serve(review([product(2, '酒瓶', 'item', { ai_status: 'failed', ai_error: '假模型调用失败', tags: {} }), product(3, '月饼盒')], { failed: 1, can_submit: false }))
  mount(); await ready()
  expect(host.querySelector('[data-testid="tag-form"]')!.textContent).toContain('打标失败：假模型调用失败')
  expect(host.querySelector('[data-testid="tag-form"]')!.textContent).toContain('当前主图缺少可提交的视觉识别结果，请重新打标')
  act(() => button('重新打标').click())
  await until(() => calls.some(call => call.url.endsWith('/products/2/retry-ai')))
  act(() => button('移除这张图').click())
  const dialog = document.querySelector('dialog')!
  expect(dialog.textContent).toContain('它会同时从所有套装的「包含的单品」里去掉')
  expect(calls.some(call => call.method === 'DELETE')).toBe(false)
  act(() => button('确认移除', dialog).click())
  await until(() => calls.some(call => call.method === 'DELETE'))
  expect(calls.find(call => call.method === 'DELETE')!.url).toBe('/api/batches/1/products/2')
})

it('待处理清零后可填写备注并提交审核，提交后变为只读', async () => {
  serve(review([product(2, '酒瓶')]))
  mount(); await ready()
  expect(host.querySelector('[data-testid="pending"]')!.textContent).toBe('待处理项已清零，可以提交审核。')
  type(host.querySelector<HTMLTextAreaElement>('[aria-label="给审核的备注"]')!, '位置有异议')
  act(() => button('提交审核').click())
  await until(() => calls.some(call => call.url.endsWith('/submission')))
  expect(calls.find(call => call.url.endsWith('/submission'))!.body).toEqual({ note: '位置有异议' })
  await until(() => host.textContent!.includes('批次状态为「待初审」，当前为只读。'))
  expect(button('提交审核')).toBeUndefined()
  expect(input('material').disabled).toBe(true)
})

it('被驳回的批次预留顶部横幅；非责任人只读', async () => {
  serve(review([product(1, '礼盒', 'set'), product(2, '酒瓶')], {}, { status: '已驳回', round: 2, editable: false }))
  mount(); await ready()
  expect(host.querySelector('[data-testid="reject-banner"]')!.textContent).toContain('本批次已被驳回（第 2 轮）')
  expect(host.textContent).toContain('只有当前批次责任人可以修改，当前为只读。')
  expect([...host.querySelectorAll<HTMLInputElement>('[data-testid="tag-form"] input')].every(element => element.disabled)).toBe(true)
  expect(button('批量修改')).toBeUndefined()
  expect(button('确认关系')).toBeUndefined()
  expect(button('移除这张图')).toBeUndefined()
})

it('60 张主图保留可滚动列表和可选商品', async () => {
  const many = Array.from({ length: 60 }, (_, index) => product(index + 1, `单品${index + 1}`))
  serve(review(many)); mount(); await ready()
  const rows = () => [...host.querySelectorAll('[data-testid="product-list"] li')]
  expect(rows()).toHaveLength(60)
  expect(rows().every(row => row.querySelector('button'))).toBe(true)
  expect(host.querySelector('[data-testid="product-list"]')?.classList.contains('overflow-y-auto')).toBe(true)
})

it('离开页面时断网的标签可在同轮次恢复，服务端确认后清除草稿', async () => {
  const state = review([product(2, '杯子')])
  serve(state)
  const base = fetch
  let offline = true
  vi.stubGlobal('fetch', (url: string, options?: RequestInit) => offline && options?.method === 'PATCH'
    ? Promise.reject(new Error('断网')) : base(url, options))
  mount(); await ready()
  type(input('material'), '离页前的材质')
  remount()
  await until(() => !!button('恢复并保存草稿'))
  expect(state.products[0].tags.material.value).toBe('陶瓷')
  offline = false
  act(() => button('恢复并保存草稿').click())
  await until(() => state.products[0].tags.material.value === '离页前的材质')
  remount(); await ready()
  expect(input('material').value).toBe('离页前的材质')
  expect(Object.keys(localStorage).filter(key => key.startsWith('review-draft:'))).toEqual([])
})

it.each([true, false])('恢复草稿逐个选择冲突字段并保留无冲突修改，本机优先 %s', async local => {
  const state = review([product(2, '杯子')])
  serve(state)
  const base = fetch
  let offline = true
  vi.stubGlobal('fetch', (url: string, options?: RequestInit) => offline && options?.method === 'PATCH'
    ? Promise.reject(new Error('断网')) : base(url, options))
  mount(); await ready()
  type(input('category'), '本机品类')
  type(input('material'), '本机材质')
  state.products[0].tags.material = tag('远程材质')
  remount()
  await until(() => !!button('恢复并保存草稿'))
  expect(button('恢复并保存草稿').disabled).toBe(true)
  expect(host.textContent).toContain('使用本机值：本机材质')
  expect(host.textContent).toContain('保留服务器值：远程材质')
  offline = false
  const options = host.querySelectorAll<HTMLInputElement>('input[type="radio"]')
  expect(options).toHaveLength(2)
  act(() => options[local ? 1 : 0].click())
  act(() => button('恢复并保存草稿').click())
  await ready()
  expect(state.products[0].tags.material.value).toBe(local ? '本机材质' : '远程材质')
  expect(state.products[0].tags.category.value).toBe('本机品类')
  expect(Object.keys(localStorage).filter(key => key.startsWith('review-draft:'))).toEqual([])
})

it('旧版草稿缺少原始版本时，必须选择要保留的冲突值', async () => {
  const state = review([product(2, '杯子')])
  serve(state)
  const key = 'review-draft:1:1:1:2:f'
  localStorage.setItem(key, JSON.stringify({ key, productId: 2, revision: '旧版', patch: { tags: { material: '木材' } } }))
  mount()
  await until(() => !!button('恢复并保存草稿'))
  expect(button('恢复并保存草稿').disabled).toBe(true)
  act(() => host.querySelector<HTMLInputElement>('input[type="radio"]')!.click())
  act(() => button('恢复并保存草稿').click())
  await ready()
  expect(input('material').value).toBe('陶瓷')
  expect(calls.filter(call => call.method === 'PATCH')).toEqual([])
  expect(localStorage.getItem(key)).toBeNull()
})

it('草稿合并保留最新文字，界面预览把人工修改标成已改', () => {
  expect(mergePatch({ tags: { a: '1', b: '2' }, free_text: '旧' }, { tags: { a: '3' }, confirmations: { c: 'confirmed_unknown' } })).toEqual({ tags: { a: '3', b: '2' }, free_text: '旧', confirmations: { c: 'confirmed_unknown' }, resolve_flags: [] })
  const preview = applyPatch(product(1, '杯子', 'item', { tags: { category: tag('无法判断', { flag: 'uncertain' }), material: tag('陶瓷') }, flags: ['multi_object'] }),
    { tags: { category: '保温杯', material: '陶瓷' }, free_text: '新描述', resolve_flags: ['multi_object'] })
  expect(preview.tags.category).toEqual({ confirmation_status: 'pending', value: '保温杯', terms: ['保温杯'], source: 'manual', ai_value: '无法判断', flag: null })
  expect(preview.tags.material.source).toBe('ai')
  expect(preview.free_text_source).toBe('manual')
  expect(preview.flags).toEqual([])
})

it('收到回执前禁用重复提交，响应丢失或刷新后读回同一送审单，中断后可重新发起', async () => {
  const state = review([product(1, '酒瓶')])
  serve(state)
  const fallback = fetch
  const base: SubmissionReceipt = { id: 31, batch_id: 1, round: 1, status: 'running', requests: 1,
    files_total: 9, files_checked: 3, message: '正在读取文件', error_code: null }
  let receipt: SubmissionReceipt | null = null
  let dropResponse!: () => void
  const keys: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (!url.endsWith('/submission')) return fallback(url, options)
    if (options?.method === 'POST') {
      keys.push(new Headers(options.headers).get('Idempotency-Key')!)
      if (keys.length === 1) {
        receipt = { ...base }
        await new Promise<void>(resolve => { dropResponse = resolve })
        throw new TypeError('network disconnected')
      }
      state.batch = { ...state.batch, status: '待初审', editable: false }
      receipt = { ...base, id: 32, status: 'succeeded', files_checked: 9 }
    }
    return response(receipt)
  }))
  mount()
  await until(() => !!button('提交审核') && !button('提交审核').disabled)
  act(() => { button('提交审核').click(); button('提交审核').click() })
  await until(() => !!button('正在发送…'))
  expect(button('正在发送…').disabled).toBe(true)
  expect(keys).toHaveLength(1)
  await act(async () => dropResponse())
  await until(() => !!button('送审处理中'))
  expect(host.textContent).toContain('送审单 #31')
  expect(host.textContent).toContain('已核验 3 / 9 个文件')
  remount()
  await until(() => !!button('送审处理中'))
  expect(button('送审处理中').disabled).toBe(true)
  receipt = { ...base, status: 'interrupted', message: '服务重启，请重新提交' }
  await until(() => !!button('重新提交审核') && !button('重新提交审核').disabled)
  expect(host.textContent).toContain('服务重启，请重新提交')
  act(() => button('重新提交审核').click())
  await until(() => host.textContent!.includes('送审单 #32') && host.textContent!.includes('当前为只读'))
  expect(keys).toHaveLength(2)
  expect(keys[1]).not.toBe(keys[0])
})

it('切换账号后按新账号读取送审进度与责任人权限', async () => {
  const state = review([product(1, '酒瓶')])
  serve(state)
  const fallback = fetch
  const receipt = { id: 49, batch_id: 1, round: 1, status: 'queued', requests: 2, files_total: 9, files_checked: 0, message: '', error_code: null }
  const viewers: number[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (!url.endsWith('/submission')) return fallback(url, options)
    viewers.push(useAuthStore.getState().user!.id)
    return response(receipt)
  }))
  mount(); await until(() => !!button('送审处理中'))
  state.batch = { ...state.batch, editable: false }
  act(() => useAuthStore.getState().setUser({ id: 2, username: 'reviewer', display_name: null, roles: ['first_reviewer'], enabled: true }))
  await until(() => host.textContent!.includes('只有当前批次责任人可以修改') && host.textContent!.includes('送审单 #49'))
  expect(viewers).toContain(2)
  expect(button('送审处理中')).toBeUndefined()
  expect(host.textContent).toContain('已收到 2 次请求')
})

it('连接中断且尚无回执时，刷新重试相同备注沿用原请求号', async () => {
  const state = review([product(1, '酒瓶')])
  serve(state)
  const fallback = fetch
  const keys: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith('/submission') && options?.method === 'POST') {
      keys.push(new Headers(options.headers).get('Idempotency-Key')!)
      if (keys.length === 1) throw new TypeError('unreachable')
    }
    return fallback(url, options)
  }))
  mount()
  await until(() => !!button('提交审核') && !button('提交审核').disabled)
  type(host.querySelector<HTMLTextAreaElement>('[aria-label="给审核的备注"]')!, '请核对归属')
  act(() => button('提交审核').click())
  await until(() => !!button('重新查询送审状态'))
  remount()
  await until(() => !!button('提交审核') && !button('提交审核').disabled)
  act(() => button('提交审核').click())
  await until(() => host.textContent!.includes('已送交初审'))
  expect(keys).toHaveLength(2)
  expect(keys[1]).toBe(keys[0])
  expect(keys[0]).toMatch(/^[a-f0-9]{32}$/)
})
