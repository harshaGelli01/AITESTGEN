import { useCallback, useEffect, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import {
  faArrowLeft,
  faArrowRight,
  faChartPie,
  faCheck,
  faChevronRight,
  faGear,
  faLayerGroup,
  faMagnifyingGlassChart,
  faPlus,
  faTriangleExclamation,
  type IconDefinition,
} from '@fortawesome/free-solid-svg-icons'
import { faCircle, faFileLines } from '@fortawesome/free-regular-svg-icons'
import { api, type AccessibilityApplicationRead, type UserRead } from '../../api'
import { replacePath } from '../../appLocation'
import { SITE_NAME } from '../../site'
import { AccountMenu } from '../AccountMenu'
import { VantageBrand } from '../Brand'
import { Toast } from '../Toast'
import { ModuleSwitcher } from '../shell/ModuleSwitcher'
import { AccessibilityApplicationDetail } from './AccessibilityApplicationDetail'
import { AppSettingsPage } from './AccessibilitySettings'
import { AccessibilityApplications } from './AccessibilityApplications'
import { AddAccessibilityApplication } from './AddAccessibilityApplication'
import type { TestingModule } from '../WorkspaceSelection'

// Accessibility Testing module (claude.ai/design "Accessibility Testing.dc.html").
// Applications are real (the module's own, /accessibility/applications).
// ponytail: there is no accessibility scanning backend yet, so the Overview
// shows its scan empty states (no scans, no issues, no score) and Scans,
// Issues, Reports and Settings are "coming soon" placeholders. Wire the
// metrics and Recent scans to real data, and build those pages, once scans
// exist in the API.
type Route = 'overview' | 'applications' | 'add-app' | 'app' | 'app-settings' | 'scans' | 'issues' | 'reports' | 'settings'

const ROUTES: Record<Route, { label: string; icon: IconDefinition; desc: string }> = {
  overview: { label: 'Overview', icon: faChartPie, desc: '' },
  applications: { label: 'Applications', icon: faLayerGroup, desc: 'Applications connected for accessibility scanning.' },
  'add-app': { label: 'Add Application', icon: faPlus, desc: '' },
  app: { label: 'Application', icon: faLayerGroup, desc: '' },
  'app-settings': { label: 'Settings', icon: faGear, desc: '' },
  scans: { label: 'Accessibility Scans', icon: faMagnifyingGlassChart, desc: 'Run history and scan configuration.' },
  issues: { label: 'Issues', icon: faTriangleExclamation, desc: 'Findings grouped by rule, severity and page.' },
  reports: { label: 'Reports', icon: faFileLines, desc: 'Shareable summaries for teams and stakeholders.' },
  settings: { label: 'Settings', icon: faGear, desc: 'Default standards, scan limits and notifications.' },
}
const MAIN_ROUTES: Route[] = ['overview', 'applications', 'scans', 'issues', 'reports']

// `/accessibility/:page` — this module's own URL space (appLocation.ts), so a
// refresh reopens the same page. Add Application lives under Applications.
const ADD_APP_PATH = '/accessibility/applications/new'

// One application's page: /accessibility/applications/:id, and its Settings.
const APP_PATH = /^\/accessibility\/applications\/([0-9a-f-]{36})$/i
const APP_SETTINGS_PATH = /^\/accessibility\/applications\/([0-9a-f-]{36})\/settings$/i
// Routes that belong to one application (they sit under Applications).
const APP_ROUTES: Route[] = ['add-app', 'app', 'app-settings']

function routeFromUrl(): Route {
  const path = window.location.pathname.replace(/\/+$/, '')
  if (path === ADD_APP_PATH) return 'add-app'
  if (APP_PATH.test(path)) return 'app'
  if (APP_SETTINGS_PATH.test(path)) return 'app-settings'
  const m = /^\/accessibility\/([a-z]+)$/.exec(path)
  return m && m[1] in ROUTES && !APP_ROUTES.includes(m[1] as Route) ? (m[1] as Route) : 'overview'
}

function appIdFromUrl(): string | null {
  const path = window.location.pathname.replace(/\/+$/, '')
  return APP_PATH.exec(path)?.[1] ?? APP_SETTINGS_PATH.exec(path)?.[1] ?? null
}

function routePath(route: Route, appId: string | null): string {
  if (route === 'app' && appId) return `/accessibility/applications/${appId}`
  if (route === 'app-settings' && appId) return `/accessibility/applications/${appId}/settings`
  return route === 'add-app' ? ADD_APP_PATH : `/accessibility/${APP_ROUTES.includes(route) ? 'applications' : route}`
}

const STANDARDS = [
  { name: 'WCAG 2.2', desc: 'Latest W3C guidelines, Level A and AA', isDefault: true },
  { name: 'WCAG 2.1', desc: 'Widely referenced W3C baseline' },
  { name: 'Section 508', desc: 'US federal ICT accessibility' },
  { name: 'EN 301 549', desc: 'European ICT accessibility requirements' },
  { name: 'ADA', desc: 'US civil rights law, commonly assessed against WCAG' },
]

const STEPS: { title: string; desc: string; cta?: string }[] = [
  { title: 'Connect an application', desc: 'Add the URL and sign-in details for the app you want to evaluate.' },
  { title: 'Select accessibility standards', desc: 'Choose WCAG 2.2, Section 508 or another reference standard.' },
  { title: 'Run an accessibility scan', desc: 'Scan pages and journeys for violations.', cta: 'Start a scan' },
  { title: 'Review findings and recommendations', desc: 'Prioritize issues and track fixes over time.' },
]

const SCAN_NOT_READY = "Scan setup isn't available yet."

function useWindowWidth(): number {
  const [w, setW] = useState(() => window.innerWidth)
  useEffect(() => {
    const onResize = () => setW(window.innerWidth)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])
  return w
}

const panel: React.CSSProperties = {
  borderRadius: 14,
  border: '1px solid var(--border-1)',
  background: 'var(--panel)',
  boxShadow: '0 1px 2px rgba(22,26,38,0.05)',
}

const eyebrow: React.CSSProperties = {
  fontSize: 11,
  fontWeight: 600,
  letterSpacing: '0.08em',
  textTransform: 'uppercase',
  color: 'var(--fg-4)',
}

const sectionLabel: React.CSSProperties = {
  fontSize: 10,
  fontWeight: 600,
  letterSpacing: '0.09em',
  textTransform: 'uppercase',
  color: 'var(--fg-5)',
}

const pageWrap: React.CSSProperties = {
  maxWidth: 1280,
  margin: '0 auto',
  padding: '28px clamp(16px, 3vw, 32px) 48px',
  display: 'flex',
  flexDirection: 'column',
  gap: 24,
}

const h1Style: React.CSSProperties = { margin: 0, fontSize: 26, fontWeight: 600, letterSpacing: '-0.022em', color: 'var(--fg)' }
const leadStyle: React.CSSProperties = { margin: 0, fontSize: 14.5, color: 'var(--fg-4)' }
const h2Style: React.CSSProperties = { margin: 0, fontSize: 16, fontWeight: 600, color: 'var(--fg)' }

function MetricIcon({ icon }: { icon: IconDefinition }) {
  return (
    <span aria-hidden="true" style={{ width: 30, height: 30, borderRadius: 8, background: 'var(--mod-soft)', color: 'var(--mod)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 12 }}>
      <FontAwesomeIcon icon={icon} />
    </span>
  )
}

function Metric({ label, icon, value, note }: { label: string; icon: IconDefinition; value: string; note: string }) {
  return (
    <div style={{ ...panel, padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <span style={eyebrow}>{label}</span>
        <MetricIcon icon={icon} />
      </div>
      <span style={{ fontSize: 32, fontWeight: 600, letterSpacing: '-0.03em', color: 'var(--fg)', lineHeight: 1 }}>{value}</span>
      <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>{note}</span>
    </div>
  )
}

function Overview({ contentWidth, hasApps, onGo, onNewScan }: { contentWidth: number; hasApps: boolean; onGo: (r: Route) => void; onNewScan: () => void }) {
  const metricCols = contentWidth >= 1040 ? 'repeat(4, minmax(0, 1fr))' : contentWidth >= 520 ? 'repeat(2, minmax(0, 1fr))' : 'minmax(0, 1fr)'
  const lowerCols = contentWidth >= 1000 ? 'minmax(0, 2fr) minmax(0, 1fr)' : 'minmax(0, 1fr)'
  // A saved application means steps 1 and 2 are done: standards are required to save one.
  const steps = STEPS.map((s, i) => ({ ...s, done: hasApps && i < 2 }))
  const doneCount = steps.filter((s) => s.done).length
  const nextIndex = steps.findIndex((s) => !s.done)

  return (
    <div style={pageWrap}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', justifyContent: 'space-between', gap: '16px 24px' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
          <h1 style={h1Style}>Accessibility Overview</h1>
          <p style={leadStyle}>Monitor, evaluate, and improve the accessibility of your digital experiences.</p>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
          <button
            type="button"
            className="a11y-btn-secondary"
            onClick={() => onGo('reports')}
            style={{ height: 38, display: 'inline-flex', alignItems: 'center', gap: 8, padding: '0 15px', borderRadius: 8, border: '1px solid var(--border-2)', background: 'var(--panel)', color: 'var(--fg-1)', fontFamily: 'inherit', fontSize: 13.5, fontWeight: 500, whiteSpace: 'nowrap', cursor: 'pointer' }}
          >
            <FontAwesomeIcon icon={faFileLines} aria-hidden="true" style={{ fontSize: 12, color: 'var(--fg-4)' }} />
            View Reports
          </button>
          <button
            type="button"
            className="a11y-btn-primary"
            onClick={onNewScan}
            style={{ height: 38, display: 'inline-flex', alignItems: 'center', gap: 8, padding: '0 16px', border: 0, borderRadius: 8, background: 'var(--accent)', color: '#fff', fontFamily: 'inherit', fontSize: 13.5, fontWeight: 600, whiteSpace: 'nowrap', cursor: 'pointer', boxShadow: 'var(--accent-glow)' }}
          >
            <FontAwesomeIcon icon={faPlus} aria-hidden="true" style={{ fontSize: 11 }} />
            New Accessibility Scan
          </button>
        </div>
      </div>

      <section aria-label="Summary" style={{ display: 'grid', gap: 14, gridTemplateColumns: metricCols }}>
        <Metric label="Total scans" icon={faMagnifyingGlassChart} value="0" note="No scans yet" />
        <Metric label="Applications scanned" icon={faLayerGroup} value="0" note="No applications scanned yet" />
        <div style={{ ...panel, padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <span style={eyebrow}>Issues identified</span>
            <MetricIcon icon={faTriangleExclamation} />
          </div>
          <span style={{ fontSize: 32, fontWeight: 600, letterSpacing: '-0.03em', color: 'var(--fg)', lineHeight: 1 }}>0</span>
          <span aria-hidden="true" style={{ display: 'flex', height: 6, borderRadius: 100, background: 'var(--track)' }} />
          <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>Issues appear here by severity after a scan</span>
        </div>
        <div style={{ ...panel, padding: '18px 20px', display: 'flex', alignItems: 'center', gap: 18 }}>
          <svg width="76" height="76" viewBox="0 0 36 36" role="img" aria-label="No accessibility score yet" style={{ flex: 'none' }}>
            <circle cx="18" cy="18" r="15.5" fill="none" stroke="var(--track)" strokeWidth="3.2" />
            <text x="18" y="21.2" textAnchor="middle" fontSize="9.5" fontWeight="600" fill="var(--fg-5)" fontFamily="Instrument Sans, sans-serif">
              —
            </text>
          </svg>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
            <span style={eyebrow}>Accessibility score</span>
            <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--fg)' }}>No score yet</span>
            <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>Run a scan to get a score</span>
          </div>
        </div>
      </section>

      <section aria-labelledby="std-title" style={{ ...panel, padding: 20, display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'baseline', justifyContent: 'space-between', gap: '6px 16px' }}>
          <h2 id="std-title" style={h2Style}>Accessibility standards</h2>
          <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>Findings are mapped to these standards for reference. Results support, but do not certify, compliance.</span>
        </div>
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 200px), 1fr))', gap: 10 }}>
          {STANDARDS.map((s) => (
            <li key={s.name} className="a11y-standard" style={{ padding: '14px 16px', borderRadius: 10, border: '1px solid var(--border-1)', background: 'var(--panel-2)', display: 'flex', flexDirection: 'column', gap: 6 }}>
              <span style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--fg)' }}>{s.name}</span>
                {s.isDefault && (
                  <span style={{ fontSize: 10.5, fontWeight: 600, padding: '2px 7px', borderRadius: 100, background: 'var(--mod-soft)', color: 'var(--mod)' }}>Default</span>
                )}
              </span>
              <span style={{ fontSize: 12.5, lineHeight: 1.45, color: 'var(--fg-4)' }}>{s.desc}</span>
            </li>
          ))}
        </ul>
      </section>

      <div style={{ display: 'grid', gap: 16, alignItems: 'start', gridTemplateColumns: lowerCols }}>
        <section aria-labelledby="recent-title" style={{ ...panel, minWidth: 0, overflow: 'hidden' }}>
          <div style={{ padding: '16px 20px', borderBottom: '1px solid var(--line)' }}>
            <h2 id="recent-title" style={h2Style}>Recent scans</h2>
          </div>
          <div style={{ padding: '44px 24px', display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: 8 }}>
            <span aria-hidden="true" style={{ width: 44, height: 44, borderRadius: 12, background: 'var(--mod-soft)', color: 'var(--mod)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 16 }}>
              <FontAwesomeIcon icon={faMagnifyingGlassChart} />
            </span>
            <span style={{ fontSize: 14.5, fontWeight: 600, color: 'var(--fg)' }}>No scans yet</span>
            <span style={{ fontSize: 13, color: 'var(--fg-4)' }}>Scans you run will show up here with their status and issue count.</span>
          </div>
        </section>

        <section
          aria-labelledby="gs-title"
          style={{ ...panel, minWidth: 0, padding: 20, background: 'linear-gradient(180deg, var(--mod-soft), var(--panel) 46%)', display: 'flex', flexDirection: 'column', gap: 16 }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <h2 id="gs-title" style={h2Style}>Getting started</h2>
            <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>
              {doneCount} of {steps.length} complete
            </span>
          </div>
          <ol style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column' }}>
            {steps.map((s, i) => {
              const isNext = i === nextIndex
              return (
                <li key={s.title} style={{ display: 'grid', gridTemplateColumns: '28px minmax(0, 1fr)', gap: 12, padding: '10px 0' }}>
                  <span
                    aria-hidden="true"
                    style={{
                      width: 28,
                      height: 28,
                      borderRadius: 100,
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: 10,
                      ...(s.done
                        ? { background: 'var(--accent)', color: '#fff' }
                        : isNext
                          ? { background: 'var(--panel)', border: '1.5px solid var(--accent)', color: 'var(--accent)' }
                          : { background: 'var(--panel)', border: '1.5px solid var(--border-2)', color: 'var(--fg-5)' }),
                    }}
                  >
                    <FontAwesomeIcon icon={s.done ? faCheck : isNext ? faArrowRight : faCircle} />
                  </span>
                  <span style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                    <span
                      style={{
                        fontSize: 14,
                        fontWeight: 600,
                        color: s.done ? 'var(--fg-3)' : 'var(--fg)',
                        textDecoration: s.done ? 'line-through' : undefined,
                        textDecorationColor: 'var(--border-3)',
                      }}
                    >
                      {s.title}
                    </span>
                    <span style={{ fontSize: 12.5, lineHeight: 1.45, color: 'var(--fg-4)' }}>{s.desc}</span>
                    {isNext && s.cta && (
                      <button
                        type="button"
                        onClick={onNewScan}
                        className="menu-item"
                        style={{ alignSelf: 'flex-start', marginTop: 6, height: 30, padding: '0 12px', borderRadius: 7, border: '1px solid var(--accent)', background: 'var(--panel)', color: 'var(--accent)', fontFamily: 'inherit', fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}
                      >
                        {s.cta}
                      </button>
                    )}
                  </span>
                </li>
              )
            })}
          </ol>
        </section>
      </div>
    </div>
  )
}

function ComingSoon({ route, onBack }: { route: Route; onBack: () => void }) {
  const r = ROUTES[route]
  return (
    <div style={pageWrap}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <h1 style={h1Style}>{r.label}</h1>
        <p style={leadStyle}>{r.desc}</p>
      </div>
      <div style={{ padding: '56px 24px', borderRadius: 14, border: '1px dashed var(--border-2)', background: 'var(--panel)', display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: 12 }}>
        <span aria-hidden="true" style={{ width: 52, height: 52, borderRadius: 14, background: 'var(--mod-soft)', color: 'var(--mod)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 20 }}>
          <FontAwesomeIcon icon={r.icon} />
        </span>
        <span style={{ fontSize: 16, fontWeight: 600, color: 'var(--fg)' }}>{r.label} is coming soon</span>
        <span style={{ maxWidth: 440, fontSize: 13.5, lineHeight: 1.55, color: 'var(--fg-4)' }}>This part of Accessibility Testing isn't available yet.</span>
        <button
          type="button"
          className="a11y-btn-secondary"
          onClick={onBack}
          style={{ marginTop: 6, height: 36, display: 'inline-flex', alignItems: 'center', gap: 8, padding: '0 14px', borderRadius: 8, border: '1px solid var(--border-2)', background: 'var(--panel)', fontFamily: 'inherit', fontSize: 13, fontWeight: 500, color: 'var(--fg-1)', cursor: 'pointer' }}
        >
          <FontAwesomeIcon icon={faArrowLeft} aria-hidden="true" style={{ fontSize: 11 }} />
          Back to Overview
        </button>
      </div>
    </div>
  )
}

export function AccessibilityModule({
  user,
  onSelectModule,
  onLogout,
}: {
  user: UserRead
  onSelectModule: (module: TestingModule | 'picker') => void
  onLogout: () => void
}) {
  const [route, setRoute] = useState<Route>(routeFromUrl)
  const [appId, setAppId] = useState<string | null>(appIdFromUrl)
  const [appName, setAppName] = useState<string | null>(null)
  useEffect(() => {
    replacePath(routePath(route, appId))
  }, [route, appId])
  const [toast, setToast] = useState<{ message: string; kind: 'info' | 'success' | 'error' } | null>(null)
  const [apps, setApps] = useState<AccessibilityApplicationRead[] | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  // Same as Functional Testing: anyone signed in can add an application; it lands
  // in the workspace chosen in the account menu, with them as its admin.
  const canAdd = true
  const width = useWindowWidth()
  const wide = width >= 1000
  const contentWidth = Math.min(1280, width - (wide ? 248 : 72)) - 64

  useEffect(() => {
    document.title = `${SITE_NAME} · Accessibility Testing`
    return () => {
      document.title = SITE_NAME
    }
  }, [])

  const loadApps = useCallback(() => {
    setLoadFailed(false)
    api
      .listAccessibilityApplications()
      .then(setApps)
      .catch(() => setLoadFailed(true))
  }, [])
  useEffect(loadApps, [loadApps])

  function handleSaved(app: AccessibilityApplicationRead) {
    setApps((current) => [app, ...(current ?? []).filter((a) => a.id !== app.id)])
    setLoadFailed(false)
    // Straight to its page, where page discovery's progress shows.
    openApp(app)
    setToast({ message: `Added ${app.name}`, kind: 'success' })
  }

  function openApp(app: AccessibilityApplicationRead) {
    setAppId(app.id)
    setAppName(app.name)
    setRoute('app')
  }

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(null), 3000)
    return () => clearTimeout(t)
  }, [toast])

  // "Accessibility Testing" > page; Add Application sits under Applications.
  const crumbs: Route[] =
    route === 'overview'
      ? ['overview']
      : route === 'app-settings'
        ? ['overview', 'applications', 'app', 'app-settings']
        : route === 'add-app' || route === 'app'
          ? ['overview', 'applications', route]
          : ['overview', route]
  const crumbLabel = (c: Route) => (c === 'app' ? (appName ?? ROUTES.app.label) : ROUTES[c].label)

  const navItem = (key: Route) => {
    const r = ROUTES[key]
    return (
      <button
        key={key}
        type="button"
        className="a11y-nav-item"
        aria-current={route === key || (key === 'applications' && APP_ROUTES.includes(route)) ? 'page' : undefined}
        title={r.label}
        onClick={() => setRoute(key)}
        style={wide ? undefined : { justifyContent: 'center' }}
      >
        <FontAwesomeIcon icon={r.icon} aria-hidden="true" style={{ width: 16, fontSize: 13, textAlign: 'center' }} />
        {wide ? <span style={{ flex: 1, whiteSpace: 'nowrap' }}>{r.label}</span> : <span className="sr-only">{r.label}</span>}
      </button>
    )
  }

  return (
    <div style={{ display: 'flex', height: '100vh', overflow: 'hidden', background: 'var(--bg)', color: 'var(--fg-2)' }}>
      <nav
        aria-label="Accessibility Testing"
        style={{ width: wide ? 248 : 72, flex: 'none', background: 'var(--bg-2)', borderRight: '1px solid var(--line)', display: 'flex', flexDirection: 'column', transition: 'width .2s' }}
      >
        <div style={{ height: 60, flex: 'none', display: 'flex', alignItems: 'center', padding: '0 18px', borderBottom: '1px solid var(--line)', overflow: 'hidden' }}>
          {/* Collapsed: clip the wordmark, leaving just the double-chevron mark. */}
          <span style={{ display: 'inline-flex', width: wide ? undefined : 26, overflow: 'hidden', flex: 'none' }}>
            <VantageBrand markSize={22} />
          </span>
        </div>

        <ModuleSwitcher current="accessibility" wide={wide} onSelect={onSelectModule} />

        <div style={{ padding: '6px 10px 14px', display: 'flex', flexDirection: 'column', gap: 1, overflowY: 'auto', flex: 1 }}>
          {wide && <span style={{ ...sectionLabel, padding: '10px 10px 5px' }}>Accessibility</span>}
          {MAIN_ROUTES.map(navItem)}
          {wide && <span style={{ ...sectionLabel, padding: '16px 10px 5px' }}>Configuration</span>}
          {navItem('settings')}
        </div>
      </nav>

      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        <header style={{ height: 60, flex: 'none', background: 'var(--bg-2)', borderBottom: '1px solid var(--line)', display: 'flex', alignItems: 'center', gap: 14, padding: '0 24px' }}>
          <nav aria-label="Breadcrumb" style={{ flex: 1, minWidth: 0, display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, color: 'var(--fg-4)', whiteSpace: 'nowrap', overflow: 'hidden' }}>
            {crumbs.map((c, i) =>
              i < crumbs.length - 1 ? (
                <span key={c} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <button type="button" className="a11y-crumb" onClick={() => setRoute(c)} style={{ padding: 0, border: 0, background: 'none', fontFamily: 'inherit', fontSize: 13, color: 'var(--fg-4)', cursor: 'pointer' }}>
                    {c === 'overview' ? 'Accessibility Testing' : crumbLabel(c)}
                  </button>
                  <FontAwesomeIcon icon={faChevronRight} aria-hidden="true" style={{ fontSize: 9 }} />
                </span>
              ) : (
                <span key={c} aria-current="page" style={{ color: 'var(--fg-1)', fontWeight: 500 }}>
                  {c === 'overview' && crumbs.length === 1 ? 'Accessibility Testing' : crumbLabel(c)}
                </span>
              ),
            )}
          </nav>
          {canAdd && (
            <>
              <button
                type="button"
                className="a11y-btn-primary"
                onClick={() => setRoute('add-app')}
                style={{ display: 'inline-flex', alignItems: 'center', gap: 8, height: 34, padding: '0 14px', border: 0, borderRadius: 8, background: 'var(--accent)', color: '#fff', fontFamily: 'inherit', fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap', cursor: 'pointer' }}
              >
                <FontAwesomeIcon icon={faPlus} aria-hidden="true" style={{ fontSize: 11 }} />
                Add application
              </button>
              <span aria-hidden="true" style={{ width: 1, height: 22, background: 'var(--border-1)', flex: 'none' }} />
            </>
          )}
          <AccountMenu user={user} onLogout={onLogout} />
        </header>

        <main style={{ flex: 1, minHeight: 0, overflowY: 'auto' }}>
          {route === 'overview' ? (
            <Overview
              contentWidth={contentWidth}
              hasApps={!!apps?.length}
              onGo={setRoute}
              onNewScan={() => setToast({ message: SCAN_NOT_READY, kind: 'info' })}
            />
          ) : route === 'add-app' && canAdd ? (
            <AddAccessibilityApplication contentWidth={contentWidth} onCancel={() => setRoute('applications')} onSaved={handleSaved} />
          ) : route === 'app' && appId ? (
            <AccessibilityApplicationDetail
              key={appId}
              appId={appId}
              onBack={() => {
                setRoute('applications')
                loadApps()
              }}
              onLoaded={(app) => setAppName(app.name)}
              onOpenSettings={() => setRoute('app-settings')}
            />
          ) : route === 'app-settings' && appId ? (
            <AppSettingsPage
              key={appId}
              appId={appId}
              onLoaded={(app) => setAppName(app.name)}
              onFindPages={async () => {
                await api.findAccessibilityPages(appId)
                setRoute('app')
              }}
            />
          ) : route === 'applications' || APP_ROUTES.includes(route) ? (
            <AccessibilityApplications apps={apps} loadFailed={loadFailed} contentWidth={contentWidth} canAdd={canAdd} onAdd={() => setRoute('add-app')} onRetry={loadApps} onChanged={loadApps} onOpen={openApp} />
          ) : (
            <ComingSoon route={route} onBack={() => setRoute('overview')} />
          )}
        </main>
      </div>

      {toast && <Toast message={toast.message} kind={toast.kind} onDismiss={() => setToast(null)} />}
    </div>
  )
}
