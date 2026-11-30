import { useEffect, useState } from 'react'
import { api, type AccessibilityApplicationRead, type AccessibilitySignInRead } from '../../api'
import { LoadingDots } from '../LoadingDots'
import { SettingsDetail, SettingsHub, type SettingsCard } from '../Settings'
import { SkeletonRows } from '../Skeleton'
import { EditAccessibilitySignInDialog } from './EditAccessibilitySignInDialog'

type SectionKey = 'sign-in'

const CARDS: SettingsCard<SectionKey>[] = [
  {
    key: 'sign-in',
    title: 'Sign-in',
    description: 'Login URL and the account used to find pages behind sign-in.',
  },
]

const cardStyle: React.CSSProperties = {
  background: 'var(--panel)',
  border: '1px solid var(--border-1)',
  borderRadius: 14,
  padding: '20px 22px',
  maxWidth: 560,
}
const labelStyle: React.CSSProperties = { fontSize: 12, fontWeight: 600, color: 'var(--fg-3)', marginBottom: 4 }
const valueStyle: React.CSSProperties = { fontSize: 13.5, color: 'var(--fg-1)', fontFamily: 'var(--font-mono)', overflowWrap: 'anywhere' }
const buttonStyle: React.CSSProperties = {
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

function Field({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div style={{ marginTop: 12 }}>
      <div style={labelStyle}>{label}</div>
      <div style={valueStyle}>{value}</div>
    </div>
  )
}

// An accessibility application's Settings: the same card hub and sign-in
// editing as Functional Testing's application Settings, on this module's own
// settings. The saved password is always masked and never fetched. Saving
// doesn't start page discovery; the banner offers it instead.
export function AccessibilitySettings({
  app,
  onFindPages,
}: {
  app: AccessibilityApplicationRead
  /** Starts page discovery and opens the application's page. */
  onFindPages: () => Promise<void>
}) {
  const isAdmin = app.my_role === 'app_admin'
  const [section, setSection] = useState<SectionKey | null>(null)
  const [signIn, setSignIn] = useState<AccessibilitySignInRead | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [saved, setSaved] = useState(false)
  const [finding, setFinding] = useState(false)
  const [findError, setFindError] = useState<string | null>(null)

  useEffect(() => {
    if (section !== 'sign-in') return
    let stale = false
    api
      .getAccessibilitySignIn(app.id)
      .then((loaded) => !stale && setSignIn(loaded))
      .catch(() => !stale && setLoadError("Sign-in details couldn't be loaded."))
    return () => {
      stale = true
    }
  }, [app.id, section])

  async function findPages() {
    setFinding(true)
    setFindError(null)
    try {
      await onFindPages()
    } catch {
      setFindError("Page discovery couldn't be started. Try again from the application's page.")
      setFinding(false)
    }
  }

  if (section === null) return <SettingsHub<SectionKey> cards={CARDS} onOpen={(key) => setSection(key)} />

  const card = CARDS[0]
  return (
    <SettingsDetail
      card={card}
      backLabel="Back to Settings"
      onBack={() => {
        setSection(null)
        setSaved(false)
      }}
      form={false}
      readOnly={!isAdmin}
      note={isAdmin ? undefined : 'Only application admins can change sign-in details.'}
      error={loadError}
    >
      {saved && (
        <div role="status" style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap', padding: '12px 16px', borderRadius: 10, background: 'color-mix(in srgb, var(--good) 10%, transparent)', fontSize: 13.5, color: 'var(--fg-1)' }}>
          <span style={{ flex: 1, minWidth: 220 }}>Sign-in details saved. Find pages again to use them.</span>
          <button type="button" onClick={findPages} disabled={finding} style={buttonStyle}>
            {finding ? <LoadingDots label="Starting" /> : 'Find pages again'}
          </button>
          {findError && (
            <span role="alert" style={{ flexBasis: '100%', fontSize: 12.5, color: 'var(--bad)' }}>{findError}</span>
          )}
        </div>
      )}
      {!signIn && !loadError && <SkeletonRows count={3} height={38} gap={14} />}
      {signIn && (
        <div style={cardStyle} data-testid="a11y-sign-in-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <div style={{ flex: 1, fontSize: 15, fontWeight: 600, color: 'var(--fg)' }}>
              {signIn.requires_sign_in ? 'Signs in before finding pages' : 'No sign-in'}
            </div>
            {isAdmin && (
              <button type="button" onClick={() => setEditing(true)} style={buttonStyle}>
                Edit
              </button>
            )}
          </div>
          {signIn.requires_sign_in ? (
            <>
              <Field label="Login URL" value={signIn.login_url ?? 'The application’s own address'} />
              <Field label="Username" value={signIn.username ?? '—'} />
              <Field
                label="Password"
                value={
                  <span aria-label={signIn.password_saved ? 'Password saved' : 'No password saved'} style={{ letterSpacing: '0.1em' }}>
                    {signIn.password_saved ? '••••••••••' : '—'}
                  </span>
                }
              />
            </>
          ) : (
            <p style={{ margin: '10px 0 0', fontSize: 13, color: 'var(--fg-3)' }}>
              Every page is found without signing in.
            </p>
          )}
        </div>
      )}
      {editing && signIn && (
        <EditAccessibilitySignInDialog
          appId={app.id}
          appUrl={app.url}
          signIn={signIn}
          onClose={() => setEditing(false)}
          onSaved={(updated) => {
            setSignIn(updated)
            setEditing(false)
            setSaved(true)
          }}
        />
      )}
    </SettingsDetail>
  )
}

// The Settings route: loads the application (its role decides who may edit).
export function AppSettingsPage({
  appId,
  onLoaded,
  onFindPages,
}: {
  appId: string
  onLoaded?: (app: AccessibilityApplicationRead) => void
  onFindPages: () => Promise<void>
}) {
  const [app, setApp] = useState<AccessibilityApplicationRead | null>(null)
  const [missing, setMissing] = useState(false)
  useEffect(() => {
    let stale = false
    api
      .getAccessibilityApplication(appId)
      .then((loaded) => {
        if (stale) return
        setApp(loaded)
        onLoaded?.(loaded)
      })
      .catch(() => !stale && setMissing(true))
    return () => {
      stale = true
    }
    // onLoaded only names the breadcrumb; reloading for a new callback isn't wanted.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [appId])
  return (
    <div style={{ padding: '28px clamp(16px, 3vw, 32px) 48px' }}>
      {missing ? (
        <p role="alert" style={{ textAlign: 'center', fontSize: 14, color: 'var(--fg-2)' }}>
          This application isn't available.
        </p>
      ) : app ? (
        <AccessibilitySettings app={app} onFindPages={onFindPages} />
      ) : (
        <SkeletonRows count={3} height={38} gap={14} />
      )}
    </div>
  )
}
