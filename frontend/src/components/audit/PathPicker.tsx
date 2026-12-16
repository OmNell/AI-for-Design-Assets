import { type ProjectCategory } from '../../lib/projectCategory'
import { Button } from '../ui'
import { CompanySelect } from '../CompanySelect'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getCatalogTree } from '../../api/audit'

/** 终审修改存放位置：项目分类、行业、企业都只能从对照表生成的目录树里选。 */
export function PathPicker({ won, busy, rawName, onSave, onCancel }: { won: ProjectCategory; rawName?: string; busy: boolean; onSave: (won: ProjectCategory, companyId: number) => void; onCancel: () => void }) {
  const tree = useQuery({ queryKey: ['catalog-tree'], queryFn: getCatalogTree, retry: false })
  const [chosenWon, setChosenWon] = useState(won)
  const [industry, setIndustry] = useState<number | ''>('')
  const [company, setCompany] = useState<number | null>(null)
  if (tree.isPending) return <p className="mt-2 text-xs text-slate-500">正在加载目录树…</p>
  if (tree.isError) return <p role="alert" className="mt-2 text-xs text-red-800">{tree.error.message}</p>
  const root = tree.data.find(item => item.won === chosenWon)
  const industries = root?.industries ?? []
  const currentIndustry = industries.find(item => item.id === industry)
  const visibleIndustries = currentIndustry ? [currentIndustry] : industries
  const choiceExists = visibleIndustries.some(item => item.companies.some(row => row.id === company))
  return <div data-testid="path-picker" className="mt-2 space-y-2 rounded-xl bg-slate-50 p-3 text-sm">
    <div className="flex flex-wrap gap-x-4 gap-y-2">{tree.data.map(item => <label key={item.folder} className="flex items-center gap-1.5"><input type="radio" name="path-won" checked={chosenWon === item.won} onChange={() => { setChosenWon(item.won); setIndustry(''); setCompany(null) }} />{item.folder}</label>)}</div>
    <select aria-label="行业" className="field !rounded-xl !px-3 !py-2 text-sm" value={currentIndustry?.id ?? ''} onChange={event => { setIndustry(event.target.value ? Number(event.target.value) : ''); setCompany(null) }}>
      <option value="">全部行业</option>{industries.map(item => <option key={item.id} value={item.id}>{item.folder}</option>)}</select>
    <CompanySelect industries={visibleIndustries} rawName={rawName} companyId={company} onChange={setCompany} disabled={busy}
      refreshing={tree.isFetching} onRefresh={() => void tree.refetch()} />
    <div className="flex gap-2"><Button disabled={busy || !choiceExists} onClick={() => { if (company !== null && choiceExists) onSave(chosenWon, company) }}>保存位置</Button>
      <Button primary={false} onClick={onCancel}>取消</Button></div>
  </div>
}
