import { useEffect, useRef, useState } from 'react'
import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCircleDot, faCompass, faLayerGroup, faListCheck, faRoute } from '@fortawesome/free-solid-svg-icons'
import { ApiError, api, hasDiscovery, type ActivityItemRead, type ApplicationRead, type UserRead } from './api'
import { AcceptInvite } from './components/AcceptInvite'
import { Activity } from './components/Activity'
import { ConnectAppForm } from './components/ConnectAppForm'
import { DiscoverJourneys } from './components/DiscoverJourneys'
import { ExplorerTab } from './explorer/ExplorerTab'
import { AppBootLoader, GlobalLoadingOverlay } from './components/GlobalLoadingOverlay'
import { Home } from './components/Home'
import { Landing } from './components/Landing'
import { Product } from './components/Product'
import type { PublicPage } from './components/marketing/MarketingChrome'
import { Overview } from './components/Overview'
import { RecordAndPlay } from './components/RecordAndPlay'
import { getRecordingPopupParamsFromUrl, RecordingSessionWindow } from './components/RecordingSessionWindow'
import { ResetPassword } from './components/ResetPassword'
import { OpenAllureReport } from './components/OpenAllureReport'
import { getAllureReportRouteFromUrl, getTestRunRouteFromUrl } from './allureReportRoute'
import { APP_TAB_KEYS, applicationTabPath, type AppLocation, functionalViewPath, parseAppLocation, replacePath } from './appLocation'
import { ReviewScenarios } from './components/ReviewScenarios'
import { Settings } from './components/Settings'
import { ServiceError } from './components/ServiceError'
import { SignIn } from './components/SignIn'
import { TeamMembers } from './components/TeamMembers'
import { MyTeam, Teams } from './components/Teams'
import { TestSuiteResults } from './components/TestSuiteResults'
import { type TestingModule, WorkspaceSelection } from './components/WorkspaceSelection'
import { AccessibilityModule } from './components/accessibility/AccessibilityModule'
import { Toast } from './components/Toast'
import { Workspace, type WorkspaceTab, WORKSPACE_TABS } from './components/workspace/Workspace'
import { TestSuitesPage } from './components/workspace/suites/TestSuitesPage'
import { AppShell, type AppShellTab, type ShellRoute } from './components/shell/AppShell'
import { hasSignedInHint, setSignedInHint } from './signedInHint'
import { PAGE_META, SITE_NAME } from './site'
import { PermissionsProvider } from './PermissionsContext'
import { WorkspaceProvider } from './WorkspaceContext'

// Vantage V2 redesign: AppShell (left sidebar + topbar) wraps every
// signed-in view. Views that used to be separate Stepper-gated wizard
// screens (Discover Journeys, Review Scenarios, the post-generate results
// screen) plus Workspace's own internal tab rail are now one persistent
// per-application tab set living in AppShell's sidebar "Application"
// section — matching the prototype's Overview/Journeys/Scenarios/Test
// cases/Test runs/Record and play/Schedules tabs. Credentials stays
// as an extra tab beyond the prototype's 8 (no prototype-tab home for
// existing per-app credential rotation) and Download project stays folded
// into Test cases (TestSuiteTab already combines suite view + export).
const SHELL_ROUTE_FOR_VIEW: Partial<Record<View, ShellRoute>> = {
  overview: 'overview',
  home: 'apps',
  'connect-app': 'wizard',
  app: 'app',
  settings: 'settings',
  team: 'team',
  teams: 'teams',
  myteam: 'myteam',
  activity: 'activity',
}
const SHELL_CRUMB_FOR_VIEW: Partial<Record<View, string>> = {
  overview: 'Overview',
  home: 'Applications',
  'connect-app': 'Add application',
  settings: 'Settings',
  team: 'Users',
  teams: 'Teams',
  myteam: 'My team',
  activity: 'Activity',
}

function JourneysIcon() {
  return <FontAwesomeIcon icon={faRoute} style={{ fontSize: 15 }} />
}
function ScenariosIcon() {
  return <FontAwesomeIcon icon={faListCheck} style={{ fontSize: 15 }} />
}
function ExplorerIcon() {
  return <FontAwesomeIcon icon={faCompass} style={{ fontSize: 15 }} />
}
function SuitesIcon() {
  return <FontAwesomeIcon icon={faLayerGroup} style={{ fontSize: 15 }} />
}
function RecordIcon() {
  return <FontAwesomeIcon icon={faCircleDot} style={{ fontSize: 15 }} />
}

// journeys/scenarios/record aren't part of Workspace's own tab set (they
// predate it, or have no backend yet) — merged with Workspace's static tab
// list below, then reordered to the prototype's sequence.
const JOURNEYS_TAB = { key: 'journeys', label: 'Journeys', heading: 'Explore Journeys', icon: JourneysIcon }
const SCENARIOS_TAB = { key: 'scenarios', label: 'Scenarios', heading: 'Review Scenarios', icon: ScenariosIcon }
// User-made groups of test cases ("Test suites"), run from Test runs. Not one
// of Workspace's own tabs, same as Record and play.
const SUITES_TAB = { key: 'suites', label: 'Test suites', heading: 'Test suites', icon: SuitesIcon }
const RECORD_TAB = { key: 'record', label: 'Record and play', heading: 'Record and play', icon: RecordIcon }
// Vantage Explorer (docs/vantage-explorer/PLAN.md) — the discovery module.
const EXPLORER_TAB = { key: 'explorer', label: 'Explorer', heading: 'Explorer', icon: ExplorerIcon }
const TAB_ORDER = ['overview', 'journeys', 'explorer', 'scenarios', 'suite', 'runs', 'suites', 'record', 'schedules', 'export', 'settings']

// Invite links point at /accept-invite?token=... — handled before the
// signed-in check below since accepting an invite never requires an
// existing session.
function getInviteTokenFromUrl(): string | null {
  return window.location.pathname === '/accept-invite'
    ? new URLSearchParams(window.location.search).get('token')
    : null
}

// Reset-password links point at /reset-password?token=... — same
// before-the-signed-in-check handling as accept-invite above.
function getResetTokenFromUrl(): string | null {
  return window.location.pathname === '/reset-password'
    ? new URLSearchParams(window.location.search).get('token')
    : null
}

type SignedOutPage = PublicPage | 'signin'

const SIGNED_OUT_PATHS: Record<SignedOutPage, string> = { landing: '/', product: '/product', signin: '/signin' }

function signedOutPageFromUrl(): SignedOutPage {
  const path = window.location.pathname
  // A signed-in page (appLocation.ts) opened without a session signs in
  // first, URL untouched, then reopens that page.
  if (parseAppLocation(path)) return 'signin'
  return path === '/signin' ? 'signin' : path === '/product' ? 'product' : 'landing'
}

function locationFromUrl(): AppLocation | null {
  return parseAppLocation(window.location.pathname)
}

type AppTab = 'journeys' | 'explorer' | 'scenarios' | 'record' | 'suites' | WorkspaceTab

type View = 'overview' | 'home' | 'connect-app' | 'app' | 'settings' | 'team' | 'teams' | 'myteam' | 'activity'

function App() {
  const [user, setUser] = useState<UserRead | null | undefined>(undefined)
  // A network-level failure (fetch never got a response — backend/pods down)
  // isn't an ApiError, so it can't mean "not signed in". Route it to the
  // generic error screen instead of silently bouncing to SignIn.
  const [serviceDown, setServiceDown] = useState(false)
  // The page in the URL (appLocation.ts), applied once signed in — on load,
  // after signing in on that URL, or after a session-expiry sign-in. An
  // application page loads its application first.
  const [pendingLocation, setPendingLocation] = useState<AppLocation | null>(locationFromUrl)
  const [view, setView] = useState<View>(() => {
    const loc = locationFromUrl()
    return loc?.module === 'functional' && 'view' in loc ? loc.view : 'overview'
  })
  // Workspace Selection: the module picker shows right after a sign-in on a
  // plain URL (`/signin`), and from the sidebar's module menu ("All
  // modules"). A refresh stays in whichever module the URL names.
  const [testingModule, setTestingModule] = useState<TestingModule | 'picker'>(() => locationFromUrl()?.module ?? 'functional')
  const [previousView, setPreviousView] = useState<View>('overview')
  const [application, setApplication] = useState<ApplicationRead | null>(null)
  const [inviteToken, setInviteToken] = useState(getInviteTokenFromUrl)
  const [resetToken, setResetToken] = useState(getResetTokenFromUrl)
  // /recording-session?vnc=...&control=...&auth=...&app=... — opened in its
  // own tab by RecordAndPlay.tsx's "Record a flow" flow. Never requires a
  // signed-in session here either: the vnc/control URLs already carry the
  // recording token the service re-validates on every connect.
  const [recordingPopupParams] = useState(getRecordingPopupParamsFromUrl)
  // /applications/:appId/test-runs/:runId/report — the stable link to a run's
  // Allure report. Unlike the routes above it *does* need a session, so it's
  // deliberately absent from the me() effect's skip list: signed out it goes
  // through SignIn (which leaves the URL alone), then opens the report.
  const [allureReportRoute] = useState(getAllureReportRouteFromUrl)
  // /applications/:appId/test-runs/:runId — the run-completed email's "Open
  // in Vantage" link. Also needs a session; handled once signed in (below).
  const [testRunLink, setTestRunLink] = useState(getTestRunRouteFromUrl)
  // Signed out, `/` is the Landing page, `/product` the Product page and
  // `/signin` the SignIn screen. Deep links that need a session (report /
  // test-run links) go straight to SignIn, as does an idle-timeout logout.
  const [signedOutPage, setSignedOutPage] = useState<SignedOutPage>(() =>
    allureReportRoute || testRunLink ? 'signin' : signedOutPageFromUrl(),
  )
  const userRef = useRef(user)
  userRef.current = user
  // Read once at mount: decides only what shows while me() is in flight.
  const [signedInHint] = useState(hasSignedInHint)
  // One-shot: the run the Runs tab opens on after following that link.
  const [openRunId, setOpenRunId] = useState<string | null>(null)
  // Covers logout and resume-application — both involve an API round trip
  // before the screen changes, and users were reading the pause as a hang.
  const [globalLoading, setGlobalLoading] = useState<string | null>(null)
  const [errorToast, setErrorToast] = useState<string | null>(null)
  const [successToast, setSuccessToast] = useState<string | null>(null)
  // Switching workspace, a role that changed, being removed from a team.
  const [workspaceToast, setWorkspaceToast] = useState<string | null>(null)

  // Which per-application tab is active — freely clickable via AppShell's
  // sidebar, no more furthestCount/Stepper gating (the tabs each handle
  // their own "nothing here yet" state, same as Workspace's tabs already
  // did before this merge).
  const [appTab, setAppTab] = useState<AppTab>('journeys')
  // One-shot: the scenario a just-saved recording created — Test cases
  // (TestSuiteTab) brings its row into view and flashes it, then reports it
  // consumed. Cleared on any navigation away from 'suite' or to another
  // application, so a stale one never fires on a later visit.
  const [highlightScenarioId, setHighlightScenarioId] = useState<string | null>(null)
  // Set when a finished authoring run hands over: Test cases opens on its
  // "Author test cases" filter. Cleared like the highlight above.
  const [authoredFilter, setAuthoredFilter] = useState(false)
  useEffect(() => {
    if (appTab !== 'suite') {
      setHighlightScenarioId(null)
      setAuthoredFilter(false)
    }
  }, [appTab])
  useEffect(() => {
    setHighlightScenarioId(null)
  }, [application?.id])
  // Activity is for super admins only: a role that changed mid-session leaves it.
  useEffect(() => {
    if (view === 'activity' && user && user.role !== 'super_admin') setView('overview')
  }, [view, user])
  // An application added without discovery has no Journeys/Scenarios tabs —
  // any path that still points at one (stale tab state, a fallback) lands on
  // Test cases instead of a screen that no longer exists for it.
  useEffect(() => {
    if (application && !hasDiscovery(application) && (appTab === 'journeys' || appTab === 'scenarios')) {
      setAppTab('suite')
    }
  }, [application, appTab])
  // Same one-shot idea for Scenarios: journeys existing is not evidence
  // generation was triggered (Scenarios is a standing sidebar tab, reachable
  // without ever clicking Journeys' Continue) — only this deliberate
  // transition means generation actually started.
  const [justStartedScenarios, setJustStartedScenarios] = useState(false)
  // Set right after Generate: Test cases shows the generation-progress screen.
  const [justGeneratedSuite, setJustGeneratedSuite] = useState(false)
  const [autoTriggerRun, setAutoTriggerRun] = useState(false)
  useEffect(() => {
    if (!errorToast) return
    const timeout = setTimeout(() => setErrorToast(null), 3000)
    return () => clearTimeout(timeout)
  }, [errorToast])

  useEffect(() => {
    if (!successToast) return
    const timeout = setTimeout(() => setSuccessToast(null), 6000)
    return () => clearTimeout(timeout)
  }, [successToast])

  // Fired by api.ts's request() on any 401 that isn't a login attempt —
  // catches an idle-timeout logout (IDLE_TIMEOUT, apps/api/src/api/auth.py)
  // hit mid-session by a background poll, not just the mount-time check
  // below, so a stale tab bounces to Sign In instead of erroring silently.
  useEffect(() => {
    function handleExpired() {
      // The mount-time me() 401 fires this too — only a session that was
      // actually live skips Landing for SignIn.
      if (userRef.current) setSignedOutPage('signin')
      setUser(null)
      setErrorToast('Your session expired from inactivity. Please sign in again.')
    }
    window.addEventListener('auth:expired', handleExpired)
    return () => window.removeEventListener('auth:expired', handleExpired)
  }, [])

  // The hint follows me() and sign-in/out, never the other way round.
  useEffect(() => {
    if (user) setSignedInHint(true)
    else if (user === null) setSignedInHint(false)
  }, [user])

  // A visitor with no signed-in hint gets the (prerendered) public page at
  // once, without waiting on me() — and keeps it if the API is down. A hinted
  // visitor gets the boot loader, as before; me() still decides either way.
  const publicFirst = user === undefined && !signedInHint && (signedOutPage === 'landing' || signedOutPage === 'product')
  const publicTitle = (publicFirst || user === null) && (signedOutPage === 'landing' || signedOutPage === 'product') ? PAGE_META[signedOutPage].title : null
  useEffect(() => {
    document.title = publicTitle ?? SITE_NAME
  }, [publicTitle])

  // Browser Back/Forward between the signed-out pages.
  useEffect(() => {
    function handlePopState() {
      setSignedOutPage(signedOutPageFromUrl())
    }
    window.addEventListener('popstate', handlePopState)
    return () => window.removeEventListener('popstate', handlePopState)
  }, [])

  useEffect(() => {
    if (inviteToken || resetToken || recordingPopupParams) return
    api
      .me()
      .then(setUser)
      .catch((err) => {
        if (err instanceof ApiError) {
          setUser(null)
        } else {
          setServiceDown(true)
        }
      })
  }, [inviteToken, resetToken, recordingPopupParams])

  // Both lookups go through the normal org-scoped endpoints, so a link to
  // another organization's (or a deleted) run just 404s into a toast.
  useEffect(() => {
    if (!user || !testRunLink) return
    const { applicationId, testRunId } = testRunLink
    setTestRunLink(null)
    window.history.replaceState({}, '', '/signin')
    setGlobalLoading('Opening test run')
    Promise.all([api.getApplication(applicationId), api.getTestRun(applicationId, testRunId)])
      .then(([app]) => {
        setApplication(app)
        setJustGeneratedSuite(false)
        setAutoTriggerRun(false)
        setOpenRunId(testRunId)
        setAppTab('runs')
        setView('app')
      })
      .catch(() => setErrorToast("That test run couldn't be opened. It may have been deleted."))
      .finally(() => setGlobalLoading(null))
  }, [user, testRunLink])

  useEffect(() => {
    if (!user || !pendingLocation) return
    const loc = pendingLocation
    const isAdmin = user.role === 'super_admin'
    setTestingModule(loc.module)
    if (loc.module !== 'functional') {
      setPendingLocation(null)
      return
    }
    if ('view' in loc) {
      // Pages this role doesn't have fall back to Overview (super admin only, as in the sidebar).
      const allowed = !((loc.view === 'team' || loc.view === 'teams' || loc.view === 'activity') && !isAdmin)
      setView(allowed ? loc.view : 'overview')
      setPendingLocation(null)
      return
    }
    api
      .getApplication(loc.applicationId)
      .then((app) => {
        // A viewer of this application has no Record or Export tab.
        const viewerOfApp = app.my_role === 'viewer'
        const tab = !APP_TAB_KEYS.includes(loc.tab) || (viewerOfApp && (loc.tab === 'record' || loc.tab === 'export'))
          ? 'overview'
          : app.discovery_engine === 'explorer' && (loc.tab === 'journeys' || loc.tab === 'scenarios')
            ? 'explorer'
            : loc.tab
        setApplication(app)
        setAppTab(tab as AppTab)
        setView('app')
      })
      .catch(() => {
        setView('home')
        setErrorToast("That application couldn't be opened. It may have been deleted.")
      })
      .finally(() => setPendingLocation(null))
  }, [user, pendingLocation])

  // Keeps the URL on the current Functional Testing page / the picker.
  // Accessibility Testing writes its own (AccessibilityModule).
  useEffect(() => {
    if (!user || pendingLocation || testRunLink || allureReportRoute) return
    if (testingModule === 'picker') replacePath('/modules')
    else if (testingModule === 'functional') {
      if (view === 'app') {
        if (application) replacePath(applicationTabPath(application.id, appTab))
      } else {
        replacePath(functionalViewPath(view))
      }
    }
  }, [user, pendingLocation, testRunLink, allureReportRoute, testingModule, view, application, appTab])

  function handleSignedIn(signedInUser: UserRead) {
    window.history.replaceState({}, '', '/signin')
    setUser(signedInUser)
    setInviteToken(null)
    setTestingModule('picker')
  }

  // Unlike accept-invite, resetting a password never signs the user in —
  // they land back on the sign-in screen to enter their new credentials.
  function handleResetDone() {
    window.history.replaceState({}, '', '/signin')
    setResetToken(null)
    setUser(null)
  }

  if (inviteToken) {
    return <AcceptInvite token={inviteToken} onSignedIn={handleSignedIn} />
  }

  if (resetToken) {
    return <ResetPassword token={resetToken} onDone={handleResetDone} />
  }

  if (recordingPopupParams) {
    return <RecordingSessionWindow {...recordingPopupParams} />
  }

  if (serviceDown && !publicFirst) {
    return <ServiceError code="API_UNAVAILABLE" onRetry={() => window.location.reload()} />
  }

  if (user === undefined && !publicFirst) return <AppBootLoader />

  if (!user) {
    const goTo = (page: SignedOutPage) => {
      if (page === signedOutPage) return
      window.history.pushState({}, '', SIGNED_OUT_PATHS[page])
      window.scrollTo(0, 0)
      setSignedOutPage(page)
    }
    if (signedOutPage === 'landing') return <Landing onNavigate={goTo} onSignIn={() => goTo('signin')} />
    if (signedOutPage === 'product') return <Product onNavigate={goTo} onSignIn={() => goTo('signin')} />
    return (
      <SignIn
        onSignedIn={(signedInUser) => {
          // Deep-link URLs are left alone so they open once signed in.
          if (window.location.pathname === '/signin') window.history.replaceState({}, '', '/signin')
          setUser(signedInUser)
          // Signed in on a page's own URL: reopen that page. A deep link
          // (report / test-run) opens straight into Functional Testing.
          const loc = locationFromUrl()
          if (loc) setPendingLocation(loc)
          else if (!allureReportRoute && !testRunLink) setTestingModule('picker')
        }}
      />
    )
  }

  if (allureReportRoute) {
    return <OpenAllureReport {...allureReportRoute} />
  }

  // Restoring an application page from the URL: wait for the application.
  if (pendingLocation) return <AppBootLoader />

  if (testingModule === 'picker') {
    return <WorkspaceSelection user={user} onSelect={setTestingModule} />
  }
  if (testingModule === 'accessibility') {
    return (
      // The same workspaces as Functional Testing: the account menu switches
      // between them, and switching remounts the module so its lists reload.
      <WorkspaceProvider notify={setWorkspaceToast} onSwitched={() => {}}>
        <AccessibilityModule user={user} onSelectModule={setTestingModule} onLogout={handleLogout} />
        {globalLoading && <GlobalLoadingOverlay message={globalLoading} />}
        {errorToast && <Toast message={errorToast} kind="error" onDismiss={() => setErrorToast(null)} />}
        {workspaceToast && <Toast message={workspaceToast} kind="info" onDismiss={() => setWorkspaceToast(null)} />}
      </WorkspaceProvider>
    )
  }

  async function handleLogout() {
    if (globalLoading) return
    setGlobalLoading('Logging out')
    try {
      await api.logout()
      window.history.replaceState({}, '', '/signin')
      setUser(null)
      setSignedOutPage('signin')
      setView('overview')
      setApplication(null)
    } catch {
      setErrorToast('Failed to log out. Please try again.')
    } finally {
      setGlobalLoading(null)
    }
  }

  // Switches immediately instead of blocking behind a full-screen spinner
  // overlay — Workspace's own tabs (Overview/Journeys/Scenarios/Test cases)
  // already show their own skeleton/loading state while this data resolves,
  // so a second, separate "Loading project" spinner on top of that is
  // redundant. Lands on Overview optimistically; corrected below once the
  // real generation state is known.
  async function handleResumeApplication(app: ApplicationRead) {
    if (globalLoading) return
    setApplication(app)
    setAppTab('overview')
    setView('app')
    try {
      const [scenarios, suites] = await Promise.all([
        api.listScenarios(app.id),
        api.listTestSuites(app.id),
      ])
      // A TestSuite row exists as soon as generation starts (before its
      // TestAssets do) — resuming a first-time bulk generation lands on the
      // Test cases tab, which shows its own progress. Status-based, not
      // count-based: a skipped/failed Scenario never yields a TestAsset, so
      // counts never catch up. Only when no suite has finished yet — an
      // "Author a test case" request also flips one journey's suite to
      // 'generating' while the rest are complete; that resumes on Overview.
      const noSuiteHasFinishedYet = suites.length > 0 && !suites.some((s) => s.status === 'complete')
      const suiteGenerating =
        noSuiteHasFinishedYet && suites.some((s) => s.status === 'generating')
      // No Journeys/Scenarios tabs when discovery is off — an empty app
      // lands on Test cases, where its tests get added.
      setAppTab(
        suiteGenerating
          ? 'suite'
          : suites.length > 0
            ? 'overview'
            : !hasDiscovery(app)
              ? 'suite'
              : app.discovery_engine === 'explorer'
                ? 'explorer'
              : scenarios.length > 0
                ? 'scenarios'
                : 'journeys',
      )
    } catch {
      setApplication(null)
      setView('home')
      setErrorToast('Failed to load project. Please try again.')
    }
  }

  // Shared by AppShell's sidebar/topbar "Add application" and Home's own
  // connect-app card, so both entry points reset the same state.
  function goAddApplication() {
    setApplication(null)
    setView('connect-app')
  }

  // Activity row "Open": lands on the row's application tab, and on the run
  // itself for a test run — same steps as the run-completed email link above.
  async function openActivityItem(item: ActivityItemRead) {
    if (!item.application_id || !item.target_tab || globalLoading) return
    setGlobalLoading('Opening application')
    try {
      const app = await api.getApplication(item.application_id)
      setApplication(app)
      setJustGeneratedSuite(false)
      setAutoTriggerRun(false)
      setJustStartedScenarios(false)
      if (item.test_run_id) setOpenRunId(item.test_run_id)
      const tab = item.target_tab as AppTab
      setAppTab(!hasDiscovery(app) && (tab === 'journeys' || tab === 'scenarios') ? 'suite' : tab)
      setView('app')
    } catch {
      setErrorToast("That application couldn't be opened. It may have been deleted.")
    } finally {
      setGlobalLoading(null)
    }
  }

  // Turns the app's scenarios into test cases — from the Scenarios page, or
  // straight from Explorer's Scenarios tab for an Explorer app.
  async function generateTests() {
    if (!application || globalLoading) return
    setGlobalLoading('Generating test cases')
    try {
      await api.generateSuite(application.id)
      setJustGeneratedSuite(true)
      setAppTab('suite')
    } catch {
      setErrorToast('Failed to start test case generation. Please try again.')
    } finally {
      setGlobalLoading(null)
    }
  }

  function selectAppTab(tab: string) {
    // A deliberate sidebar click is never the one-shot "just started
    // scenarios" transition — only Journeys' Continue sets that flag.
    setJustStartedScenarios(false)
    setHighlightScenarioId(null)
    setAppTab(tab as AppTab)
  }
  // Journeys/Scenarios only exist for applications with discovery on.
  const discoveryTabsVisible = !application || hasDiscovery(application)

  const shellRoute = SHELL_ROUTE_FOR_VIEW[view]

  // Overview/Suite/Runs/Schedules must show from the very first render
  // inside an app — Workspace only mounts (and only then reports its tab
  // list) once the user actually visits one of its own tabs, so waiting on
  // `workspaceTabs` for these would leave the sidebar missing Overview the
  // whole time a user sits on Journeys/Scenarios.
  // A viewer has no Record and play (it creates test cases) and no Download
  // project (the API refuses them the export).
  const isViewer = application?.my_role === 'viewer'
  // Application settings (environments, sign-in, generation) are for application admins.
  const isAppAdmin = application?.my_role === 'app_admin'
  // Explorer's output *is* the scenarios (its own Scenarios tab), so an
  // Explorer app has no separate Journeys / Scenarios pages. Their rows
  // still exist underneath: test generation reads them.
  const byExplorer = application?.discovery_engine === 'explorer'
  const mergedAppTabs: AppShellTab[] = application
    ? [
        ...WORKSPACE_TABS,
        // Explorer stays reachable with discovery off: "Author a test case" runs
        // on it and asks its questions there. Journeys/Scenarios need discovery.
        ...(discoveryTabsVisible && !byExplorer ? [JOURNEYS_TAB] : []),
        EXPLORER_TAB,
        ...(discoveryTabsVisible && !byExplorer ? [SCENARIOS_TAB] : []),
        SUITES_TAB,
        RECORD_TAB,
      ].filter((t) => !isViewer || (t.key !== 'record' && t.key !== 'export'))
        .filter((t) => isAppAdmin || t.key !== 'settings')
        .sort((a, b) => TAB_ORDER.indexOf(a.key) - TAB_ORDER.indexOf(b.key))
        .map((t) => ({ key: t.key, label: t.label, icon: t.icon, badge: (t as { badge?: string }).badge }))
    : []

  const mainContent = (
    <>
      {view === 'overview' && (
        <Overview onConnectApp={goAddApplication} onGoApps={() => setView('home')} onOpenApplication={handleResumeApplication} />
      )}
      {view === 'home' && <Home user={user} onConnectApp={goAddApplication} onResumeApplication={handleResumeApplication} />}
      {view === 'connect-app' && (
        <ConnectAppForm
          application={application}
          onConnected={(connectedApplication) => {
            setApplication(connectedApplication)
            setAppTab(
              !hasDiscovery(connectedApplication)
                ? 'suite'
                : connectedApplication.discovery_engine === 'explorer'
                  ? 'explorer'
                  : 'journeys',
            )
            setView('app')
          }}
          onCancel={() => setView('home')}
        />
      )}
      {view === 'app' && application && appTab === 'journeys' && (
        <DiscoverJourneys
          applicationId={application.id}
          applicationName={application.name}
          applicationUrl={application.url}
          discoveryStatus={application.discovery_status}
          discoveryStage={application.discovery_stage ?? null}
          discoveryFailureReason={application.discovery_failure_reason ?? null}
          onContinueToScenarios={() => {
            setJustStartedScenarios(application.discovery_engine !== 'explorer')
            setAppTab('scenarios')
          }}
          onOpenExplorer={application.discovery_engine === 'explorer' ? () => setAppTab('explorer') : undefined}
        />
      )}
      {view === 'app' && application && appTab === 'scenarios' && (
        <ReviewScenarios
          applicationId={application.id}
          applicationName={application.name}
          applicationUrl={application.url}
          generationJustStarted={justStartedScenarios}
          fromExplorer={application.discovery_engine === 'explorer'}
          onGoToJourneys={() => setAppTab('journeys')}
          onContinueToGenerate={generateTests}
        />
      )}
      {view === 'app' && application && appTab === 'explorer' && (
        <ExplorerTab
          applicationId={application.id}
          applicationName={application.name}
          applicationUrl={application.url}
          onGenerateTests={generateTests}
          onAuthoringDone={() => {
            setAuthoredFilter(true)
            setAppTab('suite')
          }}
        />
      )}
      {view === 'app' && application && appTab === 'record' && (
        <RecordAndPlay
          applicationId={application.id}
          applicationName={application.name}
          applicationUrl={application.url}
          requiresSignIn={application.auth_method !== 'none'}
          onSaved={(message, saved) => {
            setSuccessToast(message)
            setHighlightScenarioId(saved.scenarioExternalId)
            setAppTab('suite')
          }}
          onCancelled={setSuccessToast}
        />
      )}
      {view === 'app' && application && appTab === 'suites' && (
        <TestSuitesPage applicationId={application.id} />
      )}
      {view === 'app' && application && appTab !== 'journeys' && appTab !== 'explorer' && appTab !== 'scenarios' && appTab !== 'record' && appTab !== 'suites' && (
        justGeneratedSuite && appTab === 'suite' ? (
          <TestSuiteResults
            applicationId={application.id}
            onComplete={() => setJustGeneratedSuite(false)}
            onRunTests={() => {
              setJustGeneratedSuite(false)
              setAutoTriggerRun(true)
              setAppTab('runs')
            }}
          />
        ) : (
          <Workspace
            applicationId={application.id}
            applicationName={application.name}
            applicationUrl={application.url}
            discoveryEnabled={hasDiscovery(application)}
            activeTab={appTab as WorkspaceTab}
            onActiveTabChange={(tab) => setAppTab(byExplorer && (tab === 'journeys' || tab === 'scenarios') ? 'explorer' : tab)}
            byExplorer={byExplorer}
            autoTriggerRun={autoTriggerRun}
            highlightScenarioId={highlightScenarioId}
            onHighlightConsumed={() => setHighlightScenarioId(null)}
            openRunId={openRunId}
            onOpenRunConsumed={() => setOpenRunId(null)}
            showAuthored={authoredFilter}
          />
        )
      )}
      {view === 'settings' && user && <Settings user={user} onCancel={() => setView(previousView)} />}
      {view === 'team' && user && <TeamMembers user={user} />}
      {view === 'teams' && user?.role === 'super_admin' && <Teams />}
      {view === 'myteam' && user && <MyTeam />}
      {view === 'activity' && user?.role === 'super_admin' && <Activity user={user} onOpen={openActivityItem} onBack={() => setView('overview')} />}
    </>
  )

  return (
    <PermissionsProvider value={application && view === 'app' ? (application.my_role ?? null) : null}>
      <WorkspaceProvider
        notify={setWorkspaceToast}
        onSwitched={() => {
          // The open application and page belong to the workspace just left.
          setApplication(null)
          setView('home')
        }}
      >
      <AppShell
        user={user}
        route={shellRoute ?? 'apps'}
        crumb={
          view === 'app'
            ? (mergedAppTabs.find((t) => t.key === appTab)?.label ?? '')
            : (SHELL_CRUMB_FOR_VIEW[view] ?? '')
        }
        onGoOverview={() => setView('overview')}
        onGoApps={() => setView('home')}
        onAddApplication={goAddApplication}
        onOpenSettings={() => {
          setPreviousView(view)
          setView('settings')
        }}
        onGoTeam={() => setView('team')}
        onGoTeams={() => setView('teams')}
        onGoMyTeam={() => setView('myteam')}
        onGoActivity={() => setView('activity')}
        onLogout={handleLogout}
        onSwitchModule={setTestingModule}
        app={
          application && view === 'app'
            ? {
                name: application.name,
                tabs: mergedAppTabs,
                activeTab: appTab,
                onSelectTab: selectAppTab,
                onExit: () => setView('home'),
                myRole: application.my_role ?? null,
              }
            : undefined
        }
      >
        {mainContent}
      </AppShell>

      {errorToast && (
        <Toast message={errorToast} kind="error" onDismiss={() => setErrorToast(null)} />
      )}
      {successToast && (
        <Toast message={successToast} kind="success" onDismiss={() => setSuccessToast(null)} />
      )}

      {workspaceToast && <Toast message={workspaceToast} kind="info" onDismiss={() => setWorkspaceToast(null)} />}

      {globalLoading && <GlobalLoadingOverlay message={globalLoading} />}
      </WorkspaceProvider>
    </PermissionsProvider>
  )
}

export default App
