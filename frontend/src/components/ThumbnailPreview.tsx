import { useState } from 'react'
import type { UploadFile } from '../api/upload'
import { useInView, useThumbnail } from './review/Thumb'

interface Props { batchId: number; file: UploadFile; retry?: boolean }

export function ThumbnailPreview({ batchId, file, retry }: Props) {
  if (file.thumb_status !== 'done') {
    const failed = file.thumb_status === 'failed'
    return <span role="status" className={`text-xs ${failed ? 'text-amber-800' : 'text-slate-500'}`}>
      {failed ? file.thumb_error || '缩略图生成失败' : '缩略图等待生成'}
    </span>
  }
  return <ReadyPreview key={`${batchId}:${file.id}:${file.fingerprint}`} batchId={batchId} file={file} retry={retry} />
}

function ReadyPreview({ batchId, file, retry }: Props) {
  const [ref, seen] = useInView<HTMLDivElement>()
  const [broken, setBroken] = useState(false)
  const state = useThumbnail(batchId, file.id, 300, file.fingerprint ?? '', { enabled: seen && !broken, retry })
  return <div ref={ref} className="flex min-h-16 min-w-16 max-w-64 shrink-0 items-center gap-3">
    {broken ? <span role="status" className="text-xs text-amber-800">缩略图无法显示，请刷新重试</span>
      : state.status === 'ready' ? <img src={state.url} alt={`${file.rel_path} 的缩略图`} width={64} height={64} className="h-16 w-16 rounded-xl bg-slate-50 object-contain" onError={() => setBroken(true)} />
      : <span role="status" className={`text-xs ${state.status === 'failed' ? 'text-amber-800' : 'text-slate-500'}`}>{state.message}</span>}
  </div>
}
