import { useFeatureVisibility } from '../FeatureVisibility'
import { PreviewButton } from '../AssetPreview'
import { nasPreviewUrl, type NasEntry } from '../../api/nasBrowser'
import { formatBytes } from '../../lib/terms'
import { Checkbox, FileIcon, FileThumbnail, Table } from '../ui'

export const nasType = (item: NasEntry) => item.is_dir ? '文件夹' : item.extension.toUpperCase() || '文件'
export const nasTime = (value: string) => new Date(value).toLocaleString('zh-CN')

interface Props {
  entries: NasEntry[]
  selected: string | undefined
  view: 'list' | 'grid'
  onSelect: (path: string) => void
  onOpen: (path: string) => void
  checked?: Set<string>
  onCheck: (path: string, value: boolean) => void
}

export function NasFileList({ entries, selected, view, onSelect, onOpen, checked, onCheck }: Props) {
  const available = useFeatureVisibility()
  const canPreview = available('nas.preview')
  const preview = (item: NasEntry) => !item.is_dir && canPreview &&
    <PreviewButton inList nasPath={item.path} name={item.name} declared={item.can_preview} />
  const choose = (item: NasEntry) => onSelect(item.path)
  const open = (item: NasEntry) => { if (item.is_dir) onOpen(item.path) }
  const box = (item: NasEntry) => checked && !item.is_dir && <Checkbox aria-label={`选择 ${item.name}`}
    className={view === 'grid' ? 'absolute left-4 top-4' : ''} checked={checked.has(item.path)}
    onChange={event => onCheck(item.path, event.target.checked)} />
  if (view === 'grid') return <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,9rem),1fr))] gap-3 p-3">
    {entries.map(item => <div key={item.path} className={`relative flex min-w-0 flex-col rounded-lg border p-2 ${selected === item.path ? 'border-blue-300 bg-blue-50' : 'border-slate-200'}`}>
      {box(item)}
      <button type="button"
      className="w-full flex-1 text-left"
      aria-pressed={selected === item.path} onClick={() => choose(item)} onDoubleClick={() => open(item)}>
      {item.is_dir ? <div className="grid aspect-[4/3] place-items-center rounded-md bg-blue-50"><FileIcon folder /></div> :
        <FileThumbnail name={item.name} src={item.kind === 'image' && item.can_preview !== false && canPreview ? nasPreviewUrl(item.path, 300) : undefined} />}
      <span className="mt-2 block break-all font-medium">{item.name}</span>
      <span className="text-xs text-slate-500">{item.is_dir ? '文件夹' : formatBytes(item.size)}</span>
    </button>{preview(item)}</div>)}
  </div>
  return <div className="asset-file-table"><Table label="NAS 文件列表">
    <thead><tr>{checked && <th className="w-10" aria-label="选择文件" />}<th>名称</th><th data-file-type>类型</th><th data-file-size>大小</th><th data-file-time>修改时间</th>{canPreview && <th>操作</th>}</tr></thead>
    <tbody>{entries.map(item => <tr key={item.path} className={selected === item.path ? 'bg-blue-50' : ''}
      onClick={() => choose(item)} onDoubleClick={() => open(item)}>
      {checked && <td onClick={event => event.stopPropagation()}>{box(item)}</td>}
      <td><button type="button" className="flex items-center gap-2 text-left" aria-pressed={selected === item.path}
        onKeyDown={event => { if (event.key === 'Enter' && item.is_dir) { event.preventDefault(); open(item) } }}>
        <FileIcon folder={item.is_dir} name={item.name} /><span className="break-all">{item.name}</span></button></td>
      <td data-file-type>{nasType(item)}</td><td data-file-size className="whitespace-nowrap">{item.is_dir ? '—' : formatBytes(item.size)}</td>
      <td data-file-time className="whitespace-nowrap">{nasTime(item.modified_at)}</td>
      {canPreview && <td className="whitespace-nowrap">{preview(item)}</td>}
    </tr>)}</tbody>
  </Table></div>
}
