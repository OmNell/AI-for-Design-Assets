// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ArchiveRepairsPage, MaintenancePage } from './MaintenancePage'
import { FeatureAvailability } from '../components/FeatureVisibility'

const response = (value: unknown) => new Response(JSON.stringify(value))
let container: HTMLDivElement
let root: ReturnType<typeof createRoot>
let cache: QueryClient

beforeEach(() => {
  HTMLDialogElement.prototype.showModal ??= function () { this.open = true }
  HTMLDialogElement.prototype.close ??= function () { this.open = false }
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  container = document.createElement('div')
  document.body.append(container)
  root = createRoot(container)
  cache = new QueryClient({ defaultOptions: { queries: { retry: false } } })
})
afterEach(() => {
  act(() => root.unmount())
  cache.clear()
  container.remove()
  vi.unstubAllGlobals()
  localStorage.clear()
})

async function until(check: () => boolean) {
  for (let attempt = 0; attempt < 100; attempt++) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    if (check()) return
  }
  throw new Error('界面没有显示预期结果')
}

function mount(path: string, repairs = false, paused?: Record<string, string>) {
  act(() => root.render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={[path]}>
    <FeatureAvailability.Provider value={paused}>
      {repairs ? <ArchiveRepairsPage /> : <MaintenancePage />}
    </FeatureAvailability.Provider>
  </MemoryRouter></QueryClientProvider>))
}

function button(text: string) {
  return [...document.querySelectorAll('button')].find(node => node.textContent === text)
}

it('暂停二创后保留异常记录，隐藏进入二创重试的指引', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response({ total: 1, items: [
    { kind: 'remix_prompt', object_id: 4, job_id: 5, retry: null, reason: '任务中断' },
  ] })))
  const path = '/admin/maintenance?tab=errors'
  mount(path, false, {})
  await until(() => container.textContent!.includes('由方案本人在二创页面重试'))
  mount(path, false, { 'catalog.remix': 'catalog.remix' })
  expect(container.textContent).toContain('任务中断')
  expect(container.textContent).not.toContain('由方案本人在二创页面重试')
})

it('核对临时文件后需要逐项清单和二次确认', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    calls.push(options?.method ?? 'GET')
    if (url.endsWith('/preview/fixture')) return response({ id: 1, target: 'B20260101-000001',
      entries: [{ path: '正式终止/资料.ai', size: 512, fingerprint: 'a'.repeat(64) }] })
    return response([{ key: 'fixture', label: 'B20260101-000001', status: '已终止', kind: 'ingest',
      owner: '模拟', files: 1, size: 512, eligible: true, updated_at: null }])
  }))
  mount('/admin/maintenance?tab=cleanup')
  await until(() => !!button('核对清单'))
  act(() => button('核对清单')?.click())
  await until(() => !!button('确认清理'))
  expect(document.querySelector('dialog')?.textContent).toContain('正式终止/资料.ai')
  expect(document.querySelector('dialog')?.textContent).toContain('文件合计 512 B')
  expect(button('确认清理')?.disabled).toBe(true)
  expect(calls.filter(method => method === 'POST')).toHaveLength(1)
})

it('历史空目录清理中断后刷新余量并重新核对，成功后移出列表', async () => {
  const target = 'B20261120-000005'
  let directories = 1
  let previews = 0
  let attempts = 0
  const manifest = () => ({ id: previews, target, batch_id: 5, entries: [target, ...(directories ? [target + '/子目录'] : [])]
    .map(path => ({ path, kind: 'directory', size: 0, fingerprint: '' })) })
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (url.includes('/preview/')) {
      previews++
      return response(manifest())
    }
    if (url.includes('/execute/')) {
      expect(url).toMatch(new RegExp('/execute/' + previews + '$'))
      expect(JSON.parse(String(options?.body))).toEqual({ confirmation: target })
      attempts++
      if (attempts === 1) {
        directories = 0
        return new Response(JSON.stringify({ message: '已删除 1 个子目录，批次目录仍存在' }), { status: 409 })
      }
      return response(manifest())
    }
    return response(attempts === 2 ? [] : [{ key: 'old', label: target, batch_id: 5, files: 0, directories,
      size: 0, status: '已终止', eligible: true, last_cleanup_at: '2026-12-04T09:11:43+08:00' }])
  }))
  mount('/admin/maintenance?tab=cleanup')
  await until(() => !!button('清理空目录'))
  expect(container.textContent).toContain('仅剩空目录')
  expect(container.textContent).toContain('2026/12/4')

  for (let index = 0; index < 2; index++) {
    act(() => button('清理空目录')!.click())
    await until(() => !!document.querySelector('dialog input'))
    expect(button('确认清理')!.disabled).toBe(true)
    const input = document.querySelector<HTMLInputElement>('dialog input')!
    expect(input.value).toBe('')
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, target)
      input.dispatchEvent(new Event('input', { bubbles: true }))
    })
    act(() => button('确认清理')!.click())
    await until(() => !document.querySelector('dialog'))
    if (index === 0) {
      await until(() => container.textContent!.includes('0 个子目录'))
      expect(container.querySelector('[role="alert"]')?.textContent).toContain('批次目录仍存在')
    }
  }
  await until(() => !button('清理空目录'))
  expect(container.querySelector('[role="status"]')?.textContent).toContain('已移除0 个文件、0 个子目录及批次目录')
})

it('全部档案维修建立独立草稿并指向审核入口', async () => {
  vi.stubGlobal('fetch', vi.fn(async (_url: string, options?: RequestInit) => options?.method === 'POST'
    ? response([{ project_id: 2, batch_id: 12, error: null }])
    : response([{ project_id: 2, project_code: 'P12', project_name: '样本', detail: '档案丢失', ready: true }])))
  mount('/archive/repairs', true)
  await until(() => !!button('为全部可申请项目创建草稿') && !button('为全部可申请项目创建草稿')?.disabled)
  act(() => button('为全部可申请项目创建草稿')?.click())
  await until(() => !!container.querySelector('a[href="/batches/12/operation"]'))
  expect(container.textContent).toContain('终审通过后由本轮终审本人执行')
})


it('异常任务可翻页，切换来源回到第一页', async () => {
  const urls: string[] = []
  vi.stubGlobal('fetch', async (url: string) => {
    urls.push(url)
    return response({ total: 101, items: [{ kind: 'backup', reason: '备份失败', object_id: 1 }] })
  })
  mount('/admin/maintenance?tab=errors')
  await until(() => container.textContent!.includes('共 101 条'))
  act(() => button('下一页')!.click())
  await until(() => urls.some(url => url.includes('source=all&page=2')))
  const filter = container.querySelector('select')!
  act(() => { filter.value = 'jobs'; filter.dispatchEvent(new Event('change', { bubbles: true })) })
  await until(() => urls.some(url => url.includes('source=jobs&page=1')))
})

it('从异常列表按商品和索引代次重试正式向量', async () => {
  const posts: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (options?.method === 'POST') {
      posts.push(url)
      return response({ indexes: [] })
    }
    return response({ total: 1, items: [{ kind: 'embedding', reason: '模型暂不可用', object_id: 17, generation: 3, retry: 'formal_vector' }] })
  }))
  mount('/admin/maintenance?tab=errors')
  await until(() => !!button('重试此商品向量'))
  act(() => button('重试此商品向量')?.click())
  await until(() => container.textContent?.includes('已提交向量重试。') === true)
  expect(posts).toEqual(['/api/admin/vector-indexes/3/retry?product_id=17'])
})

it('保留已暂停来源的失败记录，并只显示可用来源的重试入口', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response({ total: 2, items: [
    { kind: 'backup', reason: '上次定时备份失败', object_id: 17, job_id: 17, retry: 'system', retry_features: ['ops.backup_schedule'] },
    { kind: 'backup', reason: '上次手动备份失败', object_id: 18, job_id: 18, retry: 'system', retry_features: ['ops.backup_manual'] },
  ] })))
  mount('/admin/maintenance?tab=errors', false, { 'ops.backup_schedule': 'ops.backup_schedule' })
  await until(() => !!button('重试后台任务'))
  expect(container.textContent).toContain('上次定时备份失败')
  expect(button('重试后台任务')?.closest('tr')?.textContent).toContain('上次手动备份失败')
  expect([...container.querySelectorAll('button')].filter(node => node.textContent === '重试后台任务')).toHaveLength(1)
})

it('恢复只读时告知暂停原因，不提供无法执行的手动备份', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => response(url.endsWith('/schedule') ? {
    last_success_at: null, next_scheduled_at: '2026-12-01T03:00:00+08:00', paused: true,
    write_blocked_reason: '当前实例为恢复只读模式，已停止写入 NAS 备份区。',
  } : [])))
  mount('/admin/maintenance?tab=backup')
  await until(() => container.textContent?.includes('恢复只读模式') === true)
  expect(container.textContent).toContain('定时备份已暂停')
  expect(button('立即备份')).toBeFalsy()
  expect(container.textContent).toContain('定时备份开关开启')
  expect(container.textContent).toContain('实际执行状态已暂停')
})

it('定时备份暂停时仍显示最近成功和下次计划时间', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => response(url.endsWith('/schedule') ? {
    last_success_at: '2026-11-30T03:00:00+08:00', next_scheduled_at: '2026-12-01T03:00:00+08:00', paused: true,
  } : [])))
  mount('/admin/maintenance?tab=backup')
  await until(() => container.textContent?.includes('下次计划备份') === true)
  const descriptions = [...container.querySelectorAll('dd')].map(node => node.textContent)
  expect(container.textContent).toContain('上次成功备份')
  expect(descriptions[0]).toContain('2026/11/30')
  expect(descriptions[1]).toContain('2026/12/1')
  expect(descriptions[1]).toContain('定时备份已暂停')
})

it('日志直接显示送审单号和失败原因，点击单号只追踪该送审单并保留导出筛选', async () => {
  const base = { ts: '2026-12-07T01:00:00Z', username: '测试账号', role: 'admin', object_type: 'batch',
    object_id: '2', client_host: 'test', before: null, after: null }
  const failed = { ...base, id: 12, submission_id: 41, request_receipt_id: null, action: '送审核验失败',
    result: '失败', result_message: '临时文件的校验值发生变化' }
  const generic = { ...base, id: 9, request_receipt_id: 41, submission_id: null, action: '保存草稿请求',
    result: '已处理', result_message: '请求已处理' }
  const urls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    urls.push(url)
    return response(url.includes('submission_id=41') ? { total: 1, items: [failed] } : { total: 2, items: [failed, generic] })
  }))
  mount('/admin/maintenance?tab=logs')
  await until(() => !!button('送审单 #41'))
  expect(container.querySelector('tbody p')!.textContent).toBe(failed.result_message)
  expect(container.textContent).toContain('请求回执 #41')
  act(() => button('送审单 #41')!.click())
  await until(() => container.querySelectorAll('tbody tr').length === 1)
  expect(urls.some(url => url.includes('submission_id=41'))).toBe(true)
  expect(container.querySelector('a[href*="/oplog/export"]')?.getAttribute('href')).toContain('submission_id=41')
})

it('批次管理按状态查询他人批次，提供核对、交接和释放领取入口', async () => {
  const calls: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    calls.push(url)
    const status = url.includes(encodeURIComponent('待初审')) ? '待初审' : '待核对'
    return response([{ id: 18, batch_no: 'B18', folder_name: 'P001_企业_礼盒', kind: 'ingest',
      owner_id: 2, owner_name: '同事甲', status, display_status: status, updated_at: '2026-01-01T10:00:00Z' }])
  }))
  mount('/admin/maintenance?tab=batches')
  await until(() => !!button('更换责任人'))
  expect(calls[0]).toBe('/api/batches/summary?role=admin&status=' + encodeURIComponent('待核对'))
  expect(container.textContent).toContain('同事甲')
  expect(container.querySelector('a[href="/batches/18/review"]')).toBeTruthy()
  const state = container.querySelector('select')!
  act(() => { state.value = '待初审'; state.dispatchEvent(new Event('change', { bubbles: true })) })
  await until(() => !!container.querySelector('a[href="/review/18"]'))
  expect(button('更换责任人')).toBeUndefined()
})

it.each(['jobs', 'errors'])('在 %s 显示失败缩略图的原因、修复建议并重试', async tab => {
  const row = { id: 3, job_id: 3, object_id: 3, batch_id: 23, attempts: 1, status: 'failed',
    kind: 'thumb', error: '图片损坏或无法解码', reason: '图片损坏或无法解码', retry: 'system',
    retry_features: ['thumbnail.batch_generate'], updated_at: '2026-01-01T10:00:00Z' }
  const retries: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') { retries.push(url); return response({}) }
    return response(url === '/api/admin/jobs' ? [row] : { total: 1, items: [row] })
  }))
  mount('/admin/maintenance?tab=' + tab)
  await until(() => !!button('重试后台任务'))
  expect(container.textContent).toContain('图片损坏或无法解码')
  expect(container.textContent).toContain('重新提供可解码的原图')
  act(() => button('重试后台任务')!.click())
  await until(() => retries.length === 1)
  expect(retries).toEqual(['/api/admin/jobs/3/retry'])
})

it('缩略图生成功能暂停时仍能查看任务原因并禁止重试', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => response([{ id: 1, kind: 'thumb', status: 'failed', error: '临时读取失败',
    retry_features: ['thumbnail.batch_generate'], updated_at: '2026-01-01T10:00:00Z' }])))
  mount('/admin/maintenance?tab=jobs', false, { 'thumbnail.batch_generate': 'thumbnail.batch_generate' })
  await until(() => !!container.textContent?.includes('临时读取失败'))
  expect(button('重试后台任务')).toBeUndefined()
  expect(container.textContent).toContain('重试已暂停')
})
