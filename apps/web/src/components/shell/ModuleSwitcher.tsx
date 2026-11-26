import { useRef, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCheck, faChevronDown, faGrip, faListCheck, faUniversalAccess, type IconDefinition } from '@fortawesome/free-solid-svg-icons'
import { AnchoredMenu } from '../AnchoredMenu'
import type { TestingModule } from '../WorkspaceSelection'

// The sidebar's "module menu" (Accessibility Testing design): shows which
// module is open and switches to the other one, or back to the picker.
const MODULES: Record<TestingModule, { label: string; hint: string; icon: IconDefinition; color: string; soft: string; border: string }> = {
  functional: { label: 'Functional Testing', hint: 'Overview, applications, runs', icon: faListCheck, color: 'var(--accent)', soft: 'var(--accent-soft)', border: 'var(--accent-border)' },
  accessibility: { label: 'Accessibility Testing', hint: 'Overview, scans, issues', icon: faUniversalAccess, color: 'var(--mod)', soft: 'var(--mod-soft)', border: 'var(--mod-border)' },
}

export function ModuleSwitcher({
  current,
  wide = true,
  onSelect,
}: {
  current: TestingModule
  /** False in a collapsed (icon-only) sidebar. */
  wide?: boolean
  onSelect: (module: TestingModule | 'picker') => void
}) {
  const [open, setOpen] = useState(false)
  const anchorRef = useRef<HTMLButtonElement>(null)
  const mod = MODULES[current]

  const pick = (m: TestingModule | 'picker') => {
    setOpen(false)
    if (m !== current) onSelect(m)
  }

  return (
    <div style={{ padding: '12px 10px 4px' }}>
      <button
        ref={anchorRef}
        type="button"
        className="module-switch"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Current module: ${mod.label}. Switch module`}
        onClick={() => setOpen((o) => !o)}
        style={{ '--c': mod.color, borderColor: mod.border, background: mod.soft } as React.CSSProperties}
      >
        <span aria-hidden="true" style={{ width: 30, height: 30, flex: 'none', borderRadius: 8, background: mod.color, color: '#fff', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 14 }}>
          <FontAwesomeIcon icon={mod.icon} />
        </span>
        {wide && (
          <>
            <span style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 1 }}>
              <span style={{ fontSize: 10, fontWeight: 600, letterSpacing: '0.08em', textTransform: 'uppercase', color: mod.color }}>Module</span>
              <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{mod.label}</span>
            </span>
            <FontAwesomeIcon icon={faChevronDown} aria-hidden="true" style={{ fontSize: 10, color: 'var(--fg-4)' }} />
          </>
        )}
      </button>
      <AnchoredMenu anchorRef={anchorRef} open={open} onClose={() => setOpen(false)} align="left">
        <div
          role="menu"
          aria-label="Switch module"
          style={{ width: 260, padding: 6, borderRadius: 12, border: '1px solid var(--border-1)', background: 'var(--panel)', boxShadow: '0 16px 40px -12px rgba(22,26,38,0.28)' }}
        >
          <span style={{ display: 'block', padding: '8px 10px 6px', fontSize: 10, fontWeight: 600, letterSpacing: '0.09em', textTransform: 'uppercase', color: 'var(--fg-4)' }}>
            Switch module
          </span>
          {(Object.keys(MODULES) as TestingModule[]).map((key) => {
            const m = MODULES[key]
            const on = key === current
            return (
              <button
                key={key}
                type="button"
                role="menuitem"
                aria-current={on || undefined}
                className="menu-item module-menu-item"
                onClick={() => pick(key)}
                style={on ? { background: m.soft, color: 'var(--fg)' } : undefined}
              >
                <span aria-hidden="true" style={{ width: 28, height: 28, flex: 'none', borderRadius: 7, background: on ? m.color : m.soft, color: on ? '#fff' : m.color, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 12 }}>
                  <FontAwesomeIcon icon={m.icon} />
                </span>
                <span style={{ flex: 1, display: 'flex', flexDirection: 'column' }}>
                  <span style={{ fontSize: 13.5, fontWeight: 600 }}>{m.label}</span>
                  <span style={{ fontSize: 12, color: 'var(--fg-4)' }}>{on ? 'Current module' : m.hint}</span>
                </span>
                {on && <FontAwesomeIcon icon={faCheck} aria-hidden="true" style={{ fontSize: 11, color: m.color }} />}
              </button>
            )
          })}
          <div style={{ height: 1, margin: '6px 4px', background: 'var(--line)' }} />
          <button type="button" role="menuitem" className="menu-item module-menu-item" onClick={() => pick('picker')} style={{ fontSize: 13, fontWeight: 500, color: 'var(--fg-3)', padding: '8px 10px' }}>
            <FontAwesomeIcon icon={faGrip} aria-hidden="true" style={{ width: 28, textAlign: 'center', fontSize: 12 }} />
            All modules
          </button>
        </div>
      </AnchoredMenu>
    </div>
  )
}
