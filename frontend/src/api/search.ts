import { request, requestResponse } from './client'
import type { ProjectRow } from './catalog'

export interface SearchFilters { won: boolean | null; industry: string; company: string }
export type SearchMode = 'quick' | 'semantic'
export const searchModeLabels: Record<SearchMode, string> = { quick: '快速匹配', semantic: 'AI 自然语言搜索' }
export function createSearchIntent(): string {
  // 公司内网支持 HTTP；getRandomValues 在非安全上下文中同样可用。
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('')
}

export interface SearchInput extends SearchFilters { intent_id?: string; query: string; mode: SearchMode; remove: string[]; limit?: number }

export type SearchMatchType = 'direct' | 'containing_set' | 'related'
export interface SearchHit {
  id: number; file_id: number; project_id: number; product_code: string; name: string; kind: 'item' | 'set'
  project_name: string; project_code: string; company_name: string; won: boolean; project_url: string | null; url: string | null; tags: Record<string, string>
  match_type?: SearchMatchType
  related: string[]; matches: string[]; keyword_score: number; similarity: number | null; reason: string; partial?: boolean
}
export interface SearchRequirement {
  id: number; target: string; field: string; span: string
}
export interface SearchGroup {
  id: number; must: SearchRequirement[]; prefer: SearchRequirement[]; exclude: SearchRequirement[]
}
export interface SearchResult {
  search_id: number; mode: SearchMode; products: SearchHit[]; projects: (ProjectRow & { reason: string | null; partial?: boolean })[]
  conditions: { fields: Record<string, string[]>; required_fields?: string[]; keywords: string[]; exclude: string[] }
  groups?: SearchGroup[]
  verification_status?: 'not_applicable' | 'verified' | 'partial' | 'local' | 'uncertain' | 'no_candidates'
  verification_candidate_codes?: string[] | null
  verification_counts?: Record<string, number>
  warnings: string[]; degraded: boolean; exact: boolean; permission_filtered: boolean
  field_labels: Record<string, string>; index_generation: number | null
  candidate_codes: string[]; keyword_candidates: number; vector_candidates: number; elapsed_ms: number
  usage: { model: string; kind: string; input_tokens: number; output_tokens: number; success: boolean }[]
}
export interface IndexInfo {
  generation: number; name: string; version: string; revision: string; status: 'formal' | 'candidate' | 'rollback'
  dimension: number | null; total: number; ready: number; failures: number; pending: number
  verified: boolean; running: boolean
  estimated_calls?: number; retry_product_ids?: number[]; model_issue?: string | null
  estimated_input_tokens?: number | null
}
export interface IndexStatus { backend: string; indexes: IndexInfo[] }
export type IndexAction = 'switch' | 'retry' | 'rollback' | 'cancel'

const json = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) })
export const searchAssets = (input: SearchInput, signal?: AbortSignal): Promise<SearchResult> => request('/api/search', { ...json(input), signal })
export async function searchClick(searchId: number, kind: 'project' | 'product', id: number) {
  await requestResponse('/api/search/click', { ...json({ search_id: searchId, kind, id }), keepalive: true })
}
export const getIndexes = (): Promise<IndexStatus> => request('/api/admin/vector-indexes')
export const buildIndex = (name: string, revision: string): Promise<IndexStatus> => request('/api/admin/vector-indexes', json({ name, revision }))
export const changeIndex = (id: number, action: IndexAction, productId?: number): Promise<IndexStatus> => request(
  `/api/admin/vector-indexes/${id}/${action}${productId === undefined ? '' : `?product_id=${productId}`}`, { method: 'POST' },
)
