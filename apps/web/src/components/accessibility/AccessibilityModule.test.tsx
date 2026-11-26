import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type AccessibilityApplicationRead, type UserRead } from '../../api'
import { AccessibilityModule } from './AccessibilityModule'

const USER = { name: 'Ada Lovelace', email: 'ada@example.com', role: 'admin' } as UserRead

const APP: AccessibilityApplicationRead = {
  id: 'a11y-1',
  name: 'Claims Portal',
  url: 'https://claims.example.com/',
  login_url: null,
  environment: 'Staging',
  auth_method: 'none',
  country: 'US',
  standards: ['wcag22', 's508'],
  created_at: '2026-11-23T10:00:00Z',
}

beforeEach(() => {
  window.history.replaceState({}, '', '/')
  vi.spyOn(api, 'listAccessibilityApplications').mockResolvedValue([])
})
afterEach(() => vi.restoreAllMocks())

function renderModule(user: UserRead = USER) {
  const onSelectModule = vi.fn()
  render(<AccessibilityModule user={user} onSelectModule={onSelectModule} onLogout={vi.fn()} />)
  return { onSelectModule }
}

describe('AccessibilityModule', () => {
  it('opens on the Overview with empty states, not sample data', async () => {
    renderModule()
    expect(screen.getByRole('heading', { name: 'Accessibility Overview' })).toBeInTheDocument()
    expect(screen.getAllByText('No scans yet').length).toBeGreaterThan(0)
    expect(screen.getByText('No score yet')).toBeInTheDocument()
    expect(await screen.findByText('0 of 4 complete')).toBeInTheDocument()
  })

  it('Getting started counts a saved application', async () => {
    vi.mocked(api.listAccessibilityApplications).mockResolvedValue([APP])
    renderModule()
    expect(await screen.findByText('2 of 4 complete')).toBeInTheDocument()
  })

  it('sidebar pages show a coming-soon placeholder with a way back', () => {
    renderModule()
    fireEvent.click(screen.getByRole('button', { name: 'Issues' }))
    expect(screen.getByText('Issues is coming soon')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Back to Overview' }))
    expect(screen.getByRole('heading', { name: 'Accessibility Overview' })).toBeInTheDocument()
  })

  it('New Accessibility Scan says scan setup is not available yet', () => {
    renderModule()
    fireEvent.click(screen.getByRole('button', { name: 'New Accessibility Scan' }))
    expect(screen.getByRole('status')).toHaveTextContent("Scan setup isn't available yet.")
  })

  it('Applications lists saved applications with country and standards', async () => {
    vi.mocked(api.listAccessibilityApplications).mockResolvedValue([APP])
    renderModule()
    const sidebar = screen.getByRole('navigation', { name: 'Accessibility Testing' })
    fireEvent.click(within(sidebar).getByRole('button', { name: 'Applications' }))
    const list = await screen.findByRole('list', { name: 'Applications' })
    expect(within(list).getByText('Claims Portal')).toBeInTheDocument()
    expect(within(list).getByText(/United States/)).toBeInTheDocument()
    expect(within(list).getByText('WCAG 2.2')).toBeInTheDocument()
    expect(within(list).getByText('Section 508')).toBeInTheDocument()
  })

  it('Applications shows an empty state with Add application', async () => {
    window.history.replaceState({}, '', '/accessibility/applications')
    renderModule()
    expect(await screen.findByText('No applications yet')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Add application' })).toHaveLength(2)
  })

  it('a load failure offers a retry', async () => {
    window.history.replaceState({}, '', '/accessibility/applications')
    vi.mocked(api.listAccessibilityApplications).mockRejectedValueOnce(new Error('offline'))
    renderModule()
    expect(await screen.findByText("Applications couldn't be loaded")).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No applications yet')).toBeInTheDocument()
  })

  it('Add application opens the form under Applications, and saving lands on the list', async () => {
    vi.spyOn(api, 'createAccessibilityApplication').mockResolvedValue(APP)
    renderModule()
    fireEvent.click(screen.getByRole('button', { name: 'Add application' }))
    expect(screen.getByRole('heading', { name: 'Add Application' })).toBeInTheDocument()
    expect(window.location.pathname).toBe('/accessibility/applications/new')
    const sidebar = screen.getByRole('navigation', { name: 'Accessibility Testing' })
    expect(within(sidebar).getByRole('button', { name: 'Applications' })).toHaveAttribute('aria-current', 'page')

    fireEvent.change(screen.getByLabelText(/Application name/), { target: { value: 'Claims Portal' } })
    fireEvent.change(screen.getByLabelText(/Deployed URL/), { target: { value: 'https://claims.example.com' } })
    fireEvent.click(screen.getByRole('switch', { name: /requires sign-in/ }))
    fireEvent.focus(screen.getByRole('combobox', { name: /Country/ }))
    fireEvent.mouseDown(screen.getByRole('option', { name: /United States/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Add Application' }))

    const list = await screen.findByRole('list', { name: 'Applications' })
    expect(within(list).getByText('Claims Portal')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/accessibility/applications')
    expect(screen.getByText('Added Claims Portal')).toBeInTheDocument()
  })

  it('Cancel on the form goes to Applications', async () => {
    renderModule()
    fireEvent.click(screen.getByRole('button', { name: 'Add application' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByRole('heading', { name: 'Applications' })).toBeInTheDocument()
  })

  it('hides every Add application action from a viewer', async () => {
    window.history.replaceState({}, '', '/accessibility/applications/new')
    renderModule({ ...USER, role: 'viewer' })
    // The form URL falls back to the list for a viewer.
    expect(await screen.findByText('No applications yet')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Add Application' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add application' })).not.toBeInTheDocument()
    await waitFor(() => expect(api.listAccessibilityApplications).toHaveBeenCalled())
  })

  it('module menu switches to Functional Testing or back to all modules', () => {
    const { onSelectModule } = renderModule()
    fireEvent.click(screen.getByRole('button', { name: /Switch module/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: /Functional Testing/ }))
    expect(onSelectModule).toHaveBeenLastCalledWith('functional')

    fireEvent.click(screen.getByRole('button', { name: /Switch module/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'All modules' }))
    expect(onSelectModule).toHaveBeenLastCalledWith('picker')
  })
})
