import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, DOMAIN_NOT_APPROVED_MESSAGE, api, type AccessibilityApplicationRead } from '../../api'
import { AddAccessibilityApplication } from './AddAccessibilityApplication'

const SAVED: AccessibilityApplicationRead = {
  id: 'a11y-1',
  name: 'Claims Portal',
  url: 'https://claims.example.com/',
  login_url: null,
  environment: 'Staging',
  auth_method: 'none',
  country: 'DE',
  standards: ['wcag22'],
  created_at: '2026-11-23T10:00:00Z',
}

afterEach(() => vi.restoreAllMocks())

function renderForm() {
  const onSaved = vi.fn()
  render(<AddAccessibilityApplication contentWidth={1200} onCancel={vi.fn()} onSaved={onSaved} />)
  return { onSaved }
}

function pickCountry(name: string) {
  fireEvent.focus(screen.getByRole('combobox', { name: /Country/ }))
  fireEvent.mouseDown(screen.getByRole('option', { name: new RegExp(name) }))
}

function fillValid({ signIn = false } = {}) {
  fireEvent.change(screen.getByLabelText(/Application name/), { target: { value: 'Claims Portal' } })
  fireEvent.change(screen.getByLabelText(/Deployed URL/), { target: { value: 'https://claims.example.com' } })
  if (signIn) {
    fireEvent.change(screen.getByLabelText(/Username/), { target: { value: 'qa-account' } })
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: 'pw' } })
  } else {
    fireEvent.click(screen.getByRole('switch', { name: /requires sign-in/ }))
  }
  pickCountry('Germany')
}

describe('AddAccessibilityApplication', () => {
  it('flags every missing required field on submit and saves nothing', () => {
    const create = vi.spyOn(api, 'createAccessibilityApplication')
    const { onSaved } = renderForm()
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    // Name, URL, username, password, country (sign-in is on by default).
    expect(screen.getByRole('alert')).toHaveTextContent('5 fields need attention')
    expect(screen.getByText('Enter an application name')).toBeInTheDocument()
    expect(screen.getByText('Enter the username')).toBeInTheDocument()
    expect(screen.getByText('Select a country')).toBeInTheDocument()
    expect(create).not.toHaveBeenCalled()
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('suggests the standards referenced in the chosen country and adds them', () => {
    renderForm()
    pickCountry('United States')
    fireEvent.click(screen.getByRole('button', { name: 'Add Section 508' }))
    expect(screen.getByRole('button', { name: 'Remove Section 508' })).toBeInTheDocument()
    // Already-added suggestions drop out of the hint.
    expect(screen.queryByRole('button', { name: 'Add Section 508' })).not.toBeInTheDocument()
  })

  it('keeps the summary in step with the form', () => {
    renderForm()
    fireEvent.change(screen.getByLabelText(/Application name/), { target: { value: 'Claims Portal' } })
    fireEvent.change(screen.getByLabelText(/Deployed URL/), { target: { value: 'https://claims.example.com/app' } })
    const summary = screen.getByRole('complementary', { name: 'Setup summary' })
    expect(within(summary).getByText('Claims Portal')).toBeInTheDocument()
    expect(within(summary).getByText('claims.example.com')).toBeInTheDocument()
    expect(within(summary).getByText('WCAG 2.2')).toBeInTheDocument()
  })

  it('saves without credentials when sign-in is off', async () => {
    const create = vi.spyOn(api, 'createAccessibilityApplication').mockResolvedValue(SAVED)
    const { onSaved } = renderForm()
    fillValid()
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(SAVED))
    expect(create).toHaveBeenCalledWith({
      name: 'Claims Portal',
      url: 'https://claims.example.com',
      environment: 'Staging',
      country: 'DE',
      standards: ['wcag22'],
      discovery_required: true,
      auth_method: 'none',
    })
  })

  it('Find pages automatically can be switched off', async () => {
    const create = vi.spyOn(api, 'createAccessibilityApplication').mockResolvedValue(SAVED)
    renderForm()
    fillValid()
    const toggle = screen.getByRole('switch', { name: 'Find pages automatically' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(toggle)
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({ discovery_required: false })
  })

  it('page discovery being unavailable keeps the form and what was typed', async () => {
    vi.spyOn(api, 'createAccessibilityApplication').mockRejectedValue(new ApiError('ACCESSIBILITY_UNAVAILABLE', 503))
    const { onSaved } = renderForm()
    fillValid()
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    expect(await screen.findByRole('alert')).toHaveTextContent("Page discovery isn't available right now. Try again shortly.")
    expect(screen.getByLabelText(/Application name/)).toHaveValue('Claims Portal')
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('sends the sign-in details when sign-in is on', async () => {
    const create = vi.spyOn(api, 'createAccessibilityApplication').mockResolvedValue(SAVED)
    renderForm()
    fillValid({ signIn: true })
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({ auth_method: 'standard_login', username: 'qa-account', password: 'pw', login_url: null })
  })

  it('shows the API error and keeps what was typed', async () => {
    vi.spyOn(api, 'createAccessibilityApplication').mockRejectedValue(new ApiError('Base URL did not respond — confirm it is deployed.', 422))
    const { onSaved } = renderForm()
    fillValid()
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Base URL did not respond')
    expect(screen.getByLabelText(/Application name/)).toHaveValue('Claims Portal')
    expect(onSaved).not.toHaveBeenCalled()
  })

  it('explains an unapproved domain', async () => {
    vi.spyOn(api, 'createAccessibilityApplication').mockRejectedValue(new ApiError('DOMAIN_NOT_APPROVED', 403))
    renderForm()
    fillValid()
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(DOMAIN_NOT_APPROVED_MESSAGE)
  })
})
