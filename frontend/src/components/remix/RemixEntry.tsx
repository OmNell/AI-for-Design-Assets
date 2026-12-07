import { useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { createRemix, listRemixes, remixImages, type Summary } from '../../api/remix'
import { useAuthStore } from '../../stores/auth'
import { describeError } from '../../lib/download'
import { AssetPreview } from '../AssetPreview'
import { Button, Dialog, ErrorState, Select } from '../ui'

export function RemixEntry({product, file}: {product: number; file: number}) {
  const [choices, setChoices] = useState<Summary[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const pending = useRef(false)
  const navigate = useNavigate()
  async function launch(newDirection = false) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    const account = useAuthStore.getState()
    try {
      const existing = newDirection ? [] : await listRemixes(product, file)
      if (useAuthStore.getState() !== account) return
      if (existing.length) setChoices(existing)
      else {
        const created = await createRemix(product, file, newDirection ? choices?.[0]?.id : undefined)
        if (useAuthStore.getState() === account) navigate(`/remix/${created.id}`)
      }
    } catch (e) { setError(describeError(e)) }
    finally { pending.current = false; setBusy(false) }
  }
  return <div className="space-y-2">
    <Button loading={busy} onClick={() => void launch()}>基于此图二创</Button>
    {!choices && error && <ErrorState>{error}</ErrorState>}
    <Dialog open={choices !== null} title="继续这张图的二创" onClose={() => setChoices(null)}
      action={<Button loading={busy} onClick={() => void launch(true)}>新建二创方向</Button>}>
      <ul className="space-y-2">{choices?.map(row => <li key={row.id}><Link className="ui-button ui-secondary"
        to={`/remix/${row.id}`}>继续方向 #{row.id} · {new Date(row.updated_at).toLocaleString('zh-CN')}</Link></li>)}</ul>
      {error && <ErrorState>{error}</ErrorState>}
    </Dialog>
  </div>
}

export function RemixProductImages({product, main, name}: {product: number; main: number; name: string}) {
  const user = useAuthStore(s => s.user?.id)
  const images = useQuery({ queryKey: ['remix-images',user,product], queryFn: () => remixImages(product) })
  const [id, select] = useState(main)
  const active = images.data?.find(row => row.id === id)
  return <div className="space-y-3">
    {images.data && images.data.length > 0 && <label className="block space-y-1 text-sm">参考图片
      <Select value={id} onChange={e => select(Number(e.target.value))}>
        {!images.data.some(row => row.id === main) && <option value={main}>商品主图（无法用于二创）</option>}
        {images.data.map(row => <option value={row.id} key={row.id}>{row.id === main ? '商品主图' : '项目共享图'} · {row.name}</option>)}
      </Select>
    </label>}
    <AssetPreview key={id} fileId={id} name={active?.name || name} />
    {images.isError ? <ErrorState retry={() => void images.refetch()}>{images.error.message}</ErrorState> :
      active ? <RemixEntry key={id} product={product} file={id} /> : !images.isPending && <p role="status">当前图片无法用于二创。</p>}
  </div>
}
