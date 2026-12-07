import { useEffect, useRef, useState } from 'react'
import { planFields, updatePlan, type Plan, type Remix } from '../../api/remix'
import { describeError } from '../../lib/download'
import { Button, ErrorState, Select, Textarea } from '../ui'

type Draft = {revision: number; changes: Partial<Plan>}
export function PlanCard({detail, disabled, markDirty, accept, refresh}: {
  detail: Remix; disabled: boolean; markDirty: (value: boolean) => void
  accept: (value: Remix) => Promise<void>; refresh: () => void
}) {
  const [draft, setDraft] = useState<Draft | null>(null)
  const latestDraft = useRef<Draft | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const conflict = !saving && draft !== null && draft.revision !== detail.revision
  function edit(key: keyof Plan, value: string) {
    const changes = {...draft?.changes,[key]:value}
    if (!saving && detail.plan[key] === value) delete changes[key]
    const dirty = Object.keys(changes).length > 0
    markDirty(dirty)
    latestDraft.current = dirty ? {revision:draft?.revision ?? detail.revision,changes} : null
    setDraft(latestDraft.current)
    setError('')
    setSaved(false)
  }
  useEffect(() => {
    if (!draft || saving || disabled || conflict || error) return
    const timer = setTimeout(async () => {
      setSaving(true)
      try {
        const stored = await updatePlan(detail.id, draft.revision, draft.changes)
        await accept(stored)
        // 用户可以在保存期间继续输入。仅移除这次保存已经确认的字段。
        const remaining = {...latestDraft.current?.changes}
        for (const field of Object.keys(remaining) as (keyof Plan)[]) {
          if (remaining[field] === draft.changes[field] || remaining[field] === stored.plan[field]) delete remaining[field]
        }
        latestDraft.current = Object.keys(remaining).length ? {revision:stored.revision,changes:remaining} : null
        setDraft(latestDraft.current)
        markDirty(!!latestDraft.current)
        setSaved(!latestDraft.current)
      } catch (e) {
        setError(describeError(e))
        refresh()
      } finally { setSaving(false) }
    },650)
    return () => clearTimeout(timer)
  }, [draft, saving, disabled, conflict, error, detail.id, markDirty, accept, refresh])
  return <section aria-labelledby="remix-plan" className="space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-2"><h2 id="remix-plan" className="font-semibold">设计方案</h2>
      <span className="text-xs text-slate-500" role="status">{saving ? '正在保存…' : draft ? '有未保存的修改' : saved ? '修改已保存' : `第 ${detail.revision} 版`}</span>
    </div>
    <p className="text-xs text-slate-500">此卡记录概念设计要求，生产可行性需另行确认。</p>
    <fieldset disabled={disabled || conflict} className="space-y-3">
      {Object.entries(planFields).map(([key,label]) => {
        const field = key as keyof Plan
        const value = draft?.changes[field] ?? detail.plan[field] ?? ''
        return <label key={field} className="block text-sm"><span className="font-medium">{label}</span>{detail.sources[field] && <small className="ml-2 text-slate-500">{detail.sources[field]}</small>}
          {field === 'reference_mode' ? <Select value={value} onChange={e => edit(field,e.target.value)}>
            <option value="">请选择参考方式</option><option value="edit">保留原款改造</option><option value="inspire">借原图重新设计</option>
          </Select> : <Textarea rows={field === 'keep' || field === 'change' ? 2 : 1} value={value}
            maxLength={1800} onChange={e => edit(field,e.target.value)} />}
        </label>
      })}
    </fieldset>
    {error && <ErrorState retry={!conflict ? () => setError('') : undefined}>{error}</ErrorState>}
    {conflict && <div role="alert" className="space-y-2 rounded-md bg-amber-50 p-3 text-sm">其他页面已更新方案。请复制需要保留的修改，再载入最新版本。
      <Button primary={false} onClick={() => {latestDraft.current = null; setDraft(null); setError(''); markDirty(false); setSaved(false)}}>放弃本页修改并载入最新版</Button></div>}
  </section>
}
