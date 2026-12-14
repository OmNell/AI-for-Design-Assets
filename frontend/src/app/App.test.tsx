// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { App } from './App'
import { useAuthStore } from '../stores/auth'
import type { Role } from '../api/types'

let root: Root
let host: HTMLDivElement
let roles: Role[]
let logged: boolean
let canManage: boolean
let paused: Record<string, string>
let mode: 'dev' | 'prod'
const response = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status })
const settle = async () => { await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) }) }
async function until(condition: () => boolean) {
  for (let index = 0; index < 50; index++) { await settle(); if (condition()) return }
  throw new Error('界面未在预期时间内完成更新')
}
beforeEach(() => {
  localStorage.clear()
  roles = ['uploader']; logged = false; canManage = false; paused = {}; mode = 'dev'
  useAuthStore.setState({ user: null, initialized: false, notice: '' })
  window.history.replaceState({}, '', '/admin/roles')
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', { configurable: true, value: function (this: HTMLDialogElement) { this.open = true } })
  Object.defineProperty(HTMLDialogElement.prototype, 'close', { configurable: true, value: function (this: HTMLDialogElement) { this.open = false } })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.startsWith('/api/projects?')) return response({ items: [], total: 0, page: 1, page_size: 20 })
    if (url === '/api/company-map') return response({ revision: 'rev1', industries: [{ id: 1, name: '家居', seq: 1 }], companies: [] })
    if (url === '/api/features') return response(paused)
    if (url === '/api/batches/5') return response({ id: 5, batch_no: 'B5', folder_name: '在途资料', status: '上传中断', won: false, files: [], directories: [] })
    if (url === '/api/health') return response({ version: '0.1.0', mode, database_available: true })
    if (url === '/api/auth/logout') { logged = false; return response({ message: '已退出登录' }) }
    if (url === '/api/auth/me') return logged ? response({ id: 1, username: 'demo', display_name: null, roles, enabled: true, can_manage_features: canManage }) : response({ code: 'login_required', message: '请先登录' }, 401)
    return response([])
  }))
  host = document.createElement('div'); document.body.append(host); root = createRoot(host)
})
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it.each(['/files/207', '/l/example'])('仅暂停下载时 %s 仍可预览', async path => {
  logged = true
  paused = { 'catalog.download': 'catalog.download' }
  window.history.replaceState({}, '', path)
  const originalFetch = fetch
  const fetcher = vi.fn((url: string, options?: RequestInit) => {
    if (url === '/api/l/example') return Promise.resolve(response({
      kind: 'file', target_id: 207, project_id: 1, url: '/l/example', status: 'active',
    }))
    if (url === '/api/files/207/check?purpose=preview') return Promise.resolve(response({
      id: 207, name: '旧稿.jpg', size: 2048, status: 'active', is_image: true, warning: null, url: '/api/files/207/preview',
    }))
    return originalFetch(url, options)
  })
  vi.stubGlobal('fetch', fetcher)
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('旧稿.jpg'))
  const preview = [...host.querySelectorAll('button')].find(node => node.textContent === '预览图片')
  expect(preview).toBeDefined()
  expect(host.textContent).not.toContain('下载文件')
  expect(host.textContent).toContain('正在建设中')
  act(() => preview?.click())
  await until(() => fetcher.mock.calls.some(([url]) => url.startsWith('/api/files/207/preview?')))
})

it('未登录访问深层路径跳登录页', async () => {
  act(() => root.render(<App />)); await settle()
  expect(window.location.pathname).toBe('/login')
  expect(host.textContent).toContain('登录工作台')
  expect(host.querySelector('input[type="password"]')).not.toBeNull()
})

it.each([
  [false, '/login', '00'],
  [true, '/upload', '01'],
  [true, '/company-map', '06'],
] as const)('帮助菜单在 %s / %s 保留当前页面并定位课程', async (signedIn, path, course) => {
  logged = signedIn
  window.history.replaceState({}, '', path)
  act(() => root.render(<App />))
  const selector = 'button[aria-label="帮助"]'
  await until(() => !!host.querySelector(selector))
  const trigger = host.querySelector<HTMLButtonElement>(selector)!
  act(() => trigger.click())
  expect(trigger.getAttribute('aria-expanded')).toBe('true')
  for (const [title, url] of [['操作手册', '/help/?view=manual'], ['视频教学', '/help/?lesson=' + course]]) {
    const link = host.querySelector<HTMLAnchorElement>('a[aria-label="' + title + '"]')!
    expect(link.getAttribute('href')).toBe(url)
    expect(link.target).toBe('_blank')
    expect(link.rel).toContain('noopener')
  }
  act(() => trigger.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })))
  expect(trigger.getAttribute('aria-expanded')).toBe('false')
  expect(window.location.pathname).toBe(path)
})

it('未登录打开项目永久链接，登录后回到原项目', async () => {
  window.history.replaceState({}, '', '/l/project-token')
  const originalFetch = fetch
  const fetcher = vi.fn((url: string, options?: RequestInit) => {
    if (url === '/api/auth/login') return Promise.resolve(response({ id: 1, username: 'demo', display_name: null, roles, enabled: true }))
    if (url === '/api/l/project-token') return Promise.resolve(response({ kind: 'project', target_id: 42, status: 'active' }))
    if (url === '/api/projects/42') return Promise.resolve(response({
      project: { id: 42, project_code: 'P001', project_name: '测试项目', status: 'active' },
      products_list: [], folders: [], history: [], logs: [],
    }))
    return originalFetch(url, options)
  })
  vi.stubGlobal('fetch', fetcher)
  act(() => root.render(<App />))
  await until(() => window.location.pathname === '/login')
  act(() => {
    for (const [name, value] of [['username', 'demo'], ['password', 'test-password']]) {
      const input = host.querySelector<HTMLInputElement>(`input[name="${name}"]`)!
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
      input.dispatchEvent(new Event('input', { bubbles: true }))
    }
    host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
  })
  await until(() => host.querySelector('h1')?.textContent === '测试项目')
  expect(window.location.pathname).toBe('/projects/42')
  expect(fetcher.mock.calls.some(([url]) => url === '/api/l/project-token')).toBe(true)
})

it.each<[Role[], string]>([
  [['uploader', 'first_reviewer'], '/'],
  [['first_reviewer'], '/search'],
  [['admin'], '/search'],
])('登录后按上传角色选择默认入口（%j）', async (assigned, destination) => {
  roles = assigned; logged = true
  window.history.replaceState({}, '', '/login')
  act(() => root.render(<App />))
  await until(() => window.location.pathname === destination)
})

it('上传人导航不显示管理、审核，退出后深层页面回到登录', async () => {
  logged = true; window.history.replaceState({}, '', '/')
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('nav a[href="/upload"]'))
  const labels = [...host.querySelectorAll('nav a')].map(node => node.textContent)
  expect(labels).toContain('资产入库'); expect(labels).not.toContain('管理'); expect(labels).not.toContain('待初审')
  const exit = [...host.querySelectorAll('button')].find(node => node.textContent === '退出')!
  await act(async () => exit.click()); await settle()
  expect(window.location.pathname).toBe('/login')
  expect(useAuthStore.getState().user).toBeNull()
})
it('开发模式的组件样例支持通过弹窗和关闭按钮检查键盘焦点', async () => {
  logged = true; window.history.replaceState({}, '', '/components')
  act(() => root.render(<App />)); await until(() => host.textContent!.includes('组件样例'))
  const open = [...host.querySelectorAll('button')].find(node => node.textContent === '打开弹窗')
  expect(open).toBeDefined()
  open?.focus()
  act(() => open?.click())
  expect(document.querySelector('dialog')?.open).toBe(true)
  const close = document.querySelector('dialog button')
  act(() => (close as HTMLButtonElement).click())
  expect(document.querySelector('dialog')).toBeNull()
  expect(document.activeElement).toBe(open)
})
it('生产模式不显示组件入口且直接访问也重定向首页', async () => {
  logged = true; mode = 'prod'; window.history.replaceState({}, '', '/components')
  act(() => root.render(<App />)); await until(() => window.location.pathname === '/')
  expect(window.location.pathname).toBe('/')
  expect([...host.querySelectorAll('nav a')].map(node => node.textContent)).not.toContain('组件样例')
})

it('会话失效后换账号，不展示前一个账号缓存的批次详情', async () => {
  logged = true; window.history.replaceState({}, '', '/batches/1')
  const originalFetch = fetch
  let batchReads = 0
  vi.stubGlobal('fetch', vi.fn((url: string, options: RequestInit) => {
    if (url === '/api/batches/1') {
      batchReads++
      if (batchReads === 1) return Promise.resolve(response({ id: 1, batch_no: 'B1', folder_name: '前一账号的私有批次', status: '待核对', files: [], products: [], uploader_id: 1 }))
      return new Promise<Response>(() => undefined)
    }
    return originalFetch(url, options)
  }))
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('前一账号的私有批次'))
  act(() => useAuthStore.getState().clear('登录已过期'))
  await until(() => window.location.pathname === '/login')
  act(() => useAuthStore.getState().setUser({ id: 2, username: 'other', display_name: null, roles: ['uploader'], enabled: true }))
  await until(() => window.location.pathname === '/')
  act(() => { window.history.pushState({}, '', '/batches/1'); window.dispatchEvent(new PopStateEvent('popstate')) })
  await until(() => batchReads === 2)
  expect(host.textContent).not.toContain('前一账号的私有批次')
  expect(host.textContent).toContain('正在加载批次')
})

it('我的待办显示 AI 超时和已入库批次的直达链接', async () => {
  logged = true
  window.history.replaceState({}, '', '/todos')
  const originalFetch = fetch
  vi.stubGlobal('fetch', vi.fn((url: string, options: RequestInit) => url === '/api/todos' ? Promise.resolve(response([
    { key: 'ai_stalled', label: 'AI 处理超时', count: 1, link: '/batches/41', batches: [{ id: 41, label: '待处理批次' }] },
    { key: 'ingested', label: '入库完成', count: 1, link: '/batches/42', batches: [{ id: 42, label: '已入库批次' }] },
  ])) : originalFetch(url, options)))
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('[data-testid="todos"]'))
  const todos = [...host.querySelectorAll('[data-testid="todos"] a')]
  expect(todos.map(node => [node.textContent, node.getAttribute('href')])).toEqual([
    ['AI 处理超时1', '/batches/41'], ['入库完成1', '/batches/42'],
  ])
})

it('本地数据库不可用时显示明确的离线恢复提示', async () => {
  vi.stubGlobal('fetch', vi.fn(async () =>
    response({ code: 'database_unavailable', message: '本地数据库不可用，请由管理员离线验证并恢复备份' }, 503)))
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('[role="alert"]')?.textContent?.includes('离线验证并恢复备份'))
  expect(window.location.pathname).toBe('/login')
})


it('其他管理员直接访问功能开关页时，页面不读取管理接口', async () => {
  logged = true; roles = ['admin']
  window.history.replaceState({}, '', '/admin/feature-flags')
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('当前账号无权管理功能开关'))
  expect(fetch).not.toHaveBeenCalledWith('/api/admin/feature-flags', expect.anything())
  expect(host.querySelector('nav a[href="/admin/feature-flags"]')).toBeNull()
})

it('负责人先预览影响，再提交开关、修订号和原因', async () => {
  logged = true; roles = ['admin']; canManage = true
  window.history.replaceState({}, '', '/admin/feature-flags')
  const baseFetch = fetch
  const flag = { key: 'search.quick', label: '快速匹配', package: 11, impact: '暂停快速模式',
    enabled: true, blocked_by: null, waiting: 1, running: 0, batches: 0 }
  const changed = { ...flag, enabled: false, blocked_by: flag.key }
  const data = { revision: 1, updated_at: null, version: 'v1.1.11', read_only_recovery: false, flags: [flag], history: [] }
  const submissions: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
    if (url === '/api/admin/feature-flags/preview') {
      expect(JSON.parse(String(options.body))).toEqual({ revision: 1, changes: { 'search.quick': false } })
      return response([changed])
    }
    if (url === '/api/admin/feature-flags') {
      if (options.method !== 'PATCH') return response(data)
      submissions.push(JSON.parse(String(options.body)))
      paused = { 'search.quick': 'search.quick' }
      return response({ ...data, revision: 2, flags: [changed] })
    }
    return baseFetch(url, options)
  }))
  act(() => root.render(<App />))
  await until(() => Boolean(host.querySelector('input[role="switch"]')))
  expect(host.querySelector('nav a[href="/admin/feature-flags"]')).not.toBeNull()
  act(() => host.querySelector<HTMLInputElement>('input[role="switch"]')!.click())
  const preview = [...host.querySelectorAll('button')].find(node => node.textContent?.startsWith('预览并保存'))!
  act(() => preview.click())
  await until(() => Boolean(document.querySelector('dialog[open]')))
  expect(submissions).toEqual([])
  expect(document.querySelector('dialog')?.textContent).toContain('排队或暂停任务 1')
  const reason = document.querySelector<HTMLTextAreaElement>('dialog textarea')!
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(reason, '临时停用')
    reason.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const save = [...document.querySelectorAll<HTMLButtonElement>('dialog button')].find(node => node.textContent === '确认保存')!
  expect(save.disabled).toBe(false)
  act(() => save.click())
  await until(() => host.textContent!.includes('当前修订号 2'))
  expect(submissions).toEqual([{ revision: 1, changes: { 'search.quick': false }, reason: '临时停用' }])
  expect(document.querySelector('dialog')).toBeNull()
})

it('开关确认面板显示删除检查点及备份计划', async () => {
  logged = true; roles = ['admin']; canManage = true
  window.history.replaceState({}, '', '/admin/feature-flags')
  const baseFetch = fetch
  const common = { impact: '暂停执行', enabled: true, blocked_by: null, waiting: 1, running: 0, batches: 1 }
  const purge = { ...common, key: 'postop.purge', label: '物理删除', package: 12 }
  const backup = { ...common, key: 'ops.backup_schedule', label: '定时备份', package: 13 }
  vi.stubGlobal('fetch', vi.fn((url: string, options?: RequestInit) => {
    if (url === '/api/admin/feature-flags') return Promise.resolve(response({
      revision: 1, updated_at: null, version: '1.1.11', read_only_recovery: false, flags: [purge, backup], history: [],
    }))
    if (url === '/api/admin/feature-flags/preview') return Promise.resolve(response([
      { ...purge, enabled: false, deletions: [{ batch_no: 'B123', status: '入库中', completed_files: 1, remaining_files: 2 }] },
      { ...backup, enabled: false, backup: { completed: 5, waiting: 1, running: 0, verified_downloads: null,
        last_success_at: '2026-11-30T03:00:00+08:00', next_scheduled_at: '2026-12-01T03:00:00+08:00', publication_pending: false } },
    ]))
    return baseFetch(url, options)
  }))
  act(() => root.render(<App />))
  await until(() => host.querySelectorAll('input[role="switch"]').length === 2)
  for (const toggle of host.querySelectorAll<HTMLInputElement>('input[role="switch"]')) act(() => toggle.click())
  const preview = [...host.querySelectorAll('button')].find(node => node.textContent?.startsWith('预览并保存'))!
  act(() => preview.click())
  await until(() => !!document.querySelector('dialog[open]'))
  const dialog = document.querySelector('dialog')!
  expect(dialog.textContent).toContain('已删除 1 个文件 · 将暂停 2 个文件')
  expect(dialog.textContent).toContain('已完成 5 次')
  expect(dialog.textContent).toContain('下次计划备份')
})


it('暂停整组后隐藏主导航和快捷入口，旧地址显示正在建设中', async () => {
  logged = true; roles = ['uploader', 'first_reviewer', 'admin']; canManage = true
  paused = Object.fromEntries(['upload.new_project', 'audit.first', 'search.quick', 'search.semantic', 'nas.browse', 'catalog.browse']
    .map(key => [key, key]))
  window.history.replaceState({}, '', '/')
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('工作台首页'))
  for (const path of ['/upload', '/first-review', '/search', '/projects']) expect(host.querySelector(`a[href="${path}"]`)).toBeNull()
  expect(host.querySelector('[aria-label="全局搜索"]')).toBeNull()
  expect(host.querySelector('a[href="/admin/feature-flags"]')).not.toBeNull()
  expect(host.textContent).toContain('我的上传与操作批次')
  act(() => { window.history.pushState({}, '', '/search'); window.dispatchEvent(new PopStateEvent('popstate')) })
  await until(() => host.textContent!.includes('正在建设中'))
  expect(host.querySelector('textarea[aria-label="搜索词"]')).toBeNull()
  expect(host.querySelector('input[aria-label="搜索词"]')).toBeNull()
  act(() => { window.history.pushState({}, '', '/upload?resume=5'); window.dispatchEvent(new PopStateEvent('popstate')) })
  await until(() => host.textContent!.includes('选择文件夹'))
})

it('只暂停快速检索时，保留语义检索并避免自动调用模型', async () => {
  logged = true
  paused = { 'search.quick': 'search.quick' }
  window.history.replaceState({}, '', '/search?q=茶具')
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('textarea[aria-label="搜索词"]'))
  expect(host.textContent).not.toContain('快速匹配')
  expect(host.textContent).toContain('开始 AI 搜索')
  expect(host.querySelector('a[href="/search"]')).not.toBeNull()
  expect(fetch).not.toHaveBeenCalledWith('/api/search', expect.anything())
})

it('暂停初审时仍可读取旧地址中的队列和批次', async () => {
  logged = true; roles = ['first_reviewer']
  paused = { 'audit.first': 'audit.first' }
  window.history.replaceState({}, '', '/first-review')
  const baseFetch = fetch
  vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => url === '/api/review/queue?stage=first'
    ? response([{ id: 5, folder_name: '已提交的测试项目', batch_no: 'B5', uploader_name: '用户甲', products: 0, files: 1,
      total_size: 10, waiting_seconds: 60, round: 1, claimed_by: null, blocked: false }])
    : baseFetch(url, options)))
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('已提交的测试项目'))
  expect(host.textContent).toContain('正在建设中')
  expect(host.querySelector('a[href="/review/5"]')?.textContent).toBe('查看')
  expect(host.querySelector('nav a[href="/first-review"]')).toBeNull()
})

it('工作区的产品二创入口允许普通账号直接选择有商品图片的项目', async () => {
  logged = true; roles = []
  window.history.replaceState({}, '', '/')
  const baseFetch = fetch
  const project = {
    id: 42, project_code: 'P042', project_name: '磁带音箱', company_name: '试用企业',
    industry_name: '创意产品', status: 'active', won: true, products: 1, files: 2,
  }
  const empty = { ...project, id: 43, project_name: '纯文档项目', products: 0 }
  vi.stubGlobal('fetch', vi.fn((url: string, options?: RequestInit) => {
    if (url.startsWith('/api/projects?')) {
      const items = new URL(url, location.origin).searchParams.get('only_with_products') === 'true' ? [project] : [empty, project]
      return Promise.resolve(response({ items, total: items.length, page: 1, page_size: 20 }))
    }
    if (url === '/api/projects/42') return Promise.resolve(response({ project, products_list: [], folders: [], logs: [], history: [] }))
    return baseFetch(url, options)
  }))
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('nav a[href="/remix"]'))
  act(() => host.querySelector<HTMLAnchorElement>('nav a[href="/remix"]')!.click())
  await until(() => host.textContent!.includes('磁带音箱'))
  expect(host.querySelector('h1')?.textContent).toBe('产品二创')
  expect(host.textContent).not.toContain('纯文档项目')
  expect(host.textContent).not.toContain('查看作废项目')
  expect(host.querySelector('a[href*="/operations"]')).toBeNull()
  expect(fetch).not.toHaveBeenCalledWith('/api/remix', expect.anything())
  const open = host.querySelector<HTMLAnchorElement>('main a[href="/projects/42?remix=1"]')!
  act(() => open.click())
  await until(() => window.location.pathname === '/projects/42')
  expect(window.location.search).toBe('?remix=1')
})

it.each(['关闭', '未知'])('产品二创开关%s时隐藏菜单，直接访问显示建设提示', async availability => {
  logged = true; window.history.replaceState({}, '', '/remix')
  paused = { 'catalog.remix': 'catalog.remix' }
  if (availability === '未知') {
    const baseFetch = fetch
    vi.stubGlobal('fetch', vi.fn((url: string, options?: RequestInit) => url === '/api/features' ?
      Promise.resolve(response({ code: 'unavailable', message: '暂不可读' }, 503)) : baseFetch(url, options)))
  }
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('正在建设中'))
  expect(host.querySelector('nav a[href="/remix"]')).toBeNull()
  expect(fetch).not.toHaveBeenCalledWith(expect.stringMatching(/^\/api\/projects\?/), expect.anything())
})

it('产品二创选择器在没有已入库图片时显示空态', async () => {
  logged = true; window.history.replaceState({}, '', '/remix')
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('暂无可二创的商品图片'))
  expect(host.querySelector('main a[href*="?remix=1"]')).toBeNull()
})

it.each(['/remix', '/projects/42?remix=1', '/remix/17'])('登录后恢复二创地址 %s', async path => {
  window.history.replaceState({}, '', path)
  act(() => root.render(<App />))
  await until(() => window.location.pathname === '/login')
  expect(window.history.state.usr.returnTo).toBe(path)
  act(() => useAuthStore.getState().setUser({ id: 8, username: 'reader', enabled: true, display_name: null, roles: [] }))
  await until(() => window.location.pathname + window.location.search === path)
})

it('普通账号的侧栏提供独立使用看板，暂停后直接访问显示建设中', async () => {
  logged = true
  window.history.replaceState({}, '', '/')
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('nav a[href="/usage"]'))
  expect(host.textContent).not.toContain('昨日使用日报')
  paused = { 'ops.usage_dashboard': 'ops.usage_dashboard' }
  act(() => root.unmount())
  root = createRoot(host)
  window.history.replaceState({}, '', '/usage')
  act(() => root.render(<App />))
  await until(() => host.textContent!.includes('正在建设中'))
  expect(host.querySelector('nav a[href="/usage"]')).toBeNull()
  expect(fetch).not.toHaveBeenCalledWith(expect.stringMatching(/^\/api\/usage\/dashboard/), expect.anything())
})

it('普通账号可由工作区打开企业对照表，侧栏高亮并保持其他管理入口隐藏', async () => {
  logged = true; roles = []
  window.history.replaceState({}, '', '/')
  act(() => root.render(<App />))
  const selector = 'nav[aria-label="主导航"] a[href="/company-map"]'
  await until(() => !!host.querySelector(selector))
  const link = host.querySelector<HTMLAnchorElement>(selector)!
  expect(link.getAttribute('aria-label')).toBe('企业对照表')
  expect(link.title).toBe('企业对照表')
  expect(link.querySelector('svg path')?.getAttribute('d')).toBeTruthy()
  act(() => link.click())
  await until(() => !!host.querySelector('main input[type="search"]'))
  expect(host.querySelector('main h1')?.textContent).toBe('企业对照表')
  expect(host.textContent).toContain('新增行业')
  expect(host.textContent).toContain('保存对照表')
  expect(host.querySelector(selector)?.getAttribute('aria-current')).toBe('page')
  expect(host.querySelector('a[href^="/admin/"]')).toBeNull()
  expect(fetch).toHaveBeenCalledWith('/api/company-map', expect.anything())
  expect(fetch).not.toHaveBeenCalledWith('/api/admin/company-map', expect.anything())
})

it('管理员使用同一个企业对照表入口，管理页不重复显示', async () => {
  logged = true; roles = ['admin']
  act(() => root.render(<App />))
  await until(() => !!host.querySelector('nav[aria-label="管理功能"]'))
  expect(host.querySelectorAll('a[href="/company-map"]')).toHaveLength(1)
  expect(host.querySelector('nav[aria-label="主导航"] a[href="/company-map"]')).not.toBeNull()
  expect(host.querySelector('a[href="/admin/company-map"]')).toBeNull()
  expect(host.querySelector('nav[aria-label="管理功能"] a[href="/admin/roles"]')).not.toBeNull()
})

it.each(['/admin/company-map', '/company-map'])('从 %s 登录后回到工作区对照表，单独暂停编辑仍可查看', async path => {
  paused = { 'ops.company_map_edit': 'ops.company_map_edit' }
  window.history.replaceState({}, '', path)
  act(() => root.render(<App />))
  await until(() => window.location.pathname === '/login')
  expect(window.history.state.usr.returnTo).toBe('/company-map')
  expect(fetch).not.toHaveBeenCalledWith('/api/company-map', expect.anything())
  act(() => useAuthStore.getState().setUser({ id: 7, username: 'reader', enabled: true, display_name: null, roles: [] }))
  await until(() => !!host.querySelector('main input[type="search"]'))
  expect(window.location.pathname).toBe('/company-map')
  expect(host.querySelector('nav a[href="/company-map"]')).not.toBeNull()
  expect(host.textContent).toContain('仅可查看和搜索')
  expect(host.textContent).not.toContain('新增行业')
  expect(host.textContent).not.toContain('保存对照表')
  expect(fetch).toHaveBeenCalledWith('/api/company-map', expect.anything())
})

it('业务总开关暂停时隐藏对照表，旧管理地址也不会请求对照表', async () => {
  logged = true; roles = ['admin']
  paused = { 'workbench.business_access': 'workbench.business_access' }
  window.history.replaceState({}, '', '/admin/company-map')
  act(() => root.render(<App />))
  await until(() => host.querySelector('main [role="status"]')?.textContent?.includes('正在建设中') === true)
  expect(window.location.pathname).toBe('/company-map')
  expect(host.querySelector('nav a[href="/company-map"]')).toBeNull()
  expect(fetch).not.toHaveBeenCalledWith('/api/company-map', expect.anything())
})
