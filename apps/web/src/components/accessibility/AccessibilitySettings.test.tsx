import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api, type AccessibilityApplicationRead, type AccessibilitySignInRead } from '../../api'
import { AccessibilitySettings } from './AccessibilitySettings'
import { CHECK_UNAVAILABLE_MESSAGE } from './EditAccessibilitySignInDialog'

const APP: AccessibilityApplicationRead = {
  id: '6f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b',
  name: 'Claims Portal',
  url: 'https://claims.example.com/',
  login_url: 'https://claims.example.com/login',
  environment: 'Staging',
  auth_method: 'standard_login',
  country: 'US',
  standards: ['wcag22'],
  created_at: '2026-11-23T10:00:00Z',
  my_role: 'app_admin',
  added_by_name: 'Ada',
  added_by_me: true,
  shared_with_me: false,
  shared_with_count: 0,
  discovery_required: true,
  latest_discovery: null,
}

const SIGN_IN: AccessibilitySignInRead = {
  requires_sign_in: true,
  login_url: 'https://claims.example.com/login',
  username: 'tester@claims.example.com',
  password_saved: true,
}

afterEach(() => {
  vi.restoreAllMocks()
})

async function open({ app = APP, signIn = SIGN_IN, onFindPages = vi.fn().mockResolvedValue(undefined) } = {}) {
  const get = vi.spyOn(api, 'getAccessibilitySignIn').mockResolvedValue(signIn)
  render(<AccessibilitySettings app={app} onFindPages={onFindPages} />)
  fireEvent.click(screen.getByRole('button', { name: 'Configure Sign-in' }))
  await screen.findByTestId('a11y-sign-in-card')
  return { get, onFindPages }
}

function editDialog() {
  fireEvent.click(screen.getByRole('button', { name: 'Edit' }))
  return screen.getByRole('dialog', { name: 'Edit sign-in' })
}

function checkSays(status: 'valid' | 'invalid') {
  const start = vi.spyOn(api, 'startCredentialCheck').mockResolvedValue({ check_id: 'c1' } as never)
  vi.spyOn(api, 'getCredentialCheck').mockResolvedValue({ status } as never)
  return start
}

describe('AccessibilitySettings', () => {
  it('shows the sign-in details with the password masked and no way to reveal it', async () => {
    await open()
    const card = screen.getByTestId('a11y-sign-in-card')
    expect(within(card).getByText('https://claims.example.com/login')).toBeInTheDocument()
    expect(within(card).getByText('tester@claims.example.com')).toBeInTheDocument()
    expect(within(card).getByLabelText('Password saved')).toHaveTextContent('••••••••••')
    expect(screen.queryByRole('button', { name: /show password/i })).not.toBeInTheDocument()
  })

  it.each(['viewer', 'contributor'] as const)('a %s sees it read-only', async (role) => {
    await open({ app: { ...APP, my_role: role } })
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.getByText('Only application admins can change sign-in details.')).toBeInTheDocument()
  })

  it('never pre-fills the saved password', async () => {
    await open()
    const dialog = editDialog()
    const password = within(dialog).getByPlaceholderText('Enter a new password to change it')
    expect(password).toHaveValue('')
    expect(within(dialog).getByPlaceholderText('Enter the username')).toHaveValue('tester@claims.example.com')
  })

  it('needs the password again when the username changes, before any check', async () => {
    await open()
    const start = vi.spyOn(api, 'startCredentialCheck')
    const update = vi.spyOn(api, 'updateAccessibilitySignIn')
    const dialog = editDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('Enter the username'), { target: { value: 'new@claims.example.com' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Enter the password to check the new details')
    expect(start).not.toHaveBeenCalled()
    expect(update).not.toHaveBeenCalled()
  })

  it('checks a real login first, then saves only what changed', async () => {
    const { onFindPages } = await open()
    const start = checkSays('valid')
    const update = vi.spyOn(api, 'updateAccessibilitySignIn').mockResolvedValue(SIGN_IN)
    const find = vi.spyOn(api, 'findAccessibilityPages')
    const dialog = editDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('Enter a new password to change it'), { target: { value: 'new-secret' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))

    await waitFor(() => expect(update).toHaveBeenCalledWith(APP.id, { password: 'new-secret' }))
    expect(start).toHaveBeenCalledWith({
      url: APP.url,
      login_url: 'https://claims.example.com/login',
      username: 'tester@claims.example.com',
      password: 'new-secret',
    })
    expect(start.mock.invocationCallOrder[0]).toBeLessThan(update.mock.invocationCallOrder[0])
    expect(await screen.findByText('Sign-in details saved. Find pages again to use them.')).toBeInTheDocument()
    // Saving never starts discovery; the button does.
    expect(find).not.toHaveBeenCalled()
    expect(onFindPages).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Find pages again' }))
    await waitFor(() => expect(onFindPages).toHaveBeenCalled())
  })

  it('rejected credentials are not saved', async () => {
    await open()
    checkSays('invalid')
    const update = vi.spyOn(api, 'updateAccessibilitySignIn')
    const dialog = editDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('Enter a new password to change it'), { target: { value: 'wrong' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('The username or password is incorrect')
    expect(update).not.toHaveBeenCalled()
  })

  it('says plainly when the check can’t run (Functional Testing worker down) and saves nothing', async () => {
    await open()
    vi.spyOn(api, 'startCredentialCheck').mockRejectedValue(new ApiError('DISCOVERY_UNAVAILABLE', 503))
    const update = vi.spyOn(api, 'updateAccessibilitySignIn')
    const dialog = editDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('Enter a new password to change it'), { target: { value: 'new-secret' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(CHECK_UNAVAILABLE_MESSAGE)
    expect(update).not.toHaveBeenCalled()
  })

  it('turning sign-in off needs no check', async () => {
    await open()
    const start = vi.spyOn(api, 'startCredentialCheck')
    const update = vi
      .spyOn(api, 'updateAccessibilitySignIn')
      .mockResolvedValue({ requires_sign_in: false, login_url: null, username: null, password_saved: false })
    const dialog = editDialog()
    fireEvent.click(within(dialog).getByRole('switch'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(update).toHaveBeenCalledWith(APP.id, { requires_sign_in: false }))
    expect(start).not.toHaveBeenCalled()
    expect(await screen.findByText('Every page is found without signing in.')).toBeInTheDocument()
  })

  it('a click outside the dialog does not close it', async () => {
    await open()
    const dialog = editDialog()
    fireEvent.click(dialog.parentElement!)
    expect(screen.getByRole('dialog', { name: 'Edit sign-in' })).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog', { name: 'Edit sign-in' })).not.toBeInTheDocument()
  })

  it('a running discovery blocks the change with a clear message', async () => {
    await open()
    checkSays('valid')
    vi.spyOn(api, 'updateAccessibilitySignIn').mockRejectedValue(new ApiError('DISCOVERY_RUNNING', 409))
    const dialog = editDialog()
    fireEvent.change(within(dialog).getByPlaceholderText('Enter a new password to change it'), { target: { value: 'x' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Pages are being found right now.')
  })
})
