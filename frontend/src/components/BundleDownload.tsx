import { useEffect, useRef, useState } from 'react'
import { request } from '../api/client'
import { describeError } from '../lib/download'

type Selection =
  | { kind: 'project'; project_id: number }
  | { kind: 'selection'; project_id: number; file_ids: number[] }
  | { kind: 'nas'; paths: string[] }

interface Progress {
  token: string
  status: 'pending' | 'sending' | 'sent' | 'partial' | 'failed'
  total: number
  processed: number
  failed: number
  message: string | null
}

const endpoint = '/api/download-bundles'

export function useBundleDownload() {
  const [progress, setProgress] = useState<Progress>()
  const [error, setError] = useState('')
  const [starting, setStarting] = useState(false)
  const active = useRef<AbortController>()
  const pending = progress?.status === 'pending' || progress?.status === 'sending'
  const busy = starting || pending
  const token = progress?.token

  useEffect(() => () => active.current?.abort(), [])
  useEffect(() => {
    if (!token || !pending) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let attempts = 0
    let errors = 0
    const poll = async () => {
      try {
        const update = await request<Progress>(endpoint + '/' + token + '/status', { signal: controller.signal })
        if (controller.signal.aborted) return
        setProgress(update)
        if (update.status === 'pending' && ++attempts > 15) {
          setError('浏览器未发起下载，请允许下载后重试')
          setProgress(undefined)
          return
        }
        errors = 0
        if (update.status !== 'pending' && update.status !== 'sending') return
      } catch (reason) {
        if (controller.signal.aborted) return
        if (++errors >= 3) {
          setError('未能确认 ZIP 传输状态，请检查浏览器下载记录。' + describeError(reason))
          setProgress(undefined)
          return
        }
      }
      timer = setTimeout(poll, 1500)
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [pending, token])

  const start = async (selection: Selection) => {
    if (busy || active.current) return
    const controller = new AbortController()
    active.current = controller
    setStarting(true)
    setProgress(undefined)
    setError('')
    try {
      const task = await request<Progress>(endpoint, {
        method: 'POST', body: JSON.stringify(selection), signal: controller.signal,
      })
      if (controller.signal.aborted) return
      if (!/^[A-Za-z0-9_-]{24,64}$/.test(task.token)) throw new Error('下载标识无效，请重试')
      // 由浏览器直接接收 ZIP，避免将大项目整体读入网页内存。
      const link = document.createElement('a')
      link.href = endpoint + '/' + task.token
      link.download = ''
      document.body.append(link)
      try { link.click() } finally { link.remove() }
      setProgress(task)
    } catch (reason) {
      if (!controller.signal.aborted) setError(describeError(reason))
    } finally {
      active.current = undefined
      if (!controller.signal.aborted) setStarting(false)
    }
  }

  const warning = error || progress?.status === 'failed' || progress?.status === 'partial'
  const text = error || (starting ? '正在准备下载清单…' :
    progress?.status === 'pending' ? '正在等待浏览器开始下载 ZIP…' :
    progress?.status === 'sending' ? `正在打包并发送 ZIP · 已处理 ${progress.processed} / ${progress.total} 个文件` :
    progress?.status === 'sent' ? `已发送 ZIP · 共 ${progress.total} 个文件，请在浏览器下载记录中查看。` :
    progress?.message)
  const notice = text ? <div role={warning ? 'alert' : 'status'}
    className={'rounded-lg px-3 py-2 text-sm ' + (warning ? 'bg-amber-50 text-amber-900' : 'bg-blue-50 text-blue-900')}>
    {text}
  </div> : null
  return { start, busy, notice }
}

export function GroupCheckbox({ ids, selected, onChange, label, className }: {
  ids: number[]
  selected: Set<number>
  onChange: (ids: number[], checked: boolean) => void
  label: string
  className?: string
}) {
  if (!ids.length) return null
  const full = ids.every(id => selected.has(id))
  const partial = !full && ids.some(id => selected.has(id))
  return <input type="checkbox" className={className} aria-label={label} checked={full}
    ref={element => { if (element) element.indeterminate = partial }}
    onChange={event => onChange(ids, event.target.checked)} />
}
