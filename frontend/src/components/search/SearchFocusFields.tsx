import { useEffect, useState } from 'react'
import {
  focusLabels, searchSuggestions, searchValueMaxLength, type FocusField, type SearchFocus,
} from '../../api/search'
import { Badge, Button, Icon, IconButton, Input, Select } from '../ui'

const common: FocusField[] = ['category', 'usage_scene', 'audience', 'color', 'style', 'festival']
const extra: FocusField[] = ['display_name', 'material', 'size', 'craft', 'material_name', 'structure', 'free_text']

// 仅在用户打开建议时检索。切换字段或关键字后丢弃旧列表，不跨会话缓存商品资料。
function Suggestions({ field, query, choose }: { field: FocusField; query: string; choose: (value: string) => void }) {
  const [values, setValues] = useState<string[]>()
  const [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const response = await searchSuggestions(field, query, controller.signal)
        if (!controller.signal.aborted) setValues(response.values)
      } catch {
        if (!controller.signal.aborted) setError(true)
      }
    }, query ? 220 : 0)
    return () => { clearTimeout(timer); controller.abort() }
  }, [field, query])

  return <div className="flex max-h-36 flex-wrap gap-2 overflow-y-auto pt-2 text-xs text-slate-500" aria-live="polite">
    {error ? '暂时无法获取建议，可直接输入。' : !values ? '正在加载建议…' : !values.length ? '暂无可选内容，可直接输入。' :
      values.map(value => <button key={value} type="button" className="max-w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-left text-slate-700 hover:border-blue-300 hover:text-blue-700"
        onClick={() => choose(value)}>{value}</button>)}
  </div>
}

function FieldRow({ item, term, change, remove }: {
  item: SearchFocus; term?: string; change: (next: SearchFocus) => void; remove: () => void
}) {
  const { field, value, required } = item
  const label = focusLabels[field]
  const [typing, setTyping] = useState(false)
  const [suggest, setSuggest] = useState(false)
  const auto = !typing && !value && term
  const query = typing ? value.trim() : ''
  return <li className="min-w-0 py-2">
    <div className="flex flex-wrap items-center gap-2">
      <span className="flex w-20 shrink-0 flex-wrap items-center gap-1 text-sm font-medium">
        {label}{auto && <span className="text-xs font-normal text-slate-500">原句提取</span>}
      </span>
      <div className="flex min-w-0 flex-[1_1_15rem] items-center gap-2">
        <Input aria-label={label + '内容'} maxLength={searchValueMaxLength} autoComplete="off" value={auto || value}
          placeholder="输入内容，留空从原句提取" onChange={event => {
            setTyping(true)
            change({ ...item, value: event.target.value })
          }} onKeyDown={event => { if (event.key === 'Escape') setSuggest(false) }} />
        <Button primary={false} aria-label={'选择已有' + label} aria-expanded={suggest} aria-pressed={suggest}
          onClick={() => setSuggest(!suggest)}>
          {field === 'display_name' || field === 'free_text' ? '选内容' : '选标签'}<Icon name="down" className={suggest ? 'rotate-180' : ''} />
        </Button>
      </div>
      <Select aria-label={label + '条件强度'} className="w-auto" value={required ? 'must' : 'prefer'}
        onChange={event => change({ ...item, required: event.target.value === 'must' })}>
        <option value="prefer">优先匹配</option><option value="must">必须满足</option>
      </Select>
      <IconButton label={'取消重点 ' + label} onClick={remove}><Icon name="close" /></IconButton>
    </div>
    {suggest && <Suggestions key={query} field={field} query={query} choose={selected => {
      setSuggest(false); setTyping(false); change({ ...item, value: selected })
    }} />}
  </li>
}

export function SearchFocusFields({ focus, terms, change, disabled }: {
  focus: SearchFocus[]; terms?: Record<string, string>; change: (next: SearchFocus[]) => void; disabled: boolean
}) {
  const [more, setMore] = useState(false)
  const toggle = (field: FocusField) => change(focus.some(item => item.field === field)
    ? focus.filter(item => item.field !== field) : [...focus, { field, value: '', required: false }])
  const fieldButton = (field: FocusField) => <Button key={field} primary={false} aria-pressed={focus.some(item => item.field === field)}
    className="!px-2.5" onClick={() => toggle(field)}>{focusLabels[field]}</Button>
  return <fieldset disabled={disabled} className="space-y-2">
    <legend className="mb-1 flex flex-wrap items-center gap-2 text-sm font-semibold">
      优先匹配
      <Badge tone={focus.length ? 'info' : 'neutral'}>{focus.length ? '人工指定重点 · ' + focus.length : 'AI 自动判断'}</Badge>
      <span className="text-xs font-normal text-slate-500">可多选</span>
    </legend>
    <div className="flex flex-wrap gap-2">
      <Button primary={false} aria-pressed={!focus.length} onClick={() => change([])}>自动判断</Button>
      {common.map(fieldButton)}
      <Button primary={false} aria-expanded={more} onClick={() => setMore(!more)}>
        更多字段<Icon name="down" className={more ? 'rotate-180' : ''} />
      </Button>
    </div>
    {more && <div className="flex flex-wrap gap-2">{extra.map(fieldButton)}</div>}
    {!!focus.length && <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 pb-3">
      <ul className="divide-y divide-slate-200">
        {focus.map(item => <FieldRow key={item.field + (disabled ? '-busy' : '')} item={item} term={terms?.[item.field]}
          change={next => change(focus.map(row => row === item ? next : row))} remove={() => toggle(item.field)} />)}
      </ul>
      <p className="text-xs leading-5 text-slate-500">优先匹配会提高排序权重。选择“必须满足”后，只保留有明确资料支持的商品。</p>
    </div>}
  </fieldset>
}
