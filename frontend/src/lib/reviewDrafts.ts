import { patchProduct, type ProductPatch, type ReviewProduct, type DraftValue } from '../api/review'

export interface ReviewDraft {
  key: string
  productId: number
  patch: ProductPatch
  baseline?: Record<string, DraftValue>
  revision: string
}

export function draftValues(product: ReviewProduct, patch: ProductPatch) {
  const fields: Record<string, DraftValue> = {}
  for (const key of new Set([...Object.keys(patch.tags ?? {}), ...Object.keys(patch.confirmations ?? {})])) {
    const tag = product.tags[key]
    fields['tag:' + key] = { value: tag?.value ?? '', status: tag?.confirmation_status ?? 'pending' }
  }
  if (patch.free_text !== undefined) fields.free_text = { value: product.free_text }
  for (const flag of patch.resolve_flags ?? []) fields['flag:' + flag] = { value: product.flags.includes(flag) ? '1' : '0' }
  return fields
}

const same = (left: DraftValue | undefined, right: DraftValue) => left?.value === right.value && left.status === right.status

export function recoveryFields(entry: ReviewDraft, product: ReviewProduct) {
  const { patch } = entry
  return Object.entries(draftValues(product, patch)).flatMap(([field, server]) => {
    const original = entry.baseline?.[field]
    let local: DraftValue
    let edit: ProductPatch
    if (field === 'free_text') {
      local = { value: patch.free_text!.trim() }
      edit = { free_text: local.value }
    } else if (field.startsWith('flag:')) {
      local = { value: '0' }
      edit = { resolve_flags: [field.slice(5)] }
    } else {
      const key = field.slice(4)
      const status = patch.confirmations?.[key]
      const value = status === 'confirmed_unknown' ? '' : (patch.tags?.[key] ?? original?.value ?? server.value).trim()
      local = { value, status: status ?? 'pending' }
      if (!status && value === server.value) return []
      edit = { tags: { [key]: value }, ...(status ? { confirmations: { [key]: status } } : {}) }
    }
    if (same(local, server)) return []
    return [{ field, local, server, edit, conflict: !same(original, server) }]
  })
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
