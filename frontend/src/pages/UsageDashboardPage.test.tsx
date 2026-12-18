// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import type { UsageDashboard, UsageDay } from '../api/usage'
import { UsageDashboardPage } from './UsageDashboardPage'

const known: UsageDay = { date: '2026-12-08', status: 'live', active: 1, files: 4, bytes: 4096, projects: 1,
  searches: 8, new_files: 1, extra_files: 2, main_files: 1, quick: 3, semantic: 5, zero: 2, failed: 1, pending: 1 }
const missing: UsageDay = { date: '2026-12-06', status: 'unavailable', active: null, files: null, bytes: null, projects: null,
  searches: null, new_files: null, extra_files: null, main_files: null, quick: null, semantic: null, zero: null, failed: null, pending: null }
const yesterday: UsageDay = {...known, date:'2026-12-07', status:'partial', files:0, new_files:0, extra_files:0, main_files:0, bytes:0}
const report: UsageDashboard = { today:known.date, selected_date:known.date, timezone:'Asia/Shanghai', as_of:'2026-12-08T03:34:02Z',
  coverage_start: yesterday.date, coverage_started_at:'2026-12-07T03:01:00Z', days:[missing, yesterday, known] }
const json = (value: unknown) => new Response(JSON.stringify(value))
let container: HTMLDivElement
let root: ReturnType<typeof createRoot>
let cache: QueryClient
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true)
  HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
  HTMLDialogElement.prototype.close ??= function () { this.open = false }
  container=document.createElement('div'); document.body.append(container)
  root=createRoot(container)
  cache=new QueryClient({ defaultOptions:{queries:{retry:false}} })
})
afterEach(() => {
  act(() => root.unmount()); cache.clear(); container.remove(); useAuthStore.getState().clear(); vi.unstubAllGlobals()
})
function mount() { act(() => root.render(<MemoryRouter><QueryClientProvider client={cache}><UsageDashboardPage/></QueryClientProvider></MemoryRouter>)) }
function click(text: string) {
  const node = [...container.querySelectorAll('button')].find(b => b.textContent === text)
  expect(node).toBeDefined(); act(() => node!.click())
}
async function until(check: () => boolean) {
  await vi.waitFor(async () => { await act(async () => { await new Promise(r => setTimeout(r,5)) }); expect(check()).toBe(true) })
}
it('区分未采集、零上传和当前日，按北京时间展示截止点，待回执不算有结果', async () => {
  vi.stubGlobal('fetch',vi.fn(async () => json(report))); mount()
  await until(() => !!container.querySelector('.usage-kpi'))
  expect(container.textContent).toContain('截至 11:34')
  expect(container.querySelector('.usage-history tbody tr:last-child')?.textContent).toContain('—')
  expect(container.querySelector('.usage-history tbody tr:nth-child(2)')?.textContent).toContain('部分时段')
  expect(container.querySelector('.usage-history tbody tr:nth-child(2) [data-label="上传文件"]')?.textContent).toBe('0')
  expect(container.querySelector('a[download]')).toBeNull()
  click('查看当日明细')
  const dialog=document.querySelector('dialog')!
  expect(dialog.textContent).toContain('有结果4 次')
  expect(dialog.textContent).toContain('待回执1 次')
  expect(dialog.textContent).toContain('4.0 KB')
})
it('切换日期、近30天和指标时沿用选定范围，管理员可导出相同区间', async () => {
  const urls:string[]=[]
  useAuthStore.getState().setUser({ id:2, username:'manager',display_name:null, roles:['admin'], enabled:true })
  vi.stubGlobal('fetch',vi.fn(async (url: string) => {
    urls.push(url)
    const selected=new URL(url,'http://localhost').searchParams.get('date') || known.date
    return json({...report, selected_date:selected, days:report.days.filter(day => day.date<=selected)})
  }))
  mount(); await until(() => !!container.querySelector('.usage-kpi'))
  click('昨天')
  await until(() => container.querySelector<HTMLInputElement>('input[type=date]')?.value === yesterday.date && !!container.querySelector('.usage-kpi'))
  click('近 30 天'); await until(() => !!container.querySelector('a[href*="days=30"]'))
  expect(urls.at(-1)).toContain('date='+yesterday.date)
  expect(container.querySelector('a[download]')?.getAttribute('href')).toContain('date=2026-12-07')
  const search=container.querySelector<HTMLButtonElement>('button[aria-label^="查看搜索次数趋势"]')!
  act(() => search.click())
  expect(container.querySelector<HTMLSelectElement>('[aria-label="趋势指标"]')?.value).toBe('searches')
  expect(container.textContent).toContain('11:01 起采集')
})
it('获取失败可重试恢复', async () => {
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({message:'暂时无法读取'}),{status:503}))
    .mockResolvedValueOnce(json(report)))
  mount(); await until(() => !!container.querySelector('[role=alert]'))
  expect(container.textContent).toContain('暂时无法读取')
  click('重试'); await until(() => !!container.querySelector('.usage-kpi'))
})

it('后台撤回看板访问后不再展示先前缓存的日报', async () => {
  let allowed = true
  vi.stubGlobal('fetch', vi.fn(async () => allowed ? json(report) : new Response(
    JSON.stringify({code:'feature_disabled', message:'使用看板已暂停'}), {status:403})))
  mount()
  await until(() => !!container.querySelector('.usage-kpi'))
  allowed = false
  await act(async () => { await cache.invalidateQueries({ queryKey: ['usage-dashboard'] }) })
  await until(() => container.textContent!.includes('使用看板已暂停'))
  expect(container.querySelector('.usage-kpi')).toBeNull()
})

const person = { user_id: 41, username: 'design41', display_name: '周明' }
const file = { ...person, category: 'extra', day: known.date, uploaded_at: '2026-12-08T00:17:30Z',
  file_name: '风景稿.psd', rel_path: '设计/风景稿.psd', size: 8192, batch_id: 56, batch_no: 'B56',
  batch_status: '已入库', project_code: 'P2026-0017', project_name: '春季礼盒', company_name: '星光' }
const eventRow = { ...person, id: 701, category: 'access', action: '修改角色', target: '账号 #2',
  ts: '2026-12-08T01:22:00Z', level: 'high', result: 'success', result_label: '成功', summary: '授予初审权限' }
function records(team = true) {
  useAuthStore.getState().setUser({id: team ? 8 : 41, username: team ? 'admin' : person.username,
    display_name: null, roles: team ? ['admin'] : ['uploader'], enabled: true})
  const requests: { url: string; filter: Record<string, unknown> }[] = []
  let deny = false
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.includes('/dashboard?')) return json({ ...report, can_view_team: team })
    expect(init.method).toBe('POST')
    const filter = JSON.parse(String(init.body))
    requests.push({url, filter})
    if (deny) return new Response(JSON.stringify({message:'访问权限已撤回'}), {status: 403})
    const paging = { page: filter.page, page_size: filter.page_size, total: 1 }
    if (url.endsWith('/members')) return json({ ...paging, uploaders:1, max_files:4, active:1, searches:8, projects:1,
      items:[{...person, ...known, active_days:1, last_active:known.date}] })
    if (url.endsWith('/uploads')) return json({ ...paging, users:1, bytes:8192, batches:1, new_files:0, extra_files:1, main_files:0,
      unknown_files:0, untimed_files:0, people:[{...person, files:1, batches:1, bytes:8192}], items:[file] })
    if (url.endsWith('/search')) return json({ searches:5, manual:3, degraded:1, avg_ms:315.5,
      calls:7, input_tokens:1234, output_tokens:258, popular:[{name:'竹编礼篮',count:4}], fields:[{name:'usage_scene',count:3}],
      zero:[{name:'夜光杯',count:1}], low:[{name:'居家装饰',count:2}] })
    if (url.endsWith('/sensitive')) return json({...paging, high:1, failed:0, items:[eventRow]})
    throw new Error(url)
  }))
  mount()
  return {requests, deny: () => { deny = true }}
}

it('管理员从成员进入文件明细，保留选中时间范围和实际上传人，按北京时间展示', async () => {
  const { requests } = records()
  await until(() => !!container.querySelector('.record-recent') && container.textContent!.includes('风景稿.psd'))
  expect(container.querySelector('a[href="/admin/briefings"]')?.textContent).toContain('AI 运营简报')
  click('成员明细')
  await until(() => !!container.querySelector('.member-bar'))
  click('近 7 天')
  await until(() => !!container.querySelector('.member-bar') && requests.at(-1)?.filter.start === '2026-12-02')
  act(() => container.querySelector<HTMLButtonElement>('.member-bar')!.click())
  await until(() => !!container.querySelector('.upload-table'))
  expect(requests.at(-1)?.filter).toMatchObject({ user_id:41, scope:'team', start:'2026-12-02', end:known.date })
  expect(container.textContent).toContain('08:17:30')
  click('查看')
  const dialog = document.querySelector('dialog')!
  for (const text of ['设计/风景稿.psd','8,192 字节','P2026-0017','春季礼盒','周明','已入库']) expect(dialog.textContent).toContain(text)
  expect(dialog.querySelector('a')?.getAttribute('href')).toBe('/batches/56')
})

it('普通用户只请求本人的上传，敏感记录和团队入口均不可见', async () => {
  const {requests} = records(false)
  await until(() => !!container.querySelector('.usage-kpi'))
  expect(requests).toHaveLength(0)
  expect(container.textContent).not.toContain('敏感操作')
  expect(container.querySelector('a[href="/admin/briefings"]')).toBeNull()
  expect(container.textContent).not.toContain('成员明细')
  expect(container.textContent).not.toContain('检索分析')
  click('我的上传')
  await until(() => !!container.querySelector('.upload-table'))
  expect(requests[0].filter).toMatchObject({ scope:'self', start:known.date, end:known.date })
  expect(requests[0].filter).not.toHaveProperty('user_id')
  click('查看')
  expect(document.querySelector('dialog a')).toBeNull()
  expect(requests.every(row => row.url.endsWith('/uploads'))).toBe(true)
})

it('敏感操作区分重点和失败，筛选条件叠加，撤回权限后关闭详情并清除表格', async () => {
  const {requests, deny} = records()
  await until(() => !!container.querySelector('.record-recent'))
  click('敏感操作')
  await until(() => !!container.querySelector('.event-table'))
  expect(container.querySelector('.event-summary')?.textContent).toContain('重点关注 1')
  expect(container.querySelector('.event-summary')?.textContent).toContain('失败或中断 0')
  click('只看重点')
  const result = container.querySelector<HTMLSelectElement>('[aria-label="执行结果"]')!
  act(() => { result.value = 'success'; result.dispatchEvent(new Event('change',{bubbles:true})) })
  await until(() => !!container.querySelector('.event-table') && requests.at(-1)?.filter.result === 'success')
  expect(requests.at(-1)?.filter.level).toBe('high')
  click('查看')
  expect(document.querySelector('dialog')?.textContent).toContain('授予初审权限')
  expect(document.querySelector('dialog')?.textContent).toContain('#701')
  deny()
  await act(async () => { await cache.invalidateQueries({queryKey:['usage-records']}) })
  await until(() => container.textContent!.includes('访问权限已撤回'))
  expect(document.querySelector('dialog')).toBeNull()
  expect(container.textContent).not.toContain('周明')
  expect(container.querySelector('.event-table')).toBeNull()
})

it('采集前的日期不把缺少上传信息显示成零条，仍能检查当时留存的操作日志', async () => {
  useAuthStore.getState().setUser({id:8, username:'admin', display_name:null, roles:['admin'], enabled:true})
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url)
    return url.includes('/dashboard?') ? json({...report, selected_date:missing.date, days:[missing], can_view_team:true})
      : json({total:0, items:[], failed:0, high:0, page:1, page_size:3})
  }))
  mount()
  await until(() => container.textContent!.includes('当日尚未开始采集上传记录'))
  expect(calls.some(url => url.endsWith('/sensitive'))).toBe(true)
  expect(calls.some(url => url.endsWith('/uploads'))).toBe(false)
})

it('管理员可查看检索质量、重点字段和调用量，权限撤回后不显示旧查询', async () => {
  const { requests, deny } = records()
  await until(() => !!container.querySelector('.record-recent'))
  expect(requests.some(request => request.url.endsWith('/search'))).toBe(false)
  click('检索分析')
  await until(() => container.textContent!.includes('竹编礼篮'))
  expect(requests.at(-1)).toEqual({ url: '/api/usage/dashboard/search', filter: { start: known.date, end: known.date } })
  for (const text of ['使用场景', '夜光杯', '居家装饰', '315.5 毫秒', '模型调用 7 次', '输入 1,234 Token', '输出 258 Token']) {
    expect(container.textContent).toContain(text)
  }
  click('近 7 天')
  await until(() => requests.at(-1)?.filter.start === '2026-12-02' && container.textContent!.includes('竹编礼篮'))
  deny()
  act(() => container.querySelector<HTMLButtonElement>('button[aria-label="刷新明细"]')!.click())
  await until(() => container.textContent!.includes('访问权限已撤回'))
  expect(container.textContent).not.toContain('竹编礼篮')
})
