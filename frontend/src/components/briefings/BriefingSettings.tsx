import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { checkCredentials, putSettings, sendTest, type SaveSettings, type Settings, type Target } from '../../api/briefings'
import { Badge, Button, Checkbox, Dialog, ErrorState, Icon, Input, Panel, Select } from '../ui'
import { kinds, periods, sectionLabels, sections, targetName } from './format'

const scheduleLabels = { daily: '每天', weekly: '每周一', monthly: '每月 1 日' }
const checkClass = 'flex items-center gap-2'
const hint = 'text-xs leading-5 text-slate-500'
function editable({ has_secret, ai_ready, ai_model, allow_external, ...fields }: Settings): SaveSettings { return fields }

export function BriefingSettings({ initial, onClose, onSaved }: {
  initial: Settings; onClose: () => void; onSaved: (saved: Settings) => void
}) {
  const [draft, setDraft] = useState(() => editable(initial))
  const [secret, setSecret] = useState('')
  const [clear, setClear] = useState(false)
  const [dialog, setDialog] = useState<'discard' | 'save' | number>()
  const changed = !!secret || clear || JSON.stringify(editable(initial)) !== JSON.stringify(draft)
  const save = useMutation({
    mutationFn: () => putSettings({ ...draft, ...(secret ? { client_secret: secret } : clear ? { clear_secret: true } : {}) }),
    onSuccess: saved => {
      setSecret('')
      setClear(false)
      setDraft(editable(saved))
      onSaved(saved)
    },
  })
  const verify = useMutation({
    mutationFn: (index: number | null) => index === null ? checkCredentials(initial.revision) : sendTest(initial.revision, index),
  })
  function edit(changes: Partial<SaveSettings>) {
    if (save.status !== 'idle') save.reset()
    if (verify.status !== 'idle') verify.reset()
    setDraft(prev => ({ ...prev, ...changes }))
  }
  function editTarget(index: number, values: Partial<Target>) {
    edit({ targets: draft.targets.map((t, i) => i === index ? { ...t, ...values } : t) })
  }
  const credentials = initial.allow_external && !!initial.client_id && initial.has_secret && !changed
  const testing = typeof dialog === 'number' ? initial.targets[dialog] : null
  const attached = draft.ding_enabled && initial.allow_external
  const activePlans = periods.filter(p => draft[p].enabled)
  const recipients = draft.targets.filter(t => attached &&
    ((t.reports && draft.auto_send && activePlans.length > 0) || (t.alerts && draft.alerts_enabled)))
  const busy = save.isPending || verify.isPending
  const secretReady = (initial.has_secret && !clear) || !!secret
  const names = draft.targets.map(t => t.label.trim())
  const ids = draft.targets.map(t => t.type + ':' + t.id.trim())
  const identifiers = [draft.client_id, draft.robot_code, ...draft.targets.map(t => t.id)]
  const problem = !draft.sections.length ? '请至少选择一个统计模块。'
    : new Set(names).size !== names.length || new Set(ids).size !== ids.length ? '接收人名称和接收目标不可重复。'
    : identifiers.some(id => /[\s\p{C}]|:\/\//u.test(id)) ? '标识不能包含空白、控制字符或网址。'
    : initial.has_secret && initial.client_id !== draft.client_id && !clear && !secret ? '更换 Client ID 后请重新填写密钥，或清除旧密钥。'
    : draft.ding_enabled && !(draft.client_id && draft.robot_code && secretReady && draft.targets.length)
      ? '请先填写完整的机器人凭据并添加接收人。'
      : draft.auto_send && !draft.targets.some(t => t.reports) ? '请为定时简报指定接收人。' : ''

  return <form className="space-y-4" onSubmit={e => {
    e.preventDefault()
    if (problem || busy || !changed) return
    if (clear || recipients.length || (draft.ai_enabled && !initial.ai_enabled) || (draft.ding_people && !initial.ding_people)) setDialog('save')
    else save.mutate()
  }}>
    <fieldset disabled={busy} className="briefing-setup min-w-0">
      <div className="min-w-0 space-y-4">
        <Panel className="space-y-4">
          <h2 className="font-semibold">统计内容与总结</h2>
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,7.5rem),1fr))] gap-3">
            {sections.map(section => <label key={section} className={checkClass}>
              <Checkbox checked={draft.sections.includes(section)} onChange={e => edit({ sections: e.target.checked
                ? [...draft.sections, section] : draft.sections.filter(s => s !== section) })} />{sectionLabels[section]}
            </label>)}
          </div>
          <p className={hint}>勾选「人员活跃」「检索」「上传与文件」可分别查看谁登录、搜了什么和上传了哪些项目。成员操作由工作台按日志整理。</p>
          <div className="space-y-2 border-t border-slate-100 pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className={checkClass}><Checkbox checked={draft.ai_enabled} onChange={e => edit({ ai_enabled: e.target.checked })} />启用 AI 总结</label>
              <Badge tone={initial.ai_ready ? 'info' : 'neutral'}>{initial.ai_ready ? initial.ai_model : '模型未就绪'}</Badge>
            </div>
            <p className={hint}>沿用工作台的 AI 配置，仅向模型提供脱敏统计。关闭 AI 或调用失败时，仍会生成本地汇总。</p>
            <label className="flex items-center justify-between gap-3">总结详略
              <Select className="!w-auto" value={draft.depth} onChange={e => edit({ depth: e.target.value as Settings['depth'] })}>
                <option value="short">精简</option><option value="standard">标准</option><option value="detailed">详细</option>
              </Select>
            </label>
          </div>
        </Panel>
        <Panel className="space-y-3">
          <h2 className="font-semibold">定时生成</h2>
          <p className={hint}>按北京时间汇总上一个完整周期。即使暂未接入钉钉，简报也会保留在站内。</p>
          {periods.map(period => <div key={period} className="flex flex-wrap items-center justify-between gap-2">
            <label className={checkClass}>
              <Checkbox checked={draft[period].enabled} onChange={e => edit({ [period]: { ...draft[period], enabled: e.target.checked } })} />
              {kinds[period]} · {scheduleLabels[period]}
            </label>
            <Input type="time" className="!w-auto" required aria-label={kinds[period] + '生成时间'} disabled={!draft[period].enabled}
              value={draft[period].time} onChange={e => edit({ [period]: { ...draft[period], time: e.target.value } })} />
          </div>)}
        </Panel>
        <Panel className="space-y-3">
          <h2 className="font-semibold">规则告警</h2>
          <label className={checkClass}><Checkbox checked={draft.alerts_enabled} onChange={e => edit({ alerts_enabled: e.target.checked })} />自动记录告警</label>
          <p className={hint}>独立于定时任务，关注关键配置和角色变更、物理删除、入库或备份异常、高频下载、AI 连续失败和审核超期。</p>
          <label className="flex flex-wrap items-center justify-between gap-2">单人 10 分钟下载阈值（次）
            <Input className="!w-24" type="number" min={1} max={10000} required value={draft.download_limit || ''}
              onChange={e => edit({ download_limit: Number(e.target.value) })} />
          </label>
        </Panel>
      </div>
      <Panel className="space-y-5">
        <div className="space-y-2">
          <h2 className="flex flex-wrap items-center gap-2 font-semibold">钉钉机器人 <Badge>可选</Badge></h2>
          <p className={hint}>使用企业内部应用机器人。申请后在这里填写应用凭据和接收人，保存后即可验证和测试。</p>
          {!initial.allow_external && <p className="rounded-lg bg-amber-50 p-3 text-amber-900">当前环境禁止钉钉外发，仍可在站内预览消息。</p>}
        </div>
        <div className="field-grid">
          <label>Client ID（AppKey）
            <Input autoComplete="off" maxLength={256} className="mt-1" value={draft.client_id} onChange={e => edit({ client_id: e.target.value })} />
          </label>
          <label>Robot Code
            <Input autoComplete="off" maxLength={256} className="mt-1" value={draft.robot_code} onChange={e => edit({ robot_code: e.target.value })} />
          </label>
        </div>
        <div className="space-y-2">
          <label className="block">Client Secret（AppSecret）
            <Input type="password" maxLength={512} autoComplete="new-password" className="mt-1" disabled={clear}
              placeholder={initial.has_secret ? '已保存，留空保持不变' : '填写应用密钥'} value={secret}
              onChange={e => { edit({}); setSecret(e.target.value) }} />
          </label>
          <div className="flex flex-wrap items-center justify-between gap-2">
            {initial.has_secret && <label className={checkClass}><Checkbox checked={clear}
              onChange={e => { edit({}); setClear(e.target.checked); setSecret('') }} />清除已保存的密钥</label>}
            <Button primary={false} disabled={!credentials} loading={verify.isPending && verify.variables === null}
              onClick={() => verify.mutate(null)}>验证应用凭据</Button>
          </div>
          <p className={hint}>验证仅检查已保存的应用凭据，不会发送消息。测试会真实发送一条消息，无需先开启推送。</p>
        </div>
        <div className="space-y-3 border-y border-slate-200 py-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-medium">接收人 · {draft.targets.length} / 10</h3>
            <Button primary={false} disabled={draft.targets.length >= 10}
              onClick={() => edit({ targets: [...draft.targets, { type: 'group', label: '', id: '', reports: true, alerts: false }] })}>
              <Icon name="plus" />添加接收人
            </Button>
          </div>
          {draft.targets.map((target, i) => <fieldset key={i} className="min-w-0 space-y-3 rounded-lg bg-slate-50 p-3">
            <div className="flex flex-wrap gap-2">
              <Select value={target.type} className="!w-auto" aria-label={'接收类型 ' + (i + 1)}
                onChange={e => editTarget(i, { type: e.target.value as Target['type'], id: '' })}>
                <option value="group">群聊</option><option value="user">个人</option>
              </Select>
              <Input required className="min-w-0 flex-1 basis-32" maxLength={40} placeholder="唯一备注名" aria-label={'备注名 ' + (i + 1)}
                value={target.label} onChange={e => editTarget(i, { label: e.target.value })} />
              <Button primary={false} aria-label={'移除接收人 ' + (i + 1)}
                onClick={() => edit({ targets: draft.targets.filter((_, index) => index !== i) })}><Icon name="trash" /></Button>
            </div>
            <label className="block text-xs text-slate-600">
              {target.type === 'group' ? '群会话 ID（openConversationId）' : '企业内 User ID（userId）'}
              <Input className="mt-1" required autoComplete="off" maxLength={256} value={target.id}
                onChange={e => editTarget(i, { id: e.target.value })} />
            </label>
            <div className="flex flex-wrap items-center gap-4">
              <label className={checkClass}><Checkbox checked={target.reports} onChange={e => editTarget(i, { reports: e.target.checked })} />简报</label>
              <label className={checkClass}><Checkbox checked={target.alerts} onChange={e => editTarget(i, { alerts: e.target.checked })} />告警</label>
              <Button primary={false} className="ml-auto" disabled={!credentials || !initial.robot_code}
                loading={verify.isPending && verify.variables === i} onClick={() => setDialog(i)}>发送测试</Button>
            </div>
          </fieldset>)}
        </div>
        <div className="space-y-3">
          <label className={checkClass}><Checkbox checked={draft.ding_enabled} disabled={!initial.allow_external && !draft.ding_enabled}
            onChange={e => edit({ ding_enabled: e.target.checked, auto_send: e.target.checked && draft.auto_send })} />启用钉钉推送</label>
          <label className={checkClass}><Checkbox checked={draft.auto_send} disabled={!draft.ding_enabled}
            onChange={e => edit({ auto_send: e.target.checked })} />自动推送定时简报</label>
          <div className="space-y-2 rounded-lg bg-slate-50 p-3">
            <label className={checkClass}><Checkbox checked={!!draft.ding_people}
              onChange={e => edit({ ding_people: e.target.checked })} />钉钉简报附带成员操作</label>
            <p className={hint}>对之后生成的日报、周报和月报生效。消息可包含成员姓名、登录时间、检索词、项目名和文件名示例。请核对接收人和群成员范围。</p>
          </div>
          <p className={hint}>手动生成的简报需在预览中确认发送。开启钉钉推送和规则告警后，告警会自动发给勾选「告警」的接收人。</p>
        </div>
      </Panel>
    </fieldset>
    <footer className="ui-panel sticky bottom-0 z-10 flex flex-wrap items-center justify-between gap-3 p-3">
      <div className="min-w-0 flex-1 basis-44">
        {problem || save.error || verify.error ? <ErrorState>{problem || save.error?.message || verify.error?.message}</ErrorState>
          : <p role="status" className={changed ? 'text-amber-800' : 'text-slate-600'}>
            {changed ? '有未保存的修改' : verify.data?.message || (save.isSuccess ? '简报设置已保存' : draft.ding_people ? '新简报推送含成员操作' : '新简报推送仅含汇总')}
          </p>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button primary={false} disabled={busy} onClick={() => changed ? setDialog('discard') : onClose()}>返回简报</Button>
        <Button type="submit" disabled={!changed || !!problem || busy} loading={save.isPending}>保存设置</Button>
      </div>
    </footer>
    <Dialog open={dialog !== undefined} onClose={() => setDialog(undefined)} closeLabel="取消"
      title={testing ? '确认发送钉钉测试消息' : dialog === 'discard' ? '放弃未保存的修改？' : '确认保存简报设置'}
      action={<Button danger={dialog === 'discard'} onClick={() => {
        setDialog(undefined)
        if (typeof dialog === 'number') verify.mutate(dialog)
        else if (dialog === 'discard') onClose()
        else if (dialog === 'save') save.mutate()
      }}>{testing ? '确认发送测试' : dialog === 'discard' ? '放弃修改' : '确认保存'}</Button>}>
      {testing ? <p className="[overflow-wrap:anywhere]">将向「{targetName(testing)}」发送一条真实测试消息，接收 ID 为 {testing.id}。</p>
        : dialog === 'discard' ? <p>返回后本次编辑的内容将丢失。</p> : <div className="space-y-2">
          {clear && <p className="text-red-700">将清除已保存的钉钉应用密钥。</p>}
          {draft.ai_enabled && <p>生成简报时，AI 模型将收到脱敏后的统计数据。</p>}
          {draft.ding_people && <p className="rounded-lg bg-amber-50 p-3 text-amber-900">钉钉接收人可看到成员姓名和操作示例，包括检索词及上传资料名称。请确认接收范围，保存后重新生成简报并核对预览。</p>}
          {recipients.length > 0 && <>
            <p>保存后将按以下配置自动向钉钉发送消息。</p>
            <ul className="space-y-2 rounded-lg bg-amber-50 p-3 text-amber-900 [overflow-wrap:anywhere]">
              {recipients.map((t, i) => <li key={i}>
                {targetName(t)}（{t.id}） · {[
                  ...(t.reports && draft.auto_send ? activePlans.map(p => kinds[p]) : []),
                  ...(t.alerts && draft.alerts_enabled ? ['告警'] : []),
                ].join('、')}
              </li>)}
            </ul>
          </>}
        </div>}
    </Dialog>
  </form>
}
