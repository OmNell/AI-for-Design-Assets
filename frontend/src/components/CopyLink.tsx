import { useFeatureVisibility } from './FeatureVisibility'
import { Button } from './ui'
import { useRef, useState } from 'react'
import { useAuthStore } from '../stores/auth'
import { permanentLinkPath } from '../lib/permanentLinks'

export function CopyLink({ url, asset = '' }: { url: string | null; asset?: '项目' | '商品' | '' }) {
  const available = useFeatureVisibility()
  const shareEnabled = useAuthStore(state => state.user?.share_permanent_links)
  const [result, setResult] = useState<{ address: string; copied: boolean }>()
  const field = useRef<HTMLInputElement>(null)
  const path = permanentLinkPath(url)
  if (!url || !path || !available('catalog.permanent_links')) return null
  const hostname = window.location.hostname.toLowerCase().replace(/\.$/, '')
  const loopback = hostname === 'localhost' || hostname.endsWith('.localhost') || hostname.startsWith('127.') || hostname === '[::1]'
  const share = shareEnabled && url !== path
  const address = share ? url : window.location.origin + path
  const label = `复制${share ? '内网' : loopback ? '本机' : '当前'}${asset}链接`
  const message = share ? '同事可在内网登录后按权限访问。' : loopback ? '仅限这台电脑使用。' : '请在能访问当前工作台的设备上使用。'
  const currentResult = result?.address === address ? result : undefined
  const manual = currentResult?.copied === false
  const copy = async () => {
    if (navigator.clipboard) {
      try {
        await navigator.clipboard.writeText(address)
        setResult({ address, copied: true })
        return
      } catch {
        // 有些浏览器会阻止剪贴板 API，仍可尝试复制选中的文本。
      }
    }
    field.current?.focus()
    field.current?.select()
    let copied = false
    try { copied = document.execCommand?.('copy') === true } catch { /* 交由用户手动复制。 */ }
    setResult({ address, copied })
    if (!copied) requestAnimationFrame(() => {
      field.current?.focus()
      field.current?.select()
    })
  }
  return <span className="inline-flex flex-wrap items-center gap-2">
    <Button primary={false} onClick={() => void copy()}>{label}</Button>
    <input aria-label={label + '地址'} ref={field} readOnly value={address} className={manual ? 'field max-w-full text-xs' : 'sr-only'} tabIndex={manual ? 0 : -1} />
    {currentResult && <span role="status" className={manual ? 'text-xs text-slate-600' : 'text-xs text-emerald-800'}>
      {manual ? '请手动复制链接。' : '已复制链接。'}{message}
    </span>}
  </span>
}
