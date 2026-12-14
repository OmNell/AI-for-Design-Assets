import type { SearchRequirement, SearchResult } from '../../api/search'
import { Button, EmptyState, Panel } from '../ui'

type Props = { result: SearchResult; remove: (key: string) => void }
const extraLabels: Record<string, string> = {
  appearance: '造型', kind: '商品类型', text: '描述', packaging: '包装', background: '背景', compatibility: '适配对象',
}

function requirementLabel(rule: SearchRequirement, result: SearchResult) {
  const member = /^member(\d+)$/.exec(rule.target)
  const field = result.field_labels[rule.field] ?? extraLabels[rule.field]
  return [member && `成员 ${member[1]}`, field, rule.span].filter(Boolean).join(' · ')
}

export function SearchConditions({ result, remove }: Props) {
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
      const ruleChip = (rule: SearchRequirement, label: string, strong = false) =>
        chip(`rule:${group.id}:${rule.id}`, `${label} · ${requirementLabel(rule, result)}`, strong, title && `${title} `)
      return <div key={group.id} className="flex flex-wrap items-center gap-2">
        {title && <span className="text-xs font-medium text-slate-600">{title}</span>}
        {group.must.map(rule => ruleChip(rule, rule.field === 'category' && rule.target === 'product' ? '找什么' : '必须有', true))}
        {group.prefer.map(rule => ruleChip(rule, '优先'))}
        {group.exclude.map(rule => ruleChip(rule, '不要'))}
      </div>
    })}
    <p className="text-xs text-slate-500">点击条件即可移除并重新搜索。{groups.some(group => group.prefer.length) && '优先项只影响排序。'}</p>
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
    {result.groups?.length ? '可以修改搜索词，或点击上方条件移除单项限制。'
      : legacyColor && <Button onClick={() => remove('color')}>不限颜色，重新查找{result.conditions.fields.category[0]}</Button>}
  </EmptyState></Panel>
}
