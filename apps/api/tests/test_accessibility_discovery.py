"""Accessibility page discovery API: auto-start on create, Find pages, Stop,
latest run, and the page list (plan §10/§13).

Temporal is replaced by fakes (the worker's own tests cover the crawl).
Requires PostgreSQL + Vault (dev-mode), skip-cleanly like the other API tests.
"""

import json
import uuid

import hvac
import pytest
from api import accessibility as accessibility_api
from api import accessibility_discovery as discovery_api
from api.auth import hash_password
from api.db import engine, init_db
from api.main import app
from api.scripts.seed_dev_data import seed
from domain import (
    AccessibilityApplication,
    AccessibilityApplicationMember,
    AccessibilityPage,
    AccessibilityPageDiscovery,
    ApprovedDomain,
    PlatformUser,
)
from fastapi.testclient import TestClient
from hvac.exceptions import VaultError
from secrets_client import SecretRef, VaultSecretsClient
from secrets_client.vault_client import VAULT_ADDR, VAULT_TOKEN
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select


def _db_available() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError, OSError:
        return False


def _vault_available() -> bool:
    try:
        return hvac.Client(url=VAULT_ADDR, token=VAULT_TOKEN).sys.is_initialized()
    except VaultError, OSError:
        return False


pytestmark = pytest.mark.skipif(
    not (_db_available() and _vault_available()),
    reason="requires PostgreSQL + Vault reachable — start docker compose",
)


class FakeTemporal:
    def __init__(self) -> None:
        self.available = True
        self.fail_start = False
        self.started: list[uuid.UUID] = []
        self.cancelled: list[uuid.UUID] = []
        self.cancel_ok = True

    async def workers(self) -> bool:
        return self.available

    async def start(self, run_external_id: uuid.UUID) -> None:
        if self.fail_start:
            raise RuntimeError("temporal down")
        self.started.append(run_external_id)

    async def cancel(self, run_external_id: uuid.UUID) -> bool:
        self.cancelled.append(run_external_id)
        return self.cancel_ok


@pytest.fixture
def temporal(monkeypatch: pytest.MonkeyPatch) -> FakeTemporal:
    fake = FakeTemporal()
    monkeypatch.setattr(accessibility_api, "accessibility_workers_available", fake.workers)
    monkeypatch.setattr(discovery_api, "accessibility_workers_available", fake.workers)
    monkeypatch.setattr(discovery_api, "start_discovery_workflow", fake.start)
    monkeypatch.setattr(discovery_api, "cancel_discovery_workflow", fake.cancel)
    monkeypatch.setattr(accessibility_api, "require_approved_domain", lambda s, o, u: None)
    return fake


def _client(role: str = "super_admin") -> tuple[TestClient, str]:
    init_db()
    email = f"a11y-disc-{uuid.uuid4()}@example.com"
    seed(
        email=email,
        password="pw",
        org_name=f"Org A11y Disc {uuid.uuid4()}",
        name="Tester",
        role=role,
    )
    client = TestClient(app)
    client.post("/auth/login", json={"email": email, "password": "pw"})
    with Session(engine) as session:
        user = session.exec(select(PlatformUser).where(PlatformUser.email == email)).one()
        session.add(ApprovedDomain(organization_id=user.organization_id, host="example.com"))
        session.commit()
    return client, email


def _payload(**overrides: object) -> dict:
    return {
        "name": f"Portal {uuid.uuid4().hex[:6]}",
        "url": "https://staging.example.com",
        "environment": "Staging",
        "auth_method": "none",
        "country": "US",
        "standards": ["wcag22"],
        **overrides,
    }


def _runs(app_external_id: str) -> list[AccessibilityPageDiscovery]:
    with Session(engine) as session:
        application = session.exec(
            select(AccessibilityApplication).where(
                AccessibilityApplication.external_id == uuid.UUID(app_external_id)
            )
        ).one()
        return list(
            session.exec(
                select(AccessibilityPageDiscovery).where(
                    AccessibilityPageDiscovery.application_id == application.id
                )
            ).all()
        )


def _app_row(app_external_id: str) -> AccessibilityApplication:
    with Session(engine) as session:
        row = session.exec(
            select(AccessibilityApplication).where(
                AccessibilityApplication.external_id == uuid.UUID(app_external_id)
            )
        ).one()
        session.expunge(row)
        return row


# --- auto-start on create ----------------------------------------------------


def test_adding_an_application_starts_page_discovery(temporal: FakeTemporal) -> None:
    client, _ = _client()
    response = client.post("/accessibility/applications", json=_payload())

    assert response.status_code == 201
    body = response.json()
    assert body["latest_discovery"]["status"] == "running"
    runs = _runs(body["id"])
    # The workflow gets the run's id and nothing else.
    assert temporal.started == [runs[0].external_id]


def test_no_worker_adds_nothing(temporal: FakeTemporal, monkeypatch: pytest.MonkeyPatch) -> None:
    temporal.available = False
    stored: list[SecretRef] = []
    monkeypatch.setattr(VaultSecretsClient, "store", lambda self, org, secret: stored.append(1))  # type: ignore[func-returns-value]
    client, _ = _client()

    response = client.post(
        "/accessibility/applications",
        json=_payload(auth_method="standard_login", username="u", password="p"),
    )

    assert (response.status_code, response.json()["detail"]) == (503, "ACCESSIBILITY_UNAVAILABLE")
    assert client.get("/accessibility/applications").json() == []
    assert stored == []


def test_discovery_switched_off_starts_nothing(temporal: FakeTemporal) -> None:
    client, _ = _client()
    temporal.available = False  # not even checked
    body = client.post(
        "/accessibility/applications", json=_payload(discovery_required=False)
    ).json()

    assert body["latest_discovery"] is None and body["discovery_required"] is False
    assert temporal.started == []


def test_a_workflow_that_fails_to_start_keeps_the_application(temporal: FakeTemporal) -> None:
    temporal.fail_start = True
    client, _ = _client()
    body = client.post("/accessibility/applications", json=_payload()).json()

    assert body["latest_discovery"]["status"] == "failed"
    assert body["latest_discovery"]["failure_reason"] == "worker_unavailable"
    assert _app_row(body["id"]).deleted_at is None


# --- Find pages / Stop / latest --------------------------------------------------


def _added(client: TestClient, **overrides: object) -> str:
    return client.post(
        "/accessibility/applications", json=_payload(discovery_required=False, **overrides)
    ).json()["id"]


def test_find_pages_starts_one_run_at_a_time(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)

    first = client.post(f"/accessibility/applications/{app_id}/discoveries")
    second = client.post(f"/accessibility/applications/{app_id}/discoveries")

    assert first.status_code == 202 and first.json()["status"] == "running"
    assert (second.status_code, second.json()["detail"]) == (409, "DISCOVERY_RUNNING")
    assert len(temporal.started) == 1


def test_find_pages_without_a_worker_records_why(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)
    temporal.available = False

    response = client.post(f"/accessibility/applications/{app_id}/discoveries")

    assert (response.status_code, response.json()["detail"]) == (503, "ACCESSIBILITY_UNAVAILABLE")
    latest = client.get(f"/accessibility/applications/{app_id}/discoveries/latest").json()
    assert (latest["status"], latest["failure_reason"]) == ("failed", "worker_unavailable")


def test_latest_turns_limitations_into_messages(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)
    with Session(engine) as session:
        application = _app_row(app_id)
        session.add(
            AccessibilityPageDiscovery(
                organization_id=application.organization_id,
                application_id=application.id,
                status="incomplete",
                pages_visited=100,
                limitations=[
                    {"code": "max_pages", "count": 37},
                    {"code": "needs_browser", "count": 12},
                ],
            )
        )
        session.commit()

    latest = client.get(f"/accessibility/applications/{app_id}/discoveries/latest").json()

    assert latest["status"] == "incomplete"
    assert latest["limitation_codes"] == ["max_pages", "needs_browser"]
    assert latest["limitations"][0] == "Stopped at the page limit; 37 more links weren't checked."
    assert "12 pages need a browser" in latest["limitations"][1]
    assert "isn't available yet" not in latest["limitations"][1]


def test_browser_and_sign_in_limitations_read_plainly(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)
    with Session(engine) as session:
        application = _app_row(app_id)
        session.add(
            AccessibilityPageDiscovery(
                organization_id=application.organization_id,
                application_id=application.id,
                status="incomplete",
                pages_rendered=8,
                sign_in_status="failed",
                limitations=[
                    {"code": "browser_budget", "count": 5, "cause": "pages"},
                    {"code": "browser_budget", "count": 2, "cause": "time"},
                    {"code": "browser_post_blocked", "count": 3},
                    {"code": "sign_in_failed", "reason": "login_form_not_found"},
                    # An unknown reason never echoes stored text back.
                    {"code": "sign_in_failed", "reason": "<script>x</script>"},
                ],
            )
        )
        session.commit()

    latest = client.get(f"/accessibility/applications/{app_id}/discoveries/latest").json()

    assert (latest["pages_rendered"], latest["sign_in_status"]) == (8, "failed")
    messages = latest["limitations"]
    assert "browser page limit" in messages[0] and messages[0].startswith("5 pages")
    assert "browser time limit" in messages[1]
    assert "blocked it to keep discovery read-only" in messages[2]
    assert messages[3] == "No sign-in form was found at the login URL. Check it in Settings."
    assert "Couldn't sign in with the saved details" in messages[4]
    assert "<script>" not in " ".join(messages)


def test_stop_cancels_the_workflow_or_the_run_itself(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)
    run = client.post(f"/accessibility/applications/{app_id}/discoveries").json()

    stopped = client.post(f"/accessibility/applications/{app_id}/discoveries/{run['id']}/cancel")
    assert stopped.status_code == 202
    assert temporal.cancelled == [uuid.UUID(run["id"])]
    assert stopped.json()["status"] == "running"  # the worker writes `cancelled`

    temporal.cancel_ok = False  # no worker to take it: stopped here
    stopped = client.post(f"/accessibility/applications/{app_id}/discoveries/{run['id']}/cancel")
    assert stopped.json()["status"] == "cancelled"


# --- access ------------------------------------------------------------------------


def test_a_viewer_reads_but_cannot_start_or_change(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)
    viewer_email = f"a11y-viewer-{uuid.uuid4().hex[:6]}@example.com"
    application = _app_row(app_id)
    with Session(engine) as session:
        viewer = PlatformUser(
            organization_id=application.organization_id,
            email=viewer_email,
            name="Viewer",
            hashed_password=hash_password("pw"),
            role="standard_user",
        )
        session.add(viewer)
        session.flush()
        session.add(
            AccessibilityApplicationMember(
                application_id=application.id, user_id=viewer.id, role="viewer"
            )
        )
        session.commit()
    viewer_client = TestClient(app)
    viewer_client.post("/auth/login", json={"email": viewer_email, "password": "pw"})

    assert viewer_client.get(f"/accessibility/applications/{app_id}").status_code == 200
    assert viewer_client.get(f"/accessibility/applications/{app_id}/pages").status_code == 200
    assert (
        viewer_client.post(f"/accessibility/applications/{app_id}/discoveries").status_code == 403
    )
    assert (
        viewer_client.post(
            f"/accessibility/applications/{app_id}/pages", json={"url": "/x"}
        ).status_code
        == 403
    )


def test_another_organisation_gets_404(temporal: FakeTemporal) -> None:
    owner, _ = _client()
    other, _ = _client()
    app_id = _added(owner)
    for path in ("", "/pages", "/discoveries/latest"):
        assert other.get(f"/accessibility/applications/{app_id}{path}").status_code == 404, path
    assert other.post(f"/accessibility/applications/{app_id}/discoveries").status_code == 404


# --- pages ---------------------------------------------------------------------------


def _seed_pages(app_id: str) -> None:
    application = _app_row(app_id)
    with Session(engine) as session:
        for path, status, included in (
            ("/", "visited", True),
            ("/about", "visited", False),
            ("/later", "not_visited", False),
        ):
            session.add(
                AccessibilityPage(
                    organization_id=application.organization_id,
                    application_id=application.id,
                    url=f"https://staging.example.com{path}",
                    url_pattern=path,
                    sources=["link"],
                    visit_status=status,
                    included=included,
                )
            )
        session.commit()


def test_pages_views_and_the_include_toggle(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)
    _seed_pages(app_id)
    base = f"/accessibility/applications/{app_id}/pages"

    def urls(view: str) -> list[str]:
        return [
            p["url"].removeprefix("https://staging.example.com")
            for p in client.get(f"{base}?view={view}").json()
        ]

    assert urls("included") == ["/"]
    assert urls("excluded") == ["/about"]
    assert urls("not_visited") == ["/later"]
    assert len(urls("all")) == 3

    later = next(p for p in client.get(f"{base}?view=not_visited").json())
    toggled = client.patch(f"{base}/{later['id']}", json={"included": True})
    assert toggled.status_code == 200 and toggled.json()["included"] is True
    assert "/later" in urls("included")


def test_adding_a_page_by_hand(temporal: FakeTemporal, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _client()
    app_id = _added(client)
    base = f"/accessibility/applications/{app_id}/pages"

    added = client.post(base, json={"url": "/pricing#plans"})
    assert added.status_code == 201
    assert (added.json()["url"], added.json()["sources"], added.json()["included"]) == (
        "https://staging.example.com/pricing",
        ["added"],
        True,
    )
    again = client.post(base, json={"url": "https://staging.example.com/pricing"})
    assert (again.status_code, again.json()["id"]) == (200, added.json()["id"])

    assert client.post(base, json={"url": "https://other.example.com/x"}).status_code == 422
    assert client.post(base, json={"url": "mailto:a@b.c"}).status_code == 422


# --- sign-in settings ------------------------------------------------------------


SIGN_IN = {
    "auth_method": "standard_login",
    "login_url": "https://staging.example.com/login",
    "username": "tester@example.com",
    "password": "first-secret",
}


def _saved(app_id: str) -> dict:
    row = _app_row(app_id)
    assert row.secret_ref is not None
    return json.loads(VaultSecretsClient().resolve(SecretRef(path=row.secret_ref)))


def _member_client(app_id: str, role: str) -> TestClient:
    email = f"a11y-{role}-{uuid.uuid4().hex[:6]}@example.com"
    application = _app_row(app_id)
    with Session(engine) as session:
        person = PlatformUser(
            organization_id=application.organization_id,
            email=email,
            name=role.title(),
            hashed_password=hash_password("pw"),
            role="standard_user",
        )
        session.add(person)
        session.flush()
        session.add(
            AccessibilityApplicationMember(
                application_id=application.id, user_id=person.id, role=role
            )
        )
        session.commit()
    member = TestClient(app)
    member.post("/auth/login", json={"email": email, "password": "pw"})
    return member


def test_sign_in_details_never_include_the_password(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client, **SIGN_IN)

    body = client.get(f"/accessibility/applications/{app_id}/sign-in").json()

    assert body == {
        "requires_sign_in": True,
        "login_url": "https://staging.example.com/login",
        "username": "tester@example.com",
        "password_saved": True,
    }
    assert "first-secret" not in json.dumps(body)


def test_only_the_fields_sent_change_and_a_blank_password_keeps_the_saved_one(
    temporal: FakeTemporal,
) -> None:
    client, _ = _client()
    app_id = _added(client, **SIGN_IN)
    path_before = _app_row(app_id).secret_ref

    renamed = client.patch(
        f"/accessibility/applications/{app_id}/sign-in",
        json={"username": "other@example.com", "password": "  "},
    )
    assert renamed.status_code == 200
    assert _saved(app_id) == {"username": "other@example.com", "password": "first-secret"}

    client.patch(
        f"/accessibility/applications/{app_id}/sign-in", json={"password": "second-secret"}
    )
    assert _saved(app_id) == {"username": "other@example.com", "password": "second-secret"}
    row = _app_row(app_id)
    assert row.secret_ref == path_before  # updated in place, nothing orphaned
    assert row.login_url == "https://staging.example.com/login"  # not sent: unchanged
    assert "second-secret" not in renamed.text


def test_turning_sign_in_on_and_off_manages_the_secret(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client)  # no sign-in, so no secret
    assert _app_row(app_id).secret_ref is None
    url = f"/accessibility/applications/{app_id}/sign-in"

    missing = client.patch(url, json={"requires_sign_in": True, "username": "u@example.com"})
    assert missing.status_code == 422 and _app_row(app_id).secret_ref is None

    on = client.patch(
        url, json={"requires_sign_in": True, "username": "u@example.com", "password": "pw-1"}
    )
    assert on.json()["requires_sign_in"] is True
    secret_ref = _app_row(app_id).secret_ref
    assert _saved(app_id) == {"username": "u@example.com", "password": "pw-1"}

    off = client.patch(url, json={"requires_sign_in": False})
    assert off.json() == {
        "requires_sign_in": False,
        "login_url": None,
        "username": None,
        "password_saved": False,
    }
    row = _app_row(app_id)
    assert (row.auth_method, row.secret_ref, row.login_url) == ("none", None, None)
    with pytest.raises(hvac.exceptions.InvalidPath):
        VaultSecretsClient().resolve(SecretRef(path=secret_ref))  # type: ignore[arg-type]


def test_sign_in_cannot_change_while_discovery_runs(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client, **SIGN_IN)
    client.post(f"/accessibility/applications/{app_id}/discoveries")

    response = client.patch(
        f"/accessibility/applications/{app_id}/sign-in", json={"password": "new"}
    )

    assert (response.status_code, response.json()["detail"]) == (409, "DISCOVERY_RUNNING")
    assert _saved(app_id)["password"] == "first-secret"


def test_saving_sign_in_details_starts_no_discovery(temporal: FakeTemporal) -> None:
    client, _ = _client()
    app_id = _added(client, **SIGN_IN)
    started = list(temporal.started)

    client.patch(f"/accessibility/applications/{app_id}/sign-in", json={"password": "new-one"})

    assert temporal.started == started
    assert _runs(app_id) == []


def test_only_app_admins_change_sign_in(temporal: FakeTemporal) -> None:
    owner, _ = _client()
    app_id = _added(owner, **SIGN_IN)
    for role in ("viewer", "contributor"):
        member = _member_client(app_id, role)
        assert member.get(f"/accessibility/applications/{app_id}/sign-in").status_code == 200
        response = member.patch(
            f"/accessibility/applications/{app_id}/sign-in", json={"password": "x"}
        )
        assert response.status_code == 403, role
    other, _ = _client()
    assert other.get(f"/accessibility/applications/{app_id}/sign-in").status_code == 404
    assert (
        other.patch(
            f"/accessibility/applications/{app_id}/sign-in", json={"password": "x"}
        ).status_code
        == 404
    )
    assert _saved(app_id)["password"] == "first-secret"


def test_a_login_url_outside_the_approved_domains_is_refused(
    temporal: FakeTemporal, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.approved_domains import require_approved_domain

    client, _ = _client()
    app_id = _added(client, **SIGN_IN)
    monkeypatch.setattr(accessibility_api, "require_approved_domain", require_approved_domain)

    response = client.patch(
        f"/accessibility/applications/{app_id}/sign-in",
        json={"login_url": "https://login.elsewhere.test/login"},
    )

    assert (response.status_code, response.json()["detail"]) == (403, "DOMAIN_NOT_APPROVED")
    assert _app_row(app_id).login_url == "https://staging.example.com/login"
