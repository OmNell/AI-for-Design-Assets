import type { SearchHit, SearchMatchType } from '../../api/search'
import { Badge } from '../ui'

export type MatchFilter = 'all' | SearchMatchType
const types = ['direct', 'containing_set', 'related'] as const
const labels = {
  all: '全部', direct: '直接匹配', containing_set: '含匹配单品的套装', related: '相关设计',
}

export function MatchBadge({ hit }: { hit: SearchHit }) {
  const type = hit.match_type ?? 'direct'
  const tones = { direct: 'success', containing_set: 'info', related: 'neutral' } as const
  return <Badge tone={tones[type]}>{labels[type]}</Badge>
}

export function MatchFilters({ products, value, onChange }: {
  products: SearchHit[]; value: MatchFilter; onChange: (value: MatchFilter) => void
}) {
  const counts = { all: products.length, direct: 0, containing_set: 0, related: 0 }
  for (const product of products) counts[product.match_type ?? 'direct']++
  const available = types.filter(type => counts[type])
  const choices: MatchFilter[] = ['all', ...available]
  return <div className="space-y-2 border-t border-slate-100 pt-3">
    {!counts.direct && <p className="text-sm text-slate-600">本次没有直接匹配的商品，以下为关联结果。</p>}
    {available.length > 1 && <div role="group" aria-label="按匹配类型筛选商品" className="flex flex-wrap gap-2">
      {choices.map(type => <button key={type} type="button" aria-pressed={value === type}
        className={'rounded-lg px-3 py-2 text-sm font-medium focus-visible:outline-blue-600 ' +
          (value === type ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-700 hover:bg-slate-200')}
        onClick={() => onChange(type)}>
        {labels[type]} <span className="tabular-nums">{counts[type]}</span>
      </button>)}
    </div>}
  </div>
}
