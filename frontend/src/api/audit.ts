import { type ProjectCategory } from '../lib/projectCategory'
import { request, requestResponse } from './client'
import type { FrozenOperation, OperationKind } from './operations'
import type { ReviewData, RoundView, PinView } from './review'

export interface Industry { id?: number; name: string; seq?: number | null }
export interface Company { id?: number; name: string; aliases: string[]; industry_id?: number | null; industry_name?: string | null; seq?: number | null }
export interface CompanyMap { revision: string; industries: Industry[]; companies: Company[] }
export interface CompanyMapUpdate extends CompanyMap { deleted_company_ids: number[]; deleted_industry_ids: number[] }
export interface TreeRoot { won: ProjectCategory; folder: string; industries: { id: number; name: string; folder: string; companies: { id: number; name: string; folder: string; aliases?: string[] }[] }[] }
export interface Person { id: number; name: string }
export interface QueueItem { id: number; kind?: OperationKind | 'ingest'; batch_no: string; folder_name: string; round: number; uploader_name: string; products: number; files: number; total_size: number
  waiting_since: string; waiting_seconds: number; claimed_by: Person | null; claimed_by_me: boolean; blocked: boolean }
export interface PathInfo { recommended: string | null; final: string | null; effective: string | null; company_name: string; company_in_tree: boolean }
interface ComparedFile { id: number; rel_path: string; size: number; mtime: number; fingerprint: string }
export interface SupplementComparison {
  added: number; replaced: number; skipped: number; kept_both: number
  materials: { original: ComparedFile; uploaded: ComparedFile }[]
}
export const supplementPreviewUrl = (batchId: number, fileId: number, version?: string | null): string =>
  `/api/review/${batchId}/supplement-files/${fileId}/preview${version ? '?version=' + encodeURIComponent(version) : ''}`
export interface AuditData { version: string; pauses?: Record<string, string>; operation?: FrozenOperation | null; supplement?: SupplementComparison | null;
  review: ReviewData; stage: 'first' | 'final' | null; claimed_by: Person | null; claimed_by_me: boolean; can_claim: boolean; blocked: boolean; can_edit_path: boolean
  path: PathInfo; acks: string[]; stats: { manual_edits: number; ai_confirmed: number; confirmed_unknown: number; appended: number; removed: number }
  relations: { set_id: number; set_name: string; items: string[]; ai_count: number; manual_count: number; confirmed: boolean }[]
  note: string | null; folder_counts: { name: string; count: number }[]; history: RoundView[]; pins: PinView[]; checklist: Record<string, string>
  confirmed_product_ids: number[]
}
export interface PinInput { batch_product_id: number; x: number; y: number; text: string }
export interface TodoEvent { token: string; label: string; link: string }
export interface Todo { key: string; label: string; count: number; link: string; batches: { id: number; label: string; link: string }[]; events?: TodoEvent[] }
export type Stage = 'first' | 'final'

const json = (method: string, body?: unknown): RequestInit => ({ method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
export const getCompanyMap = (): Promise<CompanyMap> => request('/api/company-map')
export const saveCompanyMap = (body: CompanyMapUpdate): Promise<CompanyMap> => request('/api/company-map', json('PUT', body))
export const getCatalogTree = (): Promise<TreeRoot[]> => request('/api/catalog/tree')
export const getTodos = (signal?: AbortSignal): Promise<Todo[]> => request('/api/todos', { signal })
export const acknowledgeTodos = async (key: string, tokens: string[]): Promise<void> => {
  await requestResponse(`/api/todos/${encodeURIComponent(key)}/acknowledge`, json('POST', { tokens }))
}
export const getQueue = (stage: Stage): Promise<QueueItem[]> => request(`/api/review/queue?stage=${stage}`)
export const getAudit = (id: number): Promise<AuditData> => request(`/api/review/${id}`)
const write = (version: string, method: string, body: unknown): RequestInit => ({
  ...json(method, body), headers: {'X-Review-Version': version},
})
export const claimAudit = (id: number, version: string): Promise<AuditData> => request(`/api/review/${id}/claim`, {...json('POST'), headers: {'X-Review-Version':version}})
export const releaseAudit = (id: number, version: string): Promise<AuditData> => request(`/api/review/${id}/release`, {...json('POST'), headers: {'X-Review-Version':version}})
export const savePins = (id: number, version: string, pins: PinInput[]): Promise<AuditData> => request(`/api/review/${id}/pins`, write(version, 'PUT', { pins }))
export const changePath = (id: number, version: string, won: ProjectCategory, company_id: number): Promise<AuditData> => request(`/api/review/${id}/path`, write(version, 'PUT', { won, company_id }))
export const confirmAuditProduct = (id: number, version: string, productId: number, confirmed: boolean): Promise<AuditData> =>
  request(`/api/review/${id}/products/${productId}/confirmation`, write(version, 'PUT', { confirmed }))
export const passAudit = (id: number, version: string, checklist: Record<string, boolean>, confirm?: string): Promise<AuditData> => request(`/api/review/${id}/pass`, write(version, 'POST', { checklist, confirm }))
export const rejectAudit = (id: number, version: string, comment: string, pins: PinInput[]): Promise<AuditData> => request(`/api/review/${id}/reject`, write(version, 'POST', { comment, pins }))
