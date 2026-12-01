import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

function mockFetchOnce(body: unknown, ok: boolean, status: number) {
  return vi.fn().mockResolvedValue({
    ok,
    status,
    json: async () => body,
  })
}

afterEach(() => {
  // Explicit, ordered before unstubbing fetch: unmounting while the mock is
  // still in place lets any in-flight request from a still-mounted
  // component (a poll interval, a pending promise) resolve/settle against
  // it and be torn down cleanly, rather than firing later against a
  // restored/undefined `fetch` and leaking a stray `window` event (e.g.
  // `auth:expired`) into whichever test happens to be running next.
  cleanup()
  vi.unstubAllGlobals()
  // App keeps the URL on the current page (appLocation.ts) and reopens it on
  // mount — start every test from `/`, not the last test's page.
  window.history.replaceState({}, '', '/')
})

describe('App', () => {
  it('renders the Landing page when there is no session, with Product and Sign in reachable from it and the default tab title/favicon', async () => {
    vi.stubGlobal('fetch', mockFetchOnce({ detail: 'not signed in' }, false, 401))
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: /Test smarter/ })).toBeTruthy()
    })
    fireEvent.click(screen.getByRole('link', { name: 'Product' }))
    expect(window.location.pathname).toBe('/product')
    expect(screen.getByRole('heading', { level: 1, name: /Rethink Software Testing/ })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Welcome back' })).toBeTruthy()
    })
    expect(window.location.pathname).toBe('/signin')
    window.history.replaceState({}, '', '/')
    expect(document.title).toBe('Vantage')
    expect(document.querySelector('link[rel="icon"]')?.getAttribute('href')).toBe('/favicon.png')
  })

  it('renders Applications with the sidebar shell and avatar menu when signed in, with the default tab title/favicon', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (String(url).endsWith('/home')) return { ok: true, status: 200, json: async () => [] }
        return {
          ok: true,
          status: 200,
          json: async () => ({ name: 'Ada Lovelace', email: 'ada@example.com', role: 'super_admin' }),
        }
      }),
    )
    render(<App />)

    // The global Overview dashboard is the default landing page after sign-in
    // now — navigate into Applications (sidebar) for this test's own concerns
    // (the empty-state copy and the avatar menu), same as a real user would.
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Overview' })).toBeTruthy()
    })
    fireEvent.click(screen.getByText('Applications'))

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Applications' })).toBeTruthy()
    })
    expect(screen.getByText('Add your first application')).toBeTruthy()
    expect(document.title).toBe('Vantage')
    expect(document.querySelector('link[rel="icon"]')?.getAttribute('href')).toBe('/favicon.png')

    fireEvent.click(screen.getByRole('button', { name: 'AL' }))

    expect(screen.getByText('ada@example.com')).toBeTruthy()
    expect(screen.getByRole('menuitem', { name: 'Log out' })).toBeTruthy()
  })

  it('connects an application and lands on its Journeys tab, with the Application section in the sidebar', async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url)
      if (path.endsWith('/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ name: 'Ada Lovelace', email: 'ada@example.com', role: 'super_admin' }),
        }
      }
      if (path.endsWith('/home')) return { ok: true, status: 200, json: async () => [] }
      if (path.endsWith('/applications/test-connection')) {
        return { ok: true, status: 200, json: async () => ({ reachable: true, detail: null }) }
      }
      // "Start discovery" logs in with the entered credentials first (start + poll).
      if (path.endsWith('/applications/verify-credentials')) {
        return { ok: true, status: 202, json: async () => ({ check_id: 'check-1' }) }
      }
      if (path.endsWith('/applications/verify-credentials/check-1')) {
        return { ok: true, status: 200, json: async () => ({ status: 'valid', detail: null }) }
      }
      if (path.endsWith('/applications') && init?.method === 'POST') {
        return {
          ok: true,
          status: 201,
          json: async () => ({
            id: 'app-1',
            name: 'My App',
            url: 'https://staging.example.com',
            environment: 'staging',
            auth_method: 'standard_login',
            created_at: new Date(0).toISOString(),
            discovery_run_id: 'run-1',
            discovery_status: 'running',
            discovery_stage: 'initializing',
          }),
        }
      }
      return { ok: true, status: 200, json: async () => [] }
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    // Global Overview is the default landing page after sign-in — navigate
    // into Applications first, same as a real user would.
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Overview' })).toBeTruthy()
    })
    fireEvent.click(screen.getByText('Applications'))

    await waitFor(() => {
      expect(screen.getByText('Add your first application')).toBeTruthy()
    })
    // Both the topbar CTA and the empty-state's own button are named "Add
    // application" and call the same handler — either works.
    fireEvent.click(screen.getAllByRole('button', { name: 'Add application' })[0])

    fireEvent.change(screen.getByLabelText('Application name'), { target: { value: 'My App' } })
    fireEvent.change(screen.getByLabelText('Deployed URL'), {
      target: { value: 'https://staging.example.com' },
    })
    fireEvent.change(screen.getByLabelText('Environment'), { target: { value: 'staging' } })
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'qa-account' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'qa-password' } })
    // Start discovery checks the URL itself (ConnectAppForm), then the login.
    fireEvent.click(screen.getByRole('button', { name: 'Start' }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Journeys' })).toBeTruthy()
    })
    // The sidebar's Application section names the connected app and shows
    // the full per-app tab set, not just Journeys — "My App" legitimately
    // appears twice (sidebar + the page's own AppIdentityLine breadcrumb).
    expect(screen.getAllByText('My App').length).toBeGreaterThan(0)
    expect(screen.getByText('Scenarios')).toBeTruthy()
    expect(screen.getByText('Record and play')).toBeTruthy()
    // Test suites sits in the sidebar between Test runs and Record and play.
    const sidebar = screen.getAllByText(/^(Test runs|Test suites|Record and play)$/).map((el) => el.textContent)
    expect(sidebar).toEqual(['Test runs', 'Test suites', 'Record and play'])

    // Tab title/favicon are static platform branding — unaffected by the Application.
    expect(document.title).toBe('Vantage')
    expect(document.querySelector('link[rel="icon"]')?.getAttribute('href')).toBe('/favicon.png')
  })

  it('adds an application without exploration, landing on Test cases with no Journeys/Scenarios tabs', async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url)
      if (path.endsWith('/auth/me')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ name: 'Ada Lovelace', email: 'ada@example.com', role: 'super_admin' }),
        }
      }
      if (path.endsWith('/home')) return { ok: true, status: 200, json: async () => [] }
      if (path.endsWith('/applications/test-connection')) {
        return { ok: true, status: 200, json: async () => ({ reachable: true, detail: null }) }
      }
      if (path.endsWith('/applications') && init?.method === 'POST') {
        return {
          ok: true,
          status: 201,
          json: async () => ({
            id: 'app-1',
            name: 'My App',
            url: 'https://staging.example.com',
            environment: 'staging',
            auth_method: 'standard_login',
            created_at: new Date(0).toISOString(),
            discovery_required: false,
            discovery_run_id: null,
            discovery_status: null,
            discovery_stage: null,
          }),
        }
      }
      return { ok: true, status: 200, json: async () => [] }
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Overview' })).toBeTruthy()
    })
    fireEvent.click(screen.getByText('Applications'))
    await waitFor(() => {
      expect(screen.getByText('Add your first application')).toBeTruthy()
    })
    fireEvent.click(screen.getAllByRole('button', { name: 'Add application' })[0])

    fireEvent.change(screen.getByLabelText('Application name'), { target: { value: 'My App' } })
    fireEvent.change(screen.getByLabelText('Deployed URL'), {
      target: { value: 'https://staging.example.com' },
    })
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'qa-account' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'qa-password' } })
    fireEvent.click(screen.getByLabelText('Explore autonomously'))
    fireEvent.click(screen.getByRole('button', { name: 'Test connection' }))
    await screen.findByText('URL is reachable.')
    // The topbar CTA shares this name — the form's own submit is the one to click.
    const submit = screen
      .getAllByRole('button', { name: 'Add application' })
      .find((b) => b.getAttribute('type') === 'submit')!
    fireEvent.click(submit)

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Test cases' })).toBeTruthy()
    })
    expect(screen.queryByRole('heading', { name: 'Journeys' })).toBeNull()
    expect(screen.queryByText('Scenarios')).toBeNull()
    expect(screen.queryByText('Journeys')).toBeNull()
    expect(screen.getByText('Record and play')).toBeTruthy()
  })

  it('resumes an existing application from its Home card, landing on the app view', async () => {
    const APPLICATION = {
      id: 'app-1',
      name: 'My App',
      url: 'https://staging.example.com',
      login_url: null,
      environment: 'staging',
      auth_method: 'standard_login',
      created_at: new Date(0).toISOString(),
      discovery_run_id: 'run-1',
      discovery_status: 'complete',
      discovery_stage: 'analyzed',
      discovery_failure_reason: null,
      journey_count: 2,
      scenario_count: 3,
      scenario_journeys_covered: 2,
      suite_count: 0,
      test_case_count: 0,
      suites_generating_count: 0,
      live_exploration_generating: false,
      last_test_run_status: null,
      last_test_run_created_at: null,
      last_test_run_pass_rate: null,
      last_test_run_health: { tier: 'needs_attention', headline: 'No tests have run yet' },
      test_run_count: 0,
      recent_pass_rates: [],
    }
    const fetchMock = vi.fn((url: string) => {
      const path = String(url)
      if (path.endsWith('/auth/me')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ name: 'Ada Lovelace', email: 'ada@example.com', role: 'super_admin' }),
        })
      }
      if (path.endsWith('/home')) {
        return Promise.resolve({ ok: true, status: 200, json: async () => [APPLICATION] })
      }
      if (path.endsWith('/scenarios')) {
        return Promise.resolve({ ok: true, status: 200, json: async () => [{}, {}, {}] })
      }
      return Promise.resolve({ ok: true, status: 200, json: async () => [] })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<App />)

    // Global Overview is the default landing page after sign-in — navigate
    // into Applications first, same as a real user would.
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Overview' })).toBeTruthy()
    })
    fireEvent.click(screen.getByText('Applications'))

    await waitFor(() => {
      expect(screen.getByText('My App')).toBeTruthy()
    })
    fireEvent.click(screen.getByText('My App'))

    // Two Scenarios already exist for two of two Journeys covered — resume
    // lands on the Scenarios tab (the same "furthest reached" logic the old
    // Stepper-driven resume used, just landing on a tab key now).
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Scenarios' })).toBeTruthy()
    })
  })
  it('a refresh reopens the page in the URL, separately for each module', async () => {
    const APPLICATION = { id: 'app-1', name: 'My App', url: 'https://staging.example.com', discovery_status: 'complete', discovery_engine: 'crawler', auth_method: 'none' }
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) => {
        const path = String(url)
        const body = path.endsWith('/auth/me')
          ? { name: 'Ada Lovelace', email: 'ada@example.com', role: 'admin' }
          : path.endsWith('/applications/app-1')
            ? APPLICATION
            : []
        return Promise.resolve({ ok: true, status: 200, json: async () => body })
      }),
    )

    window.history.replaceState({}, '', '/applications/app-1/suites')
    render(<App />)
    await waitFor(() => {
      expect(screen.getAllByText('My App').length).toBeGreaterThan(0)
    })
    expect(window.location.pathname).toBe('/applications/app-1/suites')
    cleanup()

    window.history.replaceState({}, '', '/accessibility/issues')
    render(<App />)
    await waitFor(() => {
      expect(screen.getByText('Issues is coming soon')).toBeTruthy()
    })
    expect(window.location.pathname).toBe('/accessibility/issues')
  })
})
