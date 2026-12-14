import { useEffect, useId, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { AuditData } from '../api/audit'
import { Icon } from './ui'

// 只传公开的课程号，页面地址、搜索条件和业务标识都不带入帮助页。
function lesson(path: string, stage?: AuditData['stage']) {
  if (path === '/upload' || path.endsWith('/pre-descriptions')) return '01'
  if (/^\/batches\/\d+\/review$/.test(path)) return '02'
  if (path === '/final-review' || stage === 'final') return '04'
  if (path === '/first-review' || path.startsWith('/review/')) return '03'
  if (path === '/search' || path === '/projects' || path.startsWith('/products/')) return '05'
  if (path === '/company-map' || path === '/usage') return '06'
  return '00'
}

export function HelpMenu({ path = '' }: { path?: string }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  const query = useQueryClient()
  const audit = path.match(/^\/review\/(\d+)$/)
  const stage = audit && open ? query.getQueryData<AuditData>(['audit', Number(audit[1])])?.stage : undefined
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!open) return
    const outside = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])
  return <div ref={root} className="relative shrink-0"
    onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false) }}
    onKeyDown={event => {
      if (open && event.key === 'Escape') {
        event.stopPropagation()
        setOpen(false)
        trigger.current?.focus()
      }
    }}>
    <button ref={trigger} type="button" className="help-trigger ui-button ui-secondary" aria-label="帮助"
      title="操作手册与视频教学" aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
      <Icon name="help" className="size-[18px]" /><span>帮助</span><Icon name="down" className="!size-3" />
    </button>
    <div id={id} hidden={!open} className="absolute right-0 top-full z-50 mt-2 w-52 rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg">
      {([
        ['file', '操作手册', '按岗位阅读或下载 PDF', '/help/?view=manual'],
        ['video', '视频教学', '打开实操课堂并播放', '/help/?lesson=' + lesson(path, stage)],
      ] as const).map(([icon, title, subtitle, href]) =>
        <a key={title} className="flex items-center gap-3 rounded-lg p-2.5 hover:bg-blue-50 focus-visible:bg-blue-50"
          href={href} target="_blank" rel="noopener noreferrer" aria-label={title} onClick={() => setOpen(false)}>
          <Icon name={icon} className="!size-5 text-blue-600" />
          <span className="font-medium text-slate-900">{title}<span className="mt-0.5 block text-xs font-normal text-slate-500">{subtitle}</span></span>
        </a>)}
    </div>
  </div>
}
