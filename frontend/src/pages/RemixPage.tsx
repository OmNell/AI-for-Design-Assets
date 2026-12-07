import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { confirmPlan, getRemix, isRunning, sendMessage, sessions, startRun, type Remix } from '../api/remix'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import { AssetPreview } from '../components/AssetPreview'
import { useFeatureVisibility } from '../components/FeatureVisibility'
import { PlanCard } from '../components/remix/PlanCard'
import { RemixDownload } from '../components/remix/RemixDownload'
import { ResultPanel } from '../components/remix/ResultPanel'
import { Button, ErrorState, LoadingState, Panel, Textarea } from '../components/ui'
import { describeError } from '../lib/download'

export function RemixPage() {
  const id = Number(useParams().id)
  const user = useAuthStore(s => s.user?.id)
  if (!Number.isSafeInteger(id) || id < 1) return <ErrorState>二创会话编号不正确。</ErrorState>
  return <Workspace key={`${user}:${id}`} id={id} user={user} />
}
function Workspace({id,user}: {id: number; user?: number}) {
  const queryClient = useQueryClient()
  const available = useFeatureVisibility()
  const queryKey = useMemo(() => ['remix',user,id], [id,user])
  const query = useQuery({
    queryKey, queryFn: ({signal}) => getRemix(id,signal), refetchOnWindowFocus: true, retry: false, gcTime: 0,
    refetchInterval: q => q.state.data?.pending_message || q.state.data?.runs.some(isRunning) ? 1200 : false,
  })
  const accept = useCallback(async (detail: Remix) => {
    if (user !== useAuthStore.getState().user?.id) return
    await queryClient.cancelQueries({queryKey,exact:true})
    queryClient.setQueryData(queryKey,detail)
  }, [user,queryClient,queryKey])
  const refresh = useCallback(() => { void queryClient.invalidateQueries({queryKey,exact:true}) }, [queryClient,queryKey])
  const [busy,setBusy] = useState('')
  const lock = useRef(false)
  const [error,setError] = useState('')
  const [dirty,setDirty] = useState(false)
  const [text,setText] = useState('')
  const log = useRef<HTMLOListElement>(null)
  const lastId = query.data?.messages.at(-1)?.id
  useEffect(() => {if (log.current) log.current.scrollTop = log.current.scrollHeight}, [lastId])
  const [options,setOptions] = useState<string[]>([])
  useEffect(() => {
    if (!dirty) return
    function leaving(event: BeforeUnloadEvent) { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', leaving)
    return () => window.removeEventListener('beforeunload', leaving)
  }, [dirty])
  const offline = query.isRefetchError && query.error instanceof ApiError && query.error.status === 0
  if (query.isError && !offline) return <ErrorState retry={() => void query.refetch()}>{query.error.message}</ErrorState>
  if (!query.data) return <LoadingState>正在恢复二创会话…</LoadingState>
  const detail = query.data
  const latest = detail.messages.at(-1)
  const directions = latest?.role === 'assistant' ? latest.options : []
  const selected = options.filter(option => directions.includes(option))
  async function action(label: string, execute: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    setBusy(label)
    setError('')
    try { await execute() } catch (e) { setError(describeError(e)); refresh() }
    finally { lock.current = false; setBusy('') }
  }
  function send(again = false) {
    const lastUser = detail.messages.filter(m => m.role === 'user').at(-1)
    const content = again ? lastUser?.content : [selected.length ? `采用方向：${selected.join('；')}` : '', text.trim()].filter(Boolean).join('\n')
    if (!content) return
    if (content.length > 4000) {setError('这条消息超过 4000 字，请缩短方向说明或反馈。');return}
    void action('发送',async () => {
      try {
        await accept(await sendMessage(id,detail.revision,content,latest?.id))
      } catch (e) {
        if (!(e instanceof ApiError) || e.status !== 0) throw e
        const current = await getRemix(id)
        await accept(current)
        if (!current.messages.some(m => m.id > (latest?.id ?? 0) && m.role === 'user' && m.content === content)) throw e
      }
      if (!again) { setText(''); setOptions([]) }
    })
  }
  function generate() {
    void action('生成',async () => {
      let version = detail
      if (detail.confirmed_revision !== detail.revision) {
        version = await confirmPlan(id,detail.revision)
        await accept(version)
      }
      if (version.confirmed_revision !== version.revision) throw new Error('方案仍待确认，请先处理待澄清问题。')
      await accept(await startRun(id,version.revision,version.runs[0]?.id))
    })
  }
  return <div className="space-y-4">
    <header><Link className="ui-link text-sm" to={`/products/${detail.product_id}`}>返回商品详情</Link>
      <h1 className="mt-2 text-2xl font-semibold">库内产品二创</h1>
      <p className="mt-1 text-sm text-slate-600">{detail.source.product_name} · 方向 #{detail.id}</p></header>
    {offline && <ErrorState retry={refresh}>网络中断，无法获取最新版本，请重试。</ErrorState>}
    {error && <ErrorState>{error}</ErrorState>}
    <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,4fr)_minmax(0,4fr)]">
      <Panel className="min-w-0 space-y-4">
        <h2 className="font-semibold">选中的原图</h2>
        <AssetPreview verifiedOnly compact fileId={detail.file_id} name={detail.source.file_name} stagedUrl={`${sessions}/${id}/preview`} />
        <p className="break-all text-sm">{detail.source.file_name}</p>
        {available('catalog.download') && <RemixDownload id={id} />}
        {detail.source.description && <section><h3 className="text-sm font-semibold">已入库的原款说明</h3><p className="mb-1 text-xs text-slate-500">{detail.source.description_source}</p><p className="whitespace-pre-wrap break-words text-sm">{detail.source.description}</p></section>}
        {!!detail.source.tags.length && <section><h3 className="text-sm font-semibold">人工已确认标签</h3><dl className="mt-2 space-y-1 text-sm">
          {detail.source.tags.map(t => <div key={t.label}><dt className="inline text-slate-600">{t.label} · </dt><dd className="inline">{t.value}</dd></div>)}</dl></section>}
        <section><h3 className="text-sm font-semibold">模型视觉观察</h3><p className="mt-1 whitespace-pre-wrap break-words text-sm">{detail.observation || '本次 AI 未读取原图'}</p></section>
      </Panel>
      <Panel className="min-w-0 space-y-4"><h2 className="font-semibold">设计对话</h2>
        <ol ref={log} className="max-h-[55vh] space-y-3 overflow-y-auto" aria-label="对话记录">
          {!detail.messages.length && <li className="text-sm">你想基于这款产品，为谁、在什么场景下做怎样的变化？</li>}
          {detail.messages.map(m => <li key={m.id} className={`rounded-lg p-3 text-sm ${m.role === 'user' ? 'ml-4 bg-blue-50' : 'mr-4 bg-slate-50'}`}>
            <strong className="text-xs text-slate-600">{m.role === 'user' ? '你' : '设计助手'}</strong>
            <p className="mt-1 whitespace-pre-wrap break-words">{m.content}</p>{!!m.questions.length && <ul className="list-disc pl-4">
              {m.questions.map((q,i) => <li key={i}>{q}</li>)}</ul>}</li>)}</ol>
        {directions.length > 0 && <fieldset disabled={!!busy || detail.pending_message} className="space-y-2">
          <legend className="text-sm font-medium">可选方向（可组合）</legend>
          {directions.map((option,i) => <label className="flex items-start gap-2 rounded-md border p-2 text-sm" key={i}>
            <input type="checkbox" className="mt-1" checked={selected.includes(option)}
              onChange={e => setOptions(e.target.checked ? [...selected,option] : selected.filter(o => o !== option))}/>{option}</label>)}</fieldset>}
        <form onSubmit={e => {e.preventDefault();send()}} className="space-y-2">
          <div className="space-y-1 rounded-md bg-slate-50 p-2 text-xs text-slate-700">
            <p>{detail.image_egress_allowed ? '已允许向模型发送经过缩小处理的参考图。' : '图片外发已关闭，本轮仅使用文字。'}请只填写允许发送给模型的设计要求。</p>
            <p>{detail.model_mode === 'dev' ? '开发模式，未连接真实模型。可先编辑并保存方案。' : '新对话、生成和评审会调用已配置的百炼模型。'}</p>
          </div>
          <label className="text-sm font-medium">你的设计要求或反馈
            <Textarea rows={3} value={text} maxLength={4000} onChange={e => setText(e.target.value)} disabled={busy === '发送'}
              placeholder="例如：保留音箱的按键布局，把红金配色改成红银。" /></label>
          <Button type="submit" loading={busy === '发送'} disabled={offline || dirty || !!busy || detail.pending_message || (!text.trim() && !selected.length)}>发送</Button>
          {detail.pending_message && <p role="status" className="text-sm">设计助手正在整理方案，刷新后可继续查看。</p>}
        </form>
        {detail.message_error && <div className="space-y-2"><ErrorState>{detail.message_error}</ErrorState>
          <Button primary={false} disabled={offline || dirty || !!busy || detail.pending_message} onClick={() => send(true)}>重试上次对话</Button></div>}
      </Panel>
      <Panel className="flex min-w-0 flex-col gap-5">
        <div className={detail.confirmed_revision === detail.revision ? 'order-2 border-t pt-4' : ''}><PlanCard detail={detail} disabled={offline || !!busy || detail.pending_message} markDirty={setDirty} accept={accept} refresh={refresh} /></div>
        <div className={detail.confirmed_revision === detail.revision ? '' : 'border-t pt-4'}>
        <ResultPanel key={`${detail.revision}:${detail.runs[0]?.id}`} detail={detail} dirty={dirty || offline} busy={!!busy} generate={generate}
          canDownload={available('catalog.download')} /></div>
      </Panel>
    </div>
  </div>
}
