import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../api/client'
import {
  createSearchIntent, searchAssets, searchPage, type SearchHit, type SearchInput, type SearchResult, type SearchTier,
} from '../../api/search'
import type { MatchFilter } from './MatchTypes'

/** 同一页面只接收最后发出的请求。切换模式、注销权限或发起新检索会同时取消旧分页。 */
export function useSearchResults(quick: boolean, semantic: boolean) {
  const [input, setInput] = useState<SearchInput>()
  const [result, setResult] = useState<SearchResult>()
  const [error, setError] = useState('')
  const [pageError, setPageError] = useState('')
  const [busy, setBusy] = useState(false)
  const [paging, setPaging] = useState(false)
  const [selected, setSelected] = useState<SearchHit>()
  const [matchFilter, setMatchFilter] = useState<MatchFilter>('all')
  const pending = useRef<AbortController>()

  const reset = useCallback(() => {
    pending.current?.abort()
    pending.current = undefined
    setInput(undefined); setResult(undefined); setSelected(undefined); setMatchFilter('all')
    setError(''); setPageError(''); setBusy(false); setPaging(false)
  }, [])

  useEffect(() => () => pending.current?.abort(), [])
  useEffect(() => {
    if (input && !(input.mode === 'quick' ? quick : semantic)) reset()
  }, [quick, semantic, input, reset])

  const run = useCallback(async (data: SearchInput) => {
    if (!data.query || !(data.mode === 'quick' ? quick : semantic)) return
    reset()
    const controller = new AbortController()
    pending.current = controller
    const request = { ...data, intent_id: data.intent_id ?? createSearchIntent() }
    setInput(request); setBusy(true)
    try {
      const found = await searchAssets(request, controller.signal)
      if (controller.signal.aborted) return
      if (found.mode !== data.mode) throw new Error('返回的检索模式与请求不一致，请刷新工作台后重试')
      setResult(found)
    } catch (reason: unknown) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '搜索暂不可用，请稍后重试')
    } finally {
      if (!controller.signal.aborted) { pending.current = undefined; setBusy(false) }
    }
  }, [quick, semantic, reset])

  // 翻页只传服务器签发的快照和展示范围，不重复搜索。较高档位的商品保留在前。
  const page = async (threshold: SearchTier) => {
    if (!semantic || !result?.snapshot || !result.threshold || pending.current) return
    const controller = new AbortController()
    pending.current = controller
    setPaging(true); setPageError('')
    const collapse = threshold > result.threshold
    const offset = collapse ? 0 : result.products.length
    try {
      const next = await searchPage({ snapshot: result.snapshot, threshold, offset }, controller.signal)
      if (controller.signal.aborted) return
      if (next.snapshot !== result.snapshot || next.threshold !== threshold || next.mode !== 'semantic') {
        throw new ApiError(409, 'snapshot_changed', '搜索结果发生变化')
      }
      setResult({ ...next, products: collapse ? next.products : [...result.products, ...next.products] })
      if (collapse) {
        setSelected(undefined)
        setMatchFilter('all')
      }
    } catch (reason: unknown) {
      if (controller.signal.aborted) return
      if (reason instanceof ApiError && [401, 403, 404, 409, 410].includes(reason.status)) {
        setResult(undefined); setSelected(undefined)
        setError(reason.message.includes('重新搜索') ? reason.message : reason.message + '，请重新搜索。')
      } else {
        setPageError(reason instanceof Error ? reason.message : '暂时无法加载更多商品，请稍后再试。')
      }
    } finally {
      if (!controller.signal.aborted) { pending.current = undefined; setPaging(false) }
    }
  }

  return { input, result, error, pageError, busy, paging, selected, setSelected, matchFilter, setMatchFilter, reset, run, page }
}
