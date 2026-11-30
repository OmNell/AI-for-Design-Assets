import { NavLink } from 'react-router'
import { useAuthStore } from '../stores/auth'

const items = [['/admin/maintenance', '运营管理'], ['/admin/recovery', '资产恢复与索引管理'], ['/admin/roles', '角色管理'], ['/admin/nas-settings', 'NAS 存储设置'], ['/admin/tag-fields', '标签字段'], ['/admin/company-map', '对照表']]

export function AdminLinks() {
  const canManage = useAuthStore(state => state.user?.can_manage_features)
  const links = canManage ? [...items, ['/admin/feature-flags', '功能开关']] : items
  return <nav aria-label="管理功能" className="mb-5 flex flex-wrap gap-2 border-b border-slate-200 pb-3">{links.map(([path, label]) =>
    <NavLink key={path} to={path} className={({ isActive }) =>
      `rounded-md px-3 py-2 font-medium ${isActive ? 'bg-blue-50 text-blue-700' : 'text-slate-600 hover:bg-slate-50'}`}>{label}</NavLink>)}
  </nav>
}
