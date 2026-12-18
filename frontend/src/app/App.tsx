import { lazy, Suspense, useEffect, useState } from 'react'
import { BrowserRouter, Routes, Route, Navigate, Outlet, useLocation } from 'react-router'
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import { getMe } from '../api/auth'
import { ApiError } from '../api/client'
import { getHealth } from '../api/health'
import { useAuthStore } from '../stores/auth'
import { Shell } from './Shell'
import { UnderConstruction, useFeatureVisibility } from '../components/FeatureVisibility'
import { Panel } from '../components/ui'
import { LoginPage } from '../pages/LoginPage'
import { HomePage, TodosPage } from '../pages/HomePage'
import { UploadPage } from '../pages/UploadPage'
import { RolesPage } from '../pages/RolesPage'
import { PlaceholderPage } from '../pages/PlaceholderPage'
import { ComponentsPage } from '../pages/ComponentsPage'
import { AiSettingsPage } from '../pages/AiSettingsPage'
import { TagFieldsPage } from '../pages/TagFieldsPage'
import { BatchDetailPage } from '../pages/BatchDetailPage'
import { PreDescriptionPage } from '../pages/PreDescriptionPage'
import { ReviewPage } from '../pages/ReviewPage'
import { AuditPage } from '../pages/AuditPage'
import { QueuePage } from '../pages/QueuePage'
import { SearchPage } from '../pages/SearchPage'
import { ProjectsPage } from '../pages/ProjectsPage'
import { useRemixAvailable } from '../components/remix/RemixEntry'
import { AssetsPage } from '../pages/AssetsPage'
import { ProjectPage } from '../pages/ProjectPage'
import { ProductPage } from '../pages/ProductPage'
import { AssetLinkPage, FilePage, FindingsPage } from '../pages/AssetLinkPage'
import { ProjectOperationsPage, VoidedProjectsPage } from '../pages/ProjectOperationsPage'
import { OperationPage } from '../pages/OperationPage'
import { safeLoginReturn, canAccess, navigation, type NavigationItem } from './navigation'


const UsageDashboardPage = lazy(() => import('../pages/UsageDashboardPage').then(module => ({ default: module.UsageDashboardPage })))
const BriefingsPage = lazy(() => import('../pages/BriefingsPage').then(module => ({ default: module.BriefingsPage })))
const CompanyMapPage = lazy(() => import('../pages/CompanyMapPage').then(module => ({ default: module.CompanyMapPage })))
const RemixPage = lazy(() => import('../pages/RemixPage').then(m => ({ default: m.RemixPage })))
const FeatureFlagsPage = lazy(() => import('../pages/FeatureFlagsPage').then(module => ({ default: module.FeatureFlagsPage })))
const NasSettingsPage = lazy(() => import('../pages/NasSettingsPage').then(module => ({ default: module.NasSettingsPage })))
const MaintenancePage = lazy(() => import('../pages/MaintenancePage').then(module => ({ default: module.MaintenancePage })))
const AssetRecoveryPage = lazy(() => import('../pages/AssetRecoveryPage').then(module => ({ default: module.AssetRecoveryPage })))
const ArchiveRepairsPage = lazy(() => import('../pages/MaintenancePage').then(module => ({ default: module.ArchiveRepairsPage })))


function Guard() {
  const user = useAuthStore(state => state.user)
  const location = useLocation()
  const target = location.pathname + location.search
  const returnTo = [target, location.pathname].find(safeLoginReturn)
  return user ? <Outlet /> : <Navigate to="/login" state={{ returnTo }} replace />
}
function RoleGuard({ item, children }: { item: NavigationItem; children: React.ReactNode }) {
  const user = useAuthStore(state => state.user)!
  return canAccess(user.roles, item) ? children : <PlaceholderPage title="当前账号无权访问此页面" />
}
function FeaturePage({ feature, children }: { feature: string; children: React.ReactNode }) {
  const available = useFeatureVisibility()
  const remixAvailable = useRemixAvailable()
  return (feature === 'catalog.remix' ? remixAvailable : available(feature)) ? children : <Panel><UnderConstruction /></Panel>
}

function FeatureGuard() {
  const canManage = useAuthStore(state => state.user?.can_manage_features)
  return canManage
    ? <Suspense fallback={<p role="status">正在读取功能开关…</p>}><FeatureFlagsPage /></Suspense>
    : <PlaceholderPage title="当前账号无权管理功能开关" />
}
function DevComponents() {
  const health = useQuery({ queryKey: ['health'], queryFn: () => getHealth() })
  return health.isPending ? <p>正在加载…</p> : health.data?.mode === 'dev' ? <ComponentsPage /> : <Navigate to="/" replace />
}
function AuthBootstrap() {
  const initialized = useAuthStore(state => state.initialized)
  const query = useQueryClient()
  const user = useAuthStore(state => state.user)
  useEffect(() => { if (!user) query.clear() }, [user, query])
  useEffect(() => {
    const controller = new AbortController()
    getMe(controller.signal).then(current => { if (!controller.signal.aborted) useAuthStore.getState().setUser(current) })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && !useAuthStore.getState().initialized) {
          const message = error instanceof ApiError && error.code === 'database_unavailable'
            ? error.message : '无法连接工作台，请重试登录'
          useAuthStore.getState().clear(message)
        }
      })
    return () => controller.abort()
  }, [])
  if (!initialized) return <p className="p-12 text-slate-600" role="status">正在确认登录状态…</p>
  return <Routes><Route path="/login" element={<LoginPage />} />
    <Route path="/admin/company-map" element={<Navigate to="/company-map" replace />} />
    <Route element={<Guard />}><Route element={<Shell />}>
      <Route index element={<HomePage />} />
      <Route path="/todos" element={<TodosPage />} />
      <Route path="/usage" element={<FeaturePage feature="ops.usage_dashboard"><Suspense fallback={<p role="status">正在读取使用看板…</p>}><UsageDashboardPage /></Suspense></FeaturePage>} />
      <Route path="/company-map" element={<FeaturePage feature="workbench.business_access">
        <Suspense fallback={<p role="status">正在读取企业对照表…</p>}><CompanyMapPage /></Suspense>
      </FeaturePage>} />
      {navigation.filter(item => !['/', '/todos', '/remix', '/usage', '/company-map'].includes(item.path)).map(item => <Route key={item.path} path={item.path} element={<RoleGuard item={item}>
        {item.path === '/search' ? <SearchPage /> : item.path === '/projects' ? <AssetsPage /> : item.path === '/admin/roles' ? <RolesPage /> : item.path === '/upload' ? <UploadPage /> : item.path === '/admin/nas-settings' ? <Suspense fallback={<p role="status">正在加载 NAS 存储设置…</p>}><NasSettingsPage /></Suspense> : item.path === '/settings' ? <AiSettingsPage /> : item.path === '/first-review' ? <QueuePage stage="first" /> : item.path === '/final-review' ? <QueuePage stage="final" /> : <PlaceholderPage title={item.label} />}
      </RoleGuard>} />)}
      <Route path="/admin/feature-flags" element={<FeatureGuard />} />
      <Route path="/admin/briefings" element={<RoleGuard item={navigation.find(item => item.path === '/admin/roles')!}>
        <FeaturePage feature="ops.usage_dashboard"><Suspense fallback={<p role="status">正在读取运营简报…</p>}><BriefingsPage /></Suspense></FeaturePage>
      </RoleGuard>} />
      <Route path="/admin/maintenance" element={<RoleGuard item={navigation.find(item => item.path === '/admin/roles')!}><Suspense fallback={<p role="status">正在读取维护页面…</p>}><MaintenancePage /></Suspense></RoleGuard>} />
      <Route path="/admin/recovery" element={<RoleGuard item={navigation.find(item => item.path === '/admin/roles')!}><Suspense fallback={<p role="status">正在读取资产恢复…</p>}><AssetRecoveryPage /></Suspense></RoleGuard>} />
      <Route path="/archive/repairs" element={<RoleGuard item={navigation.find(item => item.path === '/final-review')!}><Suspense fallback={<p role="status">正在读取修复申请…</p>}><ArchiveRepairsPage /></Suspense></RoleGuard>} />
      <Route path="/admin/tag-fields" element={<RoleGuard item={navigation.find(item => item.path === '/admin/roles')!}><TagFieldsPage /></RoleGuard>} />
      <Route path="/projects/:id" element={<FeaturePage feature="catalog.browse"><ProjectPage /></FeaturePage>} />
      <Route path="/projects/voided" element={<FeaturePage feature="catalog.browse"><VoidedProjectsPage /></FeaturePage>} />
      <Route path="/projects/:id/operations" element={<FeaturePage feature="catalog.browse"><ProjectOperationsPage /></FeaturePage>} />
      <Route path="/batches/:id/operation" element={<OperationPage />} />
      <Route path="/products/:id" element={<FeaturePage feature="catalog.browse"><ProductPage /></FeaturePage>} />
      <Route path="/remix" element={<FeaturePage feature="catalog.remix"><ProjectsPage remixPicker /></FeaturePage>} />
      <Route path="/remix/:id" element={<FeaturePage feature="catalog.remix"><Suspense fallback={<p role="status">正在加载二创工作页…</p>}><RemixPage /></Suspense></FeaturePage>} />
      <Route path="/files/:id" element={<FilePage />} />
      <Route path="/l/:linkId" element={<FeaturePage feature="catalog.permanent_links"><AssetLinkPage /></FeaturePage>} />
      <Route path="/admin/asset-findings" element={<RoleGuard item={navigation.find(item => item.path === '/admin/roles')!}><FindingsPage /></RoleGuard>} />
      <Route path="/batches/:id" element={<BatchDetailPage />} />
      <Route path="/batches/:id/pre-descriptions" element={<PreDescriptionPage />} />
      <Route path="/batches/:id/review" element={<ReviewPage />} />
      <Route path="/review/:id" element={<AuditPage />} />
      <Route path="/components" element={<DevComponents />} /><Route path="*" element={<PlaceholderPage title="页面不存在" />} />
    </Route></Route></Routes>
}
export function App() {
  const [queryClient] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } }))
  return <QueryClientProvider client={queryClient}><BrowserRouter><AuthBootstrap /></BrowserRouter></QueryClientProvider>
}
