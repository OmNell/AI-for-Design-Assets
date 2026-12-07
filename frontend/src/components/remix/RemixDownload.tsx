import { useRef, useState } from 'react'
import { sessions } from '../../api/remix'
import { Button } from '../ui'

// 浏览器原生下载支持大文件落盘。同源错误响应可在隐藏框中读回并在工作页显示。
export function RemixDownload({id,bundle = false}: {id: number; bundle?: boolean}) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [feedback,setFeedback] = useState('')
  function download(url: string) {
    setFeedback('正在请求文件，请查看浏览器下载列表。')
    if (frame.current) frame.current.src = url
  }
  return <div className="space-y-2">
    <Button primary={bundle} onClick={() => download(`${sessions}/${id}/${bundle ? 'export' : 'original'}`)}>{bundle ? '导出二创包' : '下载原图'}</Button>
    {feedback && <p role="status" className="text-sm">{feedback}</p>}
    <iframe title="二创文件下载" hidden ref={frame} onLoad={() => {
    const text = frame.current?.contentDocument?.body.textContent?.trim()
    if (!text) return
    try {
      const data: unknown = JSON.parse(text)
      setFeedback(data && typeof data === 'object' && 'message' in data && typeof data.message === 'string' ? data.message : '无法下载文件，请刷新后重试。')
    } catch { setFeedback('无法下载文件，请刷新后重试。') }
  }} /></div>
}
