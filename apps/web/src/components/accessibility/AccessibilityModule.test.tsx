import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, type AccessibilityApplicationRead, type UserRead } from '../../api'
import { AccessibilityModule } from './AccessibilityModule'

const USER = { name: 'Ada Lovelace', email: 'ada@example.com', role: 'super_admin' } as UserRead

const APP: AccessibilityApplicationRead = {
  id: '6f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b',
  name: 'Claims Portal',
  url: 'https://claims.example.com/',
  login_url: null,
  environment: 'Staging',
  auth_method: 'none',
  country: 'US',
  standards: ['wcag22', 's508'],
  created_at: '2026-11-23T10:00:00Z',
  my_role: 'app_admin',
  added_by_name: 'Ada Lovelace',
  added_by_me: true,
  shared_with_me: false,
  shared_with_count: 0,
  discovery_required: true,
  latest_discovery: null,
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

  it("Add application opens the form under Applications, and saving opens the application's page", async () => {
    vi.spyOn(api, 'createAccessibilityApplication').mockResolvedValue(APP)
    vi.spyOn(api, 'getAccessibilityApplication').mockResolvedValue(APP)
    vi.spyOn(api, 'getLatestAccessibilityDiscovery').mockResolvedValue(null)
    vi.spyOn(api, 'listAccessibilityPages').mockResolvedValue([])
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

    expect(await screen.findByRole('heading', { name: 'Pages to check' })).toBeInTheDocument()
    expect(window.location.pathname).toBe(`/accessibility/applications/${APP.id}`)
    expect(screen.getByText('Added Claims Portal')).toBeInTheDocument()
  })

  it("an application's Settings has its own address and leads back to the application", async () => {
    vi.spyOn(api, 'getAccessibilityApplication').mockResolvedValue(APP)
    vi.spyOn(api, 'getLatestAccessibilityDiscovery').mockResolvedValue(null)
    vi.spyOn(api, 'listAccessibilityPages').mockResolvedValue([])
    window.history.replaceState({}, '', `/accessibility/applications/${APP.id}`)
    renderModule()
    await screen.findByRole('heading', { name: 'Pages to check' })
    fireEvent.click(within(screen.getByRole('main')).getByRole('button', { name: 'Settings' }))

    expect(await screen.findByRole('button', { name: 'Configure Sign-in' })).toBeInTheDocument()
    expect(window.location.pathname).toBe(`/accessibility/applications/${APP.id}/settings`)
    const crumbs = screen.getByRole('navigation', { name: 'Breadcrumb' })
    fireEvent.click(within(crumbs).getByRole('button', { name: 'Claims Portal' }))
    expect(await screen.findByRole('heading', { name: 'Pages to check' })).toBeInTheDocument()
    expect(window.location.pathname).toBe(`/accessibility/applications/${APP.id}`)
  })

  it('Cancel on the form goes to Applications', async () => {
    renderModule()
    fireEvent.click(screen.getByRole('button', { name: 'Add application' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByRole('heading', { name: 'Applications' })).toBeInTheDocument()
  })

  it('a standard user can add an application, as in Functional Testing', async () => {
    window.history.replaceState({}, '', '/accessibility/applications/new')
    renderModule({ ...USER, role: 'standard_user' })
    expect(await screen.findByRole('heading', { name: 'Add Application' })).toBeInTheDocument()
    await waitFor(() => expect(api.listAccessibilityApplications).toHaveBeenCalled())
  })

  it("an application's admin opens Manage access on this module's own access routes", async () => {
    vi.mocked(api.listAccessibilityApplications).mockResolvedValue([APP])
    const listAccessibilityAccess = vi.spyOn(api, 'listAccessibilityAccess').mockResolvedValue([
      { name: 'Ada Lovelace', email: 'ada@example.com', role: 'app_admin', locked: true, reason: 'Added by' },
    ])
    const listAccess = vi.spyOn(api, 'listAccess')
    window.history.replaceState({}, '', '/accessibility/applications')
    renderModule()
    expect(await screen.findByText('Added by you')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'More options for Claims Portal' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Manage access' }))
    await waitFor(() => expect(listAccessibilityAccess).toHaveBeenCalledWith(APP.id))
    expect(listAccess).not.toHaveBeenCalled()
  })

  it('people without admin rights on an application get no row menu', async () => {
    vi.mocked(api.listAccessibilityApplications).mockResolvedValue([
      { ...APP, my_role: 'viewer', added_by_me: false, shared_with_me: true },
    ])
    window.history.replaceState({}, '', '/accessibility/applications')
    renderModule({ ...USER, role: 'standard_user' })
    expect(await screen.findByText('Shared with you by Ada Lovelace')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /More options/ })).not.toBeInTheDocument()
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
