import type { components } from './api-types.gen'
import type { Browser, Viewport } from './runTarget'

// `role` isn't in api-types.gen.ts yet (that file is generated from a
// running API's OpenAPI schema, regenerate via `npm run generate:api-types`)
// — added by hand for now rather than blocking this on a live server.
// Mirrors `api.auth.ROLES`. A viewer can read everything but change nothing
// (the server refuses every write) — see PermissionsContext.
// Organisation role. What a person may do with an application is their role on
// that application (`AppRole`, `ApplicationRead.my_role`).
export type Role = 'super_admin' | 'standard_user'
// What the UI calls each stored role.
export const ROLE_LABEL: Record<Role, string> = { super_admin: 'Super Admin', standard_user: 'User' }
export type AppRole = 'app_admin' | 'contributor' | 'viewer'
export const APP_ROLE_LABEL: Record<AppRole, string> = {
  app_admin: 'Application Admin',
  contributor: 'Contributor',
  viewer: 'Viewer',
}
export type UserRead = components['schemas']['UserRead'] & { role: Role }
export type LoginRequest = components['schemas']['LoginRequest']
export type InviteCreate = { email: string; role: Role }
export type InviteRead = { id: string; email: string; role: Role; expires_at: string }
export type TeamMemberRead = {
  name: string
  email: string
  role: Role
  created_at: string
  last_active_at: string | null
  // The teams this person is in (a super admin can enter every team).
  teams?: string[]
}
// Team workspaces. A workspace is a team or the caller's personal one ("personal").
export type TeamRole = 'team_admin' | 'team_member'
export const TEAM_ROLE_LABEL: Record<TeamRole, string> = { team_admin: 'Team Admin', team_member: 'Team Member' }
export type WorkspaceRole = 'super_admin' | TeamRole
export const PERSONAL_WORKSPACE = 'personal'
export type WorkspaceRead = {
  id: string
  name: string
  kind: 'personal' | 'team'
  role: WorkspaceRole | null
  is_default: boolean
  application_count: number
}
export type MyWorkspacesRead = { personal: WorkspaceRead; teams: WorkspaceRead[]; last_workspace: string | null }
export type TeamRead = {
  id: string
  name: string
  is_default: boolean
  team_admins: string[]
  member_count: number
  application_count: number
}
export type TeamPersonRead = { name: string; email: string; role: TeamRole; is_super_admin?: boolean; is_you?: boolean; app_count?: number }
export type TeamApplicationRead = {
  id: string
  name: string
  url: string
  added_by_name: string | null
  people: string[]
  people_count: number
  my_role: AppRole | null
}
// Who has access to an application. `locked`: the adder and the team admins — full access, not editable.
export type AccessEntryRead = { name: string; email: string; role: AppRole; locked: boolean; reason: string | null }
export type CandidateRead = { name: string; email: string }
// The ceilings a super admin sets on resource settings (and the retention floor).
export type OrgLimitsRead = {
  maximums: Record<string, number>
  min_delete_project_after: string | null
  // Settings saved earlier that are above a ceiling: held to it wherever they are used.
  above: { scope: string; setting: string; value: number | null; limit: number }[]
}
// What removing a person takes with it (shown before the delete).
export type RemovalImpactRead = {
  name: string
  personal_applications: number
  people_losing_access: number
  team_applications_added: number
  teams: number
  schedules_without_recipient: number
}
export type AcceptInviteRequest = { token: string; name: string; password: string }
export type ForgotPasswordRequest = { email: string }
// Public "Connect with our team" enquiry (POST /contact, api/contact.py).
// `website` is the hidden honeypot — always empty from a real visitor.
export type ContactEnquiry = {
  name: string
  email: string
  company: string
  role: string
  interest: string
  message: string
  website: string
}
export type ResetPasswordTarget = { name: string; email: string }
export type ResetPasswordRequest = { token: string; password: string }
export type ApplicationCreate = components['schemas']['ApplicationCreate'] & {
  // `discovery_required` isn't in api-types.gen.ts yet either. false = the
  // backend never starts a crawl for this Application.
  discovery_required?: boolean
}
// `discovery_run_id` / `discovery_status` are overridden to nullable and
// `discovery_required` added by hand for the same reason: both are null/absent
// only for an Application created with discovery turned off.
export type ApplicationRead = Omit<
  components['schemas']['ApplicationRead'],
  'discovery_run_id' | 'discovery_status'
> & {
  discovery_engine: 'explorer' | 'crawler'
  discovery_required?: boolean
  discovery_run_id: string | null
  discovery_status: string | null
  // Only the list/home responses set it; absent counts as approved.
  domain_approved?: boolean
  // The caller's role on this application, and who added it.
  my_role?: AppRole | null
  added_by_name?: string | null
  added_by_me?: boolean
  // Shared with the caller (not just their own adder row), and with how many others.
  shared_with_me?: boolean
  shared_with_count?: number
}
// Admin-managed whitelist (Settings → Approved domains). `applications` are the
// non-deleted apps whose URL falls under the domain — the in-use warning.
export type DomainRead = {
  id: string
  host: string
  created_by: string
  applications: { id: string; name: string }[]
}
export const DOMAIN_NOT_APPROVED_CODE = 'DOMAIN_NOT_APPROVED'
export const DOMAIN_IN_USE_CODE = 'DOMAIN_IN_USE'
export const DOMAIN_NOT_APPROVED_MESSAGE =
  "This domain isn't approved yet. Contact your admin to add it, then try again."
// The one place that reads the flag, so a missing value (older API response)
// counts as "discovery on" and no caller repeats `!== false`.
export const hasDiscovery = (application: Pick<ApplicationRead, 'discovery_required'>): boolean =>
  application.discovery_required !== false
export type HomeApplicationRead = ApplicationRead & {
  journey_count: number
  scenario_count: number
  scenario_journeys_covered: number
  suite_count: number
  test_case_count: number
  suites_generating_count: number
  last_test_run_status: 'pending' | 'running' | 'completed' | 'blocked' | null
  last_test_run_created_at: string | null
  last_test_run_pass_rate: number | null
  last_test_run_health: HealthRead
  test_run_count: number
  recent_pass_rates: (number | null)[]
  last_discovery_started_at: string | null
  last_test_run_passed_count: number | null
  last_test_run_failed_count: number | null
  last_test_run_flaky_count: number
  live_exploration_generating: boolean
  // A Journey whose scenario generation permanently failed (Temporal
  // retries exhausted) — see `applicationStage()`'s `scenariosGenerating`.
  journeys_with_generation_error: number
  failed_journey_names: string[]
}
// Global overview's org-wide "Avg run duration"/"Self-healed locators"
// sidebar cards — not per-application, so a separate endpoint from /home.
export type OverviewStatsRead = {
  avg_run_duration_ms: number | null
  run_count: number
  self_healed_count: number
  self_healed_since: string
}
export type JourneyRead = components['schemas']['JourneyRead']
export type JourneyStepRead = components['schemas']['JourneyStepRead']
// `test_case_number` isn't in api-types.gen.ts yet (regenerate via `npm run
// generate:api-types` once the API is running) — added by hand. Test Case
// Number feature: persistent, sequential, per-Application display id.
export type ScenarioRead = components['schemas']['ScenarioRead'] & {
  test_case_number: number
  // True when login fields exist but are hidden (they come from the app's settings).
  has_login_fields?: boolean
}
// `description` isn't in api-types.gen.ts yet (regenerate via `npm run
// generate:api-types` once the API is running) — added by hand.
// 'discovery' (normal Discovery -> Journey -> Scenario pipeline), 'nl'
// (created via live browser exploration from a plain-English request), or
// 'recorded' (Record and Play — a human drove a worker-hosted headed
// browser through the real `playwright codegen` CLI). Mirrors
// `Scenario.source`/`TestCaseRead.source` (apps/api/src/api/main.py).
export type TestCaseSource = 'discovery' | 'nl' | 'recorded'
export type TestCaseRead = components['schemas']['api__main__TestCaseRead'] & {
  description: string
  source: TestCaseSource
  // Test Case Number feature — see ScenarioRead's own comment.
  test_case_number: number
  journey_name: string
}
// Test Case Number feature: `TC-001`, zero-padded to 3 digits. `null`/
// `undefined` only for a synthesized/placeholder row that has no real
// Scenario behind it yet.
export function formatTestCaseNumber(n: number | null | undefined): string {
  return n == null ? '' : `TC-${String(n).padStart(3, '0')}`
}
// `status` isn't in api-types.gen.ts yet (regenerate via `npm run
// generate:api-types` once the API is running) — added by hand.
export type TestSuiteStatus = 'generating' | 'complete' | 'incomplete' | 'terminated'
export type TestSuiteRead = Omit<components['schemas']['TestSuiteRead'], 'test_cases'> & {
  status: TestSuiteStatus
  test_cases: TestCaseRead[]
}
// Live-exploration NLM feature — not in api-types.gen.ts yet, added by hand.
// Mirrors `LiveTestCaseRequestStatusRead` (apps/api/src/api/main.py). Works
// with zero prior discovery data — no `NO_TEST_SUITE` gate on the create
// call; natural-language test-case creation always goes through live
// browser exploration (see `natural_language_flow.png`), never a match
// against a prior crawl.
export type LiveTestCaseRequestStatus =
  | 'exploring'
  | 'generating'
  | 'complete'
  | 'rejected'
  | 'failed'
// TEMP DEBUG — mirrors main.py's LiveTestCaseFieldRead/ComponentRead/PageRead,
// supporting the workflow's temporary exploration-only cutoff. Not permanent.
export type LiveTestCaseFieldRead = {
  name: string | null
  input_type: string
  required: boolean
  locator: string | null
}
export type LiveTestCaseComponentRead = {
  name: string
  type: string
  locator: string | null
}
export type LiveTestCasePageRead = {
  url: string
  heading: string | null
  fields: LiveTestCaseFieldRead[]
  components: LiveTestCaseComponentRead[]
}
export type LiveTestCaseGeneratedTestRead = {
  scenario_id: string
  name: string
  type: string
  code: string | null
}
export type LiveTestCaseRequestStatusRead = {
  request_id: string
  status: LiveTestCaseRequestStatus
  rejection_reason: string | null
  error_message: string | null
  skipped_cases?: string[]
  journey_name: string | null
  pages: LiveTestCasePageRead[]
  generated_tests: LiveTestCaseGeneratedTestRead[]
}
// Record and Play — not in api-types.gen.ts yet (regenerate via `npm run
// generate:api-types` once the API is running), added by hand. Mirrors
// `RecordingSessionCreate`/`RecordingSessionMintRead` (apps/api/src/api/main.py).
// 'logged_out': Codegen starts from a fresh, logged-out browser — the
// human's own recorded actions include the login step. 'authenticated':
// Codegen starts already logged in via the Application's existing stored
// credential/session — no login step is recorded.
export type RecordingAuthMode = 'logged_out' | 'authenticated'
export type RecordingSessionMintRead = {
  id: string
  vnc_ws_url: string
  control_ws_url: string
}
// Not in api-types.gen.ts yet (backend schema is new, regenerate via
// `npm run generate:api-types` once the API is running) — added by hand.
export type InteractionLevel = 'passive' | 'normal' | 'aggressive'
export type RetentionPeriod = '1_day' | '1_week' | '1_month'
export type ScreenshotCapture = 'failed' | 'passed' | 'all'
// The test-case generation settings each application sets for itself.
export type GenerationSettings = Pick<
  SettingsRead,
  'max_scenarios_per_journey' | 'max_test_cases_per_application' | 'max_heal_attempts' | 'screenshot_capture'
>

export type SettingsRead = {
  max_pages: number
  max_discovery_duration_minutes: number | null
  navigation_timeout_seconds: number
  interaction_level: InteractionLevel
  max_journeys: number | null
  max_scenarios_per_journey: number | null
  max_test_cases_per_application: number | null
  delete_project_after: RetentionPeriod
  max_heal_attempts: number
  screenshot_capture: ScreenshotCapture
}
export type SettingsUpdate = Partial<SettingsRead>
// Not in api-types.gen.ts yet (backend schema is new, regenerate via
// `npm run generate:api-types` once the API is running) — added by hand.
export type ExecutionPolicyRead = {
  execution_enabled: boolean
  allowed_base_urls: string[]
  destructive_actions_permitted: boolean
  video_capture_enabled: boolean
  version: number
}
export type ExecutionPolicyUpdate = Partial<ExecutionPolicyRead>
export type TestResultStatus =
  | 'pending'
  | 'passed'
  | 'failed'
  | 'timed_out'
  | 'errored'
  | 'blocked'
  | 'cancelled'
export type TestResultRead = {
  id: string
  scenario_name: string
  // Which Journey (suite) this result's Scenario belongs to — groups a
  // run's results "by suite" the same way TestSuiteTab groups assets.
  journey_name: string
  // Test Case Number feature — see ScenarioRead's own comment. null only if
  // the Scenario itself was hard-deleted since this result ran.
  test_case_number: number | null
  // The Scenario this result is for. A run on several browsers has one result
  // per test per browser; the Runs tab groups them by this.
  scenario_id?: string | null
  // Which browser this result ran on (Chrome for every run from before browsers
  // were selectable). The run's window size is on TestRunRead.
  browser?: Browser
  status: TestResultStatus
  duration_ms: number | null
  error_message: string | null
  stack_trace: string | null
  blocked_reason: string | null
  // Two independent budgets, never combined — see TestResultRead in
  // apps/api/src/api/main.py. auto_* is spent only by automatic healing,
  // capped at auto_heal_attempt_cap; manual_* is spent only by "Retry with
  // self-healing", capped at max_heal_attempts.
  auto_heal_attempt_count: number
  manual_heal_attempt_count: number
  healed_test_asset_id: string | null
  auto_heal_attempt_cap: number
  // The current DiscoverySettings.max_heal_attempts, read alongside every
  // result rather than a second admin-only GET /settings call — see
  // TestResultRead in apps/api/src/api/main.py.
  max_heal_attempts: number
  // Why self-healing won't act on this failure — set only for a failure
  // raised inside an assertion; null when it may.
  heal_blocked_reason?: string | null
  // A self-heal holds this result right now (its live heal claim) — shown
  // as "Healing…" in every tab and after a reload. `heal_kind` says which:
  // the automatic heal after the test ran, or a manual "Retry".
  heal_in_progress?: boolean
  heal_kind?: 'automatic' | 'manual' | null
  // This Scenario flip-flops pass<->fail across its recent runs. An overlay
  // on Passed/Failed in the Runs tab, not a bucket of its own.
  is_flaky?: boolean
  // The outcomes behind is_flaky, oldest to newest, true = passed (this run
  // last). Only set when flaky.
  flaky_history?: boolean[] | null
  // Plain-language failure for the "Summary" tab; `error_message` stays the
  // untouched "Raw error". Source "ai" = an LLM explained an error no rule
  // recognised (shown with an "Explained by AI" caption); null = not
  // explained yet (the title is then the error's cleaned first line).
  failure_title?: string | null
  failure_detail?: string | null
  failure_source?: 'rules' | 'ai' | null
}
export type RootCauseRead = { title: string; affected: number; total: number }
export type TestRunStatus = 'pending' | 'running' | 'completed' | 'blocked' | 'cancelled'
export type TestRunRead = {
  id: string
  run_number: number
  name: string
  // The name given to a run of chosen test cases; null for a whole-suite run.
  suite_name?: string | null
  status: TestRunStatus
  trigger: string
  pass_rate: number | null
  health: HealthRead
  total_count: number
  passed_count: number
  failed_count: number
  timed_out_count: number
  errored_count: number
  blocked_count: number
  blocked_reason: string | null
  environment_snapshot: string
  target_base_url_snapshot: string
  // The browsers and the one window size this run used (Chrome at 1280 × 720
  // for every run from before they were selectable).
  browsers?: Browser[]
  viewport_width?: number
  viewport_height?: number
  created_at: string
  started_at: string | null
  completed_at: string | null
  allure_report_available: boolean
  // Run detail only: most of this run's failures share one cause.
  root_cause?: RootCauseRead | null
  results?: TestResultRead[] | null
}
// Admin Activity page (`apps/api/src/api/activity.py`) — added by hand, same
// convention as the types above.
export type ActivityCategory = 'discovery' | 'questions' | 'scenarios' | 'test_cases' | 'test_runs' | 'settings' | 'account'
export type ActivityOutcome = 'running' | 'waiting' | 'done' | 'failed' | 'changed' | 'stopped'
export type ActivityChange = { field: string; before: string; after: string }
export type ActivityJourneyStatus = { name: string; status: ActivityOutcome; error: string | null }
export type ActivityItemRead = {
  id: string
  kind: 'event' | 'discovery' | 'test_run' | 'recording' | 'question'
  created_at: string
  category: ActivityCategory
  outcome: ActivityOutcome
  summary: string
  reason: string | null
  actor: string
  application_id: string | null
  application_name: string | null
  application_deleted: boolean
  target_tab: string | null
  test_run_id: string | null
  // Shape depends on kind/category — see the backend's ActivityItemRead.
  details: {
    changes?: ActivityChange[]
    journeys?: ActivityJourneyStatus[]
    pages?: number
    journeys_found?: number
    stop_reason?: string | null
    failure_reason?: string | null
    errors?: { code: string; message: string }[]
    answers?: { question: string; answer: string }[]
    // Label/value facts: onboarding details, an AI authoring request, a recording.
    info?: { label: string; value: string }[]
    [key: string]: unknown
  }
}
export type ActivityPageRead = {
  items: ActivityItemRead[]
  next_cursor: string | null
  // Per-option counts over the whole time range, for the filter menus.
  facets: {
    category: Partial<Record<ActivityCategory, number>>
    outcome: Partial<Record<ActivityOutcome, number>>
    application: Record<string, number>
    total: { all: number }
  }
}
export type ActivityQuery = {
  application_id?: string
  category?: ActivityCategory
  outcome?: ActivityOutcome
  q?: string
  since_hours?: number
  cursor?: string
  sort?: 'newest' | 'oldest'
}
export type TestRunCursorPageRead = {
  items: TestRunRead[]
  next_cursor: string | null
}
export type TestResultArtifactRead = {
  id: string
  artifact_type: 'screenshot' | 'trace' | 'video'
  content_type: string
  size_bytes: number
  url: string
}
// Application Workspace feature (Overview / Test Suite / Runs tabs) — not in
// api-types.gen.ts yet, added by hand per the same convention as the types
// above.
export type SuiteRowStatus = 'passed' | 'failed' | 'not_run'
export type TestAssetStatusRead = {
  id: string
  // Test Case Number feature — see ScenarioRead's own comment.
  test_case_number: number
  // Edit Test Data feature — this row's underlying Scenario, since
  // test_data lives there, not on the TestAsset itself. null only in the
  // same defensive missing-Scenario case every other field above falls
  // back for.
  scenario_id: string | null
  name: string
  journey_name: string
  type: string
  steps: string[]
  status: SuiteRowStatus
  last_run_at: string | null
  duration_ms: number | null
  error_message: string | null
  latest_test_result_id: string | null
  // NLM "Add Test Case" feature — see TestCaseRead's own comment.
  source: TestCaseSource
}
export type TestAssetStatusPageRead = {
  items: TestAssetStatusRead[]
  page: number
  page_size: number
  total: number
  // All / Author test cases / Record-and-play tabs — see main.py's own comment.
  source_counts: { all: number; nl: number; recorded: number }
}
export type TestAssetCodeRead = { code: string }
// Edit Test Data (Test Suite page) — not in api-types.gen.ts yet, added by
// hand per the same convention as the types above.
export type RegenerateTestAssetStatusRead = {
  status: 'running' | 'complete' | 'failed'
  test_asset_id: string | null
  error_message: string | null
}
// Add-application "Start discovery" login pre-check — not in
// api-types.gen.ts yet, added by hand per the same convention.
export type CredentialCheckStatusRead = {
  status: 'running' | 'valid' | 'invalid' | 'uncertain'
  detail: string | null
}
// Scenarios tab "Auto-generate" (test data) — not in api-types.gen.ts yet,
// added by hand per the same convention.
export type AutofillScenarioTestDataStatusRead = {
  status: 'running' | 'complete' | 'failed'
  // Full Scenario, not just its test_data — test_data_complete is computed
  // at read time, so the caller needs the freshly-converted Scenario for an
  // accurate readiness pill (same as updateScenarioTestData's response).
  scenario: ScenarioRead | null
  error_message: string | null
}
export type HealthTier = 'healthy' | 'needs_attention' | 'critical'
export type HealthRead = { tier: HealthTier; headline: string }
export type RunTrendPointRead = { run_id: string; run_number: number; pass_rate: number | null; created_at: string }
export type LatestRunSummaryRead = {
  id: string
  created_at: string
  passed_count: number
  failed_count: number
  timed_out_count: number
  errored_count: number
  blocked_count: number
  duration_ms: number | null
  trigger: string
  flaky_count: number
}
export type OverviewRead = {
  health: HealthRead
  total_tests: number
  passed: number
  failed: number
  not_run: number
  pass_rate: number | null
  trend: RunTrendPointRead[]
  latest_run: LatestRunSummaryRead | null
  last_discovery_started_at: string | null
  journey_count: number
}
// Schedules feature — not in api-types.gen.ts yet, added by hand per the
// same convention as the types above.
export type ScheduleCadenceType = 'daily' | 'weekly' | 'monthly' | 'custom_cron'
export type ScheduleRead = {
  id: string
  name: string
  cadence_type: ScheduleCadenceType
  hour: number | null
  minute: number | null
  days_of_week: number[]
  day_of_month: number | null
  cron_expression: string | null
  time_zone: string
  enabled: boolean
  cadence_label: string
  next_run_at: string | null
  created_by_name: string | null
  created_at: string
  // null = the application's own (default) environment; `environment_name` is
  // then that environment's name.
  environment_id: string | null
  environment_name: string
  // null = every test case; otherwise the test suite (`TestCollection`) the
  // schedule runs, with its current name.
  test_collection_id: string | null
  test_collection_name: string | null
  // What this schedule's runs use; Chrome at 1280 × 720 when none was chosen.
  browsers?: Browser[]
  viewport_width?: number
  viewport_height?: number
}
export type ScheduleCreate = {
  name: string
  cadence_type: ScheduleCadenceType
  hour?: number | null
  minute?: number | null
  days_of_week?: number[]
  day_of_month?: number | null
  cron_expression?: string | null
  environment_id?: string | null
  // Omitted leaves the suite alone on an edit; null means every test case.
  test_collection_id?: string | null
  // Omitted leaves them alone on an edit; null puts the schedule back on Chrome
  // at 1280 × 720.
  browsers?: Browser[] | null
  viewport?: Viewport | null
}
export type ScheduleUpdate = Partial<ScheduleCreate>

// Application environments (Application settings) — not in api-types.gen.ts
// yet, added by hand per the same convention as the types above. The first
// entry of a listing is the application's own (default) environment: `id` is
// null and `is_default` true.
export type EnvironmentRead = {
  id: string | null
  name: string
  url: string
  login_url: string | null
  is_default: boolean
  auth_method: string
  // Hidden (null) for viewers; never the password.
  username: string | null
}
// Test suites (user-made groups of test cases; `TestCollection` in the API,
// because `TestSuite` there means one journey's generated tests).
export type CollectionSummary = components['schemas']['CollectionSummary']
export type CollectionCaseRead = components['schemas']['CollectionCaseRead']
export type CollectionDetail = components['schemas']['CollectionDetail']
export type CollectionMemberRead = components['schemas']['CollectionMemberRead']
export type CollectionRunRead = components['schemas']['CollectionRunRead']
// Error `detail` codes the suite endpoints raise.
export const SUITE_HAS_RUNS = 'SUITE_HAS_RUNS'
export const SUITE_RUN_IN_PROGRESS = 'SUITE_RUN_IN_PROGRESS'
export const SUITE_HAS_SCHEDULES = 'SUITE_HAS_SCHEDULES'
export const COLLECTION_NAME_TAKEN = 'COLLECTION_NAME_TAKEN'
export const COLLECTION_EMPTY = 'COLLECTION_EMPTY'

export type EnvironmentCreate = {
  name: string
  url: string
  login_url?: string | null
  username?: string | null
  password?: string | null
}
// Only the fields present are changed; a blank password means "unchanged".
export type EnvironmentUpdate = Partial<EnvironmentCreate>

// Accessibility Testing's own applications — separate from Functional
// Testing's `ApplicationRead` (apps/api/src/api/accessibility.py).
export type AccessibilityApplicationCreate = {
  name: string
  url: string
  login_url?: string | null
  environment: string
  auth_method: 'standard_login' | 'none'
  username?: string
  password?: string
  country: string
  standards: string[]
  // "Find pages automatically" (defaults to on in the API).
  discovery_required?: boolean
}

// One page-discovery run (apps/api/src/api/accessibility_discovery.py).
export type AccessibilityDiscoveryStatus = 'running' | 'complete' | 'incomplete' | 'cancelled' | 'failed'
export type AccessibilityDiscoveryRead = {
  id: string
  status: AccessibilityDiscoveryStatus
  stage: 'signing_in' | 'reading_sitemap' | 'crawling' | 'finishing'
  pages_visited: number
  pages_failed: number
  pages_need_browser: number
  pages_need_sign_in: number
  not_visited: number
  // Pages explored in a browser (JavaScript-built pages, sign-in-only sessions).
  pages_rendered: number
  // null when the application has no sign-in.
  sign_in_status: 'signed_in' | 'signed_in_browser_only' | 'uncertain' | 'failed' | null
  // Plain-language lines, one per limitation; `limitation_codes` in the same order.
  limitations: string[]
  limitation_codes: string[]
  // start_blocked | unreachable | worker_unavailable | error
  failure_reason: string | null
  created_at: string
  finished_at: string | null
}

export type AccessibilityPageRead = {
  id: string
  url: string
  url_pattern: string
  title: string | null
  // menu: reached by clicking a menu item that has no link of its own.
  sources: ('start' | 'sitemap' | 'link' | 'menu' | 'added')[]
  discovery_method: 'http' | 'manual' | 'browser'
  strategy_decision: 'HTTP_SUFFICIENT' | 'BROWSER_REQUIRED' | 'BROWSER_RECOMMENDED' | 'FAILED' | null
  strategy_reason_code: string | null
  strategy_reason: string | null
  visit_status: 'visited' | 'not_visited' | 'failed'
  http_status: number | null
  fetch_error: string | null
  // null when the page never needed a browser.
  browser_status: 'rendered' | 'failed' | 'skipped_budget' | null
  included: boolean
  in_latest_discovery: boolean
  last_seen_at: string | null
}

// An accessibility application's sign-in settings. The saved password is
// never sent back — only whether one is saved.
export type AccessibilitySignInRead = {
  requires_sign_in: boolean
  login_url: string | null
  username: string | null
  password_saved: boolean
}
// Only the fields sent change; a blank or missing password keeps the saved one.
export type AccessibilitySignInUpdate = {
  requires_sign_in?: boolean
  login_url?: string | null
  username?: string
  password?: string
}

export type AccessibilityApplicationRead = {
  id: string
  name: string
  url: string
  login_url: string | null
  environment: string
  auth_method: 'standard_login' | 'none'
  country: string
  standards: string[]
  created_at: string
  // Same access fields as Functional Testing's ApplicationRead (team workspaces).
  my_role: AppRole | null
  added_by_name: string | null
  added_by_me: boolean
  shared_with_me: boolean
  shared_with_count: number
  discovery_required: boolean
  latest_discovery: AccessibilityDiscoveryRead | null
}

export const API_BASE = import.meta.env.VITE_API_BASE || 'http://localhost:8000'

class ApiError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

// The API keeps a session alive only on requests that carry this header
// (IDLE_TIMEOUT, apps/api/src/api/auth.py). It's sent when the user clicked,
// typed or scrolled within the last minute, so background polling of a
// running job never keeps an unattended tab signed in.
let lastInteractionAt = Date.now()
// No `window` when the build prerenders the public pages in Node
// (src/prerender.tsx imports the contact form, which imports this module).
if (typeof window !== 'undefined') {
  for (const event of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
    window.addEventListener(event, () => (lastInteractionAt = Date.now()), { capture: true, passive: true })
  }
}

export function userActivityHeaders(): Record<string, string> {
  return Date.now() - lastInteractionAt < 60_000 ? { 'X-User-Activity': '1' } : {}
}

// The workspace lists and new applications are about: a team's id or "personal".
// Routes addressed by an id ignore it (they find their own application), so it is
// safe to send on every request. Set by WorkspaceContext.
let activeWorkspace: string | null = null
// What the API says when the X-Team-Id team isn't one the caller is in (api.access).
const WORKSPACE_LOST_DETAIL = 'you are not in this team'
export function setActiveWorkspace(id: string | null): void {
  activeWorkspace = id
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...userActivityHeaders(),
      ...(activeWorkspace ? { 'X-Team-Id': activeWorkspace } : {}),
    },
    ...init,
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    // A 401 here always means the session cookie itself was rejected (bad
    // signature, 15-minute idle timeout, 12-hour limit, or signed out
    // elsewhere) — /auth/login's own 401
    // is a wrong-password rejection, not a session expiry, so it's excluded.
    if (response.status === 401 && path !== '/auth/login') {
      window.dispatchEvent(new CustomEvent('auth:expired'))
    }
    // The active team is one the user was just removed from: the workspace
    // provider falls back to their personal workspace.
    if (response.status === 403 && body?.detail === WORKSPACE_LOST_DETAIL) {
      window.dispatchEvent(new CustomEvent('workspace:lost'))
    }
    throw new ApiError(body?.detail ?? response.statusText, response.status)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export const api = {
  login: (payload: LoginRequest) =>
    request<UserRead>('/auth/login', { method: 'POST', body: JSON.stringify(payload) }),
  logout: () => request<{ status: string }>('/auth/logout', { method: 'POST' }),
  me: () => request<UserRead>('/auth/me'),
  sendInvite: (payload: InviteCreate) =>
    request<InviteRead>('/invites', { method: 'POST', body: JSON.stringify(payload) }),
  listInvites: () => request<InviteRead[]>('/invites'),
  revokeInvite: (inviteId: string) =>
    request<undefined>(`/invites/${inviteId}`, { method: 'DELETE' }),
  acceptInvite: (payload: AcceptInviteRequest) =>
    request<UserRead>('/invites/accept', { method: 'POST', body: JSON.stringify(payload) }),
  forgotPassword: (payload: ForgotPasswordRequest) =>
    request<{ status: string }>('/auth/forgot-password', { method: 'POST', body: JSON.stringify(payload) }),
  sendContactEnquiry: (payload: ContactEnquiry) =>
    request<{ status: string }>('/contact', { method: 'POST', body: JSON.stringify(payload) }),
  getResetPasswordTarget: (token: string) =>
    request<ResetPasswordTarget>(`/auth/reset-password?token=${encodeURIComponent(token)}`),
  resetPassword: (payload: ResetPasswordRequest) =>
    request<UserRead>('/auth/reset-password', { method: 'POST', body: JSON.stringify(payload) }),
  createApplication: (payload: ApplicationCreate) =>
    request<ApplicationRead>('/applications', { method: 'POST', body: JSON.stringify(payload) }),
  listAccessibilityApplications: () => request<AccessibilityApplicationRead[]>('/accessibility/applications'),
  getAccessibilityApplication: (id: string) =>
    request<AccessibilityApplicationRead>(`/accessibility/applications/${id}`),
  getAccessibilitySignIn: (id: string) =>
    request<AccessibilitySignInRead>(`/accessibility/applications/${id}/sign-in`),
  updateAccessibilitySignIn: (id: string, payload: AccessibilitySignInUpdate) =>
    request<AccessibilitySignInRead>(`/accessibility/applications/${id}/sign-in`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  // Page discovery.
  findAccessibilityPages: (id: string) =>
    request<AccessibilityDiscoveryRead>(`/accessibility/applications/${id}/discoveries`, { method: 'POST' }),
  getLatestAccessibilityDiscovery: (id: string) =>
    request<AccessibilityDiscoveryRead | null>(`/accessibility/applications/${id}/discoveries/latest`),
  stopAccessibilityDiscovery: (id: string, runId: string) =>
    request<AccessibilityDiscoveryRead>(`/accessibility/applications/${id}/discoveries/${runId}/cancel`, {
      method: 'POST',
    }),
  listAccessibilityPages: (id: string) =>
    request<AccessibilityPageRead[]>(`/accessibility/applications/${id}/pages?view=all`),
  setAccessibilityPageIncluded: (id: string, pageId: string, included: boolean) =>
    request<AccessibilityPageRead>(`/accessibility/applications/${id}/pages/${pageId}`, {
      method: 'PATCH',
      body: JSON.stringify({ included }),
    }),
  addAccessibilityPage: (id: string, url: string) =>
    request<AccessibilityPageRead>(`/accessibility/applications/${id}/pages`, {
      method: 'POST',
      body: JSON.stringify({ url }),
    }),
  createAccessibilityApplication: (payload: AccessibilityApplicationCreate) =>
    request<AccessibilityApplicationRead>('/accessibility/applications', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  testConnection: (url: string) =>
    request<{ reachable: boolean; detail: string | null }>('/applications/test-connection', {
      method: 'POST',
      body: JSON.stringify({ url }),
    }),
  startCredentialCheck: (payload: { url: string; login_url?: string; username: string; password: string }) =>
    request<{ check_id: string }>('/applications/verify-credentials', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getCredentialCheck: (checkId: string) =>
    request<CredentialCheckStatusRead>(`/applications/verify-credentials/${checkId}`),
  listApplications: () => request<ApplicationRead[]>('/applications'),
  getHome: () => request<HomeApplicationRead[]>('/home'),
  getOverviewStats: () => request<OverviewStatsRead>('/overview-stats'),
  getApplication: (applicationId: string) =>
    request<ApplicationRead>(`/applications/${applicationId}`),
  renameApplication: (applicationId: string, name: string) =>
    request<ApplicationRead>(`/applications/${applicationId}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  updateApplicationCredentials: (
    applicationId: string,
    username: string,
    password: string,
    mfa?: { enabled: boolean; totpSeed: string },
  ) =>
    request<ApplicationRead>(`/applications/${applicationId}/credentials`, {
      method: 'PATCH',
      body: JSON.stringify({
        username,
        password,
        mfa_enabled: mfa?.enabled ?? false,
        totp_seed: mfa?.totpSeed,
      }),
    }),
  setRequiresLogin: (applicationId: string, requiresLogin: boolean) =>
    request<ApplicationRead>(`/applications/${applicationId}/requires-login`, {
      method: 'PATCH',
      body: JSON.stringify({ requires_login: requiresLogin }),
    }),
  deleteApplication: (applicationId: string) =>
    request<undefined>(`/applications/${applicationId}`, { method: 'DELETE' }),
  listEnvironments: (applicationId: string) =>
    request<EnvironmentRead[]>(`/applications/${applicationId}/environments`),
  createEnvironment: (applicationId: string, payload: EnvironmentCreate) =>
    request<EnvironmentRead>(`/applications/${applicationId}/environments`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateEnvironment: (applicationId: string, environmentId: string, payload: EnvironmentUpdate) =>
    request<EnvironmentRead>(`/applications/${applicationId}/environments/${environmentId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  // 409 `ENVIRONMENT_IN_USE` while a run or schedule uses it.
  deleteEnvironment: (applicationId: string, environmentId: string) =>
    request<undefined>(`/applications/${applicationId}/environments/${environmentId}`, {
      method: 'DELETE',
    }),
  // Pass the environment id for an extra environment, omit it for the default.
  revealEnvironmentPassword: (applicationId: string, environmentId: string | null) =>
    request<{ password: string }>(
      environmentId
        ? `/applications/${applicationId}/environments/${environmentId}/reveal`
        : `/applications/${applicationId}/credentials/reveal`,
      { method: 'POST' },
    ),
  listDomains: () => request<DomainRead[]>('/domains'),
  addDomain: (host: string) =>
    request<DomainRead>('/domains', { method: 'POST', body: JSON.stringify({ host }) }),
  deleteDomain: (id: string) => request<undefined>(`/domains/${id}`, { method: 'DELETE' }),
  checkDomain: (url: string) =>
    request<{ allowed: boolean; host: string | null }>('/domains/check', {
      method: 'POST',
      body: JSON.stringify({ url }),
    }),
  listTeam: () => request<TeamMemberRead[]>('/team'),
  getOrganizationLimits: () => request<OrgLimitsRead>('/organization/limits'),
  setOrganizationLimits: (maximums: Record<string, number>, minDeleteProjectAfter: string | null) =>
    request<OrgLimitsRead>('/organization/limits', {
      method: 'PUT',
      body: JSON.stringify({ maximums, min_delete_project_after: minDeleteProjectAfter }),
    }),
  // Removing a person: ask what it takes with it, show that, then delete.
  getRemovalImpact: (email: string) =>
    request<RemovalImpactRead>(`/team/${encodeURIComponent(email)}/removal-impact`),
  // The only super admin hands over: the successor is promoted and the caller becomes a user.
  stepDown: (successorEmail: string) =>
    request<undefined>('/team/step-down', { method: 'POST', body: JSON.stringify({ successor_email: successorEmail }) }),
  // Team workspaces.
  getMyWorkspaces: () => request<MyWorkspacesRead>('/me/workspaces'),
  rememberWorkspace: (workspace: string) =>
    request<undefined>('/me/workspace', { method: 'PATCH', body: JSON.stringify({ workspace }) }),
  listTeams: () => request<TeamRead[]>('/teams'),
  createTeam: (name: string, teamAdminEmails: string[]) =>
    request<TeamRead>('/teams', { method: 'POST', body: JSON.stringify({ name, team_admin_emails: teamAdminEmails }) }),
  getTeam: (id: string) => request<TeamRead>(`/teams/${id}`),
  listTeamPeople: (id: string) => request<TeamPersonRead[]>(`/teams/${id}/members`),
  teamCandidates: (id: string, q: string) =>
    request<CandidateRead[]>(`/teams/${id}/members/candidates?q=${encodeURIComponent(q)}`),
  addTeamPerson: (id: string, email: string, role: TeamRole) =>
    request<TeamPersonRead>(`/teams/${id}/members`, { method: 'POST', body: JSON.stringify({ email, role }) }),
  changeTeamPersonRole: (id: string, email: string, role: TeamRole) =>
    request<TeamPersonRead>(`/teams/${id}/members/${encodeURIComponent(email)}`, {
      method: 'PATCH',
      body: JSON.stringify({ role }),
    }),
  removeTeamPerson: (id: string, email: string) =>
    request<undefined>(`/teams/${id}/members/${encodeURIComponent(email)}`, { method: 'DELETE' }),
  deleteTeam: (id: string) => request<undefined>(`/teams/${id}`, { method: 'DELETE' }),
  listTeamApplications: (id: string) => request<TeamApplicationRead[]>(`/teams/${id}/applications`),
  // Manage access (application admins only).
  listAccess: (applicationId: string) => request<AccessEntryRead[]>(`/applications/${applicationId}/access`),
  shareApplication: (applicationId: string, email: string, role: AppRole) =>
    request<AccessEntryRead>(`/applications/${applicationId}/access`, {
      method: 'POST',
      body: JSON.stringify({ email, role }),
    }),
  changeAccessRole: (applicationId: string, email: string, role: AppRole) =>
    request<AccessEntryRead>(`/applications/${applicationId}/access/${encodeURIComponent(email)}`, {
      method: 'PATCH',
      body: JSON.stringify({ role }),
    }),
  removeAccess: (applicationId: string, email: string) =>
    request<undefined>(`/applications/${applicationId}/access/${encodeURIComponent(email)}`, { method: 'DELETE' }),
  accessCandidates: (applicationId: string, q: string) =>
    request<CandidateRead[]>(`/applications/${applicationId}/access/candidates?q=${encodeURIComponent(q)}`),
  // The same Manage access routes for Accessibility Testing's applications.
  listAccessibilityAccess: (applicationId: string) =>
    request<AccessEntryRead[]>(`/accessibility/applications/${applicationId}/access`),
  shareAccessibilityApplication: (applicationId: string, email: string, role: AppRole) =>
    request<AccessEntryRead>(`/accessibility/applications/${applicationId}/access`, {
      method: 'POST',
      body: JSON.stringify({ email, role }),
    }),
  changeAccessibilityAccessRole: (applicationId: string, email: string, role: AppRole) =>
    request<AccessEntryRead>(`/accessibility/applications/${applicationId}/access/${encodeURIComponent(email)}`, {
      method: 'PATCH',
      body: JSON.stringify({ role }),
    }),
  removeAccessibilityAccess: (applicationId: string, email: string) =>
    request<undefined>(`/accessibility/applications/${applicationId}/access/${encodeURIComponent(email)}`, {
      method: 'DELETE',
    }),
  accessibilityAccessCandidates: (applicationId: string, q: string) =>
    request<CandidateRead[]>(
      `/accessibility/applications/${applicationId}/access/candidates?q=${encodeURIComponent(q)}`,
    ),
  removeTeamMember: (email: string) =>
    request<undefined>(`/team/${encodeURIComponent(email)}`, { method: 'DELETE' }),
  // Admin-only. 409 when it would leave the organization without an admin.
  changeTeamMemberRole: (email: string, role: Role) =>
    request<TeamMemberRead>(`/team/${encodeURIComponent(email)}/role`, {
      method: 'PATCH',
      body: JSON.stringify({ role }),
    }),
  listCredentials: () =>
    request<
      {
        application_id: string
        application_name: string
        environment: string
        username: string
        has_password: boolean
        requires_login: boolean
      }[]
    >('/credentials'),
  revealCredential: (applicationId: string) =>
    request<{ password: string }>(`/credentials/${applicationId}/reveal`, { method: 'POST' }),
  verifyCredential: (applicationId: string) =>
    request<{ reachable: boolean; detail: string | null }>(`/credentials/${applicationId}/verify`, { method: 'POST' }),
  pauseDiscovery: (applicationId: string) =>
    request<ApplicationRead>(`/applications/${applicationId}/pause-discovery`, { method: 'POST' }),
  resumeDiscovery: (applicationId: string) =>
    request<ApplicationRead>(`/applications/${applicationId}/resume-discovery`, { method: 'POST' }),
  listJourneys: (applicationId: string) =>
    request<JourneyRead[]>(`/applications/${applicationId}/journeys`),
  listJourneySteps: (journeyId: string) =>
    request<JourneyStepRead[]>(`/journeys/${journeyId}/steps`),
  renameJourney: (journeyId: string, name: string) =>
    request<JourneyRead>(`/journeys/${journeyId}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  deleteJourney: (journeyId: string) =>
    request<undefined>(`/journeys/${journeyId}`, { method: 'DELETE' }),
  generateScenarios: (applicationId: string) =>
    request<{ journeys_triggered: number }>(`/applications/${applicationId}/generate-scenarios`, {
      method: 'POST',
    }),
  listScenarios: (applicationId: string) =>
    request<ScenarioRead[]>(`/applications/${applicationId}/scenarios`),
  renameScenario: (scenarioId: string, name: string) =>
    request<ScenarioRead>(`/scenarios/${scenarioId}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  deleteScenario: (scenarioId: string) =>
    request<undefined>(`/scenarios/${scenarioId}`, { method: 'DELETE' }),
  updateScenarioTestData: (scenarioId: string, name: string, value: string) =>
    request<ScenarioRead>(`/scenarios/${scenarioId}/test-data`, {
      method: 'PATCH',
      body: JSON.stringify({ name, value }),
    }),
  // Edit Test Data (Test Suite page) — regenerates the Scenario's current
  // TestAsset as a targeted AI edit, only after every changed field above
  // has already saved successfully.
  regenerateTestAsset: (scenarioId: string) =>
    request<{ started: boolean }>(`/scenarios/${scenarioId}/test-data/regenerate`, {
      method: 'POST',
    }),
  getRegenerateTestAssetStatus: (scenarioId: string) =>
    request<RegenerateTestAssetStatusRead>(`/scenarios/${scenarioId}/test-data/regenerate`),
  // Auto-generate test data — deterministic default fill, no AI, distinct
  // from regenerateTestAsset above (that's an AI code edit after a manual
  // change; this only ever fills still-blank fields).
  autofillScenarioTestData: (scenarioId: string) =>
    request<{ started: boolean }>(`/scenarios/${scenarioId}/test-data/auto-fill`, {
      method: 'POST',
    }),
  getAutofillScenarioTestDataStatus: (scenarioId: string) =>
    request<AutofillScenarioTestDataStatusRead>(`/scenarios/${scenarioId}/test-data/auto-fill`),
  generateSuite: (applicationId: string) =>
    request<{ suites_triggered: number }>(`/applications/${applicationId}/generate-suite`, {
      method: 'POST',
    }),
  listTestSuites: (applicationId: string) =>
    request<TestSuiteRead[]>(`/applications/${applicationId}/test-suites`),
  terminateTestSuite: (applicationId: string, suiteId: string) =>
    request<TestSuiteRead>(`/applications/${applicationId}/test-suites/${suiteId}/terminate`, {
      method: 'POST',
    }),
  // Exactly one of `journey_id` (add to an existing Journey) or
  // `journey_name` (create a new one) — the API rejects anything else.
  createLiveTestCase: (
    applicationId: string,
    prompt: string,
    journey: { journey_id: string } | { journey_name: string },
  ) =>
    request<{ request_id: string }>(`/applications/${applicationId}/live-test-cases`, {
      method: 'POST',
      body: JSON.stringify({ prompt, ...journey }),
    }),
  getLiveTestCaseRequest: (applicationId: string, requestId: string) =>
    request<LiveTestCaseRequestStatusRead>(
      `/applications/${applicationId}/live-test-cases/requests/${requestId}`,
    ),
  createRecordingSession: (applicationId: string, authMode: RecordingAuthMode, name: string) =>
    request<RecordingSessionMintRead>(`/applications/${applicationId}/recordings/sessions`, {
      method: 'POST',
      body: JSON.stringify({ auth_mode: authMode, name }),
    }),
  getGenerationStatus: (applicationId: string) =>
    request<{ available: boolean }>(`/applications/${applicationId}/generation-status`),
  getDiscoveryStatus: (applicationId: string) =>
    request<{ available: boolean; retry_count: number }>(
      `/applications/${applicationId}/discovery-status`,
    ),
  getExecutionStatus: (applicationId: string) =>
    request<{ available: boolean }>(`/applications/${applicationId}/execution-status`),
  listSchedules: (applicationId: string) =>
    request<ScheduleRead[]>(`/applications/${applicationId}/schedules`),
  createSchedule: (applicationId: string, payload: ScheduleCreate) =>
    request<ScheduleRead>(`/applications/${applicationId}/schedules`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateSchedule: (scheduleId: string, payload: ScheduleUpdate) =>
    request<ScheduleRead>(`/schedules/${scheduleId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  deleteSchedule: (scheduleId: string) =>
    request<undefined>(`/schedules/${scheduleId}`, { method: 'DELETE' }),
  enableSchedule: (scheduleId: string) =>
    request<ScheduleRead>(`/schedules/${scheduleId}/enable`, { method: 'POST' }),
  disableSchedule: (scheduleId: string) =>
    request<ScheduleRead>(`/schedules/${scheduleId}/disable`, { method: 'POST' }),
  runScheduleNow: (scheduleId: string) =>
    request<{ started: boolean }>(`/schedules/${scheduleId}/run-now`, { method: 'POST' }),
  // Admin-only (403 otherwise).
  listActivity: (query: ActivityQuery) => {
    const params = new URLSearchParams()
    for (const [key, value] of Object.entries(query)) if (value) params.set(key, String(value))
    return request<ActivityPageRead>(`/activity?${params}`)
  },
  getSettings: () => request<SettingsRead>('/settings'),
  updateSettings: (payload: SettingsUpdate) =>
    request<SettingsRead>('/settings', { method: 'PATCH', body: JSON.stringify(payload) }),
  // One application's own generation settings (Application settings).
  getGenerationSettings: (applicationId: string) =>
    request<GenerationSettings>(`/applications/${applicationId}/generation-settings`),
  updateGenerationSettings: (applicationId: string, payload: GenerationSettings) =>
    request<GenerationSettings>(`/applications/${applicationId}/generation-settings`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  getExecutionPolicy: (applicationId: string) =>
    request<ExecutionPolicyRead>(`/applications/${applicationId}/execution-policy`),
  updateExecutionPolicy: (applicationId: string, payload: ExecutionPolicyUpdate) =>
    request<ExecutionPolicyRead>(`/applications/${applicationId}/execution-policy`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  // `environment_id` omitted = the application's own (default) environment.
  triggerTestRun: (
    applicationId: string,
    payload?: {
      suite_name?: string
      test_case_ids?: string[]
      environment_id?: string
      // A saved test suite: the server resolves its test cases and run name.
      test_collection_id?: string
      // Omitted = Chrome at 1280 × 720.
      browsers?: Browser[]
      viewport?: Viewport
    },
  ) =>
    request<{ started: boolean }>(`/applications/${applicationId}/test-runs`, {
      method: 'POST',
      ...(payload ? { body: JSON.stringify(payload) } : {}),
    }),
  listCollections: (applicationId: string) =>
    request<CollectionSummary[]>(`/applications/${applicationId}/test-collections`),
  listCollectionCases: (applicationId: string) =>
    request<CollectionCaseRead[]>(`/applications/${applicationId}/test-collection-cases`),
  getCollection: (collectionId: string) =>
    request<CollectionDetail>(`/test-collections/${collectionId}`),
  createCollection: (applicationId: string, name: string) =>
    request<CollectionSummary>(`/applications/${applicationId}/test-collections`, {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),
  renameCollection: (collectionId: string, name: string) =>
    request<CollectionSummary>(`/test-collections/${collectionId}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  // One atomic diff of `Scenario` ids (`CollectionCaseRead.scenario_id`).
  changeCollectionMembers: (collectionId: string, change: { add?: string[]; remove?: string[] }) =>
    request<CollectionSummary>(`/test-collections/${collectionId}/members`, {
      method: 'PUT',
      body: JSON.stringify({ add: change.add ?? [], remove: change.remove ?? [] }),
    }),
  // A suite with runs is refused (409 SUITE_HAS_RUNS) unless `deleteRuns` — the
  // caller asks the user first, since that also removes those runs.
  deleteCollection: (collectionId: string, deleteRuns = false) =>
    request<void>(`/test-collections/${collectionId}${deleteRuns ? '?delete_runs=true' : ''}`, {
      method: 'DELETE',
    }),
  listTestRuns: (applicationId: string, cursor: string | null = null, limit = 10, q = '') =>
    request<TestRunCursorPageRead>(
      `/applications/${applicationId}/test-runs?limit=${limit}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}${
        q ? `&q=${encodeURIComponent(q)}` : ''
      }`,
    ),
  getTestRun: (applicationId: string, testRunId: string) =>
    request<TestRunRead>(`/applications/${applicationId}/test-runs/${testRunId}`),
  // Returns the run already cancelled (DB first, workflow after) — apply it
  // directly instead of waiting for the next poll. 409 when it had finished.
  cancelTestRun: (applicationId: string, testRunId: string) =>
    request<TestRunRead>(`/applications/${applicationId}/test-runs/${testRunId}/cancel`, {
      method: 'POST',
    }),
  getAllureReportUrl: (applicationId: string, testRunId: string) =>
    request<{ url: string }>(`/applications/${applicationId}/test-runs/${testRunId}/allure-report`),
  listTestResultArtifacts: (testResultId: string) =>
    request<TestResultArtifactRead[]>(`/test-results/${testResultId}/artifacts`),
  healTestResult: (testResultId: string) =>
    request<{ started: boolean }>(`/test-results/${testResultId}/heal`, { method: 'POST' }),
  getTestSuiteStatus: (applicationId: string, page = 1, pageSize = 10, q = '', source = '') =>
    request<TestAssetStatusPageRead>(
      `/applications/${applicationId}/test-suite-status?page=${page}&page_size=${pageSize}${
        q ? `&q=${encodeURIComponent(q)}` : ''
      }${source && source !== 'all' ? `&source=${encodeURIComponent(source)}` : ''}`,
    ),
  getTestAssetCode: (testAssetId: string) =>
    request<TestAssetCodeRead>(`/test-assets/${testAssetId}/code`),
  getOverview: (applicationId: string) =>
    request<OverviewRead>(`/applications/${applicationId}/overview`),
  // Not built on request<T>() — that helper always calls response.json(),
  // which throws on a binary zip body (Story 4.3).
  // `environmentId` omitted = the default environment; `testCollectionId`
  // omitted = every test case.
  downloadTestSuiteProject: async (applicationId: string, environmentId?: string, testCollectionId?: string) => {
    const query = new URLSearchParams()
    if (environmentId) query.set('environment_id', environmentId)
    if (testCollectionId) query.set('test_collection_id', testCollectionId)
    const queryString = query.toString()
    const response = await fetch(
      `${API_BASE}/applications/${applicationId}/test-suites/download${queryString ? `?${queryString}` : ''}`,
      { credentials: 'include' },
    )
    if (!response.ok) {
      const body = await response.json().catch(() => null)
      throw new ApiError(body?.detail ?? response.statusText, response.status)
    }
    const blob = await response.blob()
    const disposition = response.headers.get('Content-Disposition') ?? ''
    const match = /filename="([^"]+)"/.exec(disposition)
    const filename = match?.[1] ?? 'tests.zip'
    const url = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = filename
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
    } finally {
      URL.revokeObjectURL(url)
    }
  },
}

export { ApiError }
