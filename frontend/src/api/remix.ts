import { ApiError, request } from './client'
import { useAuthStore } from '../stores/auth'

export const planFields = {
  reference_mode: '原图参考方式', goal: '二创目标', scene: '使用场景', audience: '目标人群',
  keep: '必须保留', change: '希望修改', avoid: '明确禁止', visual: '视觉方向',
  color: '配色', output: '期望生成的画面', questions: '待澄清问题',
}
export type Plan = Record<keyof typeof planFields, string>
export interface Summary { id: number; product_id: number; file_id: number; revision: number; updated_at: string }
interface Message { id: number; role: 'user' | 'assistant'; content: string; options: string[]; questions: string[] }
export interface Run {
  id: number; revision: number; status: string; prompt: string | null; calls: number; revisions: number
  issues: { field: string; problem: string; fix: string }[]; error: string | null
}
export interface Remix extends Summary {
  source: { product_name: string; file_name: string; description: string; description_source: string; tags: { label: string; value: string; source: string }[] }
  image_egress_allowed: boolean; model_mode: 'dev' | 'prod'; observation: string; plan: Plan; sources: Partial<Record<keyof Plan, string>>; confirmed_revision: number | null
  messages: Message[]; runs: Run[]; pending_message: boolean; message_error: string | null
}
export const sessions = '/api/remix/sessions'
export interface RemixProductChoice { id: number; display_name: string; product_code: string }
export const remixFileProducts = (file: number, signal?: AbortSignal) =>
  request<RemixProductChoice[]>(`/api/remix/files/${file}/products`, { signal, cache: 'no-store' })
export const remixImages = (product: number) => request<{id: number; name: string}[]>(`/api/remix/products/${product}/images`)
export const listRemixes = (product: number, file: number) => request<Summary[]>(`${sessions}?product_id=${product}&file_id=${file}`)
export const getRemix = (id: number, signal?: AbortSignal) => request<Remix>(`${sessions}/${id}`, {signal})
export const getResult = (id: number) => request<{prompt: string; revision: number}>(`${sessions}/${id}/result`, {cache: 'no-store'})
export const isRunning = (run?: Run) => !!run && ['queued','generating','reviewing','revising'].includes(run.status)

// 只保存输入摘要和随机回执键。连接中断后重试同一次操作可沿用原键。
const pending = new Map<string, string>()
async function write(path: string, body: object, method = 'POST', intent = '') {
  const [{sha256},{bytesToHex}] = await Promise.all([import('@noble/hashes/sha2'),import('@noble/hashes/utils')])
  const fingerprint = bytesToHex(sha256(new TextEncoder().encode(JSON.stringify([intent,body]))))
  const key = `remix-request:${useAuthStore.getState().user?.id}:${path}:${fingerprint}`
  let token = pending.get(key)
  try { token ??= sessionStorage.getItem(key) ?? undefined } catch { /* 仍可在本页重试 */ }
  if (!token) token = bytesToHex(crypto.getRandomValues(new Uint8Array(16)))
  pending.set(key, token)
  try { sessionStorage.setItem(key, token) } catch { /* 当前页面已记录 */ }
  function forget() {
    pending.delete(key)
    try { sessionStorage.removeItem(key) } catch { /* 本页已完成 */ }
  }
  try {
    const response = await request<Remix>(path, { method, body: JSON.stringify({...body, request_id: token}) })
    forget()
    return response
  } catch (e) {
    if (e instanceof ApiError && (e.code === 'remix_attempt_failed' || e.code === 'remix_ai_failed' ||
        (e.status >= 400 && e.status < 500))) forget()
    throw e
  }
}
export const createRemix = (product_id: number, file_id: number, previous?: number) =>
  write(sessions, {product_id,file_id}, 'POST', String(previous ?? 'first'))
export const updatePlan = (id: number, expected_revision: number, changes: Partial<Plan>) =>
  write(`${sessions}/${id}/plan`, {expected_revision,changes}, 'PATCH')
export const sendMessage = (id: number, expected_revision: number, text: string, previous?: number) =>
  write(`${sessions}/${id}/messages`, {expected_revision,text}, 'POST', String(previous ?? 'first'))
export const confirmPlan = (id: number, expected_revision: number) => write(`${sessions}/${id}/confirm`, {expected_revision})
export const startRun = (id: number, expected_revision: number, previous?: number) =>
  write(`${sessions}/${id}/runs`, {expected_revision}, 'POST', String(previous ?? 'first'))
