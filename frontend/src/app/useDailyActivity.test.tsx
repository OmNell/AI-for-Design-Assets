// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { expect, it, vi } from 'vitest'
import { reportActivity } from '../api/activity'
import { useDailyActivity } from './useDailyActivity'

vi.mock('../api/activity', () => ({ reportActivity: vi.fn(() => Promise.resolve()) }))

function Visit({ route }: { route: string }) {
  useDailyActivity(37, route)
  return null
}

it('后台停留跨过北京时间零点后，回到前台才计入新的自然日', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  let visible = false
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visible ? 'visible' : 'hidden')
  const client = new QueryClient()
  const root = createRoot(document.createElement('div'))
  const navigate = async (route: string) => act(async () => {
    root.render(<QueryClientProvider client={client}><Visit route={route}/></QueryClientProvider>)
  })
  const show = async (state: boolean) => {
    visible = state
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  }
  try {
    vi.setSystemTime(new Date('2026-12-07T15:59:50Z'))
    await navigate('/')
    expect(reportActivity).not.toHaveBeenCalled()
    await show(true)
    await navigate('/projects')
    expect(reportActivity).toHaveBeenCalledTimes(1)
    await show(false)
    vi.setSystemTime(new Date('2026-12-07T16:01:00Z'))
    await navigate('/usage')
    expect(reportActivity).toHaveBeenCalledTimes(1)
    await show(true)
    expect(reportActivity).toHaveBeenCalledTimes(2)
  } finally {
    act(() => root.unmount()); client.clear(); visibility.mockRestore(); vi.unstubAllGlobals(); vi.useRealTimers()
  }
})
