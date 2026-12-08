// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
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
function mount() { act(() => root.render(<QueryClientProvider client={cache}><UsageDashboardPage/></QueryClientProvider>)) }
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
