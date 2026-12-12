import { useState } from 'react'
import type { TreeRoot } from '../api/audit'
import { Button } from './ui'

export function CompanySelect({ industries, companyId, onChange, rawName = '', emptyLabel = '选择归属企业', disabled = false, refreshing, onRefresh }: {
  industries: TreeRoot['industries']; companyId: number | null; onChange: (id: number | null) => void
  rawName?: string; emptyLabel?: string; disabled?: boolean; refreshing: boolean; onRefresh: () => void
}) {
  const [search, setSearch] = useState('')
  const term = search.trim().toLowerCase()
  const raw = rawName.trim().toLowerCase()
  const selectedIndustry = industries.find(industry => industry.companies.some(company => company.id === companyId))
  const selected = selectedIndustry?.companies.find(company => company.id === companyId)
  const groups = industries.map(industry => ({
    ...industry,
    companies: industry.companies.filter(company =>
      [industry.name, company.name, ...(company.aliases ?? [])].some(name => name.toLowerCase().includes(term))),
  })).filter(group => group.companies.length)
  const suggestions = raw && !companyId && !term ? industries.flatMap(industry => industry.companies
    .filter(company => [company.name, ...(company.aliases ?? [])].some(value => {
      const name = value.trim().toLowerCase()
      return name && (raw.includes(name) || name.includes(raw))
    })).map(company => ({ ...company, industry: industry.name }))) : []
  return <div className="space-y-2">
    {suggestions.length > 0 && <div className="flex flex-wrap items-center gap-2">
      <span className="text-xs font-medium text-slate-600">可能归属</span>
      {suggestions.map(company => <Button key={company.id} primary={false} disabled={disabled}
        onClick={() => onChange(company.id)}>{company.industry} / {company.name}</Button>)}
    </div>}
    <input type="search" aria-label="搜索归属企业" placeholder="搜索企业、别名或行业" className="field !py-2 text-sm"
      value={search} disabled={disabled} onChange={event => setSearch(event.target.value)} />
    <select aria-label="归属企业" className="field !py-2 text-sm" value={companyId ?? ''} disabled={disabled}
      onChange={event => onChange(event.target.value ? Number(event.target.value) : null)}>
      <option value="">{emptyLabel}</option>
      {selected && !groups.some(group => group.companies.some(company => company.id === companyId)) &&
        <option value={selected.id}>{selectedIndustry?.name} / {selected.name}</option>}
      {groups.map(industry => <optgroup key={industry.id} label={industry.name}>{industry.companies.map(company =>
        <option key={company.id} value={company.id}>{industry.name} / {company.name}</option>)}</optgroup>)}
    </select>
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-600">
      {!industries.some(item => item.companies.length) && <span>暂无可选企业，可在对照表中补录。</span>}
      <a className="ui-link" href="/company-map" target="_blank" rel="noopener noreferrer">打开企业对照表</a>
      <button type="button" className="ui-link" disabled={disabled || refreshing} onClick={onRefresh}>{refreshing ? '正在刷新…' : '刷新目录'}</button>
    </div>
    {term && !groups.length &&
      <p className="text-xs text-slate-600">没有找到相关企业，可更换关键词。</p>}
  </div>
}
