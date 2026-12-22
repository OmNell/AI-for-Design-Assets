// @vitest-environment jsdom
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { AuditPage } from './AuditPage'
import { QueuePage, formatWaiting } from './QueuePage'
import { OperationPage } from './OperationPage'
import { OperationExecution } from '../components/ops/OperationExecution'
import { FeatureAvailability } from '../components/FeatureVisibility'
import { CompanyMapPage } from './CompanyMapPage'
import { HomePage, TodosPage } from './HomePage'
import { ReviewPage } from './ReviewPage'
import { useAuthStore } from '../stores/auth'
import type { AuditData } from '../api/audit'
import type { ReviewData, ReviewProduct } from '../api/review'
import type { Role } from '../api/types'

let root: Root
let host: HTMLDivElement
let query: QueryClient
let calls: { url: string; method: string; body: unknown }[]
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const product = (id: number, name: string, kind: 'set' | 'item' = 'item', extra: Partial<ReviewProduct> = {}): ReviewProduct => ({ id, batch_file_id: id + 100, kind, display_name: name, file_name: `${name}.jpg`,
  fingerprint: 'f', thumb_status: 'done', thumb_error: null, ai_status: 'done', ai_error: null, visual_ai_succeeded: true,
  tags: { category: { value: '保温杯', terms: ['保温杯'], source: 'ai', ai_value: '保温杯', flag: null } }, free_text: '', free_text_source: 'ai', ai_free_text: '', flags: [], relation_items: [], relation_confirmed: true, relation_confirm_kind: "confirmed_members", ...extra })
const reviewData = (status: string, extra: Partial<ReviewData> = {}): ReviewData => ({
  batch: { id: 1, batch_no: 'B1', project_code: 'P2026-0012', folder_name: 'P2026-0012_泸州老窖_中秋礼盒', company_name: '泸州老窖', project_name: '中秋礼盒', status, won: true, round: 1,
    owner_id: 1, owner_name: 'one', uploader_id: 1, recommended_path: null, note_to_reviewer: null, review_snapshot_hash:"fixture", editable: status === '已驳回' },
  fields: [{ key: 'category', label: '品类', hint: '这是什么东西' }], products: [product(1, '礼盒', 'set', { relation_items: [{ batch_product_id: 2, source: 'ai' }] }), product(2, '酒瓶')],
  pending: { fields_unconfirmed:0, invalid_files:0, missing_main_image:false, yellow: 0, relations_unconfirmed: 0, failed: 0, processing: 0, can_submit: true }, folders: [], history: [], ...extra })
const auditData = (extra: Partial<AuditData> = {}): AuditData => ({ version:"fixture", review: reviewData('待初审'), stage: 'first', claimed_by: { id: 1, name: 'me' }, claimed_by_me: true, can_claim: false, blocked: false, can_edit_path: false,
  path: { recommended: '01已中标项目/01酒业/07泸州老窖', final: null, effective: '01已中标项目/01酒业/07泸州老窖', company_name: '泸州老窖', company_in_tree: true },
  acks: ['缺少 04授权文件 · 上传人已知晓'], stats: { manual_edits: 6, ai_confirmed: 3, confirmed_unknown: 1, appended: 1, removed: 0 },
  relations: [{ set_id: 1, set_name: '礼盒', items: ['酒瓶'], ai_count: 1, manual_count: 0, confirmed: true }], note: '请留意位置',
  folder_counts: [{ name: '01定稿文件', count: 12 }, { name: '05 详情页', count: 3 }], history: [], pins: [],
  checklist: { path: '存放位置正确', naming: '项目命名与编号无误', one_product: '一图一品', relations: '套装与单品关系正确', tags: '标签合理', content: '无不当内容' },
  confirmed_product_ids: [1, 2], ...extra })

function serve(routes: (url: string, method: string, body: unknown) => unknown) {
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit = {}) => {
    const method = options.method ?? 'GET'
    if (url.includes('/thumbs/')) return response({ code: 'thumbnail_failed', message: '', detail: { retryable: false } }, 404)
    const body: unknown = typeof options.body === 'string' ? JSON.parse(options.body) : null
    if (method !== 'GET') calls.push({ url, method, body })
    if (url.endsWith('/submission') && method === 'GET') return response(null)
    const result = await routes(url, method, body)
    return result instanceof Response ? result : response(result)
  }))
}
const settle = async () => { await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) }) }
async function until(condition: () => boolean) {
  for (let index = 0; index < 150; index++) { await settle(); if (condition()) return }
  throw new Error('界面没有完成预期更新')
}
function mount(node: ReactNode, route: string) {
  act(() => root.render(<QueryClientProvider client={query}><MemoryRouter initialEntries={[route]}>{node}</MemoryRouter></QueryClientProvider>))
}
const audit = () => mount(<Routes><Route path="/review/:id" element={<AuditPage />} /></Routes>, '/review/1')
const button = (label: string, scope: ParentNode = document) => [...scope.querySelectorAll('button')].find(value => value.textContent === label)!
function type(element: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const prototype = element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  act(() => { Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(element, value); element.dispatchEvent(new Event('input', { bubbles: true })) })
}
const login = (roles: Role[]) => useAuthStore.getState().setUser({ id: 1, username: 'me', display_name: null, roles, enabled: true })

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value: function (this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value: function (this: HTMLDialogElement) { this.open = false } })
  localStorage.clear()
  calls = []
  query = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })
  login(['first_reviewer'])
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => { act(() => root.unmount()); query.clear(); host.remove(); vi.unstubAllGlobals(); useAuthStore.getState().clear() })

it('纯资料补充显示冻结的文件数量，按需并排预览新旧图片', async () => {
  const requests: string[] = []
  const oldFile = { id: 52, rel_path: '05 详情页/包装图.jpg', size: 12, mtime: 1, fingerprint: 'a'.repeat(64) }
  const newFile = { ...oldFile, id: 61, size: 14, fingerprint: 'b'.repeat(64) }
  serve(url => {
    if (url.includes('/preview')) {
      requests.push(url)
      return response({ code: 'nas_permission_denied', message: 'NAS 无权限' }, 403)
    }
    return auditData({ review: reviewData('待初审', { products: [] }),
      supplement: { added: 2, replaced: 1, skipped: 1, kept_both: 1, materials: [{ original: oldFile, uploaded: newFile }] } })
  })
  audit()
  await until(() => host.textContent!.includes('新增 2 · 替换 1 · 跳过 1'))
  expect(host.textContent).toContain('新增含另存 1')
  expect(host.textContent).toContain(oldFile.fingerprint)
  expect(host.textContent).toContain(newFile.fingerprint)
  expect(requests).toEqual([])
  act(() => button('并排预览新旧资料图片').click())
  await until(() => requests.length === 2)
  expect(requests.some(url => url.startsWith('/api/files/52/preview?'))).toBe(true)
  expect(requests).toContain('/api/review/1/supplement-files/61/preview?version=fixture')
  expect(host.querySelector('[aria-label="当前资料图片"]')).not.toBeNull()
  expect(host.querySelector('[aria-label="新上传资料图片"]')).not.toBeNull()
  expect(button('驳回').disabled).toBe(false)
  expect(calls).toEqual([])
})

it('审核外部覆盖时明确显示原件缺失、巡检记录和新旧完整指纹', async () => {
  serve(() => auditData({ operation: {
    kind: 'supplement', params: {},
    before: { project: { id: 1, project_code: 'P01', project_name: '杯', company_name: '企业', won: true,
      status: 'active' }, files: [], products: [] },
    external_replacements: [{ file_id: 11, finding_id: 55, rel_path: '01定稿文件/样稿.ai',
      original: 'a'.repeat(64), fingerprint: 'b'.repeat(64) }],
  } }))
  audit()
  await until(() => host.textContent!.includes('巡检记录 #55'))
  expect(host.textContent).toContain('原件已被覆盖')
  expect(host.textContent).toContain('a'.repeat(64))
  expect(host.textContent).toContain('b'.repeat(64))
})

it('审核替换主图时按冻结的商品关联并排展示原图和新图', async () => {
  let previewRequested = false
  const operation: AuditData['operation'] = {
    kind: 'supplement',
    params: { products: [{ id: 1, existing_product_id: 8 }] },
    before: {
      project: { id: 3, project_code: 'P2026-0012', project_name: '礼盒', company_name: '泸州老窖', won: true, status: 'active' },
      files: [], products: [{ id: 8, file_id: 42, product_code: 'P2026-0012-001', display_name: '旧礼盒', kind: 'set', status: 'active' }],
    },
  }
  serve(url => {
    if (url.startsWith('/api/files/42/preview?')) {
      previewRequested = true
      expect(url).toContain('allow_changed=false')
      return response({ code: 'content_changed', message: 'NAS 文件已变化' }, 409)
    }
    return auditData({ operation })
  })
  audit()
  await until(() => previewRequested && host.textContent!.includes('NAS 上的内容已经变化'))
  expect(host.querySelector('[aria-label="原主图"]')?.textContent).toContain('P2026-0012-001')
  expect(host.textContent).toContain('待审新主图 · 礼盒')
  expect(button('查看当前 NAS 图片')).toBeUndefined()
  const toggle = [...host.querySelectorAll('label')].find(label => label.textContent === '对比原主图')
  act(() => toggle!.querySelector('input')!.click())
  expect(host.querySelector('[aria-label="原主图"]')).toBeNull()
  expect(calls).toEqual([])
})

it('审核信息面板按示意展示，初审没有修改位置的控件，标签页只读', async () => {
  serve(() => auditData()); audit()
  await until(() => !!host.querySelector('[data-testid="audit-info"]'))
  const info = host.querySelector('[data-testid="audit-info"]')!.textContent!
  expect(info).toContain('01已中标项目 / 01酒业 / 07泸州老窖')
  expect(info).toContain('缺少 04授权文件 · 上传人已知晓')
  expect(info).toContain('人工修改 6 处 · 确认 AI 值 3 处 · 明确留空 1 项 · 追加 1 张')
  expect(info).toContain('礼盒 → 酒瓶（AI 推荐 1，人工补 0）')
  expect(info).toContain('“请留意位置”')
  expect(info).toContain('01定稿文件 12 个 · 05 详情页 3 个')
  expect(button('修改存放位置')).toBeUndefined()
  act(() => button('标签（只读）').click())
  expect([...host.querySelectorAll<HTMLInputElement>('[data-field] input')].every(input => input.disabled)).toBe(true)
  expect(button('确认关系')).toBeUndefined()
})

it('待归属的分部可在初审核对名称并提交六项，交终审核定归属', async () => {
  const pending = auditData({ path: { recommended: null, final: null, effective: null, company_name: '华东分部', company_in_tree: false },
    checklist: { ...auditData().checklist, path: '已核对上传名称，归属交终审核定' } })
  serve((url) => url.endsWith('/pass') ? auditData({ review: reviewData('待终审'), stage: 'final', claimed_by: null, claimed_by_me: false }) : pending); audit()
  await until(() => !!button('整批通过'))
  expect(host.textContent).toContain('已核对上传名称，归属交终审核定')
  expect(button('整批通过').disabled).toBe(true)
  const boxes = [...host.querySelectorAll<HTMLInputElement>('[data-testid="audit-info"] input[type="checkbox"]')]
  expect(boxes).toHaveLength(6)
  boxes.slice(0, 5).forEach(box => act(() => box.click()))
  expect(button('整批通过').disabled).toBe(true)
  act(() => boxes[5].click())
  act(() => button('整批通过').click())
  await until(() => host.textContent!.includes('初审已通过，批次进入「待终审」。'))
  expect(calls.find(call => call.url.endsWith('/pass'))!.body).toEqual({ checklist: { path: true, naming: true, one_product: true, relations: true, tags: true, content: true } })
})

it.each(['first', 'final'] as const)('%s 审核全选需确认，确认后仍独立提交', async stage => {
  const record = auditData({ stage, review: reviewData(stage === 'first' ? '待初审' : '待终审') })
  serve(() => record); audit()
  await until(() => !!button('一键全选清单'))
  const boxes = [...host.querySelectorAll<HTMLInputElement>('[data-testid="audit-info"] input[type="checkbox"]')]
  act(() => boxes[0].click())
  act(() => button('一键全选清单').click())
  let dialog = document.querySelector('dialog[open]')!
  expect(dialog.textContent).toContain('逐项仔细核对')
  expect(dialog.textContent).toContain('全部 6 项无误')
  expect(dialog.textContent).toContain('本批次全部 2 张主图及资料')
  expect(dialog.textContent).toContain('点击「整批通过」才会提交审核')
  expect(boxes.filter(box => box.checked)).toEqual([boxes[0]])
  act(() => button('返回核对', dialog).click())
  expect(document.querySelector('dialog[open]')).toBeNull()
  expect(boxes.filter(box => box.checked)).toEqual([boxes[0]])
  expect(button('整批通过').disabled).toBe(true)

  act(() => button('一键全选清单').click())
  dialog = document.querySelector('dialog[open]')!
  act(() => button('确认全选', dialog).click())
  expect(boxes.every(box => box.checked)).toBe(true)
  expect(calls).toEqual([])
  expect(button('整批通过').disabled).toBe(false)
  act(() => button('整批通过').click())
  await until(() => calls.length > 0)
  expect(calls).toEqual([{ url: '/api/review/1/pass', method: 'POST', body: {
    checklist: Object.fromEntries(Object.keys(record.checklist).map(key => [key, true])),
  } }])
})

it('审核快照刷新后废弃正在等待的全选确认', async () => {
  serve(() => auditData()); audit()
  await until(() => !!button('一键全选清单'))
  act(() => button('一键全选清单').click())
  expect(document.querySelector('dialog[open]')).not.toBeNull()
  act(() => query.setQueryData(['audit', 1], auditData({ version: 'changed' })))
  await until(() => !document.querySelector('dialog[open]'))
  expect(host.querySelectorAll('[data-testid="audit-info"] input[type="checkbox"]:checked')).toHaveLength(0)
  expect(button('整批通过').disabled).toBe(true)
  expect(calls).toEqual([])
})

it('逐张确认后才允许全选整批清单，撤销一张会重新锁定', async () => {
  const record = auditData({ confirmed_product_ids: [] })
  serve((url, method, body) => {
    if (method === 'PUT' && url.endsWith('/confirmation')) {
      const id = Number(url.split('/').at(-2))
      const confirmations = new Set(record.confirmed_product_ids)
      if ((body as { confirmed: boolean }).confirmed) confirmations.add(id)
      else confirmations.delete(id)
      record.confirmed_product_ids = [...confirmations]
    }
    return record
  })
  const baseFetch = fetch
  let serveImage = false
  const originalURL = URL
  vi.stubGlobal('URL', class extends originalURL {
    static createObjectURL() { return 'blob:preview' }
    static revokeObjectURL() {}
  })
  vi.stubGlobal('fetch', (url: string, options?: RequestInit) =>
    serveImage && url.endsWith('/1600') ? Promise.resolve(new Response(new Blob(['image']))) : baseFetch(url, options))
  audit()
  await until(() => host.textContent!.includes('缩略图生成失败'))
  expect(button('确认当前主图').disabled).toBe(true)
  act(() => button('确认当前主图').click())
  expect(calls).toEqual([])
  serveImage = true
  act(() => button('重新加载主图').click())
  const loadMainImage = async () => {
    await until(() => !!host.querySelector('[data-testid="viewer"] img'))
    expect(button('确认当前主图').disabled).toBe(true)
    act(() => host.querySelector('[data-testid="viewer"] img')!.dispatchEvent(new Event('load')))
  }
  await loadMainImage()
  const boxes = [...host.querySelectorAll<HTMLInputElement>('[data-testid="audit-info"] input[type="checkbox"]')]
  expect(button('一键全选清单').disabled).toBe(true)
  expect(boxes.every(box => box.disabled)).toBe(true)
  act(() => button('确认当前主图').click())
  await until(() => host.textContent!.includes('本级已确认 1/2 张主图'))
  expect(calls.map(call => call.url)).toEqual(['/api/review/1/products/1/confirmation'])
  expect(button('整批通过').disabled).toBe(true)
  expect(button('一键全选清单').disabled).toBe(true)

  const second = host.querySelector('[data-testid="product-list"] [title="酒瓶"]')!.closest('button')!
  act(() => second.click())
  await loadMainImage()
  act(() => button('确认当前主图').click())
  await until(() => !button('一键全选清单').disabled)
  act(() => button('一键全选清单').click())
  act(() => button('确认全选', document.querySelector('dialog[open]')!).click())
  expect(button('整批通过').disabled).toBe(false)
  expect(calls.map(call => call.url)).toEqual(['/api/review/1/products/1/confirmation', '/api/review/1/products/2/confirmation'])
  act(() => button('撤销本图确认').click())
  await until(() => button('整批通过').disabled && boxes.every(box => !box.checked))
  expect(calls.at(-1)).toEqual({ url: '/api/review/1/products/2/confirmation', method: 'PUT', body: { confirmed: false } })
})

it('未领取时只能领取；本轮初审人被告知不能终审', async () => {
  serve((url) => url.endsWith('/claim') ? auditData() : auditData({ claimed_by: null, claimed_by_me: false, can_claim: true })); audit()
  await until(() => !!button('领取'))
  expect(button('整批通过')).toBeUndefined()
  expect(button('驳回').disabled).toBe(true)
  expect(button('钉意见')).toBeUndefined()
  act(() => button('领取').click())
  await until(() => host.querySelector('[data-testid="claim-state"]')!.textContent === '你已领取本批次，可以审核。')
  act(() => root.unmount()); query.clear(); root = createRoot(host)
  serve(() => auditData({ review: reviewData('待终审'), stage: 'final', claimed_by: null, claimed_by_me: false, blocked: true })); audit()
  await until(() => !!host.querySelector('[data-testid="claim-state"]'))
  expect(host.querySelector('[data-testid="claim-state"]')!.textContent).toBe('你已完成本轮初审，请由另一位有终审权限的用户终审。')
  expect(button('领取')).toBeUndefined()
  expect(button('驳回').disabled).toBe(true)
})

it('驳回必须填写总体意见，并连同钉图意见一起发出', async () => {
  const pins = [{ batch_product_id: 2, product_name: '酒瓶', x: 0.2, y: 0.4, text: '瓶盖颜色不对' }]
  serve((url) => url.endsWith('/reject') ? auditData({ review: reviewData('已驳回'), stage: null, claimed_by: null, claimed_by_me: false }) : auditData({ pins })); audit()
  await until(() => !!button('驳回'))
  expect(host.querySelector<HTMLInputElement>('[aria-label="第 1 条钉图意见"]')!.value).toBe('瓶盖颜色不对')
  expect([...host.querySelectorAll('[data-testid="product-list"] li')].find(row => row.textContent!.includes('酒瓶'))!.textContent).toContain('钉 1')
  act(() => button('标签（只读）').click())
  expect(button('驳回', host.querySelector('[data-testid="review-actions"]')!).disabled).toBe(false)
  act(() => button('驳回').click())
  const dialog = document.querySelector('dialog')!
  expect(dialog.textContent).toContain('将连同 1 条钉图意见一起发出')
  expect(button('确认驳回', dialog).disabled).toBe(true)
  type(dialog.querySelector('textarea')!, '标签不合理')
  act(() => button('确认驳回', dialog).click())
  await until(() => calls.some(call => call.url.endsWith('/reject')))
  expect(calls.map(call => [call.url, call.body])).toEqual([['/api/review/1/reject', { comment: '标签不合理', pins: [{ batch_product_id: 2, x: 0.2, y: 0.4, text: '瓶盖颜色不对' }] }]])
  await until(() => host.textContent!.includes('已驳回，批次退回上传人。'))
  expect(button('驳回')).toBeUndefined()
})

it('终审可为未登记的分部选择已有归属企业，保存前禁止通过', async () => {
  login(['final_reviewer'])
  const pending = auditData({ review: reviewData('待终审'), stage: 'final', can_edit_path: true, path: { recommended: null, final: null, effective: null, company_name: '区域事业部', company_in_tree: false } })
  const tree = [{ won: true, folder: '01已中标项目', industries: [{ id: 3, name: '酒业', folder: '01酒业', companies: [{ id: 9, name: '泸州老窖', folder: '07泸州老窖', aliases: ['泸州四川分部'] }] }] }, { won: false, folder: '02未中标项目', industries: [] }]
  serve((url) => url === '/api/catalog/tree' ? tree : url.endsWith('/path') ? auditData({ version: '调整后', review: reviewData('待终审'), stage: 'final', can_edit_path: true }) : pending); audit()
  await until(() => !!host.querySelector('[data-testid="path-blocked"]'))
  expect(host.textContent).toContain('上传名称区域事业部')
  expect(host.querySelector('[data-testid="path-blocked"]')!.textContent).toContain('选择归属企业')
  host.querySelectorAll<HTMLInputElement>('[data-testid="audit-info"] section input[type="checkbox"]').forEach(box => act(() => box.click()))
  expect(button('整批通过').disabled).toBe(true)
  act(() => button('选择归属企业').click())
  await until(() => !!host.querySelector('[data-testid="path-picker"] select'))
  expect(host.querySelector('[data-testid="path-picker"] a[href="/company-map"]')?.getAttribute('target')).toBe('_blank')
  expect(button('刷新目录')).toBeTruthy()
  const selects = host.querySelectorAll<HTMLSelectElement>('[data-testid="path-picker"] select')
  expect(selects[0].value).toBe('')
  type(host.querySelector<HTMLInputElement>('input[aria-label="搜索归属企业"]')!, '泸州四川分部')
  act(() => { const companies = host.querySelectorAll<HTMLSelectElement>('[data-testid="path-picker"] select')[1]; companies.value = '9'; companies.dispatchEvent(new Event('change', { bubbles: true })) })
  act(() => button('保存位置').click())
  await until(() => calls.some(call => call.url.endsWith('/path')))
  expect(calls.find(call => call.url.endsWith('/path'))!.body).toEqual({ won: true, company_id: 9 })
  await until(() => !host.querySelector('[data-testid="path-blocked"]'))
  expect(button('整批通过').disabled).toBe(true)
  host.querySelectorAll<HTMLInputElement>('[data-testid="audit-info"] section input[type="checkbox"]').forEach(box => act(() => box.click()))
  expect(button('整批通过').disabled).toBe(false)
})

it('队列显示上传人、商品数、文件量、等待时长、轮次与领取状态', async () => {
  serve(() => [{ id: 7, batch_no: 'B7', folder_name: 'P1_企业_项目', round: 2, uploader_name: 'one', products: 12, files: 40, total_size: 3 * 1024 * 1024, waiting_since: '', waiting_seconds: 90000, claimed_by: { id: 5, name: '张三' }, claimed_by_me: false, blocked: false },
    { id: 8, batch_no: 'B8', folder_name: 'P2_企业_项目', round: 1, uploader_name: 'two', products: 1, files: 1, total_size: 10, waiting_since: '', waiting_seconds: 120, claimed_by: null, claimed_by_me: false, blocked: true }])
  mount(<QueuePage stage="final" />, '/final-review')
  await until(() => host.querySelectorAll('tbody tr').length === 2)
  const rows = [...host.querySelectorAll('tbody tr')].map(row => row.textContent!)
  expect(rows[0]).toContain('one'); expect(rows[0]).toContain('40 个 · 3.0 MB'); expect(rows[0]).toContain('1 天 1 小时'); expect(rows[0]).toContain('第 2 轮'); expect(rows[0]).toContain('张三 已领取')
  expect(rows[1]).toContain('本轮初审人不能终审')
  expect(host.querySelector('a[href="/review/7"]')).not.toBeNull()
  expect([formatWaiting(30), formatWaiting(7200)]).toEqual(['1 分钟', '2 小时'])
})

it.each(['first', 'final'] as const)('%s 队列说明本人提交的批次可以进入审核', async stage => {
  const entry = { batch_no: 'B7', round: 1, uploader_name: 'one', products: 1, files: 1, total_size: 10,
    waiting_since: '', waiting_seconds: 120, claimed_by: null, claimed_by_me: false }
  serve(() => [
    { ...entry, id: 7, kind: 'ingest', folder_name: 'P1_企业_首次入库', blocked: false },
    { ...entry, id: 8, kind: 'supplement', folder_name: 'P2_企业_资料补充', blocked: false },
  ])
  mount(<QueuePage stage={stage} />, stage === 'first' ? '/first-review' : '/final-review')
  await until(() => host.querySelectorAll('tbody tr').length === 2)
  expect(host.textContent).toContain('可以审核自己提交的批次')
  expect(host.textContent).toContain('初审与终审由不同账号完成')
  const [first, second] = host.querySelectorAll('tbody tr')
  expect(first.querySelector('a')?.textContent).toBe('进入审核')
  expect(second.querySelector('a')?.textContent).toBe('进入审核')
})

it('保存草稿时冻结改名输入，提交与预览使用同一方案', async () => {
  login(['uploader'])
  const before = { project: { id: 1, project_code: 'P1', project_name: '原名', company_name: '企业', won: true, status: 'active' },
    products: [], files: [] }
  const operation = { batch_id: 1, project_id: 1, kind: 'rename', editable: true, status: '待核对', before, params: {}, conflicts: [] }
  let finish!: () => void
  const pending = new Promise<void>(resolve => { finish = resolve })
  serve(async (url, method) => {
    if (url.endsWith('/products')) return reviewData('待初审')
    if (url.endsWith('/submission')) return { id: 2, batch_id: 1, round: 1, status: 'succeeded', requests: 1, files_checked: 0, files_total: 0, message: '', error_code: null }
    if (method === 'PUT') await pending
    if (url.endsWith('/preview')) return { ...operation, params: { project_name: '方案甲' },
      after: { project: { project_name: { before: '原名', after: '方案甲' } } } }
    return operation
  })
  mount(<Routes><Route path="/batches/:id/operation" element={<OperationPage />} />
    <Route path="/batches/:id" element={<p>已提交</p>} /></Routes>, '/batches/1/operation')
  await until(() => !!button('保存草稿并预览'))
  const name = host.querySelector<HTMLInputElement>('label input')!
  type(name, '方案甲 ')
  act(() => button('保存草稿并预览').click())
  expect(name.matches(':disabled')).toBe(true)
  await act(async () => finish())
  await until(() => !!button('提交初审'))
  type(name, '方案乙')
  expect(button('提交初审')).toBeUndefined()
  type(name, '方案甲 ')
  act(() => button('保存草稿并预览').click())
  await until(() => !!button('提交初审'))
  act(() => button('提交初审').click())
  await until(() => host.textContent!.includes('已提交'))
  expect(calls.at(-1)?.body).toMatchObject({ params: { project_name: '方案甲' } })
})

it('对照表保存期间锁定编辑，重新加载也保留尚未保存的输入', async () => {
  login(['admin'])
  let finish!: () => void
  const pending = new Promise<void>(resolve => { finish = resolve })
  let name = '酒业'
  serve(async (_url, method) => {
    if (method === 'PUT') { await pending; name = '食品' }
    return { revision: name, industries: [{ id: 1, name, seq: 1 }], companies: [] }
  })
  mount(<CompanyMapPage />, '/company-map')
  const input = () => host.querySelector<HTMLInputElement>('[aria-label="行业 1 名称"]')!
  await until(() => !!input())
  type(input(), '食品')
  name = '饮料'
  await act(async () => { await query.invalidateQueries({ queryKey: ['company-map'] }) })
  expect(input().value).toBe('食品')
  act(() => button('保存对照表').click())
  expect(input().matches(':disabled')).toBe(true)
  expect(button('新增企业').matches(':disabled')).toBe(true)
  await act(async () => finish())
  await until(() => host.textContent!.includes('对照表已保存'))
  expect(input().matches(':disabled')).toBe(false)
  expect(input().value).toBe('食品')
})

it('普通用户在新行业下直接新增企业，自动归属并按顿号拆分别名', async () => {
  login([])
  const saved = { revision: 'v2', industries: [{ id: 1, name: '酒业', seq: 1 }, { id: 2, name: '金融', seq: 2 }], companies: [{ id: 1, name: '茅台', aliases: ['贵州茅台'], industry_id: 1, industry_name: '酒业', seq: 1 }, { id: 2, name: '招商银行', aliases: ['招行', 'CMB'], industry_id: 2, industry_name: '金融', seq: 1 }] }
  serve((_url, method) => method === 'PUT' ? saved : { revision: 'v1', industries: [saved.industries[0]], companies: [saved.companies[0]] })
  mount(<CompanyMapPage />, '/company-map')
  await until(() => !!button('新增行业'))
  expect(host.textContent).toContain('只增不重排')
  act(() => button('新增行业').click())
  const industry = host.querySelector<HTMLInputElement>('[aria-label="行业 2 名称"]')!
  expect(document.activeElement).toBe(industry)
  type(industry, '金融')
  act(() => button('新增企业', industry.closest('[data-industry]')!).click())
  expect(document.activeElement?.getAttribute('aria-label')).toBe('企业 2 标准名')
  type(host.querySelector<HTMLInputElement>('[aria-label="企业 2 标准名"]')!, '招商银行')
  type(host.querySelector<HTMLInputElement>('[aria-label="企业 2 别名"]')!, '招行、CMB')
  expect(host.querySelector<HTMLSelectElement>('[aria-label="企业 2 所属行业"]')!.selectedOptions[0].text).toBe('金融')
  act(() => button('保存对照表').click())
  await until(() => host.textContent!.includes('对照表已保存'))
  expect(calls[0].body).toEqual({ revision: 'v1', deleted_company_ids: [], deleted_industry_ids: [], industries: [{ id: 1, name: '酒业' }, { name: '金融' }],
    companies: [{ id: 1, name: '茅台', aliases: ['贵州茅台'], industry_name: '酒业' }, { name: '招商银行', aliases: ['招行', 'CMB'], industry_name: '金融' }] })
  expect(calls[0].url).toBe('/api/company-map')
  expect(host.querySelectorAll('[data-company]')).toHaveLength(2)
})

const mappedIndustry = { id: 1, name: '酒业', seq: 1 }
const mappedCompany = { id: 10, name: '茅台', aliases: ['茅台文旅'], industry_id: 1, industry_name: '酒业', seq: 1 }
const initialMap = { revision: 'v1', industries: [mappedIndustry], companies: [mappedCompany] }

it('空表可同时录入行业和多家企业，折叠后校验能展开并定位冲突的别名', async () => {
  login(['uploader'])
  serve(() => ({ revision: 'empty', industries: [], companies: [] }))
  mount(<CompanyMapPage />, '/company-map')
  await until(() => !!button('新增企业'))
  act(() => button('新增企业').click())
  const input = (name: string) => host.querySelector<HTMLInputElement>(`[aria-label="${name}"]`)!
  type(input('行业 1 名称'), '出行')
  type(input('企业 1 标准名'), '平安出行')
  act(() => button('新增企业').click())
  type(input('企业 2 标准名'), '星河租车')
  type(input('企业 2 别名'), '平安出行')
  act(() => button('收起全部').click())
  expect(host.querySelector('[data-company]')).toBeNull()
  act(() => button('保存对照表').click())
  expect(host.querySelector('[role="alert"]')!.textContent).toContain('平安出行')
  expect(document.activeElement).toBe(input('企业 2 别名'))
  expect(calls).toEqual([])
  type(input('企业 2 别名'), '星河、星河')
  act(() => button('保存对照表').click())
  await until(() => host.textContent!.includes('对照表已保存'))
  expect(calls[0].body).toMatchObject({ revision: 'empty', industries: [{ name: '出行' }],
    companies: [{ name: '平安出行', industry_name: '出行' }, { name: '星河租车', industry_name: '出行', aliases: ['星河'] }] })
})

it('别名搜索保留父级，修改匹配词不丢焦点，选择新建行业可直接迁移企业', async () => {
  const data = { ...initialMap, industries: [mappedIndustry, { id: 2, name: '金融', seq: 2 }],
    companies: [mappedCompany, { ...mappedCompany, id: 11, name: '招商银行', industry_id: 2, industry_name: '金融', aliases: ['CMB'] }] }
  serve(() => data)
  mount(<CompanyMapPage />, '/company-map')
  await until(() => !!button('收起全部'))
  act(() => button('收起全部').click())
  type(host.querySelector<HTMLInputElement>('input[type="search"]')!, 'cmb')
  expect(host.querySelectorAll('[data-industry]')).toHaveLength(1)
  expect(host.querySelector('[data-industry="2"] [data-company="11"]')).toBeTruthy()
  const alias = host.querySelector<HTMLInputElement>('[aria-label="企业 2 别名"]')!
  alias.focus()
  type(alias, '招行')
  expect(document.activeElement).toBe(alias)
  const select = host.querySelector<HTMLSelectElement>('select')!
  act(() => { select.value = 'new'; select.dispatchEvent(new Event('change', { bubbles: true })) })
  const industry = host.querySelector<HTMLInputElement>('[aria-label="行业 3 名称"]')!
  expect(document.activeElement).toBe(industry)
  expect(industry.closest('[data-industry]')!.querySelector('[data-company="11"]')).toBeTruthy()
  expect(host.querySelectorAll('[data-company]')).toHaveLength(2)
  type(industry, '银行')
  act(() => button('保存对照表').click())
  await until(() => host.textContent!.includes('对照表已保存'))
  expect(calls[0].body).toMatchObject({ companies: [{ id: 10, industry_name: '酒业' },
    { id: 11, industry_name: '银行', aliases: ['招行'] }] })
})

it('临时切换工作区后可继续在草稿行业里新增，撤销后草稿清空', async () => {
  serve(() => initialMap)
  const open = () => mount(<CompanyMapPage />, '/company-map')
  const leave = () => mount(<div>首页</div>, '/')
  open()
  await until(() => !!button('新增行业'))
  act(() => button('新增行业').click())
  type(host.querySelector<HTMLInputElement>('[aria-label="行业 2 名称"]')!, '文旅')
  leave()
  open()
  expect(host.querySelector<HTMLInputElement>('[aria-label="行业 2 名称"]')!.value).toBe('文旅')
  act(() => button('新增行业').click())
  const added = host.querySelectorAll('[data-industry]')
  expect(new Set([...added].map(row => row.getAttribute('data-industry'))).size).toBe(3)
  act(() => button('撤销本次修改').click())
  leave()
  open()
  expect(host.querySelectorAll('[data-industry]')).toHaveLength(1)
  expect(button('保存对照表').disabled).toBe(true)
  expect(calls).toEqual([])
})

it('恢复只读时可以查找和展开企业，无法改动对照表', async () => {
  login([])
  serve(() => initialMap)
  mount(<FeatureAvailability.Provider value={{ 'ops.company_map_edit': 'recovery_read_only' }}>
    <CompanyMapPage /></FeatureAvailability.Provider>, '/company-map')
  await until(() => !!button('收起全部'))
  expect(host.textContent).toContain('系统恢复期间')
  act(() => button('收起全部').click())
  type(host.querySelector<HTMLInputElement>('input[type="search"]')!, '茅台文旅')
  expect(host.querySelector<HTMLInputElement>('[aria-label="企业 1 标准名"]')!.readOnly).toBe(true)
  for (const label of ['新增行业', '新增企业', '删除行业', '删除企业', '保存对照表']) expect(button(label)).toBeUndefined()
  expect(calls).toEqual([])
})

it('企业与行业逐行确认删除，可取消、撤销，保存后允许空表', async () => {
  login(['admin'])
  serve((_url, method) => method === 'PUT' ? { revision: 'v2', industries: [], companies: [] } : initialMap)
  mount(<CompanyMapPage />, '/company-map')
  await until(() => !!button('删除企业'))
  act(() => button('删除行业').click())
  expect(document.querySelector('dialog')?.textContent).toContain('「酒业」下还有企业')
  expect(document.querySelector('dialog li')?.textContent).toBe('茅台')
  expect(button('确认删除')).toBeUndefined()
  act(() => button('返回调整').click())
  act(() => button('删除企业').click())
  expect(document.querySelector('dialog h2')?.textContent).toContain('茅台')
  act(() => button('取消').click())
  expect(button('删除企业')).toBeTruthy()
  act(() => button('删除企业').click())
  act(() => button('确认删除').click())
  expect(button('删除企业')).toBeUndefined()
  expect(host.textContent).toContain('1 家企业')
  act(() => button('撤销本次修改').click())
  expect(button('删除企业')).toBeTruthy()
  act(() => button('删除企业').click())
  act(() => button('确认删除').click())
  act(() => button('删除行业').click())
  act(() => button('确认删除').click())
  expect(calls).toEqual([])
  act(() => button('保存对照表').click())
  await until(() => host.textContent!.includes('对照表已保存'))
  expect(calls[0].body).toEqual({ revision: 'v1', deleted_company_ids: [10], deleted_industry_ids: [1], companies: [], industries: [] })
  expect(button('删除行业')).toBeUndefined()
  expect(button('新增行业')).toBeTruthy()
  expect(button('新增企业')).toBeTruthy()
})

it('企业可以改归新增行业，再删除原行业，删除未保存行不会请求服务器删除', async () => {
  login(['admin'])
  const saved = { revision: 'v2', industries: [{ id: 3, name: '文旅', seq: 2 }],
    companies: [{ ...mappedCompany, industry_id: 3, industry_name: '文旅' }] }
  serve((_url, method) => method === 'PUT' ? saved : initialMap)
  mount(<CompanyMapPage />, '/company-map')
  await until(() => !!button('新增行业'))
  act(() => button('新增行业').click())
  const newIndustry = host.querySelector<HTMLInputElement>('[aria-label="行业 2 名称"]')!
  type(newIndustry, '旅游')
  const select = host.querySelector<HTMLSelectElement>('select')!
  act(() => { select.selectedIndex = 2; select.dispatchEvent(new Event('change', { bubbles: true })) })
  type(newIndustry, '文旅')
  expect(host.querySelector<HTMLSelectElement>('select')!.selectedOptions[0].text).toBe('文旅')
  act(() => button('删除行业').click())
  act(() => button('确认删除').click())
  act(() => button('新增企业').click())
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="删除企业 未命名"]')!.click())
  act(() => button('确认删除').click())
  act(() => button('保存对照表').click())
  await until(() => host.textContent!.includes('对照表已保存'))
  expect(calls[0].body).toMatchObject({ revision: 'v1', industries: [{ name: '文旅' }],
    companies: [{ id: 10, industry_name: '文旅' }], deleted_industry_ids: [1], deleted_company_ids: [] })
})

it('并发修改后保留删除草稿，只有明确放弃才载入最新版', async () => {
  login(['admin'])
  let map = initialMap
  serve((_url, method) => method === 'PUT' ? response({ code: 'company_map_changed', message: '对照表已更新，请重新载入' }, 409) : map)
  mount(<CompanyMapPage />, '/company-map')
  await until(() => !!button('删除企业'))
  act(() => button('删除企业').click())
  act(() => button('确认删除').click())
  map = { ...initialMap, revision: 'v2', companies: [{ ...mappedCompany, name: '茅台酒厂' }] }
  await act(async () => { await query.invalidateQueries({ queryKey: ['company-map'] }) })
  act(() => button('保存对照表').click())
  await until(() => !!button('放弃修改并载入最新版'))
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('当前草稿已保留')
  expect(calls[0].body).toMatchObject({ revision: 'v1', deleted_company_ids: [10] })
  expect(button('保存对照表').disabled).toBe(true)
  expect(button('删除企业')).toBeUndefined()
  act(() => button('放弃修改并载入最新版').click())
  await until(() => !!host.querySelector('[aria-label="删除企业 茅台酒厂"]'))
  expect(calls).toHaveLength(1)
})

it('首页顶部待办条显示数量并直达对应页面', async () => {
  login(['uploader', 'first_reviewer'])
  serve((url) => url === '/api/todos' ? [{ key: 'rejected', label: '已驳回', count: 1, link: '/batches/5/review', batches: [{ id: 5, label: 'P_企业_项目' }] }, { key: 'first_review', label: '待初审', count: 3, link: '/first-review', batches: [] }] :
    url === '/api/batches/summary' || url === '/api/projects/recent' ? [] : url === '/api/projects/revision' ? { revision: '1' } : { version: '0.1.0', mode: 'dev', database_available: true })
  mount(<HomePage />, '/')
  await until(() => !!host.querySelector('[data-testid="todos"]'))
  const links = [...host.querySelectorAll<HTMLAnchorElement>('[data-testid="todos"] a')]
  expect(links.map(link => [link.getAttribute('href'), link.textContent])).toEqual([['/batches/5/review', '已驳回1'], ['/first-review', '待初审3']])
})

it('首页逐条或全部确认当前提醒，失败可重试，新到异常在首页与待办页保持未读', async () => {
  login(['uploader', 'admin'])
  const link = '/admin/maintenance?tab=errors'
  const notice = (token: string) => ({ token, label: `备份失败 ${token}`, link })
  let events = ['A', 'B', 'C'].map(notice)
  let fail = true
  const action = { key: 'first_review', label: '待初审', count: 1, link: '/first-review', batches: [] }
  serve((url, method, body) => {
    if (url === '/api/todos') return [action, { key: 'maintenance_failures', label: '巡检或备份任务异常', count: events.length, link, events, batches: [] }]
    if (method === 'POST' && url === '/api/todos/maintenance_failures/acknowledge') {
      const { tokens } = body as { tokens: string[] }
      if (fail) { fail = false; return response({ message: '暂时无法确认' }, 503) }
      if (tokens.length > 1) events.push(notice('D'))
      events = events.filter(event => !tokens.includes(event.token))
      return new Response(null, { status: 204 })
    }
    if (url === '/api/projects/revision') return { revision: '1' }
    return []
  })
  mount(<Routes><Route path="/" element={<HomePage />} /><Route path="/todos" element={<TodosPage />} /></Routes>, '/')
  await until(() => !!host.querySelector('[aria-label="确认已阅：备份失败 A"]'))
  const panel = host.querySelector('[data-testid="todos"]')!
  const readA = () => panel.querySelector<HTMLButtonElement>('[aria-label="确认已阅：备份失败 A"]')!
  act(() => panel.querySelector('summary')!.click())
  act(() => readA().click())
  await until(() => panel.textContent!.includes('暂时无法确认'))
  expect(readA()).not.toBeNull()
  act(() => readA().click())
  await until(() => !readA())
  expect(host.querySelector('[data-testid="attention"]')?.textContent).not.toContain('备份失败 A')
  act(() => button('全部标为已阅（2）', panel).click())
  await until(() => panel.textContent!.includes('备份失败 D'))
  expect(calls.at(-1)?.body).toEqual({ tokens: ['B', 'C'] })
  expect(host.querySelector('[data-testid="attention"]')?.textContent).toContain('备份失败 D')
  const all = host.querySelector<HTMLAnchorElement>('a[href="/todos"]')!
  act(() => all.click())
  await until(() => host.querySelector('h1')?.textContent === '我的待办')
  expect(host.textContent).toContain('备份失败 D')
  expect(host.textContent).not.toContain('备份失败 C')
  expect(host.querySelector('[data-testid="todos"] a[href="/first-review"]')).not.toBeNull()
})

it('停留在首页时自动更新批次和提醒，仅目录版本变化才重读最近项目', async () => {
  login(['uploader'])
  vi.useFakeTimers()
  let lifecycle = false
  let recentReads = 0
  let summaryReads = 0
  const batch = { id: 7, batch_no: 'B7', folder_name: '项目上传记录', kind: 'ingest', status: '已入库',
    queued: false, display_status: '已入库', updated_at: '2026-12-04T12:00:00Z' }
  try {
    serve(url => {
      if (url === '/api/batches/summary') { summaryReads++; return [{ ...batch, asset_status: lifecycle ? '项目已物理删除' : null }] }
      if (url === '/api/projects/revision') return { revision: lifecycle ? '2' : '1' }
      if (url === '/api/projects/recent') { recentReads++; return lifecycle ? [] : [{ id: 7, project_name: '最近归档的项目', project_code: 'P001', company_name: '茅台' }] }
      if (url === '/api/todos') return lifecycle ? [{ key: 'check', label: '待核对', link: '/batches/8/review', batches: [], count: 1 }] : []
      return { version: '1', database_available: true }
    })
    const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }
    mount(<HomePage />, '/')
    await advance(30); await advance(30)
    expect(host.textContent).toContain('最近归档的项目')
    await advance(5000)
    expect(summaryReads).toBeGreaterThan(1)
    expect(recentReads).toBe(1)
    lifecycle = true
    await advance(5000); await advance(30); await advance(30)
    expect(recentReads).toBe(2)
    expect(host.textContent).not.toContain('最近归档的项目')
    expect(host.querySelector('tbody')?.textContent).toContain('资产现状项目已物理删除')
    expect(host.querySelector('tbody')?.textContent).toContain('已入库')
    expect(host.querySelector('[data-testid="todos"]')?.textContent).toContain('待核对')
  } finally { vi.useRealTimers() }
})

it('核对页的驳回横幅显示总体意见，被钉的图有标记并可撤回、查看历次意见', async () => {
  login(['uploader'])
  const history = [{ round: 2, stage: 'final', reviewer_name: '李四', decision: 'reject', comment: '位置不对，请核实', decided_at: null, pins: [{ batch_product_id: 2, product_name: '酒瓶', x: 0.5, y: 0.5, text: '这里有划痕' }] },
    { round: 2, stage: 'first', reviewer_name: '张三', decision: 'pass', comment: null, decided_at: null, pins: [] }]
  const data = reviewData('已驳回', { history })
  data.batch.round = 2
  serve((url) => url.endsWith('/cancel') ? { status: '已终止' } : data)
  mount(<Routes><Route path="/batches/:id/review" element={<ReviewPage />} /><Route path="/" element={<p>首页</p>} /></Routes>, '/batches/1/review')
  await until(() => !!host.querySelector('[data-testid="reject-banner"]'))
  const banner = host.querySelector('[data-testid="reject-banner"]')!
  expect(banner.textContent).toContain('本批次已被驳回（第 2 轮） · 终审 李四')
  expect(banner.textContent).toContain('总体意见：位置不对，请核实')
  expect(banner.textContent).toContain('查看历次意见（2）')
  expect(banner.textContent).toContain('酒瓶：这里有划痕')
  expect([...host.querySelectorAll('[data-testid="product-list"] li')].find(row => row.textContent!.includes('酒瓶'))!.textContent).toContain('钉 1')
  act(() => button('终止批次', banner).click())
  const dialog = document.querySelector('dialog')!
  expect(button('确认终止', dialog).disabled).toBe(true)
  type(dialog.querySelector('textarea')!, '不再入库')
  act(() => button('确认终止', dialog).click())
  await until(() => host.textContent === '首页')
  expect(calls.find(call => call.url.endsWith('/cancel'))!.url).toBe('/api/batches/1/cancel')
})

it('等待正式向量时显示入库异常，终审继续后显示已入库', async () => {
  login(['final_reviewer'])
  serve((url) => {
    const base = { step: 8, step_name: '生成向量并发布', products: 3, files: 4, vectors_ready: 2 }
    if (url.endsWith('/ingest')) return { ...base, status: '入库异常', error: '1 个商品的正式向量未生成', can_resume: true }
    if (url.endsWith('/resume-ingest')) return { ...base, status: '已入库', step: 9, step_name: '入库完成', vectors_ready: 3, error: null, can_resume: false }
    return auditData({ review: reviewData('入库异常'), stage: null, claimed_by_me: false })
  })
  audit()
  await until(() => !!button('继续入库'))
  expect(host.textContent).toContain('正式向量 2 / 3')
  expect(host.textContent).toContain('1 个商品的正式向量未生成')
  act(() => button('继续入库').click())
  await until(() => host.textContent!.includes('正式向量 3 / 3'))
  expect(host.textContent).toContain('已入库')
  expect(button('继续入库')).toBeUndefined()
})

const immediateProject = { id: 1, project_code: 'P123', company_name: '企业', project_name: '样品', status: 'active', won: true }
const immediatePurge = {
  project_code: 'P123', confirm_label: 'P123', eligible: true, earliest_allowed: null,
  files: [{ file_id: 32, path: '资料/样品.jpg', size: 120, fingerprint: 'f'.repeat(64) }],
  products: [], relations: [], history: [],
}
const immediateDraft = { kind: 'void' as const, before: { project: immediateProject, files: [], products: [] },
  params: { project: true, reason: '样品撤销', immediate_delete: true }, purge: immediatePurge }

it('作废默认保留文件，选择立即删除后需预览清单并输入编号才能送审', async () => {
  login(['final_reviewer'])
  const original = { batch_id: 1, project_id: 1, kind: 'void', status: '待核对', editable: true,
    before: immediateDraft.before, params: {}, conflicts: [] }
  serve((url, method) => {
    if (url.endsWith('/products')) return reviewData('待初审')
    if (url.endsWith('/submission')) return { id: 2, batch_id: 1, round: 1, status: 'succeeded', requests: 1, files_checked: 0, files_total: 0, message: '', error_code: null }
    if (url.endsWith('/preview') || method === 'PUT') return { ...original, ...immediateDraft }
    return original
  })
  mount(<Routes><Route path="/batches/:id/operation" element={<OperationPage />} />
    <Route path="/batches/:id" element={<p>已提交</p>} /></Routes>, '/batches/1/operation')
  await until(() => !!button('保存草稿并预览'))
  const modes = host.querySelectorAll<HTMLInputElement>('input[name="void-mode"]')
  expect(modes[0].checked).toBe(true)
  act(() => modes[1].click())
  act(() => host.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click())
  type(host.querySelector('textarea')!, '样品撤销')
  act(() => button('保存草稿并预览').click())
  await until(() => !!button('提交初审'))
  expect(calls.find(call => call.method === 'PUT')?.body).toMatchObject({ params: immediateDraft.params })
  expect(host.textContent).toContain('资料/样品.jpg')
  expect(button('提交初审').disabled).toBe(true)
  type(host.querySelector<HTMLInputElement>('input[autocomplete="off"]')!, 'P123')
  act(() => button('提交初审').click())
  await until(() => host.textContent!.includes('已提交'))
  expect(calls.at(-1)?.body).toMatchObject({ params: { ...immediateDraft.params, confirm: 'P123' } })
})

it('终审通过立即删除时，审核清单全选后仍须输入冻结清单的确认编号', async () => {
  login(['final_reviewer'])
  const final = auditData({ stage: 'final', review: reviewData('待终审', { products: [] }), operation: immediateDraft })
  serve(() => final)
  audit()
  await until(() => !!button('终审通过并执行物理删除'))
  expect(host.textContent).toContain('变更前后对比 · 作废并立即物理删除')
  expect(host.textContent).toContain('资料/样品.jpg')
  for (const check of host.querySelectorAll<HTMLInputElement>('[data-testid="audit-info"] input[type="checkbox"]')) {
    act(() => check.click())
  }
  expect(button('终审通过并执行物理删除').disabled).toBe(true)
  const number = host.querySelector<HTMLInputElement>('[data-testid="audit-info"] input[autocomplete="off"]')!
  type(number, '错误')
  expect(button('终审通过并执行物理删除').disabled).toBe(true)
  type(number, 'P123')
  act(() => button('终审通过并执行物理删除').click())
  await until(() => calls.some(item => item.url.endsWith('/pass')))
  expect(calls.at(-1)?.body).toMatchObject({ confirm: 'P123' })
})

it('立即删除中断时显示原清单，终审人重新核对编号后可继续执行', async () => {
  login(['final_reviewer'])
  const state = { status: '入库异常', step: 2, step_name: '删除文件', error: '连接中断', can_resume: true,
    immediate_delete: true, confirmation_code: 'P123', purge_files: immediatePurge.files }
  serve((_url, method) => method === 'POST' ? { ...state, status: '入库中', can_resume: false, error: null } : state)
  mount(<OperationExecution batchId={1} kind="void" projectId={1} />, '/batches/1')
  await until(() => !!button('确认执行物理删除'))
  expect(button('从检查点继续执行')).toBeUndefined()
  expect(button('确认执行物理删除').disabled).toBe(true)
  expect(host.textContent).toContain('资料/样品.jpg')
  type(host.querySelector<HTMLInputElement>('input')!, 'P123')
  act(() => button('确认执行物理删除').click())
  await until(() => calls.some(call => call.url === '/api/operations/1/execute'))
  expect(calls.at(-1)?.body).toEqual({ confirm_code: 'P123' })
})

it('并排审核补充套装时只加载已确认的已入库单品，确认空关系只针对本批次', async () => {
  const previews: string[] = []
  const operation: AuditData['operation'] = {
    kind: 'supplement', params: { batch_set_items: { '1': [8] } },
    before: {
      project: { id: 3, project_code: 'P01', project_name: '礼盒', company_name: '企业', won: true, status: 'active' },
      files: [], products: [
        { id: 8, file_id: 42, product_code: 'P01-001', display_name: '旧茶杯', kind: 'item', status: 'active' },
        { id: 9, file_id: 43, product_code: 'P01-002', display_name: '旧茶壶', kind: 'item', status: 'active' },
      ],
    },
  }
  serve(url => {
    if (url.includes('/preview?')) {
      previews.push(url)
      return response({ code: 'content_changed', message: 'NAS 文件已变化' }, 409)
    }
    return auditData({ operation, review: reviewData('待初审', { products: [
      product(1, '新礼盒', 'set', { relation_confirm_kind: 'confirmed_empty', recommended_existing_item_ids: [8, 9] }),
    ] }) })
  })
  audit()
  await until(() => host.textContent!.includes('并排显示包含的单品'))
  const compare = [...host.querySelectorAll('label')].find(label => label.textContent === '并排显示包含的单品')!.querySelector('input')!
  if (!compare.checked) act(() => compare.click())
  await until(() => previews.length > 0)
  expect(previews[0]).toContain('/api/files/42/preview?')
  expect(previews[0]).toContain('allow_changed=false')
  expect(previews.some(url => url.includes('/files/43/'))).toBe(false)
  expect(host.textContent).toContain('P01-001 · 旧茶杯')
  act(() => button('标签（只读）').click())
  expect(host.textContent).toContain('已确认无本批次关联单品')
})

it('审核预览新旧 Office 文件沿用冻结版本，旧件有变更时禁止跳过确认', async () => {
  const requests: string[] = []
  const original = { id: 52, rel_path: '05 详情页/稿件.docx', size: 20, mtime: 1, fingerprint: 'a'.repeat(64) }
  const uploaded = { ...original, id: 61, fingerprint: 'b'.repeat(64) }
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: vi.fn(() => 'blob:review'), revokeObjectURL: vi.fn() }))
  serve(url => {
    if (url.includes('/preview')) {
      requests.push(url)
      return url.startsWith('/api/files/') ? response({ code: 'content_changed', message: '旧件已变更' }, 409)
        : new Response('%PDF-1.7', { headers: { 'Content-Type': 'application/pdf' } })
    }
    return auditData({ review: reviewData('待初审', { products: [] }),
      supplement: { added: 0, replaced: 1, skipped: 0, kept_both: 0, materials: [{ original, uploaded }] } })
  })
  audit()
  await until(() => !!button('并排预览新旧文档'))
  expect(requests).toEqual([])
  act(() => button('并排预览新旧文档').click())
  await until(() => !!host.querySelector('[aria-label="新上传文档"] iframe'))
  expect(host.querySelector('[aria-label="当前文档"]')?.textContent).toContain('NAS 上的内容已经变化')
  expect(requests).toContain('/api/review/1/supplement-files/61/preview?version=fixture')
  expect(button('查看当前 NAS 文件')).toBeUndefined()
  act(() => button('收起新旧文档').click())
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:review')
})
