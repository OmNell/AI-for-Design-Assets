import type { UsageDay, UsageStatus } from '../../api/usage'
import type { IconName } from '../ui'

export type Metric = 'active' | 'files' | 'searches' | 'projects'

export const metrics: {key: Metric; label: string; unit: string; icon: IconName; rule: string}[] = [
  { key: 'active', label: '使用人数', unit: '人', icon: 'users', rule: '按当天主动访问或使用工作台的账号去重，同一账号跨设备计一次。' },
  { key: 'files', label: '上传文件', unit: '个', icon: 'upload', rule: '按文件完整接收并校验成功的日期统计。覆盖新项目、补充上传和核对时追加主图，重传分片和重复确认只计一次。' },
  { key: 'searches', label: '搜索次数', unit: '次', icon: 'search', rule: '每次主动发起快速或智能检索计一次，包括零结果、失败和待回执。刷新恢复和同次请求重试合并计算。' },
  { key: 'projects', label: '新增入库项目', unit: '个', icon: 'folder', rule: '项目首次正式入库时计入当天，后续补件、改名和作废另行留痕。' },
]
export const sources = [
  { key: 'new_files', label: '新项目上传', color: '#4269c6' },
  { key: 'extra_files', label: '补充上传', color: '#5199aa' },
  { key: 'main_files', label: '追加主图', color: '#dfaa5c' },
] as const
export const statusLabels: Record<UsageStatus, string> = {
  live: '统计中', complete: '已汇总', partial: '部分时段', unavailable: '未采集',
}
const numbers = new Intl.NumberFormat('zh-CN')
export const valueText = (value: number | null) => value == null ? '—' : numbers.format(value)
export const withUnit = (value: number | null, unit: string) => value == null ? '—' : valueText(value) + ' ' + unit
export function searchWithResults(day: UsageDay) {
  const { searches, zero, failed, pending } = day
  return searches == null || zero == null || failed == null || pending == null ? null : searches - zero - failed - pending
}
export function previousDay(date: string) {
  const midnight = new Date(date + 'T00:00:00Z')
  midnight.setUTCDate(midnight.getUTCDate() - 1)
  return midnight.toISOString().slice(0, 10)
}
