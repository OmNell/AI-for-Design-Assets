import { expect, it } from 'vitest'
import { canAccess, navigation, safeLoginReturn } from './navigation'
import type { Role } from '../api/types'
const visible = (roles: Role[]) => navigation.filter(item => canAccess(roles, item)).map(item => item.label)
it('上传人没有审核和管理菜单', () => {
  expect(visible(['uploader'])).toEqual(['工作台首页', '使用看板', '资产入库', '我的待办', '全部资产', '产品二创', '智能检索', '企业对照表'])
})
it('审核人继承上传能力，但不互相继承审核权限', () => {
  expect(visible(['first_reviewer'])).toEqual(['工作台首页', '使用看板', '资产入库', '待初审', '我的待办', '全部资产', '产品二创', '智能检索', '企业对照表'])
  expect(visible(['final_reviewer'])).toContain('待终审')
  expect(visible(['final_reviewer'])).not.toContain('待初审')
})
it('管理员不能自动审核，多角色组合取并集', () => {
  expect(visible(['admin'])).toEqual(['工作台首页', '使用看板', '我的待办', '全部资产', '产品二创', '智能检索', '企业对照表', '管理', '设置', 'NAS 存储设置'])
  expect(visible(['admin', 'final_reviewer'])).toContain('待终审')
})

it('普通账号和终审账号都能从主导航维护企业对照表', () => {
  expect(visible([])).toContain('企业对照表')
  expect(visible(['final_reviewer'])).toContain('企业对照表')
})

it('登录后可返回原页，仅接受工作台内的路径', () => {
  for (const path of ['/usage', '/company-map', '/remix', '/remix/17', '/projects/9?remix=1', '/products/12', '/files/10',
    '/admin/briefings', '/admin/briefings?report=15']) {
    expect(safeLoginReturn(path)).toBe(true)
  }
  for (const path of ['//elsewhere/12', '/products/12?next=//elsewhere', '/company-map?next=//elsewhere', '/remix/../other',
    '/admin/briefings?report=0', '/admin/briefings?report=15&next=//elsewhere']) {
    expect(safeLoginReturn(path)).toBe(false)
  }
})
