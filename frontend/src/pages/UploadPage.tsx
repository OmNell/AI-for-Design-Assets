import { formatBytes } from '../lib/terms'
import { categoryLabel, categories, type ProjectCategory } from '../lib/projectCategory'
import { Badge, Button, Dialog, Icon, Panel } from '../components/ui'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CompanySelect } from '../components/CompanySelect'
import { getCatalogTree } from '../api/audit'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { TerminateBatchButton } from '../components/TerminateBatchButton'
import { ThumbnailPreview } from '../components/ThumbnailPreview'
import { checkUpload, createBatch, resumeBatch, getBatch, pauseBatch, type Batch, type CreateBatchBody, type Precheck } from '../api/upload'
import { checkSupplement, createSupplement, getOperationOptions } from '../api/operations'
import { canReadPicker, readDrop, readInput, readPicker, type DirectorySelection } from '../lib/dirReader'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import { isIgnored, manifest, preflight, projectFolderPattern, type Issue } from '../lib/preflight'
import { resumePrefixes, Uploader, waitForTurn } from '../lib/uploader'
import { UploadQueueStatus } from '../components/UploadQueueStatus'
import { canPollThumbnails, useBatchThumbnails } from '../lib/useBatchThumbnails'
import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'

// 只在当前标签页保留最近一次完整传输的实测速率。
let lastUploadSpeed = 0

const pageSize = 60
function FilePages({ count, children }: { count: number; children: (start: number, end: number) => ReactNode }) {
  const [page, setPage] = useState(0)
  const pages = Math.ceil(count / pageSize)
  const current = Math.min(page, Math.max(0, pages - 1))
  return <>
    {pages > 1 && <div className="flex flex-wrap items-center gap-2 py-2 text-xs text-slate-600">
      <Button primary={false} disabled={!current} onClick={() => setPage(current - 1)}>上一页</Button>
      <span>第 {current + 1} / {pages} 页，共 {count} 项</span>
      <Button primary={false} disabled={current + 1 >= pages} onClick={() => setPage(current + 1)}>下一页</Button>
    </div>}
    {children(current * pageSize, (current + 1) * pageSize)}
  </>
}

// 同时索引直接问题与后代问题，避免逐文件扫描全部预检结果。
function issueLevels(issues: Issue[]) {
  const exact = new Map<string, number>()
  const nested = new Map<string, number>()
  const parents = (path: string, visit: (key: string) => void) => {
    for (let i = path.indexOf('/'); i >= 0; i = path.indexOf('/', i + 1)) visit(path.slice(0, i))
  }
  for (const issue of issues) {
    const level = { block: 3, warn: 2, ignore: 1 }[issue.level]
    exact.set(issue.path, Math.max(level, exact.get(issue.path) ?? 0))
    parents(issue.path, parent => nested.set(parent, Math.max(level, nested.get(parent) ?? 0)))
  }
  return (path: string, directory: boolean) => {
    let level = Math.max(exact.get(path) ?? 0, directory ? nested.get(path) ?? 0 : 0)
    parents(path, parent => { level = Math.max(level, exact.get(parent) ?? 0) })
    return ['text-slate-600', 'text-slate-400', 'text-amber-700', 'text-red-800'][level]
  }
}

async function historicalIntentSlot(userId: number, body: CreateBatchBody) {
  const [{ sha256 }, { bytesToHex }] = await Promise.all([import('@noble/hashes/sha2'), import('@noble/hashes/utils')])
  const ordered = { ...body, acks: [...new Set(body.acks)].sort(), files: [...body.files].sort((a, b) =>
    a.rel_path < b.rel_path ? -1 : a.rel_path > b.rel_path ? 1 : 0) }
  return `historical-upload:${userId}:${bytesToHex(sha256(new TextEncoder().encode(JSON.stringify(ordered))))}`
}

export function UploadPage() {
  const available = useFeatureVisibility()
  const [params] = useSearchParams()
  const resumeId = Number(params.get('resume')) || null
  const directProject = Number(params.get('project')) || null
  const replaceTarget = Number(params.get('replace')) || null
  const [turnedIntoSupplement, setTurnedIntoSupplement] = useState<number | null>(null)
  const navigate = useNavigate()
  const [won, setWon] = useState<ProjectCategory | null>(null)
  const [year, setYear] = useState('')
  const [selection, setSelection] = useState<DirectorySelection | null>(null)
  const [checked, setChecked] = useState<Precheck | null>(null)
  const [chosenCompany, setChosenCompany] = useState<number | null | undefined>(undefined)
  const [issues, setIssues] = useState<Issue[]>([])
  const [acks, setAcks] = useState<string[]>([])
  const [batch, setBatch] = useState<Batch | null>(null)
  const [differences, setDifferences] = useState<Record<string, string[]> | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [directoryStage, setDirectoryStage] = useState<'picking' | 'native' | 'reading' | null>(null)
  const [checkingDirectory, setCheckingDirectory] = useState(false)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [{ speed, progress }, setTransfer] = useState({ speed: 0, progress: 0 })
  const fileInput = useRef<HTMLInputElement | null>(null)
  const cancelPicker = useCallback(() => {
    setDirectoryStage(null)
    setError('浏览器未返回文件夹，可以重新选择或直接拖入。')
  }, [])
  const attachFileInput = useCallback((input: HTMLInputElement | null) => {
    fileInput.current?.removeEventListener('cancel', cancelPicker)
    fileInput.current = input
    input?.addEventListener('cancel', cancelPicker)
  }, [cancelPicker])
  const historicalIntent = useRef<{ slot: string; key: string; batchId?: number } | null>(null)
  const preparation = useRef<AbortController | null>(null)
  const uploader = useRef<Uploader | null>(null)
  const manualStop = useRef(false)
  const liveBatch = useRef<Batch | null>(null)
  const startTime = useRef(0)
  const projectId = directProject ?? turnedIntoSupplement ?? (batch?.kind === 'supplement' ? batch.project_id : null)
  const newProject = !projectId && !resumeId && !batch
  const showCompany = newProject && checked?.company_id !== undefined && checked.code_status !== 'exists'
  const requestedCompany = chosenCompany === undefined ? checked?.company_id ?? undefined : chosenCompany
  const catalog = useQuery({ queryKey: ['catalog-tree'], queryFn: getCatalogTree, enabled: showCompany, retry: false })
  const catalogRoot = showCompany ? catalog.data?.find(item => item.won === won) : undefined
  const industry = catalogRoot?.industries.find(item => item.companies.some(company => company.id === requestedCompany))
  const company = industry?.companies.find(item => item.id === requestedCompany)
  // 目录刷新后若企业已被移除，不能再向服务器提交旧的归属 ID。
  const companyId = catalogRoot && requestedCompany && !company ? null : requestedCompany
  const category = categories.find(item => item.value === won)
  const placement = catalogRoot && industry && company ? [catalogRoot.folder, industry.folder, company.folder].join('/')
    : chosenCompany === undefined && !catalogRoot && category ? checked?.[category.path] : null
  const replaceQuery = replaceTarget ? `?replace=${replaceTarget}` : ''
  const apply = (value: Batch) => { liveBatch.current = value; setBatch(value) }
  useEffect(() => {
    let closed = false
    liveBatch.current = null
    setSelection(null); setChecked(null); setIssues([]); setAcks([]); setDifferences(null); setBatch(null)
    if (resumeId) getBatch(resumeId).then(value => { if (!closed) { apply(value); setWon(value.won) } })
      .catch((reason: Error) => { if (!closed) setError(reason.message) })
    return () => { closed = true }
  }, [resumeId])
  useEffect(() => {
    if (!directProject || resumeId) return
    let closed = false
    getOperationOptions(directProject).then(result => { if (!closed) setWon(result.before.project.won) })
      .catch((reason: Error) => { if (!closed) setError(reason.message) })
    return () => { closed = true }
  }, [directProject, resumeId])
  useEffect(() => {
    const leaving = () => {
      preparation.current?.abort()
      if (manualStop.current) return
      const active = uploader.current && !uploader.current.stopped
      const waiting = preparation.current && liveBatch.current?.resume_pending
      if ((active || waiting) && liveBatch.current?.status === '上传中') {
        manualStop.current = true
        uploader.current?.stop()
        void pauseBatch(liveBatch.current.id, liveBatch.current.upload_token, true).catch(() => undefined)
      }
    }
    window.addEventListener('pagehide', leaving)
    return () => { leaving(); window.removeEventListener('pagehide', leaving) }
  }, [resumeId, directProject])
  const supportsFullPicker = canReadPicker()
  const directoryBusy = directoryStage === 'picking' || directoryStage === 'reading'

  const inspect = async (value: DirectorySelection, supplement = projectId) => {
    setError(''); setBusy(true); setCheckingDirectory(true); setSelection(value); setChosenCompany(undefined); setAcks([]); setChecked(null); setDifferences(null); setIssues([])
    try {
      const files = manifest(value.entries)
      const local = preflight({ folder: value.folder_name, entries: files }).filter(issue => !supplement || !['P02', 'P07', 'P08', 'P09'].includes(issue.rule_code))
      setIssues(local)
      const body = { folder_name: value.folder_name, files }
      const server = supplement ? await checkSupplement(supplement, body) : await checkUpload(body, resumeId ?? batch?.id)
      setChecked(server)
      const seen = new Set<string>()
      setIssues([...local, ...server.issues].filter(issue => {
        const key = JSON.stringify([issue.rule_code, issue.path])
        if (seen.has(key)) return false
        seen.add(key)
        return true
      }))
    } catch (reason: unknown) { setError(reason instanceof Error ? reason.message : '预检失败') }
    finally { setBusy(false); setCheckingDirectory(false) }
  }
  const readDirectory = async (
    read: () => DirectorySelection | Promise<DirectorySelection | null>,
    stage: 'picking' | 'reading' = 'reading',
  ) => {
    setError('')
    setDirectoryStage(stage)
    try {
      const value = await read()
      if (value) {
        setDirectoryStage(null)
        await inspect(value)
      }
    } catch (reason: unknown) {
      if (reason instanceof DOMException && ['AbortError', 'NotAllowedError', 'SecurityError', 'NotReadableError', 'NotFoundError'].includes(reason.name)) {
        setError('浏览器未能读取这个文件夹。请确认已允许读取，或使用普通选择、拖入项目文件夹。')
      } else {
        setError(reason instanceof Error && !(reason instanceof DOMException) ? reason.message : '无法读取目录，请重新选择或拖入项目文件夹')
      }
    } finally { setDirectoryStage(null) }
  }
  const pickOrdinary = () => {
    setError('')
    setDirectoryStage('native')
    fileInput.current?.click()
  }
  const pick = () => {
    if (!supportsFullPicker) return pickOrdinary()
    void readDirectory(() => readPicker(() => setDirectoryStage('reading')), 'picking')
  }
  const start = async (value: Batch) => {
    manualStop.current = false
    apply(value); setSelection(null); setIssues([]); setChecked(null); setConfirm(false); setError(''); setRunning(true)
    startTime.current = performance.now()
    if (value.status === '已暂存') { setRunning(false); return }
    let waitingForTurn = value.queued
    const job = new Uploader(value, selection!.entries, update => {
      if (manualStop.current || uploader.current !== job) return
      apply(update)
      if (waitingForTurn && !update.queued) {
        waitingForTurn = false
        startTime.current = performance.now()
      }
    }, received => {
      if (manualStop.current || uploader.current !== job) return
      const transferred = Math.max(0, received - initialBytes)
      setTransfer({ progress: received, speed: transferred / Math.max((performance.now() - startTime.current) / 1000, 0.1) })
    })
    const initialBytes = job.bytesReceived
    setTransfer({ speed: 0, progress: initialBytes })
    uploader.current = job
    try {
      const final = await job.run()
      if (!manualStop.current && uploader.current === job) {
        apply(final)
        const transferred = job.bytesReceived - initialBytes
        if (final.status === '已暂存' && transferred > 0) {
          lastUploadSpeed = transferred / Math.max((performance.now() - startTime.current) / 1000, 0.1)
          setTransfer({ progress: job.bytesReceived, speed: lastUploadSpeed })
        }
      }
    }
    catch (reason: unknown) {
      if (manualStop.current || uploader.current !== job) return
      if (!(reason instanceof DOMException && reason.name === 'AbortError')) setError(reason instanceof Error ? reason.message : '上传中断，请继续上传')
      apply(job.snapshot())
      setRunning(false)
      setTransfer({ speed: 0, progress: 0 })
      try {
        const paused = await pauseBatch(value.id, value.upload_token)
        if (!manualStop.current && uploader.current === job) apply(paused)
      } catch { /* 保留已收到的进度；重新登录后继续。 */ }
    }
    finally { if (uploader.current === job) { setRunning(false); uploader.current = null } }
  }
  const clearHistoricalIntent = () => {
    const pending = historicalIntent.current
    if (!pending) return
    historicalIntent.current = null
    try {
      if (sessionStorage.getItem(pending.slot) === pending.key) sessionStorage.removeItem(pending.slot)
    } catch { /* 浏览器存储不可用 */ }
  }
  const createOrResume = async (acceptChanges = false) => {
    if (!selection || won === null || preparation.current || uploader.current) return
    if (!resumeId && !batch && (!available(projectId ? 'postop.supplement' : 'upload.new_project')
      || checked?.code_status === 'need_h_code' && !available('upload.historical_project'))) return
    const attempt = new AbortController()
    preparation.current = attempt
    manualStop.current = false
    setBusy(true); setError('')
    try {
      const body = { folder_name: selection.folder_name, files: manifest(selection.entries), acks }
      const existingId = resumeId ?? (batch && ['上传中', '上传中断'].includes(batch.status) ? batch.id : null)
      if (!existingId && !projectId && checked?.code_status === 'need_h_code' && !validYear) {
        setError('请选择历史项目实际所属年份')
        return
      }
      const session = useAuthStore.getState()
      const resume = async (current: Batch) => {
        const prefixes = await resumePrefixes(current.files, selection.entries, attempt.signal)
        for (;;) {
          attempt.signal.throwIfAborted()
          if (useAuthStore.getState() !== session) throw new Error('账号已切换，请重新选择文件夹')
          const result = await resumeBatch(current.id, { ...body, accept_changes: acceptChanges,
            confirmed_differences: acceptChanges ? differences ?? undefined : undefined, prefixes })
          if (!result.resume_pending || attempt.signal.aborted) return result
          setConfirm(false)
          apply(result)
          await waitForTurn(result, attempt.signal, apply)
        }
      }
      let value: Batch
      if (existingId) {
        value = await resume(await getBatch(existingId))
      } else if (projectId) {
        value = await createSupplement(projectId, { ...body, won })
      } else {
        const createBody = { ...body, won, company_id: companyId,
          historical_year: checked?.code_status === 'need_h_code' ? Number(year) : undefined }
        if (createBody.historical_year) {
          if (!session.user) throw new Error('请重新登录后创建历史项目')
          const slot = await historicalIntentSlot(session.user.id, createBody)
          attempt.signal.throwIfAborted()
          if (useAuthStore.getState() !== session) throw new Error('账号已切换，请重新选择文件夹')
          if (historicalIntent.current?.slot !== slot) {
            let key: string | null = null
            try { key = sessionStorage.getItem(slot) } catch { /* 本页内仍复用同一请求 */ }
            key ||= Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
            historicalIntent.current = { slot, key }
            try { sessionStorage.setItem(slot, key) } catch { /* 本页内仍复用同一请求 */ }
          }
          value = await createBatch(createBody, historicalIntent.current.key)
          if (useAuthStore.getState() !== session) return
          historicalIntent.current.batchId = value.id
          if (!value.upload_token && !attempt.signal.aborted) {
            apply(value)
            if (['上传中', '上传中断'].includes(value.status)) value = await resume(value)
            else {
              clearHistoricalIntent()
              navigate(`/batches/${value.id}`, { replace: true })
              return
            }
          }
        } else value = await createBatch(createBody)
      }
      if (attempt.signal.aborted) {
        if (value.upload_token || value.resume_pending) await pauseBatch(value.id, value.upload_token)
        return
      }
      if (value.differences && !value.upload_token && value.status !== '已暂存') {
        apply(value); setDifferences(value.differences); setConfirm(false); return
      }
      if (historicalIntent.current?.batchId === value.id) clearHistoricalIntent()
      void start(value)
    } catch (reason: unknown) {
      if (!attempt.signal.aborted) {
        if (liveBatch.current?.resume_pending) {
          try { apply(await pauseBatch(liveBatch.current.id, null)) } catch { /* 心跳超时后由服务端释放 */ }
        }
        const pendingCreation = historicalIntent.current && !historicalIntent.current.batchId
        if (reason instanceof ApiError && reason.code === 'upload_intent_changed') clearHistoricalIntent()
        setError(pendingCreation && reason instanceof ApiError && (reason.status === 0 || reason.status >= 500)
          ? '尚未收到历史项目的建批回执。可重新确认上传，系统会查询原批次。'
          : reason instanceof Error ? reason.message : '无法开始上传')
      }
    }
    finally { if (preparation.current === attempt) { preparation.current = null; setBusy(false) } }
  }
  const pause = async () => {
    manualStop.current = true
    preparation.current?.abort()
    uploader.current?.stop()
    if (uploader.current) apply(uploader.current.snapshot())
    setRunning(false)
    setTransfer({ speed: 0, progress: 0 })
    const current = liveBatch.current
    if (!current) return
    try {
      const paused = await pauseBatch(current.id, current.upload_token)
      if (liveBatch.current === current) apply(paused)
    } catch (reason: unknown) {
      if (liveBatch.current === current) setError(reason instanceof Error ? reason.message : '暂停失败')
    }
  }
  const onTerminated = (value: Batch) => {
    manualStop.current = true
    preparation.current?.abort()
    uploader.current?.stop()
    apply(value)
    setTransfer({ speed: 0, progress: 0 })
    setRunning(false)
  }
  const { total, confirmed } = useMemo(() => {
    let total = 0, confirmed = 0
    for (const file of batch?.files ?? []) { total += file.size; confirmed += file.bytes_received }
    return { total, confirmed }
  }, [batch?.files])
  const received = running ? progress : confirmed
  const thumbnails = useBatchThumbnails(batch?.id ?? 0, batch?.status, batch?.files)
  const { warnings, blocked, colorFor } = useMemo(() => ({
    warnings: [...new Set(issues.filter(issue => issue.level === 'warn').map(issue => issue.rule_code))],
    blocked: issues.some(issue => issue.level === 'block'),
    colorFor: issueLevels(issues),
  }), [issues])
  const validYear = /^[0-9]{1,4}$/.test(year) && Number(year) >= 1
  const needsYear = !projectId && checked?.code_status === 'need_h_code' && !batch
  const supplementPaused = !available('postop.supplement')
  const historicalPaused = !resumeId && needsYear && !available('upload.historical_project')
  const ready = !historicalPaused && !busy && checked && !(checked.code_status === 'exists' && !projectId && !resumeId) && !blocked && (!needsYear || validYear) && warnings.every(code => acks.includes(code))
  const choose = !batch || !!selection || batch.status === '上传中断' || batch.status === '上传中' && !running
  const { selectionFiles, selectionBytes } = useMemo(() => {
    const selectionFiles = selection?.entries.filter(e => !e.is_dir && !isIgnored(e)) ?? []
    return { selectionFiles, selectionBytes: selectionFiles.reduce((sum, file) => sum + (file.file?.size ?? 0), 0) }
  }, [selection])
  const estimatedSeconds = !resumeId && !batch && lastUploadSpeed > 0 ? Math.ceil(selectionBytes / lastUploadSpeed) : 0
  const step = batch ? batch.status === '已暂存' ? 3 : 2 : selection ? 1 : 0
  if (!resumeId && !batch && !available(projectId ? 'postop.supplement' : 'upload.new_project')) {
    return <Panel><UnderConstruction /></Panel>
  }
  return <div className="upload-layout">
    <Panel className="!p-4"><h2 className="font-semibold">入库流程</h2>
      <ol className="mt-4 space-y-3">{['选择项目文件夹', '核对预检结果', '分片上传', '填写主图预描述'].map((title, index) =>
        <li key={title} className={`flex items-start gap-2 text-sm ${step === index ? 'font-semibold text-blue-700' : 'text-slate-600'}`} aria-current={step === index ? 'step' : undefined}>
          <span className={`grid size-5 shrink-0 place-items-center rounded-full text-xs ${step === index ? 'bg-blue-100' : 'bg-slate-100'}`}>{step > index ? <Icon name="check" className="!size-3" /> : index + 1}</span>
          {title}
        </li>)}</ol>
      {batch && <div className="mt-4 space-y-2 border-t border-slate-200 pt-4"><p className="break-all text-xs text-slate-500">{batch.batch_no}</p><Badge tone="info">{batch.queued ? '排队中' : batch.status}</Badge></div>}
    </Panel>
    <div className="min-w-0 space-y-4"><Panel><h1 className="text-2xl font-semibold">{resumeId ? '继续上传' : replaceTarget ? '上传替换主图' : projectId ? '补充已入库项目' : '上传新项目'}</h1>
    {choose && <p className="mt-3 text-sm text-slate-500">{resumeId || batch ? '请选择上次上传的原文件夹，无需改名。'
      : projectId ? `补充文件夹按「${projectFolderPattern}」命名，沿用目标项目编号，只放本次要补充或替换的文件。`
      : `最外层文件夹按「${projectFolderPattern}」命名，例如 P2026-0012-青禾食品-中秋礼盒。企业名称也可填写分部或子项目的实际名称。`}</p>}
    {choose && !resumeId && !replaceTarget && !batch && <p className="mt-2 text-sm text-slate-500">
      草稿和修改稿可放在项目下的「中间过程文件」中，里面的图片只做资料保存。缺少该文件夹时，入库会自动补齐。
    </p>}
    {error && !confirm && <p role="alert" className="mt-5 text-red-800">{error}</p>}
    {batch && <p className="mt-4 break-all text-sm text-slate-600">{batch.batch_no} · {batch.folder_name}{!batch.queued && ' · ' + batch.status}</p>}
    {!batch && !projectId && <fieldset className="mt-6">
      <legend className="mb-3 text-sm font-medium">项目分类（必选）</legend>
      <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 7rem), 1fr))' }}>
        {categories.map(({ key, value, label }) => <label key={key}
          className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2.5 text-sm ${won === value
            ? 'border-blue-500 bg-blue-50 font-medium text-blue-800' : 'border-slate-200 hover:bg-slate-50'}`}>
          <input type="radio" name="won" value={key} checked={won === value} onChange={() => setWon(value)} className="accent-blue-600" />
          {label}
        </label>)}
      </div>
    </fieldset>}
    {choose && won !== null && <div className="mt-6 rounded-xl border-2 border-dashed border-blue-200 bg-blue-50 px-4 py-9 text-center" onDragOver={event => event.preventDefault()} onDrop={event => {
      event.preventDefault()
      if (!busy && !directoryBusy) void readDirectory(() => readDrop(event.dataTransfer.items))
    }}>
      <p className="mb-4 text-slate-700">{resumeId ? '重新拖入同一项目文件夹，核对续传清单' : '把项目文件夹拖到这里'}</p>
      <div className="flex flex-wrap justify-center gap-2">
        <Button disabled={busy || directoryBusy} onClick={pick}>选择文件夹</Button>
        {supportsFullPicker && <Button primary={false} disabled={busy || directoryBusy} onClick={pickOrdinary}>使用普通选择</Button>}
      </div>
      {(directoryStage || checkingDirectory) && <p role="status" className="mt-3 text-sm text-slate-600">
        {directoryStage === 'picking' || directoryStage === 'native' ? '请在浏览器对话框中确认文件夹并允许读取…' : directoryStage === 'reading' ? '正在读取文件夹…' : '正在预检文件夹…'}
      </p>}
      <input type="file" hidden ref={attachFileInput} {...{ webkitdirectory: '' }}
        onChange={event => {
          const files = Array.from(event.currentTarget.files ?? [])
          event.currentTarget.value = ''
          if (!busy && !directoryBusy) void readDirectory(() => readInput(files))
        }} />
    </div>}
    {selection && !selection.preservesEmptyDirectories && <p role="alert" className="mt-4 text-amber-800">该浏览器的普通文件夹选择无法列出空目录。包含空文件夹时，请改用拖入方式，或使用 Chrome / Edge 目录选择。</p>}
    {selection && needsYear && !historicalPaused && <label className="mt-5 block text-sm">实际所属年份（必填）<input type="number" min={1} max={9999} required className="field ml-4 max-w-32" value={year} onChange={event => setYear(event.target.value)} /></label>}
  </Panel>
    {batch?.queued && <Panel className="!p-4">
      <h2 className="font-semibold">上传排队中</h2>
      <UploadQueueStatus batch={batch} auto={running || busy} />
      {(running || busy) && <div className="mt-3"><Button primary={false} onClick={() => void pause()}>取消排队</Button></div>}
    </Panel>}
  {selection && <Panel><h2 className="text-xl font-semibold">预检结果</h2>
  {newProject && checked?.project_code && <div className="mt-4 rounded-xl bg-blue-50 px-4 py-3 text-sm">
    <dl className="grid gap-3 sm:grid-cols-3">
      <div><dt className="text-xs text-slate-600">立项编号</dt><dd className="break-all font-medium">{needsYear ? 'H（系统发号）' : checked.project_code}</dd></div>
      <div><dt className="text-xs text-slate-600">企业或分部名称</dt><dd className="break-all font-medium">{checked.company_name}</dd></div>
      <div><dt className="text-xs text-slate-600">项目名称</dt><dd className="break-all font-medium">{checked.project_name}</dd></div>
    </dl>
    {selection.folder_name.includes('_') && checked.code_status !== 'exists' && !blocked &&
      <p className="mt-2 text-xs text-blue-800">新项目入库时会将两处下划线改为短横线（-），本地文件夹名称不变。</p>}
  </div>}
  <div className="mt-4 grid grid-cols-1 gap-4 2xl:grid-cols-2">
    <div className="min-w-0 rounded-xl bg-slate-50 p-4 font-mono text-xs">
      <p className={`mb-3 font-semibold ${blocked ? 'text-red-800' : warnings.length ? 'text-amber-700' : 'text-slate-600'}`}>{selection.folder_name}</p>
      <FilePages key={selection.folder_name} count={selection.entries.length}>{(start, end) =>
        <div key={start} className="max-h-96 overflow-auto">{selection.entries.slice(start, end).map(entry =>
          <p key={entry.rel_path} className={`break-all py-1 ${colorFor(entry.rel_path, entry.is_dir)}`} style={{ paddingLeft: (entry.rel_path.split('/').length - 1) * 12 }}>{entry.is_dir ? '▸ ' : '· '}{entry.rel_path}</p>)}</div>}
      </FilePages>
    </div>
    <div className="min-w-0">{issues.length ? <FilePages key={selection.folder_name} count={issues.length}>{(start, end) =>
      <div key={start} className="max-h-96 overflow-auto space-y-3">{issues.slice(start, end).map((issue, index) =>
        <p key={index} className={`text-sm ${issue.level === 'block' ? 'text-red-800' : issue.level === 'warn' ? 'text-amber-800' : 'text-slate-400'}`}>{issue.level === 'block' ? '拦截' : issue.level === 'warn' ? '提醒' : '忽略'} · {issue.message}<span className="mt-1 block text-xs">{issue.path}</span></p>)}</div>}
    </FilePages> : checked && <p className="text-emerald-800">预检通过</p>}</div>
  </div>
  {showCompany && <section className="mt-5 space-y-3 rounded-xl border border-slate-200 p-4">
    <h3 className="font-semibold">项目归属</h3>
    <p className="text-sm text-slate-600">{companyId
      ? chosenCompany === undefined ? '已按企业标准名或已登记的别名匹配，可调整归属。' : '已选择归属企业。'
      : '可为这个分部或子项目选择归属企业，也可先上传，由终审核定。'}</p>
    {catalog.isPending ? <p className="text-sm text-slate-500">正在读取企业目录…</p> :
      catalog.isError ? <div className="flex flex-wrap items-center gap-2 text-sm"><span role="alert">{catalog.error.message}</span>
        <Button primary={false} onClick={() => void catalog.refetch()}>重新读取企业目录</Button></div> :
        <CompanySelect key={selection.folder_name} industries={catalogRoot?.industries ?? []} rawName={checked.company_name}
          refreshing={catalog.isFetching} onRefresh={() => void catalog.refetch()}
          companyId={companyId ?? null} onChange={setChosenCompany} emptyLabel="暂不指定，交由终审核定" />}
  </section>}
  <div className="mt-6 space-y-3">{warnings.map(code => <label key={code} className="block text-sm"><input type="checkbox" checked={acks.includes(code)} onChange={event => setAcks(event.target.checked ? [...acks, code] : acks.filter(v => v !== code))} className="mr-2" />我已知晓：{issues.find(issue => issue.rule_code === code)?.message}</label>)}</div>
    <div className="mt-7">{!projectId && !resumeId && checked?.code_status === 'exists' && checked.project_id && selection ?
      supplementPaused ? <UnderConstruction /> : <Button disabled={busy} onClick={() => {
        const existingProject = checked.project_id!
        setTurnedIntoSupplement(existingProject)
        void getOperationOptions(existingProject).then(value => { setWon(value.before.project.won); return inspect(selection, existingProject) })
          .catch((reason: Error) => setError(reason.message))
      }}>补充到这个项目</Button> : historicalPaused ? <UnderConstruction /> : blocked ? <p className="text-red-800">有 {issues.filter(i => i.level === 'block').length} 个拦截项，请修改后重新拖入</p> : <Button disabled={!ready} onClick={() => setConfirm(true)}>{resumeId ? '核对清单并继续' : '开始上传'}</Button>}</div>
  </Panel>}
  {differences && <Panel><h2 className="text-xl">续传清单有差异</h2>{Object.entries(differences).map(([key, paths]) => <p key={key} className="mt-3 text-sm">{{ added: '新增', missing: '缺失', changed: '大小、修改时间或已上传内容不一致', directories: '目录变化' }[key]}：{paths.join('、') || '无'}</p>)}
    <div className="mt-6"><Button disabled={busy} onClick={() => void createOrResume(true)}>确认差异，变化文件重新上传</Button></div></Panel>}
    </div>
    <div className="min-w-0 space-y-4">
    {(!batch || selection) && !batch?.queued && <Panel className="!p-4">
      <div className="flex items-center gap-2"><Icon name="upload" className="text-blue-600" /><h2 className="font-semibold">上传队列</h2></div>
      {selection ? <p className="mt-3 text-slate-600">{selectionFiles.length} 个文件等待{blocked ? '处理预检拦截项' : '确认上传'}</p> :
        <p className="mt-3 text-slate-500">选择项目文件夹后显示文件和进度。</p>}
    </Panel>}
    {batch && !selection && <Panel className="!p-4"><h2 className="font-semibold">上传进度</h2><progress className="mt-6 h-3 w-full accent-blue-600" max={Math.max(total, 1)} value={total ? received : batch.status === '已暂存' ? 1 : 0} />
    <p className="mt-3 text-sm text-slate-600">{formatBytes(received)} / {formatBytes(total)}{!batch.queued && <> · {formatBytes(Math.round(speed))}/秒 · 预计剩余 {speed > 0 ? Math.ceil((total - received) / speed) + ' 秒' : '—'}</>}</p>
    <FilePages key={batch.id} count={batch.files.length}>{(start, end) => {
      const rows = running && uploader.current ? uploader.current.page(start, end) : batch.files.slice(start, end)
      const partialLabel = batch.status === '上传中断' ? '已中断' : '上传中'
      return <div key={start} className="my-6 max-h-96 overflow-auto text-sm">{rows.map(file => <div key={file.id} className="flex flex-wrap items-center justify-between gap-1 border-b border-slate-400/10 py-3"><div className="flex min-w-0 items-center gap-4">
        {!['已撤回', '已终止'].includes(batch.status) && file.upload_status === 'done' && file.conflict !== 'duplicate' && /^(套装|单品)\/[^/]+\.(jpe?g|png)$/i.test(file.rel_path)
          && <ThumbnailPreview batchId={batch.id} file={{ ...file, ...thumbnails.get(file.id) }} retry={canPollThumbnails(batch.status)} />}
        <span className="break-all">{file.rel_path}</span></div><span className="shrink-0 text-slate-500">{file.upload_status === 'done' ? '已完成' : file.upload_status === 'partial' ? partialLabel : '等待'} · {formatBytes(file.bytes_received)} / {formatBytes(file.size)}</span></div>)}</div>
    }}</FilePages>
    <div className="flex flex-wrap gap-2">{running && !batch.queued && <Button onClick={() => void pause()}>暂停</Button>}
      {batch.status === '上传中断' && <Button onClick={() => { setBatch(null); navigate(`/upload?resume=${batch.id}${replaceTarget ? `&replace=${replaceTarget}` : ''}`) }}>重新拖入继续</Button>}
      {batch.status === '已暂存' && (projectId ? <Link to={`/batches/${batch.id}/operation${replaceQuery}`} className="ui-button ui-primary">核对补充文件</Link> : <Link to={'/batches/' + batch.id + '/pre-descriptions'} className="ui-button ui-primary">填写主图预描述</Link>)}
      {['上传中', '上传中断', '已暂存'].includes(batch.status) && <TerminateBatchButton id={batch.id} disabled={busy} onTerminated={onTerminated} />}</div>
    {batch.termination_reason && <p className="mt-5 text-sm text-slate-600">终止原因：{batch.termination_reason}</p>}
    {batch.status === '已暂存' && <p className="mt-5 text-emerald-800">{batch.files.length} 个文件已到达临时区，指纹已计算。</p>}
    {['AI 处理中', 'AI 处理失败', '待核对'].includes(batch.status) && <p className="mt-5 text-emerald-800">{batch.status === '待核对'
      ? <Link to={`/batches/${batch.id}/review${replaceQuery}`} className="ui-button ui-primary">进入核对页</Link>
      : <Link to={`/batches/${batch.id}${replaceQuery}`} className="ui-button ui-secondary">查看 AI 进度与结果</Link>}</p>}
  </Panel>}
    </div>
  <Dialog open={confirm && !historicalPaused} title="确认上传" onClose={() => setConfirm(false)}>
    <div className="space-y-3 text-sm">
      <p>编号：{batch?.project_code ?? (checked?.project_code === 'H' ? `系统将发放 H${year}-四位流水` : checked?.project_code)}</p>
      <p>文件夹中的名称：{checked?.company_name}</p>
      {showCompany && <p>归属企业：{company?.name ?? (companyId ? placement?.split('/').at(-1) || '已匹配' : '待终审核定')}</p>}
      <p>项目：{checked?.project_name}</p>
      <p className="break-all">{categoryLabel(won)} · {placement || '位置待定'}</p>
      <p>{selectionFiles.length} 个文件 · {formatBytes(selectionBytes)}</p>
      <p>{estimatedSeconds > 0
        ? `按上次传输速度预计约 ${estimatedSeconds} 秒`
        : '开始传输后将按实际速度估算剩余时间。'}</p>
      {error && <p role="alert" className="text-red-800">{error}</p>}
      <Button disabled={busy} onClick={() => void createOrResume()}>{busy ? resumeId || batch ? '正在核对续传文件…' : '正在创建上传批次…' : '确认上传'}</Button>
    </div>
  </Dialog>
  </div>
}
