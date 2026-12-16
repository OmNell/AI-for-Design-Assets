import type { Batch } from '../api/upload'

export function UploadQueueStatus({ batch, auto = false }: { batch: Batch; auto?: boolean }) {
  return <div role="status" className="mt-4 rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900">
    <p className="font-semibold">{batch.queue_ahead
      ? `前方还有 ${batch.queue_ahead} 个任务`
      : batch.resume_pending && auto ? '正在核对续传文件' : '等待开始上传'}</p>
    {batch.queue_reason && <p className="mt-1">服务器正在处理{batch.queue_reason}。</p>}
    {auto && <p className="mt-1">请保留此页面，轮到后会自动{batch.resume_pending ? '核对清单并继续上传' : '上传'}。取消排队会保留已上传的进度。</p>}
  </div>
}
