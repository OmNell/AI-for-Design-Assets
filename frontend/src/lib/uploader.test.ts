import { afterEach, expect, it, vi } from 'vitest'
import { createHash } from 'node:crypto'
import { Uploader, uploadOrder, resumePrefixes, waitForTurn } from './uploader'
import type { Batch } from '../api/upload'
import { ApiError } from '../api/client'
import * as api from '../api/upload'
vi.mock('../api/upload', () => ({ sendChunk: vi.fn(), completeFile: vi.fn(), getUploadState: vi.fn() }))
const batch = (): Batch => ({ id: 1, batch_no: 'B1', folder_name: 'P_企业_项目', original_folder_name: 'P_企业_项目', project_code: 'P', status: '上传中', queued: false, won: true, updated_at: '', directories: [], chunk_bytes: 4, parallel_files: 3, upload_token: 'fake-token', differences: null,
  files: [{ id: 1, rel_path: '单品/a.png', size: 10, mtime: 1, upload_status: 'pending', bytes_received: 0, fingerprint: null, thumb_status: null, thumb_error: null }] })
afterEach(() => { vi.useRealTimers(); vi.resetAllMocks() })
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
