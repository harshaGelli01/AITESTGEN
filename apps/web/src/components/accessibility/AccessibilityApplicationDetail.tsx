import { useCallback, useEffect, useRef, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowLeft, faChevronRight, faGear, faRotateRight } from '@fortawesome/free-solid-svg-icons'
import {
  ApiError,
  api,
  type AccessibilityApplicationRead,
  type AccessibilityDiscoveryRead,
  type AccessibilityPageRead,
} from '../../api'
import { BouncingDots, LoadingDots } from '../LoadingDots'
import { StatusPill } from '../StatusPill'

// An accessibility application's page: what it is, and the pages a scan will
// check — found by page discovery (sitemap + links over HTTP, a browser for
// pages built with JavaScript, signing in first when the app needs it),
// trimmed by the user. Polls while a discovery runs, like Functional
// Testing's discovery.

const POLL_MS = 3000

const panel: React.CSSProperties = {
  borderRadius: 14,
  border: '1px solid var(--border-1)',
  background: 'var(--panel)',
  boxShadow: '0 1px 2px rgba(22,26,38,0.05)',
}
const secondaryButton: React.CSSProperties = {
  height: 34,
  display: 'inline-flex',
  alignItems: 'center',
  gap: 8,
  padding: '0 14px',
  borderRadius: 8,
  border: '1px solid var(--border-2)',
  background: 'var(--panel)',
  fontFamily: 'inherit',
  fontSize: 13,
  fontWeight: 500,
  color: 'var(--fg-1)',
  cursor: 'pointer',
  whiteSpace: 'nowrap',
}
const primaryButton: React.CSSProperties = {
  ...secondaryButton,
  border: 0,
  background: 'var(--accent)',
  color: '#fff',
  fontWeight: 600,
}

const SOURCE_LABEL: Record<string, string> = { start: 'Start page', sitemap: 'Sitemap', link: 'Link', menu: 'Menu', added: 'Added by you' }

const FAILURE_TEXT: Record<string, string> = {
  start_blocked: "The application's address isn't allowed (it's outside the approved domains or on a blocked network).",
  unreachable: "The application didn't respond, so no pages could be found.",
  worker_unavailable: "Page discovery isn't running right now. Try again shortly.",
  error: 'Something went wrong while finding pages. Try again.',
}

function pathOf(url: string): string {
  try {
    const u = new URL(url)
    return u.pathname + u.search
  } catch {
    return url
  }
}

function Tag({ children, title, tone }: { children: React.ReactNode; title?: string; tone: 'warn' | 'bad' | 'neutral' }) {
  const color = tone === 'warn' ? 'var(--warn)' : tone === 'bad' ? 'var(--bad)' : 'var(--fg-3)'
  return (
    <span title={title} style={{ fontSize: 11.5, fontWeight: 600, padding: '2px 8px', borderRadius: 100, whiteSpace: 'nowrap', color, background: tone === 'neutral' ? 'var(--chip)' : `color-mix(in srgb, ${color} 12%, transparent)` }}>
      {children}
    </span>
  )
}

function PageRow({
  page,
  canEdit,
  busy,
  onToggle,
}: {
  page: AccessibilityPageRead
  canEdit: boolean
  busy: boolean
  onToggle: (page: AccessibilityPageRead) => void
}) {
  // Explored in the browser: no longer a gap, so no warning tag.
  const rendered = page.browser_status === 'rendered'
  const needsBrowser =
    !rendered && (page.strategy_decision === 'BROWSER_REQUIRED' || page.strategy_decision === 'BROWSER_RECOMMENDED')
  const behindSignIn = !rendered && page.strategy_reason_code === 'sign_in_required'
  return (
    <li style={{ display: 'flex', alignItems: 'center', gap: 14, padding: '11px 18px', borderTop: '1px solid var(--line)' }}>
      <span style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 3 }}>
        <span title={page.url} style={{ fontSize: 13, fontFamily: 'var(--font-mono)', color: 'var(--fg-1)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {pathOf(page.url)}
        </span>
        <span style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--fg-4)' }}>
          {page.title && <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 360 }}>{page.title}</span>}
          {page.sources.map((s) => (
            <Tag key={s} tone="neutral">{SOURCE_LABEL[s] ?? s}</Tag>
          ))}
          {rendered && <Tag tone="neutral">Opened in a browser</Tag>}
          {behindSignIn ? (
            <Tag tone="warn" title={page.strategy_reason ?? undefined}>Behind sign-in</Tag>
          ) : needsBrowser ? (
            <Tag tone="warn" title={page.strategy_reason ?? undefined}>Needs a browser</Tag>
          ) : null}
          {page.visit_status === 'failed' && <Tag tone="bad" title={page.fetch_error ?? undefined}>{page.strategy_reason ?? "Couldn't be loaded"}</Tag>}
        </span>
      </span>
      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--fg-3)', cursor: canEdit ? 'pointer' : 'default' }}>
        <input
          type="checkbox"
          checked={page.included}
          disabled={!canEdit || busy}
          onChange={() => onToggle(page)}
          aria-label={`Include ${pathOf(page.url)} in scans`}
        />
        Include
      </label>
    </li>
  )
}

// Pages sharing one URL pattern (/orders/{id}) fold into one row when there's more than one.
function PageGroups({ pages, ...rest }: { pages: AccessibilityPageRead[]; canEdit: boolean; busyId: string | null; onToggle: (p: AccessibilityPageRead) => void }) {
  const groups = new Map<string, AccessibilityPageRead[]>()
  for (const page of pages) groups.set(page.url_pattern, [...(groups.get(page.url_pattern) ?? []), page])
  return (
    <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
      {[...groups.entries()].map(([pattern, members]) =>
        members.length === 1 ? (
          <PageRow key={members[0].id} page={members[0]} canEdit={rest.canEdit} busy={rest.busyId === members[0].id} onToggle={rest.onToggle} />
        ) : (
          <li key={pattern} style={{ borderTop: '1px solid var(--line)' }}>
            <details>
              <summary style={{ padding: '11px 18px', cursor: 'pointer', fontSize: 13, color: 'var(--fg-2)' }}>
                <span style={{ fontFamily: 'var(--font-mono)' }}>{pattern}</span>
                <span style={{ color: 'var(--fg-4)' }}> · {members.length} pages</span>
              </summary>
              <ul style={{ listStyle: 'none', margin: 0, padding: '0 0 0 14px' }}>
                {members.map((page) => (
                  <PageRow key={page.id} page={page} canEdit={rest.canEdit} busy={rest.busyId === page.id} onToggle={rest.onToggle} />
                ))}
              </ul>
            </details>
          </li>
        ),
      )}
    </ul>
  )
}

function Folded({ title, note, pages, ...rest }: { title: string; note: string; pages: AccessibilityPageRead[]; canEdit: boolean; busyId: string | null; onToggle: (p: AccessibilityPageRead) => void }) {
  if (!pages.length) return null
  return (
    <details style={{ ...panel, overflow: 'hidden' }}>
      <summary style={{ padding: '13px 18px', cursor: 'pointer', fontSize: 13.5, fontWeight: 600, color: 'var(--fg-1)' }}>
        {title} <span style={{ fontWeight: 400, color: 'var(--fg-4)' }}>({pages.length})</span>
      </summary>
      <p style={{ margin: 0, padding: '0 18px 10px', fontSize: 12.5, color: 'var(--fg-4)' }}>{note}</p>
      <PageGroups pages={pages} {...rest} />
    </details>
  )
}

function DiscoveryStatus({
  run,
  pagesFound,
  canEdit,
  starting,
  stopping,
  onFind,
  onStop,
  onOpenSettings,
}: {
  run: AccessibilityDiscoveryRead | null
  pagesFound: number
  canEdit: boolean
  starting: boolean
  stopping: boolean
  onFind: () => void
  onStop: () => void
  onOpenSettings?: () => void
}) {
  const findButton = (label: string) =>
    canEdit && (
      <button type="button" onClick={onFind} disabled={starting} style={run ? secondaryButton : primaryButton}>
        {starting ? <LoadingDots label="Starting" /> : (
          <>
            {run && <FontAwesomeIcon icon={faRotateRight} aria-hidden="true" style={{ fontSize: 11 }} />}
            {label}
          </>
        )}
      </button>
    )

  if (!run) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 16, flexWrap: 'wrap' }}>
        <p style={{ margin: 0, flex: 1, minWidth: 240, fontSize: 13.5, color: 'var(--fg-3)' }}>
          Find the pages to check. We read your sitemap and follow links; we never click buttons or submit forms.
        </p>
        {findButton('Find pages')}
      </div>
    )
  }
  if (run.status === 'running') {
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
        <StatusPill status="running" pulsing label={run.stage === 'signing_in' ? 'Signing in' : 'Finding pages'} />
        <span role="status" style={{ flex: 1, fontSize: 13.5, color: 'var(--fg-3)' }}>
          {run.stage === 'signing_in' ? 'Signing in with the saved details' : `${pagesFound} ${pagesFound === 1 ? 'page' : 'pages'} found`}
        </span>
        {canEdit && (
          <button type="button" onClick={onStop} disabled={stopping} style={secondaryButton}>
            {stopping ? <LoadingDots label="Stopping" /> : 'Stop'}
          </button>
        )}
      </div>
    )
  }
  const headline =
    run.status === 'complete'
      ? `Found ${run.pages_visited} ${run.pages_visited === 1 ? 'page' : 'pages'}.`
      : run.status === 'incomplete'
        ? `Found ${run.pages_visited} ${run.pages_visited === 1 ? 'page' : 'pages'}, but not everything could be checked.`
        : run.status === 'cancelled'
          ? `Stopped. ${run.pages_visited} ${run.pages_visited === 1 ? 'page was' : 'pages were'} found before stopping.`
          : (FAILURE_TEXT[run.failure_reason ?? 'error'] ?? FAILURE_TEXT.error)
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        {run.status === 'incomplete' && <Tag tone="warn">Incomplete</Tag>}
        {run.status === 'failed' && <Tag tone="bad">Failed</Tag>}
        <span role="status" style={{ flex: 1, minWidth: 220, fontSize: 13.5, color: 'var(--fg-2)' }}>{headline}</span>
        {findButton(run.status === 'failed' ? 'Try again' : 'Find pages again')}
      </div>
      <SignInLine run={run} onOpenSettings={onOpenSettings} />
      {run.pages_rendered > 0 && (
        <span style={{ fontSize: 12.5, color: 'var(--fg-3)' }}>
          {run.pages_rendered} {run.pages_rendered === 1 ? 'page was' : 'pages were'} opened in a browser to find links built with JavaScript.
        </span>
      )}
      {run.status === 'incomplete' && run.limitations.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 3, fontSize: 12.5, color: 'var(--fg-3)' }}>
          {run.limitations.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

// How the run's sign-in went. Never says "Signed in" unless it was proved.
function SignInLine({ run, onOpenSettings }: { run: AccessibilityDiscoveryRead; onOpenSettings?: () => void }) {
  const status = run.sign_in_status
  if (!status) return null
  const settingsLink = onOpenSettings && (
    <button type="button" onClick={onOpenSettings} className="a11y-crumb" style={{ padding: 0, border: 0, background: 'none', fontFamily: 'inherit', fontSize: 12.5, fontWeight: 600, color: 'var(--accent-2)', cursor: 'pointer' }}>
      Check sign-in details
    </button>
  )
  const line = (tone: 'neutral' | 'warn' | 'bad', label: string, text: string, link: boolean) => (
    <span style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12.5, color: 'var(--fg-3)' }}>
      <Tag tone={tone}>{label}</Tag>
      {text}
      {link && settingsLink}
    </span>
  )
  if (status === 'signed_in') return line('neutral', 'Signed in', 'Pages behind sign-in were included.', false)
  if (status === 'signed_in_browser_only') {
    return line('neutral', 'Signed in', 'This app keeps its sign-in in the browser, so pages behind sign-in were opened in the browser.', false)
  }
  if (status === 'uncertain') return line('warn', "Sign-in couldn't be confirmed", 'Some pages behind sign-in may be missing.', true)
  return line('bad', "Couldn't sign in", 'Only pages that need no sign-in were found.', true)
}

export function AccessibilityApplicationDetail({
  appId,
  onBack,
  onLoaded,
  onOpenSettings,
}: {
  appId: string
  onBack: () => void
  /** Gives the module its name for the breadcrumb. */
  onLoaded?: (app: AccessibilityApplicationRead) => void
  /** Opens this application's Settings (sign-in details). */
  onOpenSettings?: () => void
}) {
  const [app, setApp] = useState<AccessibilityApplicationRead | null>(null)
  const [missing, setMissing] = useState(false)
  const [run, setRun] = useState<AccessibilityDiscoveryRead | null>(null)
  const [pages, setPages] = useState<AccessibilityPageRead[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [newUrl, setNewUrl] = useState('')
  const [adding, setAdding] = useState(false)
  const [addError, setAddError] = useState<string | null>(null)
  const onLoadedRef = useRef(onLoaded)
  onLoadedRef.current = onLoaded

  const reload = useCallback(async () => {
    const [latest, list] = await Promise.all([api.getLatestAccessibilityDiscovery(appId), api.listAccessibilityPages(appId)])
    setRun(latest)
    setPages(list)
  }, [appId])

  useEffect(() => {
    let cancelled = false
    api
      .getAccessibilityApplication(appId)
      .then((loaded) => {
        if (cancelled) return
        setApp(loaded)
        onLoadedRef.current?.(loaded)
      })
      .catch(() => !cancelled && setMissing(true))
    reload().catch(() => !cancelled && setError("Pages couldn't be loaded."))
    return () => {
      cancelled = true
    }
  }, [appId, reload])

  const running = run?.status === 'running'
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => {
      reload().catch(() => {})
    }, POLL_MS)
    return () => clearInterval(timer)
  }, [running, reload])

  async function find() {
    setStarting(true)
    setError(null)
    try {
      setRun(await api.findAccessibilityPages(appId))
    } catch (err) {
      if (err instanceof ApiError && err.message === 'ACCESSIBILITY_UNAVAILABLE') {
        setError("Page discovery isn't available right now. Try again shortly.")
      } else if (err instanceof ApiError && err.message === 'DISCOVERY_RUNNING') {
        setError('Pages are already being found.')
      } else {
        setError("Page discovery couldn't be started. Try again.")
      }
      await reload().catch(() => {})
    } finally {
      setStarting(false)
    }
  }

  async function stop() {
    if (!run) return
    setStopping(true)
    try {
      setRun(await api.stopAccessibilityDiscovery(appId, run.id))
    } catch {
      setError("Discovery couldn't be stopped. Try again.")
    } finally {
      setStopping(false)
    }
  }

  async function toggle(page: AccessibilityPageRead) {
    setBusyId(page.id)
    try {
      await api.setAccessibilityPageIncluded(appId, page.id, !page.included)
      await reload()
    } catch {
      setError("That change couldn't be saved. Try again.")
    } finally {
      setBusyId(null)
    }
  }

  async function addPage(event: React.FormEvent) {
    event.preventDefault()
    if (!newUrl.trim()) {
      setAddError('Enter a page URL on this application.')
      return
    }
    setAdding(true)
    setAddError(null)
    try {
      await api.addAccessibilityPage(appId, newUrl.trim())
      setNewUrl('')
      await reload()
    } catch (err) {
      setAddError(err instanceof ApiError && typeof err.message === 'string' && err.status < 500 && !err.message.startsWith('[object') ? err.message : "The page couldn't be added. Try again.")
    } finally {
      setAdding(false)
    }
  }

  if (missing) {
    return (
      <div style={{ maxWidth: 1280, margin: '0 auto', padding: '44px 32px', textAlign: 'center', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12 }}>
        <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--fg)' }}>This application isn't available</span>
        <button type="button" onClick={onBack} style={secondaryButton}>Back to Applications</button>
      </div>
    )
  }
  if (!app) {
    return (
      <div role="status" style={{ padding: '44px 24px', display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 8, fontSize: 13.5, color: 'var(--fg-4)' }}>
        Loading application
        <BouncingDots />
      </div>
    )
  }

  const canEdit = app.my_role === 'app_admin' || app.my_role === 'contributor'
  const all = pages ?? []
  const latest = (p: AccessibilityPageRead) => p.in_latest_discovery
  const main = all.filter((p) => latest(p) && p.included)
  const notChecked = all.filter((p) => latest(p) && !p.included && p.visit_status === 'not_visited')
  const excluded = all.filter((p) => latest(p) && !p.included && p.visit_status !== 'not_visited')
  const gone = all.filter((p) => !latest(p))
  const found = run?.status === 'running' ? run.pages_visited : all.length
  const listProps = { canEdit, busyId, onToggle: toggle }

  return (
    <div style={{ maxWidth: 1280, margin: '0 auto', padding: '28px clamp(16px, 3vw, 32px) 48px', display: 'flex', flexDirection: 'column', gap: 20, width: '100%', boxSizing: 'border-box' }}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <button type="button" onClick={onBack} className="a11y-crumb" style={{ alignSelf: 'flex-start', display: 'inline-flex', alignItems: 'center', gap: 6, padding: 0, border: 0, background: 'none', fontFamily: 'inherit', fontSize: 12.5, color: 'var(--fg-4)', cursor: 'pointer' }}>
          <FontAwesomeIcon icon={faArrowLeft} aria-hidden="true" style={{ fontSize: 10 }} />
          Applications
        </button>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <h1 style={{ margin: 0, flex: 1, minWidth: 0, fontSize: 26, fontWeight: 600, letterSpacing: '-0.022em', color: 'var(--fg)' }}>{app.name}</h1>
          {onOpenSettings && (
            <button type="button" onClick={onOpenSettings} style={secondaryButton}>
              <FontAwesomeIcon icon={faGear} aria-hidden="true" style={{ fontSize: 12 }} />
              Settings
            </button>
          )}
        </div>
        <p style={{ margin: 0, fontSize: 13, color: 'var(--fg-4)', display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
          <span style={{ fontFamily: 'var(--font-mono)' }}>{app.url}</span>
          <FontAwesomeIcon icon={faChevronRight} aria-hidden="true" style={{ fontSize: 8 }} />
          {app.environment}
        </p>
      </div>

      <section aria-labelledby="a11y-pages-h" style={{ ...panel, padding: 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
        <h2 id="a11y-pages-h" style={{ margin: 0, fontSize: 16, fontWeight: 600, color: 'var(--fg)' }}>Pages to check</h2>
        {app.auth_method === 'standard_login' && (
          <p style={{ margin: 0, fontSize: 12.5, color: 'var(--fg-4)' }}>
            We'll sign in with the saved details to find pages behind sign-in.
          </p>
        )}
        <DiscoveryStatus run={run} pagesFound={found} canEdit={canEdit} starting={starting} stopping={stopping} onFind={find} onStop={stop} onOpenSettings={onOpenSettings} />
        {error && (
          <p role="alert" style={{ margin: 0, fontSize: 12.5, color: 'var(--bad)' }}>{error}</p>
        )}
      </section>

      {pages === null ? null : (
        <>
          {main.length > 0 && (
            <section aria-label="Included pages" style={{ ...panel, overflow: 'hidden' }}>
              <div style={{ padding: '13px 18px', fontSize: 13.5, fontWeight: 600, color: 'var(--fg-1)' }}>
                Included <span style={{ fontWeight: 400, color: 'var(--fg-4)' }}>({main.length})</span>
              </div>
              <PageGroups pages={main} {...listProps} />
            </section>
          )}
          <Folded title="Not checked (limit reached)" note="Links found but not opened because a limit stopped discovery. Include any you want scanned." pages={notChecked} {...listProps} />
          <Folded title="Excluded" note="Left out of scans." pages={excluded} {...listProps} />
          <Folded title="Not found in the latest discovery" note="These pages were found before but not this time. They may have moved or been removed." pages={gone} {...listProps} />
        </>
      )}

      {canEdit && (
        <form onSubmit={addPage} style={{ ...panel, padding: 18, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <label htmlFor="a11y-add-page" style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg-1)' }}>Add a page</label>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <input
              id="a11y-add-page"
              value={newUrl}
              onChange={(e) => setNewUrl(e.target.value)}
              placeholder="Enter a page URL on this application"
              aria-invalid={!!addError}
              aria-describedby="a11y-add-page-err"
              className="a11y-input"
              style={{ flex: 1, minWidth: 220, height: 36, padding: '0 12px', borderRadius: 8, border: '1px solid var(--border-2)', background: 'var(--panel)', fontFamily: 'var(--font-mono)', fontSize: 13, color: 'var(--fg)' }}
            />
            <button type="submit" disabled={adding} style={secondaryButton}>
              {adding ? <LoadingDots label="Adding" /> : 'Add page'}
            </button>
          </div>
          {addError && (
            <span id="a11y-add-page-err" role="alert" style={{ fontSize: 12, color: 'var(--bad)' }}>{addError}</span>
          )}
        </form>
      )}
    </div>
  )
}
