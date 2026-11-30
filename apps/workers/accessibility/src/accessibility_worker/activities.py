"""Temporal activities for page discovery.

`discover_pages` loads the run, its application and the organisation's
approved domains, runs the `Coordinator`, and writes the final status. The
only input is the run's external id; URLs, credentials and cookies never
pass through Temporal. A sign-in app's credential is read from Vault inside
the activity, kept in memory for the run, and dropped when it ends.

Database writes go through `DbStore` (sync SQLModel in a thread). A
re-discovery upserts by `(application_id, url)` and never changes
`included` — that's the user's choice.
"""

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime

from domain import (
    AccessibilityApplication,
    AccessibilityPage,
    AccessibilityPageDiscovery,
    ApprovedDomain,
)
from secrets_client import SecretRef, VaultSecretsClient
from sqlmodel import Session, select
from temporalio import activity
from workflows import (
    ACCESSIBILITY_DISCOVER_PAGES_ACTIVITY_NAME,
    ACCESSIBILITY_MARK_DISCOVERY_FAILED_ACTIVITY_NAME,
    AccessibilityDiscoverPagesInput,
    AccessibilityDiscoverPagesOutput,
    AccessibilityMarkDiscoveryFailedInput,
)

from accessibility_worker.browser import GuardedBrowser, PlaywrightRenderer
from accessibility_worker.coordinator import (
    BrowserResult,
    Coordinator,
    Counters,
    PageRecord,
    login_matcher,
)
from accessibility_worker.db import engine
from accessibility_worker.fallback import BrowserFallback, sanitize_error
from accessibility_worker.http_fetcher import HttpFetcher
from accessibility_worker.net_guard import NetGuard
from accessibility_worker.settings import DiscoverySettings
from accessibility_worker.signin import SignInSession

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 5


def _now() -> datetime:
    return datetime.now(UTC)


class DbStore:
    def __init__(
        self, run_id: uuid.UUID, application_id: uuid.UUID, organization_id: uuid.UUID
    ) -> None:
        self.run_id = run_id
        self.application_id = application_id
        self.organization_id = organization_id

    async def save_page(self, record: PageRecord) -> None:
        await asyncio.to_thread(self._save_page, record)

    def _save_page(self, record: PageRecord) -> None:
        with Session(engine) as session:
            page = session.exec(
                select(AccessibilityPage).where(
                    AccessibilityPage.application_id == self.application_id,
                    AccessibilityPage.url == record.url,
                )
            ).first()
            if page is None:
                page = AccessibilityPage(
                    organization_id=self.organization_id,
                    application_id=self.application_id,
                    url=record.url,
                    url_pattern=record.url_pattern,
                    first_found_run_id=self.run_id,
                    # Not-visited and failed pages start excluded; the user can include them.
                    included=record.visit_status == "visited",
                )
            page.sources = list(dict.fromkeys([*page.sources, *record.sources]))
            page.last_seen_run_id = self.run_id
            page.last_seen_at = _now()
            # A page read in an earlier run keeps that result when this run only
            # queued it (a limit stopped the run before it was read again).
            if record.visit_status != "not_visited" or page.visit_status == "not_visited":
                page.visit_status = record.visit_status
                page.url_pattern = record.url_pattern
                page.title = record.title
                page.http_status = record.http_status
                page.fetch_error = record.fetch_error
                page.discovery_method = "http"
                decision = record.decision
                page.strategy_decision = decision.kind if decision else None
                page.strategy_reason_code = decision.reason_code if decision else None
                page.strategy_reason = decision.reason if decision else None
            session.add(page)
            session.commit()

    async def add_source(self, url: str, source: str) -> None:
        await asyncio.to_thread(self._add_source, url, source)

    def _add_source(self, url: str, source: str) -> None:
        with Session(engine) as session:
            page = session.exec(
                select(AccessibilityPage).where(
                    AccessibilityPage.application_id == self.application_id,
                    AccessibilityPage.url == url,
                )
            ).first()
            if page is not None and source not in page.sources:
                page.sources = [*page.sources, source]
                session.add(page)
                session.commit()

    async def save_browser_result(self, url: str, result: BrowserResult) -> None:
        await asyncio.to_thread(self._save_browser_result, url, result)

    def _save_browser_result(self, url: str, result: BrowserResult) -> None:
        with Session(engine) as session:
            page = session.exec(
                select(AccessibilityPage).where(
                    AccessibilityPage.application_id == self.application_id,
                    AccessibilityPage.url == url,
                )
            ).first()
            if page is None:
                return
            # Never downgrade: a page rendered in an earlier run stays
            # rendered when this run only skipped it or couldn't open it.
            if result.status != "rendered" and page.browser_status == "rendered":
                return
            page.browser_status = result.status
            page.browser_error = sanitize_error(result.error)
            if result.status == "rendered":
                page.discovery_method = "browser"
                if result.title:
                    page.title = result.title
            session.add(page)
            session.commit()

    async def save_progress(self, stage: str, counters: Counters) -> None:
        await asyncio.to_thread(self._save_progress, stage, counters)

    def _save_progress(self, stage: str, counters: Counters) -> None:
        with Session(engine) as session:
            run = session.get(AccessibilityPageDiscovery, self.run_id)
            if run is None or run.status != "running":
                return
            run.stage = stage
            _copy_counters(run, counters)
            session.add(run)
            session.commit()


def _copy_counters(run: AccessibilityPageDiscovery, counters: Counters) -> None:
    run.pages_visited = counters.pages_visited
    run.pages_failed = counters.pages_failed
    run.pages_need_browser = counters.pages_need_browser
    run.pages_need_sign_in = counters.pages_need_sign_in
    run.not_visited = counters.not_visited
    run.pages_rendered = counters.pages_rendered


def _finish(
    run_id: uuid.UUID,
    status: str,
    counters: Counters | None = None,
    limitations: list[dict] | None = None,
    failure_reason: str | None = None,
    *,
    sign_in_status: str | None = None,
) -> None:
    with Session(engine) as session:
        run = session.get(AccessibilityPageDiscovery, run_id)
        if run is None or run.status != "running":
            return
        run.status = status
        run.stage = "finishing"
        run.sign_in_status = sign_in_status
        if counters is not None:
            _copy_counters(run, counters)
        run.limitations = limitations or []
        run.failure_reason = failure_reason
        if status == "failed" and run.pages_visited > 0:
            # Pages were saved before the crash: report what was found, honestly
            # marked incomplete, rather than a failure that hides them.
            run.status = "incomplete"
            run.limitations = [*run.limitations, {"code": "stopped_by_error"}]
        run.finished_at = _now()
        session.add(run)
        session.commit()


def _load(run_external_id: str):
    with Session(engine) as session:
        run = session.exec(
            select(AccessibilityPageDiscovery).where(
                AccessibilityPageDiscovery.external_id == uuid.UUID(run_external_id)
            )
        ).one()
        application = session.get(AccessibilityApplication, run.application_id)
        domains = list(
            session.exec(
                select(ApprovedDomain.host).where(
                    ApprovedDomain.organization_id == run.organization_id
                )
            ).all()
        )
        session.expunge_all()
        return run, application, domains


async def _heartbeat_forever() -> None:
    while True:
        activity.heartbeat()
        await asyncio.sleep(HEARTBEAT_SECONDS)


@activity.defn(name=ACCESSIBILITY_DISCOVER_PAGES_ACTIVITY_NAME)
async def discover_pages(
    payload: AccessibilityDiscoverPagesInput,
) -> AccessibilityDiscoverPagesOutput:
    run, application, domains = await asyncio.to_thread(_load, payload.run_id)
    if run.status != "running" or application is None:
        return AccessibilityDiscoverPagesOutput(status=run.status, pages_visited=0, not_visited=0)
    settings = DiscoverySettings.from_env()
    guard = NetGuard(domains, application.url, settings.allowed_private_cidrs)
    fetcher = HttpFetcher(settings, guard)
    store = DbStore(run.id, application.id, application.organization_id)
    # The browser starts only if a page needs it or the app signs in
    # (BrowserFallback is lazy), so a plain public site never launches Chromium.
    app_urls = [application.url, *([application.login_url] if application.login_url else [])]
    is_login_url = login_matcher(application.login_url, application.url)
    browser = GuardedBrowser(guard, app_urls)
    renderer = PlaywrightRenderer(
        browser,
        settings,
        is_login_url=is_login_url,
        check_password_field=application.auth_method == "standard_login",
        signed_in=lambda: session is not None and session.active,
    )
    session: SignInSession | None = None
    if application.auth_method == "standard_login" and application.secret_ref:
        # Resolved here, held in memory for this run only: never in the
        # workflow's input or history, never logged, never stored.
        credential = await asyncio.to_thread(
            VaultSecretsClient().resolve, SecretRef(path=application.secret_ref)
        )
        session = SignInSession(
            browser=browser,
            renderer=renderer,
            fetcher=fetcher,
            guard=guard,
            settings=settings,
            start_url=application.url,
            login_url=application.login_url,
            credential=credential,
            is_login_url=is_login_url,
            heartbeat=activity.heartbeat,
        )
        del credential
    coordinator = Coordinator(
        start_url=application.url,
        login_url=application.login_url,
        auth_method=application.auth_method,
        settings=settings,
        guard=guard,
        fetcher=fetcher,
        store=store,
        fallback=BrowserFallback(renderer, settings),
        heartbeat=activity.heartbeat,
        session=session,
        login_page=is_login_url,
    )

    def sign_in_status() -> str | None:
        return session.status if session is not None else None

    beat = asyncio.create_task(_heartbeat_forever())
    try:
        outcome = await coordinator.run()
    except asyncio.CancelledError:
        # The user pressed Stop (or the workflow was cancelled): keep what was
        # found and say so. Shielded so the write survives the cancellation.
        await asyncio.shield(
            asyncio.to_thread(
                _finish,
                run.id,
                "cancelled",
                coordinator.counters,
                sign_in_status=sign_in_status(),
            )
        )
        raise
    except Exception:
        logger.exception("page discovery failed")
        await asyncio.to_thread(
            _finish,
            run.id,
            "failed",
            coordinator.counters,
            None,
            "error",
            sign_in_status=sign_in_status(),
        )
        return AccessibilityDiscoverPagesOutput(
            status="failed", pages_visited=coordinator.counters.pages_visited, not_visited=0
        )
    finally:
        beat.cancel()
        if session is not None:
            session.forget_credential()
        with contextlib.suppress(Exception):
            await fetcher.close()
        # Closes the browser (and with it every context and cookie) on every
        # path, shielded inside BrowserFallback.close.
        with contextlib.suppress(Exception):
            await coordinator.fallback.close()
    await asyncio.to_thread(
        _finish,
        run.id,
        outcome.status,
        outcome.counters,
        outcome.limitations,
        outcome.failure_reason,
        sign_in_status=sign_in_status(),
    )
    return AccessibilityDiscoverPagesOutput(
        status=outcome.status,
        pages_visited=outcome.counters.pages_visited,
        not_visited=outcome.counters.not_visited,
    )


@activity.defn(name=ACCESSIBILITY_MARK_DISCOVERY_FAILED_ACTIVITY_NAME)
async def mark_discovery_failed(payload: AccessibilityMarkDiscoveryFailedInput) -> None:
    run, _, _ = await asyncio.to_thread(_load, payload.run_id)
    await asyncio.to_thread(_finish, run.id, "failed", None, None, payload.failure_reason)
