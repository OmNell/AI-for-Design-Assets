import type { Company, CompanyMap, CompanyMapUpdate, Industry } from '../api/audit'

export interface DraftIndustry extends Industry { id: number }
export interface DraftCompany extends Company { id: number; industry_id: number | null; aliasText: string }
export interface Draft { base: CompanyMap; industries: DraftIndustry[]; companies: DraftCompany[] }
export interface Target { parent: number; field: string }
interface Branch { industry: DraftIndustry; index: number; children: { company: DraftCompany; index: number }[] }

// 已保存的 ID 都为正数。负数只在草稿里关联新节点，0 仅用于显示未分配的旧数据。
export function makeDraft(base: CompanyMap): Draft {
  const industries = base.industries.map(item => ({ ...item, id: item.id! }))
  const names = new Map(industries.map(item => [item.name, item.id]))
  const ids = new Set(names.values())
  const companies = base.companies.map(item => ({
    ...item, id: item.id!, aliasText: item.aliases.join('、'),
    industry_id: item.industry_id && ids.has(item.industry_id) ? item.industry_id : names.get(item.industry_name ?? '') ?? null,
  }))
  return { base, industries, companies }
}

export function branches(draft: Draft): Branch[] {
  const groups = new Map<number, Branch>()
  draft.industries.forEach((industry, index) => groups.set(industry.id, { industry, index, children: [] }))
  draft.companies.forEach((company, index) => {
    const id = company.industry_id ?? 0
    if (!groups.has(id)) groups.set(id, { industry: { id: 0, name: '待分配行业' }, index: -1, children: [] })
    groups.get(id)!.children.push({ company, index })
  })
  return [...groups.values()]
}

// 搜索时记录命中的节点，编辑名称或别名的过程中保留当前行与焦点。
export function findMatches(draft: Draft, text: string) {
  const term = text.trim().toLowerCase()
  const matches = (value: string) => value.toLowerCase().includes(term)
  return {
    text,
    industries: new Set(draft.industries.filter(row => matches(row.name)).map(row => row.id)),
    companies: new Set(draft.companies.filter(row => matches(row.name) || matches(row.aliasText)).map(row => row.id)),
  }
}

function aliases(item: DraftCompany) {
  const values = item.aliasText.split(/[、，,]/).map(value => value.trim()).filter(value => value && value !== item.name.trim())
  return [...new Set(values)]
}

export function validateDraft(draft: Draft): (Target & { message: string }) | undefined {
  const industries = new Set<string>()
  const companies = new Map<string, number>()
  const invalid = /[/\\_]/
  for (const row of draft.industries) {
    const name = row.name.trim()
    const target = { parent: row.id, field: 'industry-' + row.id }
    if (!name || [...name].length > 30) return { ...target, message: '请填写 1 至 30 个字的行业名称' }
    if (invalid.test(name)) return { ...target, message: '行业名称不能包含斜杠、反斜杠或下划线' }
    if (industries.has(name.toLowerCase())) return { ...target, message: '行业「' + name + '」已存在' }
    industries.add(name.toLowerCase())
  }
  for (const row of draft.companies) {
    const name = row.name.trim()
    const target = { parent: row.industry_id ?? 0, field: 'company-' + row.id }
    if (!row.industry_id) return { ...target, field: 'parent-' + row.id, message: '请为「' + name + '」选择所属行业' }
    if ([...name].length < 2 || [...name].length > 10) return { ...target, message: '企业标准名需要 2 至 10 个字' }
    if (invalid.test(name)) return { ...target, message: '企业标准名不能包含斜杠、反斜杠或下划线' }
    const otherNames = aliases(row)
    if (otherNames.length > 50) return { ...target, field: 'aliases-' + row.id, message: '每家企业最多填写 50 个别名' }
    for (const value of [name, ...otherNames]) {
      const key = value.toLowerCase()
      if (companies.has(key) && companies.get(key) !== row.id) {
        return { ...target, field: value === name ? target.field : 'aliases-' + row.id, message: '「' + value + '」已是其他企业的标准名或别名' }
      }
      companies.set(key, row.id)
    }
  }
}

export function deletedIds(original: { id?: number }[], rows: { id: number }[]) {
  const remaining = new Set(rows.map(row => row.id))
  return original.flatMap(row => row.id && !remaining.has(row.id) ? [row.id] : [])
}

export function toUpdate({ base, industries, companies }: Draft): CompanyMapUpdate {
  const names = new Map(industries.map(item => [item.id, item.name.trim()]))
  const named = (item: DraftIndustry | DraftCompany) => ({ ...(item.id > 0 ? { id: item.id } : {}), name: item.name.trim() })
  return {
    revision: base.revision,
    deleted_industry_ids: deletedIds(base.industries, industries),
    deleted_company_ids: deletedIds(base.companies, companies),
    industries: industries.map(named),
    companies: companies.map(item => ({ ...named(item), aliases: aliases(item), industry_name: names.get(item.industry_id!) })),
  }
}
