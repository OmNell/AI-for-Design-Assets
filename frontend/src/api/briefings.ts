import { request } from './client'

export type Section = 'activity' | 'uploads' | 'projects' | 'review' | 'quality' | 'search' | 'downloads' | 'sensitive' | 'system'
export type Period = 'daily' | 'weekly' | 'monthly'
export type Kind = Period | 'alert'
export interface Target { label: string; type: 'group' | 'user'; id: string; reports: boolean; alerts: boolean }

export type Settings = Record<Period, { enabled: boolean; time: string }> & {
  revision: number
  ai_enabled: boolean
  depth: 'short' | 'standard' | 'detailed'
  sections: Section[]
  ding_enabled: boolean
  ding_people: boolean
  auto_send: boolean
  alerts_enabled: boolean
  download_limit: number
  client_id: string
  robot_code: string
  targets: Target[]
  has_secret: boolean
  ai_ready: boolean
  ai_model: string
  allow_external: boolean
}
export type SaveSettings = Omit<Settings, 'has_secret' | 'ai_ready' | 'ai_model' | 'allow_external'> &
  { client_secret?: string; clear_secret?: boolean }

export interface Summary {
  id: number
  kind: Kind
  start: string
  end: string
  title: string
  source: 'manual' | 'scheduled' | 'alert'
  status: 'queued' | 'running' | 'ready' | 'failed'
  created_at: string
  completed_at: string | null
  mode: 'local' | 'ai' | 'fallback' | 'rule' | null
  error: string | null
  delivery: string
}
export interface Metric {
  key: string; label: string; value: number | null; previous: number | null; unit: string; section: Section
}
export interface MemberActivity {
  name: string
  actions: { section: Section; count: number; text: string; details: string[] }[]
}
export interface Content {
  people?: MemberActivity[]
  ding_people?: boolean
  coverage: 'complete' | 'partial' | 'unavailable'
  notes: string[]
  metrics: Metric[]
  sections: { key: Section; title: string; columns: string[]; rows: (string | number | null)[][]; note: string }[]
  summary: string
  preview: string
}
export interface Delivery {
  id: number; label: string; target_index: number | null; status: 'queued' | 'sending' | 'sent' | 'failed' | 'unknown'
  message: string; attempts: number; updated_at: string
}
export interface Detail extends Summary {
  data: Content | null
  deliveries: Delivery[]
}
export interface History { items: Summary[]; page: number; page_size: number; total: number }

const url = '/api/admin/briefings'
const post = <T>(path: string, body: object) => request<T>(url + path, { method: 'POST', body: JSON.stringify(body) })
export const getSettings = (signal: AbortSignal) => request<Settings>(url + '/settings', { signal })
export const putSettings = (data: SaveSettings) =>
  request<Settings>(url + '/settings', { method: 'PUT', body: JSON.stringify(data) })
export const checkCredentials = (revision: number) => post<{ message: string }>('/check', { revision })
export const sendTest = (revision: number, target_index: number) =>
  post<{ message: string }>('/test', { revision, target_index, confirm: true })
export function getReports(page: number, kind: Kind | '', signal: AbortSignal) {
  const query = new URLSearchParams({ page: String(page), page_size: '15' })
  if (kind) query.set('kind', kind)
  return request<History>(url + '/reports?' + query, { signal })
}
export const getReport = (id: number, signal: AbortSignal) => request<Detail>(url + '/reports/' + id, { signal })
export const generate = (kind: Period, date: string) => post<Detail>('/reports', { kind, date })
export const sendReport = (id: number, revision: number, target_index: number, retry: boolean) =>
  post<Detail>('/reports/' + id + '/send', { revision, target_index, confirm: true, retry })
