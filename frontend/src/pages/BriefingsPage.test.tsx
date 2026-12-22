// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Detail, Settings } from '../api/briefings'
import { periodLabel, todayInChina } from '../components/briefings/format'
import { useAuthStore } from '../stores/auth'
import { BriefingsPage } from './BriefingsPage'

const settings: Settings = {
  revision: 4, ai_enabled: false, ai_ready: true, ai_model: '模拟模型', depth: 'standard', sections: ['uploads'],
  daily: { enabled: false, time: '09:00' }, weekly: { enabled: false, time: '09:30' }, monthly: { enabled: false, time: '10:00' },
  alerts_enabled: false, download_limit: 20, auto_send: false, allow_external: true, ding_enabled: true, ding_people: false,
  client_id: 'demo', robot_code: 'robot', has_secret: true,
  targets: [
    { type: 'user', label: '告警专用', id: 'alice', reports: false, alerts: true },
    { type: 'group', label: '运营群', id: 'test-group', reports: true, alerts: false },
  ],
}
const report: Detail = {
  id: 21, kind: 'daily', source: 'manual', title: '12 月 12 日简报', mode: 'fallback', status: 'ready', delivery: '未发送',
  created_at: '2026-12-12T06:00:01Z', completed_at: '2026-12-12T06:00:02Z', start: '2026-12-12', end: '2026-12-12',
  deliveries: [], error: null,
  data: {
    summary: '本地摘要', preview: '脱敏消息', coverage: 'partial', notes: ['当前周期尚未结束'],
    metrics: [{ key: 'bytes', label: '上传量', unit: 'B', section: 'uploads', value: 4096, previous: 0 }],
    sections: [{ key: 'uploads', title: '上传明细', rows: [['张三', '商业设计.psd']], columns: ['姓名', '文件名'], note: '按文件数排序' }],
  },
}
const response = (data: unknown) => new Response(JSON.stringify(data))
let container: HTMLDivElement
let root: ReturnType<typeof createRoot>
let cache: QueryClient
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
  HTMLDialogElement.prototype.close ??= function () { this.open = false }
  container = document.createElement('div')
  document.body.append(container)
  root = createRoot(container)
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  useAuthStore.getState().setUser({ id: 1, username: 'admin', display_name: null, roles: ['admin'], enabled: true })
})
afterEach(() => {
  act(() => root.unmount())
  cache.clear()
  container.remove()
  useAuthStore.getState().clear()
  vi.unstubAllGlobals()
})
function mount(cfg: Settings = settings, item: Detail | null = report, path = '/admin/briefings') {
  const writes: { path: string; body: Record<string, unknown> }[] = []
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    const path = url.replace('/api/admin/briefings', '').split('?')[0]
    if (init.method) {
      const body = JSON.parse(String(init.body))
      writes.push({ path, body })
      if (path === '/settings') return response({ ...cfg, ...body, revision: cfg.revision + 1 })
      if (path === '/reports') return response(report)
      if (path.endsWith('/send')) return response({ ...report, delivery: '已排队' })
      return response({ message: '验证操作完成' })
    }
    if (path === '/settings') return response(cfg)
    if (path === '/reports') return response({ items: item ? [item] : [], page: 1, total: item ? 1 : 0, page_size: 15 })
    if (path === '/reports/21') return response(item ?? report)
    throw new Error(url)
  })
  vi.stubGlobal('fetch', fetch)
  act(() => root.render(<MemoryRouter initialEntries={[path]}>
    <QueryClientProvider client={cache}><BriefingsPage /></QueryClientProvider>
  </MemoryRouter>))
  return { writes, fetch }
}
async function until(check: () => boolean) {
  await vi.waitFor(async () => { await act(async () => { await new Promise(r => setTimeout(r, 5)) }); expect(check()).toBe(true) })
}
const has = (text: string) => !!container.textContent?.includes(text)
function button(text: string) {
  const el = [...document.querySelectorAll('button')].find(b => b.textContent === text)
  if (!el) throw new Error(text)
  return el
}
function click(text: string) { act(() => button(text).click()) }
function toggle(text: string) {
  const el = [...container.querySelectorAll('label')].find(l => l.textContent === text)!
  act(() => el.querySelector('input')!.click())
}
function select(index: string) {
  const el = document.querySelector<HTMLSelectElement>('dialog select')!
  act(() => { el.value = index; el.dispatchEvent(new Event('change', { bubbles: true })) })
}

it('按北京时间取当日，截断本周，跨年及闰月都按完整自然周期显示', () => {
  expect(todayInChina(new Date('2027-01-01T16:00:00Z'))).toBe('2027-01-02')
  expect(periodLabel('weekly', '2026-12-31', '2027-01-02')).toBe('2026-12-28 至 2027-01-02 · 截至生成时')
  expect(periodLabel('weekly', '2027-01-03', '2027-01-04')).toBe('2026-12-28 至 2027-01-03')
  expect(periodLabel('monthly', '2024-02-15', '2027-01-01')).toBe('2024-02-01 至 2024-02-29')
})

it('普通用户不加载简报设置和站内明细', () => {
  useAuthStore.getState().setUser({ id: 2, username: 'reader', display_name: null, roles: ['uploader'], enabled: true })
  expect(mount().fetch).not.toHaveBeenCalled()
  expect(has('只有管理员')).toBe(true)
})

it('按深链接读取指定快照，权限撤销后隐藏历史和已打开的预览', async () => {
  const { fetch } = mount(settings, null, '/admin/briefings?report=21')
  await until(() => has('商业设计.psd'))
  click('钉钉预览')
  fetch.mockResolvedValueOnce(new Response(JSON.stringify({ message: '访问已暂停' }), { status: 403 }))
  await act(async () => { await cache.invalidateQueries({ queryKey: ['briefings', 1, 'history'] }) })
  await until(() => has('访问已暂停'))
  expect(has('商业设计.psd')).toBe(false)
  expect(document.querySelector('dialog')).toBeNull()
})

it('未接入机器人时仍可单独启用规则告警和 AI，保存前确认模型数据范围', async () => {
  const { writes } = mount({ ...settings, allow_external: false, client_id: '', robot_code: '',
    has_secret: false, targets: [], ding_enabled: false })
  await until(() => has('简报设置'))
  click('简报设置')
  toggle('自动记录告警')
  toggle('启用 AI 总结')
  click('保存设置')
  expect(writes).toHaveLength(0)
  expect(document.querySelector('dialog')!.textContent).toContain('脱敏后的统计数据')
  click('确认保存')
  await until(() => has('简报设置已保存'))
  expect(writes[0].body).toMatchObject({ alerts_enabled: true, ai_enabled: true, targets: [], ding_enabled: false })
  expect(writes).toHaveLength(1)
})

it('未接入钉钉可生成当天简报，按原样展示缺失说明、降级摘要和站内明细，预览仅显示脱敏内容', async () => {
  const { writes } = mount({ ...settings, allow_external: false, ding_enabled: false, targets: [] }, null)
  await until(() => has('还没有运营简报'))
  click('周报')
  click('生成周报')
  await until(() => has('本地摘要'))
  expect(writes).toEqual([{ path: '/reports', body: { kind: 'weekly', date: todayInChina() } }])
  for (const text of ['当前周期尚未结束', 'AI 未完成', '4.0 KB', '上期 0 B', '商业设计.psd', '14:00:02']) expect(has(text)).toBe(true)
  click('钉钉预览')
  const preview = document.querySelector('dialog')!
  expect(preview.textContent).toContain('脱敏消息')
  expect(preview.textContent).not.toMatch(/张三|商业设计|发送到钉钉/)
  expect(preview.querySelector('select')).toBeNull()
  expect(writes).toHaveLength(1)
})

it('过滤消息类型，使用已保存目标的原始序号，确认后才能对失败项重试', async () => {
  const { writes } = mount(settings, { ...report, deliveries: [{ id: 1, label: '运营群', status: 'failed',
    target_index: 1, attempts: 1, message: '暂未送达', updated_at: report.created_at }] })
  await until(() => has('暂未送达'))
  click('钉钉预览')
  expect(document.querySelector('dialog')!.textContent).not.toContain('告警专用')
  select('1')
  click('重试发送到钉钉')
  expect(document.querySelector('dialog')!.textContent).toContain('test-group')
  expect(writes).toHaveLength(0)
  click('确认重试发送')
  await until(() => !document.querySelector('dialog'))
  expect(writes).toEqual([{ path: '/reports/21/send', body: { revision: 4, target_index: 1, confirm: true, retry: true } }])
})

it.each(['sent', 'unknown', 'sending', 'queued'] as const)('已投递或状态待定 %s 时禁用重复发送', async status => {
  const { writes } = mount(settings, { ...report, deliveries: [{ id: 1, label: '运营群', status,
    target_index: 1, attempts: 1, message: '记录', updated_at: report.created_at }] })
  await until(() => has('钉钉预览'))
  click('钉钉预览')
  expect(document.querySelector<HTMLOptionElement>('dialog option[value="1"]')?.disabled).toBe(true)
  expect(button('发送到钉钉').disabled).toBe(true)
  expect(writes).toHaveLength(0)
})

it('测试消息必须确认，不向服务端回传只读字段和未修改的密钥。开启自动推送前列出接收人', async () => {
  const { writes } = mount()
  await until(() => has('简报设置'))
  click('简报设置')
  expect(container.querySelector<HTMLInputElement>('input[type="password"]')!.value).toBe('')
  click('验证应用凭据')
  await until(() => has('验证操作完成'))
  expect(writes).toEqual([{ path: '/check', body: { revision: 4 } }])
  click('发送测试')
  expect(document.querySelector('dialog')!.textContent).toContain('alice')
  expect(writes).toHaveLength(1)
  click('确认发送测试')
  await until(() => writes.length === 2 && !button('验证应用凭据').disabled)
  expect(writes[1]).toEqual({ path: '/test', body: { revision: 4, target_index: 0, confirm: true } })
  toggle('日报 · 每天')
  toggle('自动推送定时简报')
  expect(button('发送测试').disabled).toBe(true)
  click('保存设置')
  expect(writes).toHaveLength(2)
  expect(document.querySelector('dialog')!.textContent).toContain('运营群')
  click('确认保存')
  await until(() => has('简报设置已保存'))
  expect(writes[2].body).toMatchObject({ revision: 4, auto_send: true, daily: { enabled: true, time: '09:00' } })
  for (const field of ['client_secret', 'clear_secret', 'has_secret', 'ai_ready', 'ai_model', 'allow_external']) {
    expect(writes[2].body).not.toHaveProperty(field)
  }
})

const personalReport: Detail = {
  ...report,
  data: {
    ...report.data!, ding_people: true, preview: '测试成员 · 上传 1 个文件 · 春日茶礼',
    people: [
      { name: '测试成员', actions: [
        { section: 'activity', text: '登录 2 次', count: 2, details: ['12-12 08:05', '12-12 09:01'] },
        { section: 'uploads', text: '上传 1 个文件', count: 1, details: ['春日茶礼 设计原稿.pdf'] },
      ] },
      { name: '检索成员', actions: [{ section: 'search', text: '检索 1 次', count: 1, details: ['快捷「陶瓷」 · 零结果'] }] },
    ],
  },
}

it('成员操作按类型筛选，预览仅显示消息快照，关闭明细后阻止重发含成员的历史简报', async () => {
  const { writes } = mount(settings, personalReport)
  await until(() => has('登录 2 次'))
  const panel = container.querySelector('section[aria-label="成员操作"]')!
  expect(panel.textContent).toContain('12-12 08:05')
  const filter = panel.querySelector('select')!
  act(() => { filter.value = 'search'; filter.dispatchEvent(new Event('change', { bubbles: true })) })
  expect(panel.textContent).toContain('快捷「陶瓷」')
  expect(panel.textContent).not.toContain('登录 2 次')
  click('钉钉预览')
  const modal = document.querySelector('dialog')!
  expect(modal.textContent).toContain('测试成员 · 上传 1 个文件 · 春日茶礼')
  expect(modal.textContent).not.toContain('设计原稿.pdf')
  expect(modal.textContent).toContain('请按当前设置重新生成简报')
  expect(modal.querySelector('select')).toBeNull()
  expect(writes).toHaveLength(0)
})

it('启用钉钉成员操作需要确认，设置不会改写历史消息', async () => {
  const { writes } = mount()
  await until(() => has('简报设置'))
  click('简报设置')
  toggle('钉钉简报附带成员操作')
  click('保存设置')
  expect(writes).toHaveLength(0)
  expect(document.querySelector('dialog')!.textContent).toContain('成员姓名和操作示例')
  click('确认保存')
  await until(() => has('简报设置已保存'))
  expect(writes[0].body).toMatchObject({ ding_people: true })
  click('返回简报')
  await until(() => has('钉钉预览'))
  click('钉钉预览')
  expect(document.querySelector('dialog')!.textContent).toContain('这份简报生成时未启用成员操作')
})
