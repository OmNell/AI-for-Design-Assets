// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { expect, it, vi } from 'vitest'
import { FieldIndexPanel } from './FieldIndexPanel'

it('字段索引只在确认后启动，未核验完不允许切换，完成后可以退回综合向量', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const base = '/api/admin/field-indexes'
  const operations: string[] = []
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true)
  const row = { generation: 2, status: 'candidate', running: false, total: 18, ready: 15, products: 3,
    products_ready: 2, paused: false, input_tokens: 25, calls: 13, requests_per_second: 4,
    failures: 3, error: '向量调用失败', verified: false }
  vi.stubGlobal('fetch', vi.fn(async (url: string, options?: RequestInit) => {
    if (options?.method === 'POST') {
      operations.push(url)
      if (url === base) expect(JSON.parse(String(options.body))).toEqual({ requests_per_second: 4 })
      if (url.endsWith('/retry')) Object.assign(row, { verified: true, ready: 18, products_ready: 3, failures: 0, error: null })
      if (url.endsWith('/switch')) row.status = 'formal'
      if (url.endsWith('/disable')) row.status = 'rollback'
    }
    return new Response(JSON.stringify({ model_generation: 1, fields: 18, products: 3,
      estimated_calls: 14, estimated_input_tokens: 30, indexes: operations.length ? [row] : [] }))
  }))
  const button = (label: string) => [...host.querySelectorAll('button')].find(b => b.textContent === label)
  const wait = async (condition: () => boolean) => {
    for (let i = 0; i < 60 && !condition(); i++) {
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
    }
    expect(condition()).toBe(true)
  }
  try {
    act(() => root.render(<QueryClientProvider client={client}>
      <FieldIndexPanel generation={1} rebuild canSwitch />
    </QueryClientProvider>))
    await wait(() => !!button('构建字段索引'))
    expect(host.textContent).toContain('预计新增 14 次调用')
    act(() => button('构建字段索引')!.click())
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(operations).toEqual([])
    act(() => button('构建字段索引')!.click())
    await wait(() => !!button('重试未完成字段'))
    expect(button('启用字段索引')?.disabled).toBe(true)
    act(() => button('重试未完成字段')!.click())
    await wait(() => button('启用字段索引')?.disabled === false)
    act(() => button('启用字段索引')!.click())
    await wait(() => !!button('回到综合向量'))
    act(() => button('回到综合向量')!.click())
    await wait(() => !!button('回滚到此代'))
    expect(operations).toEqual([base, base + '/2/retry', base + '/2/switch', base + '/2/disable'])
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
