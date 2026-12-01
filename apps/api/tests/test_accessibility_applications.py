"""Accessibility Testing's own applications — POST/GET /accessibility/applications.

Covers validation, roles, organisation isolation, soft delete, Vault handling
and the module separation rule: an accessibility application never shows up
in Functional Testing (applications list, home, overview stats, Activity,
schedules).

Requires PostgreSQL + Vault (dev-mode), same skip-cleanly convention as
`test_onboarding.py`. Temporal isn't needed — saving starts nothing.
"""

import uuid
from datetime import UTC, datetime

import hvac
import pytest
from api import accessibility as accessibility_api
from api.db import engine, init_db
from api.main import app
from api.scripts.seed_dev_data import seed
from domain import AccessibilityApplication, Application, Schedule
from explorer_core import ExplorerRun
from fastapi import HTTPException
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

PASSWORD = "a11y-s3cr3t-password"


@pytest.fixture(autouse=True)
def _accessibility_domains_approved(monkeypatch: pytest.MonkeyPatch) -> None:
    # conftest only stubs main's copy; this router imports its own.
    monkeypatch.setattr(
        accessibility_api, "require_approved_domain", lambda session, organization_id, url: None
    )
    # Page discovery starts on create: no Temporal in these tests.
    async def _available() -> bool:
        return True

    async def _started(run_external_id: object) -> None:
        return None

    monkeypatch.setattr(accessibility_api, "accessibility_workers_available", _available)
    monkeypatch.setattr("api.accessibility_discovery.start_discovery_workflow", _started)


def _signed_in_client(org_name: str, role: str = "super_admin") -> TestClient:
    init_db()
    email = f"user-{uuid.uuid4()}@example.com"
    seed(email=email, password="pw", org_name=org_name, name="Tester", role=role)
    client = TestClient(app)
    client.post("/auth/login", json={"email": email, "password": "pw"})
    return client


def _payload(**overrides: object) -> dict:
    body: dict = {
        "name": "Claims Portal",
        "url": "https://staging.example.com",
        "environment": "Staging",
        "auth_method": "standard_login",
        "username": "qa-account",
        "password": PASSWORD,
        "country": "US",
        "standards": ["wcag22", "s508"],
    }
    body.update(overrides)
    return {k: v for k, v in body.items() if v is not None}


def _org() -> str:
    return f"Org A11y {uuid.uuid4()}"


def _row(external_id: str) -> AccessibilityApplication:
    with Session(engine) as session:
        row = session.exec(
            select(AccessibilityApplication).where(
                AccessibilityApplication.external_id == uuid.UUID(external_id)
            )
        ).one()
        session.expunge(row)
        return row


def test_create_then_list_round_trips_country_and_standards() -> None:
    client = _signed_in_client(_org())

    response = client.post("/accessibility/applications", json=_payload(country="us"))

    assert response.status_code == 201
    body = response.json()
    assert body["country"] == "US"
    assert body["standards"] == ["wcag22", "s508"]
    assert body["url"] == "https://staging.example.com"
    assert "secret_ref" not in body
    assert PASSWORD not in response.text
    listed = client.get("/accessibility/applications")
    assert listed.status_code == 200
    assert [a["id"] for a in listed.json()] == [body["id"]]
    assert PASSWORD not in listed.text and "secret_ref" not in listed.text

    row = _row(body["id"])
    assert row.secret_ref is not None
    stored = VaultSecretsClient().resolve(SecretRef(path=row.secret_ref))
    assert PASSWORD.encode() in stored


def test_sign_in_off_creates_no_vault_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _signed_in_client(_org())

    def _no_store(*args: object, **kwargs: object) -> None:
        raise AssertionError("no Vault secret should be created without sign-in")

    monkeypatch.setattr(VaultSecretsClient, "store", _no_store)
    response = client.post(
        "/accessibility/applications",
        json=_payload(auth_method="none", username=None, password=None),
    )

    assert response.status_code == 201
    assert _row(response.json()["id"]).secret_ref is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"standards": ["wcag99"]},
        {"standards": []},
        {"standards": ["wcag22", "wcag22"]},
        {"country": "XX"},
        {"country": "USA"},
        {"unexpected": "field"},
        {"password": None},
        {"auth_method": "none", "username": None},
        {"auth_method": "sso_session_reuse"},
        {"name": "   "},
        {"url": "staging.example.com"},
    ],
)
def test_invalid_payload_is_rejected(overrides: dict) -> None:
    client = _signed_in_client(_org())

    response = client.post("/accessibility/applications", json=_payload(**overrides))

    assert response.status_code == 422
    assert client.get("/accessibility/applications").json() == []


def test_unapproved_domain_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _signed_in_client(_org())

    def _reject(session: object, organization_id: object, url: str) -> None:
        raise HTTPException(status_code=403, detail="DOMAIN_NOT_APPROVED")

    monkeypatch.setattr(accessibility_api, "require_approved_domain", _reject)
    response = client.post("/accessibility/applications", json=_payload())

    assert response.status_code == 403
    assert response.json()["detail"] == "DOMAIN_NOT_APPROVED"


def test_unreachable_url_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _signed_in_client(_org())

    async def _unreachable(client: object, url: str) -> None:
        raise HTTPException(status_code=422, detail="Base URL did not respond")

    monkeypatch.setattr("api.main._check_reachable", _unreachable)
    response = client.post("/accessibility/applications", json=_payload())

    assert response.status_code == 422
    assert client.get("/accessibility/applications").json() == []


@pytest.mark.parametrize("role", ["super_admin", "standard_user"])
def test_super_admins_and_standard_users_can_create(role: str) -> None:
    # Same as Functional Testing: anyone signed in can add an application.
    client = _signed_in_client(_org(), role=role)

    created = client.post("/accessibility/applications", json=_payload())

    assert created.status_code == 201
    assert created.json()["my_role"] == "app_admin"
    assert created.json()["added_by_me"] is True


def test_signed_out_is_rejected() -> None:
    client = TestClient(app)

    assert client.get("/accessibility/applications").status_code == 401


def test_other_organisation_never_sees_it() -> None:
    owner = _signed_in_client(_org())
    other = _signed_in_client(_org())

    created = owner.post("/accessibility/applications", json=_payload()).json()

    assert created["id"] not in [a["id"] for a in other.get("/accessibility/applications").json()]


def test_soft_deleted_application_is_not_listed() -> None:
    client = _signed_in_client(_org())
    created = client.post("/accessibility/applications", json=_payload()).json()

    with Session(engine) as session:
        row = session.exec(
            select(AccessibilityApplication).where(
                AccessibilityApplication.external_id == uuid.UUID(created["id"])
            )
        ).one()
        row.deleted_at = datetime.now(UTC)
        session.add(row)
        session.commit()

    assert client.get("/accessibility/applications").json() == []


def _stats(client: TestClient) -> dict:
    # `self_healed_since` is "now minus a week", so it moves between calls.
    stats = client.get("/overview-stats").json()
    stats.pop("self_healed_since", None)
    return stats


def test_never_appears_in_functional_testing() -> None:
    org = _org()
    client = _signed_in_client(org)
    home_before = client.get("/home").json()
    stats_before = _stats(client)
    activity_before = client.get("/activity").json()["items"]

    created = client.post("/accessibility/applications", json=_payload()).json()

    assert client.get("/applications").json() == []
    assert client.get("/home").json() == home_before
    assert _stats(client) == stats_before
    assert client.get("/activity").json()["items"] == activity_before
    row = _row(created["id"])
    with Session(engine) as session:
        assert (
            session.exec(
                select(Application).where(Application.organization_id == row.organization_id)
            ).all()
            == []
        )
        assert session.exec(select(Schedule).where(Schedule.application_id == row.id)).all() == []
        assert (
            session.exec(select(ExplorerRun).where(ExplorerRun.application_id == row.id)).all()
            == []
        )


def test_failed_insert_removes_the_vault_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    email = f"user-{uuid.uuid4()}@example.com"
    init_db()
    seed(email=email, password="pw", org_name=_org(), name="Tester")
    client.post("/auth/login", json={"email": email, "password": "pw"})

    stored: list[SecretRef] = []
    deleted: list[SecretRef] = []
    real_store = VaultSecretsClient.store

    def _tracking_store(
        self: VaultSecretsClient, organization_id: uuid.UUID, secret: bytes
    ) -> SecretRef:
        ref = real_store(self, organization_id, secret)
        stored.append(ref)
        return ref

    def _tracking_delete(self: VaultSecretsClient, ref: SecretRef) -> None:
        deleted.append(ref)

    def _row_with_missing_org(**kwargs: object) -> AccessibilityApplication:
        # A real insert failure: the organisation foreign key points nowhere.
        return AccessibilityApplication(**{**kwargs, "organization_id": uuid.uuid4()})

    monkeypatch.setattr(VaultSecretsClient, "store", _tracking_store)
    monkeypatch.setattr(VaultSecretsClient, "delete", _tracking_delete)
    monkeypatch.setattr(accessibility_api, "AccessibilityApplication", _row_with_missing_org)

    response = client.post("/accessibility/applications", json=_payload())

    assert response.status_code == 500
    assert len(stored) == 1
    assert deleted == stored
