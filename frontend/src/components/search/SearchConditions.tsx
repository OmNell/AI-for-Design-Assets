import { useState } from 'react'
import { searchTiers, searchValueMaxLength, type SearchEdit, type SearchRequirement, type SearchResult } from '../../api/search'
import { Button, Dialog, EmptyState, Icon, Input, Panel } from '../ui'

type Props = { result: SearchResult; remove: (key: string) => void; edit?: (change: SearchEdit) => void }
const extraLabels: Record<string, string> = {
  appearance: '造型', kind: '商品类型', text: '描述', packaging: '包装', background: '背景', compatibility: '适配对象',
}

function requirementLabel(rule: SearchRequirement, result: SearchResult) {
  const member = /^member(\d+)$/.exec(rule.target)
  const field = result.field_labels[rule.field] ?? extraLabels[rule.field]
  return [member && `成员 ${member[1]}`, field, rule.span].filter(Boolean).join(' · ')
}

export function SearchConditions({ result, remove, edit }: Props) {
  const [editing, setEditing] = useState<{ label: string; change: SearchEdit }>()
  const { conditions, field_labels: labels } = result
  const required = result.mode === 'semantic' ? conditions.required_fields : undefined
  const groups = result.mode === 'semantic' ? result.groups : undefined
  const chip = (key: string, label: string, strong = false, scope = '') =>
    <button key={key} type="button" aria-label={`移除 ${scope}${label}`} onClick={() => remove(key)}
      className={`max-w-full rounded-md border px-2 py-1 text-left text-xs hover:border-blue-400 ${strong
        ? 'border-blue-200 bg-blue-50 text-blue-800' : 'border-slate-200 bg-slate-50 text-slate-700'}`}>
      {label} <span aria-hidden="true">×</span>
    </button>

  // 分组查询只展示原句条件，不把用于扩大候选范围的同义词当成用户要求。
  if (groups?.length) return <div className="space-y-2" aria-label="本次查询条件">
    {groups.length > 1 && <p className="text-xs text-slate-600">满足任意一组即可，每组内的必选条件需要同时满足。</p>}
    {groups.map((group, index) => {
      const title = groups.length > 1 ? `第 ${index + 1} 组` : ''
      const ruleChip = (rule: SearchRequirement, label: string, strong = false) => {
        const key = `rule:${group.id}:${rule.id}`
        const name = `${label} · ${requirementLabel(rule, result)}`
        const scope = title && `${title} `
        if (!edit) return chip(key, name, strong, scope)
        return <span key={key} className={'inline-flex max-w-full items-stretch rounded-md border text-xs ' + (strong
          ? 'border-blue-200 bg-blue-50 text-blue-800' : 'border-slate-200 bg-slate-50 text-slate-700')}>
          <button type="button" className="flex min-w-0 items-center gap-1 px-2 py-1.5 text-left hover:underline"
            aria-label={'修改 ' + scope + name} onClick={() => setEditing({
              label: scope + name, change: { group_id: group.id, rule_id: rule.id, value: rule.span },
            })}>
            {name}<Icon name="pencil" className="!size-3" />
          </button>
          <button type="button" className="shrink-0 border-l border-inherit px-1.5 hover:text-red-700"
            aria-label={'移除 ' + scope + name} onClick={() => remove(key)}><Icon name="close" className="!size-3.5" /></button>
        </span>
      }
      return <div key={group.id} className="flex flex-wrap items-center gap-2">
        {title && <span className="text-xs font-medium text-slate-600">{title}</span>}
        {group.must.map(rule => ruleChip(rule, rule.field === 'category' && rule.target === 'product' ? '找什么' : '必须有', true))}
        {group.prefer.map(rule => ruleChip(rule, '优先'))}
        {group.exclude.map(rule => ruleChip(rule, '不要'))}
      </div>
    })}
    <p className="text-xs text-slate-500">{edit ? '点击条件可修改，点击 × 可移除。调整后会重新搜索。' : '点击条件即可移除并重新搜索。'}{groups.some(group => group.prefer.length) && '优先项只影响排序。'}</p>
    {editing && edit && <Dialog open title="修改搜索条件" onClose={() => setEditing(undefined)} action={
      <Button type="submit" form="search-condition-edit" disabled={!editing.change.value.trim() || editing.change.value.trim().length > searchValueMaxLength}>应用并重新搜索</Button>
    }>
      <form id="search-condition-edit" onSubmit={event => {
        event.preventDefault()
        const value = editing.change.value.trim()
        if (!value || value.length > searchValueMaxLength) return
        setEditing(undefined)
        edit({ ...editing.change, value })
      }}>
        <label className="block space-y-2 text-sm">
          <span>{editing.label}</span>
          <Input aria-label="修改条件内容" maxLength={searchValueMaxLength} required value={editing.change.value}
            onChange={event => setEditing({ ...editing, change: { ...editing.change, value: event.target.value } })} />
        </label>
        <p className="mt-2 text-xs text-slate-500">保留搜索原句、条件所属对象和其他筛选条件。</p>
      </form>
    </Dialog>}
  </div>

  return <div className="flex flex-wrap gap-2 empty:hidden" aria-label="本次查询条件">
    {Object.entries(conditions.fields).map(([key, words]) => {
      const label = `${labels[key]} · ${words.join('、')}`
      const isRequired = required?.includes(key) ?? false
      return chip(key, required ? `${isRequired ? '必选' : '排序参考'} · ${label}` : label, isRequired)
    })}
    {conditions.keywords.map(word => chip(`keyword:${word}`, word))}
    {conditions.exclude.map(word => chip(`exclude:${word}`, `排除 ${word}`))}
  </div>
}

function emptyTitle(result: SearchResult) {
  if (result.exact && !result.projects.length) return '未找到可访问的编号，请核对后重试。'
  if (result.mode === 'semantic') {
    if (result.intent === 'code') return result.projects.length ? '已找到项目，可打开项目查看商品。' : '未找到可访问的编号，请核对后重试。'
    if (result.scoring_version) {
      if (result.verification_counts?.unknown) return '商品资料不足，暂时无法确认符合要求的商品。'
      if (result.degraded) return '本次搜索能力受限，当前可用资料中暂无匹配商品。'
      return `当前条件下暂无匹配度达到 ${searchTiers.at(-1)}% 的商品。`
    }
    switch (result.verification_status) {
      case 'local': return '本次未能在本地确认符合全部要求的商品。'
      case 'partial': return result.degraded ? '核验尚未完成，已核验的商品中暂无匹配。' : '暂时未能确认有符合要求的商品。'
      case 'uncertain': return '现有资料不足以确认商品是否符合要求。'
      case 'no_candidates': return '当前范围内没有找到可供核验的商品。'
      case 'verified': return '已核验的商品中没有符合当前条件的结果。'
    }
    if (result.conditions.required_fields?.length) return '当前范围内没有找到符合必选条件的商品。'
  }
  return '没有找到匹配商品。'
}

export function NoMatchingProducts({ result, remove }: Props) {
  const required = result.mode === 'semantic' ? result.conditions.required_fields : undefined
  const legacyColor = !result.groups?.length && required?.includes('color') && required.includes('category')
  return <Panel><EmptyState title={emptyTitle(result)}>
    {result.intent === 'code' ? null : result.scoring_version ? '可以调整搜索词、优先匹配字段或必须满足的条件。'
      : result.groups?.length ? '可以修改搜索词，或点击上方条件移除单项限制。'
      : legacyColor && <Button onClick={() => remove('color')}>不限颜色，重新查找{result.conditions.fields.category[0]}</Button>}
  </EmptyState></Panel>
}
