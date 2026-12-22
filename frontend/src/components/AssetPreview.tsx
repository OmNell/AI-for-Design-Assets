import { useEffect, useState } from 'react'
import { ApiError } from '../api/client'
import { getPreview } from '../api/catalog'
import { nasPreviewUrl } from '../api/nasBrowser'
import { isOffice, isOriginalImage, isPdf, isPreviewImage, supportsPreview } from '../lib/filePreview'
import { UnderConstruction, useFeatureVisibility } from './FeatureVisibility'
import { ZoomImage } from './review/ImageViewer'
import { Button, Dialog, ErrorState, LoadingState } from './ui'

type FileSource = { fileId: number; nasPath?: never; stagedUrl?: string } | { nasPath: string; fileId?: never; stagedUrl?: never }
type PreviewProps = FileSource & {
  name: string; warning?: string | null; verifiedOnly?: boolean; compact?: boolean; wide?: boolean
}
type Preview = { status: 'pending' } | { status: 'failed'; message: string } | { status: 'ready'; url: string; pdf: boolean }

function useAccess({ nasPath, name, stagedUrl }: PreviewProps) {
  const available = useFeatureVisibility()
  const source = nasPath === undefined ? 'catalog' : 'nas'
  // 审核暂存件有单独的快照及身份校验。已归档及实时 PDF 返回原件，须具备下载权限。
  const enabled = stagedUrl ? available('workbench.business_access') : available(source + '.preview')
  const blockedPdf = !stagedUrl && isPdf(name) && !available(source + '.download')
  return { enabled, blockedPdf }
}

export const pdfRestriction = '原始 PDF 预览需开启下载权限。'

export function PreviewButton({ declared, inList, ...props }: PreviewProps & { declared?: boolean; inList?: boolean }) {
  const { enabled, blockedPdf } = useAccess(props)
  const [open, setOpen] = useState(false)
  if (!enabled) return null
  if (blockedPdf) return inList ? null : <p className="text-xs text-slate-600">{pdfRestriction}</p>
  if (!supportsPreview(props.name, declared)) return null
  return <span onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
    <button type="button" aria-haspopup="dialog" onClick={() => setOpen(true)}
      className={inList ? 'ui-link' : 'ui-button ui-secondary'} aria-label={inList ? '预览 ' + props.name : undefined}>
      {inList ? '预览' : isPreviewImage(props.name) ? '预览图片' : '预览文档'}
    </button>
    {open && <Dialog open wide title={props.name} onClose={() => setOpen(false)}>
      <AssetPreview {...props} wide />
    </Dialog>}
  </span>
}

export function AssetPreview(props: PreviewProps) {
  const { enabled, blockedPdf } = useAccess(props)
  if (!enabled) return <UnderConstruction>预览功能</UnderConstruction>
  if (blockedPdf) return <p className="text-sm text-slate-600">{pdfRestriction}</p>
  // 切换文件或快照立即卸载旧预览，不能沿用「查看当前 NAS 文件」的确认。
  return <PreviewContent key={JSON.stringify([props.fileId, props.nasPath, props.stagedUrl, props.warning, props.verifiedOnly])} {...props} />
}

function PreviewContent({ fileId, nasPath, name, warning, verifiedOnly, compact, stagedUrl, wide }: PreviewProps) {
  const [preview, setPreview] = useState<Preview>({ status: 'pending' })
  const [allow, setAllow] = useState(false)
  const [changed, setChanged] = useState(false)
  const [retry, setRetry] = useState(0)
  const [transfer] = useState(() => Array.from(crypto.getRandomValues(new Uint8Array(12)), byte => byte.toString(16).padStart(2, '0')).join(''))
  const source = nasPath !== undefined ? nasPreviewUrl(nasPath, 1600)
    : stagedUrl ?? `/api/files/${fileId}/preview?transfer=${transfer}&allow_changed=${allow}`
  useEffect(() => {
    if (warning && !allow) return
    const abort = new AbortController()
    let objectUrl = ''
    setPreview({ status: 'pending' })
    getPreview(source, abort.signal)
      .then(async response => {
        const blob = await response.blob()
        if (abort.signal.aborted) return
        const mime = blob.type.split(';')[0].trim()
        if (!blob.size || !['application/pdf', 'image/jpeg', 'image/png'].includes(mime)) {
          throw new Error('文件预览格式异常，请刷新后重试。')
        }
        setChanged(response.headers.has('X-Asset-Warning'))
        objectUrl = URL.createObjectURL(blob)
        setPreview({ status: 'ready', url: objectUrl, pdf: mime === 'application/pdf' })
      })
      .catch((reason: unknown) => {
        if (abort.signal.aborted) return
        setChanged(nasPath === undefined && !stagedUrl && reason instanceof ApiError && reason.code === 'content_changed')
        setPreview({ status: 'failed', message: reason instanceof Error ? reason.message : '无法加载预览' })
      })
    return () => { abort.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [source, allow, warning, retry, nasPath, stagedUrl])

  const showWarning = warning || changed
  const height = compact ? 'h-[min(42vh,380px)]' : wide ? 'h-[calc(94dvh-9rem)] min-h-48' : 'h-[min(68vh,800px)]'
  const original = !stagedUrl && nasPath === undefined && (!isPreviewImage(name) || isOriginalImage(name))
  return <div className="space-y-3">
    {showWarning && <div role="alert" className="rounded-xl bg-amber-100 p-3 text-sm text-amber-900">
      <p>{warning || 'NAS 上的内容已经变化，当前文件未经审核确认。'}</p>
      {!allow && !verifiedOnly && <Button primary={false} className="mt-2" onClick={() => setAllow(true)}>
        {isPdf(name) || isOffice(name) ? '查看当前 NAS 文件' : '查看当前 NAS 图片'}
      </Button>}
    </div>}
    {(!showWarning || allow) && <PreviewPane name={name} preview={preview} height={height}
      originalUrl={original ? source + '&original=true' : undefined} retry={() => setRetry(value => value + 1)}
      onImageError={() => setPreview({ status: 'failed', message: '浏览器无法显示此图片，请重试。' })} />}
  </div>
}

function PreviewPane({ name, preview, height, originalUrl, retry, onImageError }: {
  name: string; preview: Preview; height: string; originalUrl?: string; retry: () => void; onImageError: () => void
}) {
  if (preview.status === 'pending') return <LoadingState>{isOffice(name) ? '正在转换为 PDF，请稍候…' : '正在加载预览…'}</LoadingState>
  if (preview.status === 'failed') return <ErrorState retry={retry}>{preview.message}</ErrorState>
  const openTab = <a className="ui-link" target="_blank" rel="noopener noreferrer" href={preview.url}>在新标签页打开</a>
  if (preview.pdf) return <>
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-slate-600">
      {navigator.pdfViewerEnabled === false ? <span>当前浏览器无法内嵌 PDF，打开时可能下载预览件。</span>
        : <span>{isOffice(name) ? 'PDF 预览 · 版式可能与原文件略有差异' : 'PDF 预览'}</span>}
      {openTab}
    </div>
    {navigator.pdfViewerEnabled !== false && <iframe title={name + ' PDF 预览'} src={preview.url}
      referrerPolicy="no-referrer" className={`${height} w-full rounded-lg border border-slate-200 bg-slate-50`} />}
  </>
  return <>
    <div className={height}><ZoomImage image={preview} name={name} onDisplay={ready => { if (!ready) onImageError() }} /></div>
    <div className="flex flex-wrap justify-end gap-4 text-sm">
      {/\.(gif|webp|tiff?)$/i.test(name) && <span className="mr-auto text-slate-500">多页或动图仅展示首帧</span>}
      {originalUrl && <a className="ui-link" target="_blank" rel="noopener noreferrer" href={originalUrl}>打开原图</a>}
      {openTab}
    </div>
  </>
}
