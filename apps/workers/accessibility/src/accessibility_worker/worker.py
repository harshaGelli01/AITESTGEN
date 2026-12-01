"""Accessibility worker process: page discovery on `accessibility-task-queue`.

Run with: uv run --package accessibility-worker python -m accessibility_worker.worker
"""

import asyncio
import os

from temporalio.client import Client
from temporalio.worker import Worker
from workflows import ACCESSIBILITY_TASK_QUEUE, AccessibilityDiscoveryWorkflow
from workflows.activity_logging import ActivityLogging, configure_logging

from accessibility_worker.activities import discover_pages, mark_discovery_failed

TEMPORAL_ADDRESS = os.environ.get("TEMPORAL_ADDRESS", "localhost:7233")
MAX_CONCURRENT_ACTIVITIES = int(
    os.environ.get("ACCESSIBILITY_WORKER_MAX_CONCURRENT_ACTIVITIES", "4")
)


async def main() -> None:
    configure_logging()
    client = await Client.connect(TEMPORAL_ADDRESS)
    worker = Worker(
        client,
        interceptors=[ActivityLogging()],
        task_queue=ACCESSIBILITY_TASK_QUEUE,
        workflows=[AccessibilityDiscoveryWorkflow],
        activities=[discover_pages, mark_discovery_failed],
        max_concurrent_activities=MAX_CONCURRENT_ACTIVITIES,
    )
    print(
        f"Accessibility worker polling task queue '{ACCESSIBILITY_TASK_QUEUE}' at {TEMPORAL_ADDRESS}"
    )
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
