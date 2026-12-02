import type { ProductTag } from '../api/upload'

export function needsTagConfirmation(tag: ProductTag | undefined) {
  return !tag || tag.confirmation_status !== (tag.value.trim() ? 'confirmed_value' : 'confirmed_unknown')
}
