import { request } from './client'

export type UsageRange = 7 | 30
export type UsageStatus = 'live' | 'complete' | 'partial' | 'unavailable'

export interface UsageDay {
  date: string
  status: UsageStatus
  active: number | null
  files: number | null
  bytes: number | null
  projects: number | null
  searches: number | null
  new_files: number | null
  extra_files: number | null
  main_files: number | null
  quick: number | null
  semantic: number | null
  zero: number | null
  failed: number | null
  pending: number | null
}

export interface UsageDashboard {
  can_view_team?: boolean
  today: string
  selected_date: string
  timezone: string
  as_of: string
  coverage_start: string
  coverage_started_at: string
  days: UsageDay[]
}

export function getUsageDashboard(date: string, days: UsageRange, signal?: AbortSignal) {
  const params = new URLSearchParams({ days: String(days) })
  if (date) params.set('date', date)
  return request<UsageDashboard>(`/api/usage/dashboard?${params}`, { signal })
}

export function usageExportUrl(date: string, days: UsageRange) {
  return '/api/usage/dashboard/export?' + new URLSearchParams({ date, days: String(days) })
}

export type UsageView = 'overview' | 'members' | 'uploads' | 'search' | 'sensitive'
export interface Period { start: string; end: string }
export interface SearchFrequency { name: string; count: number }
export interface SearchUsage {
  popular: SearchFrequency[]; zero: SearchFrequency[]; low: SearchFrequency[]; fields: SearchFrequency[]
  searches: number; avg_ms: number; calls: number; input_tokens: number; output_tokens: number; degraded: number; manual: number
}
export function getSearchUsage(period: Period, signal: AbortSignal) {
  return request<SearchUsage>('/api/usage/dashboard/search', { method: 'POST', body: JSON.stringify(period), signal })
}
export interface Person { user_id: number; username: string; display_name: string | null }
export type Member = Person & { active_days: number; last_active: string | null } &
  Record<Exclude<keyof UsageDay, 'status' | 'date' | 'active'>, number>
export interface Uploader extends Person { files: number; bytes: number; batches: number }
export type Source = 'new' | 'extra' | 'main'
export interface UploadedFile extends Person {
  day: string; uploaded_at: string | null; category: Source; size: number
  batch_id: number | null; batch_no: string | null; batch_status: string | null
  project_code: string | null; project_name: string | null; company_name: string | null
  rel_path: string | null; file_name: string | null
}
export type EventCategory = 'access' | 'config' | 'asset' | 'transfer' | 'recovery'
export interface SensitiveEvent {
  id: number; ts: string; user_id: number | null; username: string | null; display_name: string | null
  category: EventCategory; level: 'high' | 'normal'; action: string; target: string
  result: 'success' | 'failed' | 'pending'; result_label: string; summary: string
}
interface RecordsPage<T> { page: number; page_size: number; total: number; items: T[] }
export interface Members extends RecordsPage<Member> {
  active: number; uploaders: number; files: number; max_files: number; bytes: number; projects: number; searches: number
}
export interface Uploads extends RecordsPage<UploadedFile> {
  bytes: number; users: number; batches: number; unknown_files: number; untimed_files: number
  new_files: number; extra_files: number; main_files: number; people: Uploader[]
}
export interface SensitiveEvents extends RecordsPage<SensitiveEvent> { high: number; failed: number }
export interface RecordPages { members: Members; uploads: Uploads; sensitive: SensitiveEvents }
export type RecordFilter = Period & {
  page: number; page_size: number; q?: string; order?: string; scope?: 'team' | 'self'; user_id?: number
  category?: Source | EventCategory; result?: SensitiveEvent['result']; level?: SensitiveEvent['level']
}
export function getRecords<T extends keyof RecordPages>(view: T, filter: RecordFilter, signal: AbortSignal) {
  return request<RecordPages[T]>('/api/usage/dashboard/' + view, { method: 'POST', body: JSON.stringify(filter), signal })
}
