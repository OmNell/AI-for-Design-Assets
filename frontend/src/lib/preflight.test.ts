import { describe, expect, it } from 'vitest'
import { parseProjectFolder, preflight, rules, type Context, type ManifestEntry } from './preflight'
const file = (rel_path: string): ManifestEntry => ({ rel_path, size: 1, mtime: 1, is_dir: false })
const dir = (rel_path: string): ManifestEntry => ({ rel_path, size: 0, mtime: 0, is_dir: true })
const valid: Context = { folder: 'P001-企业-项目', entries: [file('单品/主图.jpg'), ...['01大货打样稿定稿', '02设计方案', '03拍摄照片及视频', '04授权文件', '05 详情页', '中间过程文件'].map(dir)] }
const cases: Record<string, [Partial<Context>, Partial<Context>]> = {
  P01: [{ folder: '两段_项目' }, {}], P02: [{ exists: true }, { exists: false }],
  P03: [{ entries: [file('资料/a:b.txt')] }, {}], P04: [{ entries: [file('资料/' + 'a'.repeat(200))] }, {}],
  P05: [{ entries: [dir('资料/套装档案')] }, {}], P06: [{ entries: [dir('单品/嵌套')] }, {}],
  P07: [{ entries: [dir('单品'), file('单品/Thumbs.db')] }, {}], P08: [{ entries: [file('单品/a.png')] }, {}],
  P09: [{ folder: 'P001-企业-项目 名·' }, {}], P10: [{ entries: [file('根目录.xlsx')] }, { entries: [file('单品/a.png')] }],
  P11: [{ entries: [file('单品/随便命名.jpg')] }, { entries: [dir('资料')] }],
  P12: [{ entries: [file('资料/Thumbs.db'), file('单品/~$临时.png')] }, {}],
  P13: [{ entries: [dir('空目录')] }, { entries: [dir('目录'), file('目录/a.txt')] }],
}
describe('命名规范第 11 节全部规则，每条含命中与不命中', () => {
  for (const rule of rules) it(rule.code + ' ' + rule.message, () => {
    const [hit, miss] = cases[rule.code]
    expect(rule.detect({ ...valid, ...hit }).length).toBeGreaterThan(0)
    expect(rule.detect({ ...valid, ...miss })).toEqual([])
  })
})
it.each([
  ['P2026-0012-企业-礼盒-春季', 'P2026-0012', '企业', '礼盒-春季'],
  ['P-001-企业-礼盒', 'P-001', '企业', '礼盒'],
  ['A-12-34-企业-礼盒', 'A-12-34', '企业', '礼盒'],
  ['H-123-礼盒-春季', 'H', '123', '礼盒-春季'],
  ['H2025-0001-123-礼盒-春季', 'H2025-0001', '123', '礼盒-春季'],
  ['P2026-0012_企业-分部_礼盒-春季', 'P2026-0012', '企业-分部', '礼盒-春季'],
])('预检保留编号和项目名中的短横线 %s', (folder, code, company, project) => {
  expect(parseProjectFolder(folder)).toEqual({ code, company, project })
  expect(preflight({ ...valid, folder })).toEqual([])
})
it.each(['P2026-0012-企业', 'H2025-0001-企业', '-企业-项目', 'P001--项目', 'P001- -项目', 'P001-企业-',
  'P001_企业-项目', 'P001-企业_项目', 'P001_企业_项目_多段', 'P001_ _项目', 'P001—企业—项目'])('拦截命名不完整或分隔符混用 %s', folder => {
  expect(preflight({ ...valid, folder })).toEqual([expect.objectContaining({ rule_code: 'P01', level: 'block' })])
})
it('新旧格式均只针对项目名提示不建议的空格或标点', () => {
  for (const separator of ['-', '_']) {
    const prefix = ['P2026-0012', '企业 分部', '礼盒'].join(separator)
    expect(preflight({ ...valid, folder: prefix })).toEqual([])
    expect(preflight({ ...valid, folder: prefix + '-春 季' })).toEqual([expect.objectContaining({ rule_code: 'P09' })])
  }
})
it('垃圾文件先忽略，不触发主图类型拦截；空目录、资料内容不丢弃', () => {
  const issues = preflight({ ...valid, entries: [...valid.entries, file('单品/desktop.ini'), file('根目录.xlsx'), dir('任意目录')] })
  expect(issues.filter(i => i.level === 'block')).toEqual([])
  expect(issues.filter(i => i.level === 'ignore').map(i => i.path)).toEqual(['单品/desktop.ini'])
})
it('jpg/jpeg/png 大小写接受，其他图片扩展名仍拦截', () => {
  for (const extension of ['jpg', 'jpeg', 'png', 'JPG']) expect(preflight({ ...valid, entries: [file('单品/a.' + extension)] }).filter(i => i.rule_code === 'P06')).toEqual([])
  expect(preflight({ ...valid, entries: [file('单品/a.webp')] }).some(i => i.rule_code === 'P06')).toBe(true)
})

it('01 资料夹接受新旧目录名，缺少时提示现名，同名散文件不算目录', () => {
  const missing = (entries: ManifestEntry[]) => preflight({ ...valid, entries })
    .filter(issue => issue.rule_code === 'P08').map(issue => issue.path)
  for (const folder of ['01大货打样稿定稿', '01定稿文件']) {
    expect(missing([dir(folder)])).not.toContain('01大货打样稿定稿')
    expect(missing([file(folder + '/层/稿.ai')])).not.toContain('01大货打样稿定稿')
    expect(missing([file(folder)])).toContain('01大货打样稿定稿')
  }
})

it('中间过程文件可为空或分层，缺失只提醒，内部图片不计作主图', () => {
  const old = valid.entries.filter(entry => entry.rel_path !== '中间过程文件')
  const draft = file('中间过程文件/单品/草稿.jpg')
  expect(preflight({ ...valid, entries: old })).toEqual([
    expect.objectContaining({ rule_code: 'P08', level: 'warn', path: '中间过程文件' }),
  ])
  expect(preflight({ ...valid, entries: [...old, draft] })).toEqual([])
  expect(preflight({ ...valid, entries: [draft] }).filter(issue => issue.level === 'block'))
    .toEqual([expect.objectContaining({ rule_code: 'P07' })])
})

it('阻止系统标记与根目录资料夹同名文件，允许正常目录和资料夹内同名文件', () => {
  const paths = ['_工作台入库校验', '_工作台入库校验.TMP', '_工作台版本标记', '04授权文件', '01定稿文件', '中间过程文件']
  const entries = [...paths.map(file), dir('02设计方案'), file('02设计方案/04授权文件')]
  const blocked = preflight({ ...valid, entries }).filter(issue => issue.rule_code === 'P05')
  expect(blocked.map(issue => issue.path)).toEqual(paths)
  expect(blocked.every(issue => issue.level === 'block')).toBe(true)
})
