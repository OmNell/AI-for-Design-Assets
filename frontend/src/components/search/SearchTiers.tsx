import { searchTiers, type SearchResult, type SearchTier } from '../../api/search'
import { Button, ErrorState, Icon } from '../ui'

export function TierSummary({ result }: { result: SearchResult }) {
  const { tiers = {} } = result
  const threshold = result.total ? result.threshold : null
  return <div className="space-y-2">
    <ol aria-label="各匹配档位商品数量" className="grid grid-cols-2 gap-2 lg:grid-cols-4">
      {searchTiers.map((tier, index) => {
        const current = tier === threshold
        const expanded = threshold && tier >= threshold && tiers[tier]
        return <li key={tier} aria-current={current ? 'step' : undefined}
          className={'flex flex-wrap items-baseline justify-between gap-x-1 gap-y-0.5 rounded-lg border px-3 py-2 tabular-nums ' +
            (current ? 'border-blue-300 bg-blue-50 text-blue-800' : expanded ? 'border-blue-100 bg-blue-50 text-blue-700'
              : 'border-slate-100 bg-slate-50 text-slate-600')}>
          <span className="text-sm font-medium">{index ? tier + '–' + (searchTiers[index - 1] - 1) + '%' : '≥ ' + tier + '%'}</span>
          <span className="text-xs">{tiers[tier] ?? 0} 件</span>
        </li>
      })}
    </ol>
    {threshold && <p aria-live="polite" className="text-xs text-slate-600">
      当前匹配度 ≥ {threshold}% · 已加载 {result.products.length} / {result.total} 件，按匹配度从高到低排列
    </p>}
  </div>
}

export function TierActions({ result, page, paging, error }: {
  result: SearchResult; page: (tier: SearchTier) => void; paging: boolean; error: string
}) {
  const { threshold, tiers = {} } = result
  if (!threshold || !result.snapshot) return null
  const available = searchTiers.filter(tier => tiers[tier] > 0)
  const [highest] = available
  const current = available.indexOf(threshold)
  const next = available[current + 1]
  const previous = available[current - 1]
  return <div className="space-y-3">
    {error && <ErrorState>{error}</ErrorState>}
    <div className="flex flex-wrap items-center justify-center gap-2 py-2">
      {current > 1 && <Button primary={false} disabled={paging} onClick={() => page(highest)}>返回最高档 · {highest}%</Button>}
      {previous && <Button primary={false} disabled={paging} onClick={() => page(previous)}>
        <Icon name="down" className="rotate-180" />收起至{previous}%
      </Button>}
      {result.has_more ? <Button disabled={paging} onClick={() => page(threshold)}>
        加载更多 · 本档还剩{(result.total ?? 0) - result.products.length}件
      </Button> : next ? <Button disabled={paging} onClick={() => page(next)}>
        <Icon name="down" />展开至{next}% · 再看{tiers[next]}件
      </Button> : <span className="text-xs text-slate-500">已加载全部匹配商品</span>}
      {paging && <span role="status" className="flex items-center gap-1 text-xs text-slate-500"><Icon name="progress" className="animate-spin" />正在加载…</span>}
    </div>
  </div>
}
