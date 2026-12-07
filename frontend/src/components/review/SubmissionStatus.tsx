import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import { getSubmission, startSubmission, type SubmissionInput, type SubmissionReceipt } from '../../api/submission'
import { useAuthStore } from '../../stores/auth'
import { Button } from '../ui'

const inProgress = (receipt?: SubmissionReceipt | null) => receipt?.status === 'queued' || receipt?.status === 'running'

export function useSubmission(id: number, enabled: boolean, onSettled: (receipt: SubmissionReceipt) => void) {
  const userId = useAuthStore(state => state.user?.id)
  const client = useQueryClient()
  const key = ['submission', userId, id]
  const current = useQuery({ queryKey: key, queryFn: ({ signal }) => getSubmission(id, signal),
    enabled: enabled && !!userId, retry: false, refetchOnMount: 'always', refetchOnWindowFocus: true,
    refetchInterval: result => inProgress(result.state.data) ? 1000 : false })
  const [sending, setSending] = useState(false)
  const posting = useRef(false)
  const intent = useRef<{ input: string; key: string } | null>(null)
  const storageKey = `submission-request:${userId}:${id}`
  const [uncertain, setUncertain] = useState(false)
  const reported = useRef<number | null>(null)
  const receipt = current.isFetchedAfterMount ? current.data : undefined
  useEffect(() => {
    if (receipt && !inProgress(receipt) && reported.current !== receipt.id) {
      reported.current = receipt.id
      onSettled(receipt)
    }
  }, [receipt, onSettled])

  async function submit(input: SubmissionInput) {
    if (posting.current || inProgress(receipt)) return
    posting.current = true
    setSending(true)
    const requestingSession = useAuthStore.getState()
    try {
      const [{ sha256 }, { bytesToHex }] = await Promise.all([import('@noble/hashes/sha2'), import('@noble/hashes/utils')])
      if (useAuthStore.getState() !== requestingSession) return
      const fingerprint = bytesToHex(sha256(new TextEncoder().encode(JSON.stringify([receipt?.id ?? null, input]))))
      if (!intent.current) {
        try { intent.current = JSON.parse(sessionStorage.getItem(storageKey) ?? 'null') } catch { /* 仍可在本页重试 */ }
      }
      if (intent.current?.input !== fingerprint) {
        intent.current = { input: fingerprint, key: bytesToHex(crypto.getRandomValues(new Uint8Array(16))) }
        try { sessionStorage.setItem(storageKey, JSON.stringify(intent.current)) } catch { /* 仍可在本页重试 */ }
      }
      const accepted = await startSubmission(id, input, intent.current.key)
      forgetIntent()
      if (useAuthStore.getState() !== requestingSession) return
      await client.cancelQueries({ queryKey: key })
      client.setQueryData(key, accepted)
    } catch (reason) {
      if (useAuthStore.getState() !== requestingSession) return
      const latest = await current.refetch()
      if (reason instanceof ApiError && reason.status > 0 && reason.status < 500) {
        forgetIntent()
        throw reason
      }
      if (!latest.isError && latest.data && (latest.data.id !== receipt?.id || inProgress(latest.data) || latest.data.status === 'succeeded')) {
        forgetIntent()
        return
      }
      setUncertain(true)
      throw new Error('尚未收到送审回执，请查询进度。再次提交相同内容会沿用这次请求。')
    } finally {
      posting.current = false
      setSending(false)
    }
  }

  function forgetIntent() {
    const previous = intent.current
    intent.current = null
    setUncertain(false)
    try {
      if (sessionStorage.getItem(storageKey) === JSON.stringify(previous)) sessionStorage.removeItem(storageKey)
    } catch { /* 浏览器存储不可用 */ }
  }

  return { receipt, sending, uncertain, processing: inProgress(receipt), loading: current.isPending || !current.isFetchedAfterMount,
    retryable: receipt?.status === 'failed' || receipt?.status === 'interrupted',
    error: current.error, refresh: () => { void current.refetch() }, submit }
}

export function SubmissionStatus({ state }: { state: ReturnType<typeof useSubmission> }) {
  const { receipt, sending, error } = state
  const failed = receipt?.status === 'failed' || receipt?.status === 'interrupted'
  return <>
    {state.loading && !error && !sending && <p role="status" className="mt-2 text-sm text-slate-600">正在查询本轮送审状态…</p>}
    {sending && <p role="status" className="mt-2 text-sm text-blue-800">正在发送送审申请，等待服务器回执…</p>}
    {receipt && <div role={failed ? 'alert' : 'status'} className={`mt-2 rounded-lg px-3 py-2 text-sm ${failed ? 'bg-amber-50 text-amber-900' : 'bg-blue-50 text-blue-900'}`}>
      <p className="font-semibold">送审单 #{receipt.id} · 第 {receipt.round} 轮 · {{
        queued: '已受理，等待处理', running: '正在核验', succeeded: '已送交初审', failed: '送审失败', interrupted: '送审已中断',
      }[receipt.status]}</p>
      {receipt.message && <p>{receipt.message}</p>}
      {state.processing && receipt.files_total > 0 && <p>已核验 {receipt.files_checked} / {receipt.files_total} 个文件</p>}
      {receipt.requests > 1 && <p>已收到 {receipt.requests} 次请求，共用本送审单。</p>}
    </div>}
    {(error || (state.uncertain && !state.processing && !receipt)) && <div role="alert" className="mt-2 flex flex-wrap items-center gap-2 text-sm text-amber-900">
      <span>{error ? `暂时无法读取送审状态。${error.message}` : '尚未查到服务器回执。'}</span>
      <Button primary={false} onClick={state.refresh}>重新查询送审状态</Button>
    </div>}
  </>
}
