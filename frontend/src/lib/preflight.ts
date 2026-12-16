import type { LocalEntry } from './dirReader'
export type Level = 'block' | 'warn' | 'ignore'
export interface Issue { rule_code: string; level: Level; path: string; message: string }
export interface ManifestEntry { rel_path: string; size: number; mtime: number; is_dir: boolean }
export interface Context { folder: string; entries: ManifestEntry[]; exists?: boolean; prefix_length?: number }
interface Rule { code: string; level: Level | null; message: string; detect: (context: Context) => string[] }
export const requiredDirectories = ['01大货打样稿定稿', '02设计方案', '03拍摄照片及视频', '04授权文件', '05 详情页', '中间过程文件']
export const projectFolderPattern = '立项编号-企业名称-项目名称'

export function parseProjectFolder(folder: string) {
  const legacy = folder.includes('_')
  const parts = folder.split(legacy ? '_' : '-')
  if (parts.length < 3 || parts.some(part => !part.trim())) return null
  if (legacy) return parts.length === 3 ? { code: parts[0], company: parts[1], project: parts[2] } : null

  // P/H年份-四位流水是完整编号；H 是待发号标记。其他编号可带数字后缀，至少留出企业和项目两段。
  let companyIndex = 1
  if (/^[PH][0-9]{4}$/.test(parts[0]) && /^[0-9]{4}$/.test(parts[1])) {
    if (parts.length < 4) return null
    companyIndex = 2
  } else if (parts[0] !== 'H') {
    while (companyIndex < parts.length - 2 && /^[0-9]+$/.test(parts[companyIndex])) companyIndex++
  }
  return {
    code: parts.slice(0, companyIndex).join('-'),
    company: parts[companyIndex],
    project: parts.slice(companyIndex + 1).join('-'),
  }
}

const reservedNames = new Set(['套装档案', '单品档案', '_历史版本', '_项目档案.txt', '_工作台入库校验', '_工作台入库校验.tmp', '_工作台版本标记'])
export function isIgnored(entry: { rel_path: string; is_dir: boolean }): boolean {
  const name = entry.rel_path.split('/').at(-1)!
  return !entry.is_dir && (/^(thumbs\.db|\.ds_store|desktop\.ini)$/i.test(name) || name.startsWith('~$'))
}
const active = (context: Context) => context.entries.filter(entry => !isIgnored(entry))
const unsafe = (path: string) => path.split('/').some(part => !part || part === '.' || part === '..' || /[\\:*?"<>|\u0000-\u001f]/.test(part) || /[. ]$/.test(part) || /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$/i.test(part))
export const rules: Rule[] = [
  { code: 'P01', level: 'block', message: `请按「${projectFolderPattern}」命名项目文件夹，用半角短横线（-）分隔三项`, detect: c => parseProjectFolder(c.folder) ? [] : [c.folder] },
  { code: 'P02', level: 'block', message: '该项目已入库，补充功能尚未开放', detect: c => c.exists ? [c.folder] : [] },
  { code: 'P03', level: 'block', message: '名称含非法字符或不安全的路径', detect: c => [c.folder, ...active(c).map(e => e.rel_path)].filter((p, i) => unsafe(p) || (i === 0 && p.includes('/'))) },
  { code: 'P04', level: 'block', message: '项目内完整路径超过 200 字符', detect: c => [...(c.folder.length + (c.prefix_length ?? 0) > 200 ? [c.folder] : []), ...active(c).filter(e => `${c.folder}/${e.rel_path}`.length + (c.prefix_length ?? 0) > 200).map(e => e.rel_path)] },
  { code: 'P05', level: 'block', message: '出现系统保留名称或标准资料夹被同名文件占用', detect: c => [
    ...[c.folder, ...active(c).map(e => e.rel_path)].filter(p => p.split('/').some(name => reservedNames.has(name.toLowerCase()))),
    ...active(c).filter(e => !e.is_dir && [...requiredDirectories, '01定稿文件'].includes(e.rel_path)).map(e => e.rel_path),
  ] },
  { code: 'P06', level: 'block', message: '套装/单品中只能平铺 jpg、jpeg、png 图片', detect: c => active(c).filter(e => {
    const parts = e.rel_path.split('/'); return ['套装', '单品'].includes(parts[0]) && (e.is_dir ? parts.length > 1 : parts.length !== 2 || !/\.(jpe?g|png)$/i.test(parts[1]))
  }).map(e => e.rel_path) },
  { code: 'P07', level: 'block', message: '首次入库必须有至少一张单品或套装主图', detect: c => active(c).some(e => !e.is_dir && e.size > 0 && /^(套装|单品)\/[^/]+\.(jpe?g|png)$/i.test(e.rel_path)) ? [] : ['套装/单品'] },
  { code: 'P08', level: 'warn', message: '缺少资料夹', detect: c => {
    const roots = new Set(active(c).filter(e => e.is_dir || e.rel_path.includes('/')).map(e => e.rel_path.split('/')[0]))
    if (roots.has('01定稿文件')) roots.add('01大货打样稿定稿')
    return requiredDirectories.filter(name => !roots.has(name))
  } },
  { code: 'P09', level: 'warn', message: '项目名含不建议的空格或标点', detect: c => /[·—\s\uFF00-\uFFEF\u3000-\u303F]/.test(parseProjectFolder(c.folder)?.project ?? '') ? [c.folder] : [] },
  { code: 'P10', level: null, message: '根散文件、其他目录和资料夹内容不作业务检查', detect: c => active(c).filter(e => !['套装', '单品'].includes(e.rel_path.split('/')[0])).map(e => e.rel_path) },
  { code: 'P11', level: null, message: '不检查分辨率、主图命名和同名', detect: c => active(c).filter(e => !e.is_dir && /^(套装|单品)\/[^/]+\.(jpe?g|png)$/i.test(e.rel_path)).map(e => e.rel_path) },
  { code: 'P12', level: 'ignore', message: '系统垃圾文件不上传', detect: c => c.entries.filter(isIgnored).map(e => e.rel_path) },
  { code: 'P13', level: null, message: '空文件夹照常上传', detect: c => active(c).filter(e => e.is_dir && !active(c).some(child => child.rel_path.startsWith(e.rel_path + '/'))).map(e => e.rel_path) },
]
export const manifest = (entries: LocalEntry[]): ManifestEntry[] => entries.map(e => ({ rel_path: e.rel_path, size: e.file?.size ?? 0, mtime: e.file?.lastModified ?? 0, is_dir: e.is_dir }))
export function preflight(context: Context): Issue[] {
  return rules.flatMap(rule => rule.level ? rule.detect(context).map(path => ({ rule_code: rule.code, level: rule.level!, path, message: rule.message })) : [])
}
