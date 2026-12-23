import { useContext, useEffect, useRef, useState } from 'react'
import { getThumbnail, type ThumbnailSize } from '../../api/thumbnails'
import { BatchThumbnailContext } from '../../lib/useBatchThumbnails'

export type ThumbState = { status: 'ready'; url: string } | { status: 'pending' | 'failed'; message: string }
const delays = [2000, 5000, 10000, 15000]

/** 仅为可见页读取缓存图，短暂故障有限退避，卸载或换图时释放 Blob。 */
export function useThumbnail(batchId: number, fileId: number, size: ThumbnailSize, version: string,
  { enabled = true, retry = true }: { enabled?: boolean; retry?: boolean } = {}): ThumbState {
  const [state, setState] = useState<ThumbState>({ status: 'pending', message: '缩略图生成中' })
  const file = useContext(BatchThumbnailContext).get(fileId)
  const blocked = !!file && file.thumb_status !== 'done'
  useEffect(() => {
    if (!enabled || blocked) return
    let current: AbortController | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    let objectUrl: string | null = null
    let attempts = 0
    let errors = 0
    let finished = false
    setState({ status: 'pending', message: '缩略图生成中' })
    const load = async () => {
      if (document.hidden || finished) return
      const controller = new AbortController()
      current = controller
      let generating = false
      try {
        const result = await getThumbnail(batchId, fileId, size, controller.signal)
        if (controller.signal.aborted) return
        if (result.status === 'ready') {
          objectUrl = URL.createObjectURL(result.blob)
          setState({ status: 'ready', url: objectUrl })
        } else setState(result)
        if (result.status !== 'pending') { finished = true; return }
        generating = result.generating === true
      } catch {
        if (controller.signal.aborted) return
      }
      // 上传中可直接展示已就绪的图。缓存状态滞后时，等上传结束后再读取。
      if (!retry) {
        finished = true
        setState({ status: 'pending', message: '缩略图等待生成' })
        return
      }
      // 缓存重建时状态可能已就绪，但图片接口仍明确告知在生成。仅对故障限制重试次数。
      errors = generating ? 0 : errors + 1
      if (errors <= delays.length) timer = setTimeout(load, delays[Math.min(attempts++, delays.length - 1)])
      else {
        finished = true
        setState({ status: 'failed', message: '缩略图暂不可用，请稍后刷新' })
      }
    }
    const stop = () => { current?.abort(); clearTimeout(timer) }
    const visibility = () => { stop(); void load() }
    document.addEventListener('visibilitychange', visibility)
    void load()
    return () => {
      stop()
      document.removeEventListener('visibilitychange', visibility)
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [batchId, fileId, size, version, enabled, blocked, retry])
  if (blocked) return file.thumb_status === 'failed'
    ? { status: 'failed', message: file.thumb_error || '缩略图生成失败' }
    : { status: 'pending', message: '缩略图生成中' }
  return state
}

/** 进入视口后才请求，60 张以上的列表不会一次发出全部图片请求。 */
export function useInView<T extends Element>(): [React.RefObject<T>, boolean] {
  const ref = useRef<T>(null)
  const [seen, setSeen] = useState(typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    const element = ref.current
    if (seen || !element) return
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { setSeen(true); observer.disconnect() }
    }, { rootMargin: '200px' })
    observer.observe(element)
    return () => observer.disconnect()
  }, [seen])
  return [ref, seen]
}

interface Props { batchId: number; fileId: number; version: string; size?: ThumbnailSize; alt: string; className?: string }
export function Thumb({ batchId, fileId, version, size = 300, alt, className = 'h-12 w-12' }: Props) {
  const [ref, seen] = useInView<HTMLSpanElement>()
  const state = useThumbnail(batchId, fileId, size, version, { enabled: seen })
  return <span ref={ref} className={`flex shrink-0 items-center justify-center overflow-hidden rounded-lg bg-slate-50 text-center text-[10px] text-slate-500 ${className}`}>
    {state.status === 'ready' ? <img src={state.url} alt={alt} draggable={false} decoding="async" className="h-full w-full object-contain" /> :
      <span title={state.message}>{state.status === 'failed' ? '无缩略图' : '生成中'}</span>}
  </span>
}
