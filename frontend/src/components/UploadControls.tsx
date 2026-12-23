import { useQuery } from '@tanstack/react-query'
import { getUploadResources, type SystemParameters, type UploadPolicy } from '../api/maintenance'
import { formatBytes } from '../lib/terms'

const modes = { eco: '节能', balanced: '均衡', performance: '性能', custom: '自定义' } as const
const thresholds = [
  ['recover', '恢复', 5, 85], ['busy', '降速', 20, 90], ['high', '高负载', 30, 95], ['critical', '保护', 40, 100],
] as const
export function validUploadThresholds(policy: UploadPolicy) {
  return thresholds.every(([key, , min, max], i) => Number.isInteger(policy[key]) &&
    policy[key] >= min && policy[key] <= max && (!i || policy[key] > policy[thresholds[i - 1][0]]))
}
const percent = (value: number | null) => value == null ? '暂无数据' : value.toFixed(1) + '%'

export function UploadMonitor({ names }: { names: Record<string, string> }) {
  const result = useQuery({
    queryKey: ['maintenance', 'upload-resources'], queryFn: ({ signal }) => getUploadResources(signal),
    refetchInterval: 3000, refetchIntervalInBackground: false, retry: false,
  })
  const data = result.data
  if (result.isError) return <p className="text-sm text-amber-800">资源监控暂不可用，仍可查看系统设置。</p>
  if (!data) return <p className="text-sm text-slate-500">正在读取服务器负载…</p>
  const scope = data.scope === 'container' ? '容器' : '系统'
  const running = data.running.map(name => names[name] ?? name)
  const metrics = [
    [scope + ' CPU', percent(data.cpu)], [scope + '内存', percent(data.memory)],
    ['应用 CPU', percent(data.process_cpu)], ['应用常驻内存', data.process_rss == null ? '暂无数据' : formatBytes(data.process_rss)],
    ['上传速度', (data.bytes_per_second / 1048576).toFixed(2) + ' MiB/s'],
    ['当前限速', data.limit_mib ? Number(data.limit_mib.toFixed(2)) + ' MiB/s' : '不限速'],
  ]
  return <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm" aria-label="服务器资源">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold text-slate-900">服务器资源</h3>
      <span className="text-slate-600">{modes[data.mode]}模式　{data.adaptive
        ? data.cpu == null ? 'CPU 数据不可用，按固定配置运行' : ['自适应正常', '降速中', '高负载', '资源保护中'][data.level]
        : '固定配置'}</span>
    </div>
    <dl className="my-4 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">{metrics.map(([label, metric]) =>
      <div key={label}><dt className="text-xs text-slate-500">{label}</dt><dd className="mt-1 font-semibold tabular-nums">{metric}</dd></div>
    )}</dl>
    <div className="space-y-2 border-t border-slate-200 pt-3 text-slate-700">
      {data.files > 0 ? <>
        <div className="flex flex-wrap justify-between gap-1"><span>已完成 {data.completed} / {data.files} 个文件　{formatBytes(data.received)} / {formatBytes(data.total_bytes)}</span>
          <span>分片 {formatBytes(data.chunk_bytes ?? 0)}　最多并发 {data.parallel} 个文件</span></div>
        <progress className="block h-2 w-full accent-blue-600" aria-label="项目上传进度" value={data.received} max={data.total_bytes || 1} />
      </> : <p>当前没有项目在上传</p>}
      <p>计算任务　{data.task ?? '空闲'}　　后台运行　{running.join('、') || '无'}　　等待上传 {data.waiting_uploads} 个，后台排队 {data.waiting_jobs} 个</p>
      <p className="text-xs leading-5 text-slate-500">每 3 秒采样，应用 CPU 按单核 100% 计算。{data.scope === 'container' && '容器数据仅反映 Linux 容器可见的资源，无法显示 Windows 宿主机负载。'}</p>
    </div>
  </section>
}

export function UploadControls({ value, saved, onChange, disabled }: {
  value: SystemParameters; saved?: UploadPolicy; onChange: (value: SystemParameters) => void; disabled: boolean
}) {
  const policy = value.upload_policy
  const transfer = (['chunk_mb', 'parallel_files'] as const).map(key => <label key={key}>{key === 'chunk_mb' ? '分片大小（MiB）' : '上传并行文件数'}
    <input type="number" required min={1} max={key === 'chunk_mb' ? 128 : 32} className="field mt-1" value={value[key]}
      onChange={event => {
        const next = { ...value, [key]: Number(event.target.value) }
        if (policy) next.upload_policy = { ...policy, mode: 'custom' }
        onChange(next)
      }} /></label>)
  if (!policy || !saved) return <fieldset disabled={disabled} className="col-span-3 min-w-0 space-y-3 border-b border-slate-200 pb-5 text-sm">
    <legend className="font-semibold">上传参数</legend>
    <div className="grid grid-cols-2 gap-3">{transfer}</div>
    <p className="text-xs text-slate-500">当前服务版本支持设置分片大小和上传并行文件数，升级服务后可使用资源控制。</p>
  </fieldset>
  const change = (patch: Partial<UploadPolicy>) => onChange({ ...value, upload_policy: { ...policy, ...patch } })
  const toggleAdaptive = (adaptive: boolean) => {
    if (!adaptive && !validUploadThresholds(policy)) {
      const { recover, busy, high, critical } = saved
      change({ adaptive, recover, busy, high, critical })
    } else change({ adaptive })
  }
  const preset = (mode: UploadPolicy['mode']) => {
    if (mode === 'custom') return change({ mode })
    onChange({ ...value, chunk_mb: 16, parallel_files: { eco: 1, balanced: 2, performance: 3 }[mode],
      upload_policy: { ...policy, mode, limit_mib: mode === 'eco' ? 10 : 0 } })
  }
  return <fieldset disabled={disabled} className="col-span-3 min-w-0 space-y-3 border-b border-slate-200 pb-5 text-sm">
    <legend className="font-semibold">上传资源控制</legend>
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <label>资源模式<select className="field mt-1" value={policy.mode} onChange={event => preset(event.target.value as UploadPolicy['mode'])}>
        {Object.entries(modes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      {transfer}
      <label>总限速（MiB/s）<input type="number" min={0} max={10240} required list="upload-limits" className="field mt-1"
        value={policy.limit_mib} onChange={event => change({ limit_mib: Number(event.target.value) })} />
        <datalist id="upload-limits">{[0, 10, 20, 30, 50, 80].map(n => <option value={n} key={n}>{n === 0 ? '不限速' : n + ' MiB/s'}</option>)}</datalist>
      </label>
    </div>
    <p className="text-xs leading-5 text-slate-500">分片和并行数只用于新批次。所有文件共享限速，填 0 表示不限速。保存后限速对当前传输生效。</p>
    <label className="flex items-center gap-2"><input type="checkbox" checked={policy.adaptive} onChange={event => toggleAdaptive(event.target.checked)} />根据 CPU 负载自动调节上传</label>
    {policy.adaptive && <><div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {thresholds.map(([key, label, min, max]) => <label key={key}>{label}阈值（%）
        <input className="field mt-1" required type="number" min={min} max={max}
          value={policy[key]} onChange={event => change({ [key]: Number(event.target.value) })} /></label>)}
    </div>
      {!validUploadThresholds(policy) && <p role="alert" className="text-red-800">阈值须为范围内的整数并依次递增。此时关闭自动调节会恢复已保存的阈值。</p>}
      <p className="text-xs leading-5 text-slate-500">阈值须递增。持续高负载时会限制带宽和并发，即使固定限速为 0。采样不可用时恢复固定设置。</p></>}
  </fieldset>
}
