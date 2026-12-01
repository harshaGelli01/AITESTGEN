"""Execution worker process — Run All Tests feature, plus CleanupWorkflow.

Registers `ApplicationTestExecutionWorkflow` and its three Activities
against a local Temporal server, on its own task queue
(`execution-task-queue`) — a dedicated worker, separate from
discovery/generation, so this feature's resource use (real browser
processes per test, a Node toolchain) scales and fails independently of
scenario/Playwright-code generation.

Also registers `CleanupWorkflow` and its two Activities (deleted-project
purge, AD-2) on the same task queue — that job is light (DB deletes plus a
handful of Vault/S3 calls) and needs every dependency this worker already
has (`secrets-client`, `object-store`, `sqlmodel`/`psycopg`), so it doesn't
warrant its own deployment. Same reasoning for `ScheduledExecutionWorkflow`
and `CheckScheduleGateActivity` (Schedules feature) — the gate is two
indexed DB reads, light enough to ride along here rather than get its own
deployment — and for `ReconcileStaleTestRunsWorkflow`/
`ReconcileStaleTestRunsActivity`, a periodic sweep that force-completes any
`TestRun` stuck `"running"` past `TEST_RUN_STALE_AFTER` (see that module's
docstring for what it's closing the gap on).

`max_workers` on the activity executor doubles as this worker's
cross-TestRun concurrency ceiling (decision: bounded independently of the
per-run `asyncio.Semaphore` in `ApplicationTestExecutionWorkflow`, which
only bounds concurrency *within* one run) — configurable via
`EXECUTION_WORKER_MAX_CONCURRENT_ACTIVITIES` since the right number depends
on the host's real CPU/memory budget for concurrent browser processes, not
something to hardcode.

Run with: uv run --package execution-worker python -m execution_worker.worker
"""

import asyncio
import ctypes
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker
from workflows import (
    EXECUTION_TASK_QUEUE,
    ApplicationTestExecutionWorkflow,
    CleanupWorkflow,
    HealTestExecutionWorkflow,
    ReconcileStaleTestRunsWorkflow,
    ScheduledExecutionWorkflow,
)
from workflows.activity_logging import ActivityLogging, configure_logging

from execution_worker.activities import (
    cleanup_cancelled_test_run_activity,
    execute_test_activity,
    finalize_test_run_activity,
    force_complete_test_run_activity,
    generate_allure_report_activity,
    heal_test_activity,
    prepare_test_run_activity,
    reconcile_stale_test_runs_activity,
    send_test_run_report_email_activity,
)
from execution_worker.add_test_case_activities import (
    discard_test_run_activity,
    prepare_single_test_run_activity,
    read_test_result_status_activity,
)
from execution_worker.cleanup_activities import (
    find_purge_candidates_activity,
    purge_application_activity,
)
from execution_worker.project_cache import sweep_stale_project_dirs
from execution_worker.schedule_activities import check_schedule_gate_activity

TEMPORAL_ADDRESS = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
MAX_CONCURRENT_ACTIVITIES = int(os.environ.get("EXECUTION_WORKER_MAX_CONCURRENT_ACTIVITIES", "20"))


def hide_worker_environment() -> None:
    """AI guard: the tests this worker runs (AI-written code) run as the same
    user, and could read /proc/<worker>/environ — the database URL, Vault
    token, cloud and gateway keys. A non-dumpable process's /proc entries are
    readable only with CAP_SYS_PTRACE, which the pod drops. Linux only;
    elsewhere a no-op."""
    if not sys.platform.startswith("linux"):
        return
    try:
        if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE) failed")
    except (OSError, AttributeError):
        logging.getLogger(__name__).warning(
            "could not hide the worker's environment from the tests it runs", exc_info=True
        )


async def main() -> None:
    configure_logging()
    # A directory left behind by a run that crashed before its own
    # FinalizeTestRunActivity could clean up after itself — swept once at
    # startup rather than left to accumulate indefinitely.
    sweep_stale_project_dirs()
    client = await Client.connect(TEMPORAL_ADDRESS)
    worker = Worker(
        client,
        interceptors=[ActivityLogging()],  # start / done / failed + timing, every activity
        task_queue=EXECUTION_TASK_QUEUE,
        workflows=[
            ApplicationTestExecutionWorkflow,
            HealTestExecutionWorkflow,
            CleanupWorkflow,
            ScheduledExecutionWorkflow,
            ReconcileStaleTestRunsWorkflow,
        ],
        activities=[
            prepare_test_run_activity,
            execute_test_activity,
            heal_test_activity,
            generate_allure_report_activity,
            send_test_run_report_email_activity,
            finalize_test_run_activity,
            force_complete_test_run_activity,
            cleanup_cancelled_test_run_activity,
            find_purge_candidates_activity,
            purge_application_activity,
            check_schedule_gate_activity,
            reconcile_stale_test_runs_activity,
            # Shared NLM building blocks — `LiveExplorationTestWorkflow`
            # itself runs on GENERATION_TASK_QUEUE (see
            # generation_worker/worker.py), but dispatches these here with an
            # explicit task_queue=EXECUTION_TASK_QUEUE override.
            prepare_single_test_run_activity,
            read_test_result_status_activity,
            discard_test_run_activity,
        ],
        # find_purge_candidates_activity/purge_application_activity/
        # check_schedule_gate_activity are sync (plain `def`, not
        # `async def`) — Temporal requires an explicit activity_executor to
        # run any non-async activity in a thread.
        activity_executor=ThreadPoolExecutor(max_workers=MAX_CONCURRENT_ACTIVITIES),
        max_concurrent_activities=MAX_CONCURRENT_ACTIVITIES,
    )
    print(
        f"Execution worker polling task queue '{EXECUTION_TASK_QUEUE}' at {TEMPORAL_ADDRESS} "
        f"(max_concurrent_activities={MAX_CONCURRENT_ACTIVITIES})"
    )
    await worker.run()


if __name__ == "__main__":
    hide_worker_environment()
    asyncio.run(main())
