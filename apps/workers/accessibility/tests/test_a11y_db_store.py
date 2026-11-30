"""DbStore against PostgreSQL: a re-discovery keeps the user's include /
exclude choices, adds sources, and never downgrades a page read earlier to
`not_visited`. Skips cleanly without a database."""

import uuid

import pytest
from accessibility_worker.activities import DbStore, _finish
from accessibility_worker.coordinator import BrowserResult, Counters, PageRecord
from accessibility_worker.db import engine
from accessibility_worker.strategy import Decision
from domain import (
    AccessibilityApplication,
    AccessibilityPage,
    AccessibilityPageDiscovery,
    Organization,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, SQLModel, select


def _db_available() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError, OSError:
        return False


pytestmark = pytest.mark.skipif(
    not _db_available(), reason="requires PostgreSQL — start docker compose"
)

OK = Decision("HTTP_SUFFICIENT", "server_rendered", "Read over HTTP.")


def _application() -> tuple[uuid.UUID, uuid.UUID]:
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        org = Organization(name=f"Org Store {uuid.uuid4()}")
        session.add(org)
        session.flush()
        application = AccessibilityApplication(
            organization_id=org.id,
            name="Store",
            url="https://app.example.com/",
            environment="Staging",
            auth_method="none",
            country="US",
            standards=["wcag22"],
        )
        session.add(application)
        session.commit()
        return org.id, application.id


def _run(org_id: uuid.UUID, app_id: uuid.UUID, status: str = "running") -> uuid.UUID:
    with Session(engine) as session:
        run = AccessibilityPageDiscovery(
            organization_id=org_id, application_id=app_id, status=status
        )
        session.add(run)
        session.commit()
        return run.id


def _page(app_id: uuid.UUID, url: str) -> AccessibilityPage:
    with Session(engine) as session:
        page = session.exec(
            select(AccessibilityPage).where(
                AccessibilityPage.application_id == app_id, AccessibilityPage.url == url
            )
        ).one()
        session.expunge(page)
        return page


async def test_rediscovery_keeps_choices_and_earlier_results() -> None:
    org_id, app_id = _application()
    first = DbStore(_run(org_id, app_id, "complete"), app_id, org_id)
    home, later = "https://app.example.com/", "https://app.example.com/later"
    await first.save_page(PageRecord(home, "/", ["start"], "visited", "Home", OK, 200))
    await first.save_page(PageRecord(later, "/later", ["link"], "not_visited"))
    assert (_page(app_id, home).included, _page(app_id, later).included) == (True, False)

    with Session(engine) as session:  # the user excludes the home page
        page = session.get(AccessibilityPage, _page(app_id, home).id)
        assert page is not None
        page.included = False
        session.add(page)
        session.commit()

    second_run = _run(org_id, app_id)
    second = DbStore(second_run, app_id, org_id)
    await second.save_page(PageRecord(home, "/", ["sitemap"], "not_visited"))
    await second.save_page(PageRecord(later, "/later", ["link"], "visited", "Later", OK, 200))

    home_page, later_page = _page(app_id, home), _page(app_id, later)
    assert home_page.included is False  # the user's choice survives
    assert (home_page.visit_status, home_page.title) == ("visited", "Home")  # not downgraded
    assert home_page.sources == ["start", "sitemap"] and home_page.last_seen_run_id == second_run
    assert (later_page.visit_status, later_page.included) == ("visited", False)


async def test_progress_and_finish_write_the_run() -> None:
    org_id, app_id = _application()
    run_id = _run(org_id, app_id)
    store = DbStore(run_id, app_id, org_id)
    await store.save_progress("crawling", Counters(pages_visited=3))
    _finish(
        run_id,
        "incomplete",
        Counters(pages_visited=5, not_visited=2),
        [{"code": "max_pages", "count": 2}],
    )

    with Session(engine) as session:
        run = session.get(AccessibilityPageDiscovery, run_id)
        assert run is not None
        assert (run.status, run.pages_visited, run.not_visited, run.limitations) == (
            "incomplete",
            5,
            2,
            [{"code": "max_pages", "count": 2}],
        )
        assert run.finished_at is not None

    _finish(run_id, "cancelled")  # a finished run is never rewritten
    with Session(engine) as session:
        assert session.get(AccessibilityPageDiscovery, run_id).status == "incomplete"  # type: ignore[union-attr]


async def test_browser_results_merge_into_the_page_and_never_downgrade() -> None:
    org_id, app_id = _application()
    shell = Decision("BROWSER_REQUIRED", "spa_shell", "Needs a browser.")
    url = "https://app.example.com/app"
    first = DbStore(_run(org_id, app_id, "complete"), app_id, org_id)
    await first.save_page(PageRecord(url, "/app", ["link"], "visited", None, shell, 200))
    await first.save_browser_result(url, BrowserResult("rendered", None, "Dashboard"))

    page = _page(app_id, url)
    assert (page.browser_status, page.browser_error) == ("rendered", None)
    assert (page.discovery_method, page.title) == ("browser", "Dashboard")
    assert page.strategy_reason_code == "spa_shell"  # the HTTP decision is kept

    # A later run that only skipped it (budget) keeps the earlier render.
    second = DbStore(_run(org_id, app_id), app_id, org_id)
    await second.save_browser_result(url, BrowserResult("skipped_budget"))
    assert _page(app_id, url).browser_status == "rendered"

    # A code outside the allow-list is never stored as given.
    other = "https://app.example.com/other"
    await second.save_page(PageRecord(other, "/other", ["link"], "visited", None, shell, 200))
    await second.save_browser_result(
        other, BrowserResult("failed", "net::ERR at https://app.example.com/?token=x")
    )
    assert _page(app_id, other).browser_error == "network_error"
