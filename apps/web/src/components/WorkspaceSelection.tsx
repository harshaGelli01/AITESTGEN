import { useEffect } from 'react'
import type { UserRead } from '../api'
import { SITE_NAME } from '../site'
import { VantageBrand } from './Brand'

// Workspace Selection (claude.ai/design "Workspace Selection.dc.html") — the
// module picker shown right after sign-in. Full-page, outside AppShell: no
// module is open yet, so there's no sidebar to show.
export type TestingModule = 'functional' | 'accessibility'

function initials(name: string): string {
  return name
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((p) => p[0]?.toUpperCase() ?? '')
    .join('')
}

function ModuleHeader({ user }: { user: UserRead }) {
  return (
    <header style={{ background: 'var(--bg-2)', borderBottom: '1px solid var(--line)' }}>
      <div
        style={{
          maxWidth: 1280,
          margin: '0 auto',
          height: 64,
          padding: '0 clamp(16px, 4vw, 32px)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 16,
        }}
      >
        <VantageBrand markSize={24} />
        <span
          role="img"
          aria-label={user.name}
          style={{
            width: 34,
            height: 34,
            borderRadius: 100,
            border: '1px solid var(--border-2)',
            background: 'var(--panel)',
            color: 'var(--accent)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: 12,
            fontWeight: 600,
          }}
        >
          {initials(user.name)}
        </span>
      </div>
    </header>
  )
}

const pageStyle: React.CSSProperties = {
  minHeight: '100vh',
  background: 'var(--bg)',
  color: 'var(--fg-2)',
  display: 'flex',
  flexDirection: 'column',
}

const mainStyle: React.CSSProperties = {
  flex: 1,
  width: '100%',
  maxWidth: 1104,
  margin: '0 auto',
  padding: 'clamp(40px, 8vh, 88px) clamp(16px, 4vw, 32px) clamp(40px, 6vh, 64px)',
  display: 'flex',
  flexDirection: 'column',
  boxSizing: 'border-box',
}

const iconTileStyle = (soft: string, color: string): React.CSSProperties => ({
  width: 46,
  height: 46,
  flex: 'none',
  borderRadius: 12,
  background: soft,
  color,
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
})

function FunctionalIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <rect x="8" y="2.5" width="8" height="4" rx="1" />
      <path d="M16 4.5h2a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2h2" />
      <path d="m9 14 2 2 4-4" />
    </svg>
  )
}

function AccessibilityIcon({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
      <circle cx="12" cy="12" r="9.5" />
      <circle cx="12" cy="7.4" r="1.3" />
      <path d="M7.5 10.2 12 11.2l4.5-1" />
      <path d="M12 11.2v3.4" />
      <path d="m9.6 18.2 2.4-3.6 2.4 3.6" />
    </svg>
  )
}

function Arrow() {
  return (
    <svg className="module-card-arrow" aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M5 12h14" />
      <path d="m12 5 7 7-7 7" />
    </svg>
  )
}

// Illustrations are fixed art from the design, so their colors are literal.
function FunctionalArt() {
  return (
    <svg viewBox="0 0 400 184" width="100%" height="100%" preserveAspectRatio="xMidYMid meet" style={{ display: 'block' }}>
      <g transform="translate(70 26)">
        <rect width="260" height="140" rx="10" fill="#FFFFFF" stroke="#DADCE0" />
        <path d="M0 10a10 10 0 0 1 10-10h240a10 10 0 0 1 10 10v12H0Z" fill="#F5F6F7" />
        <line x1="0" y1="22" x2="260" y2="22" stroke="#E5E6E9" />
        <circle cx="12" cy="11" r="3" fill="#DADCE0" />
        <circle cx="22" cy="11" r="3" fill="#DADCE0" />
        <circle cx="32" cy="11" r="3" fill="#DADCE0" />
        <rect x="46" y="6" width="120" height="10" rx="5" fill="#FFFFFF" stroke="#E5E6E9" />
        <g fontFamily="IBM Plex Mono, monospace" fontSize="9" fill="#5C5C66">
          <g transform="translate(16 38)">
            <circle cx="7" cy="7" r="7" fill="#0D8A64" />
            <path d="M3.8 7.2 6 9.3 10.2 4.9" fill="none" stroke="#fff" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            <text x="22" y="10">login.spec.ts</text>
            <rect x="150" y="3" width="80" height="8" rx="4" fill="#E6F4F2" />
            <rect x="150" y="3" width="80" height="8" rx="4" fill="#0D8A64" opacity="0.8" />
          </g>
          <g transform="translate(16 62)">
            <circle cx="7" cy="7" r="7" fill="#0D8A64" />
            <path d="M3.8 7.2 6 9.3 10.2 4.9" fill="none" stroke="#fff" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            <text x="22" y="10">submit-claim.spec.ts</text>
            <rect x="150" y="3" width="80" height="8" rx="4" fill="#0D8A64" opacity="0.8" />
          </g>
          <g transform="translate(16 86)">
            <circle cx="7" cy="7" r="7" fill="#FFFFFF" stroke="#0F766E" strokeWidth="1.5" />
            <text x="22" y="10">renew-policy.spec.ts</text>
            <rect x="150" y="3" width="80" height="8" rx="4" fill="#E8E9EC" />
            <rect x="150" y="3" width="52" height="8" rx="4" fill="#0F766E" />
          </g>
          <g transform="translate(16 110)">
            <circle cx="7" cy="7" r="7" fill="#FFFFFF" stroke="#C8CACF" strokeWidth="1.5" />
            <text x="22" y="10" fill="#9C9CA6">checkout.spec.ts</text>
            <rect x="150" y="3" width="80" height="8" rx="4" fill="#E8E9EC" />
          </g>
        </g>
      </g>
      <g transform="translate(304 112)">
        <rect width="66" height="44" rx="10" fill="#0F766E" />
        <path d="M26 14 L42 22 L26 30 Z" fill="#FFFFFF" />
      </g>
    </svg>
  )
}

function AccessibilityArt() {
  return (
    <svg viewBox="0 0 400 184" width="100%" height="100%" preserveAspectRatio="xMidYMid meet" style={{ display: 'block' }}>
      <g transform="translate(70 26)">
        <rect width="260" height="140" rx="10" fill="#FFFFFF" stroke="#DADCE0" />
        <path d="M0 10a10 10 0 0 1 10-10h240a10 10 0 0 1 10 10v12H0Z" fill="#F5F6F7" />
        <line x1="0" y1="22" x2="260" y2="22" stroke="#E5E6E9" />
        <circle cx="12" cy="11" r="3" fill="#DADCE0" />
        <circle cx="22" cy="11" r="3" fill="#DADCE0" />
        <circle cx="32" cy="11" r="3" fill="#DADCE0" />
        <rect x="18" y="36" width="96" height="10" rx="3" fill="#3E3E46" opacity="0.85" />
        <rect x="18" y="54" width="150" height="6" rx="3" fill="#E5E6E9" />
        <rect x="18" y="66" width="120" height="6" rx="3" fill="#E5E6E9" />
        <rect x="18" y="86" width="104" height="18" rx="5" fill="#FFFFFF" stroke="#DADCE0" />
        <rect x="14" y="82" width="112" height="26" rx="8" fill="none" stroke="#4B55C8" strokeWidth="2" />
        <rect x="18" y="114" width="58" height="16" rx="8" fill="#0F766E" />
        <rect x="160" y="84" width="82" height="46" rx="6" fill="#EEF0FC" />
        <circle cx="182" cy="107" r="9" fill="none" stroke="#4B55C8" strokeWidth="1.5" />
        <path d="M196 102h34M196 112h24" stroke="#4B55C8" strokeWidth="2.5" strokeLinecap="round" opacity="0.5" />
        <rect className="module-scan" x="0" y="23" width="260" height="2" fill="#4B55C8" opacity="0.35" style={{ animation: 'module-scan 5s ease-in-out infinite' }} />
      </g>
      <g transform="translate(300 34)">
        <rect width="78" height="30" rx="15" fill="#FFFFFF" stroke="#C9CDF2" />
        <circle cx="15" cy="15" r="6" fill="#0D8A64" />
        <path d="M12.3 15.2 14.2 17 17.8 13.2" fill="none" stroke="#fff" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
        <text x="27" y="19" fontFamily="IBM Plex Mono, monospace" fontSize="9.5" fill="#3E3E46">
          AA 4.6:1
        </text>
      </g>
      <g transform="translate(36 120)">
        <circle r="20" cx="20" cy="20" fill="#4B55C8" />
        <circle cx="20" cy="12.5" r="2.4" fill="#fff" />
        <path d="M12 17.5 20 19.2l8-1.7M20 19.2v6M15.8 32 20 25.6 24.2 32" fill="none" stroke="#fff" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      </g>
    </svg>
  )
}

function artBackground(rgb: string, top: string): string {
  return (
    `linear-gradient(rgba(${rgb},0.06) 1px,transparent 1px) 0 0/22px 22px,` +
    `linear-gradient(90deg,rgba(${rgb},0.06) 1px,transparent 1px) 0 0/22px 22px,` +
    `linear-gradient(180deg,${top},#FFFFFF)`
  )
}

function ModuleCard({
  title,
  description,
  ariaLabel,
  badge,
  icon,
  art,
  artBg,
  isMod,
  delay,
  onSelect,
}: {
  title: string
  description: string
  ariaLabel: string
  badge: React.ReactNode
  icon: React.ReactNode
  art: React.ReactNode
  artBg: string
  isMod: boolean
  delay: string
  onSelect: () => void
}) {
  return (
    <li className="module-in" style={{ display: 'flex', animationDelay: delay }}>
      <button type="button" className={`module-card${isMod ? ' is-mod' : ''}`} aria-label={ariaLabel} onClick={onSelect}>
        <span aria-hidden="true" style={{ display: 'block', position: 'relative', height: 184, borderBottom: '1px solid var(--line)', background: artBg, overflow: 'hidden' }}>
          {art}
        </span>
        <span style={{ padding: '26px 28px 28px', display: 'flex', flexDirection: 'column', flex: 1 }}>
          <span style={{ display: 'flex', alignItems: 'center', gap: 14 }}>
            {icon}
            <span style={{ flex: 1, minWidth: 0, fontSize: 21, fontWeight: 600, letterSpacing: '-0.018em', color: 'var(--fg)' }}>{title}</span>
            {badge}
          </span>
          <span style={{ marginTop: 14, fontSize: 15, lineHeight: 1.6, color: 'var(--fg-4)', textWrap: 'pretty' }}>{description}</span>
          <span style={{ marginTop: 'auto', paddingTop: 24, display: 'flex' }}>
            <span className="module-card-btn">
              Explore {title}
              <Arrow />
            </span>
          </span>
        </span>
      </button>
    </li>
  )
}

const pillBase: React.CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  height: 24,
  padding: '0 10px',
  borderRadius: 100,
  fontSize: 12,
  fontWeight: 600,
  whiteSpace: 'nowrap',
}

export function WorkspaceSelection({ user, onSelect }: { user: UserRead; onSelect: (module: TestingModule) => void }) {
  useEffect(() => {
    document.title = `${SITE_NAME}: Choose a testing module`
    return () => {
      document.title = SITE_NAME
    }
  }, [])
  return (
    <div style={pageStyle}>
      <ModuleHeader user={user} />
      <main style={mainStyle}>
        <div className="module-in" style={{ textAlign: 'center', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12, animationDuration: '0.6s' }}>
          <h1 id="ws-title" style={{ margin: 0, fontSize: 'clamp(30px, 4vw, 42px)', lineHeight: 1.1, fontWeight: 700, letterSpacing: '-0.03em', color: 'var(--fg)', textWrap: 'balance' }}>
            What would you like to test?
          </h1>
          <p style={{ margin: 0, fontSize: 17, lineHeight: 1.5, color: 'var(--fg-4)' }}>Choose a testing workspace to get started.</p>
        </div>

        <ul
          aria-labelledby="ws-title"
          style={{
            listStyle: 'none',
            margin: 'clamp(32px, 5vh, 52px) 0 0',
            padding: 0,
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 400px), 1fr))',
            gap: 22,
          }}
        >
          <ModuleCard
            title="Functional Testing"
            description="Explore, generate, execute, and manage automated functional tests with AI-powered capabilities."
            ariaLabel="Explore Functional Testing: explore, generate, execute and manage automated functional tests."
            badge={<span style={{ ...pillBase, background: 'var(--panel-2)', border: '1px solid var(--border-1)', color: 'var(--fg-3)' }}>Existing module</span>}
            icon={
              <span aria-hidden="true" style={iconTileStyle('var(--accent-soft)', 'var(--accent)')}>
                <FunctionalIcon />
              </span>
            }
            art={<FunctionalArt />}
            artBg={artBackground('15,118,110', '#F0F8F7')}
            isMod={false}
            delay="0.08s"
            onSelect={() => onSelect('functional')}
          />
          <ModuleCard
            title="Accessibility Testing"
            description="Evaluate your application's accessibility, identify WCAG violations, and improve the experience for users of all abilities."
            ariaLabel="Explore Accessibility Testing: evaluate accessibility, identify WCAG violations and improve the experience for all users."
            badge={
              <span style={{ ...pillBase, gap: 6, background: 'var(--mod-soft)', border: '1px solid var(--mod-border)', color: 'var(--mod)' }}>
                <span style={{ width: 6, height: 6, borderRadius: 100, background: 'var(--mod)' }} />
                New module
              </span>
            }
            icon={
              <span aria-hidden="true" style={iconTileStyle('var(--mod-soft)', 'var(--mod)')}>
                <AccessibilityIcon />
              </span>
            }
            art={<AccessibilityArt />}
            artBg={artBackground('75,85,200', '#F2F3FD')}
            isMod
            delay="0.16s"
            onSelect={() => onSelect('accessibility')}
          />
        </ul>
        <p style={{ margin: '28px 0 0', textAlign: 'center', fontSize: 13.5, color: 'var(--fg-4)' }}>
          One sign-in for both modules. Switch at any time from the module menu in the sidebar.
        </p>
      </main>
    </div>
  )
}
