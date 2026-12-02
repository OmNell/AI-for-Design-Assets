import type { ProjectRow } from '../api/catalog'

export function permanentLinkPath(url: string | null | undefined): string | undefined {
  if (!url) return
  return /^(?:https?:\/\/[^/?#]+)?(\/l\/[a-zA-Z0-9_-]+)$/.exec(url)?.[1]
}

export function projectOpenPath(project: Pick<ProjectRow, 'id' | 'link_url'>, permanentLinks: boolean): string {
  return (permanentLinks && permanentLinkPath(project.link_url)) || `/projects/${project.id}`
}
