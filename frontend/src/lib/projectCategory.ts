// 旧接口的 won 和目录链接分别使用布尔值和字符串；新分类不能按真假判断。
export const categories = [
  { key: 'true', value: true, label: '已中标', path: 'won_path' },
  { key: 'false', value: false, label: '未中标', path: 'lost_path' },
  { key: 'paused', value: 'paused', label: '暂停项目', path: 'paused_path' },
  { key: 'self_developed', value: 'self_developed', label: '自研项目', path: 'self_developed_path' },
] as const

export type ProjectCategory = typeof categories[number]['value']
export type CategoryKey = typeof categories[number]['key']

export const categoryLabel = (value: unknown) => categories.find(item => item.value === value)?.label ?? '未指定'
export const categoryValue = (key: string) => categories.find(item => item.key === key)?.value ?? null
export const categoryKey = (key: string | null) => categories.find(item => item.key === key)?.key ?? ''
