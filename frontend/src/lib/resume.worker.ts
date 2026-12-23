import { hashPrefixes, type PrefixInput } from './resumeProofs'

self.onmessage = async (event: MessageEvent<PrefixInput[]>) => {
  try {
    self.postMessage({ prefixes: await hashPrefixes(event.data) })
  } catch {
    self.postMessage({ error: '读取本地文件失败，请重新选择原文件夹' })
  }
}
