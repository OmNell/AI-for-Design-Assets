import { createContext, useCallback, useContext, type PropsWithChildren } from 'react'

export const FeatureAvailability = createContext<Record<string, string> | undefined>(undefined)

export function useFeatureVisibility() {
  const paused = useContext(FeatureAvailability)
  return useCallback((key: string, business = true) =>
    !paused?.[key] && (!business || !paused?.['workbench.business_access']), [paused])
}

export function UnderConstruction({ children }: PropsWithChildren) {
  return <p role="status" className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
    正在建设中{children && <> · {children}</>}
  </p>
}
