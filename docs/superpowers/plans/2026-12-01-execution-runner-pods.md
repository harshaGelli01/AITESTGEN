# Execution Runner Pods, Run Queue and Temporal UI Sign-in — Implementation Plan

**Status: PARKED by the user (2026-12-01). Nothing in this plan is built.**

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** AI-written tests run in a per-test-run pod that shares nothing with the worker or other organizations; at most 3 test runs execute at once and the rest queue visibly; the Temporal UI requires sign-in.

**Architecture:** The execution worker keeps orchestrating (assembly, healing, reports, results). Every command that runs project code goes through one seam, `execution_worker/runner.py`: in `local` mode it is today's subprocess; in `pod` mode it creates a Kubernetes Job per test run (plain REST calls with `httpx`), pushes the project to a small agent in that pod, runs the command there and pulls results back. A run slot is claimed atomically in `PrepareTestRunActivity` under a Postgres advisory lock; the workflow retries every 30 s while queued.

**Tech Stack:** Python 3.14, Temporal (workflow `patched`), httpx, Postgres advisory locks, Python stdlib HTTP server (agent), Docker, Kubernetes Jobs/RBAC/NetworkPolicy, AWS ALB Cognito auth, React/TypeScript (toast).

**Spec:** `docs/superpowers/specs/2026-12-01-execution-runner-pods-design.md`

## Global Constraints

- `EXECUTION_RUNNER` defaults to `local`; local behaviour (laptops, today's tests) must not change.
- Results, artifacts and Allure output identical in both modes.
- `MAX_CONCURRENT_TEST_RUNS` default `3`; queued runs re-check every 30 s; oldest first is not required beyond "first to re-check after a slot frees".
- Busy copy (exact): "The server is busy with other test runs. Yours will start automatically in about 30 seconds."
- Capacity failure copy (exact): "No test runner was available — try again or ask your administrator to add capacity."
- Runner pod: no secrets, no service-account token, non-root uid 10001, caps dropped, seccomp RuntimeDefault; Job `ttlSecondsAfterFinished: 300`, `activeDeadlineSeconds: 86400`, `backoffLimit: 0`; agent exits after 900 s idle.
- No new Python dependency for Kubernetes (use `httpx`, in-cluster token/CA files).
- Workflow changes guarded by `workflow.patched("run-queue")`; runs in flight at deploy replay unchanged.
- Never run a full test suite; targeted test files only (CLAUDE.md). Keep CRLF files CRLF.
- Don't commit: the user reviews and commits.

## Review Focus

1. Two runs claiming the last slot at the same instant must not both start — Task 1 `test_slot_claim_is_atomic`.
2. A run stuck "running" from a crashed worker must not hold a slot forever (only runs started in the last 6 h count) — Task 1 `test_stale_running_runs_do_not_hold_slots`.
3. A heal rerun after the run's pod is gone (manual "Retry with self-heal") must get a fresh pod — Task 4 `test_ensure_recreates_a_missing_runner`.
4. A spec path or tar entry trying to escape the project (`../`, absolute, symlink) must be refused by the agent — Task 2 `test_tar_cannot_escape_the_project`.
5. Pod-mode timeouts must surface exactly like local ones (`TimeoutError`), so "timed_out" results are unchanged — Task 4 `test_pod_timeout_raises_timeout_error`.

---

### Task 1: Run queue (3 at once, the rest wait visibly)

**Files:**
- Create: `packages/domain/src/domain/run_slots.py`
- Modify: `packages/workflows/src/workflows/execution_workflow.py` (`PrepareTestRunActivityResult` + `_run`)
- Modify: `apps/workers/execution/src/execution_worker/activities.py` (`_prepare_test_run_sync`, before the `TestRun(...)` insert)
- Modify: `apps/api/src/api/main.py` (`POST /applications/{external_id}/test-runs`, ~line 4185)
- Modify: `apps/web/src/api.ts` (`triggerTestRun` return type) and every caller of `triggerTestRun` (find with `grep -rn triggerTestRun apps/web/src`)
- Test: `packages/domain/tests/test_run_slots.py` (Postgres), `apps/workers/execution/tests/test_run_queue.py`, `apps/api/tests/test_run_queue_api.py`, web: the caller's existing test file

**Interfaces:**
- Produces (`domain.run_slots`): `RUN_SLOT_LOCK_KEY: int = 7_402_118`; `max_concurrent_test_runs() -> int` (env `MAX_CONCURRENT_TEST_RUNS`, default 3, min 1); `count_running_test_runs(session) -> int` (TestRun.status == "running" and started_at > now − 6 h); `claim_run_slot(session) -> bool` (takes `pg_advisory_xact_lock(RUN_SLOT_LOCK_KEY)` in the current transaction, then `count < max`; caller inserts its TestRun and commits in the same transaction).
- Produces: `PrepareTestRunActivityResult.queued: bool = False`; API response `{"started": true, "queued": bool}`.

- [ ] Step 1: tests — `test_slot_claim_is_atomic` (two sessions, max=1, threads call claim+insert concurrently → exactly one running row); `test_stale_running_runs_do_not_hold_slots` (a running row started 7 h ago doesn't count); `test_prepare_returns_queued_without_rows` (3 running rows → `_prepare_test_run_sync` returns `queued=True`, no TestRun/TestResult created); API `test_trigger_reports_busy` (3 running → `queued: true`, workflow still started); workflow `test_queued_prepare_is_retried_after_30s` (Temporal test env with time skipping: first Prepare queued, second not → two Prepare calls, ≥30 s apart).
- [ ] Step 2: run them — FAIL (missing module/field).
- [ ] Step 3: implement. In `_run`: `while True: prep = await execute_activity(...); if not prep.queued or not workflow.patched("run-queue"): break; await workflow.sleep(timedelta(seconds=30))`. In Prepare: call `claim_run_slot(session)` immediately before building `TestRun(...)`; if False return `PrepareTestRunActivityResult(test_run_id="", blocked=False, queued=True)`.
- [ ] Step 4: UI — when `queued` is true, show the busy copy as a toast (existing `Toast`), keep today's navigation.
- [ ] Step 5: run the tests and `npx tsc --noEmit -p tsconfig.app.json` — PASS.

### Task 2: Runner agent

**Files:** Create `apps/runner/agent.py`, `apps/runner/tests/test_agent.py` (stdlib + pytest; run with `uv run --no-project --with pytest pytest apps/runner/tests -q`).

**Interfaces (HTTP, port 8080, header `X-Runner-Token` must equal env `RUNNER_TOKEN`, else 401):**
- `GET /health` → `{"ok": true, "running": n}` (no token needed).
- `PUT /files` body = gzip tar → extracted into `/work/project` (env `RUNNER_WORKDIR`); refuse absolute paths, `..`, symlinks/hardlinks (400); one extraction at a time (lock).
- `POST /exec` JSON `{"argv": [...], "env": {...}, "timeout": seconds|null, "pull": [relative paths]}` → JSON `{"returncode": int, "timed_out": bool, "stdout": b64, "stderr": b64, "files": b64 gzip tar of the pull paths that exist}`. `argv` must start with `["npm","install"]`, `["npx","playwright","install"]` or `["npx","playwright","test"]` (else 400); runs with cwd = workdir, env = agent's own `PATH`/`HOME`/`PLAYWRIGHT_BROWSERS_PATH`/`NPM_CONFIG_CACHE` plus request env minus those keys; new process group, killed on timeout.
- Exits 0 after `RUNNER_IDLE_SECONDS` (default 900) with no request and nothing running.

- [ ] Step 1: tests — token required; `test_tar_cannot_escape_the_project` (`../x`, `/etc/x`, symlink → 400, nothing written); disallowed argv → 400; exec of `npx playwright test` replaced by a fake `npx` on PATH that writes `test-results/r1/a.txt` and prints JSON → response returncode, stdout and pulled file round-trip; timeout → `timed_out: true` and process gone; idle exit.
- [ ] Step 2: FAIL. Step 3: implement (`http.server.ThreadingHTTPServer`, `tarfile` with `filter="data"`, `subprocess.Popen(start_new_session=True)`). Step 4: PASS.

### Task 3: Runner image

**Files:** Create `apps/runner/Dockerfile`; Modify `ops/jenkins/Jenkinsfile-execution-worker` and `ops/stage/jenkins/Jenkinsfile-execution-worker` (build/push `${ECR_REPO}-runner:${IMAGE_TAG}`, substitute `REPLACE_RUNNER_IMAGE` in the worker manifest).

- Image: `python:3.14-slim` + Node 20 + `@playwright/test@1.62.1` global + `npx playwright install --with-deps chromium firefox webkit` into `/ms-playwright` owned by `runner` (uid 10001) + npm warm cache for the Allure packages (same lines as `apps/workers/execution/Dockerfile`) + `agent.py`; `USER runner`; `ENTRYPOINT ["python","/opt/runner/agent.py"]`; no Vantage code.

- [ ] Step 1: build it. Step 2: container check (`docker run --cap-drop ALL --security-opt no-new-privileges -e RUNNER_TOKEN=t -p 18080:8080`), then from the host with a script: PUT a minimal project (package.json with `@playwright/test@1.62.1`, a config with 3 browser projects, one spec), exec `npm install`, `npx playwright install chromium firefox webkit`, `npx playwright test --reporter=json` pulling `test-results` → 3 passed. Step 3: remove the image afterwards (disk).

### Task 4: Worker runner seam (`execution_worker/runner.py`)

**Files:** Create `apps/workers/execution/src/execution_worker/runner.py`, `apps/workers/execution/tests/test_runner.py`.

**Interfaces:**
- `MODE = os.environ.get("EXECUTION_RUNNER", "local")`
- `async def run_in_project(project_dir: Path, argv: list[str], *, env: dict[str, str], timeout: float | None, pull: Sequence[str] = ()) -> tuple[int, bytes, bytes]` — local: `run_process(shutil.which(argv[0]) or argv[0], *argv[1:], cwd=str(project_dir), env=env, timeout=timeout)`; pod: ensure runner, push project tar (exclude `node_modules`, `test-results`, `allure-results`, `.runs`), exec, extract the returned tar into `project_dir`; `timed_out` → `raise TimeoutError`.
- `def run_in_project_sync(...)` — same, sync (`run_process_sync` locally; `asyncio.run`-free sync httpx in pod mode).
- `async def release(project_dir: Path) -> None` — pod: delete the run's Job (propagation Background); local: no-op.
- `class RunnerUnavailable(RuntimeError)` with the capacity copy.
- Kubernetes (in-cluster: `https://kubernetes.default.svc`, token `/var/run/secrets/kubernetes.io/serviceaccount/token`, CA `.../ca.crt`, namespace from `.../namespace`): Job name `test-runner-<project_dir.name>` (lowercase, ≤63); labels `app=test-runner`, `test-run=<project_dir.name>`; annotation `vantage.io/runner-token` = `secrets.token_urlsafe(32)` (read back by any worker replica — survives restarts); pod spec per Global Constraints, image env `RUNNER_IMAGE`, resources requests cpu 500m / mem 1Gi, limits cpu 2 / mem 4Gi; pod found via `labelSelector=job-name=<name>`, ready when `/health` answers on `podIP:8080`; wait up to 600 s, else `RunnerUnavailable`.

- [ ] Step 1: tests with an `httpx.MockTransport` Kubernetes API and the real agent from Task 2 started on a free port as the "pod": local mode calls `run_process` with resolved argv and unchanged cwd/env; pod mode creates the Job once per run (second call reuses it), pushes, execs, extracts pulled files; `test_ensure_recreates_a_missing_runner` (Job 404 → created again); `test_pod_timeout_raises_timeout_error`; no capacity within the wait → `RunnerUnavailable`; `release` deletes the Job.
- [ ] Step 2: FAIL. Step 3: implement. Step 4: PASS.

### Task 5: Route the execution worker through the seam

**Files:** Modify `apps/workers/execution/src/execution_worker/activities.py`: `_install_project` (npm/playwright install), `_run_auth_setup_once` and `_refresh_auth_once` (pull `.auth`), `_run_playwright_test` (pull `test-results/<test_result_id>` and the attempt's Allure folder), Finalize / `_cleanup_cancelled_test_run_sync` / `_remove_project_dir` callers → `release(project_dir)`. Test: `apps/workers/execution/tests/test_runner_routing.py`.

- [ ] Step 1: tests — with `runner.run_in_project` patched to record calls: each of the four functions sends the same argv/env it runs today and the documented `pull` list; Finalize and cancel-cleanup call `release`. Existing tests stay green: `test_activities.py`, `test_code_guard.py`, `test_infra_classifier.py`.
- [ ] Step 2: FAIL. Step 3: implement (the code guard in `_run_playwright_test` stays before the runner call). Step 4: PASS, then run a real local test run end to end in the dev stack (`EXECUTION_RUNNER=local`) — same results as before.

### Task 6: Kubernetes manifests and Temporal UI sign-in (both `ops/k8s` and `ops/stage/k8s`)

**Files:**
- Create `14-test-runner.yaml`: ServiceAccount `execution-worker`; Role (jobs create/get/delete, pods get/list) + RoleBinding; NetworkPolicy `test-runner` (podSelector `app=test-runner`: ingress only from `app=execution-worker` on 8080; egress DNS + `0.0.0.0/0` minus private ranges, metadata, the Postgres host); ResourceQuota `test-runner` (pods 6).
- Modify `10-execution-worker.yaml`: `serviceAccountName: execution-worker`, `automountServiceAccountToken: true` (test code no longer runs in this pod), env `EXECUTION_RUNNER=pod`, `RUNNER_IMAGE=REPLACE_RUNNER_IMAGE`, `MAX_CONCURRENT_TEST_RUNS=3`.
- Modify `13-execution-network-policy.yaml`: egress to `app=test-runner` pods on 8080; egress to the Kubernetes API endpoints (`ipBlock` list with a placeholder comment filled per environment from `kubectl get endpoints kubernetes`).
- Modify `05-temporal-ingress.yaml`: ALB Cognito auth annotations (`auth-type: cognito`, `auth-idp-cognito` JSON with `REPLACE_COGNITO_USER_POOL_ARN` / `REPLACE_COGNITO_CLIENT_ID` / `REPLACE_COGNITO_DOMAIN`, `auth-on-unauthenticated-request: authenticate`, `auth-scope: openid`, `auth-session-timeout: "28800"`).
- [ ] Step 1: kubeconform strict on both sets — valid. Step 2: no duplicate env names (script from the secrets task).

### Task 7: Environment guide, docs, review

**Files:** Create `ops/RUNNER-PODS-ROLLOUT.md` (environment-level steps: enable and verify NetworkPolicy enforcement on EKS VPC CNI, create the runner ECR repo, fill the Kubernetes-API endpoints, create the Cognito user pool/app client/domain and users and fill the ingress placeholders, rollout order stage → prod, verification commands, rollback = `EXECUTION_RUNNER=local`); update the spec's status and the guardrails ledger.
- [ ] Step 1: write it. Step 2: fresh whole-change review; fix Critical/Important; re-run every task's tests.
