import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { reportActivity } from '../api/activity'

const businessDate = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' })

/** 只有前台业务导航和实际输入才上报；长期开着的闲置标签页不产生新一天的活跃。 */
export function useDailyActivity(userId: number, pathname: string) {
  const queryClient = useQueryClient()
  const last = useRef({ key: '', retryAfter: 0, pending: '' })
  useEffect(() => {
    function visit() {
      if (document.visibilityState !== 'visible') return
      const now = Date.now()
      const key = userId + '/' + businessDate.format(now)
      const tracker = last.current
      if (tracker.key === key || tracker.pending === key || now < tracker.retryAfter) return
      tracker.pending = key
      void reportActivity().then(() => {
        tracker.key = key
        void queryClient.invalidateQueries({ queryKey: ['usage-dashboard'] })
      }, () => {
        tracker.retryAfter = Date.now() + 5_000
      }).finally(() => { if (tracker.pending === key) tracker.pending = '' })
    }
    function interact(event: Event) { if (event.isTrusted) visit() }
    visit()
    document.addEventListener('visibilitychange', visit)
    document.addEventListener('pointerdown', interact, { capture: true, passive: true })
    document.addEventListener('keydown', interact, true)
    document.addEventListener('wheel', interact, { capture: true, passive: true })
    return () => {
      document.removeEventListener('visibilitychange', visit)
      document.removeEventListener('pointerdown', interact, true)
      document.removeEventListener('keydown', interact, true)
      document.removeEventListener('wheel', interact, true)
    }
  }, [userId, pathname, queryClient])
}
