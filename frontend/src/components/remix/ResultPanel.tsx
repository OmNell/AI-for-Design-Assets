import { useRef, useState } from 'react'
import { getResult, isRunning, planFields, type Remix, type Run } from '../../api/remix'
import { RemixDownload } from './RemixDownload'
import { describeError } from '../../lib/download'
import { Button, Badge, ErrorState } from '../ui'

const statuses: Record<string,string> = {
  queued: '等待生成', generating: '正在生成提示词', reviewing: '正在按方案检查', revising: '正在定向修订',
  ready: '已按方案检查', needs_user: '需要你补充信息', unchecked: '尚未通过检查', failed: '任务失败', stale: '已过期',
}
function Issues({run}: {run: Run}) {
  return <>{run.error && <p role="alert" className="text-red-700">{run.error}</p>}
    {!!run.issues.length && <ul className="list-disc space-y-1 pl-5">{run.issues.map((issue,i) =>
      <li key={i}>{planFields[issue.field as keyof typeof planFields] ?? issue.field} · {issue.problem} {issue.fix}</li>)}</ul>}</>
}

export function ResultPanel({detail,dirty,busy,generate,canDownload}: {
  detail: Remix; dirty: boolean; busy: boolean; generate: () => void; canDownload: boolean
}) {
  const latest = detail.runs[0]
  const run = latest?.revision === detail.revision && latest.status !== 'stale' ? latest : undefined
  const confirmed = detail.confirmed_revision === detail.revision
  const needsAnswer = run?.status === 'needs_user'
  const ready = !dirty && !detail.pending_message && confirmed && run?.status === 'ready' && !!run.prompt
  const [copyStatus,setCopyStatus] = useState('')
  const [copyError,setCopyError] = useState('')
  const field = useRef<HTMLTextAreaElement>(null)
  const copy = async () => {
    setCopyStatus('')
    setCopyError('')
    try {
      const result = await getResult(detail.id)
      if (!ready || result.revision !== detail.revision || result.prompt !== run.prompt) throw new Error('提示词已更新，请刷新后重试。')
      if (navigator.clipboard) {
        try { await navigator.clipboard.writeText(result.prompt); setCopyStatus('提示词已复制'); return } catch { /* 内网 HTTP 可使用选区复制 */ }
      }
      field.current?.focus()
      field.current?.select()
      let copied = false
      try { copied = document.execCommand?.('copy') === true } catch { /* 保留选区供手工复制 */ }
      setCopyStatus(copied ? '提示词已复制' : '已选中提示词，请按 Ctrl+C 或 ⌘C 复制。')
    } catch (e) {setCopyError(describeError(e))}
  }
  const history = detail.runs.filter(row => row.id !== run?.id)
  return <section aria-labelledby="remix-output" className="space-y-3">
    <div className="flex items-center justify-between"><h2 id="remix-output" className="font-semibold">生图提示词</h2>
      {run && <Badge tone={ready ? 'success' : 'info'}>{statuses[run.status] ?? run.status}</Badge>}</div>
    {run && <div role="status" className="space-y-1 text-sm"><span>已修订 {run.revisions} 次 · 模型请求 {run.calls} 次</span><Issues run={run}/></div>}
    {needsAnswer ? <p role="status" className="text-sm font-medium text-amber-800">请先在对话或方案卡中回答评审问题，再确认生成。</p> :
      <Button disabled={dirty || busy || detail.pending_message || isRunning(run)} onClick={generate}>
        {isRunning(run) ? '正在处理' : !confirmed ? '确认方案并生成' : !run ? '生成提示词' : ready ? '按此方案重新生成' : '重试生成'}</Button>}
    {ready && <><textarea aria-label="当前生图提示词" className="field w-full" rows={7} readOnly ref={field} value={run.prompt!}/>
      <Button primary={false} onClick={() => void copy()}>复制提示词</Button>
      {copyError && <ErrorState>{copyError}</ErrorState>}{copyStatus && <p role="status" className="text-sm">{copyStatus}</p>}</>}
    {!ready && run?.prompt && <details><summary>查看候选草稿</summary><p className="whitespace-pre-wrap break-words text-sm">{run.prompt}</p></details>}
    {ready && canDownload && <RemixDownload id={detail.id} bundle/>}
    {history.length > 0 && <details><summary>历史提示词（{history.length}）</summary><ul className="mt-2 space-y-3 text-sm">
      {history.map(row => <li key={row.id}>方案第 {row.revision} 版 · {statuses[row.status] ?? row.status}
        <p className="whitespace-pre-wrap break-words">{row.prompt}</p><Issues run={row}/></li>)}</ul></details>}
  </section>
}
