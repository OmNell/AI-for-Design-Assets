import type { Role } from '../api/types'

export interface NavigationItem { path: string; label: string; roles?: Role[]; features?: string[] }

export function isVisible(item: NavigationItem, isAvailable: (key: string) => boolean) {
  return !item.features || item.features.some(key => isAvailable(key))
}
export const navigation: NavigationItem[] = [
  { path: '/', label: '工作台首页' },
  { path: '/usage', label: '使用看板', features: ['ops.usage_dashboard'] },
  { path: '/upload', label: '资产入库', features: ['upload.new_project'], roles: ['uploader', 'first_reviewer', 'final_reviewer'] },
  { path: '/first-review', label: '待初审', features: ['audit.first'], roles: ['first_reviewer'] },
  { path: '/final-review', label: '待终审', features: ['audit.final'], roles: ['final_reviewer'] },
  { path: '/todos', label: '我的待办' },
  { path: '/projects', label: '全部资产', features: ['nas.browse', 'catalog.browse'] },
  { path: '/remix', label: '产品二创', features: ['catalog.remix'] },
  { path: '/search', label: '智能检索', features: ['search.quick', 'search.semantic'] },
  { path: '/company-map', label: '企业对照表', features: ['workbench.business_access'] },
  { path: '/admin/roles', label: '管理', roles: ['admin'] }, { path: '/settings', label: '设置', roles: ['admin'] },
  { path: '/admin/nas-settings', label: 'NAS 存储设置', roles: ['admin'] },
]
export function canAccess(roles: Role[], item: NavigationItem): boolean {
  return !item.roles || roles.some(role => item.roles!.includes(role))
}

export function safeLoginReturn(path: string): boolean {
  return /^\/(?:usage|admin\/briefings(?:\?report=[1-9]\d*)?|company-map|projects(?:\/\d+(?:\?remix=1)?)?|(?:products|files)\/\d+|remix(?:\/\d+)?|l\/[a-zA-Z0-9_-]+|review\/\d+|batches\/\d+\/(?:operation|review)|projects\/\d+\/operations)$/.test(path)
}
