import { sha256 } from '@noble/hashes/sha2'
import { bytesToHex } from '@noble/hashes/utils'

export interface PrefixInput { path: string; file: File; length: number }
export type Prefixes = Record<string, { length: number; sha256: string }>

export async function hashPrefixes(inputs: PrefixInput[], signal?: AbortSignal): Promise<Prefixes> {
  const prefixes: Prefixes = Object.create(null)
  const blockSize = 1024 * 1024
  for (const { path, file, length } of inputs) {
    const hash = sha256.create()
    for (let offset = 0; offset < length; offset += blockSize) {
      signal?.throwIfAborted()
      const block = await file.slice(offset, Math.min(length, offset + blockSize)).arrayBuffer()
      signal?.throwIfAborted()
      hash.update(new Uint8Array(block))
    }
    prefixes[path] = { length, sha256: bytesToHex(hash.digest()) }
  }
  return prefixes
}
