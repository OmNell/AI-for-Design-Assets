import { request, requestResponse } from './client'
import type { OperationInput } from './operations'

export interface SubmissionReceipt {
  id: number
  batch_id: number
  round: number
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'interrupted'
  requests: number
  files_total: number
  files_checked: number
  message: string
  error_code: string | null
}

export interface SubmissionInput {
  expected_revision?: string
  note: string
  params?: OperationInput
}

export async function getSubmission(id: number, signal: AbortSignal): Promise<SubmissionReceipt | null> {
  const response = await requestResponse(`/api/batches/${id}/submission`, { signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]) })
  return response.json()
}

export const startSubmission = (id: number, input: SubmissionInput, requestId: string): Promise<SubmissionReceipt> =>
  request(`/api/batches/${id}/submission`, {
    method: 'POST', signal: AbortSignal.timeout(15000), headers: { 'Idempotency-Key': requestId }, body: JSON.stringify(input),
  })
