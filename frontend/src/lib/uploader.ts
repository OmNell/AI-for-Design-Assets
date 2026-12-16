import { ApiError } from '../api/client'
import { completeFile, getUploadState, sendChunk, type Batch, type UploadFile } from '../api/upload'
import type { LocalEntry } from './dirReader'

export async function resumePrefixes(files: UploadFile[], entries: LocalEntry[], signal?: AbortSignal) {
  const { sha256 } = await import('@noble/hashes/sha2')
  const { bytesToHex } = await import('@noble/hashes/utils')
  const sources = new Map(entries.map(entry => [entry.rel_path, entry.file]))
  const prefixes: Record<string, { length: number; sha256: string }> = Object.create(null)
  for (const record of files) {
    const source = sources.get(record.rel_path)
    if (!source || !record.bytes_received || source.size !== record.size || source.lastModified !== record.mtime) continue
    const hash = sha256.create()
    const chunk = 1024 * 1024
    for (let offset = 0; offset < record.bytes_received; offset += chunk) {
      signal?.throwIfAborted()
      const block = source.slice(offset, Math.min(offset + chunk, record.bytes_received))
      hash.update(new Uint8Array(await block.arrayBuffer()))
    }
    prefixes[record.rel_path] = { length: record.bytes_received, sha256: bytesToHex(hash.digest()) }
  }
  signal?.throwIfAborted()
  return prefixes
}

export function uploadOrder(a: UploadFile, b: UploadFile): number {
  const main = (value: UploadFile) => /^(套装|单品)\//.test(value.rel_path) ? 0 : 1
  return main(a) - main(b) || a.size - b.size || a.rel_path.localeCompare(b.rel_path)
}

async function retryUpload<T>(signal: AbortSignal, action: () => Promise<T>): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    signal.throwIfAborted()
    try { return await action() }
    catch (error: unknown) {
      if (signal.aborted || error instanceof ApiError && error.status >= 400 && error.status < 500 || attempt >= 3) throw error
      await new Promise(resolve => setTimeout(resolve, 300 * (attempt + 1)))
    }
  }
}

// 只轮询排队信息。清单、文件和上传凭据均保留在本页面内存中。
export async function waitForTurn(batch: Batch, signal: AbortSignal, update: (batch: Batch) => void): Promise<Batch> {
  const resuming = Boolean(batch.resume_pending)
  while (batch.queued) {
    signal.throwIfAborted()
    await new Promise(resolve => setTimeout(resolve, 1000))
    const turn = await retryUpload(signal, () => getUploadState(batch.id, batch.upload_token))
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
  stop() { this.controller.abort() }
  get stopped() { return this.controller.signal.aborted }
  constructor(private batch: Batch, private entries: LocalEntry[], private update: (batch: Batch) => void) { this.originalToken = batch.upload_token ?? '' }
  async run(): Promise<Batch> {
    if (this.batch.resume_pending) throw new Error('请先核对续传清单')
    if (this.batch.queued) this.batch = await waitForTurn(this.batch, this.controller.signal, this.update)
    if (this.stopped) throw new DOMException('已暂停', 'AbortError')
    const files = [...this.batch.files].sort(uploadOrder)
    let cursor = 0
    const worker = async () => {
      while (cursor < files.length && !this.stopped) {
        const record = files[cursor++]
        if (record.upload_status === 'done') continue
        const local = this.entries.find(e => e.rel_path === record.rel_path)?.file
        if (!local) throw new Error('本地清单缺少文件，请重新拖入')
        let conflicts = 0
        while (record.bytes_received < record.size) {
          const offset = record.bytes_received
          try {
            const result = await retryUpload(this.controller.signal, () => sendChunk(this.batch.id, record.id, Math.floor(offset / this.batch.chunk_bytes), local.slice(offset, Math.min(offset + this.batch.chunk_bytes, local.size)), this.token, this.controller.signal))
            record.bytes_received = result.bytes_received
            conflicts = 0
            record.upload_status = 'partial'
            this.patch(record)
          } catch (error: unknown) {
            if (error instanceof ApiError && error.status === 409 && error.detail && typeof error.detail === 'object' && 'bytes_received' in error.detail && typeof error.detail.bytes_received === 'number') {
              const received = error.detail.bytes_received
              if (received < 0 || received > record.size || received !== record.size && received % this.batch.chunk_bytes !== 0 || ++conflicts > 3) throw new Error('服务端偏移无法对齐，请重新继续上传')
              record.bytes_received = received
              this.patch(record)
            } else throw error
          }
        }
        const done = await retryUpload(this.controller.signal, () => completeFile(this.batch.id, record.id, this.token))
        // 并行请求的快照可能较旧；只合并该文件，不回退其他文件的字节进度。
        const completed = done.files.find(item => item.id === record.id)!
        Object.assign(record, completed)
        this.patch(record)
        if (done.status === '已暂存') {
          this.batch.status = done.status
          this.batch.upload_token = null
          this.update({ ...this.batch })
        }
      }
    }
    try { await Promise.all(Array.from({ length: this.batch.parallel_files }, worker)) }
    catch (error: unknown) { this.stop(); throw error }
    return this.batch
  }
  private get token(): string { return this.originalToken }
  private originalToken = ''
  private patch(record: UploadFile) {
    this.batch = { ...this.batch, files: this.batch.files.map(item => item.id === record.id ? { ...record } : item) }
    this.update(this.batch)
  }
}
