import { useQuery } from '@tanstack/react-query'
import { request } from './client'

export interface Feature {
  key: string
  label: string
  package: number
  impact: string
  enabled: boolean
  blocked_by: string | null
}

export interface FeatureImpact extends Feature {
  waiting: number
  running: number
  batches: number
}

export interface FeaturePreview extends FeatureImpact {
  deletions?: { batch_no: string; status: string; completed_files: number; remaining_files: number | null }[] | null
  backup?: {
    completed: number; waiting: number; running: number; last_success_at: string | null
    next_scheduled_at: string | null; publication_pending: boolean; verified_downloads: number | null
  } | null
}

interface ChangeLog {
  id: number
  ts: string
  before: { revision: number; flags: Record<string, boolean> }
  after: { revision: number; flags: Record<string, boolean>; reason: string }
}

export interface FeatureSettings {
  revision: number
  updated_at: string | null
  version: string
  read_only_recovery: boolean
  flags: FeatureImpact[]
  history: ChangeLog[]
}

interface Change {
  revision: number
  changes: Record<string, boolean>
}

export const featureAvailabilityKey = ['feature-availability']
export const featureSettingsKey = ['feature-settings']
export const getFeatureSettings = () => request<FeatureSettings>('/api/admin/feature-flags')
export const previewFeatures = (body: Change) => request<FeaturePreview[]>('/api/admin/feature-flags/preview', {
  method: 'POST', body: JSON.stringify(body),
})
export const saveFeatures = (body: Change & { reason: string }) => request<FeatureSettings>('/api/admin/feature-flags', {
  method: 'PATCH', body: JSON.stringify(body),
})

export function useFeatureAvailability() {
  return useQuery({
    queryKey: featureAvailabilityKey,
    queryFn: () => request<Record<string, string>>('/api/features'),
    staleTime: 15_000,
    refetchInterval: 15_000,
    refetchOnWindowFocus: true,
  })
}
