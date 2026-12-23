import { type ProjectCategory } from '../lib/projectCategory'
import type { OperationKind } from './operations'
import { request } from './client'
import type { Issue, ManifestEntry } from '../lib/preflight'
export interface UploadFile { id: number; rel_path: string; size: number; mtime: number; upload_status: string; bytes_received: number; fingerprint: string | null; fingerprint_kind?: string | null; thumb_status: 'pending' | 'running' | 'done' | 'failed' | null; thumb_error: string | null; conflict?: string | null; conflict_choice?: string | null }
export interface FileCompletion { batch_id: number; batch_status: string; file: UploadFile }
export interface ProductTag { confirmation_status?: "pending" | "confirmed_value" | "confirmed_unknown"; previous_value?: string | null; value: string; terms: string[]; source: string; ai_value: string; flag: string | null }
export interface BatchProduct { id: number; batch_file_id: number; kind: 'set' | 'item'; display_name: string; ai_status: string; ai_error: string | null; visual_ai_succeeded?: boolean; tags: Record<string, ProductTag>; free_text: string; flags: string[]; relation_items: { batch_product_id: number; source: string }[]; relation_confirmed: boolean }
export interface AiProgress { items_total: number; items_done: number; sets_total: number; sets_done: number; failed: number }
export interface Batch {
  ai_run?: string | null
  queue_ahead?: number
  queue_reason?: string | null
  resume_pending?: boolean
  display_status?: string | null
  asset_status?: string | null
  id: number; kind?: OperationKind | 'ingest'; project_id?: number | null; batch_no: string; folder_name: string; original_folder_name: string; project_code: string; status: string; queued: boolean; won: ProjectCategory; terminated_at?: string | null; termination_reason?: string | null; updated_at: string; files: UploadFile[]; directories: string[]; chunk_bytes: number; parallel_files: number; upload_token: string | null; differences: Record<string, string[]> | null; owner_id?: number; uploader_id?: number; recommended_path?: string | null; pause_reason?: string | null; ai_progress?: AiProgress; products?: BatchProduct[]; tag_labels?: Record<string, string> }
export interface Precheck { company_id?: number | null; won_path?: string | null; lost_path?: string | null; paused_path?: string | null; self_developed_path?: string | null; project_id?: number | null; project_code: string; company_name: string; project_name: string; code_status: 'new' | 'exists' | 'need_h_code'; issues: Issue[]; path_prefix_length?: number }
export interface SelectionBody { folder_name: string; files: ManifestEntry[] }
const headers = (token?: string | null): Record<string, string> => token ? { 'X-Upload-Token': token } : {}
export const checkUpload = (body: SelectionBody, resumeId?: number | null): Promise<Precheck> => request(`/api/batches/precheck${resumeId ? `?resume_id=${resumeId}` : ''}`, { method: 'POST', body: JSON.stringify(body) })
export interface CreateBatchBody extends SelectionBody { won: ProjectCategory; company_id?: number | null; historical_year?: number; acks: string[] }
export const createBatch = (body: CreateBatchBody, intentKey?: string): Promise<Batch> => request('/api/batches', {
  method: 'POST', signal: intentKey ? AbortSignal.timeout(15000) : undefined, headers: intentKey ? { 'Idempotency-Key': intentKey } : undefined, body: JSON.stringify({ ...body, kind: 'ingest' }),
})
export const getBatches = (): Promise<Batch[]> => request('/api/batches')
export interface BatchSummary {
  owner_id?: number; owner_name?: string | null
  id: number; kind: OperationKind | 'ingest'; batch_no: string; folder_name: string; updated_at: string
  status: string; display_status: string; asset_status: string | null; queued: boolean
}
export const getAdminBatches = (status: string, signal?: AbortSignal): Promise<BatchSummary[]> =>
  request('/api/batches/summary?role=admin' + (status ? '&status=' + encodeURIComponent(status) : ''), { signal })
export const getBatchSummaries = (signal?: AbortSignal): Promise<BatchSummary[]> => request('/api/batches/summary', { signal })
export const getBatch = (id: number): Promise<Batch> => request(`/api/batches/${id}`)
type UploadTurn = Pick<Batch, 'id' | 'status' | 'queued' | 'queue_ahead' | 'queue_reason' | 'resume_pending'>
export const getUploadState = (id: number, token?: string | null, signal?: AbortSignal): Promise<UploadTurn> => request(`/api/batches/${id}/upload-state?compact=true`, { headers: headers(token), signal })
export const resumeBatch = (id: number, body: SelectionBody & { acks: string[]; accept_changes: boolean; confirmed_differences?: Record<string, string[]>; prefixes: Record<string, { length: number; sha256: string }> }): Promise<Batch> => request(`/api/batches/${id}/resume`, { method: 'POST', body: JSON.stringify(body) })
export const sendChunk = (id: number, file: number, index: number, data: Blob, token: string, signal: AbortSignal): Promise<{ bytes_received: number; parallel_files?: number }> => request(`/api/batches/${id}/files/${file}/chunks/${index}`, { method: 'PUT', body: data, headers: { ...headers(token), 'Content-Type': 'application/octet-stream' }, signal })
// 旧服务忽略 compact，仍会返回整批快照。
export const completeFile = (id: number, file: number, token: string, signal: AbortSignal): Promise<FileCompletion | Batch> => request(`/api/batches/${id}/files/${file}/complete?compact=true`, { method: 'POST', headers: headers(token), signal })
export const pauseBatch = (id: number, token?: string | null, keepalive = false): Promise<Batch> => request(`/api/batches/${id}/pause`, { method: 'POST', headers: headers(token), keepalive })
export const terminateBatch = (id: number, reason: string): Promise<Batch> => request(`/api/batches/${id}/cancel`, { method: 'POST', body: JSON.stringify({ reason, confirmed: true }) })
export const confirmBatch = (id: number): Promise<Batch> => request(`/api/batches/${id}/confirm`, { method: 'POST' })
export const retryAi = (id: number, expectedRun: string | null): Promise<Batch> => request(`/api/batches/${id}/retry-ai`, {
  method: 'POST', body: JSON.stringify({ expected_run: expectedRun }),
})

export type DescriptionState = 'missing' | 'ready' | 'reconfirm'
export interface PreDescriptionProduct {
  id: number; batch_file_id: number; kind: 'item' | 'set'; display_name: string; file_name: string
  thumb_status: string | null; thumb_error: string | null; fingerprint: string | null
  description: string | null; version: number; state: DescriptionState; ai_status: string; ai_error: string | null
  visual_ai_succeeded: boolean; ai_in_progress: boolean
}
export interface PreDescriptionData {
  ai_run?: string | null
  batch_id: number; status: string; kind: string; folder_name: string; editable: boolean; products: PreDescriptionProduct[]
}
export interface PreDescriptionInput { description: string; version: number; fingerprint: string | null }
export const getPreDescriptions = (id: number): Promise<PreDescriptionData> => request('/api/batches/' + id + '/pre-descriptions')
export const savePreDescription = (id: number, productId: number, body: PreDescriptionInput): Promise<PreDescriptionData> =>
  request('/api/batches/' + id + '/products/' + productId + '/pre-description', { method: 'PUT', body: JSON.stringify(body) })
