const paths = {
  help: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4.2 2.75c-1.05.5-1.2 1.1-1.2 2.25m0 3v.1',
  video: 'M3 5h18v14H3zM10 9l5 3-5 3z',
  shield: 'M12 3 4 6v5c0 5 4 8 8 10 4-2 8-5 8-10V6zM12 8v4m0 3v.2',
  refresh: 'M20 10a8 8 0 0 0-14-4L3 9m0-5v5h5m-4 5a8 8 0 0 0 14 4l3-3m0 5v-5h-5',
  chart: 'M4 4v16h16M8 16v-4m5 4V6m5 10V9',
  flag: 'M5 21V4c5-4 9 4 15 0v10c-6 4-10-4-15 0',

  remix: 'm13 6 5 5M4 20l5-1L21 7a2 2 0 0 0-4-4L5 15z',
  brand: 'M4 10h16v10H4z M3 4h18v5H3z M9 14h6',
  home: 'm3 10 9-7 9 7v10h-6v-6H9v6H3z',
  folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  hierarchy: 'M9 3h6v5H9zM2 16h6v5H2zm14 0h6v5h-6zM12 8v4m-7 4v-4h14v4',
  plus: 'M12 5v14M5 12h14',
  trash: 'M3 6h18M9 6V3h6v3M5 6l1 13a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-13M10 10v7m4-7v7',
  building: 'M2 21h20M4 21V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v17m0-13h4v13M8 7h1m3 0h1m-5 4h1m3 0h1M9 21v-6h3v6',
  pencil: 'M4 16 16 4a2.83 2.83 0 0 1 4 4L8 20l-5 1zM14 6l4 4',
  upload: 'M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4',
  inbox: 'M4 5h16l2 10v4H2v-4zm-2 10h6l2 2h4l2-2h6',
  check: 'm5 12 4 4L19 6',
  search: 'M15.5 15.5 21 21m-3-11a7 7 0 1 1-14 0 7 7 0 0 1 14 0',
  settings: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zm0-5v2m0 14v2M3 12h2m14 0h2M5.6 5.6 7 7m10 10 1.4 1.4m0-12.8L17 7M7 17l-1.4 1.4',
  logout: 'M10 4H4v16h6m4-4 4-4-4-4m-5 4h10',
  right: 'm9 6 6 6-6 6',
  down: 'm6 9 6 6 6-6',
  close: 'm6 6 12 12M18 6 6 18',
  panel: 'M3 5h18v14H3zm11 0v14',
  file: 'M6 3h8l4 4v14H6zm8 0v5h4M9 12h6m-6 4h6',
  image: 'M3 4h18v16H3zm0 12 5-5 4 4 3-3 6 6M16 8h.01',
  list: 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01',
  grid: 'M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h6v6h-6z',
  progress: 'M20 12a8 8 0 1 1-8-8',
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zm-9-5v5l3 2',
  users: 'M16 20v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2m13-6a4 4 0 0 1 3 4v2M14 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  activity: 'M3 12h4l3-7 4 14 3-7h4',
  download: 'M12 4v12m-5-5 5 5 5-5M4 17v3h16v-3',
}
export type IconName = keyof typeof paths
export function Icon({ name, className = '' }: { name: IconName; className?: string }) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round"
    strokeLinejoin="round" className={`size-4 shrink-0 ${className}`}><path d={paths[name]} /></svg>
}
