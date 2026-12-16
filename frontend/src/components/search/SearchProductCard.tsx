import { useId, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { thumbUrl } from '../../api/catalog'
import type { SearchHit, SearchResult } from '../../api/search'
import { permanentLinkPath, projectOpenPath } from '../../lib/permanentLinks'
import { categoryLabel } from '../../lib/projectCategory'
import { useFeatureVisibility } from '../FeatureVisibility'
import { RemixEntry } from '../remix/RemixEntry'
import { Badge, FileThumbnail, Icon } from '../ui'
import { MatchBadge } from './MatchTypes'
import { SearchScore } from './SearchScore'

interface Props {
  row: SearchHit
  query: string
  result: SearchResult
  view: 'grid' | 'list'
  grouped: boolean
  scored: boolean
  selected: boolean
  onSelect: (row: SearchHit) => void
  track: (kind: 'product' | 'project', id: number) => void
}

export function SearchProductCard({ row, query, result, view, grouped, scored, selected, onSelect, track }: Props) {
  const [expanded, setExpanded] = useState(false)
  const detailsId = useId()
  const navigate = useNavigate()
  const available = useFeatureVisibility()
  const browse = available('catalog.browse')
  const links = available('catalog.permanent_links')
  const path = links ? permanentLinkPath(row.url) : undefined
  const project = row.project_code + ' · ' + row.project_name
  const status = result.mode === 'semantic' && result.verification_status
  const text = expanded ? 'break-words' : 'truncate'
  const show = () => { onSelect(row); track('product', row.id) }
  const open = browse ? () => navigate(`/products/${row.id}`) : undefined

  return <article className={`min-w-0 p-3 ${view === 'grid' ? 'ui-panel space-y-2' : 'search-list-item'} ${selected ? '!border-blue-300 !bg-blue-50' : ''}`}>
    <button type="button" className="block w-full text-left" aria-label={`查看 ${row.name} 的匹配详情`}
      onClick={show} onDoubleClick={open}>
      <FileThumbnail src={available('catalog.preview') ? thumbUrl(row.id) : undefined} name={row.name} />
    </button>
    <div className="search-product-summary min-w-0 space-y-1">
      <button type="button" className={`block w-full text-left font-semibold hover:text-blue-700 ${text}`}
        title={row.name} onClick={show} onDoubleClick={open}>{row.name}</button>
      {(grouped || scored) && <div className="search-badges flex flex-wrap items-center gap-1.5">
        <MatchBadge hit={row} />
        {scored && <SearchScore query={query} result={result} hit={row} />}
      </div>}
      {row.reason && <p className={`text-[13px] text-slate-700 ${text}`} title={row.reason}>
        {(scored || (status && status !== 'not_applicable')) && <span className="font-medium text-blue-800">入选依据 · </span>}
        {row.reason}
      </p>}
    </div>
    <div className="min-w-0 space-y-1 text-xs text-slate-500">
      <p className={text} title={row.product_code}>{row.product_code} · {row.kind === 'set' ? '套装' : '单品'}</p>
      {browse ? <Link to={projectOpenPath({ id: row.project_id, link_url: row.project_url }, links)} title={project}
        onClick={() => track('project', row.project_id)} className={`ui-link block ${text}`}>{project}</Link>
        : <p className={text} title={project}>{project}</p>}
      <p className="flex gap-1"><span className={text} title={row.company_name}>{row.company_name}</span>
        <span className="shrink-0"> · {categoryLabel(row.won)}</span></p>
    </div>
    <footer className="flex flex-wrap items-center justify-between gap-x-2 text-xs">
      {browse && <Link to={`/products/${row.id}`} onClick={() => track('product', row.id)} className="ui-link py-1.5">打开商品</Link>}
      <button type="button" className="inline-flex items-center gap-1 rounded-md px-1 py-1.5 font-medium text-slate-600 hover:bg-slate-100 hover:text-blue-700"
        aria-expanded={expanded} aria-controls={detailsId} onClick={() => setExpanded(value => !value)}>
        {expanded ? '收起详情' : '展开详情'}<Icon name="down" className={`!size-3.5 transition-transform ${expanded ? 'rotate-180' : ''}`} />
      </button>
    </footer>
    <div id={detailsId} hidden={!expanded} className="col-span-full min-w-0 space-y-2 border-t border-slate-100 pt-2 text-xs text-slate-600 empty:hidden">
      {!scored && !!row.matches.length && <p>命中 · {row.matches.map(key => result.field_labels[key] ?? key).join('、')}</p>}
      {!!row.related.length && <p>{row.kind === 'set' ? '包含' : '所属套装'} · {row.related.join('、')}</p>}
      {!!Object.keys(row.tags).length && <ul className="tag-list flex flex-wrap gap-1">
        {Object.entries(row.tags).map(([key, value]) => <li key={key}><Badge>{result.field_labels[key] ?? key} · {value}</Badge></li>)}
      </ul>}
      {path && <Link className="ui-link block w-fit" to={path} onClick={() => track('product', row.id)}>商品永久链接</Link>}
      {expanded && row.file_id > 0 && <RemixEntry key={row.file_id} product={row.id} file={row.file_id} />}
    </div>
  </article>
}
