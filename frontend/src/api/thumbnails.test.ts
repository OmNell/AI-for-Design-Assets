import { afterEach, expect, it, vi } from 'vitest'
import { createThumbnailReader, getThumbnail } from './thumbnails'
import { useAuthStore } from '../stores/auth'

afterEach(() => { vi.unstubAllGlobals(); useAuthStore.getState().clear() })
const response = (detail: unknown, status = 404) => new Response(JSON.stringify({ detail }), { status })

it('旧服务缺少批量状态接口时只探测一次，后续从批次快照中提取缩略图字段', async () => {
  const snapshot = (status: string) => Response.json({ files: [
    { id: 3, thumb_status: status, thumb_error: null, rel_path: '原文件名.jpg', bytes_received: 10 },
  ] })
  const fetcher = vi.fn().mockResolvedValueOnce(response('Not Found'))
    .mockResolvedValueOnce(snapshot('running')).mockResolvedValueOnce(snapshot('done'))
  vi.stubGlobal('fetch', fetcher)
  const signal = new AbortController().signal
  const read = createThumbnailReader(2)
  expect(await read(signal)).toEqual([{ id: 3, thumb_status: 'running', thumb_error: null }])
  expect(await read(signal)).toEqual([{ id: 3, thumb_status: 'done', thumb_error: null }])
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/batches/2/thumbnail-status', '/api/batches/2', '/api/batches/2'])
  expect(fetcher.mock.lastCall?.[1]).toMatchObject({ credentials: 'same-origin', cache: 'no-store', signal })
})

it.each([401, 403, 404])('无权限或批次不存在（%i）时不降级查询批次详情', async status => {
  const fetcher = vi.fn().mockResolvedValue(Response.json({ code: 'batch_not_found' }, { status }))
  vi.stubGlobal('fetch', fetcher)
  expect(await createThumbnailReader(1)(new AbortController().signal)).toBeNull()
  expect(fetcher).toHaveBeenCalledTimes(1)
})

it('仅对服务明确确认的生成中响应延长等待，普通错误仍有限重试', async () => {
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(Response.json({ code: 'thumbnail_pending', detail: { retryable: true } }, { status: 404 }))
    .mockResolvedValueOnce(response('not found')).mockResolvedValueOnce(response({}, 503)))
  const signal = new AbortController().signal
  expect(await getThumbnail(1, 2, 1600, signal)).toMatchObject({ status: 'pending', generating: true })
  expect(await getThumbnail(1, 2, 1600, signal)).not.toHaveProperty('generating')
  expect(await getThumbnail(1, 2, 1600, signal)).not.toHaveProperty('generating')
})

it('缓存图片请求只携带本人 Cookie，并返回 JPEG Blob', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(new Blob(['jpeg'], { type: 'image/jpeg' })))
  vi.stubGlobal('fetch', fetcher)
  const signal = new AbortController().signal
  const result = await getThumbnail(2, 3, 300, signal)
  expect(fetcher).toHaveBeenCalledWith('/api/batches/2/thumbs/3/300', { credentials: 'same-origin', cache: 'no-store', signal })
  expect(result.status).toBe('ready')
  if (result.status === 'ready') expect(result.blob.type).toBe('image/jpeg')
})

it('未生成的 404 可重试；损坏文件的失败原因保留', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response({ retryable: true })).mockResolvedValueOnce(response({ retryable: false, reason: '图片损坏或无法解码' })))
  const signal = new AbortController().signal
  expect(await getThumbnail(1, 1, 300, signal)).toMatchObject({ status: 'pending' })
  expect(await getThumbnail(1, 1, 300, signal)).toEqual({ status: 'failed', message: '图片损坏或无法解码' })
})

it('Cookie 到期仅提示图片不可见，不清除正在上传的登录状态', async () => {
  useAuthStore.setState({ user: { id: 1, username: 'demo', display_name: null, enabled: true, roles: ['uploader'] }, initialized: true, notice: '' })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response(null, 401)))
  expect(await getThumbnail(1, 1, 300, new AbortController().signal)).toEqual({ status: 'failed', message: '登录后可查看缩略图' })
  expect(useAuthStore.getState().user?.username).toBe('demo')
})

it('网络/服务异常继续重试，请求取消向调用方传播', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValueOnce(new TypeError('offline')).mockResolvedValueOnce(response(null, 503)))
  const controller = new AbortController()
  expect(await getThumbnail(1, 1, 300, controller.signal)).toMatchObject({ status: 'pending' })
  expect(await getThumbnail(1, 1, 300, controller.signal)).toMatchObject({ status: 'pending' })
  controller.abort()
  const abort = new DOMException('已取消', 'AbortError')
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(abort))
  await expect(getThumbnail(1, 1, 300, controller.signal)).rejects.toBe(abort)
})
