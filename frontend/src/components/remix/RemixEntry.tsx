import { useContext, useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { createRemix, listRemixes, remixImages, type RemixProductChoice, type Summary } from '../../api/remix'
import type { FileRow, ProductBrief } from '../../api/catalog'
import { useAuthStore } from '../../stores/auth'
import { describeError } from '../../lib/download'
import { AssetPreview } from '../AssetPreview'
import { Button, Dialog, ErrorState, Icon, Select } from '../ui'
import { FeatureAvailability, useFeatureVisibility } from '../FeatureVisibility'

export function useRemixAvailable() {
  const flags = useContext(FeatureAvailability)
  const available = useFeatureVisibility()
  return !!flags && available('catalog.remix') && available('catalog.browse') && available('catalog.preview')
}

export function RemixProjectLink({ project }: { project: number }) {
  const available = useRemixAvailable()
  if (!available || !Number.isSafeInteger(project) || project <= 0) return null
  return <Link className="ui-button ui-primary" to={`/projects/${project}?remix=1`}
    onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
    <Icon name="remix" />选图二创
  </Link>
}

type SourceImage = { product: number; file: number }

export function RemixEntry({ product, file }: SourceImage) {
  const available = useRemixAvailable()
  const userId = useAuthStore(s => s.user?.id)
  if (!available || !Number.isSafeInteger(product) || product <= 0 || !Number.isSafeInteger(file) || file <= 0) return null
  return <ImageAction key={`${userId}:${product}:${file}`} product={product} file={file} />
}

function ImageAction({product, file}: SourceImage) {
  const [choices, setChoices] = useState<Summary[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const pending = useRef(false)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const navigate = useNavigate()
  async function launch(newDirection = false) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    const account = useAuthStore.getState()
    try {
      const existing = newDirection ? [] : await listRemixes(product, file)
      if (!mounted.current || useAuthStore.getState() !== account) return
      if (existing.length) setChoices(existing)
      else {
        const created = await createRemix(product, file, newDirection ? choices?.[0]?.id : undefined)
        if (mounted.current && useAuthStore.getState() === account) navigate(`/remix/${created.id}`)
      }
    } catch (e) { if (mounted.current) setError(describeError(e)) }
    finally { pending.current = false; if (mounted.current) setBusy(false) }
  }
  return <div className="space-y-2" onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}>
    <Button loading={busy} onClick={() => void launch()}><Icon name="remix" />基于此图二创</Button>
    {!choices && error && <ErrorState>{error}</ErrorState>}
    <Dialog open={choices !== null} title="继续这张图的二创" onClose={() => setChoices(null)}
      action={<Button loading={busy} onClick={() => void launch(true)}>新建二创方向</Button>}>
      <ul className="space-y-2">{choices?.map(row => <li key={row.id}><Link className="ui-button ui-secondary"
        to={`/remix/${row.id}`}>继续方向 #{row.id} · {new Date(row.updated_at).toLocaleString('zh-CN')}</Link></li>)}</ul>
      {error && <ErrorState>{error}</ErrorState>}
    </Dialog>
  </div>
}

export function RemixProjectFileEntry({ file, products }: { file: FileRow; products: ProductBrief[] }) {
  const available = useRemixAvailable()
  if (!available || file.status !== 'active' || !file.is_image) return null
  const owner = products.find(item => item.file_id === file.id)
  if (owner) return owner.status === 'active' ? <RemixEntry product={owner.id} file={file.id} /> : null
  if (!file.remix_shared) return null
  return <RemixFileProductChoice file={file.id} products={products.filter(item => item.status === 'active')} />
}

export function RemixFileProductChoice({ file, products }: { file: number; products: RemixProductChoice[] }) {
  if (!products.length) return null
  if (products.length === 1) return <RemixEntry product={products[0].id} file={file} />
  return <SharedImageChoice key={file} file={file} products={products} />
}

function SharedImageChoice({ file, products }: { file: number; products: RemixProductChoice[] }) {
  const [chosen, setChosen] = useState(0)
  const product = products.find(item => item.id === chosen)
  return <div className="space-y-2">
    <label className="block space-y-1 text-sm"><span>这张共享图用于哪个商品？</span>
      <Select value={product?.id ?? ''} onChange={event => setChosen(Number(event.target.value))}>
        <option value="">选择商品</option>
        {products.map(item => <option key={item.id} value={item.id}>{item.display_name} · {item.product_code}</option>)}
      </Select>
    </label>
    {product ? <RemixEntry product={product.id} file={file} /> : <Button disabled><Icon name="remix" />基于此图二创</Button>}
  </div>
}

export function RemixProductImages({product, main, name}: {product: number; main: number; name: string}) {
  const user = useAuthStore(s => s.user?.id)
  const images = useQuery({ queryKey: ['remix-images',user,product], queryFn: () => remixImages(product) })
  const [id, select] = useState(main)
  const active = images.data?.find(row => row.id === id)
  return <div className="space-y-3">
    <div className="flex flex-wrap items-end gap-3">
      {images.data && images.data.length > 0 && <label className="block min-w-0 flex-1 space-y-1 text-sm">参考图片
        <Select value={id} onChange={e => select(Number(e.target.value))}>
          {!images.data.some(row => row.id === main) && <option value={main}>商品主图（无法用于二创）</option>}
          {id !== main && !active && <option value={id}>所选共享图（无法用于二创）</option>}
          {images.data.map(row => <option value={row.id} key={row.id}>{row.id === main ? '商品主图' : '项目共享图'} · {row.name}</option>)}
        </Select>
      </label>}
      {images.isError ? <ErrorState retry={() => void images.refetch()}>{images.error.message}</ErrorState> :
        active ? <RemixEntry product={product} file={id} /> : <p className="text-sm text-slate-600" role="status">
          {images.isPending ? '正在读取可用于二创的图片…' : '当前图片无法用于二创。'}
        </p>}
    </div>
    <AssetPreview key={id} fileId={id} name={active?.name || (id === main ? name : '所选共享图')} />
  </div>
}
