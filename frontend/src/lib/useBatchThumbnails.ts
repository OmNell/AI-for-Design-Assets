import { createContext, useEffect, useMemo, useState } from 'react'
import { createThumbnailReader, type ThumbnailState } from '../api/thumbnails'
import type { PreDescriptionProduct, UploadFile } from '../api/upload'

const delays = [2000, 5000, 10000, 15000]
const empty = new Map<number, ThumbnailState>()
const previewable = new Set(['已暂存', 'AI 处理中', 'AI 处理失败', '待核对', '已驳回', '待初审', '待终审', '入库中', '入库异常', '已入库'])
export const canPollThumbnails = (status: string) => previewable.has(status)
type ThumbnailSource = UploadFile | Pick<PreDescriptionProduct, 'batch_file_id' | 'thumb_status' | 'fingerprint'>
export const BatchThumbnailContext = createContext<ReadonlyMap<number, ThumbnailState>>(empty)

// 只在上传结束后查整批状态。输入文字、自动保存或刷新打标进度不应重置退避计时。
export function useBatchThumbnails(batchId: number, status?: string, source?: ThumbnailSource[], refresh = 0) {
  const pendingKey = useMemo(() => {
    if (!status || !canPollThumbnails(status) || !source) return ''
    return source.filter(item => item.thumb_status === 'pending' || item.thumb_status === 'running')
      .map(item => `${'batch_file_id' in item ? item.batch_file_id : item.id}:${item.fingerprint ?? ''}`).join(',')
  }, [source, status])
  const waiting = useMemo(() => pendingKey ? pendingKey.split(',').map(key => Number(key.split(':')[0])) : [], [pendingKey, refresh])
  const initial = useMemo(() => waiting.length ? new Map<number, ThumbnailState>(waiting.map(id =>
    [id, { id, thumb_status: 'pending', thumb_error: null }])) : empty, [waiting])
  const [result, setResult] = useState<{ batchId: number; waiting: number[]; states: Map<number, ThumbnailState> }>()
  useEffect(() => {
    if (!waiting.length) { setResult(undefined); return }
    const read = createThumbnailReader(batchId)
    let timer: ReturnType<typeof setTimeout>
    let current: AbortController | undefined
    let attempt = 0
    let errors = 0
    let finished = false
    const unavailable = (id: number) => ({ id, thumb_status: 'failed' as const, thumb_error: '缩略图状态暂不可用，请稍后刷新' })
    const failed = () => {
      setResult(previous => {
        const states = new Map(previous?.batchId === batchId && previous.waiting === waiting ? previous.states : [])
        for (const id of waiting) {
          const status = states.get(id)?.thumb_status
          if (status !== 'done' && status !== 'failed') states.set(id, unavailable(id))
        }
        return { batchId, waiting, states }
      })
      finished = true
    }
    const schedule = () => {
      if (!document.hidden && !finished) timer = setTimeout(poll, delays[Math.min(attempt, delays.length - 1)])
    }
    async function poll() {
      const controller = new AbortController()
      current = controller
      try {
        const files = await read(controller.signal)
        if (controller.signal.aborted) return
        if (!files) { failed(); return }
        const states = new Map(files.map(item => [item.id, item]))
        // 单张主图被移除时，其他主图仍可正常显示。
        for (const id of waiting) if (!states.get(id)?.thumb_status) states.set(id, unavailable(id))
        setResult({ batchId, waiting, states })
        errors = 0
        finished = !waiting.some(id => {
          const state = states.get(id)?.thumb_status
          return state === 'pending' || state === 'running'
        })
      } catch {
        if (controller.signal.aborted) return
        if (++errors >= 3) failed()
      }
      attempt++
      schedule()
    }
    const stop = () => { clearTimeout(timer); current?.abort() }
    const visibility = () => { stop(); schedule() }
    document.addEventListener('visibilitychange', visibility)
    schedule()
    return () => {
      stop()
      document.removeEventListener('visibilitychange', visibility)
    }
  }, [batchId, waiting])
  return result?.batchId === batchId && result.waiting === waiting ? result.states : initial
}
