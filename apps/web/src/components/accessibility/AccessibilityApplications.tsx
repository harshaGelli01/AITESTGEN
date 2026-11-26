import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faLayerGroup, faPlus, faRotateRight } from '@fortawesome/free-solid-svg-icons'
import type { AccessibilityApplicationRead } from '../../api'
import { BouncingDots } from '../LoadingDots'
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
const COLUMNS = 'minmax(0, 2.2fr) minmax(0, 0.9fr) minmax(0, 1.1fr) minmax(0, 2fr) minmax(0, 0.9fr)'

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
}: {
  apps: AccessibilityApplicationRead[] | null
  loadFailed: boolean
  contentWidth: number
  canAdd: boolean
  onAdd: () => void
  onRetry: () => void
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
              <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--fg)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{a.name}</span>
              <span title={a.url} style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--fg-4)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {a.url}
              </span>
            </span>
            <span style={{ fontSize: 13, color: 'var(--fg-2)' }}>{table ? a.environment : `Environment: ${a.environment}`}</span>
            <span style={{ fontSize: 13, color: 'var(--fg-2)' }}>{table ? (COUNTRY_NAME[a.country] ?? a.country) : `Country: ${COUNTRY_NAME[a.country] ?? a.country}`}</span>
            <StandardChips ids={a.standards} />
            <span style={{ fontSize: 12.5, color: 'var(--fg-4)', whiteSpace: 'nowrap' }}>{table ? formatDate(a.created_at) : `Added ${formatDate(a.created_at)}`}</span>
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
          </div>
        )}
        {body}
      </section>
    </div>
  )
}
