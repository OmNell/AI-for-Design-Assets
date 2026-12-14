import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { buildFieldIndex, changeFieldIndex, getFieldIndexes, type FieldIndexAction, type FieldStatus } from '../api/fieldIndexes'
import { Button } from './ui'

const names = { formal: '使用中', candidate: '候选', rollback: '可回滚' }
const confirmText: Partial<Record<FieldIndexAction, string>> = {
  switch: '启用这代字段索引？启用后，新增和修改的有效字段将自动调用向量模型。',
  disable: '停用字段向量？综合向量和本地字段匹配将继续工作。',
  rollback: '重新启用这代字段索引？新增和修改的字段将自动更新向量。',
  cancel: '取消这次构建？已生成的字段向量将保留供后续复用。',
}

export function FieldIndexPanel({ generation, rebuild, canSwitch }: {
  generation: number; rebuild: boolean; canSwitch: boolean
}) {
  const cache = useQueryClient()
  const key = ['field-indexes', generation]
  const { data, error, refetch, isFetching } = useQuery({
    queryKey: key, queryFn: getFieldIndexes,
    refetchInterval: query => query.state.data?.indexes.some(row => row.running && !row.paused) ? 5000 : false,
  })
  const [rate, setRate] = useState(4)
  const [price, setPrice] = useState('')
  const cost = (tokens: number) => Number(price) > 0 ? ` · 约 ¥${(tokens * Number(price) / 1000000).toFixed(4)}` : ''
  const action = useMutation({
    mutationFn: (run: () => Promise<FieldStatus>) => run(),
    onSuccess: value => cache.setQueryData(key, value),
  })
  const act = (id: number, type: FieldIndexAction) => {
    const message = confirmText[type]
    if (message && !window.confirm(message)) return
    action.mutate(() => changeFieldIndex(id, type))
  }
  const busy = action.isPending
  const hasFormal = data?.indexes.some(row => row.status === 'formal')
  return <section className="mt-6 border-t border-slate-200 pt-5 text-sm" aria-label="独立字段向量">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-base font-semibold">独立字段向量</h3>
      <button className="font-medium text-blue-700 disabled:text-slate-400" disabled={busy || isFetching}
        onClick={() => void refetch()}>{isFetching ? '正在核验…' : '刷新覆盖情况'}</button>
    </div>
    {data && <>
      <p className="mt-2 leading-6 text-slate-600">{hasFormal ? '搜索会同时使用综合向量和有效字段向量。' : '当前使用综合向量和本地字段匹配。'}
        切换综合模型后，需为新模型单独建立字段索引。</p>
      <div className="mt-3 space-y-2 rounded-xl bg-slate-50 p-4">
        <strong>{data.products} 件商品 · {data.fields} 个有效字段</strong>
        <p>去重复用后预计新增 {data.estimated_calls} 次调用，约 {data.estimated_input_tokens} 输入 Token{cost(data.estimated_input_tokens)}</p>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs text-slate-600">每百万输入 Token 单价（元）<input type="number" min="0" step="any"
            value={price} onChange={e => setPrice(e.target.value)} placeholder="选填，用于估算"
            className="field mt-1 block !py-2" /></label>
          {rebuild && !data.indexes.some(row => row.status === 'candidate') && <>
            <label className="text-xs text-slate-600">每秒最多调用次数<select className="field mt-1 block !py-2"
              value={rate} onChange={e => setRate(Number(e.target.value))}>
              {[1, 2, 4, 8, 12, 20].map(value => <option key={value} value={value}>{value}</option>)}
            </select></label>
            <Button disabled={busy || !data.fields || isFetching} onClick={() => {
              if (window.confirm(`构建候选字段索引？预计新增 ${data.estimated_calls} 次调用${cost(data.estimated_input_tokens)}。构建结束后需手动启用。`)) {
                action.mutate(() => buildFieldIndex(rate))
              }
            }}>构建字段索引</Button>
          </>}
        </div>
        <p className="text-xs text-slate-500">按脱敏后字符数估算输入量，实际费用以模型服务账单为准。</p>
      </div>
      <ul className="mt-3 space-y-3">{data.indexes.map(row => <li key={row.generation} className="rounded-xl border border-slate-200 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
          <span>{names[row.status]} · 字段第 {row.generation} 代</span>
          <span>{row.paused ? '已暂停' : row.running ? '构建中' : row.verified ? '完整性验证通过' : '待补齐'}</span>
        </div>
        <progress className="mt-2 block h-2 w-full accent-blue-600" aria-label="字段覆盖进度" value={row.ready} max={row.total || 1} />
        <p className="mt-2">商品 {row.products_ready} / {row.products} · 字段 {row.ready} / {row.total} · 失败 {row.failures}</p>
        <p className="mt-1 text-xs text-slate-600">限速 {row.requests_per_second} 次/秒 · 已调用 {row.calls} 次 · 输入 {row.input_tokens} Token{cost(row.input_tokens)}</p>
        {row.error && <p className="mt-2 text-amber-800">{row.error}</p>}
        <div className="mt-3 flex flex-wrap gap-2">
          {rebuild && (row.paused || row.running || !row.verified) &&
            <Button primary={false} disabled={busy} onClick={() => act(row.generation, row.paused ? 'resume' : row.running ? 'pause' : 'retry')}>
              {row.paused ? '继续构建' : row.running ? '暂停构建' : '重试未完成字段'}
            </Button>}
          {(row.status === 'rollback' || (canSwitch && row.status === 'candidate')) && <Button disabled={busy || row.running || row.paused || !row.verified}
            onClick={() => act(row.generation, row.status === 'candidate' ? 'switch' : 'rollback')}>
            {row.status === 'candidate' ? '启用字段索引' : '回滚到此代'}
          </Button>}
          {row.status === 'formal' && <Button primary={false} disabled={busy} onClick={() => act(row.generation, 'disable')}>回到综合向量</Button>}
          {row.status === 'candidate' && <Button primary={false} disabled={busy} onClick={() => act(row.generation, 'cancel')}>取消构建</Button>}
        </div>
      </li>)}</ul>
    </>}
    {(error || action.error) && <p className="mt-2 text-red-800" role="alert">{(error ?? action.error)?.message}</p>}
  </section>
}
