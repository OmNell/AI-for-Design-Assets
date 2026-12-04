import type { OperationKind, OperationInput, RetagPlan } from '../api/operations'

export function operationFeatures(kind: OperationKind, wholeProject = false): string[] {
  switch (kind) {
    case 'rename': return ['postop.rename_project', 'postop.rename_product']
    case 'retag': return ['postop.retag', 'postop.rename_product', 'postop.update_relations']
    case 'void': return wholeProject ? ['postop.void_item', 'postop.void_project'] : ['postop.void_item']
    case 'archive_repair': return ['ops.archive_repair']
    default: return [`postop.${kind}`]
  }
}

export function draftFeatures(kind: OperationKind, input: OperationInput): string[] {
  if (kind === 'void') {
    const scope = input.project ? ['postop.void_project'] : input.product_ids?.length || input.file_ids?.length ? ['postop.void_item'] : []
    return input.immediate_delete ? [...scope, 'postop.purge'] : scope
  }
  if (kind === 'rename') return [
    ...(input.project_name ? ['postop.rename_project'] : []),
    ...(input.products?.length ? ['postop.rename_product'] : []),
  ]
  if (kind === 'retag') {
    const products = (input.products ?? []) as RetagPlan[]
    return [
      ...(products.some(row => row.free_text !== undefined || Object.keys(row.tags ?? {}).length) ? ['postop.retag'] : []),
      ...(products.some(row => row.name !== undefined) ? ['postop.rename_product'] : []),
      ...(products.some(row => row.item_ids !== undefined) ? ['postop.update_relations'] : []),
    ]
  }
  return operationFeatures(kind)
}
