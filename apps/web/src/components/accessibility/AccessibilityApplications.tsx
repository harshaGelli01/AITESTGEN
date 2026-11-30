import { useRef, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faEllipsisVertical, faLayerGroup, faPlus, faRotateRight } from '@fortawesome/free-solid-svg-icons'
import type { AccessibilityApplicationRead } from '../../api'
import { AnchoredMenu } from '../AnchoredMenu'
import { BouncingDots } from '../LoadingDots'
import { ManageAccessDialog } from '../ManageAccessDialog'
import { COUNTRIES, STANDARD_BY_ID } from './standards'

// Accessibility Testing's Applications page: the module's own applications
// (GET /accessibility/applications), never Functional Testing's.

const COUNTRY_NAME: Record<string, string> = Object.fromEntries(COUNTRIES.map((c) => [c.code, c.name]))

const panel: React.CSSProperties = {
  borderRadius: 14,
  border: '1px solid var(--border-1)',
  background: 'var(--panel)',
  boxShadow: '0 1px 2px rgba(22,26,38,0.05)',
}
const colHead: React.CSSProperties = { fontSize: 10.5, fontWeight: 600, letterSpacing: '0.08em', textTransform: 'uppercase', color: 'var(--fg-4)' }
const COLUMNS = 'minmax(0, 2.2fr) minmax(0, 0.9fr) minmax(0, 1.1fr) minmax(0, 2fr) minmax(0, 0.9fr) 28px'

// Who added it, or that it was shared with you — the same wording as
// Functional Testing's Applications list.
function provenance(a: AccessibilityApplicationRead): string | null {
  if (a.added_by_me) return 'Added by you'
  if (a.shared_with_me) return a.added_by_name ? `Shared with you by ${a.added_by_name}` : 'Shared with you'
  return a.added_by_name ? `Added by ${a.added_by_name}` : null
}

// ⋮ menu for the application's admins: Manage access (Functional Testing's
// dialog, on this module's own access routes).
function RowMenu({ app, onChanged }: { app: AccessibilityApplicationRead; onChanged: () => void }) {
  const [open, setOpen] = useState(false)
  const [sharing, setSharing] = useState(false)
  const anchorRef = useRef<HTMLButtonElement>(null)
  return (
    <>
      <button
        ref={anchorRef}
        type="button"
        title="More options"
        aria-label={`More options for ${app.name}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 24, height: 24, borderRadius: 6, border: 'none', background: 'none', color: 'var(--fg-4)', padding: 0, cursor: 'pointer' }}
      >
        <FontAwesomeIcon icon={faEllipsisVertical} style={{ fontSize: 17 }} />
      </button>
      <AnchoredMenu anchorRef={anchorRef} open={open} onClose={() => setOpen(false)}>
        <div role="menu" style={{ minWidth: 140, padding: 4, background: 'var(--panel)', border: '1px solid var(--border-2)', borderRadius: 10, boxShadow: 'var(--panel-shadow)' }}>
          <button
            type="button"
            role="menuitem"
            className="menu-item"
            onClick={() => {
              setOpen(false)
              setSharing(true)
            }}
            style={{ display: 'block', width: '100%', textAlign: 'left', padding: '9px 12px', fontSize: 13, border: 'none', background: 'none', color: 'var(--fg-1)', cursor: 'pointer', borderRadius: 6, fontFamily: 'inherit' }}
          >
            Manage access
          </button>
        </div>
      </AnchoredMenu>
      {sharing && (
        <ManageAccessDialog
          module="accessibility"
          applicationId={app.id}
          applicationName={app.name}
          onClose={() => setSharing(false)}
          onChanged={onChanged}
        />
      )}
    </>
  )
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

function AddButton({ onAdd }: { onAdd: () => void }) {
  return (
    <button
      type="button"
      className="a11y-btn-primary"
      onClick={onAdd}
      style={{ display: 'inline-flex', alignItems: 'center', gap: 8, height: 36, padding: '0 15px', border: 0, borderRadius: 8, background: 'var(--accent)', color: '#fff', fontFamily: 'inherit', fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap', cursor: 'pointer' }}
    >
      <FontAwesomeIcon icon={faPlus} aria-hidden="true" style={{ fontSize: 11 }} />
      Add application
    </button>
  )
}

function StandardChips({ ids }: { ids: string[] }) {
  return (
    <ul aria-label="Standards" style={{ listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexWrap: 'wrap', gap: 5 }}>
      {ids.map((id) => (
        <li key={id} style={{ fontSize: 11.5, fontWeight: 600, padding: '2px 8px', borderRadius: 100, background: 'var(--mod-soft)', color: 'var(--mod)', whiteSpace: 'nowrap' }}>
          {STANDARD_BY_ID[id]?.name ?? id}
        </li>
      ))}
    </ul>
  )
}

export function AccessibilityApplications({
  apps,
  loadFailed,
  contentWidth,
  canAdd,
  onAdd,
  onRetry,
  onChanged,
  onOpen,
}: {
  apps: AccessibilityApplicationRead[] | null
  loadFailed: boolean
  contentWidth: number
  canAdd: boolean
  onAdd: () => void
  onRetry: () => void
  /** After a Manage access change, so the row's sharing state refreshes. */
  onChanged: () => void
  /** Opens the application's page (its pages to check). */
  onOpen: (app: AccessibilityApplicationRead) => void
}) {
  const table = contentWidth >= 820

  let body: React.ReactNode
  if (loadFailed) {
    body = (
      <div style={{ padding: '44px 24px', display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: 10 }}>
        <span style={{ fontSize: 14.5, fontWeight: 600, color: 'var(--fg)' }}>Applications couldn't be loaded</span>
        <button
          type="button"
          className="a11y-btn-secondary"
          onClick={onRetry}
          style={{ height: 34, display: 'inline-flex', alignItems: 'center', gap: 8, padding: '0 14px', borderRadius: 8, border: '1px solid var(--border-2)', background: 'var(--panel)', fontFamily: 'inherit', fontSize: 13, fontWeight: 500, color: 'var(--fg-1)', cursor: 'pointer' }}
        >
          <FontAwesomeIcon icon={faRotateRight} aria-hidden="true" style={{ fontSize: 11 }} />
          Try again
        </button>
      </div>
    )
  } else if (apps === null) {
    body = (
      <div role="status" style={{ padding: '44px 24px', display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 8, fontSize: 13.5, color: 'var(--fg-4)' }}>
        Loading applications
        <BouncingDots />
      </div>
    )
  } else if (apps.length === 0) {
    body = (
      <div style={{ padding: '52px 24px', display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center', gap: 10 }}>
        <span aria-hidden="true" style={{ width: 48, height: 48, borderRadius: 13, background: 'var(--mod-soft)', color: 'var(--mod)', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 18 }}>
          <FontAwesomeIcon icon={faLayerGroup} />
        </span>
        <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--fg)' }}>No applications yet</span>
        <span style={{ maxWidth: 420, fontSize: 13, lineHeight: 1.5, color: 'var(--fg-4)' }}>
          {canAdd ? 'Add the application you want to evaluate, with its country and accessibility standards.' : 'Applications added for accessibility testing will show up here.'}
        </span>
        {canAdd && (
          <span style={{ marginTop: 6 }}>
            <AddButton onAdd={onAdd} />
          </span>
        )}
      </div>
    )
  } else {
    body = (
      <ul aria-label="Applications" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {apps.map((a, i) => (
          <li
            key={a.id}
            style={{
              display: 'grid',
              gridTemplateColumns: table ? COLUMNS : 'minmax(0, 1fr)',
              gap: table ? 16 : 8,
              alignItems: 'center',
              padding: '14px 20px',
              borderTop: i === 0 ? undefined : '1px solid var(--line)',
            }}
          >
            <span style={{ display: 'flex', flexDirection: 'column', gap: 3, minWidth: 0 }}>
              <button
                type="button"
                onClick={() => onOpen(a)}
                className="a11y-crumb"
                style={{ alignSelf: 'flex-start', maxWidth: '100%', padding: 0, border: 0, background: 'none', textAlign: 'left', fontFamily: 'inherit', fontSize: 14, fontWeight: 600, color: 'var(--fg)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', cursor: 'pointer' }}
              >
                {a.name}
              </button>
              <span title={a.url} style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--fg-4)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {a.url}
              </span>
              {provenance(a) && <span style={{ fontSize: 12, color: 'var(--fg-4)' }}>{provenance(a)}</span>}
              {a.latest_discovery?.status === 'running' && (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--accent)' }}>
                  Finding pages
                  <BouncingDots size={3} />
                </span>
              )}
            </span>
            <span style={{ fontSize: 13, color: 'var(--fg-2)' }}>{table ? a.environment : `Environment: ${a.environment}`}</span>
            <span style={{ fontSize: 13, color: 'var(--fg-2)' }}>{table ? (COUNTRY_NAME[a.country] ?? a.country) : `Country: ${COUNTRY_NAME[a.country] ?? a.country}`}</span>
            <StandardChips ids={a.standards} />
            <span style={{ fontSize: 12.5, color: 'var(--fg-4)', whiteSpace: 'nowrap' }}>{table ? formatDate(a.created_at) : `Added ${formatDate(a.created_at)}`}</span>
            <span style={{ display: 'flex', justifyContent: table ? 'flex-end' : 'flex-start' }}>
              {a.my_role === 'app_admin' && <RowMenu app={a} onChanged={onChanged} />}
            </span>
          </li>
        ))}
      </ul>
    )
  }

  return (
    <div style={{ maxWidth: 1280, margin: '0 auto', padding: '28px clamp(16px, 3vw, 32px) 48px', display: 'flex', flexDirection: 'column', gap: 22 }}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <h1 style={{ margin: 0, fontSize: 26, fontWeight: 600, letterSpacing: '-0.022em', color: 'var(--fg)' }}>Applications</h1>
        <p style={{ margin: 0, fontSize: 14.5, color: 'var(--fg-4)' }}>Applications connected for accessibility testing.</p>
      </div>
      <section aria-label="Accessibility applications" style={{ ...panel, overflow: 'hidden' }}>
        {table && apps && apps.length > 0 && !loadFailed && (
          <div aria-hidden="true" style={{ display: 'grid', gridTemplateColumns: COLUMNS, gap: 16, padding: '10px 20px', borderBottom: '1px solid var(--line)', background: 'var(--panel-2)' }}>
            <span style={colHead}>Application</span>
            <span style={colHead}>Environment</span>
            <span style={colHead}>Country</span>
            <span style={colHead}>Standards</span>
            <span style={colHead}>Added</span>
            <span />
          </div>
        )}
        {body}
      </section>
    </div>
  )
}
