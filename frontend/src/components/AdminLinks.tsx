import { NavLink } from 'react-router'
import { useAuthStore } from '../stores/auth'
import { useFeatureVisibility } from './FeatureVisibility'

const items = [['/admin/maintenance', '运营管理'], ['/admin/briefings', 'AI 运营简报'], ['/admin/recovery', '资产恢复与索引管理'], ['/admin/roles', '角色管理'], ['/admin/nas-settings', 'NAS 存储设置'], ['/admin/tag-fields', '标签字段']]

export function AdminLinks() {
  const canManage = useAuthStore(state => state.user?.can_manage_features)
  const available = useFeatureVisibility()
  const briefings = useAuthStore(state => state.user?.roles.includes('admin')) && available('ops.usage_dashboard')
  const links = items.filter(([path]) => path !== '/admin/briefings' || briefings)
  if (canManage) links.push(['/admin/feature-flags', '功能开关'])
  return <nav aria-label="管理功能" className="mb-5 flex flex-wrap gap-2 border-b border-slate-200 pb-3">{links.map(([path, label]) =>
    <NavLink key={path} to={path} className={({ isActive }) =>
      `rounded-md px-3 py-2 font-medium ${isActive ? 'bg-blue-50 text-blue-700' : 'text-slate-600 hover:bg-slate-50'}`}>{label}</NavLink>)}
  </nav>
}
