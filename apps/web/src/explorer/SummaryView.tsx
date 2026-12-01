import { useEffect, useRef, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faBullseye, faCircleCheck, faCircleQuestion, faPen } from '@fortawesome/free-solid-svg-icons'
import { LoadingDots } from '../components/LoadingDots'
import { useCanEdit } from '../PermissionsContext'
import { type AppBrief, type ExplorerRun, type ExplorerScreen } from './explorerApi'
import { glassCard, Pill, SectionTitle } from './ui'

// Only what Explorer can stand behind: what the app is, the questions it
// needs answered, and which screens to cover (the whole app unless you untick
// some). Its own task list stays internal: it read as a narrower scope than
// "test everything" and confused people. Its guesses about the business
// (who uses it, business objects and their statuses, expected rules, parts
// that may appear sometimes) are left out of view — they were too often wrong.

const inputStyle: React.CSSProperties = {
  width: '100%',
  boxSizing: 'border-box',
  padding: '7px 10px',
  border: '1px solid var(--border-2)',
  borderRadius: 8,
  fontSize: 13,
  fontFamily: 'inherit',
  color: 'var(--fg)',
  background: 'white',
}

export function SummaryView({
  run,
  screens,
  onSave,
  onConfirm,
}: {
  run: ExplorerRun
  screens: ExplorerScreen[]
  onSave: (brief: AppBrief) => Promise<void>
  onConfirm: () => Promise<void>
}) {
  const [draft, setDraft] = useState<AppBrief>(run.brief ?? {})
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState<'save' | 'confirm' | null>(null)
  // Confirm pressed with a question still open: say why nothing happened.
  const [confirmBlocked, setConfirmBlocked] = useState(false)
  // Why the last change wasn't saved (e.g. the AI guard refused its text).
  const [saveError, setSaveError] = useState<string | null>(null)
  const questionsRef = useRef<HTMLDivElement>(null)
  const editable = useCanEdit() && run.status === 'awaiting_confirmation'

  useEffect(() => {
    if (!editing) setDraft(run.brief ?? {})
  }, [run.brief, editing])

  const set = <K extends keyof AppBrief>(key: K, value: AppBrief[K]) => setDraft((d) => ({ ...d, [key]: value }))

  const persist = async (next: AppBrief): Promise<boolean> => {
    setSaveError(null)
    try {
      await onSave(next)
      return true
    } catch (err) {
      setSaveError(err instanceof Error && err.message ? err.message : 'Could not save the App Summary')
      return false
    }
  }

  const save = async (next: AppBrief = draft) => {
    setBusy('save')
    try {
      if (await persist(next)) setEditing(false)
    } finally {
      setBusy(null)
    }
  }

  const answer = async (index: number, option: string) => {
    const questions = [...(draft.questions_for_you ?? [])]
    questions[index] = { ...questions[index], answer: option }
    const next = { ...draft, questions_for_you: questions }
    setDraft(next)
    if (!editing && editable) await persist(next)
  }

  if (!run.brief) {
    return (
      <div style={{ ...glassCard, padding: 28, fontSize: 13.5, color: 'var(--fg-3)' }}>
        The App Summary appears here once Explorer has finished looking around.
      </div>
    )
  }

  const b = draft
  // Questions can only be answered before the summary is confirmed; after
  // that only the answered ones are worth showing.
  const questions = (b.questions_for_you ?? []).map((q, i) => ({ ...q, i })).filter((q) => editable || q.answer)
  const unanswered = questions.filter((q) => !q.answer).length
  // One tile per screen name; screens behind a choice show under their own name too.
  const tiles = [...new Map(screens.map((s) => [s.name, s])).values()]
  const skipped = new Set(b.skip_screens ?? [])

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ ...glassCard, padding: '22px 24px', display: 'flex', gap: 20, alignItems: 'flex-start', flexWrap: 'wrap', background: 'linear-gradient(135deg, rgba(255,255,255,0.95), color-mix(in srgb, var(--accent-wash) 70%, white))' }}>
        <div style={{ flex: '1 1 360px', minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div>
            {run.brief_confirmed_at ? <Pill tone="ok" icon={faCircleCheck}>Confirmed by you</Pill> : run.status === 'expired' ? <Pill tone="neutral">Expired: not confirmed in time</Pill> : <Pill tone="warn">Waiting for your review</Pill>}
          </div>
          {saveError && (
            <div role="alert" style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--danger)' }}>
              {saveError}
            </div>
          )}
          {editing ? (
            <>
              <input aria-label="Application name" placeholder="Enter the application name" value={b.app_name ?? ''} onChange={(e) => set('app_name', e.target.value)} style={{ ...inputStyle, fontSize: 18, fontWeight: 600 }} />
              <textarea aria-label="One-line description" placeholder="Describe in one sentence what this app is and who it is for" value={b.one_liner ?? ''} onChange={(e) => set('one_liner', e.target.value)} rows={2} style={{ ...inputStyle, resize: 'vertical' }} />
            </>
          ) : (
            <>
              <h2 style={{ margin: 0, fontSize: 22, fontWeight: 650, letterSpacing: '-0.02em', color: 'var(--fg)' }}>{b.app_name}</h2>
              <p style={{ margin: 0, fontSize: 15, lineHeight: '23px', color: 'var(--fg-2)', maxWidth: 820 }}>{b.one_liner}</p>
            </>
          )}
        </div>
        {editable && (
          <div style={{ display: 'flex', gap: 8, flex: 'none' }}>
            {editing ? (
              <>
                <button type="button" className="button-secondary" onClick={() => { setDraft(run.brief ?? {}); setEditing(false) }}>Cancel</button>
                <button type="button" className="button-primary" disabled={busy !== null} onClick={() => save()}>
                  {busy === 'save' ? <LoadingDots label="Saving" /> : 'Save changes'}
                </button>
              </>
            ) : (
              <>
                <button type="button" className="button-secondary" onClick={() => setEditing(true)} style={{ display: 'inline-flex', gap: 7, alignItems: 'center' }}>
                  <FontAwesomeIcon icon={faPen} style={{ fontSize: 11 }} /> Edit
                </button>
                <button
                  type="button"
                  className="button-primary"
                  disabled={busy !== null}
                  onClick={async () => {
                    if (unanswered > 0) {
                      setConfirmBlocked(true)
                      questionsRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
                      return
                    }
                    setBusy('confirm')
                    try {
                      await onConfirm()
                    } finally {
                      setBusy(null)
                    }
                  }}
                  style={{ display: 'inline-flex', gap: 7, alignItems: 'center', animation: 'explorer-attention 1.8s ease-out infinite' }}
                >
                  {busy === 'confirm' ? <LoadingDots label="Confirming" /> : (<><FontAwesomeIcon icon={faCircleCheck} /> Looks right — confirm</>)}
                </button>
                {confirmBlocked && unanswered > 0 && (
                  <span role="alert" style={{ alignSelf: 'center', fontSize: 12.5, fontWeight: 600, color: 'var(--warn-2)' }}>
                    Answer the questions first — they change what Explorer tests.
                  </span>
                )}
              </>
            )}
          </div>
        )}
      </div>

      <div style={{ ...glassCard, padding: '18px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>
        <SectionTitle
          icon={faBullseye}
          aside={tiles.length > 0 ? <span style={{ fontSize: 12, color: 'var(--fg-5)' }}>{tiles.length - tiles.filter((t) => skipped.has(t.name)).length} of {tiles.length} screens included</span> : undefined}
        >
          Goal
        </SectionTitle>
        {editable ? (
          <>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <label htmlFor="explorer-focus" style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg-2)' }}>
                Goal for this run <span style={{ fontWeight: 400, color: 'var(--fg-5)' }}>(optional)</span>
              </label>
              <textarea
                id="explorer-focus"
                rows={2}
                value={b.focus ?? ''}
                onChange={(e) => set('focus', e.target.value)}
                onBlur={() => { if (!editing && (b.focus ?? '') !== (run.brief?.focus ?? '')) void persist(draft) }}
                placeholder="Describe what Explorer should focus on, or leave empty to cover the whole app"
                style={{ ...inputStyle, resize: 'vertical' }}
              />
            </div>
            {tiles.length > 0 && (
              <PagesToLeaveOut
                pages={tiles.map((t) => t.name)}
                selected={[...skipped]}
                onChange={(names) => {
                  const next = { ...draft, skip_screens: names }
                  setDraft(next)
                  if (!editing) void persist(next)
                }}
              />
            )}
          </>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13.5, color: 'var(--fg-2)' }}>
            <div><span style={{ fontWeight: 600 }}>Goal:</span> {b.focus?.trim() || 'The whole app'}</div>
            <div><span style={{ fontWeight: 600 }}>Left out:</span> {skipped.size ? [...skipped].join(', ') : 'Nothing'}</div>
          </div>
        )}
      </div>

      {questions.length > 0 && (
        <div
          ref={questionsRef}
          style={{
            ...glassCard,
            padding: '18px 20px',
            ...(editable && unanswered
              ? { borderColor: 'color-mix(in srgb, var(--warn-2) 40%, transparent)', animation: 'explorer-attention 1.8s ease-out infinite' }
              : {}),
          }}
        >
          <SectionTitle
            icon={faCircleQuestion}
            aside={
              <span style={{ fontSize: 12, color: editable && unanswered ? 'var(--warn-2)' : 'var(--fg-5)', fontWeight: editable && unanswered ? 600 : 400 }}>
                {editable ? (unanswered ? `Pick an answer for ${unanswered} before you confirm` : 'All answered') : 'Your answers'}
              </span>
            }
          >
            Questions for you
          </SectionTitle>
          <div style={{ display: 'flex', flexDirection: 'column' }}>
            {questions.map((q, n) => (
              <SummaryQuestion key={q.i} number={n + 1} question={q.question} screen={q.screen} changes={q.changes} options={q.options} answer={q.answer} editable={editable} onAnswer={(a) => answer(q.i, a)} />
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

// One summary question, easy to scan: numbered, the question on its own
// line, then the choices. "Other" is always there for an answer the choices
// don't cover.
function SummaryQuestion({
  number,
  question,
  screen,
  changes,
  options,
  answer,
  editable,
  onAnswer,
}: {
  number: number
  question: string
  screen?: string
  changes?: string
  options: string[]
  answer?: string
  editable: boolean
  onAnswer: (answer: string) => void
}) {
  const custom = !!answer && !options.includes(answer)
  const [typing, setTyping] = useState(false)
  const [text, setText] = useState(custom ? answer : '')
  const pill = (label: string, chosen: boolean, onClick: () => void) => (
    <button
      key={label}
      type="button"
      disabled={!editable}
      onClick={onClick}
      style={{
        padding: '7px 13px',
        borderRadius: 1000,
        fontSize: 12.5,
        fontFamily: 'inherit',
        fontWeight: chosen ? 600 : 500,
        cursor: editable ? 'pointer' : 'default',
        color: chosen ? 'white' : 'var(--fg-2)',
        background: chosen ? 'var(--accent-2)' : 'white',
        border: `1px solid ${chosen ? 'var(--accent-2)' : 'var(--border-2)'}`,
        transition: 'all 150ms ease',
      }}
    >
      {chosen && <FontAwesomeIcon icon={faCircleCheck} style={{ marginRight: 6, fontSize: 11 }} />}
      {label}
    </button>
  )
  const send = () => text.trim() && onAnswer(text.trim())
  return (
    <div style={{ display: 'flex', gap: 12, padding: '12px 0', borderTop: number > 1 ? '1px solid var(--line)' : 'none' }}>
      <span style={{ flex: 'none', width: 22, height: 22, borderRadius: 1000, background: 'var(--accent-wash)', color: 'var(--accent-2)', fontSize: 12, fontWeight: 700, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}>{number}</span>
      <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
          {screen && <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--fg-5)' }}>On {screen}</span>}
          <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--fg)', lineHeight: '20px' }}>{question}</div>
          {changes && <span style={{ fontSize: 12.5, color: 'var(--fg-4)' }}>Your answer: {changes}</span>}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {editable ? (
            <>
              {options.map((option) => pill(option, answer === option, () => { setTyping(false); onAnswer(option) }))}
              {pill(custom ? `Other: ${answer}` : 'Other', custom || typing, () => setTyping(true))}
            </>
          ) : (
            answer && pill(answer, true, () => {})
          )}
        </div>
        {editable && typing && (
          <div style={{ display: 'flex', gap: 8 }}>
            <input
              className="field"
              aria-label={`Your answer to: ${question}`}
              placeholder="Type your answer, then press Enter"
              autoFocus
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  send()
                  setTyping(false)
                }
              }}
              style={{ flex: 1, fontFamily: 'inherit', fontSize: 13, padding: '8px 10px' }}
            />
            <button type="button" className="button-primary" disabled={!text.trim()} onClick={() => { send(); setTyping(false) }}>
              Save
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

// "Pages to leave out": type a page's name, pick it from the suggestions, and
// it becomes a chip. Explorer plans no missions or scenarios for those pages
// (the same `skip_screens` list the old screenshot checkboxes set). Optional.
// The suggestions sit in the page flow right under the field (never over the
// content below); the shell carries the one focus ring (field-shell/data-bare).
function PagesToLeaveOut({
  pages,
  selected,
  onChange,
}: {
  pages: string[]
  selected: string[]
  onChange: (names: string[]) => void
}) {
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const q = query.trim().toLowerCase()
  const matches = q ? pages.filter((p) => !selected.includes(p) && p.toLowerCase().includes(q)).slice(0, 8) : []
  const add = (name: string) => {
    onChange([...selected, name])
    setQuery('')
    setActive(0)
  }
  const highlight = (name: string) => {
    const at = name.toLowerCase().indexOf(q)
    if (at < 0) return name
    return (
      <>
        {name.slice(0, at)}
        <strong style={{ color: 'var(--accent)', fontWeight: 700 }}>{name.slice(at, at + q.length)}</strong>
        {name.slice(at + q.length)}
      </>
    )
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
        <label htmlFor="explorer-leave-out" style={{ fontSize: 13, fontWeight: 600, color: 'var(--fg-2)' }}>
          Pages to leave out <span style={{ fontWeight: 400, color: 'var(--fg-5)' }}>(optional)</span>
        </label>
        {selected.length > 0 && (
          <span style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--fg-4)' }}>
            {selected.length} page{selected.length === 1 ? '' : 's'} left out
          </span>
        )}
      </div>
      <div
        className="field-shell"
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          gap: 6,
          padding: '6px 8px',
          minHeight: 40,
          border: '1px solid var(--border-2)',
          borderRadius: 8,
          background: 'var(--panel)',
          boxSizing: 'border-box',
          transition: 'border-color 120ms ease, box-shadow 120ms ease',
        }}
      >
        {selected.map((name) => (
          <span
            key={name}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              padding: '3px 4px 3px 10px',
              borderRadius: 1000,
              background: 'var(--accent-wash)',
              border: '1px solid color-mix(in srgb, var(--accent) 25%, transparent)',
              fontSize: 12.5,
              fontWeight: 600,
              color: 'var(--accent-2)',
            }}
          >
            {name}
            <button
              type="button"
              aria-label={`Remove ${name}`}
              onClick={() => onChange(selected.filter((n) => n !== name))}
              style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: 18, height: 18, border: 'none', borderRadius: 1000, background: 'transparent', cursor: 'pointer', color: 'var(--accent-2)', fontSize: 14, lineHeight: 1, padding: 0 }}
            >
              ×
            </button>
          </span>
        ))}
        <input
          id="explorer-leave-out"
          data-bare
          role="combobox"
          aria-expanded={q.length > 0}
          aria-controls="explorer-leave-out-options"
          aria-activedescendant={matches[active] ? `explorer-leave-out-${active}` : undefined}
          autoComplete="off"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            setActive(0)
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown' && matches.length) {
              e.preventDefault()
              setActive((i) => (i + 1) % matches.length)
            } else if (e.key === 'ArrowUp' && matches.length) {
              e.preventDefault()
              setActive((i) => (i - 1 + matches.length) % matches.length)
            } else if (e.key === 'Enter' && matches.length) {
              e.preventDefault()
              add(matches[Math.min(active, matches.length - 1)])
            } else if (e.key === 'Escape') {
              setQuery('')
            } else if (e.key === 'Backspace' && !query && selected.length) {
              onChange(selected.slice(0, -1))
            }
          }}
          placeholder={selected.length ? 'Type to add another page' : 'Type a page name to leave it out'}
          style={{ flex: 1, minWidth: 180, height: 26, border: 'none', outline: 'none', background: 'transparent', font: 'inherit', fontSize: 13.5, color: 'var(--fg-1)', padding: '0 4px' }}
        />
      </div>
      {q.length > 0 && (
        <div
          id="explorer-leave-out-options"
          role="listbox"
          style={{ border: '1px solid var(--line)', borderRadius: 10, background: 'var(--panel)', padding: 4, display: 'flex', flexDirection: 'column', gap: 2 }}
        >
          {matches.length === 0 ? (
            <div style={{ padding: '8px 10px', fontSize: 12.5, color: 'var(--fg-4)' }}>No page matches “{query.trim()}”</div>
          ) : (
            matches.map((name, i) => (
              <div
                key={name}
                id={`explorer-leave-out-${i}`}
                role="option"
                aria-label={name}
                aria-selected={i === active}
                onMouseDown={(e) => e.preventDefault()}
                onMouseEnter={() => setActive(i)}
                onClick={() => add(name)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 10,
                  padding: '8px 10px',
                  borderRadius: 7,
                  cursor: 'pointer',
                  fontSize: 13,
                  color: 'var(--fg-1)',
                  background: i === active ? 'var(--accent-wash)' : 'transparent',
                  transition: 'background 100ms ease',
                }}
              >
                <span>{highlight(name)}</span>
                {i === active && <span aria-hidden="true" style={{ fontSize: 11.5, color: 'var(--accent-2)', fontWeight: 600 }}>Leave out ↵</span>}
              </div>
            ))
          )}
        </div>
      )}
      <div style={{ fontSize: 12, color: 'var(--fg-4)' }}>Explorer won't plan missions or scenarios for these pages.</div>
    </div>
  )
}
