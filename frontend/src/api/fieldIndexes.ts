import { request } from './client'

export type FieldIndexAction = 'switch' | 'rollback' | 'pause' | 'resume' | 'retry' | 'cancel' | 'disable'
export interface FieldIndex {
  generation: number
  status: 'candidate' | 'formal' | 'rollback'
  paused: boolean
  running: boolean
  verified: boolean
  requests_per_second: number
  calls: number
  input_tokens: number
  products: number
  products_ready: number
  total: number
  ready: number
  failures: number
  error: string | null
}

export interface FieldStatus {
  model_id: string
  model_generation: number
  dimension: number
  products: number
  fields: number
  estimated_calls: number
  estimated_input_tokens: number
  indexes: FieldIndex[]
}

const base = '/api/admin/field-indexes'
export const getFieldIndexes = (): Promise<FieldStatus> => request(base)
export const buildFieldIndex = (rate: number): Promise<FieldStatus> => request(base, {
  method: 'POST', body: JSON.stringify({ requests_per_second: rate }),
})
export const changeFieldIndex = (generation: number, action: FieldIndexAction): Promise<FieldStatus> =>
  request(`${base}/${generation}/${action}`, { method: 'POST' })
