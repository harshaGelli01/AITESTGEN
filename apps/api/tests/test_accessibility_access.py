"""Team workspaces and per-application access for Accessibility applications.

The same rules `test_access_roles.py` checks for Functional Testing, on the
Accessibility module's own tables: who sees an application and as what role,
the active workspace (`X-Team-Id`), Manage access, and Team Management's
existing steps (deleting a team, removing someone from a team or from Vantage)
covering accessibility applications. Also that neither module's grants reach
the other's applications.

Requires PostgreSQL + Vault (dev-mode), skip-cleanly like the other API tests.
"""

import uuid

import hvac
import pytest
from api import accessibility as accessibility_api
from api.access import join_default_team
from api.auth import hash_password
from api.db import engine, init_db
from api.main import app
from api.scripts.seed_dev_data import seed
from domain import (
    AccessibilityApplication,
    AccessibilityApplicationMember,
    Application,
    ApplicationMember,
    PlatformUser,
    Team,
    TeamMember,
)
from fastapi.testclient import TestClient
from hvac.exceptions import VaultError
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


@pytest.fixture(autouse=True)
def _accessibility_domains_approved(monkeypatch: pytest.MonkeyPatch) -> None:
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


PEOPLE = (
    ("teamadmin", True),
    ("adder", True),
    ("outsider", True),
    ("viewer", True),
    ("contributor", True),
    ("loner", False),
)


class World:
    """One organisation with a Default team and people in every position, and
    two accessibility applications added by `adder`: `shared` (in the team,
    with a viewer and a contributor) and `personal` (no team)."""

    def __init__(self) -> None:
        init_db()
        suffix = uuid.uuid4().hex[:8]
        self.emails: dict[str, str] = {}
        boss_email = f"a11y-boss-{suffix}@example.com"
        seed(email=boss_email, password="pw", org_name=f"Org A11y Access {suffix}", name="Boss")
        self.emails["boss"] = boss_email
        with Session(engine) as session:
            boss = session.exec(select(PlatformUser).where(PlatformUser.email == boss_email)).one()
            self.org_id = boss.organization_id
            team = session.exec(
                select(Team).where(Team.organization_id == self.org_id, Team.is_default)
            ).one()  # type: ignore[arg-type]
            self.team_id, self.team_ext = team.id, team.external_id
            for key, in_team in PEOPLE:
                email = f"a11y-{key}-{suffix}@example.com"
                user = PlatformUser(
                    organization_id=self.org_id,
                    email=email,
                    name=key.title(),
                    hashed_password=hash_password("pw"),
                    role="standard_user",
                )
                session.add(user)
                session.flush()
                if in_team:
                    join_default_team(session, user)
                self.emails[key] = email
            session.commit()
            self.ids = {
                k: session.exec(select(PlatformUser.id).where(PlatformUser.email == e)).one()
                for k, e in self.emails.items()
            }
            member = session.exec(
                select(TeamMember).where(
                    TeamMember.team_id == self.team_id, TeamMember.user_id == self.ids["teamadmin"]
                )
            ).one()
            member.role = "team_admin"
            session.add(member)
            self.shared = self.add(session, "Shared", self.team_id)
            self.personal = self.add(session, "Personal", None)
            shared_id = session.exec(
                select(AccessibilityApplication.id).where(
                    AccessibilityApplication.external_id == self.shared
                )
            ).one()
            for key in ("viewer", "contributor"):
                session.add(
                    AccessibilityApplicationMember(
                        application_id=shared_id, user_id=self.ids[key], role=key
                    )
                )
            session.commit()
        self.clients = {key: self._login(email) for key, email in self.emails.items()}

    def add(
        self, session: Session, name: str, team_id: uuid.UUID | None, adder: str = "adder"
    ) -> uuid.UUID:
        application = AccessibilityApplication(
            organization_id=self.org_id,
            team_id=team_id,
            created_by_id=self.ids[adder],
            created_by_name=adder.title(),
            name=f"{name} {uuid.uuid4().hex[:6]}",
            url="https://example.com/",
            environment="Staging",
            auth_method="none",
            country="US",
            standards=["wcag22"],
        )
        session.add(application)
        session.flush()
        session.add(
            AccessibilityApplicationMember(
                application_id=application.id,
                user_id=self.ids[adder],
                role="app_admin",
                granted_by_id=self.ids[adder],
            )
        )
        return application.external_id

    @staticmethod
    def _login(email: str) -> TestClient:
        client = TestClient(app)
        assert (
            client.post("/auth/login", json={"email": email, "password": "pw"}).status_code == 200
        )
        return client


@pytest.fixture(scope="module")
def world() -> World:
    return World()


def _listed(client: TestClient, workspace: str | None = None) -> dict[str, dict]:
    headers = {"X-Team-Id": workspace} if workspace else {}
    response = client.get("/accessibility/applications", headers=headers)
    assert response.status_code == 200, response.text
    return {a["id"]: a for a in response.json()}


def _payload(**overrides: object) -> dict:
    return {
        "name": f"New {uuid.uuid4().hex[:6]}",
        "url": "https://staging.example.com",
        "environment": "Staging",
        "auth_method": "none",
        "country": "US",
        "standards": ["wcag22"],
        **overrides,
    }


def _row(external_id: str | uuid.UUID) -> AccessibilityApplication:
    with Session(engine) as session:
        row = session.exec(
            select(AccessibilityApplication).where(
                AccessibilityApplication.external_id == uuid.UUID(str(external_id))
            )
        ).one()
        session.expunge(row)
        return row


# --- visibility --------------------------------------------------------------


def test_a_team_application_is_visible_with_the_same_roles_as_functional_testing(
    world: World,
) -> None:
    expected = {
        "adder": "app_admin",
        "teamadmin": "app_admin",
        "boss": "app_admin",
        "viewer": "viewer",
        "contributor": "contributor",
    }
    for who, role in expected.items():
        listed = _listed(world.clients[who])
        assert str(world.shared) in listed, who
        assert listed[str(world.shared)]["my_role"] == role, who
    for who in ("outsider", "loner"):
        assert str(world.shared) not in _listed(world.clients[who]), who


def test_a_personal_application_is_private_even_from_a_super_admin(world: World) -> None:
    assert str(world.personal) in _listed(world.clients["adder"])
    for who in ("boss", "teamadmin", "outsider", "viewer"):
        assert str(world.personal) not in _listed(world.clients[who]), who


def test_the_list_carries_who_added_it_and_how_it_is_shared(world: World) -> None:
    mine = _listed(world.clients["adder"])[str(world.shared)]
    assert (
        mine["added_by_name"],
        mine["added_by_me"],
        mine["shared_with_me"],
        mine["shared_with_count"],
    ) == (
        "Adder",
        True,
        False,
        2,
    )
    theirs = _listed(world.clients["viewer"])[str(world.shared)]
    assert (theirs["added_by_me"], theirs["shared_with_me"]) == (False, True)


def test_the_active_workspace_scopes_the_list(world: World) -> None:
    adder = world.clients["adder"]
    in_team = _listed(adder, str(world.team_ext))
    personal = _listed(adder, "personal")
    assert str(world.shared) in in_team and str(world.personal) not in in_team
    assert str(world.personal) in personal and str(world.shared) not in personal


def test_a_team_the_caller_is_not_in_is_refused(world: World) -> None:
    response = world.clients["loner"].get(
        "/accessibility/applications", headers={"X-Team-Id": str(world.team_ext)}
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "you are not in this team"


# --- creating ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "lands_in"),
    [("personal", "personal"), ("team", "team"), (None, "team")],
)
def test_a_new_application_lands_in_the_active_workspace(
    world: World, header: str | None, lands_in: str
) -> None:
    headers = (
        {}
        if header is None
        else {"X-Team-Id": "personal" if header == "personal" else str(world.team_ext)}
    )
    response = world.clients["outsider"].post(
        "/accessibility/applications", json=_payload(), headers=headers
    )

    assert response.status_code == 201, response.text
    row = _row(response.json()["id"])
    assert row.team_id == (None if lands_in == "personal" else world.team_id)
    assert (row.created_by_id, row.created_by_name) == (world.ids["outsider"], "Outsider")
    with Session(engine) as session:
        grants = session.exec(
            select(AccessibilityApplicationMember).where(
                AccessibilityApplicationMember.application_id == row.id
            )
        ).all()
    assert [(g.user_id, g.role) for g in grants] == [(world.ids["outsider"], "app_admin")]


# --- Manage access -----------------------------------------------------------


def _access(world: World, who: str = "adder", app_id: uuid.UUID | None = None) -> str:
    return f"/accessibility/applications/{app_id or world.shared}/access"


def test_manage_access_lists_locked_rows_then_grants(world: World) -> None:
    response = world.clients["adder"].get(_access(world))
    assert response.status_code == 200
    rows = [(r["name"], r["role"], r["locked"], r.get("reason")) for r in response.json()]
    assert rows == [
        ("Adder", "app_admin", True, "Added by"),
        ("Teamadmin", "app_admin", True, "Team Admin"),
        ("Contributor", "contributor", False, None),
        ("Viewer", "viewer", False, None),
    ]


def test_only_application_admins_manage_access(world: World) -> None:
    assert world.clients["contributor"].get(_access(world)).status_code == 403
    assert world.clients["viewer"].get(_access(world)).status_code == 403
    assert world.clients["outsider"].get(_access(world)).status_code == 404
    for who in ("teamadmin", "boss"):
        assert world.clients[who].get(_access(world)).status_code == 200, who


def test_share_change_and_remove_round_trip(world: World) -> None:
    adder, outsider_email = world.clients["adder"], world.emails["outsider"]

    candidates = adder.get(_access(world) + "/candidates", params={"q": "Outsider"}).json()
    assert [c["email"] for c in candidates] == [outsider_email]

    shared = adder.post(_access(world), json={"email": outsider_email, "role": "viewer"})
    assert shared.status_code == 201
    assert _listed(world.clients["outsider"])[str(world.shared)]["my_role"] == "viewer"
    assert (
        adder.post(_access(world), json={"email": outsider_email, "role": "viewer"}).status_code
        == 409
    )

    changed = adder.patch(f"{_access(world)}/{outsider_email}", json={"role": "contributor"})
    assert changed.json()["role"] == "contributor"
    assert _listed(world.clients["outsider"])[str(world.shared)]["my_role"] == "contributor"

    assert adder.delete(f"{_access(world)}/{outsider_email}").status_code == 204
    assert str(world.shared) not in _listed(world.clients["outsider"])


def test_a_team_application_is_shared_only_within_its_team(world: World) -> None:
    response = world.clients["adder"].post(
        _access(world), json={"email": world.emails["loner"], "role": "viewer"}
    )
    assert response.status_code == 404


def test_locked_rows_cannot_be_changed(world: World) -> None:
    adder = world.clients["adder"]
    for who in ("adder", "teamadmin"):
        assert adder.patch(
            f"{_access(world)}/{world.emails[who]}", json={"role": "viewer"}
        ).status_code in (404, 409)
    assert (
        adder.post(
            _access(world), json={"email": world.emails["teamadmin"], "role": "viewer"}
        ).status_code
        == 409
    )


# --- the two modules stay apart ----------------------------------------------


def test_grants_never_cross_between_modules(world: World) -> None:
    with Session(engine) as session:
        functional = Application(
            organization_id=world.org_id,
            team_id=world.team_id,
            created_by_id=world.ids["adder"],
            name=f"Functional {uuid.uuid4().hex[:6]}",
            url="https://example.com/",
            environment="staging",
            auth_method="standard_login",
            secret_ref="unused",
            discovery_required=False,
        )
        session.add(functional)
        session.flush()
        # The outsider is given the Functional Testing application only.
        session.add(
            ApplicationMember(
                application_id=functional.id, user_id=world.ids["outsider"], role="app_admin"
            )
        )
        session.commit()
        functional_ext = functional.external_id

    assert str(world.shared) not in _listed(world.clients["outsider"])
    # Each module's routes don't find the other's applications.
    assert world.clients["adder"].get(f"/applications/{world.shared}/access").status_code == 404
    assert (
        world.clients["adder"]
        .get(f"/accessibility/applications/{functional_ext}/access")
        .status_code
        == 404
    )


# --- Team Management covers accessibility applications -----------------------


def test_a_team_with_accessibility_applications_cannot_be_deleted(world: World) -> None:
    boss = world.clients["boss"]
    team = boss.post(
        "/teams",
        json={
            "name": f"A11y {uuid.uuid4().hex[:6]}",
            "team_admin_emails": [world.emails["teamadmin"]],
        },
    )
    assert team.status_code == 201, team.text
    team_ext = team.json()["id"]
    created = boss.post(
        "/accessibility/applications", json=_payload(), headers={"X-Team-Id": team_ext}
    )
    assert created.status_code == 201

    blocked = boss.delete(f"/teams/{team_ext}")
    assert blocked.status_code == 409
    assert "1 application" in blocked.json()["detail"]


def test_leaving_a_team_drops_its_accessibility_grants(world: World) -> None:
    boss = world.clients["boss"]
    with Session(engine) as session:
        extra = world.add(session, "Leave", world.team_id)
        session.commit()
    adder = world.clients["adder"]
    path = f"/accessibility/applications/{extra}/access"
    assert (
        adder.post(path, json={"email": world.emails["contributor"], "role": "viewer"}).status_code
        == 201
    )

    assert (
        boss.delete(f"/teams/{world.team_ext}/members/{world.emails['contributor']}").status_code
        == 204
    )

    with Session(engine) as session:
        left = session.exec(
            select(AccessibilityApplicationMember).where(
                AccessibilityApplicationMember.user_id == world.ids["contributor"]
            )
        ).all()
    assert left == []


def test_removing_someone_from_vantage_retires_their_personal_applications(world: World) -> None:
    with Session(engine) as session:
        user = PlatformUser(
            organization_id=world.org_id,
            email=f"a11y-leaver-{uuid.uuid4().hex[:6]}@example.com",
            name="Leaver",
            hashed_password=hash_password("pw"),
            role="standard_user",
        )
        session.add(user)
        session.flush()
        join_default_team(session, user)
        world.ids["leaver"] = user.id
        email = user.email
        session.commit()
        personal = world.add(session, "Leaver personal", None, adder="leaver")
        in_team = world.add(session, "Leaver team", world.team_id, adder="leaver")
        session.commit()

    response = world.clients["boss"].delete(f"/team/{email}")

    assert response.status_code == 204, response.text
    assert _row(personal).deleted_at is not None
    kept = _row(in_team)
    assert (kept.deleted_at, kept.created_by_id, kept.created_by_name) == (None, None, "Leaver")
