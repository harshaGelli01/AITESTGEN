import { useEffect, useRef, useState } from 'react'
import {
  ApiError,
  DOMAIN_NOT_APPROVED_CODE,
  DOMAIN_NOT_APPROVED_MESSAGE,
  api,
  type AccessibilitySignInRead,
  type AccessibilitySignInUpdate,
} from '../../api'
import { PasswordInput } from '../PasswordInput'
import { FieldLabel } from '../environments/AddEnvironmentDialog'
import { EnvironmentModal, FieldError, ModalActions } from '../environments/EnvironmentModal'
import {
  INVALID_CREDENTIALS_MESSAGE,
  UNCERTAIN_CREDENTIALS_MESSAGE,
  useDomainBlocked,
  type ValidationProgress,
} from '../environments/environmentValidation'

const same = (a: string, b: string) => a.trim().replace(/\/+$/, '') === b.trim().replace(/\/+$/, '')

export const CHECK_UNAVAILABLE_MESSAGE =
  "Sign-in details can't be checked right now, so they weren't saved. Try again shortly."

const POLL_MS = 1000
const POLL_MAX_ATTEMPTS = 150

// The real browser login check Functional Testing's environment dialog runs
// before saving, through the same endpoints (unchanged).
// ponytail: that check runs on Functional Testing's discovery/explorer worker,
// so when that worker isn't running, changed sign-in details can't be checked
// and aren't saved. FT's `checkCredentials` folds that into "couldn't
// confirm"; this local poll tells it apart so the message says what's wrong.
// The fuller version registers the check on the accessibility worker behind
// its own endpoint.
async function checkSignIn(
  payload: { url: string; login_url?: string; username: string; password: string },
  isCancelled: () => boolean,
): Promise<'valid' | 'invalid' | 'uncertain' | 'unavailable'> {
  try {
    const { check_id } = await api.startCredentialCheck(payload)
    for (let attempt = 0; attempt < POLL_MAX_ATTEMPTS; attempt++) {
      if (isCancelled()) return 'uncertain'
      const result = await api.getCredentialCheck(check_id)
      if (result.status !== 'running') return result.status
      await new Promise((resolve) => setTimeout(resolve, POLL_MS))
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 503) return 'unavailable'
  }
  return 'uncertain'
}

const inputStyle: React.CSSProperties = {
  border: '1px solid var(--border-2)',
  borderRadius: 'var(--radius)',
  padding: '9px var(--space-5)',
  background: 'var(--panel)',
  color: 'var(--fg)',
  fontFamily: 'inherit',
  fontSize: 'inherit',
}

// Edit an accessibility application's sign-in: the same experience as
// Functional Testing's environment dialog, on this module's own settings.
// The saved password is never shown or pre-filled — a blank password keeps
// it, and it must be typed again when the username or login URL changes so
// the new details can be checked with a real login before anything is saved.
// Saving never starts page discovery.
export function EditAccessibilitySignInDialog({
  appId,
  appUrl,
  signIn,
  onClose,
  onSaved,
}: {
  appId: string
  appUrl: string
  signIn: AccessibilitySignInRead
  onClose: () => void
  onSaved: (saved: AccessibilitySignInRead) => void
}) {
  const [requires, setRequires] = useState(signIn.requires_sign_in)
  const [loginUrl, setLoginUrl] = useState(signIn.login_url ?? '')
  const [username, setUsername] = useState(signIn.username ?? '')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState<ValidationProgress | 'Saving' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const requiresChanged = requires !== signIn.requires_sign_in
  const loginUrlChanged = requires && !same(loginUrl, signIn.login_url ?? '')
  const usernameChanged = requires && username.trim() !== (signIn.username ?? '')
  const passwordEntered = requires && password.trim() !== ''
  const dirty = requiresChanged || loginUrlChanged || usernameChanged || passwordEntered
  // A new password is needed to check new details with a real login.
  const passwordNeeded =
    requires && (!signIn.requires_sign_in || !signIn.password_saved || usernameChanged || loginUrlChanged)

  const domainBlocked = useDomainBlocked(loginUrl, loginUrlChanged && !!loginUrl.trim())
  const closed = useRef(false)
  useEffect(() => {
    closed.current = false
    return () => {
      closed.current = true
    }
  }, [])

  function firstProblem(): string | null {
    if (!requires) return null
    if (!username.trim()) return 'Enter the username'
    if (passwordNeeded && !password.trim()) {
      return signIn.password_saved ? 'Enter the password to check the new details' : 'Enter the password'
    }
    return null
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    if (busy || !dirty || domainBlocked) return
    const problem = firstProblem()
    if (problem) {
      setError(problem)
      return
    }
    setError(null)
    if (requires) {
      setBusy('Validating credentials')
      const verdict = await checkSignIn(
        {
          url: appUrl,
          login_url: loginUrl.trim() || undefined,
          username: username.trim(),
          password: password.trim(),
        },
        () => closed.current,
      )
      if (closed.current) return
      if (verdict !== 'valid') {
        setError(
          verdict === 'invalid'
            ? INVALID_CREDENTIALS_MESSAGE
            : verdict === 'unavailable'
              ? CHECK_UNAVAILABLE_MESSAGE
              : UNCERTAIN_CREDENTIALS_MESSAGE,
        )
        setBusy(null)
        return
      }
    }
    setBusy('Saving')
    const payload: AccessibilitySignInUpdate = {}
    if (requiresChanged) payload.requires_sign_in = requires
    if (requires) {
      if (loginUrlChanged) payload.login_url = loginUrl.trim() || null
      if (usernameChanged) payload.username = username.trim()
      if (passwordEntered) payload.password = password.trim()
    }
    try {
      const saved = await api.updateAccessibilitySignIn(appId, payload)
      if (closed.current) return
      onSaved(saved)
    } catch (err) {
      if (closed.current) return
      setError(
        err instanceof ApiError && err.message === DOMAIN_NOT_APPROVED_CODE
          ? DOMAIN_NOT_APPROVED_MESSAGE
          : err instanceof ApiError && err.message === 'DISCOVERY_RUNNING'
            ? 'Pages are being found right now. Try again when that finishes.'
            : err instanceof ApiError && err.status < 500 && !err.message.startsWith('[object')
              ? err.message
              : 'Could not save these changes.',
      )
      setBusy(null)
    }
  }

  return (
    <EnvironmentModal
      title="Edit sign-in"
      subtitle="The account used to find pages behind sign-in."
      onClose={onClose}
      onSubmit={handleSubmit}
      footer={
        <ModalActions
          onCancel={onClose}
          submitLabel="Save changes"
          busyLabel={busy ?? 'Saving'}
          busy={busy !== null}
          disabled={!dirty || domainBlocked}
        />
      }
    >
      <fieldset disabled={busy !== null} style={{ border: 0, margin: 0, padding: 0, display: 'contents' }}>
        <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, fontSize: 13.5, color: 'var(--fg-1)' }}>
          <span style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            <span style={{ fontWeight: 600 }}>Requires sign-in</span>
            <span style={{ fontSize: 12, color: 'var(--fg-4)' }}>Turn off if every page can be reached without signing in.</span>
          </span>
          <input
            type="checkbox"
            role="switch"
            aria-checked={requires}
            checked={requires}
            onChange={(e) => {
              setRequires(e.target.checked)
              setError(null)
            }}
          />
        </label>
        {requires && (
          <>
            <label className="field">
              <FieldLabel optional>Login URL</FieldLabel>
              <input
                placeholder="Enter the login URL"
                value={loginUrl}
                onChange={(e) => setLoginUrl(e.target.value)}
                style={{ fontFamily: 'var(--font-mono)' }}
              />
              {domainBlocked && (
                <span role="alert" style={{ color: 'var(--danger)', fontSize: 12 }}>
                  {DOMAIN_NOT_APPROVED_MESSAGE}
                </span>
              )}
            </label>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 14 }}>
              <label className="field">
                <FieldLabel required>Username</FieldLabel>
                <input
                  placeholder="Enter the username"
                  autoComplete="off"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                />
              </label>
              <label className="field">
                <FieldLabel required={passwordNeeded}>Password</FieldLabel>
                <PasswordInput
                  placeholder={signIn.password_saved && !passwordNeeded ? 'Enter a new password to change it' : 'Enter the password'}
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  style={inputStyle}
                />
              </label>
            </div>
          </>
        )}
      </fieldset>
      {error && <FieldError>{error}</FieldError>}
    </EnvironmentModal>
  )
}
