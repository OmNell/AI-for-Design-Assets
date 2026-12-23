import { afterEach, expect, it, vi } from 'vitest'
import { createHash } from 'node:crypto'
import { Uploader, uploadOrder, resumePrefixes, waitForTurn } from './uploader'
import type { Batch } from '../api/upload'
import { ApiError } from '../api/client'
import * as api from '../api/upload'
vi.mock('../api/upload', () => ({ sendChunk: vi.fn(), completeFile: vi.fn(), getUploadState: vi.fn() }))
const batch = (): Batch => ({ id: 1, batch_no: 'B1', folder_name: 'P_企业_项目', original_folder_name: 'P_企业_项目', project_code: 'P', status: '上传中', queued: false, won: true, updated_at: '', directories: [], chunk_bytes: 4, parallel_files: 3, upload_token: 'fake-token', differences: null,
  files: [{ id: 1, rel_path: '单品/a.png', size: 10, mtime: 1, upload_status: 'pending', bytes_received: 0, fingerprint: null, thumb_status: null, thumb_error: null }] })
afterEach(() => { vi.useRealTimers(); vi.resetAllMocks(); vi.unstubAllGlobals() })

it('大文件续传通过工作线程核验完整前缀，取消即清理，旧浏览器回退到相同算法', async () => {
  const bytes = new Uint8Array(16 * 1024 * 1024 + 1)
  bytes[8 * 1024 * 1024] = 77
  bytes[bytes.length - 1] = 99
  const sample = new File([bytes], 'image.png', { lastModified: 1 })
  const file = { ...batch().files[0], bytes_received: bytes.length - 1, size: bytes.length }
  const inputs = [{ rel_path: file.rel_path, file: sample, is_dir: false }]
  const expected = { [file.rel_path]: { length: file.bytes_received,
    sha256: createHash('sha256').update(bytes.subarray(0, -1)).digest('hex') } }
  const terminate = vi.fn()
  const worker = { postMessage: vi.fn(), onmessage: vi.fn() }
  vi.stubGlobal('self', worker)
  await import('./resume.worker')
  vi.stubGlobal('Worker', class {
    terminate = terminate
    onmessage!: (event: { data: unknown }) => void
    postMessage(data: unknown) {
      worker.postMessage.mockImplementation(result => this.onmessage({ data: result }))
      void worker.onmessage({ data })
    }
  })
  expect(await resumePrefixes([file], inputs)).toEqual(expected)
  expect(worker.postMessage).toHaveBeenCalledTimes(1)
  expect(terminate).toHaveBeenCalledOnce()
  vi.stubGlobal('Worker', class { terminate = terminate; postMessage() {} })
  const controller = new AbortController()
  const proof = resumePrefixes([file], inputs, controller.signal)
  controller.abort()
  await expect(proof).rejects.toMatchObject({ name: 'AbortError' })
  expect(terminate).toHaveBeenCalledTimes(2)
  vi.stubGlobal('Worker', class { constructor() { throw new Error('模块不可用') } })
  expect(await resumePrefixes([file], inputs)).toEqual(expected)
})
it('按已收字节计算续传指纹，完整文件也要核对，未上传文件跳过', async () => {
  const bytes = Buffer.alloc(1024 * 1024 + 9, 1)
  bytes[1024 * 1024] = 2
  const source = new File([new Uint8Array(bytes)], '图.jpg', { lastModified: 1 })
  const files = [bytes.length - 5, bytes.length, 0].map((length, index) =>
    ({ ...batch().files[0], rel_path: String(index), size: bytes.length, bytes_received: length }))
  const entries = files.map(file => ({ rel_path: file.rel_path, is_dir: false, file: source }))
  const proofs = await resumePrefixes(files, entries)
  expect(Object.keys(proofs)).toEqual(['0', '1'])
  for (const file of files.slice(0, 2)) {
    expect(proofs[file.rel_path]).toEqual({ length: file.bytes_received,
      sha256: createHash('sha256').update(bytes.subarray(0, file.bytes_received)).digest('hex') })
  }
})

it('主图优先，其余按大小排序', () => {
  const base = batch().files[0]
  expect([{ ...base, rel_path: 'big', size: 100 }, { ...base, rel_path: 'small', size: 1 }, { ...base, rel_path: '单品/a.png', size: 200 }].sort(uploadOrder).map(e => e.rel_path)).toEqual(['单品/a.png', 'small', 'big'])
})
it('分片顺序、409 对齐、忽略已完成文件，完成状态正常返回', async () => {
  vi.mocked(api.sendChunk).mockRejectedValueOnce(new ApiError(409, 'upload_offset_conflict', '偏移', { bytes_received: 4 })).mockResolvedValueOnce({ bytes_received: 8 }).mockResolvedValueOnce({ bytes_received: 10 })
  vi.mocked(api.completeFile).mockResolvedValue({ ...batch(), status: '已暂存', files: [{ ...batch().files[0], bytes_received: 10, upload_status: 'done' }] })
  const result = await new Uploader(batch(), [{ rel_path: '单品/a.png', is_dir: false, file: new File(['0123456789'], 'a.png') }], () => undefined).run()
  expect(vi.mocked(api.sendChunk).mock.calls.map(args => args[2])).toEqual([0, 1, 2])
  expect(result.status).toBe('已暂存')
  expect(result.upload_token).toBeNull()
  const done = { ...batch(), files: [{ ...batch().files[0], upload_status: 'done' }] }
  await new Uploader(done, [], () => undefined).run()
  expect(api.completeFile).toHaveBeenCalledTimes(1)
})
it('可暂停，不发出后续分片', async () => {
  const job = new Uploader(batch(), [], () => undefined)
  job.stop()
  await expect(job.run()).rejects.toMatchObject({ name: 'AbortError' })
  expect(api.sendChunk).not.toHaveBeenCalled()
})
it('排队只轮询状态，到号保留原始凭据和清单再自动上传', async () => {
  vi.useFakeTimers()
  const queued = { ...batch(), queued: true, queue_ahead: 2 }
  vi.mocked(api.getUploadState)
    .mockResolvedValueOnce({ id: 1, queued: true, status: '上传中', queue_ahead: 1 })
    .mockResolvedValueOnce({ id: 1, queued: false, status: '上传中', queue_ahead: 0 })
  vi.mocked(api.sendChunk).mockResolvedValue({ bytes_received: 10 })
  vi.mocked(api.completeFile).mockResolvedValue({ ...batch(), status: '已暂存', files: [{ ...batch().files[0], bytes_received: 10, upload_status: 'done' }] })
  const update = vi.fn()
  const result = new Uploader(queued, [{ rel_path: '单品/a.png', is_dir: false, file: new File(['0123456789'], 'a.png') }], update).run()
  await vi.advanceTimersByTimeAsync(1000)
  expect(update).toHaveBeenCalledWith(expect.objectContaining({ queue_ahead: 1, queued: true }))
  expect(api.sendChunk).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(1000)
  expect((await result).status).toEqual('已暂存')
  expect(api.sendChunk).toHaveBeenCalledWith(1, 1, 0, expect.any(Blob), 'fake-token', expect.any(AbortSignal))
})
it('取消排队后忽略已发出轮询，不自动上传', async () => {
  vi.useFakeTimers()
  let release!: (value: Batch) => void
  vi.mocked(api.getUploadState).mockReturnValue(new Promise<Batch>(resolve => { release = resolve }))
  const update = vi.fn()
  const job = new Uploader({ ...batch(), queued: true }, [], update)
  const stopped = expect(job.run()).rejects.toMatchObject({ name: 'AbortError' })
  await vi.advanceTimersByTimeAsync(1000)
  job.stop()
  release(batch())
  await stopped
  expect(update).not.toHaveBeenCalled()
  expect(api.sendChunk).not.toHaveBeenCalled()
})
it('续传排队到号只交回核验控制权，服务重启导致中断时禁止发送分片', async () => {
  vi.useFakeTimers()
  const pending = { ...batch(), queued: true, resume_pending: true, queue_ahead: 1, upload_token: null }
  vi.mocked(api.getUploadState).mockResolvedValueOnce({ ...pending, queue_ahead: 0 })
    .mockResolvedValueOnce({ id: 1, queued: false, status: '上传中断' })
  const ready = waitForTurn(pending, new AbortController().signal, vi.fn())
  await vi.advanceTimersByTimeAsync(1000)
  expect(await ready).toMatchObject({ queued: true, resume_pending: true, upload_token: null })
  const interrupted = expect(new Uploader({ ...batch(), queued: true }, [], vi.fn()).run()).rejects.toThrow('上传已中断')
  await vi.advanceTimersByTimeAsync(1000)
  await interrupted
  expect(api.sendChunk).not.toHaveBeenCalled()
})
it('临时错误最多自动重试三次', async () => {
  vi.useFakeTimers()
  vi.mocked(api.sendChunk).mockRejectedValue(new ApiError(503, 'nas_unavailable', '暂时不可用'))
  const result = new Uploader(batch(), [{ rel_path: '单品/a.png', is_dir: false, file: new File(['0123456789'], 'a.png') }], () => undefined).run().catch(error => error)
  await vi.runAllTimersAsync()
  expect(await result).toBeInstanceOf(ApiError)
  expect(api.sendChunk).toHaveBeenCalledTimes(4)
  vi.useRealTimers()
})

function smallFiles(count: number, parallel = 2) {
  const sample = new File(['data'], 'sample')
  const base = batch().files[0]
  const files = Array.from({ length: count }, (_, i) => ({
    ...base, id: i + 1, rel_path: `资料/${String(i).padStart(5, '0')}.txt`, size: sample.size,
  }))
  const entries = files.map(file => ({ rel_path: file.rel_path, is_dir: false, file: sample }))
  const completion = (file: number, staged = false) => ({
    batch_id: 1, batch_status: staged ? '已暂存' : '上传中',
    file: { ...files[file - 1], bytes_received: sample.size, upload_status: 'done', fingerprint: 'digest-' + file },
  })
  return { value: { ...batch(), files, parallel_files: parallel }, entries, completion }
}

it('并发回执乱序时先合并对应文件，最后一份回执到齐才进入已暂存，也不会重复启动', async () => {
  vi.useFakeTimers()
  const { value, entries, completion } = smallFiles(2)
  const progress = vi.fn()
  let finish!: () => void
  vi.mocked(api.sendChunk).mockResolvedValue({ bytes_received: 4 })
  vi.mocked(api.completeFile).mockImplementation(async (_, file) => {
    if (file === 1) await new Promise<void>(resolve => { finish = resolve })
    return completion(file, file === 2)
  })
  const job = new Uploader(value, entries, vi.fn(), progress)
  const result = job.run()
  expect(job.run()).toBe(result)
  await vi.advanceTimersByTimeAsync(249)
  expect(progress).not.toHaveBeenCalled()
  expect(job.snapshot().status).toBe('上传中')
  expect(job.page(0, 2).map(file => file.upload_status)).toEqual(['partial', 'done'])
  await vi.advanceTimersByTimeAsync(1)
  expect(progress).toHaveBeenCalledExactlyOnceWith(8)
  finish()
  const final = await result
  expect(final.status).toBe('已暂存')
  expect(final.upload_token).toBeNull()
  expect(final.files.map(file => file.fingerprint)).toEqual(['digest-1', 'digest-2'])
  expect(value.files.every(file => file.bytes_received === 0)).toBe(true)
  expect(api.completeFile).toHaveBeenCalledTimes(2)
  expect(vi.getTimerCount()).toBe(0)
})

it('动态并发只影响后续调度，持续传输不被中断，恢复不超过批次上限', async () => {
  vi.useFakeTimers()
  const { value, entries, completion } = smallFiles(6)
  const active = new Set<number>()
  const release = new Map<number, () => void>()
  vi.mocked(api.sendChunk).mockImplementation(async (_, file) => {
    active.add(file)
    return { bytes_received: 4, parallel_files: file <= 2 ? 1 : 9 }
  })
  vi.mocked(api.completeFile).mockImplementation(async (_, file) => {
    await new Promise<void>(resolve => release.set(file, resolve))
    active.delete(file)
    return completion(file, file === 6)
  })
  const result = new Uploader(value, entries, vi.fn()).run()
  await vi.advanceTimersByTimeAsync(0)
  expect([...active]).toEqual([1, 2])
  for (const [index, expected] of [[1, [2]], [2, [3]], [3, [4, 5]], [4, [5, 6]], [5, [6]], [6, []]] as const) {
    release.get(index)!()
    await vi.advanceTimersByTimeAsync(0)
    expect([...active]).toEqual(expected)
  }
  expect((await result).status).toBe('已暂存')
})

it('5000 个小文件按路径索引，回执只处理本文件，快速完成时无残留进度定时器', async () => {
  vi.useFakeTimers()
  const { value, entries, completion } = smallFiles(5000)
  const find = vi.spyOn(entries, 'find')
  const progress = vi.fn()
  vi.mocked(api.sendChunk).mockResolvedValue({ bytes_received: 4 })
  vi.mocked(api.completeFile).mockImplementation(async (_, file) => completion(file, file === entries.length))
  const final = await new Uploader(value, entries, vi.fn(), progress).run()
  expect(find).not.toHaveBeenCalled()
  expect(api.completeFile).toHaveBeenCalledTimes(entries.length)
  expect(final.files.every(file => file.fingerprint === 'digest-' + file.id)).toBe(true)
  expect(progress).not.toHaveBeenCalled()
  expect(vi.getTimerCount()).toBe(0)
})

it('暂停取消重试等待和排队计时器，已发出的完成回执不能覆盖暂停状态', async () => {
  vi.useFakeTimers()
  const { value, entries, completion } = smallFiles(1)
  const waiting = new Uploader({ ...value, queued: true }, entries, vi.fn())
  const queued = waiting.run()
  waiting.stop()
  await expect(queued).rejects.toMatchObject({ name: 'AbortError' })
  expect(vi.getTimerCount()).toBe(0)
  vi.mocked(api.sendChunk).mockResolvedValue({ bytes_received: 4 })
  let finish!: () => void
  vi.mocked(api.completeFile).mockImplementation(async () => {
    await new Promise<void>(resolve => { finish = resolve })
    return completion(1, true)
  })
  const job = new Uploader(value, entries, vi.fn(), vi.fn())
  const result = job.run()
  await vi.advanceTimersByTimeAsync(0)
  job.stop()
  expect(vi.getTimerCount()).toBe(0)
  expect(vi.mocked(api.completeFile).mock.calls[0][3].aborted).toBe(true)
  finish()
  await expect(result).rejects.toMatchObject({ name: 'AbortError' })
  expect(job.snapshot().files[0].upload_status).toBe('partial')
})

it('拒绝错批次、错文件、错误偏移或未完成回执', async () => {
  const { value, entries, completion } = smallFiles(2, 1)
  vi.mocked(api.sendChunk).mockResolvedValue({ bytes_received: 4 })
  const done = completion(1, true)
  for (const bad of [{ ...done, batch_id: 2 }, completion(2, true),
    { ...done, file: { ...done.file, bytes_received: 3 } }, { ...done, file: { ...done.file, upload_status: 'partial' } }]) {
    vi.mocked(api.completeFile).mockResolvedValueOnce(bad)
    await expect(new Uploader(value, entries, vi.fn()).run()).rejects.toThrow('文件完成回执不一致')
  }
})

it('同偏移重复分片内容不一致时必须停传，不按普通 409 跳过', async () => {
  const { value, entries } = smallFiles(1)
  vi.mocked(api.sendChunk).mockRejectedValue(new ApiError(409, 'chunk_content_mismatch', '内容冲突', { bytes_received: 4 }))
  await expect(new Uploader(value, entries, vi.fn()).run()).rejects.toThrow('内容冲突')
  expect(api.completeFile).not.toHaveBeenCalled()
})

it('仅收到文件完成回执没有批次暂存确认时不提前结束', async () => {
  const { value, entries, completion } = smallFiles(1)
  vi.mocked(api.sendChunk).mockResolvedValue({ bytes_received: 4 })
  vi.mocked(api.completeFile).mockResolvedValue(completion(1))
  await expect(new Uploader(value, entries, vi.fn()).run()).rejects.toThrow('未收到批次暂存确认')
})
