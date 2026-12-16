import { type ProjectCategory } from '../lib/projectCategory'
import { request, requestResponse } from './client'
import type { ProjectRow } from './catalog'

export interface SearchFilters { won: ProjectCategory | null; industry: string; company: string }
export type SearchMode = 'quick' | 'semantic'
export const searchModeLabels: Record<SearchMode, string> = { quick: '快速匹配', semantic: 'AI 自然语言搜索' }
export function createSearchIntent(): string {
  // 公司内网支持 HTTP；getRandomValues 在非安全上下文中同样可用。
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('')
}

export const focusLabels = {
  category: '商品品类', usage_scene: '使用场景', audience: '受众群体', color: '主色', style: '风格', festival: '节日场景',
  display_name: '商品名称', material: '材质', size: '尺寸', craft: '工艺', material_name: '物料名称', structure: '结构', free_text: '商品描述',
}
export type FocusField = keyof typeof focusLabels
export const searchTiers = [90, 70, 50, 30] as const
export type SearchTier = typeof searchTiers[number]
export const searchValueMaxLength = 120
export interface SearchFocus { field: FocusField; value: string; required: boolean }
export interface SearchEdit { group_id: number; rule_id: number; value: string }
export interface SearchInput extends SearchFilters {
  intent_id?: string; query: string; mode: SearchMode; remove: string[]; limit?: number
  focus?: SearchFocus[]; edits?: SearchEdit[]
}
export interface SearchPageInput { snapshot: string; threshold: SearchTier; offset: number; limit?: number }
export interface SearchEvidence {
  field: string; term: string; score: number; evidence: string; weight: number; target: string
}

export type SearchMatchType = 'direct' | 'containing_set' | 'related'
export interface SearchHit {
  id: number; file_id: number; project_id: number; product_code: string; name: string; kind: 'item' | 'set'
  project_name: string; project_code: string; company_name: string; won: ProjectCategory; project_url: string | null; url: string | null; tags: Record<string, string>
  match_type?: SearchMatchType
  score?: number | null; details?: SearchEvidence[]; caps?: string[]; sources?: string[]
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
  intent?: string; core?: string; base_weights?: Record<string, number>; weights?: Record<string, number>
  terms?: Record<string, string>; tiers?: Record<string, number>; threshold?: SearchTier | null
  total?: number; has_more?: boolean; snapshot?: string | null; scoring_version?: string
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
export const searchPage = (input: SearchPageInput, signal?: AbortSignal): Promise<SearchResult> =>
  request('/api/search/page', { ...json(input), signal })
export const searchSuggestions = (field: FocusField, q: string, signal?: AbortSignal): Promise<{ values: string[] }> =>
  request('/api/search/suggestions', { ...json({ field, q }), signal })
export async function searchClick(searchId: number, kind: 'project' | 'product', id: number) {
  await requestResponse('/api/search/click', { ...json({ search_id: searchId, kind, id }), keepalive: true })
}
export const getIndexes = (): Promise<IndexStatus> => request('/api/admin/vector-indexes')
export const buildIndex = (name: string, revision: string): Promise<IndexStatus> => request('/api/admin/vector-indexes', json({ name, revision }))
export const changeIndex = (id: number, action: IndexAction, productId?: number): Promise<IndexStatus> => request(
  `/api/admin/vector-indexes/${id}/${action}${productId === undefined ? '' : `?product_id=${productId}`}`, { method: 'POST' },
)
