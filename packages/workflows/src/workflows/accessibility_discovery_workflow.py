"""AccessibilityDiscoveryWorkflow — one page-discovery run of the
Accessibility module (`AccessibilityPageDiscovery`), on its own task queue
and worker (`apps/workers/accessibility`). Functional Testing's
`DiscoveryWorkflow` is not involved.

Temporal history holds the run's external id and counts only — never a URL,
credential or cookie: the activity loads everything else from the database.

One long activity with heartbeats and no Temporal retries (retries happen
per request inside the crawl). A crash or timeout marks the run failed; a
cancel waits for the activity to write `cancelled` itself.
"""

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, CancelledError
from temporalio.workflow import ActivityCancellationType

ACCESSIBILITY_TASK_QUEUE = "accessibility-task-queue"
ACCESSIBILITY_DISCOVER_PAGES_ACTIVITY_NAME = "AccessibilityDiscoverPagesActivity"
ACCESSIBILITY_MARK_DISCOVERY_FAILED_ACTIVITY_NAME = "AccessibilityMarkDiscoveryFailedActivity"


def accessibility_discovery_workflow_id(run_external_id: str) -> str:
    return f"a11y-discovery-{run_external_id}"


@dataclass
class AccessibilityDiscoverPagesInput:
    run_id: str


@dataclass
class AccessibilityDiscoverPagesOutput:
    status: str
    pages_visited: int
    not_visited: int


@dataclass
class AccessibilityMarkDiscoveryFailedInput:
    run_id: str
    failure_reason: str


@workflow.defn(name="AccessibilityDiscoveryWorkflow")
class AccessibilityDiscoveryWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> str:
        try:
            result = await workflow.execute_activity(
                ACCESSIBILITY_DISCOVER_PAGES_ACTIVITY_NAME,
                AccessibilityDiscoverPagesInput(run_id=run_id),
                # The crawl stops itself at 15 minutes; this only catches a
                # worker that died or hung.
                start_to_close_timeout=timedelta(minutes=20),
                heartbeat_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=1),
                cancellation_type=ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                result_type=AccessibilityDiscoverPagesOutput,
            )
        except ActivityError as exc:
            if isinstance(exc.cause, CancelledError):
                raise
            await workflow.execute_activity(
                ACCESSIBILITY_MARK_DISCOVERY_FAILED_ACTIVITY_NAME,
                AccessibilityMarkDiscoveryFailedInput(run_id=run_id, failure_reason="error"),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            return "failed"
        return result.status
