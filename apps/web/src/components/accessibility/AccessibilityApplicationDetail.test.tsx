import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  ApiError,
  api,
  type AccessibilityApplicationRead,
  type AccessibilityDiscoveryRead,
  type AccessibilityPageRead,
} from '../../api'
import { AccessibilityApplicationDetail } from './AccessibilityApplicationDetail'

const APP: AccessibilityApplicationRead = {
  id: '6f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b',
  name: 'Claims Portal',
  url: 'https://claims.example.com/',
  login_url: null,
  environment: 'Staging',
  auth_method: 'none',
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

function run(overrides: Partial<AccessibilityDiscoveryRead> = {}): AccessibilityDiscoveryRead {
  return {
    id: 'run-1',
    status: 'complete',
    stage: 'finishing',
    pages_visited: 2,
    pages_failed: 0,
    pages_need_browser: 0,
    pages_need_sign_in: 0,
    not_visited: 0,
    pages_rendered: 0,
    sign_in_status: null,
    limitations: [],
    limitation_codes: [],
    failure_reason: null,
    created_at: '2026-11-26T10:00:00Z',
    finished_at: '2026-11-26T10:02:00Z',
    ...overrides,
  }
}

function page(path: string, overrides: Partial<AccessibilityPageRead> = {}): AccessibilityPageRead {
  return {
    id: `p${path}`,
    url: `https://claims.example.com${path}`,
    url_pattern: path,
    title: `Title ${path}`,
    sources: ['link'],
    discovery_method: 'http',
    strategy_decision: 'HTTP_SUFFICIENT',
    strategy_reason_code: 'server_rendered',
    strategy_reason: 'Read over HTTP.',
    visit_status: 'visited',
    http_status: 200,
    fetch_error: null,
    browser_status: null,
    included: true,
    in_latest_discovery: true,
    last_seen_at: null,
    ...overrides,
  }
}

function setup({
  app = APP,
  latest = null as AccessibilityDiscoveryRead | null,
  pages = [] as AccessibilityPageRead[],
  onOpenSettings = vi.fn() as (() => void) | undefined,
} = {}) {
  vi.spyOn(api, 'getAccessibilityApplication').mockResolvedValue(app)
  vi.spyOn(api, 'getLatestAccessibilityDiscovery').mockResolvedValue(latest)
  vi.spyOn(api, 'listAccessibilityPages').mockResolvedValue(pages)
  render(<AccessibilityApplicationDetail appId={app.id} onBack={vi.fn()} onOpenSettings={onOpenSettings} />)
}

beforeEach(() => vi.useRealTimers())
afterEach(() => vi.restoreAllMocks())

describe('AccessibilityApplicationDetail', () => {
  it('before the first run: says what Find pages does and starts it', async () => {
    setup()
    expect(await screen.findByText(/we never click buttons or submit forms/)).toBeInTheDocument()
    const start = vi.spyOn(api, 'findAccessibilityPages').mockResolvedValue(run({ status: 'running', pages_visited: 0 }))
    fireEvent.click(screen.getByRole('button', { name: 'Find pages' }))
    await waitFor(() => expect(start).toHaveBeenCalledWith(APP.id))
    expect(await screen.findByText('Finding pages')).toBeInTheDocument()
  })

  it('while running: live count and Stop', async () => {
    setup({ latest: run({ status: 'running', pages_visited: 37 }) })
    expect(await screen.findByText('37 pages found')).toBeInTheDocument()
    const stop = vi.spyOn(api, 'stopAccessibilityDiscovery').mockResolvedValue(run({ status: 'cancelled', pages_visited: 37 }))
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(stop).toHaveBeenCalledWith(APP.id, 'run-1'))
    expect(await screen.findByText(/Stopped\. 37 pages were found/)).toBeInTheDocument()
  })

  it('polls while running and stops polling when finished', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setup({ latest: run({ status: 'running', pages_visited: 1 }) })
    await screen.findByText('1 page found')
    vi.mocked(api.getLatestAccessibilityDiscovery).mockResolvedValue(run({ status: 'complete', pages_visited: 4 }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100)
    })
    expect(await screen.findByText('Found 4 pages.')).toBeInTheDocument()
    const calls = vi.mocked(api.getLatestAccessibilityDiscovery).mock.calls.length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6500)
    })
    expect(vi.mocked(api.getLatestAccessibilityDiscovery).mock.calls.length).toBe(calls)
  })

  it('complete: the found pages, with Find pages again', async () => {
    setup({ latest: run(), pages: [page('/'), page('/about')] })
    expect(await screen.findByText('Found 2 pages.')).toBeInTheDocument()
    const included = screen.getByRole('region', { name: 'Included pages' })
    expect(within(included).getByText('/about')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Find pages again/ })).toBeInTheDocument()
  })

  it('incomplete: says so, with one line per limitation, and tags the pages', async () => {
    setup({
      latest: run({
        status: 'incomplete',
        limitations: ['Stopped at the page limit; 3 more links weren\'t checked.', '1 pages need a browser to explore; browser discovery isn\'t available yet.'],
        limitation_codes: ['max_pages', 'needs_browser'],
      }),
      pages: [
        page('/', { strategy_decision: 'BROWSER_REQUIRED', strategy_reason_code: 'spa_shell', strategy_reason: 'Empty shell.' }),
        page('/account', { strategy_decision: 'BROWSER_REQUIRED', strategy_reason_code: 'sign_in_required', strategy_reason: 'Behind sign-in.' }),
        page('/broken', { visit_status: 'failed', included: false, strategy_decision: 'FAILED', strategy_reason: 'The page answered with HTTP 500.' }),
        page('/later', { visit_status: 'not_visited', included: false, strategy_decision: null }),
      ],
    })
    expect(await screen.findByText('Incomplete')).toBeInTheDocument()
    expect(screen.getByText(/Stopped at the page limit/)).toBeInTheDocument()
    expect(screen.getByText('Needs a browser')).toHaveAttribute('title', 'Empty shell.')
    expect(screen.getByText('Behind sign-in')).toBeInTheDocument()
    expect(screen.getByText(/Not checked \(limit reached\)/)).toBeInTheDocument()
    expect(screen.getByText('Excluded', { selector: 'summary' })).toBeInTheDocument()
    expect(screen.getByText('The page answered with HTTP 500.')).toBeInTheDocument()
  })

  it.each([
    ['cancelled', null, /Stopped\./],
    ['failed', 'worker_unavailable', /Page discovery isn't running right now/],
    ['failed', 'unreachable', /didn't respond/],
  ] as const)('%s (%s) explains the cause and offers the next step', async (status, reason, text) => {
    setup({ latest: run({ status, failure_reason: reason, pages_visited: status === 'cancelled' ? 3 : 0 }) })
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: status === 'failed' ? /Try again/ : /Find pages again/ })).toBeInTheDocument()
  })

  it('the include toggle saves and reloads the list', async () => {
    setup({ latest: run({ status: 'incomplete' }), pages: [page('/later', { visit_status: 'not_visited', included: false })] })
    const toggle = vi.spyOn(api, 'setAccessibilityPageIncluded').mockResolvedValue(page('/later', { included: true }))
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Include /later in scans' }))
    await waitFor(() => expect(toggle).toHaveBeenCalledWith(APP.id, 'p/later', true))
    expect(vi.mocked(api.listAccessibilityPages).mock.calls.length).toBeGreaterThan(1)
  })

  it('folds pages that share a pattern', async () => {
    const orders = [1, 2, 3].map((n) => page(`/orders/${n}`, { url_pattern: '/orders/{id}' }))
    setup({ latest: run(), pages: orders })
    expect(await screen.findByText('/orders/{id}')).toBeInTheDocument()
    expect(screen.getByText('· 3 pages')).toBeInTheDocument()
  })

  it('a sign-in application says it signs in first', async () => {
    setup({ app: { ...APP, auth_method: 'standard_login' } })
    expect(await screen.findByText("We'll sign in with the saved details to find pages behind sign-in.")).toBeInTheDocument()
    expect(screen.queryByText(/can't be found yet/)).not.toBeInTheDocument()
  })

  it('says when the run signed in and how many pages a browser opened', async () => {
    setup({ latest: run({ sign_in_status: 'signed_in', pages_rendered: 3 }) })
    expect(await screen.findByText('Signed in')).toBeInTheDocument()
    expect(screen.getByText('3 pages were opened in a browser to find links built with JavaScript.')).toBeInTheDocument()
  })

  it('a failed sign-in links to the sign-in settings', async () => {
    const onOpenSettings = vi.fn()
    setup({
      latest: run({
        status: 'incomplete',
        sign_in_status: 'failed',
        limitations: ["Couldn't sign in with the saved details. Check them in Settings, then find pages again."],
        limitation_codes: ['sign_in_failed'],
      }),
      onOpenSettings,
    })
    expect(await screen.findByText("Couldn't sign in")).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Check sign-in details' }))
    expect(onOpenSettings).toHaveBeenCalled()
  })

  it('an unconfirmed sign-in is never shown as signed in', async () => {
    setup({ latest: run({ status: 'incomplete', sign_in_status: 'uncertain' }) })
    expect(await screen.findByText("Sign-in couldn't be confirmed")).toBeInTheDocument()
    expect(screen.queryByText('Signed in')).not.toBeInTheDocument()
  })

  it('a page opened in a browser is marked and loses its warning tag', async () => {
    setup({
      latest: run(),
      pages: [
        page('/app', { strategy_decision: 'BROWSER_REQUIRED', strategy_reason_code: 'spa_shell', browser_status: 'rendered', discovery_method: 'browser' }),
        page('/later', { strategy_decision: 'BROWSER_REQUIRED', strategy_reason_code: 'spa_shell', browser_status: 'skipped_budget' }),
      ],
    })
    const rendered = (await screen.findByText('/app')).closest('li')!
    expect(within(rendered).getByText('Opened in a browser')).toBeInTheDocument()
    expect(within(rendered).queryByText('Needs a browser')).not.toBeInTheDocument()
    const skipped = screen.getByText('/later').closest('li')!
    expect(within(skipped).getByText('Needs a browser')).toBeInTheDocument()
  })

  it('shows Signing in while the run signs in, and opens Settings from the header', async () => {
    const onOpenSettings = vi.fn()
    setup({ latest: run({ status: 'running', stage: 'signing_in' }), onOpenSettings })
    expect(await screen.findByText('Signing in with the saved details')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Settings' }))
    expect(onOpenSettings).toHaveBeenCalled()
  })

  it('page discovery being unavailable is said plainly', async () => {
    setup()
    vi.spyOn(api, 'findAccessibilityPages').mockRejectedValue(new ApiError('ACCESSIBILITY_UNAVAILABLE', 503))
    fireEvent.click(await screen.findByRole('button', { name: 'Find pages' }))
    expect(await screen.findByRole('alert')).toHaveTextContent("Page discovery isn't available right now. Try again shortly.")
  })

  it('adds a page by hand', async () => {
    setup({ latest: run() })
    const add = vi.spyOn(api, 'addAccessibilityPage').mockResolvedValue(page('/pricing', { sources: ['added'] }))
    const input = await screen.findByPlaceholderText('Enter a page URL on this application')
    fireEvent.change(input, { target: { value: '/pricing' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add page' }))
    await waitFor(() => expect(add).toHaveBeenCalledWith(APP.id, '/pricing'))
  })

  it('a viewer sees the pages but changes nothing', async () => {
    setup({ app: { ...APP, my_role: 'viewer' }, latest: run(), pages: [page('/')] })
    expect(await screen.findByText('Found 2 pages.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Find pages again/ })).not.toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Include / in scans' })).toBeDisabled()
    expect(screen.queryByPlaceholderText('Enter a page URL on this application')).not.toBeInTheDocument()
  })
})
