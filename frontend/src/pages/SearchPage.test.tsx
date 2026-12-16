// @vitest-environment jsdom
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { VectorIndexPanel } from '../components/VectorIndexPanel'
import { FeatureAvailability } from '../components/FeatureVisibility'
import { ProjectDetails } from '../components/catalog/AssetDetails'
import { SearchPage } from './SearchPage'
import type { SearchInput, SearchPageInput } from '../api/search'

let root: Root
let host: HTMLDivElement
let cache: QueryClient
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  act(() => root.unmount())
  cache.clear()
  host.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function mount(component: ReactNode) {
  act(() => root.render(<MemoryRouter><QueryClientProvider client={cache}>{component}</QueryClientProvider></MemoryRouter>))
}
function set(element: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
  const prototype = element instanceof HTMLInputElement ? HTMLInputElement.prototype :
    element instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLSelectElement.prototype
  act(() => {
    Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(element, value)
    element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
  })
}
async function until(predicate: () => boolean) {
  for (let i = 0; i < 80; i++) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    if (predicate()) return
  }
  throw new Error('界面未显示预期结果')
}
const base = { search_id: 8, mode: 'semantic', projects: [], products: [], conditions: { fields: {}, keywords: [], exclude: [] },
  warnings: [], degraded: false, exact: false, permission_filtered: false, field_labels: { material: '材质' },
  index_generation: 12 }

const project = { id: 8, project_code: 'P001', project_name: '礼盒项目', company_name: '酒企', industry_name: '酒业',
  won: true, status: 'active', ingested_at: null, link_url: null, products: 1, files: 2 }
const remixButton = (element: Element | null) => [...element?.querySelectorAll('button') ?? []]
  .find(button => button.textContent?.includes('基于此图二创'))
const projectRemix = () => [...host.querySelectorAll('a')].find(link => link.textContent?.includes('二创'))

it('发送筛选条件、显示降级并在删除解释条件后重新检索', async () => {
  const bodies: { intent_id: string }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response(JSON.stringify([{ industries: [{ id: 2, name: '酒业', companies: [] }] }]))
    bodies.push(JSON.parse(String(options.body)))
    return new Response(JSON.stringify(bodies.length === 1 ? { ...base,
      conditions: { fields: { material: ['陶瓷', '瓷器'] }, keywords: [], exclude: [] },
      degraded: true, warnings: ['正式向量模型暂不可用，已使用关键词检索'], permission_filtered: true } : base))
  }))
  mount(<SearchPage />)
  await until(() => host.textContent!.includes('酒业'))
  set(host.querySelector('select[aria-label=行业]')!, '2')
  set(host.querySelector('select[aria-label=项目分类]')!, 'true')
  act(() => host.querySelectorAll<HTMLButtonElement>('[aria-label="检索模式"] button')[1].click())
  set(host.querySelector('textarea')!, '瓷器')
  act(() => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
  await until(() => host.textContent!.includes('已使用关键词检索'))
  expect(host.textContent).toContain('因 NAS 权限')
  expect(host.textContent).toContain('AI 搜索部分能力不可用')
  expect(host.textContent).toContain('没有找到匹配商品')
  expect(bodies[0]).toEqual({ intent_id: expect.stringMatching(/^[0-9a-f]{32}$/), mode: 'semantic', query: '瓷器', won: true, industry: '2', company: '', remove: [] })
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="移除 材质 · 陶瓷、瓷器"]')!.click())
  await until(() => bodies.length === 2 && !host.textContent!.includes('已使用关键词检索'))
  expect(bodies[1].intent_id).not.toBe(bodies[0].intent_id)
  expect(bodies[1]).toEqual({ intent_id: expect.stringMatching(/^[0-9a-f]{32}$/), mode: 'semantic', query: '瓷器', won: true, industry: '2', company: '', remove: ['material'] })
})

it('自然语言搜索区分必选与排序参考，零结果时只按用户选择放宽主色', async () => {
  const requests: { query: string; remove: string[]; intent_id: string }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    const body = JSON.parse(String(options.body))
    requests.push(body)
    const relaxed = body.remove.includes('color')
    return new Response(JSON.stringify({ ...base, field_labels: { category: '品类', color: '主色', style: '风格' },
      conditions: {
        fields: { category: ['毛巾'], style: ['简约'], ...(relaxed ? {} : { color: ['蓝色'] }) },
        required_fields: relaxed ? ['category'] : ['color', 'category'], keywords: [], exclude: [],
      } }))
  }))
  mount(<SearchPage />)
  act(() => host.querySelectorAll<HTMLButtonElement>('[aria-label="检索模式"] button')[1].click())
  set(host.querySelector('textarea')!, '找蓝色毛巾，最好是简约风')
  act(() => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
  await until(() => host.textContent!.includes('没有找到符合必选条件'))
  expect(host.textContent).toContain('必选 · 品类 · 毛巾')
  expect(host.textContent).toContain('必选 · 主色 · 蓝色')
  expect(host.textContent).toContain('排序参考 · 风格 · 简约')
  expect(requests).toHaveLength(1)
  const relax = [...host.querySelectorAll('button')].find(button => button.textContent === '不限颜色，重新查找毛巾')
  expect(relax).toBeDefined()
  act(() => relax!.click())
  await until(() => requests.length === 2 && host.textContent!.includes('必选 · 品类 · 毛巾'))
  expect(requests[1]).toMatchObject({ query: requests[0].query, remove: ['color'] })
  expect(requests[1].intent_id).not.toBe(requests[0].intent_id)
  expect(host.textContent).not.toContain('必选 · 主色')
  expect(host.textContent).not.toContain('不限颜色，重新查找')
})

it('书签恢复和失败重试复用检索编号，主动重搜产生新编号', async () => {
  const intents: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    intents.push(JSON.parse(String(options.body)).intent_id)
    if (intents.length === 1) return new Response('{"message":"测试检索失败"}', { status: 503 })
    return new Response(JSON.stringify({ ...base, mode: 'quick' }))
  }))
  const renderEntry = (key: string) => act(() => root.render(<MemoryRouter initialEntries={['/search?q=陶瓷']}>
    <QueryClientProvider client={cache}><SearchPage key={key} /></QueryClientProvider>
  </MemoryRouter>))
  renderEntry('opened')
  await until(() => host.textContent!.includes('测试检索失败'))
  const retry = [...host.querySelectorAll('button')].find(button => button.textContent?.includes('重试'))
  expect(retry).toBeDefined()
  act(() => retry!.click())
  await until(() => intents.length === 2)
  renderEntry('restored')
  await until(() => intents.length === 3)
  act(() => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
  await until(() => intents.length === 4)
  expect(intents[0]).toMatch(/^[0-9a-f]{32}$/)
  expect(intents.slice(0, 3)).toEqual(Array(3).fill(intents[0]))
  expect(intents[3]).not.toBe(intents[0])
})

it('两种结果视图保留完整的长标签和商品链接，搜索错误有提示', async () => {
  const material = '哑光陶瓷、抛光玻璃、' + 'PANTONE_2026_'.repeat(20)
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    if (url.startsWith('/api/remix/sessions?')) return new Response('{"message":"模拟中断"}', { status: 503 })
    if (fetcher.mock.calls.filter(([path]) => path === '/api/search').length === 2)
      return new Response(JSON.stringify({ message: '搜索暂不可用' }), { status: 503 })
    return new Response(JSON.stringify({ ...base, mode: 'quick', index_generation: null, projects: [project], products: [{ id: 41, file_id: 73, project_id: 8, project_code: 'P001', project_name: '礼盒',
      company_name: '酒企', won: true, product_code: 'P001-001', name: '青瓷盏', kind: 'item', tags: { material },
      related: ['茶具套装'], matches: ['material'], reason: '陶瓷材质匹配', url: 'http://nas.example/l/item' }] }))
  })
  vi.stubGlobal('fetch', fetcher)
  mount(<FeatureAvailability.Provider value={{}}><SearchPage /></FeatureAvailability.Provider>)
  set(host.querySelector('input[type=search]')!, '青瓷')
  const submit = () => act(() => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
  submit()
  await until(() => host.textContent!.includes('青瓷盏'))
  expect(projectRemix()?.getAttribute('href')).toBe('/projects/8?remix=1')
  expect(host.querySelector('a[href="/products/41"]')).not.toBeNull()
  const toggle = () => host.querySelector<HTMLButtonElement>('article button[aria-expanded]')!
  const details = () => document.getElementById(toggle().getAttribute('aria-controls')!)!
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
  expect(details().hidden).toBe(true)
  expect(remixButton(host.querySelector('article'))).toBeUndefined()
  act(() => toggle().click())
  expect(details().hidden).toBe(false)
  expect(details().textContent).toContain('所属套装 · 茶具套装')
  expect(host.querySelector('a[href="/l/item"]')).not.toBeNull()
  const tag = () => host.querySelector('article .tag-list li .ui-badge')
  expect(tag()?.textContent).toBe(`材质 · ${material}`)
  const launches = () => fetcher.mock.calls.map(([path]) => path).filter(path => path.startsWith('/api/remix/'))
  act(() => remixButton(host.querySelector('article'))!.click())
  await until(() => !!host.textContent?.includes('模拟中断'))
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="列表视图"]')!.click())
  expect(toggle().getAttribute('aria-expanded')).toBe('true')
  expect(tag()?.textContent).toBe(`材质 · ${material}`)
  act(() => remixButton(host.querySelector('article'))!.click())
  await until(() => launches().length === 2)
  expect(launches()).toEqual(Array(2).fill('/api/remix/sessions?product_id=41&file_id=73'))
  act(() => toggle().click())
  expect(details().hidden).toBe(true)
  expect(fetcher.mock.calls.filter(([path]) => path === '/api/search')).toHaveLength(1)
  submit()
  await until(() => host.textContent!.includes('搜索暂不可用'))
})

it('设置页候选覆盖不足时禁用切换，覆盖完整后可以提交', async () => {
  let operations = 0
  const row = { generation: 3, status: 'candidate', name: '升级模型', revision: '2026', version: 'sha', dimension: 64,
    pending: 1, ready: 1, total: 2, verified: false, failures: 0, running: false }
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.endsWith('/retry')) {
      operations++
      return new Response(JSON.stringify({ backend: 'numpy', indexes: [{ ...row, verified: true, ready: 2, pending: 0 }] }))
    }
    if (url.endsWith('/switch')) {
      operations++
      return new Response(JSON.stringify({ backend: 'numpy', indexes: [{ ...row, status: 'formal', verified: true, ready: 2, pending: 0 }] }))
    }
    return new Response(JSON.stringify({ backend: 'numpy', indexes: [row] }))
  }))
  mount(<VectorIndexPanel />)
  const button = (label: string) => [...host.querySelectorAll('button')].find(button => button.textContent === label)
  await until(() => !!button('切换为正式'))
  expect(button('切换为正式')?.disabled).toBe(true)
  act(() => button('补齐索引')!.click())
  await until(() => !button('切换为正式')?.disabled)
  act(() => button('切换为正式')!.click())
  await until(() => host.textContent!.includes('正式 · 第 3 代'))
  expect(operations).toBe(2)
})

it('切换模式保留输入与三个筛选、清理旧请求，当前结果共用商品和链接', async () => {
  type Mode = 'quick' | 'semantic'
  type Request = { body: { mode: Mode; query: string; industry: string; company: string; won: boolean }; respond: (r: Response) => void; signal: AbortSignal }
  const calls: Request[] = []
  const fetcher = vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response(JSON.stringify([{ industries: [{ id: 2, name: '酒业', companies: [{ id: 9, name: '酒企' }] }] }]))
    if (url === '/api/search') return new Promise<Response>(respond => calls.push({ body: JSON.parse(String(options.body)), respond, signal: options.signal! }))
    if (url === '/api/search/click') return new Response(null, { status: 204 })
    if (url === '/api/products/41') return new Response(JSON.stringify({ id: 41, file_id: 93, product_code: 'P001-001',
      kind: 'item', display_name: '茶具主图', project, tags: [], related: [], product_url: null }))
    if (url.startsWith('/api/remix/sessions?')) return new Response('{"message":"模拟中断"}', { status: 503 })
    return new Response(JSON.stringify({ message: '模拟商品详情' }), { status: 404 })
  })
  vi.stubGlobal('fetch', fetcher)
  const product = (name: string, reason: string) => ({ id: 41, file_id: 93, project_id: 8, project_code: 'P001', project_name: '礼盒项目',
    company_name: '酒企', won: true, product_code: 'P001-001', name, kind: 'item', tags: { material: '陶瓷' },
    related: [], matches: ['material'], reason, url: 'http://nas.example/l/item' })
  const resolve = (i: number, mode: Mode, name: string, reason: string, error = false) => act(() => calls[i].respond(error
    ? new Response(JSON.stringify({ message: reason }), { status: 503 }) : new Response(JSON.stringify({
      ...base, mode, index_generation: mode === 'quick' ? null : 12, products: [product(name, reason)], projects: [project],
      degraded: mode === 'semantic', warnings: mode === 'semantic' ? ['已使用关键词检索'] : [],
    }))))
  const buttons = () => host.querySelectorAll<HTMLButtonElement>('[aria-label="检索模式"] button')
  const selectMode = (i: number) => act(() => buttons()[i].click())
  const submit = () => act(() => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))

  const renderSearch = (paused: boolean) => mount(<FeatureAvailability.Provider value={paused ? { 'catalog.remix': '已暂停' } : {}}>
    <SearchPage /></FeatureAvailability.Provider>)
  renderSearch(false)
  expect(buttons()[0].getAttribute('aria-pressed')).toBe('true')
  const input = host.querySelector<HTMLInputElement>('input[type=search]')!
  expect(input.placeholder).toContain('陶瓷茶具')
  await until(() => host.textContent!.includes('酒业'))
  set(host.querySelector('select[aria-label=行业]')!, '2')
  set(host.querySelector('select[aria-label=企业]')!, '9')
  set(host.querySelector('select[aria-label=项目分类]')!, 'true')
  set(input, '陶瓷茶具')
  submit()
  expect(calls[0].body).toMatchObject({ mode: 'quick', query: '陶瓷茶具', industry: '2', company: '9', won: true })
  selectMode(1)
  expect(calls).toHaveLength(1)
  expect(calls[0].signal.aborted).toBe(true)
  const area = host.querySelector('textarea')!
  expect(area.value).toBe('陶瓷茶具')
  expect(area.placeholder).toContain('高净值客户')
  submit()
  expect(calls[1].body).toEqual({ ...calls[0].body, mode: 'semantic', intent_id: expect.stringMatching(/^[0-9a-f]{32}$/) })
  resolve(1, 'semantic', '商务茶具', '符合商务赠礼需求')
  await until(() => host.textContent!.includes('符合商务赠礼需求'))
  resolve(0, 'quick', '旧请求结果', '旧的匹配理由')
  expect(host.textContent).not.toContain('旧请求结果')
  expect(host.querySelector('a[href="/projects/8"]')).not.toBeNull()
  expect(host.querySelector('a[href="/l/item"]')).not.toBeNull()
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="查看 商务茶具 的匹配详情"]')!.click())
  await until(() => !!remixButton(host.querySelector('aside[aria-label="匹配详情"]')))
  act(() => host.querySelector<HTMLButtonElement>('article button[aria-expanded]')!.click())
  expect(host.textContent).toContain('AI 搜索部分能力不可用')
  for (const place of ['article', 'aside[aria-label="匹配详情"]']) {
    const area = host.querySelector(place)!
    act(() => remixButton(area)!.click())
    await until(() => !!area.textContent?.includes('模拟中断'))
  }
  expect(fetcher.mock.calls.map(([path]) => path).filter(path => path.startsWith('/api/remix/'))).toEqual(
    Array(2).fill('/api/remix/sessions?product_id=41&file_id=93'))
  renderSearch(true)
  expect(remixButton(host)).toBeUndefined()
  expect(projectRemix()).toBeUndefined()
  renderSearch(false)
  selectMode(0)
  expect(host.textContent).not.toContain('商务茶具')
  expect(host.textContent).not.toContain('匹配详情')
  expect(calls).toHaveLength(2)
  submit()
  submit()
  resolve(3, 'quick', '本地茶杯', '名称匹配：茶杯')
  resolve(2, 'quick', '', '早先失败', true)
  await until(() => host.textContent!.includes('本地茶杯'))
  expect(host.textContent).not.toContain('早先失败')
  expect(host.querySelector('a[href="/products/41"]')).not.toBeNull()
  expect(host.querySelector('a[href="/projects/8"]')).not.toBeNull()
  expect(host.querySelector('a[href="/l/item"]')).not.toBeNull()
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="查看 本地茶杯 的匹配详情"]')!.click())
  expect(host.textContent).toContain('匹配详情')
})

it('项目侧栏仅在有效项目含有商品并开启二创时显示选图入口', () => {
  const renderProject = (status: string, products: number, paused = false) => mount(
    <FeatureAvailability.Provider value={paused ? { 'catalog.remix': '已暂停' } : {}}>
      <ProjectDetails row={{ ...project, status, products }} />
    </FeatureAvailability.Provider>)
  renderProject('active', 1)
  expect(projectRemix()?.getAttribute('href')).toBe('/projects/8?remix=1')
  renderProject('active', 0)
  expect(projectRemix()).toBeUndefined()
  renderProject('voided', 1)
  expect(projectRemix()).toBeUndefined()
  renderProject('active', 1, true)
  expect(projectRemix()).toBeUndefined()
})

const sampleHit = { id: 41, file_id: 93, project_id: 8, project_code: 'P001', project_name: '礼盒项目', company_name: '酒企',
  won: true, product_code: 'P001-001', name: '蓝色蓝牙音箱', kind: 'item', tags: { category: '蓝牙音箱', color: '蓝色' },
  related: [], matches: ['category', 'color'], reason: '品类为蓝牙音箱，主色为蓝色。' }
const searchLabels = { category: '品类', color: '主色', style: '风格' }
const buttonByText = (text: string) => [...host.querySelectorAll('button')].find(button => button.textContent === text)
function submitSearch(query: string, semantic = false) {
  if (semantic) act(() => buttonByText('AI 自然语言搜索')!.click())
  set(host.querySelector(semantic ? 'textarea' : 'input[type=search]')!, query)
  act(() => host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
}

const mixedHits = [
  { ...sampleHit, match_type: 'direct' },
  { ...sampleHit, id: 42, name: '户外礼盒', kind: 'set', match_type: 'containing_set', reason: '包含已匹配的「蓝色蓝牙音箱」' },
  { ...sampleHit, id: 43, name: '音箱收纳包', match_type: 'related', reason: '为蓝牙音箱设计的专用收纳包' },
]
const matchFilters = () => host.querySelector('[aria-label="按匹配类型筛选商品"]')

it('展开一件商品不改变相邻卡片，项目与商品均显示实际项目分类', async () => {
  const reason = '与业务需求匹配的证据'.repeat(8)
  const tags = { ...sampleHit.tags, style: '极简', material: '木', size: '小', craft: '烫金' }
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/catalog/tree' ? new Response('[]')
    : new Response(JSON.stringify({ ...base, mode: 'quick', projects: [{ ...project, won: 'paused' }],
      products: [{ ...sampleHit, won: 'paused', tags, reason }, { ...mixedHits[1], won: 'self_developed' }] }))))
  mount(<SearchPage />)
  submitSearch('蓝牙音箱')
  await until(() => host.querySelectorAll('article').length === 2)
  const [first, second] = host.querySelectorAll('article')
  const toggles = host.querySelectorAll<HTMLButtonElement>('article button[aria-expanded]')
  expect(host.querySelector('li a[href="/projects/8"]')?.closest('li')?.textContent).toContain('暂停项目')
  expect(first.textContent).toContain('暂停项目')
  expect(second.textContent).toContain('自研项目')
  const evidence = first.querySelector(`p[title="${reason}"]`)!
  expect(evidence.classList.contains('truncate')).toBe(true)
  act(() => toggles[0].click())
  expect(evidence.classList.contains('truncate')).toBe(false)
  expect(first.querySelectorAll('.tag-list li')).toHaveLength(6)
  expect([...toggles].map(button => button.getAttribute('aria-expanded'))).toEqual(['true', 'false'])
})

it('语义搜索区分直接匹配、所属套装和相关设计，切换分类及视图无需重新检索', async () => {
  const clicks: unknown[] = []
  let searches = 0
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    if (url === '/api/search/click') {
      clicks.push(JSON.parse(String(options.body)))
      return new Response(null, { status: 204 })
    }
    searches++
    return new Response(JSON.stringify({ ...base, field_labels: searchLabels, verification_status: 'verified', products: mixedHits }))
  }))
  mount(<FeatureAvailability.Provider value={{ 'catalog.browse': '已暂停' }}><SearchPage /></FeatureAvailability.Provider>)
  submitSearch('蓝牙音箱', true)
  await until(() => !!matchFilters())
  const cards = () => [...host.querySelectorAll('article')]
  expect(cards().map(card => card.querySelector('.ui-badge')?.textContent)).toEqual(['直接匹配', '含匹配单品的套装', '相关设计'])
  expect(buttonByText('全部 3')?.getAttribute('aria-pressed')).toBe('true')
  expect(host.textContent).toContain('商品 3 项')
  act(() => buttonByText('含匹配单品的套装 1')!.click())
  expect(cards()).toHaveLength(1)
  expect(cards()[0].textContent).toContain('入选依据 · 包含已匹配的「蓝色蓝牙音箱」')
  act(() => buttonByText('户外礼盒')!.click())
  expect(clicks).toEqual([{ search_id: 8, kind: 'product', id: 42 }])
  expect(host.querySelector('aside')?.textContent).toContain('含匹配单品的套装')
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="列表视图"]')!.click())
  expect(cards()).toHaveLength(1)
  act(() => buttonByText('相关设计 1')!.click())
  expect(host.querySelector('aside')).toBeNull()
  expect(cards()[0].textContent).toContain('相关设计')
  expect(cards()[0].textContent).toContain('为蓝牙音箱设计的专用收纳包')
  act(() => buttonByText('直接匹配 1')!.click())
  expect(cards()).toHaveLength(1)
  expect(cards()[0].textContent).toContain(sampleHit.reason)
  expect(searches).toBe(1)
  submitSearch('音箱', true)
  await until(() => cards().length === 3)
  expect(buttonByText('全部 3')?.getAttribute('aria-pressed')).toBe('true')
})

it('只有关联结果时说明没有直接匹配，证据不足未展示的候选不触发故障提示', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/catalog/tree' ? new Response('[]')
    : new Response(JSON.stringify({ ...base, verification_status: 'partial', verification_counts: { unreviewed: 2 },
      field_labels: searchLabels, products: [mixedHits[2]] }))))
  mount(<SearchPage />)
  submitSearch('蓝牙音箱', true)
  await until(() => !!host.querySelector('article'))
  expect(matchFilters()).toBeNull()
  expect(host.querySelector('article')?.textContent).toContain('相关设计')
  expect(host.textContent).toContain('本次没有直接匹配的商品')
  expect(host.textContent).toContain('2 件商品未能确认')
  expect(host.textContent).not.toContain('部分能力不可用')
  expect(buttonByText('重试 AI 搜索')).toBeUndefined()
})

it.each(['quick', 'semantic'])('快速或编号检索不按语义关系拆分商品（%s）', async mode => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/catalog/tree' ? new Response('[]')
    : new Response(JSON.stringify({ ...base, mode, exact: mode === 'semantic', products: mixedHits }))))
  mount(<SearchPage />)
  submitSearch('P001', mode === 'semantic')
  await until(() => host.querySelectorAll('article').length === 3)
  expect(matchFilters()).toBeNull()
  expect(host.textContent).not.toContain('含匹配单品的套装')
  expect(host.textContent).not.toContain('相关设计')
})

it('快速匹配将部分命中单列，用户主动转入 AI 后才按原句和筛选范围核验', async () => {
  const requests: { query: string; mode: string; intent_id: string; won: boolean; remove: string[] }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    const body = JSON.parse(String(options.body))
    requests.push(body)
    return new Response(JSON.stringify(body.mode === 'quick' ? {
      ...base, mode: 'quick', index_generation: null, field_labels: searchLabels,
      products: [sampleHit, { ...sampleHit, id: 42, partial: true, name: '蓝色背包', reason: '只包含蓝色' }],
      projects: [{ ...project, partial: true, project_name: '蓝牙音箱项目' }],
    } : { ...base, verification_status: 'verified', field_labels: searchLabels, products: [sampleHit] }))
  }))
  mount(<SearchPage />)
  set(host.querySelector('select[aria-label=项目分类]')!, 'false')
  const query = '蓝色 蓝牙音箱'
  submitSearch(query)
  await until(() => host.textContent!.includes('仅命中部分关键词'))
  expect(requests).toHaveLength(1)
  expect(host.textContent).toContain('全部关键词命中 · 商品 1 项 · 项目 0 项')
  expect(host.textContent).toContain('仅命中部分关键词 · 商品 1 项 · 项目 1 项')
  expect(host.querySelector('[aria-label="匹配商品"]')?.textContent).not.toContain('蓝色背包')
  expect(host.querySelector('[aria-label="部分匹配商品"]')?.textContent).toContain('蓝色背包')
  expect(host.textContent).toContain('部分匹配项目')
  const rerun = () => buttonByText('用原句进行 AI 搜索')
  set(host.querySelector('input[type=search]')!, '正在编辑另一个查询')
  expect(rerun()).toBeUndefined()
  set(host.querySelector('input[type=search]')!, query)
  act(() => rerun()!.click())
  await until(() => host.textContent!.includes('已核验商品资料'))
  expect(requests[1]).toMatchObject({ mode: 'semantic', query, won: false, remove: [] })
  expect(requests[1].intent_id).not.toBe(requests[0].intent_id)
  expect(host.querySelector('textarea')!.value).toBe(query)
  expect(host.querySelector('article')?.textContent).toContain('入选依据 · 品类为蓝牙音箱，主色为蓝色。')
  expect(host.querySelector('[aria-label="部分匹配商品"]')).toBeNull()
})

it('语义功能暂停时，快速匹配的部分命中没有转入 AI 的入口', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/catalog/tree' ? new Response('[]')
    : new Response(JSON.stringify({ ...base, mode: 'quick', products: [{ ...sampleHit, partial: true }] }))))
  mount(<FeatureAvailability.Provider value={{ 'search.semantic': '已暂停' }}><SearchPage /></FeatureAvailability.Provider>)
  submitSearch('蓝色 手袋')
  await until(() => host.textContent!.includes('仅命中部分关键词'))
  expect(buttonByText('用原句进行 AI 搜索')).toBeUndefined()
  expect(host.querySelector('[aria-label="匹配商品"]')).toBeNull()
})

it('多组查询显示原话与属性归属，移除条件只影响指定组，支持连续移除', async () => {
  const requests: { query: string; remove: string[]; intent_id: string }[] = []
  const query = '蓝色蓝牙音箱，简约优先，不要套装，或含红色笔筒的礼盒'
  const groups = [
    { id: 3, must: [{ id: 1, target: 'product', field: 'category', span: '蓝牙音箱' },
      { id: 2, target: 'product', field: 'color', span: '蓝色' }],
      prefer: [{ id: 3, target: 'product', field: 'style', span: '简约' }],
      exclude: [{ id: 4, target: 'product', field: 'kind', span: '套装' }] },
    { id: 7, must: [{ id: 1, target: 'product', field: 'category', span: '礼盒' },
      { id: 2, target: 'member1', field: 'color', span: '红色' }, { id: 3, target: 'member1', field: 'category', span: '笔筒' }],
      prefer: [], exclude: [] },
  ]
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    const body = JSON.parse(String(options.body))
    requests.push(body)
    return new Response(JSON.stringify({ ...base, field_labels: searchLabels,
      verification_status: requests.length === 1 ? 'uncertain' : requests.length === 2 ? 'verified' : 'no_candidates',
      conditions: { fields: { category: ['扩展近义词'] }, required_fields: ['category'], keywords: [], exclude: [] },
      groups: groups.map(group => ({ ...group, must: group.must.filter(rule => !body.remove.includes(`rule:${group.id}:${rule.id}`)) })) }))
  }))
  mount(<SearchPage />)
  submitSearch(query, true)
  await until(() => host.textContent!.includes('现有资料不足'))
  expect(host.textContent).not.toContain('没有找到')
  expect(host.textContent).not.toContain('扩展近义词')
  expect(host.textContent).toContain('满足任意一组')
  expect(host.textContent).toContain('找什么 · 品类 · 蓝牙音箱')
  expect(host.textContent).toContain('优先 · 风格 · 简约')
  expect(host.textContent).toContain('不要 · 商品类型 · 套装')
  expect(requests).toHaveLength(1)
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="移除 第 2 组 必须有 · 成员 1 · 主色 · 红色"]')!.click())
  await until(() => host.textContent!.includes('已核验的商品中没有符合当前条件'))
  expect(requests[1]).toMatchObject({ query, remove: ['rule:7:2'] })
  expect(requests[1].intent_id).not.toBe(requests[0].intent_id)
  expect(host.textContent).not.toContain('主色 · 红色')
  act(() => host.querySelector<HTMLButtonElement>('[aria-label="移除 第 1 组 必须有 · 主色 · 蓝色"]')!.click())
  await until(() => host.textContent!.includes('没有找到可供核验的商品'))
  expect(requests[2]).toMatchObject({ query, remove: ['rule:7:2', 'rule:3:2'] })
  expect(host.textContent).toContain('必须有 · 成员 1 · 品类 · 笔筒')
})

it.each([
  ['local', '本次未能在本地确认符合全部要求的商品'],
  ['partial', '核验尚未完成'],
])('核验受限时不暗示查无商品，可以主动重试（%s）', async (status, notice) => {
  const requests: { query: string; mode: string; intent_id: string }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/catalog/tree') return new Response('[]')
    requests.push(JSON.parse(String(options.body)))
    return new Response(JSON.stringify(requests.length === 1
      ? { ...base, degraded: true, verification_status: status, verification_counts: { unknown: 2, unreviewed: 5 }, warnings: ['核验超时'] }
      : { ...base, field_labels: searchLabels, verification_status: 'verified', products: [sampleHit] }))
  }))
  mount(<SearchPage />)
  submitSearch('蓝色蓝牙音箱', true)
  await until(() => host.textContent!.includes(notice))
  expect(host.textContent).toContain('核验超时')
  expect(host.textContent).toContain('2 件商品资料不足，5 件商品未核验，未计入匹配结果。')
  expect(host.textContent).not.toContain('没有找到')
  act(() => buttonByText('重试 AI 搜索')!.click())
  await until(() => host.textContent!.includes('已核验商品资料'))
  expect(requests[1]).toMatchObject({ mode: 'semantic', query: '蓝色蓝牙音箱' })
  expect(requests[1].intent_id).not.toBe(requests[0].intent_id)
  expect(host.textContent).not.toContain('核验超时')
})

// V2.1 检索接口交互。分数、档位及权重均来自服务端响应。
const searchSnapshot = {
  ...base, field_labels: searchLabels, scoring_version: '2.1', intent: 'attribute', core: '蓝牙音箱',
  terms: { color: '蓝色', category: '蓝牙音箱' }, weights: { category: 40, color: 60 },
  base_weights: { category: 80, color: 20 }, tiers: { 90: 0, 70: 2, 50: 1, 30: 1 }, threshold: 70,
  total: 2, has_more: true, snapshot: 'a'.repeat(32),
  groups: [{ id: 2, must: [{ id: 4, field: 'color', target: 'member1', span: '蓝色' }], prefer: [], exclude: [] }],
  products: [{ ...sampleHit, score: 85, similarity: 0.41, caps: ['套装成员资料不完整，最高 85 分'],
    details: [{ field: 'color', target: 'member1', term: '蓝色', score: 100, weight: 60, evidence: '音箱主色为深蓝色' },
      { field: 'style', target: 'product', term: '简约', score: 0, weight: 0, evidence: '' }] }],
}
function clickButton(text: string) {
  const button = buttonByText(text)
  expect(button, text).toBeDefined()
  act(() => button!.click())
}
function clickLabel(label: string) {
  const button = host.querySelector<HTMLButtonElement>('button[aria-label="' + label + '"]')
  expect(button, label).not.toBeNull()
  act(() => button!.click())
}
function stubDialog() {
  HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
  HTMLDialogElement.prototype.close ??= function () { this.open = false }
}

it('可多选重点字段、选择权限范围内建议、修改强度、自动填入原句内容并恢复自动权重', async () => {
  const calls: SearchInput[] = []
  const suggestions: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/catalog/tree') return Response.json([])
    if (path === '/api/search/suggestions') {
      suggestions.push({ method: init.method, ...JSON.parse(String(init.body)) })
      return Response.json({ values: ['高韧树脂'] })
    }
    calls.push(JSON.parse(String(init.body)))
    return Response.json(searchSnapshot)
  }))
  mount(<SearchPage />)
  clickButton('AI 自然语言搜索')
  expect(buttonByText('自动判断')?.getAttribute('aria-pressed')).toBe('true')
  expect(buttonByText('结构')).toBeUndefined()
  set(host.querySelector('textarea')!, '蓝色蓝牙音箱')
  set(host.querySelector('select[aria-label=项目分类]')!, 'true')
  clickButton('主色'); clickButton('更多字段'); clickButton('材质'); clickButton('结构'); clickButton('结构')
  for (const name of ['商品名称', '尺寸', '工艺', '物料名称', '商品描述']) expect(buttonByText(name)).toBeDefined()
  clickLabel('选择已有材质')
  await until(() => !!buttonByText('高韧树脂'))
  expect(suggestions).toEqual([{ method: 'POST', field: 'material', q: '' }])
  clickButton('高韧树脂')
  set(host.querySelector('select[aria-label=材质条件强度]')!, 'must')
  clickButton('开始 AI 搜索')
  const color = () => host.querySelector<HTMLInputElement>('input[aria-label=主色内容]')!
  await until(() => color().value === '蓝色')
  expect(calls[0].focus).toEqual([
    { field: 'color', value: '', required: false }, { field: 'material', value: '高韧树脂', required: true },
  ])
  set(color(), '深蓝色')
  clickButton('应用调整')
  await until(() => !!host.querySelector('article'))
  expect(calls[1]).toMatchObject({ query: calls[0].query, won: true, intent_id: calls[0].intent_id,
    focus: [{ field: 'color', value: '深蓝色' }, { field: 'material', value: '高韧树脂' }] })
  clickButton('自动判断')
  expect(color()).toBeNull()
  clickButton('应用调整')
  await until(() => !!host.querySelector('article'))
  expect(calls[2].focus).toBeUndefined()
  expect(calls[2].intent_id).toBe(calls[0].intent_id)
  clickButton('主色')
  set(host.querySelector('textarea')!, '登山手杖')
  expect(buttonByText('自动判断')?.getAttribute('aria-pressed')).toBe('true')
  expect(host.querySelector('article')).toBeNull()
  clickButton('开始 AI 搜索')
  await until(() => !!host.querySelector('article'))
  expect(calls[3].focus).toBeUndefined()
  expect(calls[3].intent_id).not.toBe(calls[0].intent_id)
  expect(calls[3].won).toBe(true)
})

it('同一意图修改指定组成员条件、删除和恢复，保留自然语言及其他筛选', async () => {
  stubDialog()
  const calls: SearchInput[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/catalog/tree') return Response.json([])
    const body = JSON.parse(String(init.body))
    calls.push(body)
    return Response.json({ ...searchSnapshot, groups: body.remove.length ? [] : searchSnapshot.groups.map(group => ({
      ...group, must: group.must.map(rule => ({ ...rule, span: body.edits?.[0]?.value ?? rule.span })),
    })) })
  }))
  mount(<SearchPage />)
  submitSearch('含蓝色音箱的礼盒', true)
  await until(() => !!host.querySelector('article'))
  clickLabel('修改 必须有 · 成员 1 · 主色 · 蓝色')
  set(document.querySelector('dialog input')!, '黑色')
  act(() => document.querySelector<HTMLButtonElement>('dialog button[type=submit]')!.click())
  await until(() => host.textContent!.includes('成员 1 · 主色 · 黑色'))
  expect(calls[1].edits).toEqual([{ group_id: 2, rule_id: 4, value: '黑色' }])
  clickLabel('移除 必须有 · 成员 1 · 主色 · 黑色')
  await until(() => !!host.querySelector('article'))
  expect(calls[2].edits).toBeUndefined()
  expect(calls[2].remove).toEqual(['rule:2:4'])
  clickButton('恢复原句条件')
  await until(() => host.textContent!.includes('成员 1 · 主色 · 蓝色'))
  expect(calls[3].remove).toEqual([])
  expect(calls.every(c => c.intent_id === calls[0].intent_id && c.query === '含蓝色音箱的礼盒')).toBe(true)
})

it('匹配度取服务端评分，详情展示原句、各项得分、自动与人工权重、证据、未确认项和上限', async () => {
  stubDialog()
  vi.stubGlobal('fetch', vi.fn(async (path: string) => Response.json(path === '/api/catalog/tree' ? [] : searchSnapshot)))
  mount(<SearchPage />)
  submitSearch('想送蓝牙音箱', true)
  await until(() => !!host.querySelector('article'))
  expect(host.querySelector('details')?.open).toBe(false)
  expect(host.querySelector('article')?.textContent).not.toContain('41%')
  clickLabel('蓝色蓝牙音箱 匹配度 85%，查看评分详情')
  const dialog = document.querySelector('dialog')!
  for (const expected of ['想送蓝牙音箱', '成员 1 · 主色', '自动权重', '本次权重', '80%', '60%', '100 分',
    '音箱主色为深蓝色', '未能确认', '最高 85 分', '计算结果 · 85%']) expect(dialog.textContent).toContain(expected)
  act(() => dialog.querySelector('button')!.click())
  clickLabel('列表视图')
  expect(host.querySelector('article')?.textContent).toContain('匹配度 85%')
})

it('跳过空档，同档加载、连续展开、收起和返回最高档只请求原快照，失效后清除全部旧数据', async () => {
  const pages: SearchPageInput[] = []
  let searches = 0
  let expired = false
  const hits = [85, 70, 50, 30].map((score, i) => ({ ...sampleHit, id: i + 1, name: '商品' + score, score }))
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/catalog/tree') return Response.json([])
    if (path === '/api/search') {
      searches++
      return Response.json({ ...searchSnapshot, products: hits.slice(0, 1) })
    }
    if (path !== '/api/search/page') throw new Error(path)
    const body = JSON.parse(String(init.body))
    pages.push(body)
    if (expired) return Response.json({ message: '权限已变更' }, { status: 409 })
    const all = hits.filter(hit => hit.score >= body.threshold)
    return Response.json({ ...searchSnapshot, threshold: body.threshold, total: all.length, has_more: false, products: all.slice(body.offset) })
  }))
  mount(<SearchPage />)
  submitSearch('产品', true)
  const cards = () => [...host.querySelectorAll('article')].map(row => row.querySelector(':scope > div > button')?.textContent)
  await until(() => host.textContent!.includes('当前匹配度 ≥ 70%'))
  clickButton('加载更多 · 本档还剩1件')
  await until(() => cards().length === 2)
  clickButton('展开至50% · 再看1件')
  await until(() => cards().length === 3)
  clickButton('展开至30% · 再看1件')
  await until(() => cards().length === 4)
  expect(cards()).toEqual(['商品85', '商品70', '商品50', '商品30'])
  clickButton('收起至50%')
  await until(() => cards().length === 3)
  clickButton('展开至30% · 再看1件')
  await until(() => cards().length === 4)
  clickButton('返回最高档 · 70%')
  await until(() => cards().length === 2)
  expect(pages).toEqual([[70, 1], [50, 2], [30, 3], [50, 0], [30, 3], [70, 0]].map(([threshold, offset]) => ({
    snapshot: searchSnapshot.snapshot, threshold, offset,
  })))
  expired = true
  clickButton('展开至50% · 再看1件')
  await until(() => host.textContent!.includes('请重新搜索'))
  expect(host.textContent).not.toContain('商品85')
  expect(host.querySelector('[aria-label="各匹配档位商品数量"]')).toBeNull()
  expect(searches).toBe(1)
})

it('必要条件冲突时展示服务器提示并允许修改，切换为快速检索不带人工条件', async () => {
  const calls: SearchInput[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/catalog/tree') return Response.json([])
    const body = JSON.parse(String(init.body))
    calls.push(body)
    return body.focus?.[0]?.value === '金属' ? Response.json({ message: '材质与原句中必须使用软木的条件冲突' }, { status: 422 })
      : Response.json(body.mode === 'quick' ? { ...base, mode: 'quick' } : searchSnapshot)
  }))
  mount(<SearchPage />)
  clickButton('AI 自然语言搜索'); clickButton('更多字段'); clickButton('材质')
  set(host.querySelector('textarea')!, '必须使用软木的杯垫')
  set(host.querySelector('input[aria-label=材质内容]')!, '金属')
  clickButton('开始 AI 搜索')
  await until(() => host.textContent!.includes('条件冲突'))
  expect(host.querySelector('article')).toBeNull()
  set(host.querySelector('input[aria-label=材质内容]')!, '软木')
  clickButton('应用调整')
  await until(() => !!host.querySelector('article'))
  clickButton('快速匹配'); clickButton('快速搜索')
  await until(() => !!host.textContent?.includes('没有找到匹配商品'))
  expect(calls[2].focus).toBeUndefined()
  expect(host.querySelector('fieldset')).toBeNull()
})

it.each([
  [0, false, '暂无匹配度达到 30% 的商品'],
  [1, false, '商品资料不足'],
  [0, true, '本次搜索能力受限'],
] as const)('区分资料不足和降级空态，所有档位为空时不高亮任何一档（缺失 %d，降级 %s）', async (unknown, degraded, notice) => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => Response.json(path === '/api/catalog/tree' ? [] :
    { ...searchSnapshot, products: [], tiers: { 90: 0, 70: 0, 50: 0, 30: 0 }, threshold: 90, total: 0,
      has_more: false, snapshot: null, degraded, verification_counts: { unknown },
      warnings: degraded ? ['查询理解不可用，已启用本地解析'] : [] })))
  mount(<SearchPage />)
  submitSearch('适合出差的清洁用品', true)
  await until(() => host.textContent!.includes(notice))
  expect(host.querySelector('[aria-current=step]')).toBeNull()
  expect(host.textContent).not.toContain('当前匹配度 ≥')
  expect(!!buttonByText('重试 AI 搜索')).toBe(degraded)
})

it('新搜索取消旧分页，即使旧响应延迟到达也不能恢复上一轮商品或项目', async () => {
  let resolve: (response: Response) => void
  let signal: AbortSignal
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    if (path === '/api/catalog/tree') return Response.json([])
    if (path === '/api/search/page') return new Promise<Response>(finish => {
      resolve = finish; signal = init.signal!
    })
    return Response.json(JSON.parse(String(init.body)).query === '新查询'
      ? { ...searchSnapshot, snapshot: 'b'.repeat(32), products: [{ ...sampleHit, score: 82, id: 205, name: '新商品', project_id: 88, project_name: '新项目' }] }
      : { ...searchSnapshot, projects: [project] })
  }))
  mount(<SearchPage />)
  submitSearch('旧查询', true)
  await until(() => !!buttonByText('加载更多 · 本档还剩1件'))
  expect(host.textContent).toContain('匹配项目')
  clickButton('加载更多 · 本档还剩1件')
  submitSearch('新查询', true)
  await until(() => !!buttonByText('新商品'))
  expect(signal!.aborted).toBe(true)
  await act(async () => resolve!(Response.json({ ...searchSnapshot, projects: [project] })))
  expect(buttonByText('新商品')).toBeDefined()
  expect(buttonByText(sampleHit.name)).toBeUndefined()
  expect(host.textContent).not.toContain(project.project_name)
  expect(host.textContent).not.toContain('匹配项目')
})
