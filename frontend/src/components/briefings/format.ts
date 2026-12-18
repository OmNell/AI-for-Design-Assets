import type { Kind, Period, Section, Summary, Target } from '../../api/briefings'

export const kinds: Record<Kind, string> = { daily: '日报', weekly: '周报', monthly: '月报', alert: '告警' }
export const periods: Period[] = ['daily', 'weekly', 'monthly']
export const sectionLabels: Record<Section, string> = {
  activity: '人员活跃', uploads: '上传与文件', projects: '项目', review: '审核进度',
  quality: '审核质量', search: '检索', downloads: '预览与下载', sensitive: '敏感操作', system: '系统与 AI',
}
export const sections = Object.keys(sectionLabels) as Section[]
export const pending = ({ status }: Summary) => status === 'queued' || status === 'running'
export const targetName = ({ type, label }: Target) => (type === 'group' ? '群聊 · ' : '个人 · ') + label
export const todayInChina = (now = new Date()) => now.toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })

export function timestamp(iso: string) {
  const date = new Date(iso)
  return todayInChina(date) + ' ' + date.toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' })
}

// 仅做日历运算，保持与设备时区和夏令时无关。服务端以北京时间再次核定范围。
export function periodLabel(kind: Period, day: string, today: string) {
  if (!day || day > today) return '请选择今天或更早的日期'
  const start = new Date(day + 'T00:00:00Z')
  const end = new Date(start)
  if (kind === 'weekly') {
    start.setUTCDate(start.getUTCDate() - (start.getUTCDay() + 6) % 7)
    end.setTime(start.getTime() + 6 * 86400000)
  } else if (kind === 'monthly') {
    start.setUTCDate(1)
    end.setUTCMonth(start.getUTCMonth() + 1, 0)
  }
  const from = start.toISOString().slice(0, 10)
  const to = end.toISOString().slice(0, 10)
  const through = to < today ? to : today
  return (from === through ? from : from + ' 至 ' + through) + (to >= today ? ' · 截至生成时' : '')
}
