"""Accessibility Testing module — its own applications, kept completely
separate from Functional Testing's `Application` (see
`domain.accessibility_application`).

Saving an accessibility application only stores it: no Explorer/discovery
run, no schedules and no scan is started, and nothing is written to the
Activity feed (which stays Functional Testing's).

Access is Functional Testing's team model (`api.accessibility_access`): a new
application lands in the active workspace (`X-Team-Id`) with its adder as the
locked app admin, the list shows only what the caller may see, and app admins
share it from Manage access — the same payloads, responses and rules as
`api.application_access`, under `/accessibility/applications/{id}/access`.

ponytail: create, list, sharing and sign-in settings only — no rename or
delete yet, and no Activity entry (sharing and sign-in changes included). Add
PATCH/DELETE (soft delete via `deleted_at`, plus Vault cleanup) when the
Applications list gets more row actions, and Activity entries once the
Activity feed can tell the two modules apart.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Annotated, Literal

import httpx
from domain import (
    APP_ADMIN_ROLE,
    AccessibilityApplication,
    AccessibilityApplicationMember,
    PlatformUser,
    TeamMember,
)
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from secrets_client import SecretRef, VaultSecretsClient
from sqlalchemy import or_
from sqlmodel import Session, col, select

from api.access import ActiveWorkspaceDep, default_team_id
from api.accessibility_access import (
    accessibility_access_summary,
    accessibility_application_role,
    accessibility_visibility_clause,
    accessibility_workspace_clause,
    add_accessibility_application_admin,
    require_accessibility_application,
)
from api.accessibility_discovery import (
    RUNNING,
    UNAVAILABLE,
    DiscoveryRead,
    _get_accessibility_application,
    accessibility_workers_available,
    discovery_read,
    latest_discovery,
    start_page_discovery,
)

# Functional Testing's sharing contract and rules, reused unchanged: these
# helpers only read `organization_id`, `team_id` and `created_by_id`, which an
# accessibility application has too.
from api.application_access import (
    CANDIDATE_LIMIT,
    AccessEntryRead,
    AccessGrantPayload,
    AccessRolePayload,
    CandidateRead,
    _full_access_ids,
    _target,
    _team_admin_ids,
)
from api.approved_domains import require_approved_domain
from api.auth import CurrentOrgIdDep, CurrentUserDep, SessionDep

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/accessibility", tags=["accessibility"])

# The web app's own lists (apps/web/src/components/accessibility/standards.ts) —
# stable ids, never labels. Keep the two in step.
STANDARD_IDS = frozenset(
    {
        "wcag22",
        "wcag21",
        "wcag20",
        "s508",
        "ada",
        "en301549",
        "aoda",
        "psbar",
        "rgaa",
        "bitv",
        "jis",
        "is5568",
    }
)
COUNTRY_CODES = frozenset(
    (
        "AR AU AT BE BR BG CA CL CN CO HR CY CZ DK EG EE FI FR DE GR HK HU IN ID IE IL IT JP KE LV "
        "LT LU MY MT MX NL NZ NG NO PH PL PT QA RO SA SG SK SI ZA KR ES SE CH TW TH TR AE GB US VN"
    ).split()
)


def _main():
    # `_normalize_application_url` / `_check_reachable` live in main.py, which
    # imports this router — imported at call time to avoid the cycle (same as
    # environments.py).
    from api import main

    return main


class AccessibilityApplicationCreate(BaseModel):
    # A misspelt field is a 422, never silently dropped.
    model_config = ConfigDict(extra="forbid")

    name: str
    url: str
    login_url: str | None = None
    environment: str
    auth_method: Literal["standard_login", "none"] = "standard_login"
    username: str | None = None
    password: str | None = None
    country: str
    standards: list[str]
    # "Find pages automatically": start page discovery as soon as it's saved.
    discovery_required: bool = True

    @field_validator("name", "environment", mode="before")
    @classmethod
    def _required_text(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("must not be empty")
        return value

    @field_validator("username", "password", mode="before")
    @classmethod
    def _strip_credential_whitespace(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value

    @field_validator("url", mode="before")
    @classmethod
    def _normalize_url(cls, value: str) -> str:
        return _main()._normalize_application_url(value) if isinstance(value, str) else value

    @field_validator("login_url", mode="before")
    @classmethod
    def _blank_login_url(cls, value: str | None) -> str | None:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("country")
    @classmethod
    def _known_country(cls, value: str) -> str:
        code = value.strip().upper()
        if code not in COUNTRY_CODES:
            raise ValueError("unknown country code")
        return code

    @field_validator("standards")
    @classmethod
    def _known_standards(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("select at least one accessibility standard")
        if len(set(value)) != len(value):
            raise ValueError("a standard is listed more than once")
        unknown = [s for s in value if s not in STANDARD_IDS]
        if unknown:
            raise ValueError(f"unknown standard: {', '.join(unknown)}")
        return value

    @model_validator(mode="after")
    def _credentials_match_auth_method(self) -> AccessibilityApplicationCreate:
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        if self.auth_method == "standard_login" and not (self.username and self.password):
            raise ValueError("username and password are required for standard_login")
        if self.auth_method == "none" and (self.username or self.password or self.login_url):
            raise ValueError("no credentials or login URL are taken when sign-in is off")
        return self


class AccessibilityApplicationRead(BaseModel):
    """Never carries `secret_ref` or the credentials."""

    id: uuid.UUID
    name: str
    url: str
    login_url: str | None
    environment: str
    auth_method: str
    country: str
    standards: list[str]
    created_at: datetime
    # Same access fields as Functional Testing's `ApplicationRead`.
    my_role: str | None = None
    added_by_name: str | None = None
    added_by_me: bool = False
    shared_with_me: bool = False
    shared_with_count: int = 0
    discovery_required: bool = False
    # The most recent page discovery, if any ("Finding pages" on the list).
    latest_discovery: DiscoveryRead | None = None


def _to_read(
    session: Session, user: PlatformUser, row: AccessibilityApplication
) -> AccessibilityApplicationRead:
    added_by_me, shared_with_me, shared_with_count = accessibility_access_summary(
        session, user, row
    )
    run = latest_discovery(session, row.id)
    return AccessibilityApplicationRead(
        id=row.external_id,
        name=row.name,
        url=row.url,
        login_url=row.login_url,
        environment=row.environment,
        auth_method=row.auth_method,
        country=row.country,
        standards=list(row.standards),
        created_at=row.created_at,
        my_role=accessibility_application_role(session, user, row),
        added_by_name=row.created_by_name,
        added_by_me=added_by_me,
        shared_with_me=shared_with_me,
        shared_with_count=shared_with_count,
        discovery_required=row.discovery_required,
        latest_discovery=discovery_read(run) if run is not None else None,
    )


@router.get("/applications", response_model=list[AccessibilityApplicationRead])
def list_accessibility_applications(
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> list[AccessibilityApplicationRead]:
    rows = session.exec(
        select(AccessibilityApplication)
        .where(
            AccessibilityApplication.organization_id == organization_id,
            col(AccessibilityApplication.deleted_at).is_(None),
            accessibility_visibility_clause(user),
            accessibility_workspace_clause(workspace),
        )
        .order_by(col(AccessibilityApplication.created_at).desc())
    ).all()
    return [_to_read(session, user, row) for row in rows]


@router.post("/applications", response_model=AccessibilityApplicationRead, status_code=201)
async def create_accessibility_application(
    payload: AccessibilityApplicationCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> AccessibilityApplicationRead:
    require_approved_domain(session, organization_id, payload.url)
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        await _main()._check_reachable(client, payload.url)

    # Before any write, like Functional Testing's DISCOVERY_UNAVAILABLE: if page
    # discovery can't start, nothing is saved (no row, no Vault secret) and the
    # form keeps what was typed.
    if payload.discovery_required and not await accessibility_workers_available():
        logger.warning("accessibility application not added: accessibility worker unavailable")
        raise HTTPException(status_code=503, detail=UNAVAILABLE)

    # No sign-in: nothing to keep secret, so no Vault secret at all.
    secret_ref: SecretRef | None = None
    if payload.auth_method == "standard_login":
        credential = json.dumps(
            {"username": payload.username, "password": payload.password}
        ).encode()
        secret_ref = VaultSecretsClient().store(organization_id, credential)

    row = AccessibilityApplication(
        organization_id=organization_id,
        # Same rule as Functional Testing's create_application: the active
        # workspace decides; without one (an older client) the Default team, or
        # personal for someone outside it.
        team_id=(
            default_team_id(session, user)
            if workspace is None
            else (None if workspace.team is None else workspace.team.id)
        ),
        name=payload.name,
        url=payload.url,
        login_url=payload.login_url,
        environment=payload.environment,
        auth_method=payload.auth_method,
        secret_ref=secret_ref.path if secret_ref else None,
        country=payload.country,
        standards=payload.standards,
        discovery_required=payload.discovery_required,
    )
    try:
        session.add(row)
        session.flush()
        add_accessibility_application_admin(session, row, user)
        session.commit()
    except Exception:
        session.rollback()
        # Don't leave a secret behind for a row that was never saved.
        if secret_ref is not None:
            try:
                VaultSecretsClient().delete(secret_ref)
            except Exception:
                logger.warning(
                    "accessibility application insert failed; its Vault secret could not be removed"
                )
        raise
    session.refresh(row)
    if row.discovery_required:
        # Kept even if the workflow can't start: the run is saved as
        # failed/worker_unavailable and the application page offers a retry.
        await start_page_discovery(session, row, user.id)
    return _to_read(session, user, row)


@router.get("/applications/{external_id}", response_model=AccessibilityApplicationRead)
def get_accessibility_application(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> AccessibilityApplicationRead:
    return _to_read(
        session, user, _get_accessibility_application(session, organization_id, external_id)
    )


# --- Sign-in settings ------------------------------------------------------------
# The same credential-editing behaviour as Functional Testing's settings, on
# the Accessibility module's own rows and Vault secrets only: only the fields
# sent change, a blank password keeps the saved one, app admins only, never a
# change while discovery runs, and the saved password is never returned.
# Saving never starts discovery — the user runs Find pages when ready.


class AccessibilitySignInRead(BaseModel):
    requires_sign_in: bool
    login_url: str | None
    username: str | None
    # Whether a password is saved; the password itself is never returned.
    password_saved: bool


class AccessibilitySignInUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requires_sign_in: bool | None = None
    login_url: str | None = None
    username: str | None = None
    # Blank or missing keeps the saved password.
    password: str | None = None

    @field_validator("username", "password", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("login_url", mode="before")
    @classmethod
    def _blank_login_url(cls, value: str | None) -> str | None:
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("login_url")
    @classmethod
    def _http_login_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError("login_url must start with http:// or https://")
        return value


def _saved_credential(application: AccessibilityApplication) -> dict[str, str]:
    if not application.secret_ref:
        return {}
    raw = VaultSecretsClient().resolve(SecretRef(path=application.secret_ref))
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _sign_in_read(application: AccessibilityApplication) -> AccessibilitySignInRead:
    saved = _saved_credential(application) if application.auth_method == "standard_login" else {}
    return AccessibilitySignInRead(
        requires_sign_in=application.auth_method == "standard_login",
        login_url=application.login_url,
        username=saved.get("username"),
        password_saved=bool(saved.get("password")),
    )


@router.get(
    "/applications/{external_id}/sign-in", response_model=AccessibilitySignInRead
)
def get_accessibility_sign_in(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> AccessibilitySignInRead:
    return _sign_in_read(_get_accessibility_application(session, organization_id, external_id))


@router.patch(
    "/applications/{external_id}/sign-in", response_model=AccessibilitySignInRead
)
def update_accessibility_sign_in(
    external_id: uuid.UUID,
    payload: AccessibilitySignInUpdate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> AccessibilitySignInRead:
    application = _managed_accessibility_application(session, organization_id, external_id)
    running = latest_discovery(session, application.id)
    if running is not None and running.status == "running":
        # Like Functional Testing's ENVIRONMENT_RUNNING: a run in progress
        # keeps the details it started with.
        raise HTTPException(status_code=409, detail=RUNNING)

    sent = payload.model_fields_set
    requires = (
        payload.requires_sign_in
        if "requires_sign_in" in sent and payload.requires_sign_in is not None
        else application.auth_method == "standard_login"
    )

    if not requires:
        old_ref = application.secret_ref
        application.auth_method = "none"
        application.login_url = None
        application.secret_ref = None
        session.add(application)
        session.commit()
        if old_ref:
            try:
                VaultSecretsClient().delete(SecretRef(path=old_ref))
            except Exception:
                logger.warning("sign-in turned off; the old Vault secret could not be removed")
        session.refresh(application)
        return _sign_in_read(application)

    login_url = payload.login_url if "login_url" in sent else application.login_url
    if login_url:
        require_approved_domain(session, organization_id, login_url)
    saved = _saved_credential(application) if application.auth_method == "standard_login" else {}
    username = payload.username or saved.get("username")
    password = payload.password or saved.get("password")
    if not username or not password:
        raise HTTPException(
            status_code=422, detail="username and password are required for sign-in"
        )
    credential = json.dumps({"username": username, "password": password}).encode()

    new_ref: SecretRef | None = None
    if application.secret_ref:
        VaultSecretsClient().update(SecretRef(path=application.secret_ref), credential)
    else:
        new_ref = VaultSecretsClient().store(organization_id, credential)
        application.secret_ref = new_ref.path
    application.auth_method = "standard_login"
    application.login_url = login_url
    try:
        session.add(application)
        session.commit()
    except Exception:
        session.rollback()
        if new_ref is not None:
            try:
                VaultSecretsClient().delete(new_ref)
            except Exception:
                logger.warning("sign-in update failed; its new Vault secret could not be removed")
        raise
    session.refresh(application)
    return _sign_in_read(application)


# --- Manage access -----------------------------------------------------------
# `api.application_access`'s routes for the Accessibility module's own grants:
# same payloads, responses, status codes and messages.


def _managed_accessibility_application(
    session: Session, organization_id: uuid.UUID, external_id: uuid.UUID
) -> AccessibilityApplication:
    application = session.exec(
        select(AccessibilityApplication).where(
            AccessibilityApplication.external_id == external_id,
            AccessibilityApplication.organization_id == organization_id,
            col(AccessibilityApplication.deleted_at).is_(None),
        )
    ).first()
    found, _ = require_accessibility_application(
        session, application, organization_id, "application not found", APP_ADMIN_ROLE
    )
    return found


def _grant(
    session: Session, application: AccessibilityApplication, user_id: uuid.UUID
) -> AccessibilityApplicationMember | None:
    return session.exec(
        select(AccessibilityApplicationMember).where(
            AccessibilityApplicationMember.application_id == application.id,
            AccessibilityApplicationMember.user_id == user_id,
        )
    ).first()


@router.get("/applications/{external_id}/access", response_model=list[AccessEntryRead])
def list_accessibility_access(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> list[AccessEntryRead]:
    application = _managed_accessibility_application(session, organization_id, external_id)
    team_admins = _team_admin_ids(session, application)  # type: ignore[arg-type]
    rows = session.exec(
        select(AccessibilityApplicationMember, PlatformUser)
        .join(PlatformUser, col(PlatformUser.id) == col(AccessibilityApplicationMember.user_id))
        .where(AccessibilityApplicationMember.application_id == application.id)
    ).all()
    locked: list[AccessEntryRead] = []
    shared: list[AccessEntryRead] = []
    seen: set[uuid.UUID] = set()
    for grant, person in rows:
        seen.add(person.id)
        if person.id == application.created_by_id:
            locked.append(
                AccessEntryRead(
                    name=person.name,
                    email=person.email,
                    role=APP_ADMIN_ROLE,
                    locked=True,
                    reason="Added by",
                )
            )
        elif person.id in team_admins:
            locked.append(
                AccessEntryRead(
                    name=person.name,
                    email=person.email,
                    role=APP_ADMIN_ROLE,
                    locked=True,
                    reason="Team Admin",
                )
            )
        else:
            shared.append(
                AccessEntryRead(name=person.name, email=person.email, role=grant.role, locked=False)
            )
    # Team admins hold admin without a grant row.
    for person in session.exec(
        select(PlatformUser).where(col(PlatformUser.id).in_(team_admins - seen))
    ).all():
        locked.append(
            AccessEntryRead(
                name=person.name,
                email=person.email,
                role=APP_ADMIN_ROLE,
                locked=True,
                reason="Team Admin",
            )
        )
    locked.sort(key=lambda e: (e.reason != "Added by", e.name.lower()))
    shared.sort(key=lambda e: e.name.lower())
    return locked + shared


@router.get("/applications/{external_id}/access/candidates", response_model=list[CandidateRead])
def list_accessibility_access_candidates(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    q: Annotated[str, Query(min_length=1, max_length=100)],
) -> list[CandidateRead]:
    """Type-ahead for the share box: people who could be given access and don't
    have it yet. Name and email only."""
    application = _managed_accessibility_application(session, organization_id, external_id)
    granted = session.exec(
        select(AccessibilityApplicationMember.user_id).where(
            AccessibilityApplicationMember.application_id == application.id
        )
    ).all()
    have = _full_access_ids(session, application) | set(granted)  # type: ignore[arg-type]
    pattern = f"%{q.strip()}%"
    stmt = select(PlatformUser).where(
        PlatformUser.organization_id == application.organization_id,
        or_(col(PlatformUser.name).ilike(pattern), col(PlatformUser.email).ilike(pattern)),
    )
    if application.team_id is not None:
        stmt = stmt.join(
            TeamMember,
            (TeamMember.user_id == PlatformUser.id) & (TeamMember.team_id == application.team_id),  # type: ignore[arg-type]
        )
    people = session.exec(stmt.order_by(PlatformUser.name)).all()
    return [CandidateRead(name=p.name, email=p.email) for p in people if p.id not in have][
        :CANDIDATE_LIMIT
    ]


@router.post("/applications/{external_id}/access", response_model=AccessEntryRead, status_code=201)
def share_accessibility_application(
    external_id: uuid.UUID,
    payload: AccessGrantPayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> AccessEntryRead:
    application = _managed_accessibility_application(session, organization_id, external_id)
    person = _target(session, application, payload.email)  # type: ignore[arg-type]
    if person.id in _full_access_ids(session, application):  # type: ignore[arg-type]
        raise HTTPException(
            status_code=409, detail="This person already has full access to the application."
        )
    if _grant(session, application, person.id) is not None:
        raise HTTPException(
            status_code=409, detail="This person already has access. Change their role instead."
        )
    session.add(
        AccessibilityApplicationMember(
            application_id=application.id,
            user_id=person.id,
            role=payload.role,
            granted_by_id=user.id,
        )
    )
    session.commit()
    return AccessEntryRead(name=person.name, email=person.email, role=payload.role, locked=False)


def _editable_grant(
    session: Session, application: AccessibilityApplication, email: str
) -> tuple[PlatformUser, AccessibilityApplicationMember]:
    person = session.exec(
        select(PlatformUser).where(
            PlatformUser.email == email, PlatformUser.organization_id == application.organization_id
        )
    ).first()
    grant = _grant(session, application, person.id) if person is not None else None
    if person is None or grant is None:
        raise HTTPException(status_code=404, detail="person not found")
    if person.id in _full_access_ids(session, application):  # type: ignore[arg-type]
        raise HTTPException(
            status_code=409, detail="This person's full access can't be changed here."
        )
    return person, grant


@router.patch("/applications/{external_id}/access/{email}", response_model=AccessEntryRead)
def change_accessibility_access_role(
    external_id: uuid.UUID,
    email: str,
    payload: AccessRolePayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> AccessEntryRead:
    application = _managed_accessibility_application(session, organization_id, external_id)
    person, grant = _editable_grant(session, application, email)
    if grant.role != payload.role:
        grant.role = payload.role
        session.add(grant)
        session.commit()
    return AccessEntryRead(name=person.name, email=person.email, role=grant.role, locked=False)


@router.delete("/applications/{external_id}/access/{email}", status_code=204)
def remove_accessibility_access(
    external_id: uuid.UUID,
    email: str,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> None:
    application = _managed_accessibility_application(session, organization_id, external_id)
    _, grant = _editable_grant(session, application, email)
    session.delete(grant)
    session.commit()
