// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ArchiveRepairsPage, MaintenancePage } from './MaintenancePage'
import { FeatureAvailability } from '../components/FeatureVisibility'
import type { SystemParameters, UploadResources } from '../api/maintenance'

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

const settingsPath = '/admin/maintenance?tab=settings'
const parameters: SystemParameters = {
  session_hours: 12, chunk_mb: 8, parallel_files: 3, overdue_days: 5, cooling_days: 30,
  inspection_time: '02:00', backup_time: '03:00', timezone: 'Asia/Shanghai',
  upload_policy: { mode: 'custom', limit_mib: 0, adaptive: false, recover: 45, busy: 70, high: 85, critical: 95 },
}
const resources: UploadResources = {
  scope: 'container', cpu: 91.2, memory: 58.3, process_cpu: 108, process_rss: 1024 ** 3,
  mode: 'balanced', limit_mib: 12.5, adaptive: true, level: 2, bytes_per_second: 2.5 * 2 ** 20,
  received: 2 ** 20, total_bytes: 2 ** 21, files: 8, completed: 4, parallel: 1, chunk_bytes: 16 * 2 ** 20,
  task: '上传', waiting_uploads: 2, waiting_jobs: 3, running: ['thumb', 'field_index'],
}

function uploadField(label: string) {
  return [...container.querySelectorAll('fieldset label')].find(node => node.textContent?.startsWith(label))!
    .querySelector('input')!
}

function editUploadField(label: string, value: number) {
  const input = uploadField(label)
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, String(value))
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

it('旧服务未返回资源策略时，仍可编辑并保存原有参数，且不请求负载接口', async () => {
  const legacy = { ...parameters }
  delete legacy.upload_policy
  const writes: SystemParameters[] = []
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url !== '/api/settings/system') return new Response(null, { status: 404 })
    if (init.method === 'PUT') writes.push(JSON.parse(String(init.body)))
    return response(writes[0] ?? legacy)
  })
  vi.stubGlobal('fetch', fetcher)
  mount(settingsPath, false, {})
  await until(() => !!button('保存系统参数'))
  expect(container.textContent).toContain('登录会话小时数')
  expect(container.textContent).not.toContain('资源模式')
  editUploadField('分片大小', 16)
  editUploadField('上传并行', 2)
  act(() => button('保存系统参数')!.click())
  await until(() => container.textContent!.includes('已保存'))
  expect(writes).toEqual([{ ...legacy, chunk_mb: 16, parallel_files: 2 }])
  expect(fetcher.mock.calls.map(([url]) => url)).not.toContain('/api/admin/upload-resources')
})

it('预设同步分片、并行与限速，自定义参数随系统设置一起保存，等待响应时避免重复提交', async () => {
  const writes: SystemParameters[] = []
  let finish!: () => void
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url === '/api/admin/upload-resources') return response(resources)
    if (url === '/api/settings/system' && init.method === 'PUT') {
      const body = JSON.parse(String(init.body))
      writes.push(body)
      await new Promise<void>(resolve => { finish = resolve })
      return response(body)
    }
    return response(parameters)
  }))
  mount(settingsPath, false, {})
  await until(() => !!button('保存系统参数'))
  const mode = container.querySelector('fieldset select') as HTMLSelectElement
  const values = () => [mode.value, ...['分片大小', '上传并行', '总限速'].map(label => uploadField(label).valueAsNumber)]
  expect(values()).toEqual(['custom', 8, 3, 0])
  for (const [key, parallel, limit] of [['eco', 1, 10], ['balanced', 2, 0], ['performance', 3, 0]] as const) {
    act(() => { mode.value = key; mode.dispatchEvent(new Event('change', { bubbles: true })) })
    expect(values()).toEqual([key, 16, parallel, limit])
  }
  editUploadField('分片大小', 32)
  editUploadField('上传并行', 4)
  editUploadField('总限速', 20)
  expect(values()).toEqual(['custom', 32, 4, 20])
  act(() => uploadField('根据 CPU').click())
  editUploadField('高负载', 80)
  act(() => button('保存系统参数')!.click())
  await until(() => mode.matches(':disabled') && writes.length === 1)
  act(() => mode.form!.requestSubmit())
  finish()
  await until(() => container.textContent!.includes('已保存'))
  expect(writes).toEqual([{ ...parameters, chunk_mb: 32, parallel_files: 4,
    upload_policy: { ...parameters.upload_policy, adaptive: true, limit_mib: 20, high: 80 } }])
  expect(cache.getQueryData(['maintenance', 'system'])).toEqual(writes[0])
  editUploadField('总限速', 50)
  expect(container.textContent).not.toContain('已保存')
})

it('拦截无效 CPU 阈值，关闭自适应后不提交隐藏的无效值，监控失败仍可保存', async () => {
  const writes: SystemParameters[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url === '/api/admin/upload-resources') return new Response(null, { status: 503 })
    if (init.method === 'PUT') writes.push(JSON.parse(String(init.body)))
    return response(parameters)
  }))
  mount(settingsPath, false, {})
  await until(() => container.textContent!.includes('资源监控暂不可用'))
  act(() => uploadField('根据 CPU').click())
  editUploadField('恢复', 70)
  expect(button('保存系统参数')!.disabled).toBe(true)
  expect(container.textContent).toContain('依次递增')
  editUploadField('恢复', 40)
  expect(button('保存系统参数')!.disabled).toBe(false)
  editUploadField('保护', 101)
  expect(button('保存系统参数')!.disabled).toBe(true)
  act(() => uploadField('根据 CPU').click())
  expect(container.textContent).not.toContain('保护阈值')
  act(() => button('保存系统参数')!.click())
  await until(() => container.textContent!.includes('已保存'))
  expect(writes).toEqual([parameters])
})

it('停用系统参数编辑仍能查看负载与项目进度，直接提交表单也不发起写请求', async () => {
  const fetch = vi.fn(async (url: string, _init: RequestInit) => response(url === '/api/settings/system' ? parameters : resources))
  vi.stubGlobal('fetch', fetch)
  mount(settingsPath, false, { 'ops.system_settings_edit': 'ops.system_settings_edit' })
  await until(() => !!container.querySelector('progress'))
  const section = container.querySelector('[aria-label="服务器资源"]')!
  for (const text of ['容器 CPU', '91.2%', '108.0%', '1.0 GB', '2.50 MiB/s', '12.5 MiB/s', '高负载', '已完成 4 / 8',
    '最多并发 1', '批次缩略图、独立字段向量', '等待上传 2 个，后台排队 3 个', '无法显示 Windows 宿主机负载']) {
    expect(section.textContent).toContain(text)
  }
  expect(section.querySelector('progress')!.position).toBe(0.5)
  expect(button('保存系统参数')).toBeUndefined()
  expect(container.querySelectorAll('form input:enabled, form select:enabled')).toHaveLength(0)
  await act(async () => { uploadField('总限速').form!.requestSubmit() })
  expect(fetch.mock.calls.some(([, init]) => init.method === 'PUT')).toBe(false)
})

it('每三秒独立刷新监控，采样失效时显示固定配置，不覆盖编辑内容，离开后停止轮询', async () => {
  vi.useFakeTimers()
  let sampled = 0
  try {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url === '/api/settings/system') return response(parameters)
      return response(++sampled === 1 ? resources : { ...resources, scope: 'system', cpu: null,
        process_rss: null, files: 0, limit_mib: 0, running: [], task: null })
    }))
    cache.setQueryData(['maintenance', 'system'], parameters)
    mount(settingsPath, false, {})
    editUploadField('总限速', 30)
    const advance = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    await advance(2999)
    expect(sampled).toBe(1)
    await advance(10)
    expect(sampled).toBe(2)
    const section = container.querySelector('[aria-label="服务器资源"]')!
    expect(section.textContent).toContain('CPU 数据不可用，按固定配置运行')
    expect(section.textContent).toContain('当前没有项目在上传')
    expect(section.textContent).toContain('不限速')
    expect(section.querySelector('progress')).toBeNull()
    expect(uploadField('总限速').valueAsNumber).toBe(30)
    act(() => root.render(null))
    await advance(6000)
    expect(sampled).toBe(2)
  } finally {
    vi.useRealTimers()
  }
})

it('系统参数访问被拒绝时不发起资源监控请求', async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify({ message: '仅限管理员' }), { status: 403 }))
  vi.stubGlobal('fetch', fetch)
  mount(settingsPath, false, {})
  await until(() => container.textContent!.includes('仅限管理员'))
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(container.querySelector('form')).toBeNull()
})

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
