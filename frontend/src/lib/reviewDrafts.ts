import { patchProduct, type ProductPatch } from '../api/review'

export interface ReviewDraft {
  key: string
  productId: number
  patch: ProductPatch
  revision: string
}

export function draftKey(user: number, batch: number, round: number, product: number, fingerprint: string | null) {
  return `review-draft:${user}:${batch}:${round}:${product}:${fingerprint ?? ''}`
}

export function readDraft(key: string): ReviewDraft | undefined {
  try {
    const entry = JSON.parse(localStorage.getItem(key) ?? 'null')
    if (entry?.key === key && entry.patch && typeof entry.revision === 'string') return entry
  } catch { /* 浏览器禁用存储时仍可在线编辑。 */ }
}

export function clearDraft(entry: ReviewDraft) {
  if (readDraft(entry.key)?.revision === entry.revision) localStorage.removeItem(entry.key)
}

// 同一浏览器页面离开并重新进入后，旧请求必须先于恢复的修改完成。
const requests = new Map<string, Promise<unknown>>()
export async function sendDraft(batch: number, entry: ReviewDraft, keepalive: boolean) {
  const previous = requests.get(entry.key)
  const send = () => patchProduct(batch, entry.productId, entry.patch, keepalive)
  const request = previous ? previous.then(send, send) : send()
  requests.set(entry.key, request)
  try {
    const result = await request
    clearDraft(entry)
    return result
  } finally {
    if (requests.get(entry.key) === request) requests.delete(entry.key)
  }
}
