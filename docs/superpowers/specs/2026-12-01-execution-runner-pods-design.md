# Test runs in their own pod (execution runner pods) — design

Status: PARKED by the user (2026-12-01) — revisit later; nothing from it is built.

## Why

AI-written Playwright tests run today as a subprocess of the execution worker,
in the worker's own pod, as the same Linux user. The worker hides its own
environment (`prctl(PR_SET_DUMPABLE, 0)`) and the test process gets a cleaned
environment, but the test still shares with the worker and with every other
test run in that pod:

- **the filesystem** — other runs' project folders under
  `/tmp/aitestgen-execution`, including another organization's saved signed-in
  session (`.auth/state.json`): a real cross-tenant gap;
- **the network** — PostgreSQL, Vault and Temporal, which the worker needs
  (Temporal has no authentication);
- **the kernel and the pod's resources**.

A static code check can't close these: code that builds a path or address at
run time gets past it.

## Goal

The code that runs a test never shares a filesystem, network position or
credentials with the worker or with another organization's runs.

- One **runner pod per test run** (a test run belongs to one application, so
  one organization). Everything the run executes — `npm ci`, the sign-in setup,
  every spec, every heal rerun — runs there.
- The runner pod holds **no platform secret**: no database URL, Vault token,
  AI-gateway, S3 or SMTP key, no Kubernetes service-account token. It gets only
  that run's project and that run's application login.
- Its network reaches **the internet only** (the application under test):
  nothing inside the cluster or the VPC, no cloud metadata.

## Non-goals

- Explorer, discovery, the live test-case agent and recording drive browsers
  with Vantage's own Python code, not AI-written code; they stay where they are.
- No change to how tests are generated, healed, reported or stored.
- No change to local development: laptops have no Kubernetes.

## Anti-goals (a failure even if it works)

- A test run slower by more than about 30 seconds of fixed start-up.
- A runner pod left running after its test run ends (cost, and a live login).
- Losing a test result or an artifact that today's run keeps.

## How it works

Keep the worker as the orchestrator; move only "run code" to the runner.

1. **PrepareTestRunActivity** (unchanged up to assembly) assembles the project
   on the worker as today, then, in runner mode:
   - creates the run's runner pod (labels: `app=test-runner`,
     `test-run=<id>`; `activeDeadlineSeconds` = the run's time limit;
     a random per-run token in its env);
   - waits until its small HTTP agent answers;
   - uploads the project (tar of the project folder without `node_modules`)
     to `PUT /project`; the agent unpacks it, runs `npm ci` from its warm cache
     and `npx playwright install` for the run's browsers;
   - runs the sign-in setup through `POST /run`.
2. **ExecuteTestActivity / heal / auth refresh**: `_run_playwright_test` (and
   the sign-in setup) call `POST /run` on the run's agent instead of starting
   `npx playwright test` locally: spec path, arguments, and the environment
   that test needs today (base URL, browser, viewport, and — only when the spec
   needs it — the login or saved session). The agent runs it, then returns the
   exit code, stdout/stderr (the JSON report) and a tar of that attempt's
   output and Allure folders. The worker unpacks them into its local project
   folder, so artifact handling, Allure reports and result persistence stay
   exactly as they are. Healing edits the spec on the worker and re-uploads
   that one file (`PUT /files`) before rerunning.
3. **Finalize / cancel / cleanup** delete the run's pod;
   `ReconcileStaleTestRunsActivity` also deletes any runner pod whose run has
   ended (orphans after a worker crash). `activeDeadlineSeconds` is the last
   resort.
4. **Local mode** (`EXECUTION_RUNNER=local`, the default): today's subprocess
   path, unchanged. `EXECUTION_RUNNER=pod` in the cluster.

The runner agent is a single small program (Python standard library HTTP server
in the runner image): it accepts only requests carrying the run's token, only
runs `npx playwright test` / `npm ci` / `npx playwright install` with
arguments it validates, and keeps nothing between runs (the pod is deleted).

## Code changes (this repo)

- New `apps/runner/`: the agent and its Dockerfile (Node, Playwright 1.62.1,
  Chromium/Firefox/WebKit, warm npm cache, user `runner` uid 10001, no Vantage
  code, no secrets).
- `execution_worker`: a runner client (create/wait/delete pod with the
  official `kubernetes` Python client; upload project; run; fetch results), and
  `_run_playwright_test`, `_run_auth_setup_once`, `_refresh_auth_once`,
  `_install_project` and heal reruns routed through it in pod mode.
- Tests: the runner client against a fake agent; the agent's own tests
  (token check, argument validation, tar round trip).

## DevOps changes (cluster and AWS)

- **RBAC**: a ServiceAccount for the execution worker with a Role limited to
  `pods` create/get/list/watch/delete (and `pods/log` get) in its namespace;
  the worker pod mounts that token (today it mounts none). Test code no longer
  runs in the worker pod, so the token is out of its reach.
- **Runner image** built and pushed alongside the others (Jenkins).
- **NetworkPolicies**: runner pods — ingress only from execution-worker pods on
  the agent port; egress DNS + public internet minus private ranges and
  metadata. The execution worker — egress to runner pods on the agent port
  added to today's policy.
- **Capacity**: one pod per running test run (CPU 2 / memory 4 Gi per pod,
  like today's worker limits); a node pool or autoscaler that can absorb the
  peak number of concurrent runs; a ResourceQuota on runner pods.
- The CNI must enforce NetworkPolicy (EKS: VPC CNI with network policy
  enabled).

## Constraints

- Results, artifacts and Allure output identical to today's.
- Pod start-up (image pulled, browsers cached in the image) budget: under
  30 s per run, paid once per run, not per test.
- Works for runs started by schedules and CI, not only from the UI (the worker
  creates the pod, not the API).

## Decided by the user

- Temporal UI access: company sign-in (OIDC) on the load balancer (2026-12-01).
- Authoring proves scenarios like Explore (proof replays from Settings).

## Decided by Claude (the user may change)

- **Runner egress** also excludes Vantage's own PostgreSQL address; the
  Temporal UI gets company sign-in; the API and recording ingresses already
  require a session. The Temporal gRPC frontend is not exposed publicly.
- **Pod lifetime**: the worker deletes the pod when the run ends (Finalize,
  cancel, cleanup); `ReconcileStaleTestRunsActivity` deletes runner pods whose
  owning workflow is closed (checked in Temporal by the workflow id label), so
  a long run is never cut short; `activeDeadlineSeconds` = 24 h only as the
  last resort.
- **Manual "Retry with self-heal" on a finished run** gets its own short-lived
  runner pod (its own start-up), deleted at the end of that heal workflow,
  labelled with the heal workflow id so reconcile leaves it alone while it runs.
- **No capacity → wait, then fail**: a run waits up to 10 minutes for its pod
  to start, then fails with "No test runner was available — try again or ask
  your administrator to add capacity"; schedules and CI see that reason.
- **Worker→runner traffic is plain HTTP inside the cluster** with a per-run
  token and a NetworkPolicy that admits only execution-worker pods; TLS
  between them is a later hardening step.
- `npm install` (the projects have no lockfile), and `.auth/state.json` copied
  back to the worker after sign-in/refresh (heal's live inspection reads it).
- No fallback to local execution when pod mode fails.

- One pod per **test run**, not per test: closes the cross-tenant gap (one run
  = one organization) with one start-up per run instead of one per test
  (≈1.6 min per test measured on 2026-12-01; a per-test pod would add
  10–30 s to each).
- Worker-to-runner over HTTP with a per-run token, not S3 or a shared volume:
  no new storage, no shared disk between tenants.
- Official `kubernetes` Python client, not `kubectl`.

## Left to the builder

- Agent framework details, tar format, retry/backoff for pod start-up, exact
  resource requests, how the per-run token is generated and stored for the
  run's activities (in memory is not enough across worker restarts — the run
  row or a pod annotation).

## Answers (2026-12-01)

The user delegated these; recorded as Claude's calls on their brief:

- **Capacity**: early-stage tool; two users running at once must just work.
  At most `MAX_CONCURRENT_TEST_RUNS` (default **3**) test runs execute at once,
  counted across the whole deployment (local mode too, so behaviour is the
  same everywhere). A run started beyond that is **queued**: the user sees
  "The server is busy with other test runs. Yours will start automatically.",
  the run shows as queued, the worker re-checks every **30 seconds** and starts
  it when a slot frees (oldest first). Schedules and CI queue the same way.
  No warm-node spend: start-up may take minutes only when the cluster has to
  add a node; at 3 runs that should not happen.
- **Private networks**: out of scope for this phase — runners reach public
  applications only.
- **Network-policy enforcement**: unknown; the rollout notes give the
  environment steps to check and enable it, stage first.
- **Temporal UI**: no company identity provider is needed — **Amazon Cognito
  authentication on the ALB** (`alb.ingress.kubernetes.io/auth-type: cognito`)
  with a small user pool the team manages. Workers use Temporal's internal
  gRPC address (7233), never the UI host, so test creation and execution are
  unaffected.
- **No change to test creation or execution behaviour**: `EXECUTION_RUNNER=local`
  stays the default (laptops, today's path); the cluster sets `pod`. Results,
  artifacts and Allure output are identical in both modes.
