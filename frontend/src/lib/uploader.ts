import { ApiError } from '../api/client'
import { completeFile, getUploadState, sendChunk, type Batch, type UploadFile } from '../api/upload'
import type { LocalEntry } from './dirReader'
import type { PrefixInput, Prefixes } from './resumeProofs'

// 同一轮续传只创建一个工作线程。传递 File 引用，在工作线程内逐段读取。
function hashOffThread(inputs: PrefixInput[], signal?: AbortSignal): Promise<Prefixes | null> {
  return new Promise((resolve, reject) => {
    let worker: Worker
    try {
      worker = new Worker(new URL('./resume.worker.ts', import.meta.url), { type: 'module' })
    } catch { resolve(null); return }
    const cleanup = () => {
      signal?.removeEventListener('abort', cancel)
      worker.terminate()
    }
    const cancel = () => { cleanup(); reject(signal?.reason) }
    const fallback = () => { cleanup(); resolve(null) }
    signal?.addEventListener('abort', cancel, { once: true })
    worker.onerror = fallback
    worker.onmessageerror = fallback
    worker.onmessage = ({ data }: MessageEvent<{ prefixes: Prefixes } | { error: string }>) => {
      cleanup()
      if ('error' in data) reject(new Error(data.error))
      else resolve(data.prefixes)
    }
    try { worker.postMessage(inputs) } catch { fallback() }
  })
}

export async function resumePrefixes(files: UploadFile[], entries: LocalEntry[], signal?: AbortSignal) {
  signal?.throwIfAborted()
  const sources = new Map(entries.map(entry => [entry.rel_path, entry.file]))
  const inputs: PrefixInput[] = []
  let total = 0
  for (const record of files) {
    const source = sources.get(record.rel_path)
    if (!source || !record.bytes_received || source.size !== record.size || source.lastModified !== record.mtime) continue
    inputs.push({ path: record.rel_path, file: source, length: record.bytes_received })
    total += record.bytes_received
  }
  if (!total) return {} as Prefixes
  if (total >= 16 * 1024 * 1024 && typeof Worker !== 'undefined') {
    const result = await hashOffThread(inputs, signal)
    signal?.throwIfAborted()
    if (result) return result
  }
  // 小清单、旧浏览器或模块加载失败时使用同一套流式算法。
  const { hashPrefixes } = await import('./resumeProofs')
  return hashPrefixes(inputs, signal)
}

export function uploadOrder(a: UploadFile, b: UploadFile): number {
  const main = (value: UploadFile) => /^(套装|单品)\//.test(value.rel_path) ? 0 : 1
  return main(a) - main(b) || a.size - b.size || a.rel_path.localeCompare(b.rel_path)
}

function wait(signal: AbortSignal, milliseconds: number): Promise<void> {
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal.reason) }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort)
      resolve()
    }, milliseconds)
    signal.addEventListener('abort', abort, { once: true })
  })
}

async function retryUpload<T>(signal: AbortSignal, action: () => Promise<T>): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted()
    try { return await action() }
    catch (error: unknown) {
      if (signal.aborted || error instanceof ApiError && error.status >= 400 && error.status < 500 || attempt >= 3) throw error
      await wait(signal, 300 * (attempt + 1))
    }
  }
}

// 只轮询排队信息。清单、文件和上传凭据均保留在本页面内存中。
export async function waitForTurn(batch: Batch, signal: AbortSignal, update: (batch: Batch) => void): Promise<Batch> {
  const resuming = Boolean(batch.resume_pending)
  while (batch.queued) {
    signal.throwIfAborted()
    await wait(signal, 1000)
    const turn = await retryUpload(signal, () => getUploadState(batch.id, batch.upload_token, signal))
    signal.throwIfAborted()
    batch = { ...batch, ...turn, upload_token: batch.upload_token }
    update(batch)
    if (batch.status !== '上传中' || Boolean(batch.resume_pending) !== resuming) {
      throw new Error('上传已中断或已在其他页面操作，请重新打开批次查看进度')
    }
    if (resuming && batch.queue_ahead === 0) break
  }
  return batch
}

export class Uploader {
  private controller = new AbortController()
  private task?: Promise<Batch>
  private timer?: ReturnType<typeof setTimeout>
  private sources: Map<string, File | undefined>
  private files: UploadFile[]
  private received: number
  private parallel: number
  private staged = false

  constructor(private batch: Batch, entries: LocalEntry[], private update: (batch: Batch) => void,
    private progress?: (received: number) => void) {
    this.sources = new Map(entries.map(entry => [entry.rel_path, entry.file]))
    this.files = batch.files.slice()
    this.received = this.files.reduce((sum, file) => sum + file.bytes_received, 0)
    this.parallel = batch.parallel_files
  }

  get stopped() { return this.controller.signal.aborted }
  get bytesReceived() { return this.received }
  stop() {
    this.controller.abort()
    clearTimeout(this.timer)
  }
  // 运行期间只读取当前可见页。停止后才把完整文件列表交回 React。
  page(start: number, end: number) { return this.files.slice(start, end) }
  snapshot(): Batch { return { ...this.batch, files: this.files } }
  run(): Promise<Batch> { return this.task ??= this.transfer() }

  private async transfer(): Promise<Batch> {
    try {
      const { signal } = this.controller
      signal.throwIfAborted()
      if (this.batch.resume_pending) throw new Error('请先核对续传清单')
      if (this.batch.queued) await waitForTurn(this.batch, signal, batch => {
        this.batch = batch
        this.update(batch)
      })
      signal.throwIfAborted()
      const pending = this.files.map((file, index) => ({ file, index }))
        .filter(item => item.file.upload_status !== 'done')
        .sort((a, b) => uploadOrder(a.file, b.file))
      // 并发降低时等在途文件自然结束，不中断分片。升高后再填充空位。
      let next = 0
      let active = 0
      await new Promise<void>((resolve, reject) => {
        const dispatch = () => {
          if (this.stopped) return reject(signal.reason)
          while (active < this.parallel && next < pending.length) {
            active++
            void this.upload(pending[next++].index).then(() => {
              active--
              dispatch()
            }, error => {
              this.stop()
              reject(error)
            })
          }
          if (!active) resolve()
        }
        dispatch()
      })
      signal.throwIfAborted()
      // 最后提交的请求可能最先返回。所有文件的回执到齐后才切换到已暂存。
      if (pending.length && !this.staged) throw new Error('未收到批次暂存确认，请重新核对上传进度')
      if (this.staged) this.batch = { ...this.batch, status: '已暂存', upload_token: null }
      return this.snapshot()
    } catch (error) {
      this.stop()
      throw error
    } finally {
      this.sources.clear()
      clearTimeout(this.timer)
    }
  }

  private patch(index: number, file: UploadFile) {
    this.received += file.bytes_received - this.files[index].bytes_received
    this.files[index] = file
    if (this.progress && this.timer === undefined) {
      this.timer = setTimeout(() => {
        this.timer = undefined
        if (!this.stopped) this.progress?.(this.received)
      }, 250)
    }
  }

  private async upload(index: number) {
    const { signal } = this.controller
    const { chunk_bytes: chunk, id, upload_token: token, parallel_files: max } = this.batch
    const record = this.files[index]
    const local = this.sources.get(record.rel_path)
    if (!local || local.size !== record.size) throw new Error('本地文件缺失或大小已变化，请重新拖入')
    let offset = record.bytes_received
    let conflicts = 0
    while (offset < record.size) {
      const end = Math.min(offset + chunk, local.size)
      try {
        const reply = await retryUpload(signal, () => sendChunk(id, record.id, Math.floor(offset / chunk),
          local.slice(offset, end), token ?? '', signal))
        signal.throwIfAborted()
        if (!Number.isSafeInteger(reply.bytes_received) || reply.bytes_received < end || reply.bytes_received > record.size
          || reply.bytes_received !== record.size && reply.bytes_received % chunk !== 0) throw new Error('分片回执偏移异常，请重新继续上传')
        offset = reply.bytes_received
        this.parallel = reply.parallel_files && Number.isInteger(reply.parallel_files)
          ? Math.min(max, Math.max(1, reply.parallel_files)) : max
        conflicts = 0
      } catch (error: unknown) {
        if (!(error instanceof ApiError && error.status === 409 && error.code === 'upload_offset_conflict' && error.detail && typeof error.detail === 'object'
          && 'bytes_received' in error.detail && typeof error.detail.bytes_received === 'number')) throw error
        signal.throwIfAborted()
        const received = error.detail.bytes_received
        if (!Number.isSafeInteger(received) || received < 0 || received > record.size ||
          received !== record.size && received % chunk !== 0 || ++conflicts > 3) throw new Error('服务端偏移无法对齐，请重新继续上传')
        offset = received
      }
      this.patch(index, { ...record, bytes_received: offset, upload_status: 'partial' })
    }
    const done = await retryUpload(signal, () => completeFile(id, record.id, token ?? '', signal))
    signal.throwIfAborted()
    const completed = 'file' in done ? done.file : done.files.find(item => item.id === record.id)
    if (('file' in done ? done.batch_id : done.id) !== id || !completed || completed.id !== record.id
      || completed.upload_status !== 'done' || completed.bytes_received !== record.size) {
      throw new Error('文件完成回执不一致，请重新核对清单')
    }
    this.patch(index, completed)
    if (('file' in done ? done.batch_status : done.status) === '已暂存') this.staged = true
  }
}
