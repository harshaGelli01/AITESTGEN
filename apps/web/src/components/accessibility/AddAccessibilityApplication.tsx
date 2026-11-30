import { useRef, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import {
  faCheck,
  faChevronDown,
  faChevronUp,
  faCircleExclamation,
  faEarthAmericas,
  faPlugCircleCheck,
  faPlus,
  faUniversalAccess,
  faWindowMaximize,
  faXmark,
} from '@fortawesome/free-solid-svg-icons'
import { faLightbulb } from '@fortawesome/free-regular-svg-icons'
import { ApiError, DOMAIN_NOT_APPROVED_CODE, DOMAIN_NOT_APPROVED_MESSAGE, api, type AccessibilityApplicationRead } from '../../api'
import { LoadingDots } from '../LoadingDots'
import { COUNTRIES, EU, STANDARDS, STANDARD_BY_ID, SUGGESTED, type Country } from './standards'

// Add Application (Accessibility Testing design, `#/accessibility/applications/new`).
// Saves to the Accessibility module's own applications (POST
// /accessibility/applications), never to Functional Testing's.

// Which field each error key belongs to, in on-screen order (first invalid gets focus).
const FIELD_ORDER: [string, string][] = [
  ['name', 'f-name'],
  ['url', 'f-url'],
  ['lurl', 'f-lurl'],
  ['user', 'f-user'],
  ['pass', 'f-pass'],
  ['country', 'f-cty'],
  ['stds', 'f-std'],
]

function saveErrorMessage(err: unknown): string {
  if (!(err instanceof ApiError)) return "The application couldn't be saved. Check your connection and try again."
  if (err.message === DOMAIN_NOT_APPROVED_CODE) return DOMAIN_NOT_APPROVED_MESSAGE
  // Nothing was saved: page discovery couldn't start (no accessibility worker).
  if (err.status === 503 && err.message === 'ACCESSIBILITY_UNAVAILABLE') {
    return "Page discovery isn't available right now. Try again shortly."
  }
  // A plain-text detail (e.g. the URL didn't respond) is shown as is; a
  // field-validation list isn't readable, so it gets a general message.
  if (err.status < 500 && typeof err.message === 'string' && !err.message.startsWith('[object')) return err.message
  if (err.status === 422) return 'Some details were not accepted. Check the fields and try again.'
  return "The application couldn't be saved. Try again."
}

const isUrl = (v: string) => /^https?:\/\/[^\s.]+\.[^\s]+/.test(v.trim())

const labelStyle: React.CSSProperties = { fontSize: 11.5, fontWeight: 600, color: 'var(--fg-2)' }
const inputStyle = (invalid: boolean): React.CSSProperties => ({
  height: 38,
  padding: '0 12px',
  borderRadius: 8,
  fontSize: 13.5,
  fontFamily: 'inherit',
  color: 'var(--fg-1)',
  background: 'var(--panel)',
  border: `1px solid ${invalid ? 'var(--bad)' : 'var(--border-2)'}`,
  boxSizing: 'border-box',
  width: '100%',
})
const boxStyle = (invalid: boolean, open: boolean): React.CSSProperties => ({
  display: 'flex',
  alignItems: 'center',
  gap: 10,
  borderRadius: 8,
  background: 'var(--panel)',
  cursor: 'text',
  transition: 'border-color .15s, box-shadow .15s',
  border: `1px solid ${invalid ? 'var(--bad)' : open ? 'var(--accent)' : 'var(--border-2)'}`,
})
const listStyle: React.CSSProperties = {
  position: 'absolute',
  left: 0,
  right: 0,
  top: 'calc(100% + 4px)',
  zIndex: 20,
  margin: 0,
  padding: 4,
  listStyle: 'none',
  overflowY: 'auto',
  borderRadius: 10,
  border: '1px solid var(--border-1)',
  background: 'var(--panel)',
  boxShadow: '0 16px 36px -14px rgba(22,26,38,0.3)',
}
const optionStyle = (active: boolean): React.CSSProperties => ({
  display: 'flex',
  alignItems: 'center',
  gap: 10,
  padding: '8px 10px',
  borderRadius: 7,
  cursor: 'pointer',
  fontSize: 13.5,
  color: 'var(--fg-1)',
  background: active ? 'var(--hover)' : undefined,
})

function FieldError({ id, message }: { id: string; message: string | null }) {
  if (!message) return null
  return (
    <span id={id} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, color: 'var(--bad)' }}>
      <FontAwesomeIcon icon={faCircleExclamation} aria-hidden="true" style={{ fontSize: 10.5, flex: 'none' }} />
      <span style={{ flex: 1, minWidth: 0 }}>{message}</span>
    </span>
  )
}

function SectionHead({ icon, soft, color, id, title, sub }: { icon: typeof faPlus; soft: string; color: string; id: string; title: string; sub: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
      <span aria-hidden="true" style={{ width: 32, height: 32, flex: 'none', borderRadius: 9, background: soft, color, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 13 }}>
        <FontAwesomeIcon icon={icon} />
      </span>
      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 2 }}>
        <h2 id={id} style={{ margin: 0, fontSize: 16, fontWeight: 600, color: 'var(--fg)' }}>{title}</h2>
        <span style={{ fontSize: 12.5, lineHeight: 1.5, color: 'var(--fg-4)', textWrap: 'pretty' }}>{sub}</span>
      </div>
    </div>
  )
}

/** Single-select country combobox: type to filter, arrows + Enter to pick. */
function CountryField({ value, onChange, error, onTouched }: { value: Country | null; onChange: (c: Country) => void; error: string | null; onTouched: () => void }) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const q = query.trim().toLowerCase()
  const list = COUNTRIES.filter((c) => !q || c.name.toLowerCase().includes(q) || c.code.toLowerCase() === q)
  const act = Math.min(active, Math.max(0, list.length - 1))

  const pick = (c: Country) => {
    onChange(c)
    setOpen(false)
    setQuery('')
    onTouched()
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
      <label id="f-cty-l" htmlFor="f-cty" style={labelStyle}>
        Country <span aria-hidden="true" style={{ color: 'var(--bad)' }}>*</span>
      </label>
      <div style={{ position: 'relative' }}>
        <div className="a11y-field" onClick={() => inputRef.current?.focus()} style={{ ...boxStyle(!!error, open), height: 38, padding: '0 12px', boxSizing: 'border-box' }}>
          <FontAwesomeIcon icon={faEarthAmericas} aria-hidden="true" style={{ fontSize: 12.5, color: 'var(--fg-4)' }} />
          <input
            ref={inputRef}
            id="f-cty"
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={open}
            aria-controls="f-cty-list"
            aria-activedescendant={open && list.length ? `cty-opt-${list[act].code}` : undefined}
            aria-required="true"
            aria-invalid={!!error}
            aria-describedby="f-cty-err"
            autoComplete="off"
            value={open ? query : (value?.name ?? '')}
            placeholder={open && value ? value.name : 'Select a country'}
            onChange={(e) => {
              setQuery(e.target.value)
              setOpen(true)
              setActive(0)
            }}
            onFocus={() => {
              setOpen(true)
              setQuery('')
              setActive(value ? Math.max(0, COUNTRIES.indexOf(value)) : 0)
            }}
            onBlur={() => {
              setOpen(false)
              onTouched()
            }}
            onKeyDown={(e) => {
              if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault()
                setOpen(true)
                setActive(Math.max(0, Math.min(list.length - 1, act + (e.key === 'ArrowDown' ? 1 : -1))))
              } else if (e.key === 'Enter') {
                e.preventDefault()
                if (open && list[act]) pick(list[act])
              } else if (e.key === 'Escape') {
                setOpen(false)
                setQuery('')
              }
            }}
            className="a11y-bare-input"
            style={{ flex: 1, minWidth: 0, height: 36, border: 0, padding: 0, background: 'transparent', fontFamily: 'inherit', fontSize: 13.5, color: 'var(--fg-1)' }}
          />
          {!open && value && (
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, fontWeight: 500, padding: '2px 6px', borderRadius: 5, background: 'var(--chip)', color: 'var(--fg-3)' }}>{value.code}</span>
          )}
          <FontAwesomeIcon icon={open ? faChevronUp : faChevronDown} aria-hidden="true" style={{ fontSize: 10, color: 'var(--fg-4)' }} />
        </div>
        {open && (
          <ul id="f-cty-list" role="listbox" aria-labelledby="f-cty-l" style={{ ...listStyle, maxHeight: 260 }}>
            {list.map((c, i) => (
              <li
                key={c.code}
                id={`cty-opt-${c.code}`}
                role="option"
                aria-selected={c.code === value?.code}
                // mousedown, not click: the input's blur would close the list first.
                onMouseDown={(e) => {
                  e.preventDefault()
                  pick(c)
                }}
                onMouseEnter={() => setActive(i)}
                style={{ ...optionStyle(i === act), fontWeight: c.code === value?.code ? 600 : undefined }}
              >
                <span style={{ flex: 1 }}>{c.name}</span>
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--fg-4)' }}>{c.code}</span>
                <span style={{ width: 12 }}>{c.code === value?.code && <FontAwesomeIcon icon={faCheck} aria-hidden="true" style={{ fontSize: 11, color: 'var(--accent)' }} />}</span>
              </li>
            ))}
            {!list.length && (
              <li role="presentation" style={{ padding: '12px 10px', fontSize: 13, color: 'var(--fg-4)' }}>
                No countries match “{query}”
              </li>
            )}
          </ul>
        )}
      </div>
      <FieldError id="f-cty-err" message={error} />
    </div>
  )
}

/** Multi-select standards: chips plus a type-to-filter list of the rest. */
function StandardsField({ selected, onAdd, onRemove, error, onTouched }: { selected: string[]; onAdd: (id: string) => void; onRemove: (id: string) => void; error: string | null; onTouched: () => void }) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)
  const q = query.trim().toLowerCase()
  const list = STANDARDS.filter((s) => !selected.includes(s.id) && (!q || `${s.name} ${s.desc} ${s.region}`.toLowerCase().includes(q)))
  const act = Math.min(active, Math.max(0, list.length - 1))

  const add = (id: string) => {
    onAdd(id)
    setQuery('')
    setActive(0)
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
      <label id="f-std-l" htmlFor="f-std" style={labelStyle}>
        Accessibility Standards <span aria-hidden="true" style={{ color: 'var(--bad)' }}>*</span>
      </label>
      <div style={{ position: 'relative' }}>
        <div
          className="a11y-field"
          onClick={() => inputRef.current?.focus()}
          style={{ ...boxStyle(!!error, open), flexWrap: 'wrap', gap: 6, minHeight: 38, padding: '4px 8px', boxSizing: 'border-box' }}
        >
          {selected.map((id) => (
            <span
              key={id}
              style={{ display: 'inline-flex', alignItems: 'center', gap: 6, height: 26, padding: '0 4px 0 10px', borderRadius: 7, background: 'var(--mod-soft)', border: '1px solid var(--mod-border)', fontSize: 12.5, fontWeight: 600, color: 'var(--fg-1)', whiteSpace: 'nowrap' }}
            >
              {STANDARD_BY_ID[id].name}
              <button
                type="button"
                className="a11y-chip-remove"
                aria-label={`Remove ${STANDARD_BY_ID[id].name}`}
                onMouseDown={(e) => {
                  e.preventDefault()
                  e.stopPropagation()
                  onRemove(id)
                  onTouched()
                }}
                style={{ width: 20, height: 20, border: 0, borderRadius: 5, background: 'transparent', color: 'var(--mod)', cursor: 'pointer', display: 'flex', alignItems: 'center', justifyContent: 'center' }}
              >
                <FontAwesomeIcon icon={faXmark} aria-hidden="true" style={{ fontSize: 10.5 }} />
              </button>
            </span>
          ))}
          <input
            ref={inputRef}
            id="f-std"
            role="combobox"
            aria-autocomplete="list"
            aria-expanded={open}
            aria-controls="f-std-list"
            aria-activedescendant={open && list.length ? `std-opt-${list[act].id}` : undefined}
            aria-required="true"
            aria-invalid={!!error}
            aria-describedby="f-std-hint f-std-err"
            autoComplete="off"
            value={query}
            placeholder={selected.length ? 'Add more standards' : 'Search and select accessibility standards'}
            onChange={(e) => {
              setQuery(e.target.value)
              setOpen(true)
              setActive(0)
            }}
            onFocus={() => setOpen(true)}
            onBlur={() => {
              setOpen(false)
              onTouched()
            }}
            onKeyDown={(e) => {
              if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault()
                setOpen(true)
                setActive(Math.max(0, Math.min(list.length - 1, act + (e.key === 'ArrowDown' ? 1 : -1))))
              } else if (e.key === 'Enter') {
                e.preventDefault()
                if (open && list[act]) add(list[act].id)
              } else if (e.key === 'Escape') {
                setOpen(false)
              } else if (e.key === 'Backspace' && !query && selected.length) {
                onRemove(selected[selected.length - 1])
              }
            }}
            className="a11y-bare-input"
            style={{ flex: '1 1 120px', minWidth: 120, height: 28, border: 0, padding: '0 2px', background: 'transparent', fontFamily: 'inherit', fontSize: 13.5, color: 'var(--fg-1)' }}
          />
        </div>
        {open && (
          <ul id="f-std-list" role="listbox" aria-multiselectable="true" aria-labelledby="f-std-l" style={{ ...listStyle, maxHeight: 280 }}>
            {list.map((s, i) => (
              <li
                key={s.id}
                id={`std-opt-${s.id}`}
                role="option"
                aria-selected="false"
                onMouseDown={(e) => {
                  e.preventDefault()
                  add(s.id)
                }}
                onMouseEnter={() => setActive(i)}
                style={{ ...optionStyle(i === act), padding: '9px 10px' }}
              >
                <span style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 1 }}>
                  <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--fg-1)' }}>{s.name}</span>
                  <span style={{ fontSize: 12, color: 'var(--fg-4)' }}>{s.desc}</span>
                </span>
                <span style={{ fontSize: 11, fontWeight: 600, padding: '2px 7px', borderRadius: 100, background: 'var(--chip)', color: 'var(--fg-3)', whiteSpace: 'nowrap' }}>{s.region}</span>
              </li>
            ))}
            {!list.length && (
              <li role="presentation" style={{ padding: '12px 10px', fontSize: 13, color: 'var(--fg-4)' }}>
                {query ? `No standards match “${query}”` : 'All available standards are selected'}
              </li>
            )}
          </ul>
        )}
      </div>
      <span id="f-std-hint" style={{ fontSize: 12, color: 'var(--fg-4)' }}>Select one or more. Standards are used as a reference for findings.</span>
      <FieldError id="f-std-err" message={error} />
    </div>
  )
}

export function AddAccessibilityApplication({
  contentWidth,
  onCancel,
  onSaved,
}: {
  contentWidth: number
  onCancel: () => void
  onSaved: (app: AccessibilityApplicationRead) => void
}) {
  const [name, setName] = useState('')
  const [env, setEnv] = useState('Staging')
  const [url, setUrl] = useState('')
  const [login, setLogin] = useState(true)
  const [findPages, setFindPages] = useState(true)
  const [loginUrl, setLoginUrl] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [country, setCountry] = useState<Country | null>(null)
  const [standards, setStandards] = useState<string[]>(['wcag22'])
  const [touched, setTouched] = useState<Record<string, boolean>>({})
  const [submitted, setSubmitted] = useState(false)
  const [testing, setTesting] = useState(false)
  const [conn, setConn] = useState<{ ok: boolean; message: string } | null>(null)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  const touch = (k: string) => setTouched((t) => (t[k] ? t : { ...t, [k]: true }))
  const errors: Record<string, string> = {}
  if (!name.trim()) errors.name = 'Enter an application name'
  if (!isUrl(url)) errors.url = 'Enter a valid URL starting with http:// or https://'
  if (!country) errors.country = 'Select a country'
  if (!standards.length) errors.stds = 'Select at least one accessibility standard'
  if (login && loginUrl.trim() && !isUrl(loginUrl)) errors.lurl = 'Enter a valid URL starting with http:// or https://'
  if (login && !username.trim()) errors.user = 'Enter the username'
  if (login && !password.trim()) errors.pass = 'Enter the password'
  const show = (k: string) => ((submitted || touched[k]) && errors[k]) || null
  const errorCount = Object.keys(errors).length

  const twoCol: React.CSSProperties = { display: 'grid', gap: 16, gridTemplateColumns: contentWidth >= 640 ? 'minmax(0, 1fr) minmax(0, 1fr)' : 'minmax(0, 1fr)' }
  const sideBySide = contentWidth >= 980

  const suggestions = country ? (SUGGESTED[country.code] ?? (EU.includes(country.code) ? ['en301549'] : [])).filter((id) => !standards.includes(id)) : []
  const host = (() => {
    try {
      return isUrl(url) ? new URL(url.trim()).host : ''
    } catch {
      return ''
    }
  })()

  const addStandard = (id: string) => {
    setStandards((s) => (s.includes(id) ? s : [...s, id]))
    touch('stds')
  }

  // Same check as Functional Testing's Test connection: is the (login) URL reachable.
  async function testConnection() {
    const target = (login && loginUrl.trim()) || url.trim()
    if (testing) return
    if (!isUrl(target)) {
      setConn({ ok: false, message: 'Enter a valid URL first' })
      return
    }
    setTesting(true)
    setConn(null)
    try {
      const result = await api.testConnection(target)
      setConn({ ok: result.reachable, message: result.reachable ? 'URL is reachable' : (result.detail ?? 'URL is not reachable') })
    } catch (err) {
      setConn({
        ok: false,
        message:
          err instanceof ApiError && err.message === DOMAIN_NOT_APPROVED_CODE
            ? DOMAIN_NOT_APPROVED_MESSAGE
            : err instanceof ApiError
              ? err.message
              : 'Could not reach the server to test this URL.',
      })
    } finally {
      setTesting(false)
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (saving) return
    if (errorCount) {
      setSubmitted(true)
      const first = FIELD_ORDER.find(([k]) => errors[k])
      if (first) document.getElementById(first[1])?.focus()
      return
    }
    setSaving(true)
    setSaveError(null)
    try {
      const saved = await api.createAccessibilityApplication({
        name: name.trim(),
        url: url.trim(),
        environment: env,
        country: country!.code,
        standards,
        discovery_required: findPages,
        ...(login
          ? { auth_method: 'standard_login' as const, login_url: loginUrl.trim() || null, username: username.trim(), password }
          : { auth_method: 'none' as const }),
      })
      onSaved(saved)
    } catch (err) {
      // Everything typed stays; the message says what to fix.
      setSaveError(saveErrorMessage(err))
    } finally {
      setSaving(false)
    }
  }

  const summary: [string, string, boolean][] = [
    ['Application', name.trim() || 'Not set', !name.trim()],
    ['Environment', env, false],
    ['URL', host || 'Not set', !host],
    ['Sign-in', login ? 'Required' : 'Not required', false],
    ['Country', country?.name ?? 'Not set', !country],
    ['Standards', standards.length ? standards.map((id) => STANDARD_BY_ID[id].name).join(', ') : 'None selected', !standards.length],
  ]

  const panel: React.CSSProperties = { borderRadius: 14, border: '1px solid var(--border-1)', background: 'var(--panel)', boxShadow: '0 1px 2px rgba(22,26,38,0.05)' }

  return (
    <div style={{ maxWidth: 1280, margin: '0 auto', padding: '28px clamp(16px, 3vw, 32px) 48px', display: 'flex', flexDirection: 'column', gap: 22 }}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <h1 style={{ margin: 0, fontSize: 26, fontWeight: 600, letterSpacing: '-0.022em', color: 'var(--fg)' }}>Add Application</h1>
        <p style={{ margin: 0, fontSize: 14.5, color: 'var(--fg-4)', textWrap: 'pretty' }}>Configure your application to start evaluating its accessibility against selected standards.</p>
      </div>
      <div style={{ display: 'grid', gap: 18, alignItems: 'start', gridTemplateColumns: sideBySide ? 'minmax(0, 1fr) 300px' : 'minmax(0, 1fr)' }}>
        <form noValidate onSubmit={submit} aria-label="Add application" style={{ ...panel, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          <section aria-labelledby="sec-details" style={{ padding: '22px 24px 24px', display: 'flex', flexDirection: 'column', gap: 18 }}>
            <SectionHead icon={faWindowMaximize} soft="var(--accent-soft)" color="var(--accent)" id="sec-details" title="Application details" sub="Same details as a Functional Testing application." />
            <div style={twoCol}>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
                <label htmlFor="f-name" style={labelStyle}>
                  Application name <span aria-hidden="true" style={{ color: 'var(--bad)' }}>*</span>
                </label>
                <input
                  id="f-name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  onBlur={() => touch('name')}
                  aria-required="true"
                  aria-invalid={!!show('name')}
                  aria-describedby="f-name-err"
                  placeholder="Enter the application name"
                  className="a11y-input"
                  style={inputStyle(!!show('name'))}
                />
                <FieldError id="f-name-err" message={show('name')} />
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
                <label htmlFor="f-env" style={labelStyle}>Environment</label>
                <select id="f-env" value={env} onChange={(e) => setEnv(e.target.value)} className="a11y-input" style={{ ...inputStyle(false), padding: '0 10px' }}>
                  <option>Staging</option>
                  <option>Production</option>
                  <option>QA</option>
                </select>
              </div>
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <label htmlFor="f-url" style={labelStyle}>
                Deployed URL <span aria-hidden="true" style={{ color: 'var(--bad)' }}>*</span>
              </label>
              <input
                id="f-url"
                type="url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                onBlur={() => touch('url')}
                aria-required="true"
                aria-invalid={!!show('url')}
                aria-describedby="f-url-err"
                placeholder="https://"
                className="a11y-input"
                style={{ ...inputStyle(!!show('url')), fontSize: 13, fontFamily: 'var(--font-mono)' }}
              />
              <FieldError id="f-url-err" message={show('url')} />
            </div>
            <div style={{ height: 1, background: 'var(--line)' }} />
            <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
              <button
                type="button"
                role="switch"
                aria-checked={findPages}
                aria-labelledby="f-find-l"
                onClick={() => setFindPages((v) => !v)}
                style={{ position: 'relative', flex: 'none', width: 34, height: 20, marginTop: 1, padding: 0, border: 0, borderRadius: 100, cursor: 'pointer', transition: 'background .2s', background: findPages ? 'var(--accent)' : 'var(--border-2)' }}
              >
                <span style={{ position: 'absolute', top: 3, left: findPages ? 17 : 3, width: 14, height: 14, borderRadius: 100, background: '#fff', boxShadow: '0 1px 2px rgba(0,0,0,0.2)', transition: 'left .2s' }} />
              </button>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <span id="f-find-l" style={{ fontSize: 13.5, fontWeight: 500, color: 'var(--fg-1)' }}>Find pages automatically</span>
                <span style={{ fontSize: 12, color: 'var(--fg-4)' }}>Read the sitemap and follow links to list the pages to check.</span>
              </div>
            </div>
            <div style={{ height: 1, background: 'var(--line)' }} />
            <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12 }}>
              <button
                type="button"
                role="switch"
                aria-checked={login}
                aria-labelledby="f-login-l"
                onClick={() => setLogin((l) => !l)}
                style={{ position: 'relative', flex: 'none', width: 34, height: 20, marginTop: 1, padding: 0, border: 0, borderRadius: 100, cursor: 'pointer', transition: 'background .2s', background: login ? 'var(--accent)' : 'var(--border-2)' }}
              >
                <span style={{ position: 'absolute', top: 3, left: login ? 17 : 3, width: 14, height: 14, borderRadius: 100, background: '#fff', boxShadow: '0 1px 2px rgba(0,0,0,0.2)', transition: 'left .2s' }} />
              </button>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <span id="f-login-l" style={{ fontSize: 13.5, fontWeight: 500, color: 'var(--fg-1)' }}>This application requires sign-in</span>
                <span style={{ fontSize: 12, color: 'var(--fg-4)' }}>Credentials are stored encrypted and injected at discovery and run time only.</span>
              </div>
            </div>
            {login && (
              <div style={{ border: '1px solid var(--border-1)', borderRadius: 10, padding: 18, background: 'var(--panel-2)', display: 'flex', flexDirection: 'column', gap: 16 }}>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <label htmlFor="f-lurl" style={labelStyle}>Login URL</label>
                  <input
                    id="f-lurl"
                    value={loginUrl}
                    onChange={(e) => setLoginUrl(e.target.value)}
                    onBlur={() => touch('lurl')}
                    aria-invalid={!!show('lurl')}
                    aria-describedby="f-lurl-err"
                    placeholder="Enter the login page URL"
                    className="a11y-input"
                    style={{ ...inputStyle(!!show('lurl')), fontSize: 13, fontFamily: 'var(--font-mono)' }}
                  />
                  <FieldError id="f-lurl-err" message={show('lurl')} />
                </div>
                <div style={twoCol}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
                    <label htmlFor="f-user" style={labelStyle}>
                      Username <span aria-hidden="true" style={{ color: 'var(--bad)' }}>*</span>
                    </label>
                    <input
                      id="f-user"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      onBlur={() => touch('user')}
                      aria-required="true"
                      aria-invalid={!!show('user')}
                      aria-describedby="f-user-err"
                      autoComplete="username"
                      placeholder="Service account email"
                      className="a11y-input"
                      style={inputStyle(!!show('user'))}
                    />
                    <FieldError id="f-user-err" message={show('user')} />
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minWidth: 0 }}>
                    <label htmlFor="f-pass" style={labelStyle}>
                      Password <span aria-hidden="true" style={{ color: 'var(--bad)' }}>*</span>
                    </label>
                    <input
                      id="f-pass"
                      type="password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      onBlur={() => touch('pass')}
                      aria-required="true"
                      aria-invalid={!!show('pass')}
                      aria-describedby="f-pass-err"
                      autoComplete="current-password"
                      placeholder="Password or token"
                      className="a11y-input"
                      style={inputStyle(!!show('pass'))}
                    />
                    <FieldError id="f-pass-err" message={show('pass')} />
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    onClick={testConnection}
                    disabled={testing}
                    className="a11y-test-conn"
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 8, height: 30, padding: '0 12px', borderRadius: 8, border: '1px solid rgba(30,150,138,0.35)', background: 'rgba(30,150,138,0.1)', color: 'var(--accent-2)', fontFamily: 'inherit', fontSize: 12, fontWeight: 600, cursor: testing ? 'default' : 'pointer' }}
                  >
                    {testing ? (
                      <LoadingDots label="Testing" />
                    ) : (
                      <>
                        <FontAwesomeIcon icon={faPlugCircleCheck} aria-hidden="true" style={{ fontSize: 11 }} />
                        Test connection
                      </>
                    )}
                  </button>
                  <span role="status" style={{ fontSize: 12, fontWeight: 500, color: conn ? (conn.ok ? 'var(--ok)' : 'var(--bad)') : 'var(--fg-4)' }}>
                    {conn?.message}
                  </span>
                </div>
              </div>
            )}
          </section>

          <section
            aria-labelledby="sec-a11y"
            style={{ padding: '22px 24px 24px', borderTop: '1px solid var(--line)', background: 'linear-gradient(180deg, rgba(238,240,252,0.55), rgba(255,255,255,0) 120px)', display: 'flex', flexDirection: 'column', gap: 18 }}
          >
            <SectionHead
              icon={faUniversalAccess}
              soft="var(--mod-soft)"
              color="var(--mod)"
              id="sec-a11y"
              title="Accessibility Configuration"
              sub="Define the geographical context and accessibility standards that should be considered when evaluating this application."
            />
            <div style={twoCol}>
              <CountryField value={country} onChange={setCountry} error={show('country')} onTouched={() => touch('country')} />
              <StandardsField
                selected={standards}
                onAdd={addStandard}
                onRemove={(id) => setStandards((s) => s.filter((x) => x !== id))}
                error={show('stds')}
                onTouched={() => touch('stds')}
              />
            </div>
            {country && suggestions.length > 0 && (
              <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 10px', padding: '12px 14px', borderRadius: 10, border: '1px dashed var(--mod-border)', background: 'var(--panel)' }}>
                <FontAwesomeIcon icon={faLightbulb} aria-hidden="true" style={{ fontSize: 13, color: 'var(--mod)' }} />
                <span style={{ fontSize: 13, color: 'var(--fg-2)' }}>
                  Commonly referenced in <b style={{ fontWeight: 600, color: 'var(--fg)' }}>{country.name}</b>:
                </span>
                {suggestions.map((id) => (
                  <button
                    key={id}
                    type="button"
                    className="a11y-suggest"
                    aria-label={`Add ${STANDARD_BY_ID[id].name}`}
                    onClick={() => addStandard(id)}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 6, height: 26, padding: '0 10px', borderRadius: 7, border: '1px solid var(--mod-border)', background: 'var(--mod-soft)', color: 'var(--mod)', fontFamily: 'inherit', fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}
                  >
                    <FontAwesomeIcon icon={faPlus} aria-hidden="true" style={{ fontSize: 9.5 }} />
                    {STANDARD_BY_ID[id].name}
                  </button>
                ))}
              </div>
            )}
          </section>

          <div style={{ padding: '16px 24px', borderTop: '1px solid var(--line)', display: 'flex', alignItems: 'center', gap: 10, justifyContent: 'flex-end', flexWrap: 'wrap' }}>
            {submitted && errorCount > 0 ? (
              <span role="alert" style={{ marginRight: 'auto', fontSize: 12.5, color: 'var(--bad)' }}>
                {errorCount === 1 ? '1 field needs attention' : `${errorCount} fields need attention`}
              </span>
            ) : (
              saveError && (
                <span role="alert" style={{ marginRight: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--bad)' }}>
                  <FontAwesomeIcon icon={faCircleExclamation} aria-hidden="true" style={{ fontSize: 11.5 }} />
                  {saveError}
                </span>
              )
            )}
            <button
              type="button"
              className="a11y-btn-secondary"
              onClick={onCancel}
              style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', height: 38, padding: '0 18px', borderRadius: 8, border: '1px solid var(--border-2)', background: 'var(--panel)', fontFamily: 'inherit', fontSize: 13.5, fontWeight: 500, color: 'var(--fg-2)', cursor: 'pointer' }}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="a11y-btn-primary"
              style={{ display: 'inline-flex', alignItems: 'center', gap: 8, height: 38, padding: '0 20px', border: 0, borderRadius: 8, background: 'var(--accent)', color: '#fff', fontFamily: 'inherit', fontSize: 13.5, fontWeight: 600, cursor: saving ? 'default' : 'pointer', boxShadow: 'var(--accent-glow)' }}
            >
              {saving ? (
                <LoadingDots label="Saving" />
              ) : (
                <>
                  <FontAwesomeIcon icon={faPlus} aria-hidden="true" style={{ fontSize: 11 }} />
                  Add Application
                </>
              )}
            </button>
          </div>
        </form>

        <aside aria-labelledby="sum-title" style={{ ...panel, minWidth: 0, ...(sideBySide ? { position: 'sticky', top: 0 } : {}) }}>
          <div style={{ padding: '18px 20px', borderBottom: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 3 }}>
            <h2 id="sum-title" style={{ margin: 0, fontSize: 15, fontWeight: 600, color: 'var(--fg)' }}>Setup summary</h2>
            <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>Updates as you fill in the form.</span>
          </div>
          <dl style={{ margin: 0, padding: '6px 20px 10px' }}>
            {summary.map(([k, v, muted]) => (
              <div key={k} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 16, padding: '11px 0', borderBottom: '1px solid var(--row-line)' }}>
                <dt style={{ fontSize: 12.5, color: 'var(--fg-4)', whiteSpace: 'nowrap' }}>{k}</dt>
                <dd style={{ margin: 0, textAlign: 'right', fontSize: 13, fontWeight: muted ? 400 : 600, color: muted ? 'var(--fg-5)' : 'var(--fg-1)', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{v}</dd>
              </div>
            ))}
          </dl>
          <p style={{ margin: 0, padding: '0 20px 18px', fontSize: 12, lineHeight: 1.5, color: 'var(--fg-4)' }}>
            Findings are mapped to the selected standards for reference. Results support, but do not certify, compliance.
          </p>
        </aside>
      </div>
    </div>
  )
}
