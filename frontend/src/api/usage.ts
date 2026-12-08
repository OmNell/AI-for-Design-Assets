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
