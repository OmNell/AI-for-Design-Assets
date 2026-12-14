import { Fragment, useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { createSearchIntent, searchClick, searchModeLabels, type SearchEdit, type SearchFilters, type SearchFocus, type SearchInput, type SearchMode, type SearchResult } from '../api/search'
import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'
import { NoMatchingProducts, SearchConditions } from '../components/search/SearchConditions'
import { SearchFocusFields } from '../components/search/SearchFocusFields'
import { SearchScore, SearchUnderstanding } from '../components/search/SearchScore'
import { TierActions, TierSummary } from '../components/search/SearchTiers'
import { useSearchResults } from '../components/search/useSearchResults'
import { MatchBadge, MatchFilters } from '../components/search/MatchTypes'
import { getCatalogTree } from '../api/audit'
import { thumbUrl } from '../api/catalog'
import { ProductDetails } from '../components/catalog/AssetDetails'
import { RemixEntry, RemixProjectLink } from '../components/remix/RemixEntry'
import { permanentLinkPath, projectOpenPath } from '../lib/permanentLinks'
import { Badge, Button, ContextPane, EmptyState, ErrorState, FileThumbnail, Icon, Input, Panel, Select, Textarea, ViewSwitch } from '../components/ui'

const initialFilters: SearchFilters = { won: null, industry: '', company: '' }

const verificationLabels = {
  not_applicable: '', verified: '已核验商品资料', partial: '仅完成部分核验',
  local: '仅显示本地可确认的结果', uncertain: '部分要求无法确认', no_candidates: '',
}

function splitMatches(result: SearchResult) {
  const partial = (row: { partial?: boolean }) => result.mode === 'quick' && row.partial === true
  const matches = { products: result.products.filter(row => !partial(row)), projects: result.projects.filter(row => !partial(row)) }
  const rest = { products: result.products.filter(partial), projects: result.projects.filter(partial) }
  return rest.products.length || rest.projects.length ? [matches, rest] : [matches]
}

export function SearchPage() {
  const [params] = useSearchParams()
  const entry = params.get('q')?.trim().slice(0, 250) ?? ''
  const navigate = useNavigate()
  const location = useLocation()
  const [preferredMode, setMode] = useState<SearchMode>('quick')
  const [text, setText] = useState(entry)
  const [filters, setFilters] = useState(initialFilters)
  const [focus, setFocus] = useState<SearchFocus[]>([])
  const [view, setView] = useState<'list' | 'grid'>('grid')
  const available = useFeatureVisibility()
  const modes = (['quick', 'semantic'] as const).filter(value => available(`search.${value}`))
  const mode = modes.includes(preferredMode) ? preferredMode : modes[0] ?? 'quick'
  const quick = available('search.quick')
  const semantic = available('search.semantic')
  const browse = available('catalog.browse')
  const preview = available('catalog.preview')
  const links = available('catalog.permanent_links')
  const catalog = useQuery({ queryKey: ['catalog-tree'], queryFn: getCatalogTree, enabled: modes.length > 0 })
  const industries = catalog.data?.[0]?.industries ?? []
  const chosen = industries.find(row => String(row.id) === filters.industry)
  const companies = chosen?.companies ?? industries.flatMap(row => row.companies)

  const { input, result, error, pageError, busy, paging, selected, setSelected, matchFilter, setMatchFilter, reset, run, page } =
    useSearchResults(quick, semantic)
  const scored = result?.mode === 'semantic' && !result.exact && result.intent !== 'code' && Boolean(result.scoring_version)
  const sameQuery = mode === 'semantic' && input?.mode === 'semantic' && input.query === text.trim()
  const dirty = sameQuery && (focus.length !== (input.focus?.length ?? 0) ||
    focus.some((item, index) => {
      const saved = input.focus?.[index]
      return !saved || item.field !== saved.field || item.value.trim() !== saved.value || item.required !== saved.required
    }) || filters.won !== input.won || filters.industry !== input.industry || filters.company !== input.company)
  useEffect(() => { if (!semantic) setFocus([]) }, [semantic])
  useEffect(() => {
    if (!entry) return
    setText(entry); setFilters(initialFilters); setMode('quick'); setFocus([])
    if (!quick) return
    const searchIntent = location.state?.searchIntent
    if (typeof searchIntent !== 'string' || !/^[0-9a-f]{32}$/.test(searchIntent)) {
      // 从书签或复制链接进入时，为这条浏览器历史记录补齐编号。
      navigate({ pathname: location.pathname, search: location.search, hash: location.hash }, {
        replace: true, state: { ...location.state, searchIntent: createSearchIntent() },
      })
      return
    }
    void run({ ...initialFilters, query: entry, mode: 'quick', remove: [], intent_id: searchIntent })
  }, [entry, location.key, location.pathname, location.search, location.hash, location.state, navigate, quick, run])
  const switchMode = (next: SearchMode) => {
    if (mode === next) return
    reset(); setFocus([]); setMode(next)
  }
  const changeQuery = (value: string) => {
    if (input && input.query !== value.trim()) {
      reset()
      setFocus([])
    }
    setText(value)
  }
  // 同一次意图内重算保留原文、已改删的规则和其他筛选。空值由后端从原文提取。
  const submit = (changes?: Pick<SearchInput, 'remove' | 'edits'>) => {
    const data: SearchInput = { ...filters, query: text.trim(), mode, remove: [] }
    if (mode === 'semantic') {
      if (sameQuery) {
        data.intent_id = input.intent_id
        data.remove = changes?.remove ?? input.remove
        const edits = changes?.edits ?? input.edits
        if (edits?.length) data.edits = edits
      }
      if (focus.length) data.focus = focus.map(item => ({ ...item, value: item.value.trim() }))
    }
    void run(data)
  }
  const remove = (condition: string) => {
    if (!input) return
    const remove = [...input.remove, condition]
    if (!scored) return void run({ ...input, intent_id: createSearchIntent(), remove })
    const edits = input.edits?.filter(edit => `rule:${edit.group_id}:${edit.rule_id}` !== condition)
    submit({ remove, edits: edits ?? [] })
  }
  const edit = (change: SearchEdit) => {
    if (!input) return
    const retained = input.edits?.filter(row => row.group_id !== change.group_id || row.rule_id !== change.rule_id) ?? []
    submit({ remove: input.remove, edits: [...retained, change] })
  }
  const track = (kind: 'product' | 'project', id: number) => {
    if (result) void searchClick(result.search_id, kind, id).catch(() => undefined)
  }
  const sections = result && splitMatches(result)
  const grouped = result?.mode === 'semantic' && !result.exact &&
    result.products.some(row => row.match_type === 'containing_set' || row.match_type === 'related')
  const status = !scored && result?.mode === 'semantic' && result.verification_status
  const { unknown = 0, unreviewed = 0 } = result?.verification_counts ?? {}
  const retry = result?.mode === 'semantic' && result.degraded
  const useOriginalQuery = () => {
    if (!input || !semantic) return
    setFocus([]); setMode('semantic')
    void run({ ...filters, query: input.query, mode: 'semantic', remove: [] })
  }

  if (!modes.length) return <Panel><UnderConstruction /></Panel>

  return <div className="min-w-0 space-y-4">
    <header><h1 className="text-2xl font-semibold tracking-tight">智能检索</h1></header>
    <Panel>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <div role="group" aria-label="检索模式" className="inline-flex flex-wrap gap-1 rounded-lg bg-slate-100 p-1">
          {modes.map(value => <button key={value} type="button"
            aria-pressed={mode === value} onClick={() => switchMode(value)}
            className={'rounded-md px-3 py-2 text-sm font-medium focus-visible:outline-blue-600 ' +
              (mode === value ? 'bg-white text-blue-700 shadow-sm' : 'text-slate-600 hover:text-slate-900')}>
            {searchModeLabels[value]}
          </button>)}
        </div>
        {mode === 'semantic' && <p className="text-sm text-slate-600">描述想找的商品、场景和偏好，按匹配度从高到低查看结果。</p>}
      </div>
      <form className={'mt-3 space-y-3 ' + (mode === 'quick' ? 'max-w-4xl' : 'max-w-6xl')}
        onSubmit={event => { event.preventDefault(); submit() }}>
        {mode === 'quick' && <>
          <h2 className="text-lg font-semibold">{searchModeLabels[mode]}</h2>
          <p className="text-sm text-slate-600">按名称、编号或标签查找。用空格分隔多个关键词，部分命中会单独列出。</p>
        </>}
        <div className="flex flex-wrap items-end gap-3 sm:flex-nowrap">
          {mode === 'quick'
            ? <Input type="search" aria-label="搜索词" maxLength={250} required
                placeholder="输入商品名称、项目编号或关键词，例如：陶瓷茶具" value={text} onChange={event => setText(event.target.value)} />
            : <Textarea aria-label="搜索词" maxLength={250} rows={3} required
                placeholder="例如：寻找适合银行高净值客户、具有中式文化元素、适合商务赠礼的产品"
                value={text} onChange={event => changeQuery(event.target.value)} />}
          <Button type="submit" loading={busy} disabled={!text.trim()} className="shrink-0">
            {!busy && <Icon name="search" />}{busy ? '搜索中…' : mode === 'quick' ? '快速搜索' : dirty ? '应用调整' : '开始 AI 搜索'}
          </Button>
        </div>
        {mode === 'quick' ? <p className="text-xs text-slate-500">本地匹配，不调用 AI。</p>
          : <SearchFocusFields focus={focus} terms={result?.terms} change={setFocus} disabled={busy} />}
        {dirty && <p role="status" className="text-xs text-blue-700">筛选或重点已调整，点击“应用调整”重新计算匹配度。</p>}
      </form>
      {sameQuery && (!!input.edits?.length || !!input.remove.length) &&
        <Button primary={false} className="mt-3" disabled={busy} onClick={() => submit({ remove: [], edits: [] })}>恢复原句条件</Button>}
      {scored && result && <div className="mt-4 space-y-2 border-t border-slate-100 pt-3">
        <SearchUnderstanding result={result} />
        <SearchConditions result={result} remove={remove} edit={edit} />
      </div>}
    </Panel>
    <div className="browse-layout" data-context={Boolean(selected)}>
      <Panel className="min-w-0 space-y-4 !p-4">
        <h2 className="font-semibold">筛选条件</h2>
        <label className="block space-y-1"><span className="text-xs text-slate-500">中标状态</span>
          <Select aria-label="中标状态" value={filters.won === null ? '' : String(filters.won)}
            onChange={event => setFilters({ ...filters, won: event.target.value === '' ? null : event.target.value === 'true' })}>
            <option value="">全部中标状态</option><option value="true">已中标</option><option value="false">未中标</option>
          </Select></label>
        <label className="block space-y-1"><span className="text-xs text-slate-500">行业</span>
          <Select aria-label="行业" value={filters.industry} onChange={event => setFilters({ ...filters, industry: event.target.value, company: '' })}>
            <option value="">全部行业</option>{industries.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </Select></label>
        <label className="block space-y-1"><span className="text-xs text-slate-500">企业</span>
          <Select aria-label="企业" value={filters.company} onChange={event => setFilters({ ...filters, company: event.target.value })}>
            <option value="">全部企业</option>{companies.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
          </Select></label>
        {catalog.isError && <p role="status" className="text-xs text-amber-800">分类暂不可用，仍可按搜索词检索。</p>}
      </Panel>
      <div className="min-w-0 space-y-4">
        {error && <ErrorState retry={input ? () => dirty ? submit() : void run(input) : undefined}>{error}</ErrorState>}
        {!result && !error && <Panel><EmptyState title={busy ? '正在查找资产…' : '输入搜索词开始查找'} /></Panel>}
        {result && sections && input && <>
          <Panel className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2 text-sm font-semibold" aria-live="polite">
                <Badge tone="info">{searchModeLabels[result.mode]}</Badge>
                <span>{sections.length > 1 && '全部关键词命中 · '}商品 {scored ? result.total : sections[0].products.length} 项 · 项目 {sections[0].projects.length} 项</span>
                {status && verificationLabels[status] &&
                  <Badge tone={status === 'verified' ? 'success' : result.degraded ? 'warning' : 'neutral'}>
                    {status === 'partial' && !result.degraded ? '部分商品未能确认' : verificationLabels[status]}
                  </Badge>}
              </div>
              <div className="flex flex-wrap items-center gap-3">
                {result.mode === 'quick' && !result.exact && semantic && text.trim() === input.query &&
                  <Button primary={false} onClick={useOriginalQuery}>用原句进行 AI 搜索</Button>}
                {retry && <Button primary={false} onClick={() => scored ? submit() : void run({ ...input, intent_id: createSearchIntent() })}>重试 AI 搜索</Button>}
                <ViewSwitch view={view} onChange={setView} />
              </div>
            </div>
            {scored ? <TierSummary result={result} /> : <SearchConditions result={result} remove={remove} />}
            {(result.degraded || result.warnings.length > 0) && <ul role="status" className={result.mode === 'semantic' && !result.degraded
              ? 'space-y-1 text-sm text-slate-600' : 'space-y-1 rounded-lg bg-amber-50 p-3 text-sm text-amber-900'}>
              {result.degraded && result.mode === 'semantic' && <li className="font-medium">AI 搜索部分能力不可用</li>}
              {result.warnings.map(message => <li key={message}>{message}</li>)}</ul>}
            <div className="space-y-1 text-xs text-slate-500 empty:hidden">
              {!scored && result.mode === 'semantic' && (unknown > 0 || unreviewed > 0) && <p>
                {[unknown > 0 && `${unknown} 件商品资料不足`, unreviewed > 0 && `${unreviewed} 件商品${result.degraded ? '未核验' : '未能确认'}`]
                  .filter(Boolean).join('，')}，未计入匹配结果。
              </p>}
              {result.index_generation !== null && <p>正式索引第 {result.index_generation} 代</p>}
              {result.permission_filtered && <p>部分匹配资产因 NAS 权限或可用性未显示。</p>}
            </div>
            {grouped && <MatchFilters products={result.products} value={matchFilter} onChange={next => {
              setMatchFilter(next)
              if (selected && next !== 'all' && next !== (selected.match_type ?? 'direct')) setSelected(undefined)
            }} />}
          </Panel>
          {sections.map(({ products, projects }, index) => <Fragment key={index}>
            {index === 1 && <h2 className="border-t border-slate-200 pt-4 text-sm font-semibold text-slate-700">
              仅命中部分关键词 · 商品 {products.length} 项 · 项目 {projects.length} 项
            </h2>}
            {!!projects.length && <Panel><h2 className="font-semibold">{index ? '部分匹配项目' : '匹配项目'}</h2>
              <ul className="mt-2 divide-y divide-slate-100">{projects.map(row => {
                const path = links ? permanentLinkPath(row.link_url) : undefined
                return <li key={row.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                <div className="min-w-0">{browse ? <Link to={projectOpenPath(row, links)} onClick={() => track('project', row.id)} className="ui-link break-words">{row.project_code} · {row.project_name}</Link> : <span>{row.project_code} · {row.project_name}</span>}
                  <p className="mt-1 break-words text-xs text-slate-500">{row.company_name} · {row.industry_name} · {row.won ? '已中标' : '未中标'}</p>
                  {row.reason && <p className="mt-1 text-xs text-slate-600">{row.reason}</p>}</div>
                <div className="flex flex-wrap items-center gap-2">
                  {row.products > 0 && <RemixProjectLink project={row.id} />}
                  {!browse && path && <Link className="ui-link text-xs" to={path} onClick={() => track('project', row.id)}>永久链接</Link>}
                </div></li>
              })}</ul>
            </Panel>}
            {!!products.length &&
              <section aria-label={index ? '部分匹配商品' : '匹配商品'} className={view === 'grid' ? 'grid grid-cols-[repeat(auto-fill,minmax(min(100%,13rem),1fr))] gap-3' : 'ui-panel divide-y divide-slate-100'}>
                {products.map(row => {
                  if (grouped && matchFilter !== 'all' && matchFilter !== (row.match_type ?? 'direct')) return null
                  const path = links ? permanentLinkPath(row.url) : undefined
                  const evidence = <p className="mt-2 break-words text-sm">
                    {(scored || (status && status !== 'not_applicable')) && <span className="font-medium text-blue-800">入选依据 · </span>}
                    {row.reason}
                  </p>
                  return <article key={row.id} className={`min-w-0 p-3 ${view === 'grid' ? 'ui-panel' : 'flex gap-3'} ${selected?.id === row.id ? '!border-blue-300 !bg-blue-50' : ''}`}>
                  <button type="button" className={`shrink-0 text-left ${view === 'list' ? 'w-16' : 'mb-2 w-full'}`} aria-label={`查看 ${row.name} 的匹配详情`}
                    onClick={() => { setSelected(row); track('product', row.id) }} onDoubleClick={browse ? () => navigate(`/products/${row.id}`) : undefined}>
                    <FileThumbnail src={preview ? thumbUrl(row.id) : undefined} name={row.name} />
                  </button>
                  <div className="min-w-0">
                    <button type="button" className="block break-words text-left font-semibold hover:text-blue-700" onClick={() => { setSelected(row); track('product', row.id) }}
                      onDoubleClick={browse ? () => navigate(`/products/${row.id}`) : undefined}>{row.name}</button>
                    {(grouped || scored) && <div className="mt-1 flex flex-wrap items-center gap-1.5">
                      {grouped && <MatchBadge hit={row} />}
                      {scored && <SearchScore query={input.query} result={result} hit={row} />}
                    </div>}
                    {(grouped || scored) && evidence}
                    <p className="mt-1 text-xs text-slate-500">{row.product_code} · {row.kind === 'set' ? '套装' : '单品'}</p>
                    {row.file_id > 0 && <div className="mt-2 empty:hidden"><RemixEntry key={row.file_id} product={row.id} file={row.file_id} /></div>}
                    {browse ? <Link to={projectOpenPath({ id: row.project_id, link_url: row.project_url }, links)} onClick={() => track('project', row.project_id)} className="ui-link mt-2 block break-words text-xs">{row.project_code} · {row.project_name}</Link> : <span className="mt-2 block text-xs">{row.project_code} · {row.project_name}</span>}
                    <p className="mt-1 text-xs text-slate-500">{row.company_name} · {row.won ? '已中标' : '未中标'}</p>
                    <ul className="tag-list mt-2 flex flex-wrap gap-1">{Object.entries(row.tags).slice(0, 5).map(([key, value]) => <li key={key}><Badge>{result.field_labels[key]} · {value}</Badge></li>)}</ul>
                    {!!row.related.length && <p className="mt-2 break-words text-xs text-slate-500">{row.kind === 'set' ? '包含' : '所属套装'} · {row.related.join('、')}</p>}
                    {!grouped && !scored && evidence}
                    {!scored && !!row.matches.length && <p className="mt-1 text-xs text-slate-500">命中 · {row.matches.map(key => result.field_labels[key]).join('、')}</p>}
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      {browse && <Link to={`/products/${row.id}`} onClick={() => track('product', row.id)} className="ui-link text-xs">打开商品</Link>}
                      {path && <Link className="ui-link text-xs" to={path} onClick={() => track('product', row.id)}>商品永久链接</Link>}
                    </div>
                  </div>
                </article>})}
              </section>}
          </Fragment>)}
          {scored && <TierActions result={result} page={page} paging={paging} error={pageError} />}
          {!result.products.length && <NoMatchingProducts result={result} remove={remove} />}
        </>}
      </div>
      {selected && <ContextPane title="匹配详情" onClose={() => setSelected(undefined)}>
        <div className="mb-4 rounded-lg bg-blue-50 p-3 text-blue-900">
          <h3 className="flex flex-wrap items-center gap-2 font-semibold">匹配理由{grouped && <MatchBadge hit={selected} />}</h3>
          <p className="mt-1 break-words text-xs">{selected.reason}</p>
        </div>
        {browse ? <ProductDetails id={selected.id} /> : <UnderConstruction>正式资产详情</UnderConstruction>}
      </ContextPane>}
    </div>
  </div>
}
