// @vitest-environment jsdom
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { FeatureAvailability } from '../components/FeatureVisibility'
import { FileDetails } from '../components/catalog/AssetDetails'
import { AssetLinkPage, FilePage } from './AssetLinkPage'
import { ProductPage } from './ProductPage'
import { ProjectPage } from './ProjectPage'
import { ProjectsPage } from './ProjectsPage'
import { sequentialDownload } from '../lib/download'
import { useAuthStore } from '../stores/auth'

let host: HTMLElement
let root: Root
let query: QueryClient
const domain = 'http://assets.example.local:8080'
const project = { id: 42, project_code: 'P001', project_name: '节日礼盒', company_name: '企业', industry_name: '酒业', source_company: '企业华东分部',
  won: true, status: 'active', ingested_at: '2026-11-18T12:00:00Z', link_url: domain + '/l/project', products: 1, files: 2 }
const brief = { id: 55, file_id: 75, kind: 'set', product_code: 'P001-001', display_name: '红色套装', tags: ['丝绸'], status: 'active', related: [] }
const file = { id: 72, name: '中文设计.pdf', rel_path: '01定稿文件/中文设计.pdf', size: 1024, mtime: 1720000000000, status: 'active', link_url: domain + '/l/file', is_image: false }

beforeEach(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value: function (this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value: function (this: HTMLDialogElement) { this.open = false } })
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  query = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(() => {
  act(() => root.unmount())
  useAuthStore.getState().clear()
  query.clear()
  host.remove()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function mockFetch(fn: (url: string) => unknown) {
  const fetcher = vi.fn(async (url: string) => {
    const result = fn(url)
    return result instanceof Response ? result : new Response(JSON.stringify(result))
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}
function mount(path: string, view: ReactNode) {
  act(() => root.render(<QueryClientProvider client={query}><MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/l/:linkId" element={view} />
      <Route path="/files/:id" element={view} />
      <Route path="/projects" element={view} />
      <Route path="/projects/:id/operations" element={<p>已进入项目资产变更</p>} />
      <Route path="/projects/:id" element={path.startsWith('/l/') ? <p>已打开项目详情</p> : view} />
      <Route path="/products/:id" element={path.startsWith('/l/') ? <p>已打开商品详情</p> : view} />
      <Route path="/remix/:id" element={<p>已打开二创工作区</p>} />
    </Routes>
  </MemoryRouter></QueryClientProvider>))
}
async function seen(text: string) {
  for (let i = 0; i < 80; i++) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    if (host.textContent?.includes(text)) return
  }
  throw new Error(`缺少界面文字：${text}`)
}

it('项目列表和详情在当前工作台打开永久链接，支持排序', async () => {
  const fetcher = mockFetch(url => url === '/api/catalog/tree' ? [] : { items: [project], total: 22, page: 1, page_size: 20 })
  mount('/projects', <ProjectsPage />)
  await seen('节日礼盒')
  expect(host.querySelector('a[href="/l/project"]')?.textContent).toBe('打开')
  act(() => [...host.querySelectorAll('button')].find(button => button.textContent?.includes('节日礼盒'))!.click())
  expect(host.textContent).toContain('上传时的名称企业华东分部')
  expect([...host.querySelectorAll('a[href="/l/project"]')].map(link => link.textContent)).toEqual(['打开', '打开项目'])
  expect(host.querySelector<HTMLInputElement>('input[aria-label="复制本机链接地址"]')?.value).toBe(window.location.origin + '/l/project')
  expect(host.querySelector(`a[href="${project.link_url}"]`)).toBeNull()
  const sorting = host.querySelector<HTMLSelectElement>('select[aria-label="排序"]')!
  act(() => { sorting.value = 'code'; sorting.dispatchEvent(new Event('change', { bubbles: true })) })
  expect(fetcher.mock.calls.some(([url]) => url.includes('sort=code'))).toBe(true)
})

it.each([true, false])('资产变更可从页首进入指定项目（已选中 %s）', async selected => {
  useAuthStore.getState().setUser({ id: 2, username: 'demo', display_name: null, roles: ['uploader'], enabled: true })
  mockFetch(url => url === '/api/catalog/tree' ? [] : { items: [project], total: 1, page: 1, page_size: 20 })
  mount('/projects', <ProjectsPage />)
  await seen('节日礼盒')
  const choose = () => [...host.querySelectorAll<HTMLButtonElement>('tbody button')].find(button => button.textContent?.includes('节日礼盒'))!.click()
  if (selected) act(choose)
  const entry = [...host.querySelectorAll<HTMLElement>('header a,header button')].find(node => node.textContent === '资产变更')!
  if (selected) expect(entry.getAttribute('href')).toBe('/projects/42/operations')
  act(() => entry.click())
  if (!selected) {
    await seen('点击要变更的项目')
    act(choose)
  }
  await seen('已进入项目资产变更')
})

function ProjectHistoryControls() {
  const navigate = useNavigate()
  const { search } = useLocation()
  return <><button onClick={() => navigate(-1)}>测试后退</button><button onClick={() => navigate(1)}>测试前进</button>
    <output aria-label="项目参数">{search}</output><ProjectPage /></>
}

function projectButton(label: string) {
  return [...host.querySelectorAll<HTMLButtonElement>('button')].find(button => button.textContent?.trim() === label)
}

it('外部选图链接定位到商品，切换页签可退出，浏览器前进后退恢复选图', async () => {
  const fetcher = mockFetch(url => url === '/api/remix/sessions' ? { id: 4 } :
    url === '/api/projects/42' ? { project, products_list: [brief], folders: [], logs: [], history: [] } : [])
  mount('/projects/42?ref=catalog&remix=1', <FeatureAvailability.Provider value={{}}><ProjectHistoryControls /></FeatureAvailability.Provider>)
  await seen('请选择商品主图')
  expect(projectButton('商品资产')?.getAttribute('aria-selected')).toBe('true')
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/files'))).toBe(false)
  act(() => projectButton('历史版本')!.click())
  await seen('暂无历史版本')
  const search = () => new URLSearchParams(host.querySelector('output')!.textContent!)
  expect(search().has('remix')).toBe(false)
  expect(search().get('ref')).toBe('catalog')
  act(() => projectButton('测试后退')!.click())
  await seen('请选择商品主图')
  act(() => projectButton('测试前进')!.click())
  await seen('暂无历史版本')
  act(() => projectButton('选图二创')!.click())
  await seen('请选择商品主图')
  expect(search().get('remix')).toBe('1')
  expect(projectButton('基于此图二创')).toBeDefined()
  act(() => host.querySelector<HTMLButtonElement>('button[aria-label="列表视图"]')!.click())
  act(() => projectButton('基于此图二创')!.click())
  await seen('已打开二创工作区')
  expect(fetcher.mock.calls.some(([url]) => url === '/api/remix/sessions?product_id=55&file_id=75')).toBe(true)
})

it('项目二创关闭时，选图深链回到文件列表，商品卡也隐藏二创入口', async () => {
  mockFetch(url => url === '/api/projects/42' ? { project, products_list: [brief], folders: [], logs: [], history: [] } : [])
  mount('/projects/42?remix=1', <FeatureAvailability.Provider value={{ 'catalog.remix': '暂停' }}><ProjectPage /></FeatureAvailability.Provider>)
  await seen('此资料夹暂无文件')
  expect(projectButton('选图二创')).toBeUndefined()
  act(() => projectButton('商品资产')!.click())
  await seen('红色套装')
  expect(projectButton('基于此图二创')).toBeUndefined()
  expect(host.textContent).not.toContain('请选择商品主图')
})

it('项目文件详情将所选主图绑定到其商品；历史和普通文件隐藏二创', async () => {
  const items = [brief, { ...brief, id: 56, file_id: 76, display_name: '玻璃杯' }]
  const main = { ...file, id: 76, name: '玻璃杯.jpg', rel_path: '玻璃杯.jpg', category: '主图', is_image: true }
  const ordinary = { ...file, rel_path: file.name, category: '01定稿文件' }
  const historical = { id: 5, file_id: 88, old_rel_path: '旧杯.jpg', reason: '更换主图', can_preview: true, created_at: '2026-11-17' }
  const fetcher = mockFetch(url => {
    if (url === '/api/projects/42') return { project, products_list: items, folders: [], logs: [], history: [historical] }
    if (url === '/api/projects/42/files') return [main, ordinary]
    if (url === '/api/remix/sessions') return { id: 8 }
    if (url.startsWith('/api/files/')) return { ...file, warning: null, url: '/api/files/72/download?transfer=abcdefghijkl' }
    return []
  })
  mount('/projects/42', <FeatureAvailability.Provider value={{}}><ProjectPage /></FeatureAvailability.Provider>)
  await seen(main.name)
  act(() => projectButton(main.name)!.click())
  await seen('基于此图二创')
  act(() => { query.setQueryData(['project-files', project.id], [ordinary]) })
  await seen('中文设计.pdf')
  expect(projectButton('基于此图二创')).toBeUndefined()
  act(() => { query.setQueryData(['project-files', project.id], [main, ordinary]) })
  act(() => projectButton(ordinary.name)!.click())
  await seen('文件详情')
  expect(projectButton('基于此图二创')).toBeUndefined()
  act(() => projectButton('历史版本')!.click())
  act(() => projectButton(historical.old_rel_path)!.click())
  await seen('文件详情')
  expect(projectButton('基于此图二创')).toBeUndefined()
  act(() => projectButton('全部文件')!.click())
  act(() => projectButton(main.name)!.click())
  await seen('基于此图二创')
  act(() => projectButton('基于此图二创')!.click())
  await seen('已打开二创工作区')
  expect(fetcher.mock.calls.some(([url]) => url === '/api/remix/sessions?product_id=56&file_id=76')).toBe(true)
})

it.each([1, 2])('项目共享图片有 %i 件可用商品时按实际选择绑定', async count => {
  const items = [brief, { ...brief, id: 56, file_id: 76, display_name: '玻璃杯' }].slice(0, count)
  const folder = '03拍摄照片及视频'
  const image = { ...file, id: 87, name: '合照.jpg', rel_path: folder + '/合照.jpg', category: folder, is_image: true, remix_shared: true }
  const fetcher = mockFetch(url => {
    if (url === '/api/projects/42') return { project, products_list: items, folders: [{ name: folder, count: 1 }], logs: [], history: [] }
    if (url === '/api/projects/42/files') return [image]
    if (url.startsWith('/api/files/')) return { ...image, warning: null, url: '/api/files/87/download?transfer=abcdefghijkl' }
    if (url === '/api/remix/sessions') return { id: 12 }
    return []
  })
  mount('/projects/42', <FeatureAvailability.Provider value={{}}><ProjectPage /></FeatureAvailability.Provider>)
  await seen(folder)
  act(() => projectButton(folder)!.click())
  await seen(image.name)
  act(() => projectButton(image.name)!.click())
  await seen('基于此图二创')
  const select = [...host.querySelectorAll('label')].find(label => label.textContent?.includes('这张共享图用于哪个商品'))?.querySelector('select')
  const target = items[count - 1]
  if (count > 1) {
    expect(projectButton('基于此图二创')?.disabled).toBe(true)
    expect(select?.value).toBe('')
    act(() => { select!.value = String(target.id); select!.dispatchEvent(new Event('change', { bubbles: true })) })
  } else expect(select).toBeUndefined()
  expect(projectButton('基于此图二创')?.disabled).toBe(false)
  act(() => projectButton('基于此图二创')!.click())
  await seen('已打开二创工作区')
  expect(fetcher.mock.calls.some(([url]) => url === `/api/remix/sessions?product_id=${target.id}&file_id=87`)).toBe(true)
})

it('项目页能进入资料夹、查看文件详情、选择文件并切换商品和历史', async () => {
  const folders = ['01定稿文件', '02设计方案', '03拍摄照片及视频', '04授权文件', '05 详情页']
  const nested = { ...file, id: 73, name: '印刷说明.ai', rel_path: '01定稿文件/设计交付/印刷说明.ai' }
  const mock = mockFetch(url => url === '/api/catalog/tree' ? [] : url === '/api/projects/42/files' ? [file, nested] :
    url === '/api/files/72/check' ? { ...file, warning: null, url: '/api/files/72/download?transfer=abcdefghijkl' } :
    { project, products_list: [brief], folders: folders.map((name, i) => ({ name, count: i ? 0 : 2 })), history: [], logs: [] })
  mount('/projects/42', <ProjectPage />)
  const button = (label: string) => [...host.querySelectorAll('button')].find(button => button.textContent?.trim() === label)!
  await seen('01定稿文件')
  act(() => button('01定稿文件').click())
  await seen('中文设计.pdf')
  act(() => button('中文设计.pdf').click())
  await seen('下载文件')
  expect(mock.mock.calls.some(([url]) => url === '/api/files/72/check')).toBe(true)
  expect(button('复制本机链接')).toBeDefined()
  act(() => host.querySelector<HTMLInputElement>('input[aria-label="选择 中文设计.pdf"]')!.click())
  expect(button('下载所选文件（1）').disabled).toBe(false)
  act(() => host.querySelector<HTMLButtonElement>('button[aria-label="缩略图视图"]')!.click())
  expect(host.querySelector('button[aria-label="缩略图视图"]')?.getAttribute('aria-pressed')).toBe('true')
  act(() => button('设计交付').click())
  await seen('印刷说明.ai')
  act(() => button('项目根目录').click())
  act(() => button('05 详情页').click())
  await seen('此资料夹暂无文件')
  expect(host.textContent).not.toContain('中文设计.pdf')
  act(() => button('商品资产').click())
  await seen('红色套装')
  act(() => button('历史版本').click())
  await seen('暂无历史版本')
})

it.each([
  [false, '复制本机商品链接', '仅限这台电脑使用。'],
  [true, '复制内网商品链接', '同事可在内网登录后按权限访问。'],
])('套装卡片能展开单品和复制对应的链接（内网分享 %s）', async (share, label, message) => {
  useAuthStore.getState().setUser({ id: 1, username: 'demo', display_name: null, roles: [], enabled: true, share_permanent_links: share })
  const item = { ...brief, id: 56, file_id: 76, kind: 'item', display_name: '礼盒内酒杯', related: [55] }
  const setLink = domain + '/l/set'
  const copy = vi.fn(async () => undefined)
  const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: copy } })
  mockFetch(url => url === '/api/projects/42'
    ? { project, products_list: [{ ...brief, related: [56], link_url: setLink }, item], folders: [], history: [], logs: [] }
    : [])
  mount('/projects/42', <ProjectPage />)
  await seen('商品资产')
  act(() => [...host.querySelectorAll('button')].find(node => node.textContent === '商品资产')!.click())
  await seen('包含的单品（1）')
  const detail = host.querySelector('details')!
  expect(detail.open).toBe(false)
  act(() => detail.querySelector('summary')!.click())
  expect(detail.open).toBe(true)
  expect(detail.querySelector('a')?.getAttribute('href')).toBe('/products/56')
  const link = host.querySelector<HTMLInputElement>(`input[aria-label="${label}地址"]`)
  const address = share ? setLink : window.location.origin + '/l/set'
  expect(link?.value).toBe(address)
  try {
    act(() => [...host.querySelectorAll('button')].find(node => node.textContent === label)!.click())
    await seen('已复制')
    expect(host.textContent).toContain(message)
    expect(copy).toHaveBeenCalledWith(address)
  } finally {
    if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard)
    else Reflect.deleteProperty(navigator, 'clipboard')
  }
})

it('目录按中标、行业和企业筛选，并使用已有项目读取接口定位', async () => {
  const mock = mockFetch(url => url === '/api/catalog/tree' ? [{ won: true, folder: '01已中标项目', industries: [
    { id: 8, name: '酒业', companies: [{ id: 15, name: '企业' }] },
  ] }] : { items: [project], total: 1, page: 1, page_size: 20 })
  mount('/projects', <ProjectsPage />)
  await seen('已中标')
  const branch = (name: string) => [...host.querySelectorAll<HTMLButtonElement>('nav[aria-label="资产目录"] button')].find(node => node.textContent === name)!
  act(() => branch('已中标').click())
  await seen('酒业')
  act(() => branch('酒业').click())
  await seen('企业')
  act(() => branch('企业').click())
  expect(mock.mock.calls.some(([url]) => url.includes('won=true') && url.includes('industry=8') && url.includes('company=15'))).toBe(true)
  await seen('节日礼盒')
  expect(host.querySelector('nav[aria-label="资产目录"] a[href="/l/project"]')).not.toBeNull()
})

it('商品详情使用人工确认状态展示空标签', async () => {
  mockFetch(url => url.startsWith('/api/files') ? new Response(new Blob(['JPEG']), { headers: { 'Content-Type': 'image/jpeg' } }) :
    { ...brief, file_id: 72, product_url: domain + '/l/product', project, related: [],
      tags: [{ key: 'festival', label: '节日场景', value: '', confirmation_status: 'confirmed_unknown' }], free_text: '适合摆放' })
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: () => 'blob:test', revokeObjectURL: () => undefined }))
  mount('/products/55', <ProductPage />)
  await seen('已确认无法判断')
  expect(host.textContent).toContain('适合摆放')
})

for (const [kind, caption] of [['project', '已打开项目详情'], ['product', '已打开商品详情']] as const) {
  it(`永久链接导航到${caption}`, async () => {
    mockFetch(() => ({ kind, target_id: 42, status: 'active', url: domain + '/l/id' }))
    mount('/l/id', <AssetLinkPage />)
    await seen(caption)
  })
}

it.each(['/files/75', '/l/file'])('文件页 %s 有预览权限即可从实际文件开始二创', async path => {
  const fetcher = mockFetch(url => {
    if (url === '/api/l/file') return { kind: 'file', target_id: 75, project_id: 42, status: 'active', url: domain + '/l/file' }
    if (url.startsWith('/api/files/75/check')) return { ...file, id: 75, name: '杯.png', is_image: true, warning: null }
    if (url === '/api/remix/files/75/products') return [{ id: brief.id, display_name: brief.display_name, product_code: brief.product_code }]
    if (url === '/api/remix/sessions') return { id: 4 }
    return []
  })
  mount(path, <FeatureAvailability.Provider value={{ 'catalog.download': '暂停' }}>{path.startsWith('/l') ? <AssetLinkPage /> : <FilePage />}</FeatureAvailability.Provider>)
  await seen('基于此图二创')
  act(() => projectButton('基于此图二创')!.click())
  await seen('已打开二创工作区')
  expect(fetcher.mock.calls.some(([url]) => url === '/api/files/75/check?purpose=preview')).toBe(true)
  expect(fetcher.mock.calls.some(([url]) => url === '/api/remix/sessions?product_id=55&file_id=75')).toBe(true)
  expect(fetcher.mock.calls.some(([url]) => url.startsWith('/api/projects'))).toBe(false)
})

it.each([
  ['replaced', null, {}], ['active', '登记指纹已变更', {}], ['active', null, { 'catalog.remix': '暂停' }],
] as [string, string | null, Record<string, string>][])('历史、异常或功能关闭的文件详情跳过二创查询（%s / %s / %j）', async (status, warning, flags) => {
  const fetcher = mockFetch(() => ({ ...file, name: '主图.jpg', is_image: true, status, warning, url: '/api/files/72/download' }))
  mount('/files/72', <FeatureAvailability.Provider value={flags}><FilePage /></FeatureAvailability.Provider>)
  await seen('下载文件')
  expect(projectButton('基于此图二创')).toBeUndefined()
  expect(fetcher.mock.calls).toHaveLength(1)
})

it('文件链接展示作废警告和授权下载入口', async () => {
  mockFetch(url => url.startsWith('/api/l/') ? ({ kind: 'file', target_id: file.id, status: 'voided', url: domain + '/l/id' }) :
    { ...file, warning: null, status: 'voided', url: '/api/files/72/download?transfer=abcdefghijkl' })
  mount('/l/id', <AssetLinkPage />)
  await seen('该资产已作废')
  expect(host.textContent).toContain('下载文件')
})

it('已物理删除的链接只展示状态', async () => {
  const fetcher = mockFetch(() => ({ kind: 'file', target_id: 72, status: 'deleted' }))
  mount('/l/id', <AssetLinkPage />)
  await seen('该资产已物理删除')
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(host.textContent).not.toContain('下载文件')
})

it('项目记录可翻到较早的一页并返回', async () => {
  const newer = { id: 10, ts: '2026-11-18T12:00:00Z', user: '同事', action: '最近记录', result: '成功' }
  mockFetch(url => {
    if (url.includes('/logs?before_id=10')) return { total: 101, items: [{ ...newer, id: 9, action: '较早记录' }], next_before_id: null }
    if (url !== '/api/projects/42') return []
    return { project, products_list: [], folders: [], history: [], logs: [newer], log_total: 101, log_next_before_id: 10 }
  })
  mount('/projects/42', <ProjectPage />)
  await seen('操作记录（共 101 条）')
  const button = (text: string) => [...host.querySelectorAll('button')].find(node => node.textContent === text)!
  act(() => button('查看更早记录').click())
  await seen('较早记录')
  expect(button('查看更早记录')).toBeUndefined()
  act(() => button('上一页').click())
  await seen('最近记录')
})

it('关闭下载后历史图片仍可预览，历史 PDF 只显示文件信息', async () => {
  const history = ['终稿.pdf', '样图.JPG'].map((name, index) => ({ id: index + 1, file_id: index + 50,
    old_rel_path: name, new_rel_path: '历史/' + name, reason: '已替换', created_at: '2026-11-18', can_preview: index === 1 }))
  mockFetch(url => url === '/api/projects/42' ? { project, products_list: [], folders: [], history, logs: [] } : [])
  mount('/projects/42', <FeatureAvailability.Provider value={{ 'catalog.download': 'catalog.download' }}>
    <ProjectPage /></FeatureAvailability.Provider>)
  await seen('历史版本')
  const button = (value: string) => [...host.querySelectorAll('button')].find(node => node.textContent === value)!
  act(() => button('历史版本').click())
  act(() => button('样图.JPG').click())
  expect(button('预览图片')).toBeDefined()
  act(() => button('终稿.pdf').click())
  expect(host.textContent).toContain('已替换 · 终稿.pdf')
  expect(button('预览图片')).toBeUndefined()
})

it('仅暂停下载时仍能从文件详情复制链接', async () => {
  const row = { ...file, category: '01定稿文件' }
  mount('/projects/42', <FeatureAvailability.Provider value={{ 'catalog.download': 'catalog.download' }}>
    <FileDetails id={file.id} row={row} /></FeatureAvailability.Provider>)
  await seen('复制本机链接')
  expect(host.textContent).not.toContain('下载文件')
})

it('超过五百个文件会顺序分批，首批失败仍继续下一批', async () => {
  const batches: number[][] = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  vi.stubGlobal('fetch', async (url: string, options?: RequestInit) => {
    if (!url.endsWith('download-many')) return new Response(JSON.stringify({ status: 'sent' }))
    const ids = JSON.parse(options!.body as string).file_ids as number[]
    batches.push(ids)
    if (batches.length === 1) throw new Error('断网')
    return new Response(JSON.stringify([{ file_id: 501, url: '/api/files/501/download?transfer=abcdefghijkl' }]))
  })
  const report = vi.fn()
  const ids = Array.from({ length: 501 }, (_, i) => i + 1)
  await sequentialDownload(ids, report)
  expect(batches).toEqual([ids.slice(0, 500), [501]])
  const last = report.mock.lastCall![0]
  expect([last.total, last.sent, last.failed.length]).toEqual([501, 1, 500])
})

it('批量下载按后端发送状态逐个处理，保留独立失败原因', async () => {
  const marks: string[] = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) { marks.push(this.pathname) })
  mockFetch(url => {
    if (url === '/api/files/download-many') return [
      { file_id: 1, name: '一', url: '/api/files/1/download?transfer=abcdefghijkl' },
      { file_id: 2, name: '二', error: 'NAS 无权限' },
      { file_id: 3, name: '三', url: '/api/files/3/download?transfer=abcdefghijkl' },
    ]
    marks.push(url)
    return { status: 'sent' }
  })
  const report = vi.fn()
  await sequentialDownload([1, 2, 3], report)
  expect(marks).toEqual(['/api/files/1/download', '/api/files/1/downloads/abcdefghijkl',
    '/api/files/3/download', '/api/files/3/downloads/abcdefghijkl'])
  expect(report).toHaveBeenLastCalledWith(expect.objectContaining({ total: 3, sent: 2, failed: [{ name: '二', message: 'NAS 无权限' }] }))
})

it('项目可跨资料夹选择，下载所选或切换到商品页下载整个项目，一次只触发一个 ZIP', async () => {
  const nested = { ...file, id: 73, name: '印刷说明.ai', rel_path: '02设计方案/内页/印刷说明.ai' }
  const token = '123456789012345678901234'
  const calls: unknown[] = []
  const links: string[] = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    links.push(this.pathname)
  })
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url === '/api/download-bundles') {
      calls.push(JSON.parse(String(init.body)))
      return Response.json({ token, status: 'pending', total: 2 })
    }
    if (url === '/api/download-bundles/' + token + '/status') return Response.json({
      token, status: 'sent', total: 2, processed: 2,
    })
    if (url === '/api/catalog/tree') return Response.json([])
    if (url === '/api/projects/42/files') return Response.json([file, nested])
    return Response.json({ project, products_list: [brief], folders: [], logs: [], history: [] })
  }))
  mount('/projects/42', <ProjectPage />)
  await seen('02设计方案')
  const checkbox = (name: string) => host.querySelector<HTMLInputElement>(`input[aria-label="选择 ${name}"]`)!
  act(() => host.querySelector<HTMLInputElement>('input[aria-label="选择资料夹 02设计方案"]')!.click())
  expect(host.querySelector<HTMLInputElement>('input[aria-label="选择全部文件"]')?.indeterminate).toBe(true)
  act(() => projectButton('01定稿文件')!.click())
  act(() => checkbox(file.name).click())
  act(() => projectButton('下载所选文件（2）')!.click())
  await seen('已发送 ZIP')
  expect(calls).toEqual([{ kind: 'selection', project_id: 42, file_ids: [72, 73] }])
  act(() => projectButton('清空选择')!.click())
  expect(projectButton('下载所选文件')!.disabled).toBe(true)
  act(() => projectButton('商品资产')!.click())
  act(() => projectButton('下载整个项目')!.click())
  await seen('已发送 ZIP')
  expect(calls[1]).toEqual({ kind: 'project', project_id: 42 })
  expect(links).toEqual(Array(2).fill('/api/download-bundles/' + token))
})

it('关闭正式下载后不展示整项目、资料夹与多选入口', async () => {
  mockFetch(url => url === '/api/catalog/tree' ? [] : url.endsWith('/files') ? [file] :
    { project, products_list: [brief], folders: [], logs: [], history: [] })
  mount('/projects/42', <FeatureAvailability.Provider value={{ 'catalog.download': 'catalog.download' }}><ProjectPage /></FeatureAvailability.Provider>)
  await seen('01定稿文件')
  expect(host.textContent).not.toContain('下载整个项目')
  expect(host.textContent).not.toContain('下载所选文件')
  expect(host.querySelector('input[aria-label="选择资料夹 01定稿文件"]')).toBeNull()
})

it('项目文件夹的列表和缩略图仅在点预览后获取 PDF，关闭释放，遇到 NAS 变更先确认', async () => {
  const release = vi.fn()
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: vi.fn(() => 'blob:project'), revokeObjectURL: release }))
  const fetcher = mockFetch(url => {
    if (url === '/api/projects/42') return { project, products_list: [], folders: [], history: [], logs: [] }
    if (url === '/api/projects/42/files') return [file, { ...file, id: 74, name: '待处理.docx', can_preview: false, rel_path: '01定稿文件/待处理.docx' }]
    if (url.startsWith('/api/files/72/preview?')) return url.includes('allow_changed=false')
      ? Response.json({ code: 'content_changed', message: '文件已变化' }, { status: 409 })
      : new Response('%PDF-1.5', { headers: { 'Content-Type': 'application/pdf' } })
    return []
  })
  mount('/projects/42', <ProjectPage />)
  await seen('01定稿文件')
  act(() => projectButton('01定稿文件')!.click())
  await seen(file.name)
  expect(host.querySelector('button[aria-label="预览 待处理.docx"]')).toBeNull()
  const previewButton = () => host.querySelector<HTMLButtonElement>(`button[aria-label="预览 ${file.name}"]`)!
  expect(previewButton()).not.toBeNull()
  expect(fetcher.mock.calls.some(([url]) => url.includes('/preview'))).toBe(false)
  act(() => host.querySelector<HTMLButtonElement>('button[aria-label="缩略图视图"]')!.click())
  await act(async () => previewButton().click())
  const dialog = document.querySelector('dialog')!
  expect(dialog.querySelector('iframe')).toBeNull()
  expect(fetcher.mock.calls.some(([url]) => url.includes('allow_changed=true'))).toBe(false)
  await act(async () => [...dialog.querySelectorAll('button')].find(el => el.textContent === '查看当前 NAS 文件')!.click())
  expect(dialog.querySelector('iframe')?.getAttribute('src')).toBe('blob:project')
  expect(dialog.querySelector('a[target="_blank"]')?.getAttribute('href')).toBe('blob:project')
  expect(dialog.querySelector('a[href*="original=true"]')).toBeNull()
  expect(host.textContent).not.toContain('文件详情')
  act(() => [...dialog.querySelectorAll('button')].find(el => el.textContent === '关闭')!.click())
  expect(release).toHaveBeenCalledWith('blob:project')
  expect(document.querySelector('iframe')).toBeNull()
})

it.each(['/files/72', '/l/file'])('下载暂停时 %s 可以预览 Office 转换件，不触发原文件下载和二创', async path => {
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: vi.fn(() => 'blob:pdf'), revokeObjectURL: vi.fn() }))
  const fetcher = mockFetch(url => {
    if (url === '/api/l/file') return { kind: 'file', target_id: 72, project_id: 42, status: 'active', url: file.link_url }
    if (url === '/api/files/72/check?purpose=preview') return { ...file, name: '企业提案.PPTX', can_preview: true, warning: null }
    if (url.startsWith('/api/files/72/preview?')) return new Response('%PDF-1.7', { headers: { 'Content-Type': 'application/pdf' } })
    return []
  })
  mount(path, <FeatureAvailability.Provider value={{ 'catalog.download': '暂停' }}>{path.startsWith('/l') ? <AssetLinkPage /> : <FilePage />}</FeatureAvailability.Provider>)
  await seen('预览文档')
  await act(async () => projectButton('预览文档')!.click())
  expect(host.querySelector('iframe')?.title).toBe('企业提案.PPTX PDF 预览')
  expect(host.textContent).toContain('版式可能与原文件略有差异')
  expect(fetcher.mock.calls.some(([url]) => url.includes('/download') || url.includes('/remix'))).toBe(false)
  act(() => projectButton('关闭预览')!.click())
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:pdf')
})

it('原始 PDF 在下载暂停时不发出预览请求', async () => {
  const get = mockFetch(() => ({ ...file, can_preview: true }))
  mount('/files/72', <FeatureAvailability.Provider value={{ 'catalog.download': '暂停' }}><FilePage /></FeatureAvailability.Provider>)
  await seen('原始 PDF 预览需开启下载权限')
  expect(projectButton('预览文档')).toBeUndefined()
  expect(get).toHaveBeenCalledTimes(1)
})

it('资料动图使用静态预览，不显示二创或原图入口', async () => {
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: vi.fn(() => 'blob:image'), revokeObjectURL: vi.fn() }))
  const get = mockFetch(url => url.includes('/check')
    ? { ...file, name: '宣传.GIF', is_image: true, can_preview: true }
    : new Response('JPEG', { headers: { 'Content-Type': 'image/jpeg' } }))
  mount('/files/72', <FeatureAvailability.Provider value={{}}><FilePage /></FeatureAvailability.Provider>)
  await seen('预览图片')
  await act(async () => projectButton('预览图片')!.click())
  expect(host.querySelector('img')?.getAttribute('src')).toBe('blob:image')
  expect(host.textContent).toContain('仅展示首帧')
  expect(host.textContent).not.toContain('打开原图')
  expect(get.mock.calls.some(([url]) => url.startsWith('/api/remix'))).toBe(false)
})

it('预览接口返回意外 HTML 时不内嵌内容或创建新窗口链接', async () => {
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: vi.fn(), revokeObjectURL: vi.fn() }))
  mockFetch(url => url.includes('/check') ? { ...file, can_preview: true } :
    new Response('<html>登录超时</html>', { headers: { 'Content-Type': 'text/html' } }))
  mount('/files/72', <FilePage />)
  await seen('预览文档')
  await act(async () => projectButton('预览文档')!.click())
  expect(host.textContent).toContain('文件预览格式异常')
  expect(URL.createObjectURL).not.toHaveBeenCalled()
  expect(host.querySelector('iframe')).toBeNull()
})
