"""Accessibility page discovery — finding the pages a later scan will check.

Runs on the accessibility worker (`AccessibilityDiscoveryWorkflow`, queue
`accessibility-task-queue`); Functional Testing's discovery is never used.

* Starts automatically when an application is added (`discovery_required`),
  and from "Find pages" (`POST .../discoveries`). No worker polling the queue
  is a 503 `ACCESSIBILITY_UNAVAILABLE`; one run at a time per application
  (409 `DISCOVERY_RUNNING`, race-safe through a partial unique index).
* Stop (`POST .../discoveries/{run}/cancel`) cancels the workflow; the worker
  writes `cancelled` and keeps the pages found so far.
* Pages: list (`?view=`), include/exclude, and add one by hand. A
  re-discovery never changes `included` — that is the user's choice.

Access: every route reaches its application through
`require_accessibility_application` (read = viewer, change = contributor),
so a hidden application is a 404.
"""

import logging
import uuid
from datetime import UTC, datetime
from typing import Literal

from domain import (
    AccessibilityApplication,
    AccessibilityPage,
    AccessibilityPageDiscovery,
)
from domain.accessibility_urls import normalize_page_url, page_url_pattern
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select
from workflows import (
    ACCESSIBILITY_TASK_QUEUE,
    AccessibilityDiscoveryWorkflow,
    accessibility_discovery_workflow_id,
)

from api.accessibility_access import require_accessibility_application
from api.approved_domains import require_approved_domain
from api.auth import CurrentOrgIdDep, CurrentUserDep, SessionDep
from api.temporal_client import get_temporal_client, has_pollers

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/accessibility", tags=["accessibility"])

UNAVAILABLE = "ACCESSIBILITY_UNAVAILABLE"
RUNNING = "DISCOVERY_RUNNING"


# --- Temporal (module-level so tests can replace them) -----------------------


async def accessibility_workers_available() -> bool:
    try:
        client = await get_temporal_client()
        return await has_pollers(client, ACCESSIBILITY_TASK_QUEUE)
    except Exception:
        logger.warning("could not reach Temporal to check the accessibility worker", exc_info=True)
        return False


async def start_discovery_workflow(run_external_id: uuid.UUID) -> None:
    client = await get_temporal_client()
    # The run id is the only argument: no URL or credential in Temporal history.
    await client.start_workflow(
        AccessibilityDiscoveryWorkflow.run,
        args=[str(run_external_id)],
        id=accessibility_discovery_workflow_id(str(run_external_id)),
        task_queue=ACCESSIBILITY_TASK_QUEUE,
    )


async def cancel_discovery_workflow(run_external_id: uuid.UUID) -> bool:
    """True when Temporal took the cancel (the worker then writes `cancelled`)."""
    if not await accessibility_workers_available():
        return False
    try:
        client = await get_temporal_client()
        await client.get_workflow_handle(
            accessibility_discovery_workflow_id(str(run_external_id))
        ).cancel()
        return True
    except Exception:
        logger.warning("discovery workflow cancel failed", exc_info=True)
        return False


# --- reads -------------------------------------------------------------------

_MESSAGES = {
    "max_pages": "Stopped at the page limit; {count} more links weren't checked.",
    "max_duration": "Stopped at the time limit; {count} more links weren't checked.",
    "needs_browser": "{count} pages need a browser to explore and weren't opened in one.",
    "sign_in_required": "{count} pages are behind sign-in and couldn't be reached.",
    "site_is_spa": "This app builds its pages with JavaScript, so most of it couldn't be found.",
    "pages_failed": "{count} pages couldn't be loaded.",
    "sitemap_unreadable": "The sitemap couldn't be read.",
    "not_visited_overflow": "More links were found than could be listed ({count} not listed).",
    "stopped_by_error": "Discovery stopped because of an error; the pages found so far are kept.",
    "browser_failed": "{count} pages couldn't be opened in the browser.",
    "browser_unavailable": "The browser couldn't start, so {count} pages weren't explored.",
    "browser_post_blocked": (
        "{count} pages tried to send data while loading. We blocked it to keep discovery "
        "read-only, so their links may be incomplete."
    ),
    "session_expired": (
        "The sign-in expired during the run; {count} pages behind sign-in weren't explored."
    ),
    "nav_actions_skipped": (
        "{count} menu items looked like actions (sign out, delete, save and similar), "
        "so they weren't clicked."
    ),
    "nav_unexplored": (
        "{count} menu items weren't opened because the click limit was reached or they "
        "couldn't be clicked; add those pages by hand if you need them."
    ),
    "sign_in_uncertain": (
        "We couldn't confirm the sign-in worked; {count} pages still led to the sign-in page."
    ),
}
_BUDGET_MESSAGES = {
    "pages": "{count} pages needed a browser but the browser page limit was reached.",
    "time": "{count} pages needed a browser but the browser time limit was reached.",
}
# Keyed by the fixed reason code the worker stores — never page or credential text.
_SIGN_IN_FAILED_MESSAGES = {
    "credentials_rejected": (
        "Couldn't sign in with the saved details. Check them in Settings, then find pages again."
    ),
    "login_form_not_found": "No sign-in form was found at the login URL. Check it in Settings.",
    "blocked": "Sign-in needs a site that isn't an approved domain.",
    "timeout": "Sign-in took too long.",
}


def limitation_message(item: dict) -> str:
    code = str(item.get("code"))
    count = item.get("count", 0)
    if code == "browser_budget":
        return _BUDGET_MESSAGES.get(str(item.get("cause")), _BUDGET_MESSAGES["time"]).format(
            count=count
        )
    if code == "sign_in_failed":
        return _SIGN_IN_FAILED_MESSAGES.get(
            str(item.get("reason")), _SIGN_IN_FAILED_MESSAGES["credentials_rejected"]
        )
    template = _MESSAGES.get(code, "Discovery was cut short.")
    return template.format(count=count)


class DiscoveryRead(BaseModel):
    id: uuid.UUID
    status: str
    stage: str
    pages_visited: int
    pages_failed: int
    pages_need_browser: int
    pages_need_sign_in: int
    not_visited: int
    pages_rendered: int
    # signed_in | signed_in_browser_only | uncertain | failed; None = no sign-in.
    sign_in_status: str | None
    limitations: list[str]
    limitation_codes: list[str]
    failure_reason: str | None
    created_at: datetime
    finished_at: datetime | None


def discovery_read(run: AccessibilityPageDiscovery) -> DiscoveryRead:
    return DiscoveryRead(
        id=run.external_id,
        status=run.status,
        stage=run.stage,
        pages_visited=run.pages_visited,
        pages_failed=run.pages_failed,
        pages_need_browser=run.pages_need_browser,
        pages_need_sign_in=run.pages_need_sign_in,
        not_visited=run.not_visited,
        pages_rendered=run.pages_rendered,
        sign_in_status=run.sign_in_status,
        limitations=[limitation_message(item) for item in run.limitations],
        limitation_codes=[str(item.get("code")) for item in run.limitations],
        failure_reason=run.failure_reason,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def latest_discovery(
    session: Session, application_id: uuid.UUID
) -> AccessibilityPageDiscovery | None:
    return session.exec(
        select(AccessibilityPageDiscovery)
        .where(AccessibilityPageDiscovery.application_id == application_id)
        .order_by(col(AccessibilityPageDiscovery.created_at).desc())
    ).first()


class PageRead(BaseModel):
    id: uuid.UUID
    url: str
    url_pattern: str
    title: str | None
    sources: list[str]
    discovery_method: str
    strategy_decision: str | None
    strategy_reason_code: str | None
    strategy_reason: str | None
    visit_status: str
    http_status: int | None
    fetch_error: str | None
    # rendered | failed | skipped_budget, or None when it never needed a browser.
    browser_status: str | None
    included: bool
    # False when the latest finished discovery didn't come across it.
    in_latest_discovery: bool
    last_seen_at: datetime | None


def _page_read(page: AccessibilityPage, latest_id: uuid.UUID | None) -> PageRead:
    return PageRead(
        id=page.external_id,
        url=page.url,
        url_pattern=page.url_pattern,
        title=page.title,
        sources=list(page.sources),
        discovery_method=page.discovery_method,
        strategy_decision=page.strategy_decision,
        strategy_reason_code=page.strategy_reason_code,
        strategy_reason=page.strategy_reason,
        visit_status=page.visit_status,
        http_status=page.http_status,
        fetch_error=page.fetch_error,
        browser_status=page.browser_status,
        included=page.included,
        in_latest_discovery=latest_id is None
        or page.discovery_method == "manual"
        or page.last_seen_run_id == latest_id,
        last_seen_at=page.last_seen_at,
    )


# --- starting ------------------------------------------------------------------


def _get_accessibility_application(
    session: Session,
    organization_id: uuid.UUID,
    external_id: uuid.UUID,
    min_role: str | None = None,
) -> AccessibilityApplication:
    application = session.exec(
        select(AccessibilityApplication).where(
            AccessibilityApplication.external_id == external_id,
            AccessibilityApplication.organization_id == organization_id,
            col(AccessibilityApplication.deleted_at).is_(None),
        )
    ).first()
    found, _ = require_accessibility_application(
        session, application, organization_id, "application not found", min_role
    )
    return found


async def start_page_discovery(
    session: Session, application: AccessibilityApplication, started_by: uuid.UUID | None
) -> AccessibilityPageDiscovery:
    """Saves a `running` run and starts its workflow. 409 if one is already
    running. If starting the workflow fails, the run is kept as
    `failed/worker_unavailable` so the page can say so and offer a retry."""
    run = AccessibilityPageDiscovery(
        organization_id=application.organization_id,
        application_id=application.id,
        started_by=started_by,
    )
    session.add(run)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail=RUNNING) from None
    session.refresh(run)
    try:
        await start_discovery_workflow(run.external_id)
    except Exception:
        logger.warning("could not start the page discovery workflow", exc_info=True)
        run.status, run.failure_reason, run.finished_at = (
            "failed",
            "worker_unavailable",
            datetime.now(UTC),
        )
        session.add(run)
        session.commit()
        session.refresh(run)
    return run


def _failed_unavailable(
    session: Session, application: AccessibilityApplication, user_id: uuid.UUID
) -> None:
    run = AccessibilityPageDiscovery(
        organization_id=application.organization_id,
        application_id=application.id,
        started_by=user_id,
        status="failed",
        failure_reason="worker_unavailable",
        finished_at=datetime.now(UTC),
    )
    session.add(run)
    session.commit()


@router.post(
    "/applications/{external_id}/discoveries", response_model=DiscoveryRead, status_code=202
)
async def find_pages(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> DiscoveryRead:
    application = _get_accessibility_application(session, organization_id, external_id)
    running = latest_discovery(session, application.id)
    if running is not None and running.status == "running":
        raise HTTPException(status_code=409, detail=RUNNING)
    if not await accessibility_workers_available():
        _failed_unavailable(session, application, user.id)
        raise HTTPException(status_code=503, detail=UNAVAILABLE)
    return discovery_read(await start_page_discovery(session, application, user.id))


@router.get("/applications/{external_id}/discoveries/latest", response_model=DiscoveryRead | None)
def get_latest_discovery(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> DiscoveryRead | None:
    application = _get_accessibility_application(session, organization_id, external_id)
    run = latest_discovery(session, application.id)
    return discovery_read(run) if run is not None else None


@router.post(
    "/applications/{external_id}/discoveries/{run_id}/cancel",
    response_model=DiscoveryRead,
    status_code=202,
)
async def stop_finding_pages(
    external_id: uuid.UUID,
    run_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> DiscoveryRead:
    application = _get_accessibility_application(session, organization_id, external_id)
    run = session.exec(
        select(AccessibilityPageDiscovery).where(
            AccessibilityPageDiscovery.external_id == run_id,
            AccessibilityPageDiscovery.application_id == application.id,
        )
    ).first()
    if run is None:
        raise HTTPException(status_code=404, detail="discovery not found")
    if run.status == "running" and not await cancel_discovery_workflow(run.external_id):
        # Nothing is running it (no worker, or the workflow is gone): stop it here.
        run.status, run.finished_at = "cancelled", datetime.now(UTC)
        session.add(run)
        session.commit()
        session.refresh(run)
    return discovery_read(run)


# --- pages ---------------------------------------------------------------------

PageView = Literal["included", "excluded", "not_visited", "all"]


@router.get("/applications/{external_id}/pages", response_model=list[PageRead])
def list_pages(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    view: PageView = "all",
) -> list[PageRead]:
    application = _get_accessibility_application(session, organization_id, external_id)
    stmt = select(AccessibilityPage).where(AccessibilityPage.application_id == application.id)
    if view == "included":
        stmt = stmt.where(col(AccessibilityPage.included).is_(True))
    elif view == "excluded":
        stmt = stmt.where(
            col(AccessibilityPage.included).is_(False),
            AccessibilityPage.visit_status != "not_visited",
        )
    elif view == "not_visited":
        stmt = stmt.where(AccessibilityPage.visit_status == "not_visited")
    pages = session.exec(
        stmt.order_by(col(AccessibilityPage.url_pattern), col(AccessibilityPage.url))
    ).all()
    latest = session.exec(
        select(AccessibilityPageDiscovery.id)
        .where(
            AccessibilityPageDiscovery.application_id == application.id,
            col(AccessibilityPageDiscovery.status).in_(["complete", "incomplete", "cancelled"]),
        )
        .order_by(col(AccessibilityPageDiscovery.created_at).desc())
    ).first()
    return [_page_read(page, latest) for page in pages]


class PageInclude(BaseModel):
    included: bool


@router.patch("/applications/{external_id}/pages/{page_id}", response_model=PageRead)
def set_page_included(
    external_id: uuid.UUID,
    page_id: uuid.UUID,
    payload: PageInclude,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> PageRead:
    application = _get_accessibility_application(session, organization_id, external_id)
    page = session.exec(
        select(AccessibilityPage).where(
            AccessibilityPage.external_id == page_id,
            AccessibilityPage.application_id == application.id,
        )
    ).first()
    if page is None:
        raise HTTPException(status_code=404, detail="page not found")
    page.included = payload.included
    session.add(page)
    session.commit()
    session.refresh(page)
    return _page_read(page, None)


class PageAdd(BaseModel):
    url: str


@router.post("/applications/{external_id}/pages", response_model=PageRead, status_code=201)
def add_page(
    external_id: uuid.UUID,
    payload: PageAdd,
    response: Response,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> PageRead:
    """A page discovery didn't find. Same origin as the application and on an
    approved domain; a page already listed is returned as it is."""
    application = _get_accessibility_application(session, organization_id, external_id)
    url = normalize_page_url(payload.url, application.url)
    app_url = normalize_page_url(application.url)
    if url is None or app_url is None or url.split("/", 3)[:3] != app_url.split("/", 3)[:3]:
        raise HTTPException(status_code=422, detail="Enter a page URL on this application.")
    require_approved_domain(session, organization_id, url)
    existing = session.exec(
        select(AccessibilityPage).where(
            AccessibilityPage.application_id == application.id, AccessibilityPage.url == url
        )
    ).first()
    if existing is not None:
        response.status_code = 200
        return _page_read(existing, None)
    page = AccessibilityPage(
        organization_id=application.organization_id,
        application_id=application.id,
        url=url,
        url_pattern=page_url_pattern(url),
        sources=["added"],
        discovery_method="manual",
        visit_status="not_visited",
        included=True,
    )
    session.add(page)
    try:
        session.commit()
    except IntegrityError:  # added twice at once
        session.rollback()
        existing = session.exec(
            select(AccessibilityPage).where(
                AccessibilityPage.application_id == application.id, AccessibilityPage.url == url
            )
        ).one()
        response.status_code = 200
        return _page_read(existing, None)
    session.refresh(page)
    return _page_read(page, None)
