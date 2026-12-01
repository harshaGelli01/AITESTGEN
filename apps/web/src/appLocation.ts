// Signed-in URLs, one space per module so a refresh (or a sign-in after the
// session expired) reopens the exact page:
//
//   /modules                      Workspace Selection (module picker)
//   /accessibility/:page          Accessibility Testing (AccessibilityModule owns :page)
//   /overview, /applications, /applications/new, /settings, /team, /teams, /my-team, /activity
//   /applications/:appId/:tab     Functional Testing, inside one application
//
// The run/report deep links (allureReportRoute.ts) are separate and win
// over these: `/applications/:id/test-runs/...` never parses here.

export type FunctionalView = 'overview' | 'home' | 'connect-app' | 'settings' | 'team' | 'teams' | 'myteam' | 'activity'

export type AppLocation =
  | { module: 'picker' }
  | { module: 'accessibility' }
  | { module: 'functional'; view: FunctionalView }
  | { module: 'functional'; applicationId: string; tab: string }

const VIEW_PATHS: Record<FunctionalView, string> = {
  overview: '/overview',
  home: '/applications',
  'connect-app': '/applications/new',
  settings: '/settings',
  team: '/team',
  teams: '/teams',
  myteam: '/my-team',
  activity: '/activity',
}

export const APP_TAB_KEYS = ['overview', 'journeys', 'explorer', 'scenarios', 'suite', 'runs', 'suites', 'record', 'schedules', 'export', 'settings']

/** Null for anything that isn't a signed-in page (`/`, `/signin`, `/product`, deep links, unknown). */
export function parseAppLocation(pathname: string): AppLocation | null {
  const path = pathname.replace(/\/+$/, '') || '/'
  if (path === '/modules') return { module: 'picker' }
  if (path === '/accessibility' || path.startsWith('/accessibility/')) return { module: 'accessibility' }
  for (const [view, p] of Object.entries(VIEW_PATHS)) {
    if (path === p) return { module: 'functional', view: view as FunctionalView }
  }
  const app = /^\/applications\/([^/]+)(?:\/([^/]+))?$/.exec(path)
  if (app && (!app[2] || APP_TAB_KEYS.includes(app[2]))) {
    return { module: 'functional', applicationId: decodeURIComponent(app[1]), tab: app[2] ?? 'overview' }
  }
  return null
}

export function functionalViewPath(view: FunctionalView): string {
  return VIEW_PATHS[view]
}

export function applicationTabPath(applicationId: string, tab: string): string {
  return `/applications/${encodeURIComponent(applicationId)}/${tab}`
}

/** Replace, not push: the URL tracks where you are for a refresh, without
 *  adding history entries the app's own Back/Forward handling doesn't cover. */
export function replacePath(path: string) {
  if (window.location.pathname !== path) window.history.replaceState({}, '', path)
}
