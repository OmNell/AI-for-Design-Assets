// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import { categoryLabel, type ProjectCategory } from '../lib/projectCategory'
import { UploadPage } from './UploadPage'

const project = 'P2026-0001-企业-项目'
const precheck = { project_code: 'P2026-0001', company_name: '企业', project_name: '项目', code_status: 'new', issues: [] }
let host: HTMLDivElement
let root: Root
let query: QueryClient

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
  HTMLDialogElement.prototype.close ??= function () { this.open = false }
  query = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(() => {
  act(() => root.unmount())
  query.clear()
  host.remove()
  sessionStorage.clear()
  useAuthStore.getState().clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

function button(text: string): HTMLButtonElement | undefined {
  return [...host.querySelectorAll('button')].find(element => element.textContent?.trim() === text)
}

async function draw() {
  act(() => root.render(<QueryClientProvider client={query}><MemoryRouter><UploadPage /></MemoryRouter></QueryClientProvider>))
  await act(async () => host.querySelector<HTMLInputElement>('input[type="radio"]')!.click())
}

function mainImages(count: number) {
  return Array.from({ length: count }, (_, i) => ({
    id: i + 1, rel_path: `单品/样品${i}.jpg`, size: 6, bytes_received: 6,
    upload_status: 'done', fingerprint: 'image-' + i, thumb_status: 'pending', thumb_error: null,
  }))
}

async function openBatch() {
  await act(async () => root.render(<QueryClientProvider client={query}>
    <MemoryRouter initialEntries={['/upload?resume=2']}><UploadPage /></MemoryRouter>
  </QueryClientProvider>))
}

it('上传中 50 张等待生成的主图在 10 秒内不发出缩略图或状态查询', async () => {
  vi.useFakeTimers()
  const files = [...mainImages(50), { id: 51, rel_path: '文件.pdf', size: 10, bytes_received: 4, upload_status: 'partial' }]
  const fetcher = vi.fn(async (url: string) => url === '/api/batches/2'
    ? Response.json({ id: 2, status: '上传中', files })
    : Response.json({ detail: { retryable: true } }, { status: 404 }))
  vi.stubGlobal('fetch', fetcher)
  try {
    await openBatch()
    expect(host.textContent).toContain('样品0.jpg')
    expect(host.textContent).toContain('已完成 · 6 B / 6 B')
    expect(host.textContent).toContain('上传中 · 4 B / 10 B')
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(fetcher.mock.calls.length - 1).toBe(0)
  } finally { vi.useRealTimers() }
})

it('上传中已就绪的图可直接读取，缓存正在重建时不逐图轮询', async () => {
  const files = mainImages(3)
  files[0].thumb_status = 'done'
  const fetcher = vi.fn(async (url: string) => url === '/api/batches/2'
    ? Response.json({ id: 2, status: '上传中', files })
    : Response.json({ code: 'thumbnail_pending', detail: { retryable: true } }, { status: 404 }))
  vi.stubGlobal('fetch', fetcher)
  vi.useFakeTimers()
  try {
    await openBatch()
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/batches/2', '/api/batches/2/thumbs/1/300'])
    expect(host.textContent).toContain('缩略图等待生成')
  } finally { vi.useRealTimers() }
})

it('已暂存后每批查询一次，2、5、10、15 秒退避，按需取图，失败不循环', async () => {
  vi.useFakeTimers()
  const files = mainImages(100)
  let polls = 0
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/batches/2') return Response.json({ id: 2, status: '已暂存', files })
    if (url === '/api/batches/2/thumbnail-status') {
      polls++
      return Response.json({ files: files.map(({ id }) => ({ id, thumb_status: polls < 4 ? 'pending' :
        id === 1 || id === 100 ? 'done' : 'failed', thumb_error: '图片损坏' })) })
    }
    return Response.json({ detail: { retryable: false } }, { status: 404 })
  })
  vi.stubGlobal('fetch', fetcher)
  try {
    await openBatch()
    expect(host.textContent).not.toContain('样品99.jpg')
    for (const delay of [2000, 5000, 10000, 15000]) {
      const before = polls
      await act(async () => { await vi.advanceTimersByTimeAsync(delay - 1) })
      expect(polls).toBe(before)
      await act(async () => { await vi.advanceTimersByTimeAsync(1) })
      expect(polls).toBe(before + 1)
    }
    const images = () => fetcher.mock.calls.map(([path]) => path).filter(path => path.includes('/thumbs/'))
    expect(images()).toEqual(['/api/batches/2/thumbs/1/300'])
    expect(host.textContent).toContain('图片损坏')
    await act(async () => button('下一页')!.click())
    expect(host.textContent).toContain('样品99.jpg')
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(images()).toEqual(['/api/batches/2/thumbs/1/300', '/api/batches/2/thumbs/100/300'])
    expect(polls).toBe(4)
  } finally { vi.useRealTimers() }
})

it('隐藏页面中止在途状态请求，回到前台再查询，卸载后没有残留轮询', async () => {
  vi.useFakeTimers()
  const visibility = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  const states = vi.fn((_signal: AbortSignal) => new Promise<Response>(() => undefined))
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => url === '/api/batches/2'
    ? Response.json({ id: 2, status: '已暂存', files: mainImages(2) })
    : states(options.signal!))
  try {
    await openBatch()
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    const hide = (hidden: boolean) => {
      visibility.mockReturnValue(hidden)
      document.dispatchEvent(new Event('visibilitychange'))
    }
    hide(true)
    expect(states.mock.calls[0][0].aborted).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(states).toHaveBeenCalledTimes(1)
    hide(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(states).toHaveBeenCalledTimes(2)
    await act(async () => root.render(null))
    expect(states.mock.calls[1][0].aborted).toBe(true)
    query.clear()
    expect(vi.getTimerCount()).toBe(0)
  } finally { vi.useRealTimers() }
})

it('已暂存但批量状态服务持续异常时有界重试，保留填写入口', async () => {
  vi.useFakeTimers()
  const fetcher = vi.fn(async (url: string) => url === '/api/batches/2'
    ? Response.json({ id: 2, status: '已暂存', files: mainImages(20) })
    : Response.json({}, { status: 503 }))
  vi.stubGlobal('fetch', fetcher)
  try {
    await openBatch()
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(fetcher.mock.calls.slice(1)).toEqual(Array(3).fill(['/api/batches/2/thumbnail-status',
      expect.objectContaining({ credentials: 'same-origin' })]))
    expect(host.querySelector('a[href="/batches/2/pre-descriptions"]')).toBeTruthy()
  } finally { vi.useRealTimers() }
})

it('文件夹经浏览器授权后立即显示读取状态，预检前保留空目录', async () => {
  let supplyFile!: (value: File) => void
  let supplyPrecheck!: (value: Response) => void
  const preview = vi.fn(() => new Promise<Response>(resolve => { supplyPrecheck = resolve }))
  vi.stubGlobal('fetch', preview)
  const picker = vi.fn(function (this: Window, mode) {
    expect(this).toBe(window)
    expect(mode).toEqual({ mode: 'read' })
    return Promise.resolve({
      name: project, kind: 'directory',
      async *values() {
        yield { kind: 'directory', name: '空目录', async *values() { /* 空目录也进入清单。 */ } }
        yield { kind: 'file', name: '说明.txt', getFile: () => new Promise<File>(resolve => { supplyFile = resolve }) }
      },
    })
  })
  vi.stubGlobal('showDirectoryPicker', picker)
  await draw()
  await act(async () => button('选择文件夹')!.click())
  expect(host.textContent).toContain('正在读取文件夹')
  expect(button('选择文件夹')?.disabled).toBe(true)
  expect(preview).not.toHaveBeenCalled()
  await act(async () => supplyFile(new File(['文本'], '说明.txt')))
  expect(host.textContent).toContain('正在预检文件夹')
  expect(preview).toHaveBeenCalledOnce()
  const [url, options] = preview.mock.calls[0] as unknown as [string, RequestInit]
  expect(url).toBe('/api/batches/precheck')
  expect(JSON.parse(String(options.body)).files).toEqual(expect.arrayContaining([
    expect.objectContaining({ rel_path: '空目录', is_dir: true }),
    expect.objectContaining({ rel_path: '说明.txt', is_dir: false }),
  ]))
  await act(async () => supplyPrecheck(Response.json(precheck)))
  expect(host.textContent).toContain('预检结果')
  expect(host.textContent).not.toContain('正在预检文件夹')
})

async function selectUploadDirectory(won: ProjectCategory = true, name = project) {
  vi.stubGlobal('showDirectoryPicker', vi.fn(async () => ({
    kind: 'directory',
    name,
    async *values() {
      yield {
        kind: 'directory', name: '单品',
        async *values() {
          yield { kind: 'file', name: '主图.jpg', getFile: async () => new File(['图片'], '主图.jpg', { lastModified: 1700000000000 }) }
        },
      }
    },
  })))

  await draw()
  if (won !== true) await act(async () => host.querySelector<HTMLInputElement>(`input[name="won"][value="${won}"]`)!.click())
  await act(async () => button('选择文件夹')!.click())
  await act(async () => host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]').forEach(input => input.click()))
}

async function openUploadConfirmation(won: ProjectCategory = true) {
  await selectUploadDirectory(won)
  await act(async () => button('开始上传')!.click())
}

it.each([project, 'P2026-0001_企业_项目'])('预检展示三段名称，兼容下划线并保持本地文件夹原名 %s', async folder => {
  const fetcher = vi.fn(async (_url: string, _options: RequestInit) => Response.json(precheck))
  vi.stubGlobal('fetch', fetcher)
  await selectUploadDirectory(true, folder)
  expect(host.textContent).toContain('立项编号-企业名称-项目名称')
  expect([...host.querySelectorAll('dl dd')].map(item => item.textContent)).toEqual(['P2026-0001', '企业', '项目'])
  expect(host.textContent?.includes('下划线改为短横线')).toBe(folder.includes('_'))
  expect(JSON.parse(String(fetcher.mock.calls[0][1].body)).folder_name).toBe(folder)
  expect(button('开始上传')?.disabled).toBe(false)
})

it('旧名称转换会改变企业时，显示服务端提示并阻止继续上传', async () => {
  const folder = 'P2026-0001_企业-分部_项目'
  const message = '旧目录名中的短横线会改变编号或企业'
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ...precheck, company_name: '企业-分部',
    issues: [{ rule_code: 'P01', level: 'block', path: folder, message }] })))
  await selectUploadDirectory(true, folder)
  expect(host.textContent).toContain(message)
  expect(host.textContent).not.toContain('下划线改为短横线')
  expect(button('开始上传')).toBeUndefined()
})

it.each(['AbortError', 'NotAllowedError', 'SecurityError'])('选择器返回 %s 时显示提示，可用普通选择继续', async (name) => {
  vi.stubGlobal('showDirectoryPicker', vi.fn().mockRejectedValue(new DOMException('不可读取', name)))
  const fetchMock = vi.fn(async () => Response.json(precheck))
  vi.stubGlobal('fetch', fetchMock)
  await draw()
  await act(async () => button('选择文件夹')!.click())
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('浏览器未能读取这个文件夹')
  expect(fetchMock).not.toHaveBeenCalled()
  const input = host.querySelector<HTMLInputElement>('input[webkitdirectory]')!
  const file = new File(['内容'], '资料.txt')
  Object.defineProperty(file, 'webkitRelativePath', { value: project + '/资料.txt' })
  const native = vi.spyOn(input, 'click').mockImplementation(() => {
    Object.defineProperty(input, 'files', { value: [file], configurable: true })
    input.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await act(async () => button('使用普通选择')!.click())
  expect(native).toHaveBeenCalledOnce()
  expect(fetchMock).toHaveBeenCalledOnce()
  expect(host.textContent).toContain('预检结果')
  expect(host.textContent).toContain('无法列出空目录')
})

it('普通选择完成但没收到文件时显示提示并允许重选', async () => {
  vi.stubGlobal('showDirectoryPicker', undefined)
  const fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  await draw()
  const input = host.querySelector<HTMLInputElement>('input[webkitdirectory]')!
  vi.spyOn(input, 'click').mockImplementation(() => {
    input.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await act(async () => button('选择文件夹')!.click())
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('空目录请使用拖入方式')
  expect(fetchMock).not.toHaveBeenCalled()
  expect(button('选择文件夹')?.disabled).toBe(false)
})

it('普通选择窗口关闭且未返回文件时清除等待状态', async () => {
  vi.stubGlobal('showDirectoryPicker', undefined)
  await draw()
  const input = host.querySelector<HTMLInputElement>('input[webkitdirectory]')!
  vi.spyOn(input, 'click').mockImplementation(() => undefined)
  await act(async () => button('选择文件夹')!.click())
  expect(host.querySelector('[role="status"]')?.textContent).toContain('请在浏览器对话框中确认')
  await act(async () => input.dispatchEvent(new Event('cancel', { bubbles: true })))
  expect(host.querySelector('[role="status"]')).toBeNull()
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('可以重新选择或直接拖入')
})

it.each([
  { won: true, path: '01已中标项目/02酒业/07企业' },
  { won: false, path: '02未中标项目/02酒业/07企业' },
  { won: 'paused' as const, path: '03暂停项目/02酒业/07企业' },
  { won: 'self_developed' as const, path: '04自研项目/02酒业/07企业' },
  { won: true, path: null },
])('确认上传显示与项目分类对应的归档建议（$path）', async ({ won, path }) => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    ...precheck,
    won_path: path ? '01已中标项目/02酒业/07企业' : null,
    paused_path: path ? '03暂停项目/02酒业/07企业' : null,
    self_developed_path: path ? '04自研项目/02酒业/07企业' : null,
    lost_path: path ? '02未中标项目/02酒业/07企业' : null,
  })))
  await openUploadConfirmation(won)
  expect(document.querySelector('dialog[open]')?.textContent).toContain(
    categoryLabel(won) + ' · ' + (path ?? '位置待定'),
  )
})

it('显示跨项目等待原因，取消排队后保留进度且不传分片', async () => {
  const waiting = { id: 2, batch_no: 'B02', project_code: 'P2026-0001', folder_name: project,
    status: '上传中', queued: true, queue_ahead: 2, queue_reason: '向量化', upload_token: 'token', chunk_bytes: 8,
    parallel_files: 1, files: [{ id: 3, rel_path: '单品/主图.jpg', size: 6, bytes_received: 0, upload_status: 'pending' }] }
  const fetcher = vi.fn(async (path: string) => {
    if (path === '/api/batches/precheck') return Response.json(precheck)
    if (path === '/api/batches') return Response.json(waiting)
    if (path === '/api/batches/2/pause') return Response.json({ ...waiting, status: '上传中断', queued: false, upload_token: null })
    throw new Error('不应发送分片')
  })
  vi.stubGlobal('fetch', fetcher)
  await openUploadConfirmation()
  vi.useFakeTimers()
  try {
    await act(async () => document.querySelector<HTMLButtonElement>('dialog[open] button')!.click())
    expect(host.textContent).toContain('前方还有 2 个任务')
    expect(host.textContent).toContain('服务器正在处理向量化')
    expect(host.textContent).not.toContain('预计剩余')
    await act(async () => button('取消排队')!.click())
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(host.textContent).toContain('上传中断')
    expect(button('重新拖入继续')).toBeDefined()
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/batches/precheck', '/api/batches', '/api/batches/2/pause'])
  } finally {
    vi.useRealTimers()
  }
})

it('新项目按上一次完成的实际传输速度预估耗时', async () => {
  const file = { id: 3, rel_path: '单品/主图.jpg', size: 6, bytes_received: 0, upload_status: 'pending',
    thumb_status: null, thumb_error: null }
  const batch = { id: 2, batch_no: 'B02', project_code: 'P2026-0001', folder_name: project,
    status: '上传中', queued: false, upload_token: 'token', chunk_bytes: 8, parallel_files: 1, files: [file] }
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/api/batches/precheck') return Response.json(precheck)
    if (path === '/api/batches') return Response.json(batch)
    if (path === '/api/batches/2/files/3/chunks/0') return Response.json({ bytes_received: 6 })
    if (path === '/api/batches/2/files/3/complete?compact=true') return Response.json({
      ...batch, status: '已暂存', upload_token: null, files: [{ ...file, bytes_received: 6, upload_status: 'done' }],
    })
    throw new Error('未预期的接口请求')
  }))

  await openUploadConfirmation()
  expect(document.querySelector('dialog[open]')?.textContent).toContain('开始传输后将按实际速度估算剩余时间')
  await act(async () => document.querySelector<HTMLButtonElement>('dialog[open] button')!.click())
  expect(host.textContent).toContain('已暂存')
  act(() => root.unmount())
  root = createRoot(host)

  await openUploadConfirmation()
  expect(document.querySelector('dialog[open]')?.textContent).toMatch(/按上次传输速度预计约 \d+ 秒/)
})

it.each([
  { raw: '茅台文旅华东分部', automatic: null, mode: '建议', expected: 9 },
  { raw: '设计一部', automatic: null, mode: '搜索', expected: 8 },
  { raw: '设计一部', automatic: null, mode: '暂不指定', expected: null },
  { raw: '茅台文旅', automatic: 9, mode: '自动', expected: 9 },
  { raw: '茅台文旅', automatic: 9, mode: '取消归属', expected: null },
])('上传时核对文件夹原名、归属和归档路径（$mode）', async ({ raw, automatic, mode, expected }) => {
  const folder = 'P2026-0001_' + raw + '_项目'
  const tree = [{ won: true, folder: '01已中标项目', industries: [{ id: 1, name: '酒业', folder: '01酒业', companies: [
    { id: 9, name: '茅台', folder: '02茅台', aliases: ['茅台文旅'] },
    { id: 8, name: '松岚酒造', folder: '03松岚酒造', aliases: ['松岚文创'] },
  ] }] }]
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/catalog/tree') return Response.json(tree)
    if (url === '/api/batches/precheck') return Response.json({ ...precheck, company_name: raw, company_id: automatic,
      won_path: automatic ? '01已中标项目/01酒业/02茅台' : null })
    if (url === '/api/batches') return Response.json({ id: 1, batch_no: 'B1', folder_name: folder, status: '已暂存', files: [] })
    throw new Error('未预期的接口请求')
  })
  vi.stubGlobal('fetch', fetcher)
  await selectUploadDirectory(true, folder)
  const selector = host.querySelector<HTMLSelectElement>('select[aria-label="归属企业"]')!
  expect(selector.value).toBe(automatic?.toString() ?? '')
  if (mode === '建议') await act(async () => button('酒业 / 茅台')!.click())
  if (mode === '搜索') {
    const input = host.querySelector<HTMLInputElement>('input[aria-label="搜索归属企业"]')!
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '松岚文创')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    expect([...selector.options].map(option => option.value)).toEqual(['', '8'])
  }
  if (mode === '搜索' || mode === '取消归属') await act(async () => {
    selector.value = expected?.toString() ?? ''
    selector.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await act(async () => button('开始上传')!.click())
  const dialog = document.querySelector('dialog[open]')!
  expect(dialog.textContent).toContain('文件夹中的名称：' + raw)
  expect(dialog.textContent).toContain(expected ? '01已中标项目/01酒业/' + (expected === 9 ? '02茅台' : '03松岚酒造') : '位置待定')
  await act(async () => dialog.querySelector('button')!.click())
  const request = fetcher.mock.calls.find(([url]) => url === '/api/batches') as unknown as [string, RequestInit]
  const body = JSON.parse(String(request[1].body))
  expect(body.folder_name).toBe(folder)
  if (mode === '暂不指定') expect(body).not.toHaveProperty('company_id')
  else expect(body.company_id).toBe(expected)
})

it('上传途中可以另开对照表补录企业，刷新后直接选择并预览最新归档路径', async () => {
  const company = { id: 3, name: '青禾食品', folder: '01青禾食品' }
  let added = false
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/catalog/tree') return Response.json([{ won: true, folder: '01已中标项目', industries:
      added ? [{ id: 2, name: '食品', folder: '02食品', companies: [company] }] : [] }])
    if (url === '/api/batches/precheck') return Response.json({ ...precheck, company_id: null })
    throw new Error('未预期的接口请求')
  })
  vi.stubGlobal('fetch', fetcher)
  await selectUploadDirectory()
  expect(host.querySelector('a[href="/company-map"]')?.getAttribute('target')).toBe('_blank')
  added = true
  await act(async () => { button('刷新目录')!.click(); await new Promise(resolve => setTimeout(resolve, 15)) })
  const selector = host.querySelector<HTMLSelectElement>('select[aria-label="归属企业"]')!
  expect(selector.textContent).toContain('青禾食品')
  act(() => { selector.value = '3'; selector.dispatchEvent(new Event('change', { bubbles: true })) })
  await act(async () => button('开始上传')!.click())
  expect(document.querySelector('dialog[open]')?.textContent).toContain('01已中标项目/02食品/01青禾食品')
  expect(fetcher.mock.calls.filter(([url]) => url === '/api/batches/precheck')).toHaveLength(1)
})

it('历史编号建批回执丢失后刷新重试找回原批次，核对续传差异后才开始传输', async () => {
  useAuthStore.getState().setUser({ id: 1, username: 'tester', display_name: null, roles: ['uploader'], enabled: true })
  const folder = 'H_企业_旧设计'
  const record = { id: 41, batch_no: 'B41', status: '上传中断', project_code: 'H2018-0001',
    folder_name: 'H2018-0001_企业_旧设计', won: true, queued: false, upload_token: null, files: [], directories: [] }
  const keys: string[] = []
  const resumed: Array<{ accept_changes: boolean; confirmed_differences?: unknown; prefixes: unknown }> = []
  const diffs = { changed: ['单品/主图.jpg'], added: [], missing: [], directories: [] }
  vi.stubGlobal('fetch', vi.fn(async (path: string, options: RequestInit) => {
    if (path === '/api/batches/precheck') return Response.json({ ...precheck, project_code: 'H', code_status: 'need_h_code' })
    if (path === '/api/batches') {
      keys.push(new Headers(options.headers).get('Idempotency-Key')!)
      if (keys.length === 1) throw new TypeError('lost')
      return Response.json(keys.length === 2 ? record : { ...record, id: 42, status: '待初审' })
    }
    if (path === '/api/batches/41') return Response.json(record)
    if (path === '/api/batches/41/resume') {
      const body = JSON.parse(String(options.body))
      resumed.push(body)
      return Response.json(body.accept_changes ? { ...record, status: '已暂存' } : { ...record, differences: diffs })
    }
    throw new Error('未预期的接口')
  }))
  async function until(check: () => boolean) {
    for (let i = 0; i < 100; i++) {
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)) })
      if (check()) return
    }
    throw new Error('历史项目没有到达预期状态')
  }
  async function confirm() {
    await selectUploadDirectory(true, folder)
    const input = host.querySelector<HTMLInputElement>('input[type="number"]')!
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '2018')
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => button('开始上传')!.click())
    await act(async () => document.querySelector<HTMLButtonElement>('dialog[open] button')!.click())
  }
  await confirm()
  await until(() => document.querySelector('dialog[open]')?.textContent?.includes('尚未收到历史项目的建批回执') === true)
  act(() => root.unmount()); root = createRoot(host)
  await confirm()
  await until(() => !!button('确认差异，变化文件重新上传'))
  expect(keys).toHaveLength(2)
  expect(keys[0]).toMatch(/^[0-9a-f]{32}$/)
  expect(keys[1]).toBe(keys[0])
  expect(resumed).toHaveLength(1)
  expect(resumed[0]).toMatchObject({ accept_changes: false, prefixes: {} })
  await act(async () => button('确认差异，变化文件重新上传')!.click())
  await until(() => host.textContent!.includes('已到达临时区'))
  expect(resumed[1]).toMatchObject({ accept_changes: true, confirmed_differences: diffs })
  expect(keys).toHaveLength(2)
  act(() => root.unmount()); root = createRoot(host)
  await confirm()
  await until(() => keys.length === 3)
  expect(keys[2]).not.toBe(keys[0])
  expect(resumed).toHaveLength(2)
})
