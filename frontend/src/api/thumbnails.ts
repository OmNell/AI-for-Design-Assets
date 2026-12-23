import type { UploadFile } from './upload'

export type ThumbnailSize = 300 | 1600 | 1024
export type ThumbnailState = Pick<UploadFile, 'id' | 'thumb_status' | 'thumb_error'>

// 每轮查询只探测一次新接口。旧服务改读批次详情，仅合并缩略图字段，避免覆盖正在编辑的内容。
export function createThumbnailReader(batchId: number) {
  const batch = `/api/batches/${batchId}`
  let path = batch + '/thumbnail-status'
  return async (signal: AbortSignal): Promise<ThumbnailState[] | null> => {
    const options: RequestInit = { credentials: 'same-origin', cache: 'no-store', signal }
    let response = await fetch(path, options)
    if (response.status === 404 && path !== batch) {
      const error = await response.json().catch(() => null)
      if (error?.code === 'batch_not_found' || signal.aborted) return null
      path = batch
      response = await fetch(path, options)
    }
    if (response.status >= 400 && response.status < 500) return null
    if (!response.ok) throw new Error('缩略图状态暂不可用')
    const { files } = await response.json() as { files: ThumbnailState[] }
    return files.map(({ id, thumb_status, thumb_error }) => ({ id, thumb_status, thumb_error }))
  }
}
export type ThumbnailResult =
  | { status: 'ready'; blob: Blob }
  | { status: 'pending'; message: string; generating?: boolean }
  | { status: 'failed'; message: string }

const pending = (): ThumbnailResult => ({ status: 'pending', message: '缩略图生成中' })

// 图片缓存使用登录 Cookie；图片请求失败不改变独立上传任务的登录状态。
export async function getThumbnail(batchId: number, fileId: number, size: ThumbnailSize, signal: AbortSignal): Promise<ThumbnailResult> {
  let response: Response
  try {
    response = await fetch(`/api/batches/${batchId}/thumbs/${fileId}/${size}`, { credentials: 'same-origin', cache: 'no-store', signal })
  } catch (error: unknown) {
    if (signal.aborted) throw error
    return { status: 'pending', message: '缩略图暂不可用，正在重试' }
  }
  if (response.ok) {
    const blob = await response.blob()
    return blob.size ? { status: 'ready', blob } : pending()
  }
  if (response.status === 401) return { status: 'failed', message: '登录后可查看缩略图' }
  if (response.status === 403) return { status: 'failed', message: '无权查看缩略图' }
  const body: unknown = await response.json().catch(() => null)
  const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : null
  if (response.status === 404 && detail && typeof detail === 'object' && 'retryable' in detail) {
    if (detail.retryable === false) {
      const reason = 'reason' in detail && typeof detail.reason === 'string' ? detail.reason : '缩略图生成失败'
      return { status: 'failed', message: reason }
    }
    if (detail.retryable === true && body && typeof body === 'object' && 'code' in body && body.code === 'thumbnail_pending') {
      return { status: 'pending', message: '缩略图生成中', generating: true }
    }
  }
  if (response.status === 404 || response.status >= 500) return pending()
  return { status: 'failed', message: '缩略图无法显示，请刷新重试' }
}
