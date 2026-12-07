// @vitest-environment jsdom
import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter, Route, Routes } from 'react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { RemixPage } from './RemixPage'
import { RemixEntry, RemixProductImages } from '../components/remix/RemixEntry'
import { FeatureAvailability } from '../components/FeatureVisibility'
import { sendMessage, type Remix } from '../api/remix'

let root: Root
let host: HTMLElement
let client: QueryClient
const empty: Remix = {id:23,product_id:2,file_id:19,revision:1,updated_at:'2026-11-20T08:00:00Z',
  source:{product_name:'磁带音箱',file_name:'侧面细节.png',description:'已入库',description_source:'入库资料',tags:[]},image_egress_allowed:false,model_mode:'dev', observation:'',
  plan:{reference_mode:'edit',goal:'调整配色',keep:'保留按键',change:'只改外壳',avoid:'不用金色',visual:'',output:'',audience:'',scene:'',questions:'',color:''},
  sources:{},confirmed_revision:null,pending_message:false,message_error:null,runs:[],
  messages:[{id:1,role:'assistant',content:'请选择方向',options:['哑光银','红色外壳'],questions:[]}]}
const requestLog: {url: string; body?: Record<string,unknown>}[] = []
type Reply = (url: string, body: Record<string,unknown>) => unknown
function respond(reply: Reply) {
  vi.stubGlobal('fetch',vi.fn(async (url: string, init: RequestInit = {}) => {
    const body = JSON.parse(String(init.body ?? '{}'))
    requestLog.push({url,body})
    if (url.includes('preview')) return new Response(new Blob(['image']))
    const value = reply(url,body)
    if (value instanceof Response) return value
    return new Response(JSON.stringify(value))
  }))
}
function mount(path: string, children?: ReactNode) {
  act(() => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>
    <FeatureAvailability.Provider value={{}}><Routes>
      <Route path="/products/:id" element={children}/><Route path="/remix/:id" element={<RemixPage/>}/>
    </Routes></FeatureAvailability.Provider></MemoryRouter></QueryClientProvider>))
}
const button = (label: string) => [...host.querySelectorAll('button')].find(b => b.textContent === label)
async function wait(fn: () => boolean) {
  for (let i = 0; i < 140; i++) {
    await act(async () => {await new Promise(r => setTimeout(r,10))})
    if (fn()) return
  }
  throw new Error(host.textContent ?? '未显示预期内容')
}
beforeEach(() => {
  sessionStorage.clear()
  requestLog.length = 0
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true)
  vi.stubGlobal('URL',Object.assign(class extends URL {},{createObjectURL:()=> 'blob:image',revokeObjectURL:()=>undefined}))
  host=document.createElement('div');document.body.append(host)
  root=createRoot(host)
  client=new QueryClient({defaultOptions:{queries:{retry:false}}})
})
afterEach(() => {act(() => root.unmount());host.remove();client.clear();vi.unstubAllGlobals()})

it('从实际选中的项目细节图创建会话并使用绑定预览，缺少观察时如实显示',async () => {
  respond(url => {
    if (url.endsWith('/images')) return [{id:8,name:'主图.png'},{id:19,name:'侧面细节.png'}]
    if (url.includes('?product_id')) return []
    return empty
  })
  mount('/products/2',<RemixProductImages product={2} main={8} name="磁带音箱"/>)
  await wait(() => !!button('基于此图二创'))
  act(() => {const select=host.querySelector('select')!;select.value='19';select.dispatchEvent(new Event('change',{bubbles:true}))})
  act(() => button('基于此图二创')!.click())
  await wait(() => host.textContent!.includes('本次 AI 未读取原图'))
  expect(requestLog.find(r => r.url === '/api/remix/sessions')?.body).toMatchObject({product_id:2,file_id:19})
  expect(requestLog.some(r => r.url === '/api/remix/sessions/23/preview')).toBe(true)
  expect(requestLog.some(r => r.url.includes('/thumbs/'))).toBe(false)
  expect(host.textContent).toContain('图片外发已关闭')
  expect(host.textContent).toContain('开发模式，未连接真实模型')
  expect(button('下载原图')).toBeDefined()
  expect(button('导出二创包')).toBeUndefined()
})

it('切换图片时忽略上张图尚未返回的会话查询', async () => {
  let finish!: (value: Response) => void
  const fetcher = vi.fn(() => new Promise<Response>(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetcher)
  mount('/products/2', <RemixEntry product={2} file={19} />)
  act(() => button('基于此图二创')!.click())
  expect(fetcher).toHaveBeenCalledTimes(1)
  mount('/products/2', <RemixEntry product={2} file={8} />)
  await act(async () => finish(new Response('[]')))
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(button('基于此图二创')?.disabled).toBe(false)
})

it('组合两个设计方向后仅发送选定的提议，确认后创建一次任务并恢复通过状态',async () => {
  let state=structuredClone(empty)
  state.model_mode='prod'
  respond((url,body) => {
    if (url.endsWith('/messages')) state={...state,revision:2,messages:[...state.messages,{id:2,role:'user',content:String(body.text),options:[],questions:[]}]}
    if (url.endsWith('/confirm')) state={...state,confirmed_revision:2}
    if (url.endsWith('/runs')) state={...state,runs:[{id:9,revision:2,status:'ready',prompt:'只调整外壳',issues:[],error:null,revisions:1,calls:4}]}
    return state
  })
  mount('/remix/23')
  await wait(() => !!button('发送'))
  expect(host.textContent).toContain('调用已配置的百炼模型')
  act(() => host.querySelectorAll<HTMLInputElement>('input[type=checkbox]').forEach(el => el.click()))
  act(() => button('发送')!.click())
  await wait(() => host.textContent!.includes('采用方向：哑光银；红色外壳'))
  act(() => button('确认方案并生成')!.click())
  await wait(() => !!button('复制提示词'))
  expect(requestLog.filter(r=>r.url.endsWith('/runs')).map(r=>r.body)).toEqual([expect.objectContaining({expected_revision:2})])
  expect(host.textContent).toContain('已按方案检查')
  expect(button('导出二创包')).toBeDefined()
})

it('评审等待业务决定时展示具体问题，引导用户改方案后再确认',async () => {
  respond(() => ({...empty,confirmed_revision:1,runs:[{id:1,revision:1,status:'needs_user',prompt:'候选',
    issues:[{field:'keep',problem:'轮廓要求冲突',fix:'请选择一种轮廓'}],calls:2,revisions:0,error:null}]}))
  mount('/remix/23')
  await wait(() => host.textContent!.includes('请选择一种轮廓'))
  expect(host.textContent).toContain('回答评审问题')
  expect(button('发送')).toBeDefined()
  expect(button('重试生成')).toBeUndefined()
})

it('过期历史可查看，原图仍可下载，过期提示词不可复制或打包',async () => {
  respond(() => ({...empty,revision:2,runs:[{id:1,revision:1,status:'stale',issues:[],prompt:'旧稿',calls:2,revisions:0,error:null}]}))
  mount('/remix/23')
  await wait(() => host.textContent!.includes('历史提示词'))
  expect(host.textContent).toContain('已过期')
  expect(button('复制提示词')).toBeUndefined()
  expect(button('导出二创包')).toBeUndefined()
  expect(button('下载原图')).toBeDefined()
})

it('自动保存只提交改动字段，冲突时保留输入并提供载入最新版本',async () => {
  let latest=structuredClone(empty)
  respond((url) => {
    if (url.endsWith('/plan')) {
      latest={...latest,revision:2,plan:{...latest.plan,color:'红色'}}
      return new Response(JSON.stringify({message:'其他页面已更新方案',code:'conflict'}),{status:409})
    }
    return latest
  })
  mount('/remix/23')
  await wait(() => !!button('发送'))
  const input=[...host.querySelectorAll('label')].find(l=>l.textContent==='配色')!.querySelector('textarea')!
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')!.set!.call(input,'红银')
    input.dispatchEvent(new Event('input',{bubbles:true}))
  })
  expect(button('确认方案并生成')?.disabled).toBe(true)
  await wait(() => !!button('放弃本页修改并载入最新版'))
  expect(requestLog.find(r=>r.url.endsWith('/plan'))?.body).toMatchObject({expected_revision:1,changes:{color:'红银'}})
  expect(input.value).toBe('红银')
  act(() => button('放弃本页修改并载入最新版')!.click())
  expect(input.value).toBe('红色')
})

it('同一轮请求丢失回执时复用幂等键，已知失败后重新尝试使用新键',async () => {
  let count=0
  respond(() => {
    if (++count === 1) throw new TypeError('network')
    if (count === 2) return new Response(JSON.stringify({code:'remix_attempt_failed',message:'上次失败'}),{status:503})
    return empty
  })
  await expect(sendMessage(23,1,'改为红银')).rejects.toThrow()
  await expect(sendMessage(23,1,'改为红银')).rejects.toThrow()
  await sendMessage(23,1,'改为红银')
  expect(requestLog[0].body?.request_id).toBe(requestLog[1].body?.request_id)
  expect(requestLog[2].body?.request_id).not.toBe(requestLog[1].body?.request_id)
})

it('同一张图已有会话时可以直接继续，打开已有方向不创建新会话',async () => {
  HTMLDialogElement.prototype.showModal = function () {this.open=true}
  HTMLDialogElement.prototype.close = function () {this.open=false}
  respond(url => {
    if (url.endsWith('/images')) return [{id:19,name:'侧面细节.png'}]
    if (url.includes('?product_id')) return [empty]
    return empty
  })
  mount('/products/2',<RemixProductImages product={2} main={19} name="磁带音箱"/>)
  await wait(() => !!button('基于此图二创'))
  act(() => button('基于此图二创')!.click())
  await wait(() => !!document.querySelector('dialog a'))
  expect(document.querySelector('dialog')?.textContent).toContain('新建二创方向')
  act(() => document.querySelector<HTMLAnchorElement>('dialog a')!.click())
  await wait(() => host.textContent!.includes('本次 AI 未读取原图'))
  expect(requestLog.filter(r => r.url==='/api/remix/sessions')).toHaveLength(0)
})

it('打开已通过的会话可以恢复提示词，复制前发现方案已更新时不操作剪贴板',async () => {
  const clipboard=vi.fn()
  const descriptor=Object.getOwnPropertyDescriptor(navigator,'clipboard')
  Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:clipboard}})
  try {
    respond(url => url.endsWith('/result') ? new Response(JSON.stringify({code:'conflict',message:'当前版本尚未通过检查或已过期'}),{status:409}) :
      {...empty,confirmed_revision:1,runs:[{id:1,revision:1,status:'ready',issues:[],prompt:'保留按键布局',calls:2,revisions:0,error:null}]})
    mount('/remix/23')
    await wait(() => !!button('复制提示词'))
    expect(host.querySelector<HTMLTextAreaElement>('textarea[aria-label="当前生图提示词"]')?.readOnly).toBe(true)
    act(() => button('复制提示词')!.click())
    await wait(() => host.textContent!.includes('当前版本尚未通过检查或已过期'))
    expect(clipboard).not.toHaveBeenCalled()
  } finally {
    if (descriptor) Object.defineProperty(navigator,'clipboard',descriptor)
    else Reflect.deleteProperty(navigator,'clipboard')
  }
})
