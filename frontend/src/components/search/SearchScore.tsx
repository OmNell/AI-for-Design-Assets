import { useState } from 'react'
import { focusLabels, type SearchHit, type SearchResult } from '../../api/search'
import { Badge, Dialog, Icon } from '../ui'

const intents: Record<string, string> = {
  scene: '使用场景', audience: '受众群体', festival: '节日场景', style: '设计风格', attribute: '商品属性',
  product: '指定商品', inspiration: '设计灵感', combination: '组合需求', set: '套装', multiple: '多种需求', craft: '材质工艺',
}
const fields: Record<string, string> = {
  ...focusLabels, kind: '商品类型', appearance: '造型', text: '描述', packaging: '包装', background: '背景', compatibility: '适配对象',
}
const fieldName = (result: SearchResult, key: string) => fields[key] ?? result.field_labels[key] ?? key
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })

function Weights({ result }: { result: SearchResult }) {
  const { base_weights: base = {}, weights = {} } = result
  const names = [...new Set([...Object.keys(weights), ...Object.keys(base)])].filter(key => weights[key] || base[key])
  return <div className="space-y-2 text-xs">
    {result.intent === 'multiple' && <p className="text-slate-500">此处为各组平均权重，每件商品按匹配组独立评分。</p>}
    <dl className="grid max-w-xl grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-1.5 tabular-nums">
    <dt className="text-slate-500">评分字段</dt>
    <dd className="text-right text-slate-500">自动权重</dd>
    <dd className="text-right text-slate-500">本次权重</dd>
    {names.map(key => <div key={key} className="contents">
      <dt>{fieldName(result, key)}</dt>
      <dd className="text-right text-slate-600">{number.format(base[key] ?? 0)}%</dd>
      <dd className={'text-right font-semibold ' + (weights[key] > (base[key] ?? 0) ? 'text-blue-700' : '')}>
        {number.format(weights[key] ?? 0)}%
      </dd>
    </div>)}
    </dl>
  </div>
}

export function SearchUnderstanding({ result }: { result: SearchResult }) {
  const intent = result.intent && intents[result.intent]
  return <div className="flex flex-wrap items-center gap-2">
    <h3 className="text-sm font-semibold">本次理解</h3>
    {intent && <Badge tone="info">{intent}</Badge>}
    {result.core && <span className="text-sm text-slate-700">{result.core}</span>}
    {!!Object.keys(result.weights ?? {}).length && <details className="text-xs text-slate-700 open:w-full">
      <summary className="ui-link w-fit cursor-pointer">查看评分权重</summary>
      <div className="mt-2 max-w-xl rounded-lg bg-slate-50 p-3"><Weights result={result} /></div>
    </details>}
  </div>
}

export function SearchScore({ hit, query, result }: { hit: SearchHit; query: string; result: SearchResult }) {
  const [open, setOpen] = useState(false)
  if (hit.score == null || result.mode !== 'semantic') return null
  return <>
    <button type="button" aria-label={hit.name + ' 匹配度 ' + hit.score + '%，查看评分详情'} aria-haspopup="dialog"
      className="inline-flex items-center gap-1 rounded-md bg-blue-50 px-2 py-1 text-xs font-medium text-blue-800 hover:bg-blue-100"
      onClick={() => setOpen(true)}>
      匹配度 <strong className="text-sm tabular-nums">{hit.score}%</strong><Icon name="right" className="!size-3" />
    </button>
    <Dialog open={open} title="评分详情" onClose={() => setOpen(false)}>
      <div className="space-y-4 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-blue-50 p-3">
          <div className="min-w-0 flex-1"><h3 className="font-semibold">{hit.name}</h3>
            <p className="mt-1 text-xs text-slate-600">{hit.product_code}</p></div>
          <p className="text-right text-xs text-blue-800">最终匹配度<strong className="block text-2xl">{hit.score}%</strong></p>
        </div>
        <div><h3 className="font-semibold">搜索需求</h3><p className="mt-1 whitespace-pre-wrap text-slate-700">{query}</p></div>
        <Weights result={result} />
        <div>
          <h3 className="font-semibold">各项得分与商品资料</h3>
          <ul className="divide-y divide-slate-100">
            {hit.details?.map((item, index) => <li key={index} className="space-y-1 py-2">
              <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
                <span className="font-medium">
                  {item.target.match(/^member[1-8]$/) && '成员 ' + item.target.slice(6) + ' · '}
                  {fieldName(result, item.field)} · {item.term}
                </span>
                <span className="text-xs tabular-nums text-slate-500">权重 {number.format(item.weight)}% · <strong className="text-slate-800">{number.format(item.score)} 分</strong></span>
              </div>
              <p className={'text-xs leading-5 ' + (item.score && item.evidence ? 'text-slate-600' : 'text-amber-800')}>
                {item.evidence || '商品资料未能确认此项要求。'}
              </p>
            </li>)}
          </ul>
        </div>
        {!!hit.caps?.length && <div className="rounded-lg bg-amber-50 p-3 text-amber-900">
          <h3 className="font-medium">评分上限原因</h3>
          {hit.caps.map(reason => <p className="mt-1 text-xs" key={reason}>{reason}</p>)}
        </div>}
        <div className="space-y-1 border-t border-slate-200 pt-3">
          <h3 className="font-semibold">计算结果 · {hit.score}%</h3>
          <p className="text-slate-700">{hit.reason}</p>
          <p className="text-xs leading-5 text-slate-500">{hit.match_type === 'containing_set'
            ? '此项按套装与命中单品的关联评分，上方权重对应原搜索需求。'
            : '必要条件全部确认时，按证据完整程度直接给分。其余商品按各项得分和权重汇总，并根据证据及商品关系应用上限。'}</p>
        </div>
      </div>
    </Dialog>
  </>
}
