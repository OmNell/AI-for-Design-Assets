import { useState } from 'react'
import type { MemberActivity, Section } from '../../api/briefings'
import { Badge, Button, Icon, Input, Select } from '../ui'
import { sectionLabels, sections } from './format'

const pageSize = 6

export function MemberActions({ people }: { people: MemberActivity[] }) {
  const [query, setQuery] = useState('')
  const [section, setSection] = useState<Section | ''>('')
  const [limit, setLimit] = useState(pageSize)
  const term = query.trim().toLowerCase()
  const available = new Set(people.flatMap(person => person.actions.map(action => action.section)))
  const matches = people.flatMap(person => {
    const actions = person.actions.filter(a => (!section || a.section === section) &&
      [person.name, a.text, ...a.details].some(value => value.toLowerCase().includes(term)))
    return actions.length ? [{ name: person.name, actions }] : []
  })
  return <section aria-label="成员操作" className="space-y-3">
    <div className="flex flex-wrap items-center gap-2">
      <h3 className="flex items-center gap-2 font-semibold"><Icon name="users" />成员操作</h3>
      <Badge tone="info">{matches.length === people.length ? people.length : matches.length + ' / ' + people.length} 人</Badge>
      <div className="ml-auto flex w-full min-w-0 flex-wrap gap-2 sm:w-[24rem] sm:max-w-full">
        <Input type="search" className="!w-auto min-w-0 flex-1 basis-48" aria-label="查找成员操作" placeholder="姓名、检索词、项目或文件"
          value={query} onChange={e => { setQuery(e.target.value); setLimit(pageSize) }} />
        <Select className="!w-auto" value={section} aria-label="操作类型"
          onChange={e => { setSection(e.target.value as Section | ''); setLimit(pageSize) }}>
          <option value="">全部操作</option>
          {sections.filter(s => available.has(s)).map(s => <option key={s} value={s}>{s === 'activity' ? '登录' : sectionLabels[s]}</option>)}
        </Select>
      </div>
    </div>
    <p className="text-xs leading-5 text-slate-500">点击成员展开记录。次数按本期统计，每类最多列出最近 12 条或组，搜索仅匹配本页已收录的姓名与操作示例。</p>
    <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
      {matches.slice(0, limit).map(({ name, actions }) => {
        const example = actions.flatMap(a => a.details).find(d => term && d.toLowerCase().includes(term))
          ?? actions.find(a => a.section === 'uploads' || a.section === 'search')?.details[0]
        return <details key={name} className="group">
          <summary className="flex cursor-pointer list-none items-start gap-2 p-3 hover:bg-slate-50">
            <Icon name="right" className="mt-1 size-4 shrink-0 text-slate-500 group-open:rotate-90" />
            <div className="min-w-0 grow">
              <div className="flex flex-wrap items-center gap-2">
                <span className="mr-2 font-medium">{name}</span>
                {actions.map(a => <Badge key={a.text} tone={a.section === 'uploads' ? 'info' : 'neutral'}>{a.text}</Badge>)}
              </div>
              {example && <p className="mt-1 truncate text-sm text-slate-600 group-open:hidden">{example}</p>}
            </div>
          </summary>
          <div className="space-y-3 bg-slate-50 px-4 py-3 sm:pl-9">
            {actions.map(a => <div key={a.text} className="text-sm">
              <h4 className="font-medium text-slate-800">{a.text}</h4>
              <ul className="mt-1 space-y-1 leading-6 tabular-nums text-slate-600">
                {a.details.map((line, index) => <li key={index}>{line}</li>)}
              </ul>
            </div>)}
          </div>
        </details>
      })}
      {!matches.length && <p className="p-4 text-center text-sm text-slate-500">没有匹配的成员操作</p>}
    </div>
    {matches.length > pageSize && <div className="flex justify-center">
      <Button primary={false} onClick={() => setLimit(limit < matches.length ? limit + pageSize : pageSize)}>
        {limit < matches.length ? '查看更多成员（还有 ' + (matches.length - limit) + ' 人）' : '收起成员列表'}
      </Button>
    </div>}
  </section>
}
