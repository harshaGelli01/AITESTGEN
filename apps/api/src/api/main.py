"""apps/api FastAPI entrypoint.

Story 1.1 added the health check and scaffold-probe proof-of-wiring
endpoints. Story 1.2 adds sign-in/sign-out and Organization scoping (AD-12).
Story 1.3 adds Application onboarding.
"""

import asyncio
import json
import logging
import os
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from ai_provider.hosted import HostedAIProvider
from domain import (
    APP_ADMIN_ROLE,
    CANCELLABLE_TEST_RUN_STATUSES,
    CONTRIBUTOR_ROLE,
    DEFAULT_BROWSER,
    DEFAULT_VIEWPORT_HEIGHT,
    DEFAULT_VIEWPORT_WIDTH,
    HEAL_BROWSER,
    Action,
    ApiEndpoint,
    Application,
    ApplicationEnvironment,
    ApplicationMember,
    AuthMethod,
    Component,
    ComponentLocator,
    DiscoveryRun,
    DiscoverySettings,
    ExecutionPolicy,
    FailureExplanationRecord,
    Form,
    FormField,
    InteractionLevel,
    Invite,
    Journey,
    JourneyStep,
    Page,
    PlatformUser,
    RecordingSession,
    RetentionPeriod,
    Scenario,
    Schedule,
    ScreenshotCapture,
    Team,
    TeamMember,
    TestAsset,
    TestDataEntry,
    WorkspaceSettings,
    TestResult,
    TestResultArtifact,
    TestCollection,
    TestRun,
    TestSuite,
    aggregation_key,
    apply_test_run_cancel,
    effective_application,
    find_environment,
    generation_settings_for,
    lock_test_run,
    normalize_browsers,
    validate_viewport,
)
from domain.run_target import Browser
from domain.login_fields import is_login_field, visible_fields
from domain.recorded_test_data import RecordedFieldsChanged, apply_recorded_test_data
import hvac.exceptions
from explorer_core import ExplorerRun
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from object_store import ObjectStore
from pydantic import BaseModel, Field, field_validator, model_validator
from secrets_client import SecretRef, VaultSecretsClient
from sqlalchemy import delete, func, or_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client as TemporalClient
from temporalio.client import Schedule as TemporalSchedule
from temporalio.client import (
    ScheduleActionStartWorkflow,
    ScheduleState,
    ScheduleUpdateInput,
    WorkflowExecutionStatus,
)
from temporalio.client import ScheduleUpdate as TemporalScheduleUpdate
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode
from workflows import (
    AUTO_HEAL_ATTEMPT_CAP,
    DISCOVERY_TASK_QUEUE,
    EXECUTION_TASK_QUEUE,
    GENERATION_TASK_QUEUE,
    HEAL_CLAIM_STALE_AFTER,
    HEALABLE_STATUSES,
    LIVE_EXPLORATION_TASK_QUEUE,
    UNKNOWN_FAILURE,
    FailureExplanation,
    clean_error,
    error_fingerprint,
    explain_failure,
    heal_eligibility,
    redact_for_llm,
    run_root_cause,
    ApplicationTestExecutionWorkflow,
    AutofillScenarioTestDataActivityInput,
    AutofillScenarioTestDataWorkflow,
    CleanupWorkflow,
    ExecutionWorkflowInput,
    GenerationWorkflow,
    HealTestActivityInput,
    HealTestExecutionWorkflow,
    LiveExplorationTestWorkflow,
    LiveExplorationWorkflowInput,
    ReconcileStaleTestRunsWorkflow,
    RegenerateTestAssetActivityInput,
    RegenerateTestAssetWorkflow,
    ScheduledExecutionWorkflow,
    ScheduledExecutionWorkflowInput,
    SuiteGenerationWorkflow,
    VerifyCredentialsActivityInput,
    VerifyCredentialsWorkflow,
)
from workflows.failure_explainer import UNDETERMINED_DETAIL as FAILURE_UNDETERMINED_DETAIL
from workflows.failure_explainer import UNDETERMINED_TITLE as FAILURE_UNDETERMINED_TITLE

from api.activity import (
    INTERNAL_VERIFICATION_TRIGGER_NAME,
    changes_summary,
    field_changes,
    record_activity,
)
from api.accessibility import router as accessibility_router
from api.accessibility_discovery import router as accessibility_discovery_router
from api.accessibility_access import retire_personal_accessibility_applications
from api.activity import router as activity_router
from api.organization_limits import enforce_changed
from api.workspace_settings import require_settings_editor, settings_row
from api.organization_limits import router as organization_limits_router
from api.teams import router as teams_router
from api.application_access import router as application_access_router
from api.approved_domains import approved_hosts, require_approved_domain, url_is_approved
from api.approved_domains import router as approved_domains_router
from api.access import (
    PERSONAL_WORKSPACE,
    ActiveWorkspaceDep,
    Workspace,
    access_summary,
    actor,
    add_application_admin,
    admin_clause,
    application_role,
    default_team_id,
    require_application,
    visibility_clause,
    workspace_clause,
)
from api.guard import environment_for, refuse_unsafe
from api.auth import (
    COOKIE_NAME,
    DUMMY_PASSWORD_HASH,
    ROLES,
    STANDARD_USER_ROLE,
    SUPER_ADMIN_ROLE,
    CurrentAdminDep,
    CurrentOrgIdDep,
    CurrentUserDep,
    check_new_password,
    clear_session_cookie,
    end_session,
    issue_session_cookie,
    role_name,
    verify_password,
)
from api.coverage_report import build_coverage_report
from api.db import engine, get_session
from api.discovery import (
    discovery_task_queue,
    discovery_workers_available,
    pause_discovery_run,
    resume_discovery_run,
    start_discovery_run,
)
from api.environments import router as environments_router
from api.test_collections import (
    get_collection_for_run,
    resolve_runnable_asset_ids,
)
from api.test_collections import router as test_collections_router
from api.explorer import router as explorer_router
from api.authoring import router as authoring_router
from api.contact import router as contact_router
from api.invites import InviteAcceptError, accept_invite, create_invite, send_invite_email
from api.password_reset import (
    PasswordResetError,
    get_reset_target,
    request_password_reset,
    reset_password,
)
from api.recordings import mint_recording_session, recording_ws_urls
from api.schedule_spec import (
    ScheduleSpecError,
    build_cadence_label,
    build_schedule_policy,
    build_schedule_spec,
    validate_cadence,
)
from api.temporal_client import (
    get_temporal_client,
    has_pollers,
    running_authoring_run_ids,
    running_live_exploration_application_ids,
)
from api.test_suite_export import (
    TestSuiteExportError,
    assemble_test_suite_project,
    find_login_page_evidence,
    sanitize_slug,
)

logger = logging.getLogger(__name__)

# Who may do what with an application is decided where the application is looked
# up (`_get_org_application` and the child-row helpers -> `api.access`), not by an
# app-wide dependency.
app = FastAPI(title="Application Intelligence Platform API")

# Allowed browser origins for the SPA. Overridable via CORS_ALLOWED_ORIGINS
# (comma-separated) so each environment (dev/staging/prod) can set its own
# without touching code; defaults cover both dev-server hostnames Vite may
# be reached on (localhost and 127.0.0.1). Never combine "*" with
# allow_credentials=True — the session cookie (Story 1.2) requires
# credentialed CORS, which browsers reject if the origin is a wildcard.
_default_origins = "http://localhost:5173,http://127.0.0.1:5173"
_allowed_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ALLOWED_ORIGINS", _default_origins).split(",")
    if origin.strip()
]

# IANA zone every new Schedule gets (auto-seeded defaults and manually
# created ones alike — there's no create-time user input for this anymore).
# Overridable per-environment via SCHEDULE_DEFAULT_TIME_ZONE, same pattern
# as CORS_ALLOWED_ORIGINS above. Defaults to UTC: a valid IANA zone with no
# DST to get wrong, and this backend has no reliable way to auto-detect the
# host OS's own zone as an IANA name (no tzlocal dependency, and the stdlib
# only exposes a display name like "India Standard Time", which
# `validate_time_zone` would reject outright).
SCHEDULE_DEFAULT_TIME_ZONE = os.environ.get("SCHEDULE_DEFAULT_TIME_ZONE", "UTC")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True,
    # Needed so the web app's fetch() can read the download filename.
    expose_headers=["Content-Disposition"],
)

SessionDep = Annotated[Session, Depends(get_session)]

app.include_router(activity_router)
app.include_router(organization_limits_router)
app.include_router(teams_router)
app.include_router(application_access_router)
app.include_router(approved_domains_router)
# Application Settings → Environments (environments.py).
app.include_router(environments_router)
app.include_router(test_collections_router)
# Vantage Explorer (docs/vantage-explorer/PLAN.md) — standalone module.
app.include_router(explorer_router)
# Authoring: test cases from a user's request, run by Explorer (authoring.py).
app.include_router(authoring_router)
# Accessibility Testing module — its own applications (accessibility.py).
app.include_router(accessibility_router)
app.include_router(accessibility_discovery_router)
# Public "Connect with our team" enquiry form (contact.py).
app.include_router(contact_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


class LoginRequest(BaseModel):
    email: str
    password: str


class UserRead(BaseModel):
    name: str
    email: str
    role: str


def _to_user_read(user: PlatformUser) -> UserRead:
    return UserRead(name=user.name, email=user.email, role=user.role)


# This many wrong passwords in a row locks the account for LOCKOUT_DURATION.
# ponytail: per-account only — no per-IP limit, since behind the load
# balancer every request shares one client IP; add one once the real client
# IP is trusted from proxy headers.
MAX_FAILED_LOGINS = 5
LOCKOUT_DURATION = timedelta(minutes=15)


@app.post("/auth/login", response_model=UserRead)
def login(payload: LoginRequest, response: Response, session: SessionDep) -> UserRead:
    user = session.exec(select(PlatformUser).where(PlatformUser.email == payload.email)).first()
    if user is None:
        verify_password(payload.password, DUMMY_PASSWORD_HASH)
        raise HTTPException(status_code=401, detail="invalid email or password")
    now = datetime.now(UTC)
    if user.locked_until is not None and user.locked_until > now:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again in 15 minutes or reset your password.",
        )
    if not verify_password(payload.password, user.hashed_password):
        user.failed_logins += 1
        # A wrong password on a real account is worth an admin's attention.
        record_activity(
            session,
            user,
            "account",
            f"Failed sign-in for {user.email} (wrong password)",
            outcome="failed",
        )
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.failed_logins = 0
            user.locked_until = now + LOCKOUT_DURATION
            record_activity(
                session,
                user,
                "account",
                f"Locked {user.email} for 15 minutes after {MAX_FAILED_LOGINS} failed sign-ins",
                outcome="failed",
            )
        session.add(user)
        session.commit()
        raise HTTPException(status_code=401, detail="invalid email or password")
    user.failed_logins = 0
    user.locked_until = None
    session.add(user)
    record_activity(session, user, "account", f"{user.name} signed in", outcome="done")
    session.commit()
    issue_session_cookie(response, user)
    return _to_user_read(user)


@app.post("/auth/logout")
def logout(request: Request, response: Response, session: SessionDep) -> dict[str, str]:
    end_session(session, request.cookies.get(COOKIE_NAME))
    clear_session_cookie(response)
    return {"status": "ok"}


@app.get("/auth/me", response_model=UserRead)
def me(user: CurrentUserDep) -> UserRead:
    return _to_user_read(user)


# --- Invite-only Sign-up ---
# No open self-service registration — an admin sends an Invite (email +
# role), the invitee accepts it via a one-time token link and sets their own
# password. Always joins the inviting admin's existing Organization; there
# is no "create a new org" flow (single-tenant-per-deployment, though the
# schema itself is multi-tenant per AD-12).


_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


class InviteCreate(BaseModel):
    email: str
    role: str = STANDARD_USER_ROLE

    @field_validator("email")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        # Trimmed, case left as typed: emails are matched exactly everywhere else.
        value = value.strip()
        if len(value) > 254 or not _EMAIL_RE.match(value):
            raise ValueError("enter a valid email address")
        return value

    @model_validator(mode="after")
    def _valid_role(self) -> InviteCreate:
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return self


class InviteRead(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    expires_at: datetime


@app.post("/invites", response_model=InviteRead, status_code=201)
def send_invite(
    payload: InviteCreate,
    session: SessionDep,
    admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> InviteRead:
    existing = session.exec(
        select(PlatformUser).where(PlatformUser.email == payload.email)
    ).first()
    if existing is not None:
        raise HTTPException(status_code=409, detail="a user with this email already exists")

    invite, token = create_invite(session, organization_id, admin.id, payload.email, payload.role)
    record_activity(session, admin, "settings", f"Invited {payload.email} as {role_name(payload.role)}")
    session.commit()
    send_invite_email(payload.email, token)
    return InviteRead(
        id=invite.external_id, email=invite.email, role=invite.role, expires_at=invite.expires_at
    )


@app.get("/invites", response_model=list[InviteRead])
def list_pending_invites(
    session: SessionDep,
    admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> list[InviteRead]:
    invites = session.exec(
        select(Invite).where(
            Invite.organization_id == organization_id,
            Invite.used_at.is_(None),  # type: ignore[attr-defined]
        )
    ).all()
    return [
        InviteRead(id=i.external_id, email=i.email, role=i.role, expires_at=i.expires_at)
        for i in invites
    ]


@app.delete("/invites/{external_id}", status_code=204)
def revoke_invite(
    external_id: uuid.UUID,
    session: SessionDep,
    admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> None:
    invite = session.exec(
        select(Invite).where(
            Invite.external_id == external_id, Invite.organization_id == organization_id
        )
    ).first()
    if invite is None:
        raise HTTPException(status_code=404, detail="invite not found")
    session.delete(invite)
    record_activity(session, admin, "settings", f"Revoked the invite for {invite.email}")
    session.commit()


class AcceptInviteRequest(BaseModel):
    token: str
    name: str
    password: str = Field(min_length=12)


@app.post("/invites/accept", response_model=UserRead)
def accept_invite_route(
    payload: AcceptInviteRequest, response: Response, session: SessionDep
) -> UserRead:
    check_new_password(payload.password)
    try:
        user = accept_invite(session, payload.token, payload.name, payload.password)
    except InviteAcceptError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_activity(session, user, "account", f"{user.name} ({user.email}) joined as {role_name(user.role)}")
    session.commit()
    issue_session_cookie(response, user)
    return _to_user_read(user)


# --- Vantage V2 Team members page ---
# Previously only reachable via the Invite modal (pending invites, never the
# existing roster). Keyed by email, not `PlatformUser.id` — that id is
# deliberately never returned in a response (see the model's own docstring);
# email is already unique/indexed and is the identity Invite matching itself
# already uses.


class TeamMemberRead(BaseModel):
    name: str
    email: str
    role: str
    created_at: datetime
    # Null until this member's first authenticated request after the
    # last_active_at column shipped (see `api.auth.current_user`) — an
    # invited-but-never-signed-in member has no session activity yet.
    last_active_at: datetime | None = None
    # The teams this person is in (a super admin can enter every team).
    teams: list[str] = []


@app.get("/team", response_model=list[TeamMemberRead])
def list_team(
    session: SessionDep,
    _admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> list[TeamMemberRead]:
    members = session.exec(
        select(PlatformUser)
        .where(PlatformUser.organization_id == organization_id)
        .order_by(PlatformUser.created_at)  # type: ignore[arg-type]
    ).all()
    teams_of: dict[uuid.UUID, list[str]] = {}
    for user_id, team_name in session.exec(
        select(TeamMember.user_id, Team.name)
        .join(Team, col(Team.id) == col(TeamMember.team_id))
        .where(Team.organization_id == organization_id)
        .order_by(Team.name)
    ).all():
        teams_of.setdefault(user_id, []).append(team_name)
    return [
        TeamMemberRead(
            name=m.name,
            email=m.email,
            role=m.role,
            created_at=m.created_at,
            last_active_at=m.last_active_at,
            teams=teams_of.get(m.id, []),
        )
        for m in members
    ]


class RemovalImpactRead(BaseModel):
    """What removing a person takes with it — shown in the confirmation."""

    name: str
    # Their personal applications are deleted with them (the retention job purges them).
    personal_applications: int
    # People who lose access to those personal applications.
    people_losing_access: int
    # Applications they added in teams stay with the team, under its team admins.
    team_applications_added: int
    teams: int
    # Schedules they created keep running but have no one to email the report to.
    schedules_without_recipient: int


def _removal_impact(session: Session, member: PlatformUser) -> RemovalImpactRead:
    personal = select(Application.id).where(
        col(Application.team_id).is_(None),
        Application.created_by_id == member.id,
        col(Application.deleted_at).is_(None),
    )
    return RemovalImpactRead(
        name=member.name,
        personal_applications=session.exec(select(func.count()).select_from(personal.subquery())).one(),
        people_losing_access=session.exec(
            select(func.count(func.distinct(ApplicationMember.user_id))).where(
                col(ApplicationMember.application_id).in_(personal), ApplicationMember.user_id != member.id
            )
        ).one(),
        team_applications_added=session.exec(
            select(func.count(Application.id)).where(  # type: ignore[arg-type]
                col(Application.team_id).is_not(None),
                Application.created_by_id == member.id,
                col(Application.deleted_at).is_(None),
            )
        ).one(),
        teams=session.exec(select(func.count(TeamMember.id)).where(TeamMember.user_id == member.id)).one(),  # type: ignore[arg-type]
        schedules_without_recipient=session.exec(
            select(func.count(Schedule.id)).where(  # type: ignore[arg-type]
                Schedule.created_by_user_id == member.id, col(Schedule.deleted_at).is_(None)
            )
        ).one(),
    )


def _member_in_org(session: Session, organization_id: uuid.UUID, email: str) -> PlatformUser:
    member = session.exec(
        select(PlatformUser).where(PlatformUser.email == email, PlatformUser.organization_id == organization_id)
    ).first()
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    return member


@app.get("/team/{email}/removal-impact", response_model=RemovalImpactRead)
def get_removal_impact(
    email: str,
    session: SessionDep,
    _admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> RemovalImpactRead:
    return _removal_impact(session, _member_in_org(session, organization_id, email))


def _lock_super_admins(session: Session, organization_id: uuid.UUID) -> list[PlatformUser]:
    """Locks every super admin row of the organisation (in id order, the same
    for every caller, so they can't deadlock) before anyone counts them."""
    return list(
        session.exec(
            select(PlatformUser)
            .where(PlatformUser.organization_id == organization_id, PlatformUser.role == SUPER_ADMIN_ROLE)
            .order_by(PlatformUser.id)  # type: ignore[arg-type]
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )


def _drop_team_access(session: Session, person: PlatformUser) -> None:
    """A Super Admin turned User keeps their personal workspace and personal
    applications, but loses every team application they added or were shared on:
    those stay with their team and its Team Admins. Caller commits."""
    team_applications = select(Application.id).where(col(Application.team_id).is_not(None))
    for grant in session.exec(
        select(ApplicationMember).where(
            ApplicationMember.user_id == person.id,
            col(ApplicationMember.application_id).in_(team_applications),
        )
    ).all():
        session.delete(grant)
    if person.last_workspace not in (None, PERSONAL_WORKSPACE):
        person.last_workspace = None  # next sign-in opens the personal workspace


@app.delete("/team/{email}", status_code=204)
def remove_team_member(
    email: str,
    session: SessionDep,
    admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> None:
    """Removes a person from Vantage for good. The confirmation dialog (fed by
    `removal-impact`) is the user's consent; this does what it warned about:
    their personal applications are soft-deleted, their team and application
    access goes, and the account is deleted. Applications they added in teams
    stay with the team, and a signed-in session or unused recording link they
    held stops working."""
    if email == admin.email:
        raise HTTPException(status_code=422, detail="you cannot remove yourself")
    # Locked first: two super admins removing each other can't empty the organisation.
    super_admins = _lock_super_admins(session, organization_id)
    if admin.id not in {a.id for a in super_admins}:
        raise HTTPException(status_code=403, detail="admin role required")
    member = _member_in_org(session, organization_id, email)
    if member.role == SUPER_ADMIN_ROLE and len(super_admins) <= 1:
        raise HTTPException(status_code=409, detail="an organization needs at least one admin")
    impact = _removal_impact(session, member)
    now = datetime.now(UTC)
    for application in session.exec(
        select(Application).where(
            col(Application.team_id).is_(None),
            Application.created_by_id == member.id,
            col(Application.deleted_at).is_(None),
        )
    ).all():
        application.deleted_at = now
        session.add(application)
    retire_personal_accessibility_applications(session, member.id, now)
    session.exec(  # type: ignore[call-overload]
        update(RecordingSession)
        .where(RecordingSession.created_by_id == member.id, RecordingSession.status == "pending")
        .values(status="cancelled")
    )
    # An invite they sent must not outlive them: it could still create an account (even a super admin's).
    session.exec(  # type: ignore[call-overload]
        delete(Invite).where(Invite.invited_by_id == member.id, col(Invite.used_at).is_(None))
    )
    record_activity(
        session,
        admin,
        "settings",
        f"Removed {member.name} ({member.email}) from Vantage",
        details={
            "info": [
                {"label": "Personal applications deleted", "value": str(impact.personal_applications)},
                {"label": "Team applications kept with their team", "value": str(impact.team_applications_added)},
                {"label": "Teams left", "value": str(impact.teams)},
            ]
        },
    )
    session.delete(member)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="This person can't be removed yet — something still refers to them."
        ) from None


class StepDownPayload(BaseModel):
    successor_email: str


@app.post("/team/step-down", status_code=204)
def step_down_as_super_admin(
    payload: StepDownPayload,
    session: SessionDep,
    admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> None:
    """"Make Super Admin and step down": the successor becomes a super admin and
    the caller a user, in one transaction, so the organisation is never left
    without one — and the only super admin can hand over without the 409."""
    if payload.successor_email == admin.email:
        raise HTTPException(status_code=422, detail="choose someone else as the new super admin")
    super_admins = _lock_super_admins(session, organization_id)
    if admin.id not in {a.id for a in super_admins}:
        raise HTTPException(status_code=403, detail="admin role required")
    successor = _member_in_org(session, organization_id, payload.successor_email)
    if successor.role != SUPER_ADMIN_ROLE:
        record_activity(session, admin, "settings", f"Made {successor.name} a super admin")
        successor.role = SUPER_ADMIN_ROLE
        session.add(successor)
        for row in session.exec(select(TeamMember).where(TeamMember.user_id == successor.id)).all():
            session.delete(row)
    record_activity(session, admin, "settings", f"{admin.name} stepped down as a super admin")
    admin.role = STANDARD_USER_ROLE
    session.add(admin)
    session.commit()


class TeamRoleUpdate(BaseModel):
    role: str

    @model_validator(mode="after")
    def _valid_role(self) -> TeamRoleUpdate:
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return self


@app.patch("/team/{email}/role", response_model=TeamMemberRead)
def change_team_member_role(
    email: str,
    payload: TeamRoleUpdate,
    session: SessionDep,
    admin: CurrentAdminDep,
    organization_id: CurrentOrgIdDep,
) -> TeamMemberRead:
    """Admin-only, within the caller's own Organization. Takes effect on the
    member's next request — `current_user` reloads the role every time.

    The last admin can never be demoted, atomically: every admin row of this
    Organization is locked (`FOR UPDATE`, in id order — the same order every
    concurrent call takes them, so they can't deadlock) before counting. Two
    admins demoting each other at once: the second waits on the first's
    lock, then re-reads and finds only one admin left -> 409."""
    if email == admin.email:
        raise HTTPException(status_code=422, detail="you cannot change your own role")
    admins = session.exec(
        select(PlatformUser)
        .where(
            PlatformUser.organization_id == organization_id,
            PlatformUser.role == SUPER_ADMIN_ROLE,
        )
        .order_by(PlatformUser.id)  # type: ignore[arg-type]
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if admin.id not in {a.id for a in admins}:
        # Demoted by another admin in the meantime.
        raise HTTPException(status_code=403, detail="admin role required")
    member = session.exec(
        select(PlatformUser)
        .where(PlatformUser.email == email, PlatformUser.organization_id == organization_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    if member.role == SUPER_ADMIN_ROLE and payload.role != SUPER_ADMIN_ROLE and len(admins) <= 1:
        raise HTTPException(status_code=409, detail="an organization needs at least one admin")
    if member.role != payload.role:
        record_activity(
            session, admin, "settings", f"Changed {member.name}'s role from {role_name(member.role)} to {role_name(payload.role)}"
        )
    if member.role == SUPER_ADMIN_ROLE and payload.role != SUPER_ADMIN_ROLE:
        _drop_team_access(session, member)
    member.role = payload.role
    session.add(member)
    if payload.role == SUPER_ADMIN_ROLE:
        # A Super Admin is a team admin of every team without a membership row.
        for row in session.exec(select(TeamMember).where(TeamMember.user_id == member.id)).all():
            session.delete(row)
    session.commit()
    session.refresh(member)
    return TeamMemberRead(
        name=member.name,
        email=member.email,
        role=member.role,
        created_at=member.created_at,
        last_active_at=member.last_active_at,
    )


# --- Forgot password ---
# Public (no session required) — a user enters their email, and if it
# belongs to an account gets a one-time reset link. The response never
# differs based on whether the email exists (no account-enumeration via
# this endpoint), same non-distinguishing rationale as Invite's accept flow.


class ForgotPasswordRequest(BaseModel):
    email: str


@app.post("/auth/forgot-password", status_code=202)
def forgot_password(payload: ForgotPasswordRequest, session: SessionDep) -> dict[str, str]:
    request_password_reset(session, payload.email)
    user = session.exec(select(PlatformUser).where(PlatformUser.email == payload.email)).first()
    if user is not None:
        record_activity(session, user, "account", f"{user.name} asked for a password reset link")
        session.commit()
    return {"status": "ok"}


class ResetPasswordTarget(BaseModel):
    name: str
    email: str


@app.get("/auth/reset-password", response_model=ResetPasswordTarget)
def reset_password_target(token: str, session: SessionDep) -> ResetPasswordTarget:
    try:
        user = get_reset_target(session, token)
    except PasswordResetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResetPasswordTarget(name=user.name, email=user.email)


class ResetPasswordRequest(BaseModel):
    token: str
    password: str = Field(min_length=12)


@app.post("/auth/reset-password", response_model=UserRead)
def reset_password_route(payload: ResetPasswordRequest, session: SessionDep) -> UserRead:
    check_new_password(payload.password)
    try:
        user = reset_password(session, payload.token, payload.password)
    except PasswordResetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    record_activity(session, user, "account", f"{user.name} changed their password")
    session.commit()
    return _to_user_read(user)


class ApplicationCreate(BaseModel):
    name: str
    url: str
    login_url: str | None = Field(
        default=None,
        description="Explicit login page URL, if the login form isn't reachable "
        "from the Application URL alone. Optional — omit to let discovery find it "
        "itself. Never reachability-checked (a login endpoint can legitimately "
        "misbehave without prior session state).",
    )
    environment: str
    discovery_required: bool = Field(
        default=True,
        description="When false, no crawler discovery is started for this Application "
        "(tests are authored or recorded instead).",
    )
    auth_method: AuthMethod = "standard_login"
    username: str | None = Field(
        default=None,
        description="Dedicated Test Account username — not a real end-user identity. "
        "Required when auth_method is 'standard_login'.",
    )
    password: str | None = Field(
        default=None,
        description="Dedicated Test Account password — not a real end-user identity. "
        "Required when auth_method is 'standard_login'.",
    )
    session_state: str | None = Field(
        default=None,
        description="A previously-authenticated session the customer already produced "
        "(e.g. Playwright storageState.json contents), pasted as-is. Required when "
        "auth_method is 'sso_session_reuse'. The platform never performs the SSO/MFA "
        "handshake itself — it only reuses a session the customer supplies.",
    )

    @field_validator("username", "password", mode="before")
    @classmethod
    def _strip_credential_whitespace(cls, value: str | None) -> str | None:
        # A stray leading/trailing space (copy-paste artifact) silently
        # breaks login at the target app with no useful error anywhere
        # downstream — strip it here, at the one place these get persisted.
        # Only leading/trailing: an internal space could be a real part of
        # the credential, never touch that.
        return value.strip() if isinstance(value, str) else value

    @field_validator("url", mode="before")
    @classmethod
    def _normalize_url(cls, value: str) -> str:
        return _normalize_application_url(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _credentials_match_auth_method(self) -> ApplicationCreate:
        if self.auth_method == "standard_login" and not (self.username and self.password):
            raise ValueError("username and password are required for standard_login")
        if self.auth_method == "sso_session_reuse" and not self.session_state:
            raise ValueError("session_state is required for sso_session_reuse")
        return self


class ApplicationRenamePayload(BaseModel):
    name: str


class ApplicationCredentialsUpdatePayload(BaseModel):
    username: str
    password: str
    # Settings' "Account uses an MFA challenge" toggle — stored alongside
    # username/password in the same Vault secret blob (never a DB column;
    # nothing today needs to query "does this application use MFA" outside
    # of the run that resolves this exact secret to sign in).
    mfa_enabled: bool = False
    totp_seed: str | None = None

    @field_validator("username", "password", mode="before")
    @classmethod
    def _strip_credential_whitespace(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value

    @field_validator("totp_seed", mode="before")
    @classmethod
    def _strip_totp_seed_whitespace(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _require_totp_seed_when_mfa_enabled(self) -> "ApplicationCredentialsUpdatePayload":
        if self.mfa_enabled and not self.totp_seed:
            raise ValueError("totp_seed is required when mfa_enabled is set")
        return self


class ApplicationRead(BaseModel):
    id: uuid.UUID
    name: str
    url: str
    login_url: str | None
    environment: str
    auth_method: AuthMethod
    created_at: datetime
    discovery_required: bool = True
    # `None` only for an Application created with `discovery_required=false`
    # (no crawler DiscoveryRun ever exists for it).
    discovery_run_id: uuid.UUID | None
    discovery_status: str | None
    discovery_stage: str | None
    discovery_failure_reason: str | None
    # "explorer" | "crawler" — which discovery filled this app's Journeys.
    discovery_engine: str = "crawler"
    # Story 2.22 AC 2: `status` never travels alone — whenever it's
    # "complete", these counts ride along in the same response so a bare
    # "Complete" can't be misread as "the whole application was covered"
    # (AD-15 is deliberate, non-exhaustive sampling). `None` for every other
    # status, where the full report is more useful than a partial count.
    discovery_coverage_summary: dict[str, int] | None = None
    # False when the app's domain isn't on the admin's approved-domain list —
    # the Applications list then won't open it. Only the list/home responses
    # compute it; every other response leaves the default.
    domain_approved: bool = True
    # The caller's role on this application: app_admin | contributor | viewer
    # (api.access). The UI hides what that role may not do; the API enforces it.
    my_role: str | None = None
    # "Added by" — the person who onboarded it (None for applications that
    # predate teams).
    added_by_name: str | None = None
    added_by_me: bool = False
    # Shared with the caller (a grant that isn't their own adder row), and with how
    # many people besides its adder — "Shared with me" / "Private" in the list.
    shared_with_me: bool = False
    shared_with_count: int = 0


class HealthRead(BaseModel):
    tier: str
    headline: str


# Single source for the healthy/needs_attention/critical vocabulary — the
# Home card, the per-run badge (TestRunRead.health) and the Overview tab
# (get_overview) all call this instead of each re-deriving the 90%/70%
# cutoffs.
def _health_tier(pass_rate: float | None) -> HealthRead:
    if pass_rate is None:
        return HealthRead(tier="needs_attention", headline="No tests have run yet")
    if pass_rate >= 0.90:
        return HealthRead(tier="healthy", headline=f"{pass_rate:.0%} of tests are passing")
    if pass_rate >= 0.70:
        return HealthRead(tier="needs_attention", headline=f"{pass_rate:.0%} of tests are passing")
    return HealthRead(tier="critical", headline=f"{pass_rate:.0%} of tests are passing")


class HomeApplicationRead(ApplicationRead):
    journey_count: int
    scenario_count: int
    # Dashboard scenario stat: `scenario_count` alone grows mid-generation
    # (GenerationWorkflow runs one per Journey, writing a variable number of
    # Scenarios) — this is `journey_count`'s counterpart so the card can hide
    # the count until every Journey is covered, same as ReviewScenarios.tsx.
    scenario_journeys_covered: int
    # Home card "Running"/"Last run"/pass-rate signals — the most recent
    # TestRun for this application, if one has ever been started. `None`
    # fields mean no run yet, not a zero-value run.
    last_test_run_status: str | None
    last_test_run_created_at: datetime | None
    last_test_run_pass_rate: float | None
    # Global overview's "Latest run outcome" donut legend (Passed/Failed) —
    # real counts, not derived from the rate, so they add up exactly the way
    # the prototype's own legend does.
    last_test_run_passed_count: int | None
    last_test_run_failed_count: int | None
    # Only meaningful once `last_test_run_status == "completed"` — mirrors
    # TestRunRead.health so the card's post-execution badge and the Runs tab
    # badge for the same run never disagree.
    last_test_run_health: HealthRead
    # Global overview's Flaky tile — from the latest *completed* Full Suite run,
    # never an in-progress one (its partial results would flicker the count).
    last_test_run_flaky_count: int = 0
    # Home row's Executions/Trend columns — total run count (all-time) and
    # the last 8 runs' pass rates, oldest first (same convention as
    # `get_overview`'s `reversed(recent_runs)` trend).
    test_run_count: int
    recent_pass_rates: list[float | None]
    suite_count: int
    test_case_count: int
    # Dashboard "generating" vs "generated" pill: `test_case_count <
    # scenario_count` looked like the right gate (mirrors TestSuiteResults.tsx's
    # count-based check) but a Scenario that's permanently skipped (over the
    # max_test_cases_per_application cap) or failed all its wave retries
    # never contributes a TestAsset — the count then never catches up and the
    # pill reads "Generating test cases" forever after the workflow already
    # finished. This is the same suite.status-based signal TestSuiteResults.tsx's
    # `isComplete` was fixed to use: a suite still mid-run, not a count.
    suites_generating_count: int
    # Global overview's "Last discovery" card — same rule get_overview uses
    # for this same field: DiscoveryRun has no completion timestamp, so this
    # is honestly the most recent *completed* run's start time, not when it
    # finished.
    last_discovery_started_at: datetime | None
    # "Author a test case" (live-exploration/NL) generation in progress —
    # unlike suites_generating_count above, there is no persisted status to
    # query for this; see running_live_exploration_application_ids.
    live_exploration_generating: bool
    # `[FIXED generation-stuck]` A Journey whose scenario generation
    # permanently failed (Temporal retries exhausted — see
    # `scenario_generation_activity`) never gets a Scenario, so
    # `scenario_journeys_covered` can never catch up to `journey_count` for
    # it — `applicationStage()`'s `scenariosGenerating` used to read that
    # gap as "still generating" forever, which blocked Delete indefinitely
    # for an application with one permanently-failed Journey. These two
    # fields let the frontend count a failed Journey as done (not stuck) —
    # same union `ReviewScenarios.tsx` already does for its own equivalent
    # gate — and name which Journey(s) failed for a notification.
    journeys_with_generation_error: int
    failed_journey_names: list[str]


def _coverage_counts(session: Session, discovery_run: DiscoveryRun) -> dict[str, int]:
    coverage = build_coverage_report(session, discovery_run)["coverage"]
    return {
        "reached_pages": coverage["reached"]["pages"],
        "reached_actions": coverage["reached"]["actions"],
        "reached_forms": coverage["reached"]["forms"],
        "blocked": len(coverage["blocked"]),
        "skipped_for_safety": len(coverage["skipped_for_safety"]),
        "unreached": len(coverage["unreached"]),
        "errored": len(coverage["errored"]["items"]),
    }


def _to_application_read(
    session: Session, application: Application, discovery_run: DiscoveryRun | None
) -> ApplicationRead:
    added_by_me, shared_with_me, shared_with_count = access_summary(session, actor(session), application)
    return ApplicationRead(
        id=application.external_id,
        name=application.name,
        url=application.url,
        login_url=application.login_url,
        environment=application.environment,
        auth_method=application.auth_method,  # type: ignore[arg-type]
        created_at=application.created_at,
        discovery_required=application.discovery_required,
        discovery_run_id=discovery_run.external_id if discovery_run else None,
        discovery_status=discovery_run.status if discovery_run else None,
        discovery_stage=discovery_run.stage if discovery_run else None,
        discovery_failure_reason=discovery_run.failure_reason if discovery_run else None,
        # Stage 8 (docs/vantage-explorer/PLAN.md): apps discovered by Explorer
        # get Explorer-aware Journeys/Scenarios screens.
        discovery_engine=(
            "explorer"
            if session.exec(
                select(ExplorerRun.id).where(
                    ExplorerRun.application_id == application.id,
                    # Authoring runs on Explorer too, but doesn't make it the app's discovery.
                    col(ExplorerRun.prompt).is_(None),
                )
            ).first()
            is not None
            else "crawler"
        ),
        discovery_coverage_summary=(
            _coverage_counts(session, discovery_run)
            if discovery_run and discovery_run.status == "complete"
            else None
        ),
        my_role=application_role(session, actor(session), application),
        added_by_name=application.created_by_name,
        added_by_me=added_by_me,
        shared_with_me=shared_with_me,
        shared_with_count=shared_with_count,
    )


_UNREACHABLE_DETAIL = (
    "Base URL did not respond — confirm it's deployed and accessible before connecting."
)


def _normalize_application_url(url: str) -> str:
    """A Base URL with no trailing slash (e.g. `.../bm_catalog_backoffice_ui`)
    combined with a target app's `<base href="">` makes the browser resolve
    every relative asset path by dropping that last path segment — every
    bundled JS/CSS 404s and only the app's own "unavailable" fallback ever
    renders. Normalizing once here, before the URL is ever reachability-
    checked or persisted, means every downstream consumer (crawler, session
    login, execution self-heal, live-exploration, recording, generated
    playwright.config.ts/auth.setup.ts) inherits a URL that navigates
    correctly — instead of each of those ~10 call sites needing its own fix.
    """
    url = url.strip()
    parts = urlsplit(url)
    path = parts.path
    if path and path != "/" and not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
        path += "/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


async def _check_reachable(client: httpx.AsyncClient, url: str) -> None:
    """FR-31 (CR-3): gates Application creation on the Base URL actually
    responding, 2xx/3xx — the same tolerance FR-6(f) already uses for a live
    discovery-time destination. Raises HTTPException(422) otherwise."""
    try:
        response = await client.head(url)
        if response.status_code >= 400:
            response = await client.get(url)
    except httpx.RequestError:
        try:
            response = await client.get(url)
        except httpx.RequestError as exc:
            raise HTTPException(status_code=422, detail=_UNREACHABLE_DETAIL) from exc
    if not (200 <= response.status_code < 400):
        raise HTTPException(status_code=422, detail=_UNREACHABLE_DETAIL)


_AUTH_METHOD_LABELS = {
    "standard_login": "Username and password",
    "sso_session_reuse": "Saved browser session (SSO)",
    "none": "No sign-in",
}


@app.post("/applications", response_model=ApplicationRead, status_code=201)
async def create_application(
    payload: ApplicationCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> ApplicationRead:
    require_approved_domain(session, organization_id, payload.url)
    if payload.login_url:
        require_approved_domain(session, organization_id, payload.login_url)

    # FR-31 (CR-3): fail fast before any write if the Base URL isn't reachable.
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        await _check_reachable(client, payload.url)

    # Before any write: if discovery can't start (no worker), the application
    # is not added at all — the form shows a retry message instead of leaving
    # an app behind with a failed run. Skipped when discovery is off.
    if payload.discovery_required and not await discovery_workers_available():
        logger.warning("create_application blocked: discovery workers unavailable")
        raise HTTPException(status_code=503, detail="DISCOVERY_UNAVAILABLE")

    # Credentials are written via SecretsClient immediately; the Application
    # row below stores only the returned opaque SecretRef.path (AD-5/NFR-1).
    # Exactly one of the two credential shapes is stored, matching the
    # Authentication method select's "one selected at a time" rule (Story 1.4).
    if payload.auth_method == "standard_login":
        # No login: an empty credential is still stored, so every reader of
        # `secret_ref` keeps working (and credentials can be added later).
        creds = {"username": payload.username, "password": payload.password}
        credential = json.dumps(creds).encode()
    elif payload.auth_method == "none":
        credential = b'{"cookies": [], "origins": []}'
    else:
        credential = payload.session_state.encode()  # type: ignore[union-attr]
    secret_ref = VaultSecretsClient().store(organization_id, credential)

    application = Application(
        organization_id=organization_id,
        # The active workspace decides: a team, or personal. Without one (an older
        # client) it lands in the Default team, or is personal for someone outside
        # it. The adder is its admin; nobody else sees it until it is shared.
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
        # Kept in step with auth_method ("none" = no login) for older readers.
        requires_login=payload.auth_method != "none",
        discovery_required=payload.discovery_required,
        secret_ref=secret_ref.path,
    )
    session.add(application)
    session.flush()
    add_application_admin(session, application, user)
    # What was entered while onboarding — never the credentials themselves.
    record_activity(
        session,
        user,
        "settings",
        f"Added application {application.name}",
        application=application,
        details={
            "info": [
                {"label": "Name", "value": application.name},
                {"label": "URL", "value": application.url},
                {"label": "Login page", "value": application.login_url or "Not given"},
                {"label": "Environment", "value": application.environment},
                {
                    "label": "Sign-in",
                    "value": _AUTH_METHOD_LABELS.get(application.auth_method, application.auth_method),
                },
                {"label": "Login username given", "value": "Yes" if payload.username else "No"},
                {
                    "label": "Autonomous discovery",
                    "value": "On" if application.discovery_required else "Off",
                },
            ]
        },
    )

    # Absorbed from removed Story 1.5: start a DiscoveryRun immediately, in
    # the same request — no separate "start discovery" action (AC 4). The
    # DiscoveryRun-creation logic itself is Story 2.1's (api.discovery).
    # Skipped when the user unchecked "Autonomous discovery": no crawler
    # DiscoveryRun or workflow exists for such an Application.
    discovery_run = (
        await start_discovery_run(session, application, started_by=user.id)
        if application.discovery_required
        else None
    )

    # Three ready-made-but-disabled schedules so a team can flip one on
    # instead of hand-configuring cadence from a blank dialog.
    await _seed_default_schedules(session, application)

    return _to_application_read(session, application, discovery_run)


class ConnectionTestPayload(BaseModel):
    url: str

    @field_validator("url", mode="before")
    @classmethod
    def _normalize_url(cls, value: str) -> str:
        return _normalize_application_url(value) if isinstance(value, str) else value


class ConnectionTestResult(BaseModel):
    reachable: bool
    detail: str | None = None


# Vantage V2 Add-application wizard's "Test connection" button. Only checks
# `url` (Base URL), same as `_check_reachable` used in `create_application` —
# `login_url` is deliberately never reachability-checked (see
# test_create_application_never_reachability_checks_login_url): a login page
# can legitimately 500 without prior session state.
@app.post("/applications/test-connection", response_model=ConnectionTestResult)
async def test_application_connection(
    payload: ConnectionTestPayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> ConnectionTestResult:
    require_approved_domain(session, organization_id, payload.url)
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        try:
            await _check_reachable(client, payload.url)
        except HTTPException as exc:
            return ConnectionTestResult(reachable=False, detail=str(exc.detail))
    return ConnectionTestResult(reachable=True)


class CredentialCheckPayload(BaseModel):
    url: str
    login_url: str | None = None
    username: str
    password: str

    @field_validator("url", mode="before")
    @classmethod
    def _normalize_url(cls, value: str) -> str:
        return _normalize_application_url(value) if isinstance(value, str) else value


class CredentialCheckStarted(BaseModel):
    check_id: uuid.UUID


class CredentialCheckStatusRead(BaseModel):
    status: Literal["running", "valid", "invalid", "uncertain"]
    detail: str | None = None


def _verify_credentials_workflow_id(organization_id: uuid.UUID, check_id: uuid.UUID) -> str:
    # Org id in the id itself: the status route rebuilds it from the caller's
    # own org, so one org can never describe another's check.
    return f"verify-credentials-{organization_id}-{check_id}"


# "Start discovery" pre-flight: a real browser login with the entered
# credentials, run by whichever worker will run discovery (Explorer by
# default, see `discovery_task_queue`). Start + poll like the Scenarios tab's
# regenerate/auto-fill — the login can take over a minute, too long for one
# blocking request. `create_application` doesn't run this check, so direct API
# callers aren't gated on credentials (it does refuse to save an app when no
# discovery worker is available).
@app.post("/applications/verify-credentials", response_model=CredentialCheckStarted, status_code=202)
async def start_credential_check(
    payload: CredentialCheckPayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> CredentialCheckStarted:
    require_approved_domain(session, organization_id, payload.url)
    if payload.login_url:
        require_approved_domain(session, organization_id, payload.login_url)
    client = await get_temporal_client()
    queue = discovery_task_queue()
    if not await has_pollers(client, queue):
        raise HTTPException(status_code=503, detail="DISCOVERY_UNAVAILABLE")

    # Stored in Vault, never passed as workflow input — Temporal persists
    # workflow history, so a plaintext password there would outlive the check.
    # The activity deletes it when done.
    vault = VaultSecretsClient()
    secret_ref = vault.store(
        organization_id,
        json.dumps({"username": payload.username, "password": payload.password}).encode(),
    )
    check_id = uuid.uuid4()
    try:
        await client.start_workflow(
            VerifyCredentialsWorkflow.run,
            VerifyCredentialsActivityInput(
                secret_ref=secret_ref.path,
                url=payload.url,
                login_url=payload.login_url or None,
            ),
            id=_verify_credentials_workflow_id(organization_id, check_id),
            task_queue=queue,
        )
    except Exception:
        # ponytail: if the worker dies after the workflow starts but before
        # the activity's own cleanup, the temp secret is orphaned — a fuller
        # version would sweep stale `applications/<org>/` entries that no
        # Application row references.
        vault.delete(secret_ref)
        raise
    return CredentialCheckStarted(check_id=check_id)


@app.get(
    "/applications/verify-credentials/{check_id}",
    response_model=CredentialCheckStatusRead,
)
async def get_credential_check_status(
    check_id: uuid.UUID,
    organization_id: CurrentOrgIdDep,
) -> CredentialCheckStatusRead:
    client = await get_temporal_client()
    handle = client.get_workflow_handle_for(
        VerifyCredentialsWorkflow.run, _verify_credentials_workflow_id(organization_id, check_id)
    )
    try:
        desc = await handle.describe()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="CREDENTIAL_CHECK_NOT_FOUND") from exc

    if desc.status == WorkflowExecutionStatus.RUNNING:
        return CredentialCheckStatusRead(status="running")

    if desc.status == WorkflowExecutionStatus.COMPLETED:
        result = await handle.result()
        return CredentialCheckStatusRead(status=result.status, detail=result.detail)

    return CredentialCheckStatusRead(
        status="uncertain", detail="The login check did not finish normally."
    )


def _latest_discovery_run(session: Session, application_id: uuid.UUID) -> DiscoveryRun | None:
    """Story 2.17: an Application can now have more than one `DiscoveryRun`
    (each pause/resume cycle starts a fresh one, AD-22) — always the most
    recent, never the DB's arbitrary insertion order."""
    return session.exec(
        select(DiscoveryRun)
        .where(
            DiscoveryRun.application_id == application_id,
            DiscoveryRun.source == "crawler",
        )
        .order_by(DiscoveryRun.created_at.desc())  # type: ignore[arg-type]
    ).first()


def _get_org_application(
    session: Session,
    organization_id: uuid.UUID,
    external_id: uuid.UUID,
    min_role: str | None = None,
) -> Application:
    """The one lookup every application route goes through: the application
    in the caller's organisation, only if they may see it (api.access). 404 for
    a missing or hidden application alike; 403 when their role is below
    `min_role` (default: read -> viewer, write -> contributor)."""
    application = session.exec(
        select(Application).where(
            Application.external_id == external_id,
            Application.organization_id == organization_id,
            Application.deleted_at.is_(None),  # type: ignore[attr-defined]
        )
    ).first()
    return require_application(session, application, organization_id, "application not found", min_role)


def _get_environment_or_404(
    session: Session, application: Application, environment_id: uuid.UUID
) -> ApplicationEnvironment:
    """The application's own environment with this external id, else 404 — an
    unknown id and another application's id look the same."""
    try:
        return find_environment(session, application, environment_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="environment not found") from None


def _require_discovery(application: Application) -> None:
    """409 for the crawler-driven actions (pause/resume discovery, generate
    scenarios) on an Application created with `discovery_required=false` — the
    UI hides them, this stops any other caller from starting discovery-shaped
    work for it."""
    if not application.discovery_required:
        raise HTTPException(status_code=409, detail="DISCOVERY_NOT_ENABLED")


@app.get("/applications/{external_id}", response_model=ApplicationRead)
def get_application(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> ApplicationRead:
    application = _get_org_application(session, organization_id, external_id)
    discovery_run = _latest_discovery_run(session, application.id)
    assert discovery_run is not None or not application.discovery_required
    return _to_application_read(session, application, discovery_run)


@app.get("/applications", response_model=list[ApplicationRead])
def list_applications(
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> list[ApplicationRead]:
    applications = session.exec(
        select(Application)
        .where(
            Application.organization_id == organization_id,
            Application.deleted_at.is_(None),  # type: ignore[attr-defined]
            visibility_clause(user),
            workspace_clause(workspace),
        )
        .order_by(Application.created_at.desc())  # type: ignore[arg-type]
    ).all()
    domains = approved_hosts(session, organization_id)
    result = []
    for application in applications:
        discovery_run = _latest_discovery_run(session, application.id)
        assert discovery_run is not None or not application.discovery_required
        read = _to_application_read(session, application, discovery_run)
        read.domain_approved = url_is_approved(application.url, domains)
        result.append(read)
    return result


@app.get("/home", response_model=list[HomeApplicationRead])
async def get_home(
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> list[HomeApplicationRead]:
    """Home screen used to poll `/applications` plus journeys/scenarios/
    test-suites per application (1+3N calls every tick). One aggregate
    query set instead — the cards only ever needed counts, never the items."""
    # Best-effort: a Temporal hiccup should degrade this one badge, not take
    # down the whole dashboard poll the way it would if this raised.
    try:
        client = await get_temporal_client()
        live_exploration_generating_ids = await running_live_exploration_application_ids(client)
        authoring_run_ids = await running_authoring_run_ids(client)
    except (RPCError, RuntimeError):
        logger.warning("could not query Temporal for running live-exploration workflows")
        live_exploration_generating_ids, authoring_run_ids = set(), set()
    # An authoring run ("Author test cases", Explorer's AuthoringRunWorkflow)
    # shows as in progress the same way: its application, from its run.
    if authoring_run_ids:
        live_exploration_generating_ids |= {
            str(external_id)
            for external_id in session.exec(
                select(Application.external_id)
                .join(ExplorerRun, ExplorerRun.application_id == Application.id)  # type: ignore[arg-type]
                .where(col(ExplorerRun.external_id).in_(authoring_run_ids))
            ).all()
        }

    applications = session.exec(
        select(Application)
        .where(
            Application.organization_id == organization_id,
            Application.deleted_at.is_(None),  # type: ignore[attr-defined]
            visibility_clause(user),
            workspace_clause(workspace),
        )
        .order_by(Application.created_at.desc())  # type: ignore[arg-type]
    ).all()
    if not applications:
        return []
    app_ids = [a.id for a in applications]
    domains = approved_hosts(session, organization_id)

    # Batched in place of the N _latest_discovery_run() calls list_applications makes.
    latest_run_by_app: dict[uuid.UUID, DiscoveryRun] = {}
    for run in session.exec(
        select(DiscoveryRun)
        .where(
            DiscoveryRun.application_id.in_(app_ids),  # type: ignore[attr-defined]
            DiscoveryRun.source == "crawler",
        )
        .order_by(DiscoveryRun.created_at.desc())  # type: ignore[arg-type]
    ).all():
        latest_run_by_app.setdefault(run.application_id, run)

    # Every TestRun per app — newest first, backs "Running"/"Last run"/
    # pass-rate, the Executions count, and the Trend sparkline all from one
    # query.
    test_runs_by_app: dict[uuid.UUID, list[TestRun]] = {}
    for test_run in session.exec(
        select(TestRun)
        .where(
            TestRun.application_id.in_(app_ids),  # type: ignore[attr-defined]
            TestRun.triggered_by_name.is_distinct_from(_INTERNAL_VERIFICATION_TRIGGER_NAME),  # type: ignore[union-attr]
            # `[FIXED]` same fix as get_overview below: a scoped "Run
            # Journey(s)" run (including a single test case run alone) sets
            # `suite_name` and must not stand in for the whole suite's
            # "Last run"/pass-rate/trend here either.
            TestRun.suite_name.is_(None),  # type: ignore[union-attr]
        )
        .order_by(TestRun.created_at.desc())  # type: ignore[arg-type]
    ).all():
        test_runs_by_app.setdefault(test_run.application_id, []).append(test_run)

    journey_counts = dict(
        session.exec(
            select(Journey.application_id, func.count())
            .where(
                Journey.application_id.in_(app_ids),  # type: ignore[attr-defined]
                Journey.status == "candidate",
            )
            .group_by(Journey.application_id)  # type: ignore[arg-type]
        ).all()
    )

    app_id_by_journey_id = dict(
        session.exec(
            select(Journey.id, Journey.application_id).where(
                Journey.application_id.in_(app_ids),  # type: ignore[attr-defined]
                Journey.status == "candidate",
            )
        ).all()
    )
    journey_ids = list(app_id_by_journey_id.keys())

    # See `HomeApplicationRead.journeys_with_generation_error`'s own comment —
    # a permanently-failed Journey must count as "done" for the generating
    # gate, not "still pending" forever.
    failed_journey_names_by_app: dict[uuid.UUID, list[str]] = {}
    for app_id, name in session.exec(
        select(Journey.application_id, Journey.name).where(
            Journey.application_id.in_(app_ids),  # type: ignore[attr-defined]
            Journey.status == "candidate",
            Journey.generation_error.is_not(None),  # type: ignore[union-attr]
        )
    ).all():
        failed_journey_names_by_app.setdefault(app_id, []).append(name)

    scenario_counts: dict[uuid.UUID, int] = {}
    scenario_journeys_covered: dict[uuid.UUID, int] = {}
    suite_counts: dict[uuid.UUID, int] = {}
    test_case_counts: dict[uuid.UUID, int] = {}
    suites_generating_counts: dict[uuid.UUID, int] = {}
    if journey_ids:
        for journey_id, count in session.exec(
            select(Scenario.journey_id, func.count())
            .where(
                Scenario.journey_id.in_(journey_ids),  # type: ignore[attr-defined]
                Scenario.current.is_(True),  # type: ignore[attr-defined]
            )
            .group_by(Scenario.journey_id)  # type: ignore[arg-type]
        ).all():
            app_id = app_id_by_journey_id[journey_id]
            scenario_counts[app_id] = scenario_counts.get(app_id, 0) + count
            # Grouped by journey_id, so each row here is one Journey that has
            # >=1 current Scenario — same "journeys covered" signal
            # ReviewScenarios.tsx uses to gate its own isComplete.
            scenario_journeys_covered[app_id] = scenario_journeys_covered.get(app_id, 0) + 1
        for journey_id, count in session.exec(
            select(TestSuite.journey_id, func.count())
            .where(
                TestSuite.journey_id.in_(journey_ids),  # type: ignore[attr-defined]
                TestSuite.current.is_(True),  # type: ignore[attr-defined]
            )
            .group_by(TestSuite.journey_id)  # type: ignore[arg-type]
        ).all():
            app_id = app_id_by_journey_id[journey_id]
            suite_counts[app_id] = suite_counts.get(app_id, 0) + count
        for journey_id, count in session.exec(
            select(TestSuite.journey_id, func.count())
            .where(
                TestSuite.journey_id.in_(journey_ids),  # type: ignore[attr-defined]
                TestSuite.current.is_(True),  # type: ignore[attr-defined]
                TestSuite.status == "generating",
            )
            .group_by(TestSuite.journey_id)  # type: ignore[arg-type]
        ).all():
            app_id = app_id_by_journey_id[journey_id]
            suites_generating_counts[app_id] = suites_generating_counts.get(app_id, 0) + count
        for journey_id, count in session.exec(
            select(TestSuite.journey_id, func.count(TestAsset.id))  # type: ignore[arg-type]
            .join(TestAsset, TestAsset.test_suite_id == TestSuite.id)  # type: ignore[arg-type]
            .where(
                TestSuite.journey_id.in_(journey_ids),  # type: ignore[attr-defined]
                TestSuite.current.is_(True),  # type: ignore[attr-defined]
                TestAsset.current.is_(True),  # type: ignore[attr-defined]
            )
            .group_by(TestSuite.journey_id)  # type: ignore[arg-type]
        ).all():
            app_id = app_id_by_journey_id[journey_id]
            test_case_counts[app_id] = test_case_counts.get(app_id, 0) + count

    result = []
    for application in applications:
        discovery_run = latest_run_by_app.get(application.id)
        # `[FIXED]` An Application with zero `DiscoveryRun` rows is
        # impossible through the normal app flow (`start_discovery_run`
        # always creates one at Application-creation time) but a real state
        # after direct DB intervention (e.g. clearing a run for a manual
        # re-test) — the old `assert` crashed this whole endpoint, taking
        # down every application's dashboard card over one app's edge-case
        # state. Same "degrade this one badge, don't take down the whole
        # dashboard" principle this function already applies to a Temporal
        # hiccup above — skip just this application instead. Not applicable
        # to an Application created with `discovery_required=false`, which
        # legitimately never has a crawler run.
        if discovery_run is None and application.discovery_required:
            continue
        base = _to_application_read(session, application, discovery_run)
        base.domain_approved = url_is_approved(application.url, domains)
        runs = test_runs_by_app.get(application.id, [])
        last_test_run = runs[0] if runs else None
        last_test_run_pass_rate = (
            last_test_run.passed_count / last_test_run.total_count
            if last_test_run and last_test_run.total_count
            else None
        )
        # `runs` is newest first, Full Suite only.
        # ponytail: two queries per application (results + flaky history),
        # fine at current application counts — a fuller version would batch
        # them across `app_ids` like the counts above.
        last_completed_run = next((r for r in runs if r.status == "completed"), None)
        result.append(
            HomeApplicationRead(
                **base.model_dump(),
                last_test_run_flaky_count=(
                    _flaky_count_for_run(session, last_completed_run) if last_completed_run else 0
                ),
                journey_count=journey_counts.get(application.id, 0),
                scenario_count=scenario_counts.get(application.id, 0),
                scenario_journeys_covered=scenario_journeys_covered.get(application.id, 0),
                journeys_with_generation_error=len(
                    failed_journey_names_by_app.get(application.id, [])
                ),
                failed_journey_names=failed_journey_names_by_app.get(application.id, []),
                suite_count=suite_counts.get(application.id, 0),
                test_case_count=test_case_counts.get(application.id, 0),
                suites_generating_count=suites_generating_counts.get(application.id, 0),
                last_test_run_status=last_test_run.status if last_test_run else None,
                last_test_run_created_at=last_test_run.created_at if last_test_run else None,
                last_test_run_pass_rate=last_test_run_pass_rate,
                last_test_run_passed_count=last_test_run.passed_count if last_test_run else None,
                last_test_run_failed_count=last_test_run.failed_count if last_test_run else None,
                last_test_run_health=_health_tier(last_test_run_pass_rate),
                test_run_count=len(runs),
                recent_pass_rates=[
                    (r.passed_count / r.total_count) if r.total_count else None
                    for r in reversed(runs[:8])
                ],
                last_discovery_started_at=(
                    discovery_run.created_at
                    if discovery_run and discovery_run.status == "complete"
                    else None
                ),
                live_exploration_generating=(
                    str(application.external_id) in live_exploration_generating_ids
                ),
            )
        )
    return result


class GlobalStatsRead(BaseModel):
    # Global overview's two remaining prototype sidebar cards ("Avg run
    # duration", "Self-healed locators") — org-wide, not per-application, so
    # they don't fit HomeApplicationRead's per-row shape and get their own
    # endpoint instead.
    avg_run_duration_ms: float | None
    run_count: int
    self_healed_count: int
    self_healed_since: datetime


@app.get("/overview-stats", response_model=GlobalStatsRead)
def get_overview_stats(
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> GlobalStatsRead:
    since = datetime.now(UTC) - timedelta(days=7)
    app_ids = session.exec(
        select(Application.id).where(
            Application.organization_id == organization_id,
            Application.deleted_at.is_(None),  # type: ignore[attr-defined]
            visibility_clause(user),
            workspace_clause(workspace),
        )
    ).all()
    if not app_ids:
        return GlobalStatsRead(avg_run_duration_ms=None, run_count=0, self_healed_count=0, self_healed_since=since)

    # Same trigger-name exclusion get_home's own TestRun query uses — a
    # self-heal verification run is never a real, user-visible run.
    runs = session.exec(
        select(TestRun.started_at, TestRun.completed_at).where(
            TestRun.application_id.in_(app_ids),  # type: ignore[attr-defined]
            TestRun.status == "completed",
            TestRun.started_at.is_not(None),  # type: ignore[union-attr]
            TestRun.completed_at.is_not(None),  # type: ignore[union-attr]
            TestRun.triggered_by_name.is_distinct_from(_INTERNAL_VERIFICATION_TRIGGER_NAME),  # type: ignore[union-attr]
        )
    ).all()
    durations_ms = [
        (completed - started).total_seconds() * 1000 for started, completed in runs if started and completed
    ]
    avg_run_duration_ms = sum(durations_ms) / len(durations_ms) if durations_ms else None

    self_healed_count = session.exec(
        select(func.count(TestResult.id))  # type: ignore[arg-type]
        .join(TestRun, TestResult.test_run_id == TestRun.id)  # type: ignore[arg-type]
        .where(
            TestRun.application_id.in_(app_ids),  # type: ignore[attr-defined]
            TestResult.healed_test_asset_id.is_not(None),  # type: ignore[union-attr]
            TestResult.completed_at >= since,  # type: ignore[operator]
        )
    ).one()

    return GlobalStatsRead(
        avg_run_duration_ms=avg_run_duration_ms,
        run_count=len(durations_ms),
        self_healed_count=self_healed_count,
        self_healed_since=since,
    )


def _require_crawler_discovery(session: Session, application: Application) -> None:
    """Pause/Resume Discovery drive the classic crawler. An app Explorer
    discovers (every app started since Explorer replaced discovery) is paused
    and resumed from Explorer itself — resuming here would start the crawler."""
    if session.exec(
        select(ExplorerRun.id).where(
            ExplorerRun.application_id == application.id,
            col(ExplorerRun.prompt).is_(None),  # authoring isn't the app's discovery
        )
    ).first() is not None:
        raise HTTPException(
            status_code=409,
            detail="Explorer explores this application: pause or resume it from the Explorer tab.",
        )


@app.post("/applications/{external_id}/pause-discovery", response_model=ApplicationRead)
async def pause_discovery(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> ApplicationRead:
    """Story 2.17 Task 1 (AC 1)."""
    application = _get_org_application(session, organization_id, external_id)
    _require_discovery(application)
    _require_crawler_discovery(session, application)
    discovery_run = _latest_discovery_run(session, application.id)
    if discovery_run is None or discovery_run.status != "running":
        raise HTTPException(status_code=409, detail="explore run is not running")
    discovery_run = await pause_discovery_run(session, discovery_run)
    return _to_application_read(session, application, discovery_run)


# `start_discovery_run` only checks `has_pollers` before starting (same
# staleness-window gap `generation-status` closes for generation) — a worker
# that crashes right after leaves `discovery_status="running"` with nothing
# to explain why it's never going to move. Only meaningful while running;
# any other status already has its own terminal reason.
@app.get("/applications/{external_id}/discovery-status")
async def discovery_status(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> dict[str, bool | int]:
    application = _get_org_application(session, organization_id, external_id)
    discovery_run = _latest_discovery_run(session, application.id)
    if discovery_run is None or discovery_run.status != "running":
        return {"available": True, "retry_count": 0}
    client = await get_temporal_client()
    available = await has_pollers(client, DISCOVERY_TASK_QUEUE)

    # DISC-001 is the "Temporal restarted this run after a crash" diagnostic
    # (activities.py's `is_temporal_retry` branch) — already written to the
    # DB, previously only surfaced after the fact in the coverage report.
    # Reusing that same row here is what lets the polling UI tell the user
    # "recovered from a worker restart" live instead of silently retrying.
    from domain import DiscoveryError

    last_retry = session.exec(
        select(DiscoveryError)
        .where(
            DiscoveryError.discovery_run_id == discovery_run.id,
            DiscoveryError.error_code == "DISC-001",
        )
        .order_by(DiscoveryError.created_at.desc())  # type: ignore[attr-defined]
        .limit(1)
    ).first()
    return {"available": available, "retry_count": last_retry.retry_count if last_retry else 0}


@app.patch("/applications/{external_id}", response_model=ApplicationRead)
def rename_application(
    external_id: uuid.UUID,
    payload: ApplicationRenamePayload,
    session: SessionDep,
    admin: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> ApplicationRead:
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    if application.name != payload.name:
        record_activity(
            session,
            admin,
            "settings",
            f"Renamed application {application.name} to {payload.name}",
            application=application,
        )
    application.name = payload.name
    session.add(application)
    session.commit()
    discovery_run = _latest_discovery_run(session, application.id)
    assert discovery_run is not None or not application.discovery_required
    return _to_application_read(session, application, discovery_run)


@app.patch("/applications/{external_id}/credentials", response_model=ApplicationRead)
def update_application_credentials(
    external_id: uuid.UUID,
    payload: ApplicationCredentialsUpdatePayload,
    session: SessionDep,
    user: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> ApplicationRead:
    """Rotates a standard_login Application's stored credential in place —
    overwrites the same Vault path (secret_ref never changes) rather than
    minting a new one, no login validation before saving. sso_session_reuse
    apps aren't supported here (a session_state blob, not a username/
    password, isn't what this form collects)."""
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    if application.auth_method not in ("standard_login", "none"):
        raise HTTPException(
            status_code=422, detail="credential update is only supported for standard_login"
        )
    creds: dict[str, str | bool | None] = {"username": payload.username, "password": payload.password}
    if payload.mfa_enabled:
        creds["mfa_enabled"] = True
        creds["totp_seed"] = payload.totp_seed
    VaultSecretsClient().update(SecretRef(path=application.secret_ref), json.dumps(creds).encode())
    if application.auth_method == "none":
        # Saving a login means the app has one now.
        application.auth_method, application.requires_login = "standard_login", True
        session.add(application)
    # Never the values — only that they changed.
    record_activity(
        session, user, "settings", f"Updated login credentials for {application.name}", application=application
    )
    session.commit()
    discovery_run = _latest_discovery_run(session, application.id)
    assert discovery_run is not None or not application.discovery_required
    return _to_application_read(session, application, discovery_run)


class CredentialListEntry(BaseModel):
    application_id: uuid.UUID
    application_name: str
    environment: str
    username: str
    has_password: bool
    requires_login: bool = True


class RequiresLoginPayload(BaseModel):
    requires_login: bool


@app.patch("/applications/{external_id}/requires-login", response_model=ApplicationRead)
def update_requires_login(
    external_id: uuid.UUID,
    payload: RequiresLoginPayload,
    session: SessionDep,
    admin: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> ApplicationRead:
    """Settings' "Requires sign-in" switch, the same choice as the Add
    application form's: off makes the app `auth_method="none"` (discovery,
    Explorer and test runs open it directly; its saved login is replaced by
    the empty session every "none" app holds). On needs a username and
    password, saved with "Add credentials", which turns sign-in on itself."""
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    if application.auth_method not in ("standard_login", "none"):
        raise HTTPException(status_code=422, detail="Only username-and-password apps have this switch")
    if payload.requires_login and application.auth_method == "none":
        raise HTTPException(
            status_code=422,
            detail="Add this application's username and password below to turn sign-in on.",
        )
    if not payload.requires_login and application.auth_method != "none":
        VaultSecretsClient().update(
            SecretRef(path=application.secret_ref), b'{"cookies": [], "origins": []}'
        )
        application.auth_method = "none"
    if application.requires_login != payload.requires_login:
        record_activity(
            session,
            admin,
            "settings",
            f"Turned sign-in {'on' if payload.requires_login else 'off'} for {application.name}",
            application=application,
        )
    application.requires_login = payload.requires_login
    session.add(application)
    session.commit()
    discovery_run = _latest_discovery_run(session, application.id)
    return _to_application_read(session, application, discovery_run)


# Vantage V2 Settings' cross-application "Saved credentials" table.
# `Application` stores only `secret_ref` (an opaque Vault path) — username
# lives inside the encrypted blob too, same as password — so listing even
# just usernames means resolving every standard_login Application's secret.
# The password itself never rides along here, only whether one is set;
# `reveal_credential` below is the one place that returns it, on demand.
@app.get("/credentials", response_model=list[CredentialListEntry])
def list_credentials(
    session: SessionDep,
    user: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
    workspace: ActiveWorkspaceDep,
) -> list[CredentialListEntry]:
    # Only the applications this user administers (an app admin, a team admin of
    # its team, or a super admin) — the same people who may reveal the password.
    applications = session.exec(
        select(Application)
        .where(
            Application.organization_id == organization_id,
            Application.deleted_at.is_(None),  # type: ignore[attr-defined]
            col(Application.auth_method).in_(("standard_login", "none")),
            admin_clause(user),
            workspace_clause(workspace),
        )
        .order_by(Application.created_at.desc())  # type: ignore[arg-type]
    ).all()
    result = []
    for application in applications:
        try:
            creds = json.loads(VaultSecretsClient().resolve(SecretRef(path=application.secret_ref)))
        except hvac.exceptions.VaultError:
            # One application's secret being unresolvable (e.g. a dev-mode
            # Vault wiped on restart) must not 500 the whole list — every
            # other application's credentials are still valid and worth
            # showing.
            continue
        result.append(
            CredentialListEntry(
                application_id=application.external_id,
                application_name=application.name,
                environment=application.environment,
                username=creds.get("username", ""),
                has_password=bool(creds.get("password")),
                requires_login=application.auth_method != "none",
            )
        )
    return result


class CredentialReveal(BaseModel):
    password: str


@app.post("/credentials/{external_id}/reveal", response_model=CredentialReveal)
def reveal_credential(
    external_id: uuid.UUID,
    session: SessionDep,
    admin: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> CredentialReveal:
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    if application.auth_method != "standard_login":
        raise HTTPException(status_code=422, detail="credential reveal is only supported for standard_login")
    creds = json.loads(VaultSecretsClient().resolve(SecretRef(path=application.secret_ref)))
    record_activity(
        session, admin, "settings", f"Viewed the saved password for {application.name}", application=application
    )
    session.commit()
    return CredentialReveal(password=creds.get("password", ""))


class CredentialVerifyResult(BaseModel):
    reachable: bool
    detail: str | None = None


# Same lightweight Base-URL reachability check as the Add-application
# wizard's "Test connection" (`_check_reachable`) — a real login-credential
# verification would need discovery-worker browser automation, which is a
# separately-scoped, bigger piece of work (not this pass).
@app.post("/credentials/{external_id}/verify", response_model=CredentialVerifyResult)
async def verify_credential(
    external_id: uuid.UUID,
    session: SessionDep,
    _admin: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> CredentialVerifyResult:
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        try:
            await _check_reachable(client, application.url)
        except HTTPException as exc:
            return CredentialVerifyResult(reachable=False, detail=str(exc.detail))
    return CredentialVerifyResult(reachable=True)


@app.delete("/applications/{external_id}", status_code=204)
async def delete_application(
    external_id: uuid.UUID,
    session: SessionDep,
    admin: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> None:
    """Soft delete only (AD-15 disclosed scope) — child rows (discovery_run,
    journey, page, ...) and the Vault secret are deliberately left behind;
    nothing purges them yet. Blocked while discovery is running so a live
    crawler doesn't keep writing rows for an application that just
    disappeared from Home.

    Schedules feature: also pauses every live Temporal Schedule for this
    Application, so no future scheduled occurrence gets created. Best
    effort — a soft-delete must never be blocked by Temporal being
    unreachable, and `check_schedule_gate_activity`'s own
    Application-active check is the backstop that makes a missed pause
    harmless (see that activity's docstring). In-progress executions this
    schedule already fired are deliberately NOT cancelled."""
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    discovery_run = _latest_discovery_run(session, application.id)
    if discovery_run is not None and discovery_run.status == "running":
        raise HTTPException(status_code=409, detail="explore run is still in progress")
    application.deleted_at = datetime.now(UTC)
    session.add(application)
    record_activity(
        session, admin, "settings", f"Deleted application {application.name}", application=application
    )

    schedules = session.exec(
        select(Schedule).where(
            Schedule.application_id == application.id,
            Schedule.deleted_at.is_(None),  # type: ignore[attr-defined]
        )
    ).all()
    if schedules:
        try:
            client = await get_temporal_client()
            for schedule in schedules:
                try:
                    await client.get_schedule_handle(schedule.temporal_schedule_id).pause(
                        note="application deleted"
                    )
                    schedule.enabled = False
                    session.add(schedule)
                except RPCError as exc:
                    if exc.status != RPCStatusCode.NOT_FOUND:
                        logger.warning(
                            "could not pause Temporal schedule %s during application delete",
                            schedule.temporal_schedule_id,
                        )
        except RuntimeError:
            logger.warning(
                "Temporal unreachable during application delete — schedules left unpaused; "
                "the fire-time gate will skip them via the Application-active check"
            )

    session.commit()


@app.post(
    "/applications/{external_id}/resume-discovery", response_model=ApplicationRead, status_code=201
)
async def resume_discovery(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> ApplicationRead:
    """Story 2.17 Task 2 (AC 2/3): starts a fresh `DiscoveryRun` — see
    `api.discovery.resume_discovery_run`'s own docstring for why that's the
    whole mechanism."""
    application = _get_org_application(session, organization_id, external_id)
    _require_discovery(application)
    _require_crawler_discovery(session, application)
    discovery_run = _latest_discovery_run(session, application.id)
    if discovery_run is None or discovery_run.status != "paused":
        raise HTTPException(status_code=409, detail="explore run is not paused")
    discovery_run = await resume_discovery_run(session, application)
    return _to_application_read(session, application, discovery_run)


class CaptureRead(BaseModel):
    kind: str
    summary: str
    created_at: datetime


@app.get("/discovery-runs/{external_id}/captures", response_model=list[CaptureRead])
def list_captures(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[CaptureRead]:
    discovery_run = session.exec(
        select(DiscoveryRun).where(DiscoveryRun.external_id == external_id)
    ).first()
    application = session.get(Application, discovery_run.application_id) if discovery_run else None
    require_application(session, application, organization_id, "explore run not found")

    # There is no single "capture" table (Story 2.2 rework, no generic
    # Evidence) — the live feed is a union across the typed capture tables,
    # ordered by created_at across all of them, not any one table's own feed.
    pages = session.exec(select(Page).where(Page.discovery_run_id == discovery_run.id)).all()
    actions = session.exec(select(Action).where(Action.discovery_run_id == discovery_run.id)).all()
    api_calls = session.exec(
        select(ApiEndpoint).where(ApiEndpoint.discovery_run_id == discovery_run.id)
    ).all()

    captures = (
        [
            CaptureRead(kind="page", summary=f"{p.title} ({p.url})", created_at=p.created_at)
            for p in pages
        ]
        + [
            CaptureRead(kind="action", summary=a.description, created_at=a.created_at)
            for a in actions
        ]
        + [
            CaptureRead(kind="api_call", summary=f"{e.method} {e.path}", created_at=e.created_at)
            for e in api_calls
        ]
    )
    captures.sort(key=lambda c: c.created_at, reverse=True)

    # Self-explanatory terminal marker: the workflow keeps running past this
    # point (Story 2.5's model builder, formerly 2.6's inference), so without
    # this the feed just goes quiet with no signal that crawling itself is
    # actually done.
    if discovery_run.status == "complete":
        completed_at = captures[0].created_at if captures else discovery_run.created_at
        # Story 2.22 AC 2: "Complete" never travels alone — the counts
        # already computed above ride along in the same summary line rather
        # than a bare status word (AD-15: sampling, not exhaustive coverage).
        captures.insert(
            0,
            CaptureRead(
                kind="status",
                summary=(
                    f"Crawling complete — {len(pages)} pages, {len(actions)} actions, "
                    f"{len(api_calls)} API calls reached. See the coverage report for "
                    "blocked/skipped/unreached/errored detail."
                ),
                created_at=completed_at,
            ),
        )

    return captures[:50]


@app.get("/discovery-runs/{external_id}/report")
def get_discovery_report(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> dict:
    """Story 2.22 AC 5: the structured coverage/diagnostics report, queryable
    independent of any screen — no `[GAP]` UI exists for this yet (Task 4's
    own disclosed scope), so this is the whole surface for now."""
    discovery_run = session.exec(
        select(DiscoveryRun).where(DiscoveryRun.external_id == external_id)
    ).first()
    application = session.get(Application, discovery_run.application_id) if discovery_run else None
    require_application(session, application, organization_id, "explore run not found")
    return build_coverage_report(session, discovery_run)


# --- Discover Journeys (Story 3.1) + Rename/Delete (Story 3.4) ---
# No confidence/risk/importance field appears on either read model below —
# UX-DR21 is a hard, repeatedly-reaffirmed product constraint, not a style
# choice to "helpfully" add to later (see story 3.1's Dev Notes).


class JourneyRead(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    step_count: int
    # Set when ScenarioGenerationActivity caught its own failure instead of
    # leaving this Journey stuck at 0 Scenarios forever with no explanation
    # — see Journey.generation_error's own docstring. None means either
    # generation hasn't run yet or it succeeded.
    generation_error: str | None = None


class JourneyStepRead(BaseModel):
    step_order: int
    stage_label: str
    route: str
    method: str
    screenshot_url: str | None = None


class JourneyRenamePayload(BaseModel):
    name: str


def _get_org_journey(
    session: Session, organization_id: uuid.UUID, external_id: uuid.UUID
) -> Journey:
    journey = session.exec(select(Journey).where(Journey.external_id == external_id)).first()
    application = session.get(Application, journey.application_id) if journey else None
    require_application(session, application, organization_id, "journey not found")
    return journey


def _journey_step_route_and_method(
    step: JourneyStep,
    pages: dict[uuid.UUID, Page],
    forms: dict[uuid.UUID, Form],
    api_endpoints: dict[uuid.UUID, ApiEndpoint],
    components: dict[uuid.UUID, Component],
) -> tuple[str, str]:
    # Exactly one of these is set per row (DB CHECK constraint) — every real
    # `JourneyStep` today only ever sets `page_id` (Story 2.6's
    # InferenceActivity), but the schema allows all four typed targets, so
    # this resolves all of them rather than assuming page-only.
    if step.page_id is not None:
        return pages[step.page_id].url, "GET"
    if step.form_id is not None:
        form = forms[step.form_id]
        return form.action_url, form.method
    if step.api_endpoint_id is not None:
        endpoint = api_endpoints[step.api_endpoint_id]
        return endpoint.path, endpoint.method
    assert step.component_id is not None
    component = components[step.component_id]
    return pages[component.page_id].url, "GET"


# Journeys are created in navigation-cluster/batch order (InferenceActivity),
# not app-flow order, so display order sorts by when each journey's entry
# step's target was first discovered by the crawl instead — that puts login
# (visited first) ahead of the modules behind it. Shared by list_journeys and
# list_scenarios so both screens agree on the same order.
def _order_journeys_by_app_flow(session: Session, journeys: list[Journey]) -> list[Journey]:
    if not journeys:
        return journeys
    entry_steps = {
        s.journey_id: s
        for s in session.exec(
            select(JourneyStep).where(
                JourneyStep.journey_id.in_([j.id for j in journeys]),  # type: ignore[attr-defined]
                JourneyStep.step_order == 1,
            )
        ).all()
    }
    component_ids = {s.component_id for s in entry_steps.values() if s.component_id}
    components = {
        c.id: c
        for c in (
            session.exec(
                select(Component).where(Component.id.in_(component_ids))  # type: ignore[attr-defined]
            ).all()
            if component_ids
            else []
        )
    }
    page_ids = {s.page_id for s in entry_steps.values() if s.page_id} | {
        c.page_id for c in components.values()
    }
    form_ids = {s.form_id for s in entry_steps.values() if s.form_id}
    api_endpoint_ids = {s.api_endpoint_id for s in entry_steps.values() if s.api_endpoint_id}
    pages = {
        p.id: p
        for p in (
            session.exec(select(Page).where(Page.id.in_(page_ids))).all()  # type: ignore[attr-defined]
            if page_ids
            else []
        )
    }
    forms = {
        f.id: f
        for f in (
            session.exec(select(Form).where(Form.id.in_(form_ids))).all()  # type: ignore[attr-defined]
            if form_ids
            else []
        )
    }
    api_endpoints = {
        e.id: e
        for e in (
            session.exec(
                select(ApiEndpoint).where(
                    ApiEndpoint.id.in_(api_endpoint_ids)  # type: ignore[attr-defined]
                )
            ).all()
            if api_endpoint_ids
            else []
        )
    }

    def _entry_discovered_at(journey: Journey) -> datetime:
        step = entry_steps.get(journey.id)
        if step is None:
            return journey.created_at
        target = (
            pages.get(step.page_id)
            if step.page_id
            else forms.get(step.form_id)
            if step.form_id
            else api_endpoints.get(step.api_endpoint_id)
            if step.api_endpoint_id
            else pages.get(components[step.component_id].page_id)
            if step.component_id and step.component_id in components
            else None
        )
        return target.created_at if target is not None else journey.created_at

    return sorted(journeys, key=_entry_discovered_at)


@app.get("/applications/{external_id}/journeys", response_model=list[JourneyRead])
def list_journeys(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[JourneyRead]:
    application = _get_org_application(session, organization_id, external_id)
    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()
    step_counts: dict[uuid.UUID, int] = {}
    if journeys:
        step_counts = dict(
            session.exec(
                select(JourneyStep.journey_id, func.count())
                .where(JourneyStep.journey_id.in_([j.id for j in journeys]))  # type: ignore[attr-defined]
                .group_by(JourneyStep.journey_id)  # type: ignore[arg-type]
            ).all()
        )

    journeys = _order_journeys_by_app_flow(session, journeys)

    return [
        JourneyRead(
            id=j.external_id,
            name=j.name,
            description=j.description,
            step_count=step_counts.get(j.id, 0),
            generation_error=j.generation_error,
        )
        for j in journeys
    ]


@app.get("/journeys/{external_id}/steps", response_model=list[JourneyStepRead])
def list_journey_steps(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[JourneyStepRead]:
    journey = _get_org_journey(session, organization_id, external_id)
    steps = session.exec(
        select(JourneyStep)
        .where(JourneyStep.journey_id == journey.id)
        .order_by(JourneyStep.step_order)  # type: ignore[arg-type]
    ).all()

    component_ids = {s.component_id for s in steps if s.component_id}
    components = {
        c.id: c
        for c in (
            session.exec(
                select(Component).where(Component.id.in_(component_ids))  # type: ignore[attr-defined]
            ).all()
            if component_ids
            else []
        )
    }
    page_ids = {s.page_id for s in steps if s.page_id} | {c.page_id for c in components.values()}
    form_ids = {s.form_id for s in steps if s.form_id}
    api_endpoint_ids = {s.api_endpoint_id for s in steps if s.api_endpoint_id}

    pages = {
        p.id: p
        for p in (
            session.exec(select(Page).where(Page.id.in_(page_ids))).all()  # type: ignore[attr-defined]
            if page_ids
            else []
        )
    }
    forms = {
        f.id: f
        for f in (
            session.exec(select(Form).where(Form.id.in_(form_ids))).all()  # type: ignore[attr-defined]
            if form_ids
            else []
        )
    }
    api_endpoints = {
        e.id: e
        for e in (
            session.exec(
                select(ApiEndpoint).where(
                    ApiEndpoint.id.in_(api_endpoint_ids)  # type: ignore[attr-defined]
                )
            ).all()
            if api_endpoint_ids
            else []
        )
    }

    result = []
    for step in steps:
        route, method = _journey_step_route_and_method(
            step, pages, forms, api_endpoints, components
        )
        result.append(
            JourneyStepRead(
                step_order=step.step_order, stage_label=step.stage_label, route=route, method=method
            )
        )

    # Only the final step gets a screenshot (product decision — not every
    # step, just the journey's end state). Form/API-endpoint steps have no
    # associated Page, so no screenshot is available for those.
    #
    # `[FIXED journey-screenshot]` Used to always use the last step's page
    # regardless of whether it actually rendered.
    #
    # `[FIXED screenshot-content-score]` `page_settled` alone is a coarse
    # boolean — a page can settle (network quiet, DOM stable) and still
    # screenshot as visually near-empty, a loading skeleton, or a
    # partially-rendered state. Pick whichever candidate Page has the
    # highest deterministic Screenshot Content Score instead (no LLM/vision
    # model — see `discovery_worker.screenshot_quality`'s own docstring for
    # what it actually measures and why a legitimate empty-state page like
    # "No users found." still scores well above a genuinely blank one).
    # Falls back to the original page_settled-based pick only for Pages
    # captured before this field existed (`content_score is None` for all
    # of them) — never worse than today's behaviour for old data.
    def _step_page(step: JourneyStep) -> Page | None:
        if step.page_id:
            return pages.get(step.page_id)
        if step.component_id:
            component = components.get(step.component_id)
            return pages.get(component.page_id) if component else None
        return None

    # `[FIXED]` Searching every step for the single highest-scoring page let
    # a generic-but-legitimately-real page (most often `Home` — a real nav
    # DOM and heading, but no dashboard widgets, so it still scores
    # respectably) win over the journey's own destination page far too
    # often — technically not blank, but not representative of what the
    # journey actually demonstrates either. Prefer the journey's actual end
    # state (`candidates[0]` — see call site's `reversed(steps)`); only
    # fall back to an earlier step's page when the end state's own capture
    # scored too low to be worth showing (e.g. captured before its data
    # finished loading).
    _MIN_USABLE_SCREENSHOT_SCORE = 0.3

    def _best_screenshot_page(candidates: list[Page]) -> Page | None:
        if not candidates:
            return None
        end_state = candidates[0]
        if end_state.content_score is not None and end_state.content_score >= _MIN_USABLE_SCREENSHOT_SCORE:
            return end_state
        scored = [p for p in candidates if p.content_score is not None]
        if scored:
            return max(scored, key=lambda p: p.content_score)  # type: ignore[return-value,arg-type]
        return next((p for p in candidates if p.page_settled), end_state)

    if result:
        candidates = [
            p
            for p in (_step_page(s) for s in reversed(steps))
            if p is not None and p.object_storage_key
        ]
        chosen = _best_screenshot_page(candidates)
        if chosen is not None and chosen.object_storage_key:
            result[-1].screenshot_url = ObjectStore().presigned_get_url(
                chosen.object_storage_key,
                response_content_type="image/png",
                filename="screenshot.png",
            )

    return result


@app.patch("/journeys/{external_id}", response_model=JourneyRead)
def rename_journey(
    external_id: uuid.UUID,
    payload: JourneyRenamePayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> JourneyRead:
    journey = _get_org_journey(session, organization_id, external_id)
    if journey.status != "candidate":
        raise HTTPException(status_code=409, detail="journey already deleted")
    journey.name = payload.name
    session.add(journey)
    session.commit()
    session.refresh(journey)
    step_count = session.exec(
        select(func.count()).select_from(JourneyStep).where(JourneyStep.journey_id == journey.id)
    ).one()
    return JourneyRead(
        id=journey.external_id,
        name=journey.name,
        description=journey.description,
        step_count=step_count,
        generation_error=journey.generation_error,
    )


@app.delete("/journeys/{external_id}", status_code=204)
def delete_journey(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> None:
    journey = _get_org_journey(session, organization_id, external_id)
    if journey.status != "candidate":
        raise HTTPException(status_code=409, detail="journey already deleted")
    journey.status = "deleted"
    session.add(journey)
    session.commit()


# --- Test Data Pool (Story 2.20) ---
# `[GAP — needs UX pass]` No screen for this exists in the current 6-screen
# IA (DESIGN.md/EXPERIENCE.md) — this is backend + API only, independently
# useful on its own (seed via API, or by answering a Blocked Frontier item
# once Story 2.15 lands), same disclosed scope as Story 2.17/2.22's UI halves.
#
# `_POOL_WILDCARD_ROUTE_FAMILY`: Story 2.15's `aggregation_key` is (field
# name, input type, route family) — but a user seeding data before a crawl
# has ever run has no route family to give, and a value like "Policy Number"
# is usually meant to apply everywhere, not to one specific route. Rather
# than force a route family at seed time, entries are keyed under this
# wildcard by default; the Data Resolver (Story 2.13) tries the candidate's
# real route family first, then falls back to the wildcard. Still the same
# shared `aggregation_key` function either way — this is a choice of what
# value to pass for `route_family`, not a second normalizer.
_POOL_WILDCARD_ROUTE_FAMILY = "*"


class TestDataEntryCreate(BaseModel):
    label: str
    field_name: str
    input_type: str = "text"
    route_family: str = _POOL_WILDCARD_ROUTE_FAMILY
    value: str
    is_sensitive: bool = False


class TestDataEntryUpdate(BaseModel):
    label: str | None = None
    value: str | None = None
    is_sensitive: bool | None = None


class TestDataEntryRead(BaseModel):
    id: uuid.UUID
    label: str
    normalized_key: str
    is_sensitive: bool
    # AC 6: never the raw value for a sensitive entry, in any API response.
    value: str | None


def _mask(entry: TestDataEntry) -> str | None:
    if entry.is_sensitive:
        return None
    return entry.value


def _get_org_test_data_entry(
    session: Session, organization_id: uuid.UUID, external_id: uuid.UUID
) -> TestDataEntry:
    entry = session.exec(
        select(TestDataEntry).where(TestDataEntry.external_id == external_id)
    ).first()
    application = session.get(Application, entry.application_id) if entry else None
    require_application(session, application, organization_id, "test data entry not found")
    return entry


@app.get("/applications/{external_id}/test-data", response_model=list[TestDataEntryRead])
def list_test_data_entries(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[TestDataEntryRead]:
    application = _get_org_application(session, organization_id, external_id)
    entries = session.exec(
        select(TestDataEntry).where(TestDataEntry.application_id == application.id)
    ).all()
    return [
        TestDataEntryRead(
            id=e.external_id,
            label=e.label,
            normalized_key=e.normalized_key,
            is_sensitive=e.is_sensitive,
            value=_mask(e),
        )
        for e in entries
    ]


@app.post(
    "/applications/{external_id}/test-data", response_model=TestDataEntryRead, status_code=201
)
def create_test_data_entry(
    external_id: uuid.UUID,
    payload: TestDataEntryCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> TestDataEntryRead:
    application = _get_org_application(session, organization_id, external_id)
    normalized_key = aggregation_key(payload.field_name, payload.input_type, payload.route_family)

    value: str | None = payload.value
    secret_ref: str | None = None
    if payload.is_sensitive:
        # AC 6: held via the existing Vault-backed client, not plain Postgres
        # storage — mirrors Application.secret_ref (create_application above).
        secret_ref = VaultSecretsClient().store(organization_id, payload.value.encode()).path
        value = None

    entry = TestDataEntry(
        application_id=application.id,
        label=payload.label,
        normalized_key=normalized_key,
        value=value,
        secret_ref=secret_ref,
        is_sensitive=payload.is_sensitive,
    )
    session.add(entry)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="a test data entry for this field already exists"
        ) from None
    session.refresh(entry)
    return TestDataEntryRead(
        id=entry.external_id,
        label=entry.label,
        normalized_key=entry.normalized_key,
        is_sensitive=entry.is_sensitive,
        value=_mask(entry),
    )


@app.patch("/test-data/{external_id}", response_model=TestDataEntryRead)
def update_test_data_entry(
    external_id: uuid.UUID,
    payload: TestDataEntryUpdate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> TestDataEntryRead:
    entry = _get_org_test_data_entry(session, organization_id, external_id)
    if payload.label is not None:
        entry.label = payload.label
    is_sensitive = payload.is_sensitive if payload.is_sensitive is not None else entry.is_sensitive
    if payload.value is not None:
        if is_sensitive:
            # `organization_id` here is already confirmed (by
            # `_get_org_test_data_entry` above) to be this entry's own
            # Application's org — no need to re-fetch the Application row.
            entry.secret_ref = (
                VaultSecretsClient().store(organization_id, payload.value.encode()).path
            )
            entry.value = None
        else:
            entry.value = payload.value
            entry.secret_ref = None
    entry.is_sensitive = is_sensitive
    entry.updated_at = datetime.now(UTC)
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return TestDataEntryRead(
        id=entry.external_id,
        label=entry.label,
        normalized_key=entry.normalized_key,
        is_sensitive=entry.is_sensitive,
        value=_mask(entry),
    )


@app.delete("/test-data/{external_id}", status_code=204)
def delete_test_data_entry(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> None:
    entry = _get_org_test_data_entry(session, organization_id, external_id)
    session.delete(entry)
    session.commit()


# --- Scenario generation + Review Scenarios (Story 4.1) ---
# `[CORRECTED 2026-07-21]` Scenario generation is button-triggered, not
# automatic at Journey-discovery time — see generate_scenarios below, the
# sole trigger for GenerationWorkflow/ScenarioGenerationActivity.


class ScenarioTestDataFieldRead(BaseModel):
    name: str
    mandatory: bool
    value: str | None


class ScenarioRead(BaseModel):
    id: uuid.UUID
    journey_id: uuid.UUID
    journey_name: str
    # Test Case Number feature: persistent, sequential, per-Application
    # display id — see Scenario.test_case_number's own docstring.
    test_case_number: int
    type: str
    name: str
    steps: list[str]
    expected_result: str
    # Login fields (`domain.login_fields`) are never listed — they come from
    # the Application's settings — so the editor can say so instead.
    test_data: list[ScenarioTestDataFieldRead]
    test_data_complete: bool
    has_login_fields: bool = False


class ScenarioRenamePayload(BaseModel):
    name: str


class ScenarioTestDataUpdatePayload(BaseModel):
    name: str
    value: str


def _to_scenario_read(
    scenario: Scenario, journey_external_id: uuid.UUID, journey_name: str
) -> ScenarioRead:
    return ScenarioRead(
        id=scenario.external_id,
        journey_id=journey_external_id,
        journey_name=journey_name,
        test_case_number=scenario.test_case_number,
        type=scenario.type,
        name=scenario.name,
        steps=scenario.steps,
        expected_result=scenario.expected_result,
        test_data=[
            ScenarioTestDataFieldRead(**field) for field in visible_fields(scenario.test_data)
        ],
        test_data_complete=scenario.test_data_complete(),
        has_login_fields=any(is_login_field(field) for field in scenario.test_data),
    )


def _get_org_scenario(
    session: Session, organization_id: uuid.UUID, external_id: uuid.UUID
) -> tuple[Scenario, Journey]:
    scenario = session.exec(select(Scenario).where(Scenario.external_id == external_id)).first()
    journey = session.get(Journey, scenario.journey_id) if scenario else None
    application = session.get(Application, journey.application_id) if journey else None
    require_application(session, application, organization_id, "scenario not found")
    return scenario, journey


@app.post("/applications/{external_id}/generate-scenarios", status_code=202)
async def generate_scenarios(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> dict[str, int]:
    application = _get_org_application(session, organization_id, external_id)
    _require_discovery(application)
    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()

    client = await get_temporal_client()
    # Starting a workflow succeeds regardless of whether a worker is polling
    # the queue — check up front so a dead generation worker pod surfaces as
    # a real error instead of a silent no-op the frontend can't distinguish
    # from "still generating".
    if not await has_pollers(client, GENERATION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="GENERATION_UNAVAILABLE")
    triggered: list[Journey] = []
    for journey in journeys:
        # Idempotent: skip a Journey that already has Scenarios for its
        # current attempt — Temporal's WorkflowAlreadyStartedError below is
        # the second layer, covering the narrower race where the workflow
        # started but hasn't written its Scenario rows yet.
        already_generated = session.exec(
            select(Scenario).where(
                Scenario.journey_id == journey.id,
                Scenario.generation_run_id == journey.attempt,
            )
        ).first()
        if already_generated is not None:
            continue
        try:
            await client.start_workflow(
                GenerationWorkflow.run,
                str(journey.external_id),
                id=f"generation-{journey.external_id}-{journey.attempt}",
                task_queue=GENERATION_TASK_QUEUE,
                # `already_generated` above is checked, then this call races
                # against any other in-flight trigger for the same Journey/
                # attempt (e.g. a double-submitted "Continue to Scenarios"
                # request) — the default reuse policy lets a second start
                # succeed once the first run has already CLOSED, silently
                # re-running ScenarioGenerationActivity and duplicating every
                # Scenario it wrote. Rejecting outright makes the same-
                # attempt workflow id truly once-only; a genuine retry still
                # works because `journey.attempt` increments into a new id.
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
            triggered.append(journey)
        except WorkflowAlreadyStartedError:
            pass

    _record_generation_started(session, user, application, "scenarios", "Scenario", triggered)
    return {"journeys_triggered": len(triggered)}


def _record_generation_started(
    session: Session,
    user: PlatformUser,
    application: Application,
    category: str,
    what: str,
    journeys: list[Journey],
) -> None:
    """The Activity page derives this row's outcome from these Journeys'
    current state (`api.activity._generation_outcomes`)."""
    if not journeys:
        return
    noun = "journey" if len(journeys) == 1 else "journeys"
    record_activity(
        session,
        user,
        category,
        f"{what} generation started on {application.name} for {len(journeys)} {noun}",
        application=application,
        outcome="running",
        details={
            "journeys": [{"id": str(j.id), "attempt": j.attempt, "name": j.name} for j in journeys]
        },
    )
    session.commit()


@app.get("/applications/{external_id}/scenarios", response_model=list[ScenarioRead])
def list_scenarios(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[ScenarioRead]:
    application = _get_org_application(session, organization_id, external_id)
    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()
    if not journeys:
        return []
    journeys_by_id = {j.id: j for j in journeys}
    scenarios = session.exec(
        select(Scenario).where(
            Scenario.journey_id.in_(journeys_by_id.keys()),  # type: ignore[attr-defined]
            Scenario.current.is_(True),  # type: ignore[attr-defined]
        )
    ).all()

    # Generation order: `test_case_number` is claimed atomically and
    # sequentially per Application at Scenario creation, so sorting by it
    # shows test cases in the order they were actually generated — signin's
    # Journey is discovered (and so generated) first in the common case.
    scenarios = sorted(scenarios, key=lambda s: s.test_case_number)

    return [
        _to_scenario_read(
            s, journeys_by_id[s.journey_id].external_id, journeys_by_id[s.journey_id].name
        )
        for s in scenarios
    ]


@app.patch("/scenarios/{external_id}", response_model=ScenarioRead)
def rename_scenario(
    external_id: uuid.UUID,
    payload: ScenarioRenamePayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> ScenarioRead:
    scenario, journey = _get_org_scenario(session, organization_id, external_id)
    if scenario.name != payload.name:
        record_activity(
            session,
            user,
            "scenarios",
            f"Renamed scenario {scenario.name} to {payload.name}",
            application=session.get(Application, journey.application_id),
        )
    scenario.name = payload.name
    session.add(scenario)
    session.commit()
    session.refresh(scenario)
    return _to_scenario_read(scenario, journey.external_id, journey.name)


@app.delete("/scenarios/{external_id}", status_code=204)
def delete_scenario(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> None:
    scenario, journey = _get_org_scenario(session, organization_id, external_id)
    record_activity(
        session,
        user,
        "scenarios",
        f"Deleted scenario {scenario.name}",
        application=session.get(Application, journey.application_id),
    )
    session.delete(scenario)
    session.commit()


@app.patch("/scenarios/{external_id}/test-data", response_model=ScenarioRead)
def update_scenario_test_data(
    external_id: uuid.UUID,
    payload: ScenarioTestDataUpdatePayload,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> ScenarioRead:
    scenario, journey = _get_org_scenario(session, organization_id, external_id)
    updated_fields = [dict(field) for field in scenario.test_data]
    for field in updated_fields:
        # A login field is the same as unknown here: it isn't the user's to edit.
        if field["name"] == payload.name and not is_login_field(field):
            field["value"] = payload.value
            break
    else:
        raise HTTPException(
            status_code=422, detail=f"unknown test data field {payload.name!r}"
        )
    scenario.test_data = updated_fields
    session.add(scenario)
    session.commit()
    session.refresh(scenario)
    return _to_scenario_read(scenario, journey.external_id, journey.name)


# --- Edit Test Data (Test Suite page) ---
# Regenerates this Scenario's current TestAsset as a targeted AI edit
# against its own existing code (never a blind rewrite — see
# RegenerateTestAssetActivity's own docstring), after its test_data has
# already been saved via `update_scenario_test_data` above. Deterministic
# workflow id (`regenerate-{scenario_id}`) makes this a per-scenario
# singleton: only one regenerate can be in flight per Scenario at a time,
# so there's no separate request_id to mint/track — this same id is both
# started and polled.
#
# A recorded Scenario skips all of that: its fields are its own typed calls,
# so the save is a direct literal swap done inline here
# (`apply_recorded_test_data`) — no AI, no Temporal, and so no dependency on
# the generation worker being up.


class RegenerateTestAssetStatusRead(BaseModel):
    status: str  # running | complete | failed
    test_asset_id: str | None = None
    error_message: str | None = None


def _regenerate_test_asset_workflow_id(scenario_external_id: uuid.UUID) -> str:
    return f"regenerate-{scenario_external_id}"


@app.post("/scenarios/{external_id}/test-data/regenerate", status_code=202)
async def regenerate_test_asset(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> dict[str, bool]:
    scenario, _journey = _get_org_scenario(session, organization_id, external_id)
    if scenario.source == "recorded":
        try:
            apply_recorded_test_data(session, scenario)
        except RecordedFieldsChanged as exc:
            raise HTTPException(
                status_code=409,
                detail="This test's code changed since it was recorded, so its test data "
                "can't be matched to it — edit the code directly.",
            ) from exc
        except RuntimeError as exc:  # supersede_test_asset lost a race (e.g. a heal)
            raise HTTPException(
                status_code=409,
                detail="This test was just updated by something else — reopen it and try again.",
            ) from exc
        return {"started": True}

    client = await get_temporal_client()
    if not await has_pollers(client, GENERATION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="GENERATION_UNAVAILABLE")

    try:
        await client.start_workflow(
            RegenerateTestAssetWorkflow.run,
            RegenerateTestAssetActivityInput(scenario_id=str(external_id)),
            id=_regenerate_test_asset_workflow_id(external_id),
            task_queue=GENERATION_TASK_QUEUE,
        )
    except WorkflowAlreadyStartedError:
        # Already regenerating for this Scenario — the frontend polls the
        # same deterministic-id status endpoint either way, so a duplicate
        # click is a no-op start, not an error.
        pass
    return {"started": True}


@app.get(
    "/scenarios/{external_id}/test-data/regenerate",
    response_model=RegenerateTestAssetStatusRead,
)
async def get_regenerate_test_asset_status(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> RegenerateTestAssetStatusRead:
    scenario, _journey = _get_org_scenario(session, organization_id, external_id)
    if scenario.source == "recorded":
        # Saved synchronously by the POST above — there's nothing to poll.
        current = session.exec(
            select(TestAsset).where(
                TestAsset.scenario_id == scenario.id,
                TestAsset.current.is_(True),  # type: ignore[attr-defined]
            )
        ).one()
        return RegenerateTestAssetStatusRead(
            status="complete", test_asset_id=str(current.external_id)
        )
    client = await get_temporal_client()
    handle = client.get_workflow_handle_for(
        RegenerateTestAssetWorkflow.run, _regenerate_test_asset_workflow_id(external_id)
    )
    try:
        desc = await handle.describe()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="REGENERATE_REQUEST_NOT_FOUND") from exc

    if desc.status == WorkflowExecutionStatus.RUNNING:
        status = await handle.query(RegenerateTestAssetWorkflow.get_status)
        return RegenerateTestAssetStatusRead(status=status.status)

    if desc.status == WorkflowExecutionStatus.COMPLETED:
        result = await handle.result()
        return RegenerateTestAssetStatusRead(
            status=result.status,
            test_asset_id=result.test_asset_id,
            error_message=result.error_message,
        )

    return RegenerateTestAssetStatusRead(
        status="failed",
        error_message=f"the request did not finish normally (workflow status: {desc.status.name})",
    )


# --- Scenarios tab "Auto-generate" (test data) ---
# Same deterministic default-value fill PlaywrightGenerationActivity applies
# implicitly at suite-generation time, triggered early on demand. Distinct
# from "Edit Test Data" above (that's an AI-backed *code* regeneration after
# a manual edit) — this one only ever fills still-blank fields, no AI call.


class AutofillScenarioTestDataStatusRead(BaseModel):
    status: str  # running | complete | failed
    # Full Scenario, not just its test_data — `test_data_complete()` is
    # computed from test_data at read time (never a stored column), so the
    # frontend needs the freshly-converted Scenario to see an accurate
    # readiness pill, the same way update_scenario_test_data's response
    # already does.
    scenario: ScenarioRead | None = None
    error_message: str | None = None


def _autofill_scenario_test_data_workflow_id(scenario_external_id: uuid.UUID) -> str:
    return f"autofill-{scenario_external_id}"


@app.post("/scenarios/{external_id}/test-data/auto-fill", status_code=202)
async def autofill_scenario_test_data(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> dict[str, bool]:
    _get_org_scenario(session, organization_id, external_id)

    client = await get_temporal_client()
    if not await has_pollers(client, GENERATION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="GENERATION_UNAVAILABLE")

    try:
        await client.start_workflow(
            AutofillScenarioTestDataWorkflow.run,
            AutofillScenarioTestDataActivityInput(scenario_id=str(external_id)),
            id=_autofill_scenario_test_data_workflow_id(external_id),
            task_queue=GENERATION_TASK_QUEUE,
        )
    except WorkflowAlreadyStartedError:
        # Already filling for this Scenario — the frontend polls the same
        # deterministic-id status endpoint either way.
        pass
    return {"started": True}


@app.get(
    "/scenarios/{external_id}/test-data/auto-fill",
    response_model=AutofillScenarioTestDataStatusRead,
)
async def get_autofill_scenario_test_data_status(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> AutofillScenarioTestDataStatusRead:
    scenario, journey = _get_org_scenario(session, organization_id, external_id)
    client = await get_temporal_client()
    handle = client.get_workflow_handle_for(
        AutofillScenarioTestDataWorkflow.run, _autofill_scenario_test_data_workflow_id(external_id)
    )
    try:
        desc = await handle.describe()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="AUTOFILL_REQUEST_NOT_FOUND") from exc

    if desc.status == WorkflowExecutionStatus.RUNNING:
        return AutofillScenarioTestDataStatusRead(status="running")

    if desc.status == WorkflowExecutionStatus.COMPLETED:
        result = await handle.result()
        if result.status != "complete":
            return AutofillScenarioTestDataStatusRead(status=result.status, error_message=result.error_message)
        # Re-read: the workflow persisted the fill itself
        # (_resolve_scenario_defaults_sync), so `scenario` here (fetched
        # above, before the workflow's own write) is stale.
        session.refresh(scenario)
        return AutofillScenarioTestDataStatusRead(
            status="complete",
            scenario=_to_scenario_read(scenario, journey.external_id, journey.name),
        )

    return AutofillScenarioTestDataStatusRead(
        status="failed",
        error_message=f"the request did not finish normally (workflow status: {desc.status.name})",
    )


# --- Generate Suite (Story 4.2) ---
# One `SuiteGenerationWorkflow` per candidate Journey with current Scenarios
# — mirrors generate_scenarios' "one GenerationWorkflow per candidate
# Journey" pattern exactly. Journey-scoped, not Application-wide: the
# workflow-ID convention (`suite-{journey_id}-{attempt}`) mirrors
# `generation-{journey_id}-{attempt}`, so `journey.attempt` is what makes
# the double-click race safe to retry with no extra bookkeeping. (Story
# 4.3/FR-18 regeneration, which would have been the other caller bumping
# `attempt`, is cut in full — see sprint-change-proposal-2026-07-27.md.)


class TestCaseRead(BaseModel):
    id: uuid.UUID
    # Test Case Number feature: persistent, sequential, per-Application
    # display id — see Scenario.test_case_number's own docstring.
    test_case_number: int
    name: str
    journey_name: str
    type: str
    description: str
    code: str
    # 'discovery' (normal Discovery -> Journey -> Scenario pipeline) or 'nl'
    # (created via live browser exploration). Every pre-existing Scenario is
    # 'discovery' (migration 584191e291e5's server_default) — never relabeled.
    source: str


class TestSuiteRead(BaseModel):
    id: uuid.UUID
    name: str
    journey_name: str
    status: str
    test_cases: list[TestCaseRead]


class LiveTestCaseCreate(BaseModel):
    prompt: str
    # Exactly one: an existing Journey to add the test case to, or the name
    # of a new Journey to create for it.
    journey_id: uuid.UUID | None = None
    journey_name: str | None = None


# TEMP DEBUG — supports the workflow's temporary exploration-only cutoff
# (live_exploration_workflow.py). Shows the full-page-sweep data
# (Form/FormField/Component/ComponentLocator) a live-exploration run
# actually persisted, so it's reviewable without going further into
# scenario/code generation. Not a permanent feature.
class LiveTestCaseFieldRead(BaseModel):
    name: str | None
    input_type: str
    required: bool
    locator: str | None


class LiveTestCaseComponentRead(BaseModel):
    name: str
    type: str
    locator: str | None


class LiveTestCasePageRead(BaseModel):
    url: str
    heading: str | None
    fields: list[LiveTestCaseFieldRead] = Field(default_factory=list)
    components: list[LiveTestCaseComponentRead] = Field(default_factory=list)


class LiveTestCaseGeneratedTestRead(BaseModel):
    scenario_id: str
    name: str
    type: str
    code: str | None


class LiveTestCaseRequestStatusRead(BaseModel):
    request_id: str
    status: str  # exploring | generating | complete | rejected | failed
    rejection_reason: str | None = None
    error_message: str | None = None
    # Listed test cases the live agent couldn't do ("<name>: <reason>");
    # the rest were generated.
    skipped_cases: list[str] = Field(default_factory=list)
    journey_name: str | None = None
    pages: list[LiveTestCasePageRead] = Field(default_factory=list)
    generated_tests: list[LiveTestCaseGeneratedTestRead] = Field(default_factory=list)


def _live_exploration_workflow_id(application_external_id: uuid.UUID, request_id: uuid.UUID) -> str:
    return f"live-exploration-{application_external_id}-{request_id}"


# AI guard: each live request drives a browser with up to 30 model calls, and
# none has a dollar budget — at most this many run at once per application.
# ponytail: per application, not per organization; a per-run AI budget (as
# Explorer has) is the fuller version.
LIVE_TEST_CASES_AT_ONCE = 2


async def _refuse_too_many_live_requests(client: Any, application_external_id: uuid.UUID) -> None:
    prefix = f"live-exploration-{application_external_id}-"
    try:
        running = await client.count_workflows(
            f"WorkflowId STARTS_WITH '{prefix}' AND ExecutionStatus = 'Running'"
        )
    except Exception:  # noqa: BLE001 — an unsupported query must not block requests
        logger.warning("could not count running live test case requests", exc_info=True)
        return
    if running.count >= LIVE_TEST_CASES_AT_ONCE:
        raise HTTPException(
            status_code=429,
            detail=f"This application already has {LIVE_TEST_CASES_AT_ONCE} test case requests "
            "running. Wait for one to finish, then try again.",
        )


# Live-exploration NLM feature: unlike `/test-cases` above, this never checks
# for an existing TestSuite (or any prior Discovery data at all) — the live
# agent explores the real application itself and materializes its own
# DiscoveryRun/Page/Component set (see `LiveExploreActivity`), so this works
# on a freshly-onboarded application with zero discovery history.
@app.post("/applications/{external_id}/live-test-cases", status_code=202)
async def create_live_test_case(
    external_id: uuid.UUID,
    payload: LiveTestCaseCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> dict[str, str]:
    application = _get_org_application(session, organization_id, external_id)
    await refuse_unsafe(
        "The test case description",
        payload.prompt,
        judge=True,
        environment=environment_for(application),
    )

    journey_name = (payload.journey_name or "").strip() or None
    if (payload.journey_id is None) == (journey_name is None):
        raise HTTPException(
            status_code=422, detail="Select an existing journey or enter a new journey name."
        )
    active_journeys = select(Journey).where(
        Journey.application_id == application.id, Journey.status == "candidate"
    )
    if payload.journey_id is not None:
        if (
            session.exec(
                active_journeys.where(Journey.external_id == payload.journey_id)
            ).first()
            is None
        ):
            raise HTTPException(status_code=404, detail="JOURNEY_NOT_FOUND")
    elif session.exec(
        active_journeys.where(func.lower(Journey.name) == journey_name.lower())  # type: ignore[union-attr]
    ).first():
        raise HTTPException(
            status_code=409,
            detail="A journey with this name already exists. Select it from the list instead.",
        )

    client = await get_temporal_client()
    if not await has_pollers(client, GENERATION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="GENERATION_UNAVAILABLE")
    if not await has_pollers(
        client, LIVE_EXPLORATION_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY
    ):
        raise HTTPException(status_code=503, detail="LIVE_EXPLORATION_UNAVAILABLE")
    await _refuse_too_many_live_requests(client, external_id)

    request_id = uuid.uuid4()
    await client.start_workflow(
        LiveExplorationTestWorkflow.run,
        LiveExplorationWorkflowInput(
            application_id=str(external_id),
            prompt=payload.prompt,
            journey_id=str(payload.journey_id) if payload.journey_id else None,
            journey_name=journey_name,
        ),
        id=_live_exploration_workflow_id(external_id, request_id),
        task_queue=GENERATION_TASK_QUEUE,
    )
    existing_journey = (
        session.exec(active_journeys.where(Journey.external_id == payload.journey_id)).first()
        if payload.journey_id is not None
        else None
    )
    record_activity(
        session,
        user,
        "test_cases",
        f"Asked AI to write test cases on {application.name}",
        application=application,
        details={
            "info": [
                {"label": "Request", "value": payload.prompt},
                {
                    "label": "Journey",
                    "value": existing_journey.name if existing_journey else f"{journey_name} (new)",
                },
            ]
        },
    )
    session.commit()
    return {"request_id": str(request_id)}


class RecordingSessionCreate(BaseModel):
    # "logged_out" (the human's own recorded actions include the login
    # step) | "authenticated" (Codegen starts already logged in, via the
    # Application's existing stored credential/session — plan §4).
    auth_mode: Literal["logged_out", "authenticated"]
    # Human-provided on the idle screen before recording starts — becomes
    # the saved Journey/Scenario's own name (never a generic "Recorded
    # flow" placeholder). Same as `ApplicationCreate.name`, this layer
    # doesn't itself enforce non-blank; the frontend gates the "Record a
    # flow" button on a trimmed, non-empty value.
    name: str


class RecordingSessionMintRead(BaseModel):
    id: uuid.UUID
    vnc_ws_url: str
    control_ws_url: str


# Record and Play: mints a `RecordingSession` and hands back the two
# websocket URLs the recording service (apps/workers/recording — a
# separate deployable, not this app) authenticates by token on connect.
# Uses the same Application-access check every other Application-scoped
# route uses (`_get_org_application` + `CurrentOrgIdDep`) — no weaker/no
# stronger a check than the rest of this app already applies (this repo has
# no per-user Application ACL to check instead).
@app.post(
    "/applications/{external_id}/recordings/sessions",
    status_code=201,
    response_model=RecordingSessionMintRead,
)
def create_recording_session(
    external_id: uuid.UUID,
    payload: RecordingSessionCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> RecordingSessionMintRead:
    application = _get_org_application(session, organization_id, external_id)
    # No stored credential to start signed in with.
    if application.auth_method == "none" and payload.auth_mode == "authenticated":
        raise HTTPException(status_code=422, detail="This application has no sign-in")
    recording_session, token = mint_recording_session(
        session,
        application_id=application.id,
        created_by_id=user.id,
        auth_mode=payload.auth_mode,
        name=payload.name,
    )
    vnc_ws_url, control_ws_url = recording_ws_urls(token)
    return RecordingSessionMintRead(
        id=recording_session.external_id,
        vnc_ws_url=vnc_ws_url,
        control_ws_url=control_ws_url,
    )


# TEMP DEBUG — see LiveTestCasePageRead above.
def _live_test_case_page_inventory(session: Session, journey_external_id: str) -> list[LiveTestCasePageRead]:
    journey = session.exec(
        select(Journey).where(Journey.external_id == uuid.UUID(journey_external_id))
    ).one_or_none()
    if journey is None:
        return []
    steps = session.exec(
        select(JourneyStep)
        .where(JourneyStep.journey_id == journey.id)
        .order_by(JourneyStep.step_order)  # type: ignore[arg-type]
    ).all()
    # Canonical (post-merge) page ids, not `Page.discovery_run_id`-matched
    # ones — Components/ComponentLocators attach to whichever Page row
    # survived the merge, which is very often an older one than the fresh
    # Page row this run itself created. Same resolution
    # `resolve_known_application_model_sync` already relies on.
    page_ids = [step.page_id for step in steps if step.page_id]
    if not page_ids:
        return []
    pages = session.exec(select(Page).where(Page.id.in_(page_ids))).all()  # type: ignore[attr-defined]

    result: list[LiveTestCasePageRead] = []
    for page in pages:
        forms = session.exec(select(Form).where(Form.page_id == page.id)).all()
        fields = [
            LiveTestCaseFieldRead(
                name=field.name,
                input_type=field.input_type,
                required=field.required,
                locator=field.captured_selector,
            )
            for form in forms
            for field in session.exec(select(FormField).where(FormField.form_id == form.id)).all()
        ]
        components = session.exec(select(Component).where(Component.page_id == page.id)).all()
        component_reads = []
        for component in components:
            locator = session.exec(
                select(ComponentLocator).where(ComponentLocator.component_id == component.id)
            ).first()
            component_reads.append(
                LiveTestCaseComponentRead(
                    name=component.name, type=component.type, locator=locator.value if locator else None
                )
            )
        result.append(
            LiveTestCasePageRead(
                url=page.url, heading=page.heading, fields=fields, components=component_reads
            )
        )
    return result


# TEMP DEBUG — see LiveTestCaseGeneratedTestRead above. Scenario + generated
# Playwright code, grounded in the live-exploration data reviewed at the
# previous checkpoint — surfaced here so generated-test-case quality can be
# reviewed before execution is turned back on.
def _live_test_case_generated_tests(
    session: Session, journey_external_id: str, scenario_ids: list[str]
) -> list[LiveTestCaseGeneratedTestRead]:
    journey = session.exec(
        select(Journey).where(Journey.external_id == uuid.UUID(journey_external_id))
    ).one_or_none()
    if journey is None:
        return []
    query = select(Scenario).where(
        Scenario.journey_id == journey.id,
        Scenario.current.is_(True),  # type: ignore[attr-defined]
    )
    # Empty only for a request that predates `scenario_ids` — its Journey
    # was always its own, so every Scenario on it is this request's.
    if scenario_ids:
        query = query.where(
            Scenario.external_id.in_([uuid.UUID(s) for s in scenario_ids])  # type: ignore[attr-defined]
        )
    scenarios = session.exec(query).all()
    result: list[LiveTestCaseGeneratedTestRead] = []
    for scenario in scenarios:
        asset = session.exec(
            select(TestAsset).where(
                TestAsset.scenario_id == scenario.id,
                TestAsset.current.is_(True),  # type: ignore[attr-defined]
            )
        ).first()
        result.append(
            LiveTestCaseGeneratedTestRead(
                scenario_id=str(scenario.external_id),
                name=scenario.name,
                type=scenario.type,
                code=asset.code if asset else None,
            )
        )
    return result


@app.get("/applications/{external_id}/live-test-cases/requests/{request_id}")
async def get_live_test_case_request(
    external_id: uuid.UUID,
    request_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> LiveTestCaseRequestStatusRead:
    _get_org_application(session, organization_id, external_id)
    client = await get_temporal_client()
    handle = client.get_workflow_handle_for(
        LiveExplorationTestWorkflow.run, _live_exploration_workflow_id(external_id, request_id)
    )
    try:
        desc = await handle.describe()
    except Exception as exc:
        raise HTTPException(status_code=404, detail="LIVE_TEST_CASE_REQUEST_NOT_FOUND") from exc

    if desc.status == WorkflowExecutionStatus.RUNNING:
        status = await handle.query(LiveExplorationTestWorkflow.get_status)
        return LiveTestCaseRequestStatusRead(request_id=str(request_id), status=status)

    if desc.status == WorkflowExecutionStatus.COMPLETED:
        result = await handle.result()
        return LiveTestCaseRequestStatusRead(
            request_id=str(request_id),
            status=result.status,
            rejection_reason=result.rejection_reason,
            error_message=result.error_message,
            skipped_cases=result.skipped_cases,
            journey_name=result.journey_name,
            pages=_live_test_case_page_inventory(session, result.journey_id)
            if result.journey_id
            else [],
            generated_tests=_live_test_case_generated_tests(
                session, result.journey_id, result.scenario_ids
            )
            if result.journey_id
            else [],
        )

    # Shown as-is in the panel. Expected failures (login, a blocked step)
    # come back COMPLETED with their own message above; this is the rest.
    return LiveTestCaseRequestStatusRead(
        request_id=str(request_id),
        status="failed",
        error_message="Vantage couldn't finish this request because of an internal error. "
        "Try again; if it keeps failing, contact support.",
    )


@app.post("/applications/{external_id}/generate-suite", status_code=202)
async def generate_suite(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> dict[str, int]:
    application = _get_org_application(session, organization_id, external_id)
    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()

    client = await get_temporal_client()
    if not await has_pollers(client, GENERATION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="GENERATION_UNAVAILABLE")
    triggered: list[Journey] = []
    for journey in journeys:
        current_scenarios = session.exec(
            select(Scenario).where(
                Scenario.journey_id == journey.id,
                Scenario.current.is_(True),  # type: ignore[attr-defined]
            )
        ).all()
        if not current_scenarios:
            # Scenario generation itself can permanently fail a Journey
            # (GenerationWorkflow has no per-scenario fault isolation, unlike
            # SuiteGenerationWorkflow) — it stays "candidate" with 0 current
            # Scenarios forever. Without a same-shape terminal TestSuite row
            # here, that Journey counts toward the frontend's expected-journey
            # total but never contributes a suite row, so the results screen's
            # `isComplete` check can never pass and the loader spins forever.
            existing = session.exec(
                select(TestSuite).where(
                    TestSuite.journey_id == journey.id,
                    TestSuite.generation_run_id == journey.attempt,
                )
            ).first()
            if existing is None:
                session.add(
                    TestSuite(
                        journey_id=journey.id,
                        name=f"{journey.name} Test Suite",
                        generation_run_id=journey.attempt,
                        current=True,
                        status="incomplete",
                    )
                )
                session.commit()
            continue
        # Idempotent, but scoped to "every current Scenario already has a
        # TestAsset" rather than "a TestSuite row exists" — SuiteGeneration-
        # Workflow's own fault isolation (one Scenario's PlaywrightGeneration
        # failing all 3 retries doesn't fail the Journey) means a TestSuite
        # can exist with some Scenarios never getting a TestAsset. Checking
        # TestSuite existence alone made that permanent: re-clicking Generate
        # Suite skipped the Journey forever, no way to resume. Re-running is
        # safe either way — EnsureTestSuiteActivity/PlaywrightGenerationActivity
        # are both idempotent per Journey/Scenario.
        suites = session.exec(
            select(TestSuite).where(
                TestSuite.journey_id == journey.id,
                TestSuite.generation_run_id == journey.attempt,
            )
        ).all()
        # A user explicitly closed this Journey's incomplete suite out
        # (`terminate_test_suite`) — that decision must stick; re-clicking
        # Generate Suite must not silently start retrying it again.
        if any(ts.status == "terminated" for ts in suites):
            continue
        suite_ids = [ts.id for ts in suites]
        covered_scenario_ids = (
            set(
                session.exec(
                    select(TestAsset.scenario_id).where(
                        TestAsset.test_suite_id.in_(suite_ids),  # type: ignore[attr-defined]
                        TestAsset.current.is_(True),  # type: ignore[attr-defined]
                    )
                ).all()
            )
            if suite_ids
            else set()
        )
        if all(s.id in covered_scenario_ids for s in current_scenarios):
            # Every Scenario already has its TestAsset, but a suite can still
            # read "generating" when SuiteGenerationWorkflow failed on its very
            # last step (FinalizeSuiteGenerationActivity — seen live on a
            # Postgres "too many clients" error) — the results screen then
            # spins forever, and skipping here meant re-clicking Generate Suite
            # could never recover it. Write the verdict finalize itself would
            # have written: nothing pending means "complete".
            stuck = [ts for ts in suites if ts.status == "generating"]
            for ts in stuck:
                ts.status = "complete"
                session.add(ts)
            if stuck:
                session.commit()
            continue
        # Flip back to "generating" so the frontend's existing loader/
        # polling reappears for this retry instead of the screen staying on
        # the (stale) terminal status until this new attempt also finishes.
        for ts in suites:
            if ts.status != "terminated":
                ts.status = "generating"
                session.add(ts)
        if suites:
            session.commit()
        try:
            await client.start_workflow(
                SuiteGenerationWorkflow.run,
                str(journey.external_id),
                id=f"suite-{journey.external_id}-{journey.attempt}",
                task_queue=GENERATION_TASK_QUEUE,
            )
            triggered.append(journey)
        except WorkflowAlreadyStartedError:
            pass

    _record_generation_started(session, user, application, "test_cases", "Test case", triggered)
    return {"suites_triggered": len(triggered)}


# `has_pollers` at submit time can't catch a worker that crashes right after
# (its own docstring: a crashed poller stays "seen" for Temporal's staleness
# window, a few minutes) — the Test Suite Results screen polls this
# separately so it can stop spinning once that window clears and the worker
# is confirmed gone, instead of waiting on a generation that will never move.
@app.get("/applications/{external_id}/generation-status")
async def generation_status(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> dict[str, bool]:
    _get_org_application(session, organization_id, external_id)
    client = await get_temporal_client()
    return {"available": await has_pollers(client, GENERATION_TASK_QUEUE)}


@app.get("/applications/{external_id}/test-suites", response_model=list[TestSuiteRead])
def list_test_suites(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[TestSuiteRead]:
    application = _get_org_application(session, organization_id, external_id)
    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()
    if not journeys:
        return []
    journeys_by_id = {j.id: j for j in journeys}

    test_suites = session.exec(
        select(TestSuite).where(
            TestSuite.journey_id.in_(journeys_by_id.keys()),  # type: ignore[attr-defined]
            TestSuite.current.is_(True),  # type: ignore[attr-defined]
        )
    ).all()
    if not test_suites:
        return []
    suite_ids = [ts.id for ts in test_suites]

    test_assets = session.exec(
        select(TestAsset).where(
            TestAsset.test_suite_id.in_(suite_ids),  # type: ignore[attr-defined]
            TestAsset.current.is_(True),  # type: ignore[attr-defined]
        )
    ).all()
    scenario_ids = {a.scenario_id for a in test_assets}
    # `Scenario.current` matters here: a superseded Scenario (edited/
    # regenerated, old row flipped non-current) can still have a TestAsset
    # that was never invalidated. Without this filter that stale asset counts
    # as a live test case here even though list_scenarios (Scenario.current
    # only) already dropped it — the exact source of the two screens'
    # counts drifting apart.
    scenarios_by_id = {
        s.id: s
        for s in (
            session.exec(
                select(Scenario).where(
                    Scenario.id.in_(scenario_ids),  # type: ignore[attr-defined]
                    Scenario.current.is_(True),  # type: ignore[attr-defined]
                )
            ).all()
            if scenario_ids
            else []
        )
    }

    assets_by_suite: dict[uuid.UUID, list[TestAsset]] = {}
    for asset in test_assets:
        assets_by_suite.setdefault(asset.test_suite_id, []).append(asset)

    result = []
    for test_suite in test_suites:
        journey = journeys_by_id[test_suite.journey_id]
        test_cases = []
        for asset in assets_by_suite.get(test_suite.id, []):
            scenario = scenarios_by_id.get(asset.scenario_id)
            if scenario is None:
                continue
            test_cases.append(
                TestCaseRead(
                    id=asset.external_id,
                    test_case_number=scenario.test_case_number,
                    name=scenario.name,
                    journey_name=journey.name,
                    type=scenario.type,
                    description=scenario.expected_result,
                    code=asset.code,
                    source=scenario.source,
                )
            )
        result.append(
            TestSuiteRead(
                id=test_suite.external_id,
                name=test_suite.name,
                journey_name=journey.name,
                status=test_suite.status,
                test_cases=test_cases,
            )
        )
    return result


@app.post("/applications/{external_id}/test-suites/{suite_id}/terminate", response_model=TestSuiteRead)
def terminate_test_suite(
    external_id: uuid.UUID,
    suite_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> TestSuiteRead:
    """User-triggered alternative to re-clicking Generate Suite forever
    (`generate_suite`'s own comment: a TestSuite left 'incomplete' is
    otherwise silently re-triggerable, with no way to just call it done).
    Only valid from 'incomplete' — a 'generating' suite is still legitimately
    in flight, and a 'complete'/already-'terminated' one has nothing to
    terminate."""
    application = _get_org_application(session, organization_id, external_id)
    test_suite = session.exec(
        select(TestSuite).where(TestSuite.external_id == suite_id)
    ).first()
    if test_suite is None:
        raise HTTPException(status_code=404, detail="test suite not found")
    journey = session.get(Journey, test_suite.journey_id)
    if journey is None or journey.application_id != application.id:
        raise HTTPException(status_code=404, detail="test suite not found")
    if test_suite.status != "incomplete":
        raise HTTPException(
            status_code=409, detail=f"cannot terminate a suite with status {test_suite.status!r}"
        )

    test_suite.status = "terminated"
    session.add(test_suite)
    session.commit()
    session.refresh(test_suite)

    test_cases = [
        TestCaseRead(
            id=asset.external_id,
            test_case_number=scenario.test_case_number,
            name=scenario.name,
            journey_name=journey.name,
            type=scenario.type,
            description=scenario.expected_result,
            code=asset.code,
            source=scenario.source,
        )
        for asset in session.exec(
            select(TestAsset).where(
                TestAsset.test_suite_id == test_suite.id,
                TestAsset.current.is_(True),  # type: ignore[attr-defined]
            )
        ).all()
        if (scenario := session.get(Scenario, asset.scenario_id)) is not None
    ]
    return TestSuiteRead(
        id=test_suite.external_id,
        name=test_suite.name,
        journey_name=journey.name,
        status=test_suite.status,
        test_cases=test_cases,
    )


@app.get("/applications/{external_id}/test-suites/download")
def download_test_suite_project(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    _not_viewer: CurrentUserDep,
    user: CurrentUserDep,
    environment_id: uuid.UUID | None = None,
    test_collection_id: uuid.UUID | None = None,
) -> Response:
    # Same org-scoped lookup as every other Application endpoint (AD-12) —
    # never by external_id alone, or one Organization could download
    # another's generated tests (AC 6).
    application = _get_org_application(session, organization_id, external_id, CONTRIBUTOR_ROLE)
    # No `environment_id` = the application's own (default) environment,
    # exactly as before. Otherwise the project is built for that environment:
    # its URL, login URL and auth, and the test code's default-host URLs
    # rewritten to match.
    environment = (
        _get_environment_or_404(session, application, environment_id) if environment_id else None
    )
    # No `test_collection_id` = every current test case, exactly as before
    # (the code below is not touched). Otherwise only that test suite's
    # available test cases — the same resolver a run of the suite uses, so the
    # zip, the run and the suite's count always agree; 404 for another
    # application's suite, 409 `COLLECTION_EMPTY` when it has nothing to run.
    collection = (
        get_collection_for_run(session, application, test_collection_id)
        if test_collection_id
        else None
    )
    collection_asset_ids = (
        set(resolve_runnable_asset_ids(session, application, collection))
        if collection is not None
        else None
    )
    default_url = application.url
    application_for_project = effective_application(application, environment)

    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()
    journeys_by_id = {j.id: j for j in journeys}

    test_suites = (
        session.exec(
            select(TestSuite).where(
                TestSuite.journey_id.in_(journeys_by_id.keys()),  # type: ignore[attr-defined]
                TestSuite.current.is_(True),  # type: ignore[attr-defined]
            )
        ).all()
        if journeys_by_id
        else []
    )
    if not test_suites:
        raise HTTPException(status_code=404, detail="no current test suites to export")
    suite_ids = [ts.id for ts in test_suites]

    test_assets = session.exec(
        select(TestAsset).where(
            TestAsset.test_suite_id.in_(suite_ids),  # type: ignore[attr-defined]
            TestAsset.current.is_(True),  # type: ignore[attr-defined]
        )
    ).all()
    if collection_asset_ids is not None:
        test_assets = [a for a in test_assets if a.external_id in collection_asset_ids]
    assets_by_suite: dict[uuid.UUID, list[TestAsset]] = {}
    for asset in test_assets:
        assets_by_suite.setdefault(asset.test_suite_id, []).append(asset)
    if collection_asset_ids is not None:
        # Only the journeys that hold one of the suite's tests get a folder —
        # an empty one would be a stray `.gitkeep` directory.
        test_suites = [ts for ts in test_suites if ts.id in assets_by_suite]

    scenario_ids = {a.scenario_id for a in test_assets}
    scenario_name_by_asset_id = {}
    if scenario_ids:
        # See list_test_suites for why Scenario.current is required here too.
        scenarios_by_id = {
            s.id: s
            for s in session.exec(
                select(Scenario).where(
                    Scenario.id.in_(scenario_ids),  # type: ignore[attr-defined]
                    Scenario.current.is_(True),  # type: ignore[attr-defined]
                )
            ).all()
        }
        for asset in test_assets:
            scenario = scenarios_by_id.get(asset.scenario_id)
            if scenario is not None:
                scenario_name_by_asset_id[asset.id] = scenario.name

    # Never resolves Application.secret_ref / calls SecretsClient — only
    # reads non-secret auth_method and (for standard_login) the non-secret
    # captured login-page evidence (AC 11-13).
    login_evidence = (
        find_login_page_evidence(session, application_for_project)
        if application_for_project.auth_method == "standard_login"
        else None
    )

    try:
        zip_bytes = assemble_test_suite_project(
            application_for_project,
            test_suites,
            journeys_by_id,
            assets_by_suite,
            scenario_name_by_asset_id,
            login_evidence,
            default_url if environment is not None else None,
            collection.name if collection is not None else None,
        )
    except TestSuiteExportError as exc:
        # Fail closed (AC 9) — never a 200 with partial/corrupt zip bytes.
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Keep the application name's original casing (sanitize_slug lowercases);
    # only characters unsafe in a filename/header are replaced.
    filename = re.sub(r"[^A-Za-z0-9._ -]+", "_", application.name).strip(" ._-")
    if not filename:
        filename = sanitize_slug(application.name, fallback="application")
    if collection is not None:
        filename = f"{filename}-{sanitize_slug(collection.name, fallback='test-suite')}"
    if environment is not None:
        filename = f"{filename}-{sanitize_slug(environment.name, fallback='environment')}"
    record_activity(
        session,
        user,
        "test_cases",
        f"Downloaded the test project for {application.name}"
        + (f" — {collection.name}" if collection is not None else "")
        + (f" ({environment.name})" if environment is not None else ""),
        application=application,
        outcome="done",
        details={"info": [{"label": "Test cases", "value": str(len(test_assets))}]},
    )
    session.commit()
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}.zip"'},
    )


class ExecutionPolicyRead(BaseModel):
    execution_enabled: bool
    allowed_base_urls: list[str]
    destructive_actions_permitted: bool
    video_capture_enabled: bool
    version: int


class ExecutionPolicyUpdate(BaseModel):
    execution_enabled: bool | None = None
    allowed_base_urls: list[str] | None = None
    destructive_actions_permitted: bool | None = None
    video_capture_enabled: bool | None = None


def _to_execution_policy_read(policy: ExecutionPolicy) -> ExecutionPolicyRead:
    return ExecutionPolicyRead(
        execution_enabled=policy.execution_enabled,
        allowed_base_urls=policy.allowed_base_urls,
        destructive_actions_permitted=policy.destructive_actions_permitted,
        video_capture_enabled=policy.video_capture_enabled,
        version=policy.version,
    )


@app.get(
    "/applications/{external_id}/execution-policy",
    response_model=ExecutionPolicyRead,
)
def get_execution_policy(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> ExecutionPolicyRead:
    application = _get_org_application(session, organization_id, external_id)
    policy = session.exec(
        select(ExecutionPolicy).where(ExecutionPolicy.application_id == application.id)
    ).first()
    if policy is None:
        raise HTTPException(status_code=404, detail="no execution policy configured yet")
    return _to_execution_policy_read(policy)


@app.put(
    "/applications/{external_id}/execution-policy",
    response_model=ExecutionPolicyRead,
)
def update_execution_policy(
    external_id: uuid.UUID,
    payload: ExecutionPolicyUpdate,
    session: SessionDep,
    admin: CurrentUserDep,
    organization_id: CurrentOrgIdDep,
) -> ExecutionPolicyRead:
    """Upsert — without this, "Run All Tests" has nothing to validate a run
    against and can never be clickable (decision from the grill-me design
    review). `version` is bumped on every field change, never on a no-op
    PUT, so a `TestRun`'s `execution_policy_version` snapshot stays a
    meaningful "was this the policy in effect" marker."""
    application = _get_org_application(session, organization_id, external_id, APP_ADMIN_ROLE)
    policy = session.exec(
        select(ExecutionPolicy).where(ExecutionPolicy.application_id == application.id)
    ).first()
    is_new = policy is None
    if policy is None:
        policy = ExecutionPolicy(application_id=application.id)

    changed = False
    before: dict[str, object] = {}
    after: dict[str, object] = {}
    for field_name in (
        "execution_enabled",
        "allowed_base_urls",
        "destructive_actions_permitted",
        "video_capture_enabled",
    ):
        value = getattr(payload, field_name)
        if value is not None and value != getattr(policy, field_name):
            before[field_name] = getattr(policy, field_name)
            after[field_name] = value
            setattr(policy, field_name, value)
            changed = True

    if changed:
        changes = field_changes(before, after)
        record_activity(
            session,
            admin,
            "settings",
            changes_summary(f"{application.name} execution policy: ", changes),
            application=application,
            details={"changes": changes},
        )
    if changed and not is_new:
        policy.version += 1
    policy.updated_at = datetime.now(UTC)
    session.add(policy)
    session.commit()
    session.refresh(policy)
    return _to_execution_policy_read(policy)


class TestResultRead(BaseModel):
    id: uuid.UUID
    scenario_name: str
    # Which Journey this Scenario belongs to — lets the frontend group a
    # run's results "by suite" (one Journey's Scenarios compile into one
    # spec file/suite). Falls back to "" the same way scenario_name does,
    # if the Scenario was hard-deleted since this TestResult ran.
    journey_name: str
    # Test Case Number feature: persistent, sequential, per-Application
    # display id — None only if the Scenario itself was hard-deleted since
    # this TestResult ran (scenario_name falls back to "" the same way).
    test_case_number: int | None
    # The Scenario this result is for. A run on several browsers has one result
    # per test per browser; the Runs tab groups them by this. None only if the
    # Scenario was hard-deleted since.
    scenario_id: uuid.UUID | None = None
    # Which browser engine this result ran on (the run's window size is on the
    # run, see `TestRunRead`).
    browser: str = DEFAULT_BROWSER
    status: str
    duration_ms: int | None
    error_message: str | None
    stack_trace: str | None
    blocked_reason: str | None
    # Two independent budgets, never combined — see TestResult's own
    # comment (packages/domain/src/domain/test_result.py). auto_* is spent
    # only by automatic healing, capped at auto_heal_attempt_cap (the fixed
    # AUTO_HEAL_ATTEMPT_CAP constant); manual_* is spent only by the
    # "Retry with self-healing" endpoint, capped at max_heal_attempts.
    auto_heal_attempt_count: int
    manual_heal_attempt_count: int
    healed_test_asset_id: uuid.UUID | None
    auto_heal_attempt_cap: int
    # The current DiscoverySettings.max_heal_attempts, read alongside every
    # TestResult rather than requiring a second call to admin-only
    # GET /settings — RunsTab (any authenticated org member) needs this to
    # render self-heal button/messaging state correctly.
    max_heal_attempts: int
    # Why self-healing won't act on this failure — set only for a failure
    # raised inside an assertion; None otherwise, and when the result isn't
    # a healable status at all. RunsTab shows the Retry button disabled with
    # this as its reason.
    heal_blocked_reason: str | None = None
    # A self-heal holds this result right now: its `heal_started_at` claim is
    # set and younger than HEAL_CLAIM_STALE_AFTER — the same rule the claim
    # and the manual-retry endpoint use. Server-side, so RunsTab shows
    # "Healing…" in every tab and after a reload, not just the tab that
    # clicked Retry.
    heal_in_progress: bool = False
    # Which heal holds the claim, while heal_in_progress: "manual" when the
    # "Retry with self-healing" workflow (`heal-{id}`) is running, otherwise
    # "automatic" (the HealTestActivity right after the test ran).
    heal_kind: str | None = None
    # This Scenario flip-flops pass<->fail across its recent runs (see
    # `_flaky_histories`). An overlay, not a bucket: a flaky result still counts
    # as Passed or Failed in the Runs tab summary.
    is_flaky: bool = False
    # The outcomes behind `is_flaky`, oldest to newest, True = passed (this run
    # last). Only set when flaky; lets the UI show why it was flagged.
    flaky_history: list[bool] | None = None
    # Plain-language version of `error_message` for people who don't read
    # Playwright errors (`workflows.failure_explainer`) — `error_message`
    # itself is returned unchanged alongside, as the "Raw error". Source:
    # "rules" (a known failure), "ai" (an unknown one the LLM explained,
    # labelled as such in the UI), or None (unknown, not explained yet — the
    # title is then the error's cleaned first line).
    failure_title: str | None = None
    failure_detail: str | None = None
    failure_source: str | None = None


class RootCauseRead(BaseModel):
    # e.g. "Vantage couldn't sign in to the app" — `affected` of the run's
    # `total` failures share it.
    title: str
    affected: int
    total: int


class TestRunRead(BaseModel):
    id: uuid.UUID
    run_number: int
    name: str
    # The name the user gave a run of chosen test cases; None for a whole-suite run.
    suite_name: str | None = None
    status: str
    trigger: str
    pass_rate: float | None
    # Same 3-tier vocabulary as the Overview health badge (`_health_tier`) —
    # one source of truth reused here rather than a 4th place hardcoding the
    # 90%/70% cutoffs (Home.tsx and RunsTab.tsx's border color already did).
    health: HealthRead
    total_count: int
    passed_count: int
    failed_count: int
    timed_out_count: int
    errored_count: int
    blocked_count: int
    blocked_reason: str | None
    environment_snapshot: str
    target_base_url_snapshot: str
    # The browsers and the one window size this run executed against (Chrome at
    # 1280x720 for every run from before they were selectable).
    browsers: list[str] = [DEFAULT_BROWSER]
    viewport_width: int = DEFAULT_VIEWPORT_WIDTH
    viewport_height: int = DEFAULT_VIEWPORT_HEIGHT
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    # True once GenerateAllureReportActivity stored this run's report — the
    # Runs tab shows "View Allure report" only then.
    allure_report_available: bool = False
    # Set (detail endpoint only) when most of this run's failures share one
    # environment-level cause — see `workflows.run_root_cause`.
    root_cause: RootCauseRead | None = None
    results: list[TestResultRead] | None = None


class TestResultArtifactRead(BaseModel):
    id: uuid.UUID
    artifact_type: str
    content_type: str
    size_bytes: int
    url: str


def _trigger_label(test_run: TestRun) -> str:
    """One formatted "trigger" string, shared by `TestRunRead.trigger` and
    the Overview tab's `LatestRunSummaryRead.trigger` (see that field's own
    docstring) — one place that knows the format, not two drifting copies.

    Schedules feature: `schedule_id is not None` means this run was started
    by `ScheduledExecutionWorkflow`, not a human click — `triggered_by_name`
    already holds the schedule's *name at fire time* in that case (a
    snapshot, same principle as `environment_snapshot`), so no join is
    needed here."""
    if test_run.schedule_id is not None and test_run.triggered_by_name:
        return f"Scheduled run — {test_run.triggered_by_name}"
    if test_run.triggered_by_name:
        return f"Manual run by {test_run.triggered_by_name}"
    return "Manual run"


def _to_test_run_read(
    test_run: TestRun,
    *,
    results: list[TestResultRead] | None,
    root_cause: RootCauseRead | None = None,
) -> TestRunRead:
    pass_rate = (
        test_run.passed_count / test_run.total_count if test_run.total_count else None
    )
    return TestRunRead(
        id=test_run.external_id,
        run_number=test_run.run_number,
        name=f"#{test_run.run_number} - {test_run.suite_name or 'All test cases'}",
        suite_name=test_run.suite_name,
        status=test_run.status,
        trigger=_trigger_label(test_run),
        pass_rate=pass_rate,
        health=_health_tier(pass_rate),
        total_count=test_run.total_count,
        passed_count=test_run.passed_count,
        failed_count=test_run.failed_count,
        timed_out_count=test_run.timed_out_count,
        errored_count=test_run.errored_count,
        blocked_count=test_run.blocked_count,
        blocked_reason=test_run.blocked_reason,
        environment_snapshot=test_run.environment_snapshot,
        target_base_url_snapshot=test_run.target_base_url_snapshot,
        browsers=test_run.browsers,
        viewport_width=test_run.viewport_width,
        viewport_height=test_run.viewport_height,
        created_at=test_run.created_at,
        started_at=test_run.started_at,
        completed_at=test_run.completed_at,
        allure_report_available=test_run.allure_report_key is not None,
        root_cause=root_cause,
        results=results,
    )


class ViewportBody(BaseModel):
    width: int
    height: int


class RunTargetFields(BaseModel):
    """The browsers and the one window size a run (or a schedule's runs)
    executes against. Both optional: unset is Chrome at 1280x720, what a run
    always was. Checked here so a bad request is a 422 with a readable message,
    and again, cheaply, by the worker that acts on it."""

    browsers: list[Browser] | None = None
    viewport: ViewportBody | None = None

    @model_validator(mode="after")
    def _valid_run_target(self) -> "RunTargetFields":
        # ValueError becomes a 422 whose message is the rule's own wording.
        if self.browsers is not None:
            normalize_browsers(self.browsers)
        if self.viewport is not None:
            validate_viewport(self.viewport.width, self.viewport.height)
        return self


class TriggerTestRunRequest(RunTargetFields):
    # Run Suite Flow: both unset (the default, empty-body request) is a Full
    # Suite run — unscoped, unchanged behavior. `suite_name` set means a
    # "Run Journey(s)" run; `test_case_ids` are `TestCaseRead.id` values
    # (== `TestAsset.external_id`) restricting which tests execute.
    suite_name: str | None = None
    test_case_ids: list[uuid.UUID] | None = None
    # `ApplicationEnvironment` id to run against; unset = the application's own
    # (default) environment, so existing callers are unchanged.
    environment_id: uuid.UUID | None = None
    # Test suites: run exactly this suite's available test cases. Exclusive
    # with `test_case_ids`; the server resolves the ids and the run name.
    test_collection_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_scope(self) -> "TriggerTestRunRequest":
        if self.test_collection_id is not None and self.test_case_ids:
            raise ValueError("test_collection_id and test_case_ids cannot be combined")
        return self


@app.post("/applications/{external_id}/test-runs", status_code=202)
async def trigger_test_run(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    body: TriggerTestRunRequest = TriggerTestRunRequest(),
) -> dict[str, bool]:
    """Empty/omitted body is a fresh, full-scope run covering every current
    TestAsset for the application (Full Suite). A body with `test_case_ids`
    set is a "Run Journey(s)" run scoped to just those TestAssets, named
    `suite_name` (Run Suite Flow). `PrepareTestRunActivity` creates the
    actual `TestRun` row asynchronously, so the very first `GET
    .../test-runs` poll may briefly see nothing yet — the same gap
    `TestSuiteResults.tsx`'s existing poll loop already tolerates for
    generation.

    ponytail: no `ExecutionPolicy` precondition check here anymore —
    removed per explicit request so this never needs setup before it can
    be clicked. `GET`/`PUT .../execution-policy` below still exist; nothing
    on this path reads them. To restore the original gate: re-add a
    `select(ExecutionPolicy)...` lookup and 409 when it's missing (see git
    history for the removed version)."""
    application = _get_org_application(session, organization_id, external_id)
    if body.environment_id is not None:
        _get_environment_or_404(session, application, body.environment_id)

    suite_name = body.suite_name
    test_asset_ids = [str(x) for x in body.test_case_ids] if body.test_case_ids else None
    collection = None
    if body.test_collection_id is not None:
        # A suite run: the ids are the suite's runnable test cases right now
        # (409 COLLECTION_EMPTY when none, instead of falling through to a
        # Complete run), named after the suite.
        collection = get_collection_for_run(session, application, body.test_collection_id)
        test_asset_ids = [str(x) for x in resolve_runnable_asset_ids(session, application, collection)]
        suite_name = collection.name

    client = await get_temporal_client()
    if not await has_pollers(client, EXECUTION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="EXECUTION_UNAVAILABLE")
    await client.start_workflow(
        ApplicationTestExecutionWorkflow.run,
        ExecutionWorkflowInput(
            application_id=str(application.external_id),
            triggered_by_name=user.name,
            triggered_by_user_id=str(user.id),
            suite_name=suite_name,
            test_asset_ids=test_asset_ids,
            environment_id=str(body.environment_id) if body.environment_id else None,
            test_collection_id=str(collection.external_id) if collection else None,
            browsers=list(body.browsers) if body.browsers else None,
            viewport_width=body.viewport.width if body.viewport else None,
            viewport_height=body.viewport.height if body.viewport else None,
        ),
        # Every run is a genuinely new TestRun (no rerun/idempotency key the
        # way suite-{journey_id}-{attempt} has) — the id only needs to be
        # unique, never deterministic/replayable.
        id=f"execution-{application.external_id}-{uuid.uuid4()}",
        task_queue=EXECUTION_TASK_QUEUE,
    )
    return {"started": True}


@app.post(
    "/applications/{external_id}/test-runs/{test_run_external_id}/cancel",
    response_model=TestRunRead,
)
async def cancel_test_run(
    external_id: uuid.UUID,
    test_run_external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
    background_tasks: BackgroundTasks,
) -> TestRunRead:
    """Stops a pending/running run. The database decides, Temporal follows:
    the run and every unfinished result are committed "cancelled" under the
    run's row lock first (`domain.apply_test_run_cancel` — finished results
    keep their outcome, and no later worker write can overwrite a cancel),
    so the response already shows the run cancelled. Only then is its
    workflow cancelled, best-effort like `pause_discovery_run`: the execution
    worker also watches the run's row and kills its Playwright processes
    within seconds, so a Temporal hiccup never leaves the cancel undone."""
    application = _get_org_application(session, organization_id, external_id)
    test_run_pk = session.exec(
        select(TestRun.id).where(
            TestRun.external_id == test_run_external_id,
            TestRun.application_id == application.id,
        )
    ).first()
    if test_run_pk is None:
        raise HTTPException(status_code=404, detail="test run not found")
    test_run = lock_test_run(session, test_run_pk)
    assert test_run is not None
    if test_run.status not in CANCELLABLE_TEST_RUN_STATUSES:
        session.rollback()
        raise HTTPException(status_code=409, detail="test run is not in progress")
    apply_test_run_cancel(session, test_run)
    record_activity(
        session,
        user,
        "test_runs",
        f"Cancelled test run #{test_run.run_number} on {application.name}",
        application=application,
        outcome="stopped",
    )
    session.commit()
    workflow_id = test_run.workflow_id

    if workflow_id is not None:
        try:
            client = await get_temporal_client()
            await client.get_workflow_handle(workflow_id).cancel()
        except Exception:  # noqa: BLE001 — the cancel already stands in the database
            logger.warning(
                "cancel_test_run: test_run_id=%s workflow %s could not be cancelled in Temporal",
                test_run_external_id,
                workflow_id,
                exc_info=True,
            )
    return await get_test_run(
        external_id, test_run_external_id, session, organization_id, background_tasks
    )


@app.post("/admin/cleanup/run", status_code=202)
async def trigger_cleanup(admin: CurrentAdminDep) -> dict[str, bool]:
    """Manual purge trigger — same CleanupWorkflow the daily 06:00 IST
    Schedule (`api/scripts/create_cleanup_schedule.py`) runs, folded onto
    execution-worker's task queue (no dedicated maintenance worker/deployment;
    see that worker's registered workflows). Unique per-call id (not the
    Schedule's fixed `cleanup-deleted-applications` id) so a manual run never
    collides with a same-day scheduled run."""
    client = await get_temporal_client()
    if not await has_pollers(client, EXECUTION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="EXECUTION_UNAVAILABLE")
    await client.start_workflow(
        CleanupWorkflow.run,
        id=f"cleanup-manual-{uuid.uuid4()}",
        task_queue=EXECUTION_TASK_QUEUE,
    )
    return {"started": True}


@app.post("/admin/reconcile-stale-runs/run", status_code=202)
async def trigger_stale_run_reconciliation(admin: CurrentAdminDep) -> dict[str, bool]:
    """Manual trigger for the same `ReconcileStaleTestRunsWorkflow` the
    every-15-min Schedule (`api/scripts/create_stale_test_run_reconciliation_schedule.py`)
    runs — force-completes any `TestRun` stuck `"running"` past
    `TEST_RUN_STALE_AFTER` without waiting for the next scheduled tick.
    Unique per-call id, same convention as `trigger_cleanup` above."""
    client = await get_temporal_client()
    if not await has_pollers(client, EXECUTION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="EXECUTION_UNAVAILABLE")
    await client.start_workflow(
        ReconcileStaleTestRunsWorkflow.run,
        id=f"reconcile-stale-test-runs-manual-{uuid.uuid4()}",
        task_queue=EXECUTION_TASK_QUEUE,
    )
    return {"started": True}


# `has_pollers` above is only checked before starting the workflow — a
# worker that crashes right after leaves the TestRun sitting at "running"
# with nothing to explain why (same staleness-window gap `generation-status`/
# `discovery-status` close for their own workers). Polled separately so
# RunsTab can stop spinning once the worker is confirmed gone.
@app.get("/applications/{external_id}/execution-status")
async def execution_status(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> dict[str, bool]:
    _get_org_application(session, organization_id, external_id)
    client = await get_temporal_client()
    return {"available": await has_pollers(client, EXECUTION_TASK_QUEUE)}


# --------------------------------------------------------------------------
# Schedules feature — user-created recurring triggers for "Run All Tests".
#
# Source of truth split: Postgres owns what the user authored (name,
# cadence fields); Temporal owns whether it's firing (`Schedule.enabled` is
# a cached projection of `ScheduleState.paused`). Every mutation calls
# Temporal first, then commits Postgres — an ahead-of-Temporal-only residue
# is a harmless no-op (the fire-time gate returns `schedule_unavailable`);
# the reverse order's residue would be an invisible, permanently-non-firing
# DB row. See `list_schedules` (below) for the reconciliation read and
# `create_schedule`/`update_schedule` for the compensating actions on a
# post-Temporal-success Postgres commit failure.
#
# Accepted v1 limitation: no custom worker-down timeout is set on the
# Schedule's action (`_build_schedule_action`) — if the execution worker is
# offline at fire time, Temporal creates the workflow and its first task
# simply stays pending until a worker polls it. Because the schedule's own
# `overlap=SKIP` policy treats that stuck-open occurrence as "still
# running," every occurrence that would fire during the outage is skipped,
# not queued or backfired — only the first occurrence that fired at
# outage-start ever actually runs, once a worker returns. See
# `schedule_spec.build_schedule_policy`'s docstring for the full mechanism.
# --------------------------------------------------------------------------


class ScheduleCreate(RunTargetFields):
    """No `time_zone` — every new schedule (manual or auto-seeded) gets
    `SCHEDULE_DEFAULT_TIME_ZONE` unconditionally, see `create_schedule`
    below. `ScheduleUpdate.time_zone` still exists for an explicit PATCH
    override; there is just no create-time input for it anymore."""

    name: str
    cadence_type: str
    hour: int | None = None
    minute: int | None = None
    days_of_week: list[int] = []
    day_of_month: int | None = None
    cron_expression: str | None = None
    # `ApplicationEnvironment` id the schedule's runs target; unset = the
    # application's own (default) environment.
    environment_id: uuid.UUID | None = None
    # `TestCollection` ("Test suite") external id the schedule runs; unset =
    # every current test case, as before.
    test_collection_id: uuid.UUID | None = None


class ScheduleUpdate(RunTargetFields):
    """Every field optional — PATCH-merge, only non-None values applied,
    same convention as TestDataEntryUpdate. The merged result is then
    re-validated as a whole by `validate_cadence` (never just the supplied
    fields), so switching cadence_type without supplying the fields the new
    cadence needs is a clean 422 rather than a half-migrated row. No
    optimistic concurrency control (no version/ETag) — concurrent PATCHes
    are last-`commit()`-wins, an accepted low-severity v1 race."""

    name: str | None = None
    cadence_type: str | None = None
    hour: int | None = None
    minute: int | None = None
    days_of_week: list[int] | None = None
    day_of_month: int | None = None
    cron_expression: str | None = None
    time_zone: str | None = None
    # Unlike the fields above, an explicit null here is meaningful — it moves
    # the schedule back to the default environment — so it is applied whenever
    # the key is present in the request (`model_fields_set`).
    environment_id: uuid.UUID | None = None
    # Same: explicit null moves the schedule back to "all test cases", while an
    # omitted key leaves the suite alone (so a cadence-only edit keeps it).
    test_collection_id: uuid.UUID | None = None


class ScheduleRead(BaseModel):
    id: uuid.UUID
    name: str
    cadence_type: str
    hour: int | None
    minute: int | None
    days_of_week: list[int]
    day_of_month: int | None
    cron_expression: str | None
    time_zone: str
    enabled: bool
    cadence_label: str
    next_run_at: datetime | None
    created_by_name: str | None
    created_at: datetime
    # None = the application's own (default) environment; `environment_name`
    # is then the application's own environment label.
    environment_id: uuid.UUID | None = None
    environment_name: str = ""
    # None = every current test case. The name is read live, so a rename shows.
    test_collection_id: uuid.UUID | None = None
    test_collection_name: str | None = None
    # What this schedule's runs use; Chrome at 1280x720 when none was chosen.
    browsers: list[str] = [DEFAULT_BROWSER]
    viewport_width: int = DEFAULT_VIEWPORT_WIDTH
    viewport_height: int = DEFAULT_VIEWPORT_HEIGHT


def _to_schedule_read(
    schedule: Schedule, *, enabled: bool, next_run_at: datetime | None, session: Session
) -> ScheduleRead:
    environment = (
        session.get(ApplicationEnvironment, schedule.environment_id)
        if schedule.environment_id is not None
        else None
    )
    application = session.get(Application, schedule.application_id)
    collection = (
        session.get(TestCollection, schedule.test_collection_id)
        if schedule.test_collection_id is not None
        else None
    )
    return ScheduleRead(
        browsers=schedule.browsers or [DEFAULT_BROWSER],
        viewport_width=schedule.viewport_width or DEFAULT_VIEWPORT_WIDTH,
        viewport_height=schedule.viewport_height or DEFAULT_VIEWPORT_HEIGHT,
        test_collection_id=collection.external_id if collection else None,
        test_collection_name=collection.name if collection else None,
        environment_id=environment.external_id if environment else None,
        environment_name=(
            environment.name if environment else (application.environment if application else "")
        ),
        id=schedule.external_id,
        name=schedule.name,
        cadence_type=schedule.cadence_type,
        hour=schedule.hour,
        minute=schedule.minute,
        days_of_week=schedule.days_of_week,
        day_of_month=schedule.day_of_month,
        cron_expression=schedule.cron_expression,
        time_zone=schedule.time_zone,
        enabled=enabled,
        cadence_label=build_cadence_label(schedule),
        next_run_at=next_run_at,
        created_by_name=schedule.created_by_name,
        created_at=schedule.created_at,
    )


def _get_org_schedule(
    session: Session, organization_id: uuid.UUID, external_id: uuid.UUID
) -> Schedule:
    """Same two-hop org check `_get_org_application`'s siblings use for a
    child row that carries no organization_id of its own."""
    schedule = session.exec(
        select(Schedule).where(
            Schedule.external_id == external_id,
            Schedule.deleted_at.is_(None),  # type: ignore[attr-defined]
        )
    ).first()
    application = session.get(Application, schedule.application_id) if schedule else None
    if application is not None and application.deleted_at is not None:
        application = None
    require_application(session, application, organization_id, "schedule not found")
    return schedule


def _build_schedule_action(
    schedule: Schedule, application_external_id: uuid.UUID
) -> ScheduleActionStartWorkflow:
    """The Temporal action for a schedule. Rebuilt on every update, not
    just create — the workflow args carry the schedule's *name*, which
    becomes the run's `triggered_by_name` snapshot, so a rename has to
    propagate. No execution_timeout/run_timeout set — see this module's own
    accepted-limitation note above."""
    return ScheduleActionStartWorkflow(
        ScheduledExecutionWorkflow.run,
        ScheduledExecutionWorkflowInput(
            application_id=str(application_external_id),
            schedule_id=str(schedule.external_id),
            schedule_name=schedule.name,
        ),
        # Temporal appends the scheduled time to this id, so each occurrence
        # gets a distinct, meaningful workflow id without a uuid here.
        id=f"scheduled-execution-{schedule.external_id}",
        task_queue=EXECUTION_TASK_QUEUE,
    )


async def _list_temporal_schedule_states(
    client: TemporalClient,
) -> dict[str, tuple[bool, datetime | None] | None] | None:
    """{temporal_schedule_id: (enabled, next_run_at)} for every schedule
    Temporal knows about, via one `list_schedules()` call — confirmed
    working on this deployment (verified directly: `ScheduleListInfo.
    next_action_times` and `ScheduleListSchedule.state.paused` both come
    back fully populated), so this is a single RPC rather than one
    `describe()` per row.

    A value of `None` for a *present* key means the schedule exists but its
    `info`/`schedule` sub-objects came back empty (the SDK types both
    optional, for servers without advanced visibility) — deliberately NOT
    the same as the key being *absent* entirely, which is what the caller's
    NOT_FOUND-as-proof-of-deletion logic keys off. Conflating the two would
    auto-delete a schedule that still exists just because one round of
    visibility data happened to be incomplete for it.

    Returns `None` (the whole dict) if Temporal itself is unreachable, so
    the caller can degrade the entire response to cached values instead of
    500ing."""
    try:
        states: dict[str, tuple[bool, datetime | None] | None] = {}
        async for entry in await client.list_schedules():
            if entry.info is None or entry.schedule is None:
                states[entry.id] = None
                continue
            next_times = entry.info.next_action_times
            states[entry.id] = (
                not entry.schedule.state.paused,
                next_times[0] if next_times else None,
            )
        return states
    except (RPCError, RuntimeError):
        logger.warning("could not list Temporal schedules — falling back to cached values")
        return None


async def _describe_schedule_state(
    client: TemporalClient, schedule: Schedule
) -> tuple[bool, datetime | None]:
    """(enabled, next_run_at) straight from Temporal for a single schedule
    — used right after create/update/enable/disable, where only one row is
    affected so a single `describe()` RPC is cheap (the list endpoint above
    uses `list_schedules()` instead, precisely to avoid N of these).
    Degrades to the cached column rather than failing the whole response;
    the fallback value is never written back to the DB."""
    try:
        description = await client.get_schedule_handle(schedule.temporal_schedule_id).describe()
    except (RPCError, RuntimeError):
        logger.warning(
            "could not describe Temporal schedule %s — falling back to the cached "
            "`enabled` value",
            schedule.temporal_schedule_id,
        )
        return schedule.enabled, None
    next_times = description.info.next_action_times
    return (not description.schedule.state.paused), (next_times[0] if next_times else None)


@app.get("/applications/{external_id}/schedules", response_model=list[ScheduleRead])
async def list_schedules(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[ScheduleRead]:
    application = _get_org_application(session, organization_id, external_id)
    schedules = session.exec(
        select(Schedule)
        .where(
            Schedule.application_id == application.id,
            Schedule.deleted_at.is_(None),  # type: ignore[attr-defined]
        )
        .order_by(Schedule.created_at.desc())  # type: ignore[arg-type]
    ).all()
    if not schedules:
        return []

    client = await get_temporal_client()
    states = await _list_temporal_schedule_states(client)

    results: list[ScheduleRead] = []
    dirty = False
    for schedule in schedules:
        if states is None:
            results.append(_to_schedule_read(schedule, enabled=schedule.enabled, next_run_at=None, session=session))
            continue
        if schedule.temporal_schedule_id not in states:
            # NOT_FOUND-as-proof-of-deletion: the *key itself* is absent,
            # meaning Temporal genuinely has no schedule with this id
            # (deleted directly in Temporal, or residue from a failed
            # Delete's Postgres commit) — soft-delete it as a side effect
            # of observing this, same unified policy every mutation
            # endpoint below uses. Not the same as the key being present
            # with a `None` value (see `_list_temporal_schedule_states`).
            schedule.deleted_at = datetime.now(UTC)
            session.add(schedule)
            dirty = True
            continue
        state = states[schedule.temporal_schedule_id]
        if state is None:
            # Exists, but this round's visibility data was incomplete —
            # degrade this one row to its cached value, not a deletion.
            results.append(_to_schedule_read(schedule, enabled=schedule.enabled, next_run_at=None, session=session))
            continue
        enabled, next_run_at = state
        if schedule.enabled != enabled:
            schedule.enabled = enabled
            session.add(schedule)
            dirty = True
        results.append(_to_schedule_read(schedule, enabled=enabled, next_run_at=next_run_at, session=session))
    if dirty:
        session.commit()
    return results


async def _create_schedule_row(
    session: Session,
    application: Application,
    *,
    name: str,
    cadence_type: str,
    hour: int | None,
    minute: int | None,
    days_of_week: list[int],
    day_of_month: int | None,
    cron_expression: str | None,
    time_zone: str,
    enabled: bool,
    created_by_name: str | None,
    # Gets the run-completed email for this schedule's runs. None for the
    # seeded defaults, which have no owner.
    created_by_user_id: uuid.UUID | None = None,
    environment_id: uuid.UUID | None = None,
    test_collection_id: uuid.UUID | None = None,
    browsers: list[str] | None = None,
    viewport_width: int | None = None,
    viewport_height: int | None = None,
) -> Schedule:
    """Row + matching Temporal Schedule, shared by the user-triggered
    `create_schedule` endpoint and default-schedule seeding at Application
    creation time. Raises `ScheduleSpecError` / `IntegrityError` /
    `RPCError`|`RuntimeError` on failure — callers decide how to react (HTTP
    error for the endpoint, best-effort skip for default seeding)."""
    validate_cadence(
        cadence_type=cadence_type,
        hour=hour,
        minute=minute,
        days_of_week=days_of_week,
        day_of_month=day_of_month,
        cron_expression=cron_expression,
        time_zone=time_zone,
    )

    schedule = Schedule(
        application_id=application.id,
        name=name,
        cadence_type=cadence_type,
        hour=hour,
        minute=minute,
        days_of_week=days_of_week,
        day_of_month=day_of_month,
        cron_expression=cron_expression,
        time_zone=time_zone,
        enabled=enabled,
        temporal_schedule_id="",  # set below, derived from external_id
        created_by_name=created_by_name,
        created_by_user_id=created_by_user_id,
        environment_id=environment_id,
        test_collection_id=test_collection_id,
        browsers=browsers,
        viewport_width=viewport_width,
        viewport_height=viewport_height,
    )
    schedule.temporal_schedule_id = f"app-schedule-{schedule.external_id}"
    session.add(schedule)
    try:
        # Flush (not commit): surfaces the partial-unique-index violation on
        # (application_id, name) before anything is created in Temporal.
        # Postgres's row lock on the pending insert is also what makes two
        # concurrent same-name creates safe — the second request blocks
        # here, before it ever reaches `create_schedule` below, so no
        # duplicate Temporal Schedule can be created this way.
        session.flush()
    except IntegrityError:
        session.rollback()
        raise

    client = await get_temporal_client()
    try:
        await client.create_schedule(
            schedule.temporal_schedule_id,
            TemporalSchedule(
                action=_build_schedule_action(schedule, application.external_id),
                spec=build_schedule_spec(schedule),
                policy=build_schedule_policy(),
                state=ScheduleState(paused=not enabled),
            ),
        )
    except (RPCError, RuntimeError):
        session.rollback()
        raise

    try:
        session.commit()
    except Exception:
        # Temporal succeeded but the Postgres commit failed — best-effort
        # compensating cleanup using the deterministic id (no ambiguity
        # about which Temporal object to remove). If this also fails, the
        # orphan is swept later by `purge_orphan_schedules.py` (confirmed
        # viable — see the migration/spike notes); the log line is the
        # immediate operator-visible signal either way.
        try:
            await client.get_schedule_handle(schedule.temporal_schedule_id).delete()
        except (RPCError, RuntimeError):
            logger.error(
                "orphaned Temporal schedule %s: create's Postgres commit failed and "
                "the compensating delete also failed",
                schedule.temporal_schedule_id,
            )
        raise

    session.refresh(schedule)
    return schedule


_DEFAULT_SCHEDULE_SPECS: list[dict[str, object]] = [
    {
        "name": "Nightly Regression",
        "cadence_type": "daily",
        "hour": 2,
        "minute": 0,
        "days_of_week": [],
        "day_of_month": None,
        "cron_expression": None,
    },
    {
        "name": "Weekly Regression",
        "cadence_type": "weekly",
        "hour": 2,
        "minute": 0,
        "days_of_week": [1],  # Monday — Schedule's own 0=Sun..6=Sat numbering
        "day_of_month": None,
        "cron_expression": None,
    },
    {
        "name": "Monthly Regression",
        "cadence_type": "monthly",
        "hour": 2,
        "minute": 0,
        "days_of_week": [],
        "day_of_month": 1,
        "cron_expression": None,
    },
]


async def _seed_default_schedules(session: Session, application: Application) -> None:
    """Three ready-made-but-disabled schedules on every new Application, so
    a team can flip one on immediately without hand-configuring cadence.
    Best-effort per schedule — same "must never block the primary action"
    philosophy as delete_application's own pause-on-delete: a Temporal
    hiccup here must not fail Application creation, which the user is
    actively waiting on."""
    for spec in _DEFAULT_SCHEDULE_SPECS:
        try:
            await _create_schedule_row(
                session,
                application,
                time_zone=SCHEDULE_DEFAULT_TIME_ZONE,
                enabled=False,
                created_by_name=None,
                **spec,  # type: ignore[arg-type]
            )
        except (ScheduleSpecError, IntegrityError, RPCError, RuntimeError):
            logger.warning(
                "could not seed default schedule %r for application %s",
                spec["name"],
                application.external_id,
            )


def _record_schedule_activity(session: Session, user: PlatformUser, schedule: Schedule, verb: str) -> None:
    application = session.get(Application, schedule.application_id)
    assert application is not None
    record_activity(
        session,
        user,
        "test_runs",
        f"{verb} schedule {schedule.name} on {application.name}",
        application=application,
    )


@app.post(
    "/applications/{external_id}/schedules", response_model=ScheduleRead, status_code=201
)
async def create_schedule(
    external_id: uuid.UUID,
    payload: ScheduleCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> ScheduleRead:
    """Deliberately does NOT `has_pollers` check (unlike `trigger_test_run`/
    `trigger_schedule_now`): a schedule created now to fire at 2am has no
    business failing because the execution worker happens to be restarting
    right now — see this module's accepted-limitation note above."""
    application = _get_org_application(session, organization_id, external_id)
    environment = (
        _get_environment_or_404(session, application, payload.environment_id)
        if payload.environment_id
        else None
    )
    collection = (
        _get_runnable_collection_or_error(session, application, payload.test_collection_id)
        if payload.test_collection_id
        else None
    )

    try:
        schedule = await _create_schedule_row(
            session,
            application,
            name=payload.name,
            cadence_type=payload.cadence_type,
            hour=payload.hour,
            minute=payload.minute,
            days_of_week=payload.days_of_week,
            day_of_month=payload.day_of_month,
            cron_expression=payload.cron_expression,
            time_zone=SCHEDULE_DEFAULT_TIME_ZONE,
            enabled=True,
            created_by_name=user.name,
            created_by_user_id=user.id,
            environment_id=environment.id if environment else None,
            test_collection_id=collection.id if collection else None,
            browsers=normalize_browsers(payload.browsers) if payload.browsers else None,
            viewport_width=payload.viewport.width if payload.viewport else None,
            viewport_height=payload.viewport.height if payload.viewport else None,
        )
    except ScheduleSpecError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except IntegrityError:
        raise HTTPException(
            status_code=409, detail="a schedule with this name already exists"
        ) from None
    except (RPCError, RuntimeError) as exc:
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc
    _record_schedule_activity(session, user, schedule, "Created")
    session.commit()

    client = await get_temporal_client()
    enabled, next_run_at = await _describe_schedule_state(client, schedule)
    return _to_schedule_read(schedule, enabled=enabled, next_run_at=next_run_at, session=session)


@app.patch("/schedules/{external_id}", response_model=ScheduleRead)
async def update_schedule(
    external_id: uuid.UUID,
    payload: ScheduleUpdate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> ScheduleRead:
    schedule = _get_org_schedule(session, organization_id, external_id)
    application = session.get(Application, schedule.application_id)
    assert application is not None

    # Captured before mutating — needed to revert Temporal if the Postgres
    # commit below fails after Temporal already accepted the new spec.
    previous_action = _build_schedule_action(schedule, application.external_id)
    previous_spec = build_schedule_spec(schedule)
    previous_policy = build_schedule_policy()

    for field_name in (
        "name",
        "cadence_type",
        "hour",
        "minute",
        "days_of_week",
        "day_of_month",
        "cron_expression",
        "time_zone",
    ):
        value = getattr(payload, field_name)
        if value is not None:
            setattr(schedule, field_name, value)
    if "environment_id" in payload.model_fields_set:
        # The run reads its environment from this row when it starts
        # (`_prepare_test_run_sync`), so no Temporal action change is needed.
        schedule.environment_id = (
            _get_environment_or_404(session, application, payload.environment_id).id
            if payload.environment_id
            else None
        )
    # Like the environment, read from this row when the run starts
    # (`_prepare_test_run_sync`), so no Temporal action change is needed. An
    # explicit null puts the schedule back on Chrome at 1280x720.
    if "browsers" in payload.model_fields_set:
        schedule.browsers = normalize_browsers(payload.browsers) if payload.browsers else None
    if "viewport" in payload.model_fields_set:
        schedule.viewport_width = payload.viewport.width if payload.viewport else None
        schedule.viewport_height = payload.viewport.height if payload.viewport else None
    if "test_collection_id" in payload.model_fields_set:
        # Like the environment, read from this row when the run starts
        # (`_prepare_test_run_sync`), so no Temporal action change is needed.
        schedule.test_collection_id = (
            _get_runnable_collection_or_error(session, application, payload.test_collection_id).id
            if payload.test_collection_id
            else None
        )
    # Clear the fields the (possibly new) cadence type doesn't use, so a
    # daily schedule edited from a weekly one doesn't keep stale days.
    if schedule.cadence_type != "weekly":
        schedule.days_of_week = []
    if schedule.cadence_type != "monthly":
        schedule.day_of_month = None
    if schedule.cadence_type != "custom_cron":
        schedule.cron_expression = None
    else:
        schedule.hour = None
        schedule.minute = None

    try:
        # Validates the *merged* row, never just the supplied fields — see
        # ScheduleUpdate's own docstring.
        validate_cadence(
            cadence_type=schedule.cadence_type,
            hour=schedule.hour,
            minute=schedule.minute,
            days_of_week=schedule.days_of_week,
            day_of_month=schedule.day_of_month,
            cron_expression=schedule.cron_expression,
            time_zone=schedule.time_zone,
        )
    except ScheduleSpecError as exc:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from None

    schedule.updated_at = datetime.now(UTC)
    session.add(schedule)
    _record_schedule_activity(session, user, schedule, "Edited")
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="a schedule with this name already exists"
        ) from None

    new_action = _build_schedule_action(schedule, application.external_id)
    new_spec = build_schedule_spec(schedule)
    new_policy = build_schedule_policy()

    def _updater(input: ScheduleUpdateInput) -> TemporalScheduleUpdate:
        # `state` is carried over from Temporal's *live* description at the
        # moment this callback runs, never rebuilt — Temporal owns
        # paused-ness (see this module's source-of-truth note), so editing a
        # disabled schedule's time must not silently re-enable it. This also
        # means a concurrent enable/disable can never be undone by a racing
        # PATCH: whichever pause state is current when this callback
        # executes is what gets preserved.
        return TemporalScheduleUpdate(
            schedule=TemporalSchedule(
                action=new_action,
                spec=new_spec,
                policy=new_policy,
                state=input.description.schedule.state,
            )
        )

    client = await get_temporal_client()
    try:
        await client.get_schedule_handle(schedule.temporal_schedule_id).update(_updater)
    except RPCError as exc:
        session.rollback()
        if exc.status == RPCStatusCode.NOT_FOUND:
            # Disappeared between read and write (raced with a DELETE) —
            # soft-delete the row as a side effect of observing this, same
            # unified NOT_FOUND policy as the GET reconciliation above.
            schedule.deleted_at = datetime.now(UTC)
            session.add(schedule)
            session.commit()
            raise HTTPException(status_code=404, detail="schedule not found") from None
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc
    except RuntimeError as exc:
        session.rollback()
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc

    try:
        session.commit()
    except Exception:
        try:

            def _revert(input: ScheduleUpdateInput) -> TemporalScheduleUpdate:
                return TemporalScheduleUpdate(
                    schedule=TemporalSchedule(
                        action=previous_action,
                        spec=previous_spec,
                        policy=previous_policy,
                        state=input.description.schedule.state,
                    )
                )

            await client.get_schedule_handle(schedule.temporal_schedule_id).update(_revert)
        except (RPCError, RuntimeError):
            logger.error(
                "Temporal schedule %s diverged from Postgres: update's Postgres commit "
                "failed and the compensating revert also failed — needs manual "
                "reconciliation",
                schedule.temporal_schedule_id,
            )
        raise

    session.refresh(schedule)
    enabled, next_run_at = await _describe_schedule_state(client, schedule)
    return _to_schedule_read(schedule, enabled=enabled, next_run_at=next_run_at, session=session)


@app.delete("/schedules/{external_id}", status_code=204)
async def delete_schedule(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> None:
    """Idempotent: a second DELETE against an already-deleted (or
    already-auto-healed) schedule still returns 204 — `RPCError` NOT_FOUND
    from `handle.delete()` is treated the same as success, not an error
    (mirrors `create_cleanup_schedule.py`'s ALREADY_EXISTS tolerance for
    create). This is what makes retrying a timed-out DELETE actually safe.

    Hard-deletes the *Temporal* Schedule (it's the live object, nothing
    historical about it) while soft-deleting the Postgres row (history — a
    TestRun.schedule_id FK may point here). An in-progress execution that
    this schedule already fired is untouched either way — it's a fully
    decoupled child workflow by the time it's running."""
    schedule = _get_org_schedule(session, organization_id, external_id)

    client = await get_temporal_client()
    try:
        await client.get_schedule_handle(schedule.temporal_schedule_id).delete()
    except RPCError as exc:
        if exc.status != RPCStatusCode.NOT_FOUND:
            raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc

    schedule.deleted_at = datetime.now(UTC)
    session.add(schedule)
    _record_schedule_activity(session, user, schedule, "Deleted")
    session.commit()


@app.post("/schedules/{external_id}/enable", response_model=ScheduleRead)
async def enable_schedule(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> ScheduleRead:
    schedule = _get_org_schedule(session, organization_id, external_id)
    client = await get_temporal_client()
    try:
        await client.get_schedule_handle(schedule.temporal_schedule_id).unpause()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            schedule.deleted_at = datetime.now(UTC)
            session.add(schedule)
            session.commit()
            raise HTTPException(status_code=404, detail="schedule not found") from None
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc

    schedule.enabled = True
    session.add(schedule)
    _record_schedule_activity(session, user, schedule, "Turned on")
    # If this commit fails, the next GET's list_schedules() reconciliation
    # self-heals the cached column back to the true (now unpaused) state.
    session.commit()
    session.refresh(schedule)
    enabled, next_run_at = await _describe_schedule_state(client, schedule)
    return _to_schedule_read(schedule, enabled=enabled, next_run_at=next_run_at, session=session)


@app.post("/schedules/{external_id}/disable", response_model=ScheduleRead)
async def disable_schedule(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> ScheduleRead:
    schedule = _get_org_schedule(session, organization_id, external_id)
    client = await get_temporal_client()
    try:
        await client.get_schedule_handle(schedule.temporal_schedule_id).pause()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            schedule.deleted_at = datetime.now(UTC)
            session.add(schedule)
            session.commit()
            raise HTTPException(status_code=404, detail="schedule not found") from None
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc

    schedule.enabled = False
    session.add(schedule)
    _record_schedule_activity(session, user, schedule, "Turned off")
    session.commit()
    session.refresh(schedule)
    enabled, next_run_at = await _describe_schedule_state(client, schedule)
    return _to_schedule_read(schedule, enabled=enabled, next_run_at=next_run_at, session=session)


def _get_runnable_collection_or_error(
    session: Session, application: Application, collection_id: uuid.UUID | None
) -> TestCollection:
    """The suite a schedule is saved against: 404 unless it is this
    application's, 409 `COLLECTION_EMPTY` when it has nothing to run now —
    the same answers a manual suite run gives. (It can still empty out later;
    the fire-time gate then skips, see `check_schedule_gate_activity`.)"""
    assert collection_id is not None
    collection = get_collection_for_run(session, application, collection_id)
    resolve_runnable_asset_ids(session, application, collection)
    return collection


# The statuses that mean "an execution is in flight for this Application" —
# same vocabulary check_schedule_gate_activity uses.
#
# ponytail: duplicated here rather than imported, since the gate lives in
# the execution worker (apps/workers/execution), which this API process
# doesn't depend on. A fuller version would move this tuple + the query
# into packages/domain and have both call it.
_IN_PROGRESS_TEST_RUN_STATUSES = ("pending", "running")


@app.post("/schedules/{external_id}/run-now", status_code=202)
async def trigger_schedule_now(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> dict[str, bool]:
    """Goes through `handle.trigger()`, not `client.start_workflow` — so a
    "Run now" takes the exact same gated path a real occurrence takes, gets
    counted in the schedule's own recent_actions, and obeys the same SKIP
    overlap policy. One path, not two.

    A `202` here is never a guarantee an execution actually starts:
    `ScheduledExecutionWorkflow`'s own fire-time gate is the sole authority,
    and it runs *after* this returns. The in-progress check below is
    advisory UX only (so the button doesn't silently no-op when the
    Application is already busy) — another execution can start in the
    window between this check and the gate's own re-check, in which case
    the gate skips it, same as any other scheduled-vs-manual overlap."""
    schedule = _get_org_schedule(session, organization_id, external_id)
    if schedule.test_collection_id is not None:
        # Same save-time check as create/edit: an emptied suite is a 409 here,
        # not a 202 followed by a gate skip nobody sees.
        suite_application = session.get(Application, schedule.application_id)
        suite = session.get(TestCollection, schedule.test_collection_id)
        assert suite_application is not None and suite is not None
        resolve_runnable_asset_ids(session, suite_application, suite)
    active = session.exec(
        select(TestRun.id)
        .where(
            TestRun.application_id == schedule.application_id,
            TestRun.status.in_(_IN_PROGRESS_TEST_RUN_STATUSES),  # type: ignore[attr-defined]
        )
        .limit(1)
    ).first()
    if active is not None:
        raise HTTPException(status_code=409, detail="EXECUTION_IN_PROGRESS")

    client = await get_temporal_client()
    if not await has_pollers(client, EXECUTION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="EXECUTION_UNAVAILABLE")

    try:
        await client.get_schedule_handle(schedule.temporal_schedule_id).trigger()
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            schedule.deleted_at = datetime.now(UTC)
            session.add(schedule)
            session.commit()
            raise HTTPException(status_code=404, detail="schedule not found") from None
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="SCHEDULE_BACKEND_UNAVAILABLE") from exc

    # The run itself shows as the schedule's; this says who pressed Run now.
    _record_schedule_activity(session, user, schedule, "Ran")
    session.commit()
    return {"started": True}


class TestRunCursorPageRead(BaseModel):
    items: list[TestRunRead]
    next_cursor: str | None


@app.get("/applications/{external_id}/test-runs", response_model=TestRunCursorPageRead)
def list_test_runs(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    cursor: uuid.UUID | None = None,
    limit: int = 10,
    q: str | None = None,
) -> TestRunCursorPageRead:
    """Keyset-paginated on the `id` PK (Application Workspace feature's Runs
    tab) — every run for an Application is kept forever (immutable history)
    and this list is polled every 1.5s while new runs land, so an
    OFFSET-based page could duplicate/skip rows as they shift underneath a
    poll; a keyset cursor can't, since it's anchored to a specific row
    rather than a position. `id` (not `created_at`) is the keyset column
    because it's a uuid7 — already time-sortable by construction (see
    `TestRun.id`'s `uuidv7()` default) — and unique, so no tiebreaker is
    needed for rows created in the same instant. The frontend keeps its own
    stack of previously-seen cursors for "Previous" rather than this
    endpoint supporting a reverse direction.

    `q`, when set, filters (before pagination) by a case-insensitive
    substring match against `suite_name` (the Test Run column) or
    `triggered_by_name` (the Triggered By column) — same `q` convention as
    `get_test_suite_status`. ponytail: a Full Suite run's displayed name
    ("Full Suite Run") is synthesized at read time, not a stored column, so
    searching that literal text won't match — searching the run number or
    a custom suite name does."""
    application = _get_org_application(session, organization_id, external_id)
    # Never a real, user-triggered run — see _INTERNAL_VERIFICATION_TRIGGER_NAME.
    query = select(TestRun).where(
        TestRun.application_id == application.id,
        TestRun.triggered_by_name.is_distinct_from(_INTERNAL_VERIFICATION_TRIGGER_NAME),  # type: ignore[union-attr]
    )
    if cursor is not None:
        query = query.where(TestRun.id < cursor)  # type: ignore[arg-type]
    if q:
        needle = f"%{q.strip()}%"
        query = query.where(
            or_(
                TestRun.suite_name.ilike(needle),  # type: ignore[union-attr]
                TestRun.triggered_by_name.ilike(needle),  # type: ignore[union-attr]
            )
        )
    test_runs = session.exec(
        query.order_by(TestRun.id.desc()).limit(limit)  # type: ignore[arg-type]
    ).all()
    next_cursor = str(test_runs[-1].id) if len(test_runs) == limit else None
    return TestRunCursorPageRead(
        items=[_to_test_run_read(tr, results=None) for tr in test_runs],
        next_cursor=next_cursor,
    )


class AllureReportUrlRead(BaseModel):
    url: str


@app.get(
    "/applications/{external_id}/test-runs/{test_run_external_id}/allure-report",
    response_model=AllureReportUrlRead,
)
def get_test_run_allure_report(
    external_id: uuid.UUID,
    test_run_external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    _not_viewer: CurrentUserDep,
) -> AllureReportUrlRead:
    """A short-lived presigned URL for the run's single-file Allure report.
    Callers link to the app's own `/applications/:id/test-runs/:id/report`
    route (which signs in first, then calls this), never to the presigned
    URL directly — so a shared/emailed link never expires."""
    application = _get_org_application(session, organization_id, external_id, CONTRIBUTOR_ROLE)
    test_run = session.exec(
        select(TestRun).where(
            TestRun.external_id == test_run_external_id,
            TestRun.application_id == application.id,
        )
    ).first()
    if test_run is None or test_run.allure_report_key is None:
        raise HTTPException(status_code=404, detail="report not found")
    return AllureReportUrlRead(
        url=ObjectStore().presigned_get_url(
            test_run.allure_report_key, response_content_type="text/html"
        )
    )


# Flaky = a Scenario that flip-flops: over its last N finished results (this
# run's included) the outcome changes pass<->fail at least `FLAKY_MIN_FLIPS`
# times, and the latest change is among the last `FLAKY_RECENT_FLIP_RESULTS`
# results. So P F P is flaky, P P P F F is a regression (one flip), and
# P F P F P P P P P P has settled and stops flagging.
FLAKY_HISTORY_RUNS = 10
FLAKY_MIN_FLIPS = 2
FLAKY_RECENT_FLIP_RESULTS = 5
_FLAKY_PASS_STATUSES = frozenset({"passed"})
_FLAKY_FAIL_STATUSES = frozenset({"failed", "timed_out", "errored"})


def _is_flaky_sequence(outcomes: list[bool]) -> bool:
    """`outcomes` oldest to newest, True = passed. Flaky when it flips often
    enough and recently enough (see the constants above)."""
    flip_positions = [i for i in range(1, len(outcomes)) if outcomes[i] != outcomes[i - 1]]
    return (
        len(flip_positions) >= FLAKY_MIN_FLIPS
        and flip_positions[-1] >= len(outcomes) - FLAKY_RECENT_FLIP_RESULTS
    )


def _flaky_histories(
    session: Session, test_run: TestRun, results: list[TestResult]
) -> dict[uuid.UUID, list[bool]]:
    """`TestResult.scenario_id` -> outcome sequence (oldest to newest, True =
    passed) for each Scenario in `results` that is flaky as of `test_run`:
    this run's result plus the Application's earlier completed runs (most
    recent `FLAKY_HISTORY_RUNS` results per Scenario). `scenario_id` is the key
    because it survives a heal or regeneration, unlike `test_asset_id`.
    Cancelled runs, self-heal verification runs, unfinished results
    (pending/blocked/cancelled) and self-healed passes carry no flakiness
    signal and are skipped: a heal overwrites the failure it repaired, so
    counting it would read the healer's patching as flakiness (Self-healed has
    its own count). A result not yet finished itself is never flaky.

    ponytail: infra-caused `errored` is not told apart from a product failure
    (the DB has no infra marker), and a fail-then-pass inside one run is not
    seen because a rerun overwrites the `TestResult`. A fuller version would
    persist the first-attempt status / an attempts table."""
    current: dict[uuid.UUID, bool] = {}
    for r in results:
        if r.browser != DEFAULT_BROWSER:
            continue
        if r.status in _FLAKY_PASS_STATUSES and r.healed_test_asset_id is None:
            current[r.scenario_id] = True
        elif r.status in _FLAKY_FAIL_STATUSES:
            current[r.scenario_id] = False
    if not current:
        return {}

    ranked = (
        select(
            TestResult.scenario_id.label("scenario_id"),  # type: ignore[attr-defined]
            TestResult.status.label("status"),  # type: ignore[attr-defined]
            func.row_number()
            .over(
                partition_by=TestResult.scenario_id,
                order_by=TestRun.run_number.desc(),  # type: ignore[attr-defined]
            )
            .label("recency"),
        )
        .join(TestRun, TestResult.test_run_id == TestRun.id)  # type: ignore[arg-type]
        .where(
            TestRun.application_id == test_run.application_id,
            TestRun.status == "completed",
            TestRun.run_number < test_run.run_number,
            TestRun.triggered_by_name.is_distinct_from(_INTERNAL_VERIFICATION_TRIGGER_NAME),  # type: ignore[union-attr]
            # Flaky means the same conditions giving different outcomes, so only
            # earlier results on the same browser and window size count — a test
            # that passes at 1920 and fails at 1024 is a difference, not flakiness.
            TestResult.browser == DEFAULT_BROWSER,  # type: ignore[arg-type]
            TestRun.viewport_width == test_run.viewport_width,  # type: ignore[arg-type]
            TestRun.viewport_height == test_run.viewport_height,  # type: ignore[arg-type]
            TestResult.scenario_id.in_(current),  # type: ignore[attr-defined]
            TestResult.status.in_(_FLAKY_PASS_STATUSES | _FLAKY_FAIL_STATUSES),  # type: ignore[attr-defined]
            or_(
                TestResult.status != "passed",  # type: ignore[arg-type]
                TestResult.healed_test_asset_id.is_(None),  # type: ignore[union-attr]
            ),
        )
        .subquery()
    )
    # This run supplies one of the N slots, so only N-1 earlier results count.
    # Newest first from the query; reversed below to read oldest to newest.
    newest_first: dict[uuid.UUID, list[bool]] = {}
    for scenario_id, status, _recency in session.exec(
        select(ranked.c.scenario_id, ranked.c.status, ranked.c.recency)
        .where(ranked.c.recency <= FLAKY_HISTORY_RUNS - 1)
        .order_by(ranked.c.scenario_id, ranked.c.recency)
    ).all():
        newest_first.setdefault(scenario_id, []).append(status in _FLAKY_PASS_STATUSES)
    histories = {
        scenario_id: [*reversed(newest_first.get(scenario_id, [])), outcome]
        for scenario_id, outcome in current.items()
    }
    return {sid: seq for sid, seq in histories.items() if _is_flaky_sequence(seq)}


def _flaky_count_for_run(session: Session, test_run: TestRun) -> int:
    """Flaky Scenarios as of `test_run` — one definition for the Overview tab's
    and the Global overview's Flaky tiles."""
    results = session.exec(select(TestResult).where(TestResult.test_run_id == test_run.id)).all()
    return len(_flaky_histories(session, test_run, list(results)))


@app.get(
    "/applications/{external_id}/test-runs/{test_run_external_id}",
    response_model=TestRunRead,
)
async def get_test_run(
    external_id: uuid.UUID,
    test_run_external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    background_tasks: BackgroundTasks,
) -> TestRunRead:
    """The endpoint the frontend polls while a run is in flight (mirrors
    `list_test_suites`'s shape). Never waits on an LLM: an unknown failure
    returns its cleaned first line now, and its AI explanation (claimed once
    per distinct error, run after the response) shows on a later poll."""
    application = _get_org_application(session, organization_id, external_id)
    test_run = session.exec(
        select(TestRun).where(
            TestRun.external_id == test_run_external_id,
            TestRun.application_id == application.id,
        )
    ).first()
    if test_run is None:
        raise HTTPException(status_code=404, detail="test run not found")

    results = session.exec(
        select(TestResult).where(TestResult.test_run_id == test_run.id)
    ).all()
    scenario_ids = {r.scenario_id for r in results}
    scenarios_by_id = (
        {
            s.id: s
            for s in session.exec(
                select(Scenario).where(Scenario.id.in_(scenario_ids))  # type: ignore[attr-defined]
            ).all()
        }
        if scenario_ids
        else {}
    )
    journey_ids = {s.journey_id for s in scenarios_by_id.values()}
    journey_names_by_id = (
        {
            j.id: j.name
            for j in session.exec(
                select(Journey).where(Journey.id.in_(journey_ids))  # type: ignore[attr-defined]
            ).all()
        }
        if journey_ids
        else {}
    )
    max_heal_attempts = generation_settings_for(session, application.id).max_heal_attempts
    # Same staleness rule as `heal_test_result` below and the worker's claim.
    heal_live_after = datetime.now(UTC) - HEAL_CLAIM_STALE_AFTER
    heal_kinds = {
        r.id: await _heal_kind(r.external_id)
        for r in results
        if r.heal_started_at is not None and r.heal_started_at >= heal_live_after
    }
    flaky_histories = _flaky_histories(session, test_run, list(results))
    # Presentation only: reads error_message, never changes it.
    explanations = {r.id: explain_failure(r.status, r.error_message) for r in results}
    ai_explanations = _ai_failure_explanations(
        session, application, results, explanations, background_tasks
    )
    root = run_root_cause(
        e.category
        for r in results
        if r.status in ("failed", "timed_out", "errored")
        and (e := explanations[r.id]) is not None
    )

    def _failure_fields(r: TestResult) -> dict[str, str | None]:
        e = explanations[r.id]
        if e is None:
            return {}
        if e.category != UNKNOWN_FAILURE:
            return {"failure_title": e.title, "failure_detail": e.detail, "failure_source": "rules"}
        if r.id in ai_explanations:
            title, detail = ai_explanations[r.id]
            return {"failure_title": title, "failure_detail": detail, "failure_source": "ai"}
        return {"failure_title": e.title, "failure_detail": None, "failure_source": None}

    result_reads = [
        TestResultRead(
            id=r.external_id,
            scenario_name=scenarios_by_id[r.scenario_id].name
            if r.scenario_id in scenarios_by_id
            else "",
            journey_name=journey_names_by_id.get(scenarios_by_id[r.scenario_id].journey_id, "")
            if r.scenario_id in scenarios_by_id
            else "",
            test_case_number=scenarios_by_id[r.scenario_id].test_case_number
            if r.scenario_id in scenarios_by_id
            else None,
            scenario_id=scenarios_by_id[r.scenario_id].external_id
            if r.scenario_id in scenarios_by_id
            else None,
            browser=r.browser,
            status=r.status,
            duration_ms=r.duration_ms,
            error_message=r.error_message,
            stack_trace=r.stack_trace,
            blocked_reason=r.blocked_reason,
            auto_heal_attempt_count=r.auto_heal_attempt_count,
            manual_heal_attempt_count=r.manual_heal_attempt_count,
            healed_test_asset_id=r.healed_test_asset_id,
            auto_heal_attempt_cap=AUTO_HEAL_ATTEMPT_CAP,
            max_heal_attempts=max_heal_attempts,
            heal_blocked_reason=(
                heal_eligibility(r.status, r.error_message)
                if r.status in HEALABLE_STATUSES
                else None
            ),
            heal_in_progress=r.id in heal_kinds,
            heal_kind=heal_kinds.get(r.id),
            is_flaky=r.scenario_id in flaky_histories,
            flaky_history=flaky_histories.get(r.scenario_id),
            **_failure_fields(r),
        )
        for r in results
    ]
    return _to_test_run_read(
        test_run,
        results=result_reads,
        root_cause=RootCauseRead(title=root.title, affected=root.affected, total=root.total)
        if root
        else None,
    )


# An LLM explanation still "pending" after this is treated as abandoned (the
# API restarted mid-call) and may be claimed again; a "failed" one is retried
# at most this often, so a broken LLM can't run up cost on every poll.
FAILURE_EXPLANATION_PENDING_STALE_AFTER = timedelta(minutes=5)
FAILURE_EXPLANATION_RETRY_FAILED_AFTER = timedelta(days=1)


def _ai_failure_explanations(
    session: Session,
    application: Application,
    results: Sequence[TestResult],
    explanations: dict[uuid.UUID, FailureExplanation | None],
    background_tasks: BackgroundTasks,
) -> dict[uuid.UUID, tuple[str, str]]:
    """Cached LLM explanations for this run's `unknown` failures, keyed by
    TestResult id. Any distinct unknown error with no usable cache entry is
    claimed — one atomic statement on the `failure_explanation` primary key,
    so however many results share it and however many polls/tabs/API workers
    ask at once, exactly one request wins and schedules the LLM call (after
    the response is sent). The rest just read the cache on a later poll."""
    redacted_by_result: dict[uuid.UUID, str] = {}
    for r in results:
        e = explanations[r.id]
        if e is not None and e.category == UNKNOWN_FAILURE and r.error_message:
            redacted_by_result[r.id] = redact_for_llm(clean_error(r.error_message))
    if not redacted_by_result:
        return {}
    fingerprints = {rid: error_fingerprint(text) for rid, text in redacted_by_result.items()}
    text_by_fingerprint = {fingerprints[rid]: text for rid, text in redacted_by_result.items()}
    rows = {
        row.error_fingerprint: row
        for row in session.exec(
            select(FailureExplanationRecord).where(
                FailureExplanationRecord.error_fingerprint.in_(list(text_by_fingerprint))  # type: ignore[attr-defined]
            )
        ).all()
    }

    now = datetime.now(UTC)
    won: list[str] = []
    for fingerprint in text_by_fingerprint:
        row = rows.get(fingerprint)
        if row is not None and row.status == "done":
            continue
        if row is None:
            claimed = session.execute(
                pg_insert(FailureExplanationRecord)
                .values(error_fingerprint=fingerprint, status="pending", requested_at=now)
                .on_conflict_do_nothing(index_elements=["error_fingerprint"])
                .returning(FailureExplanationRecord.error_fingerprint)
            ).first()
        else:
            claimed = session.execute(
                update(FailureExplanationRecord)
                .where(
                    FailureExplanationRecord.error_fingerprint == fingerprint,  # type: ignore[arg-type]
                    or_(
                        (FailureExplanationRecord.status == "pending")  # type: ignore[arg-type]
                        & (FailureExplanationRecord.requested_at < now - FAILURE_EXPLANATION_PENDING_STALE_AFTER),
                        (FailureExplanationRecord.status == "failed")  # type: ignore[arg-type]
                        & (FailureExplanationRecord.requested_at < now - FAILURE_EXPLANATION_RETRY_FAILED_AFTER),
                    ),
                )
                .values(status="pending", requested_at=now)
                .returning(FailureExplanationRecord.error_fingerprint)
            ).first()
        if claimed is not None:
            won.append(fingerprint)
    session.commit()
    for fingerprint in won:
        background_tasks.add_task(
            _explain_unknown_failure,
            fingerprint,
            text_by_fingerprint[fingerprint],
            application.secret_ref,
        )

    return {
        rid: (rows[fp].title or "", rows[fp].detail or "")
        for rid, fp in fingerprints.items()
        if fp in rows and rows[fp].status == "done"
    }


def _saved_login_values(secret_ref: str | None) -> list[str]:
    """This application's own saved username/password — redacted from what's
    sent to the LLM wherever they appear. Never logged."""
    if not secret_ref:
        return []
    try:
        creds = json.loads(VaultSecretsClient().resolve(SecretRef(path=secret_ref)))
    except Exception:  # noqa: BLE001 — best-effort; generic redaction still applies
        return []
    if not isinstance(creds, dict):
        return []
    return [v for k, v in creds.items() if k in ("username", "password") and isinstance(v, str)]


async def _explain_unknown_failure(fingerprint: str, redacted_text: str, secret_ref: str | None) -> None:
    """Runs after the response. Asks the LLM once and caches the outcome:
    "done" with its title/detail, the generic "couldn't identify" text when
    the model can't tell (never a guess), or "failed" on a transport error."""
    known = await asyncio.to_thread(_saved_login_values, secret_ref)
    text = redact_for_llm(redacted_text, known_secrets=known)
    try:
        explained = await HostedAIProvider().explain_test_failure(text)
    except Exception:  # noqa: BLE001 — recorded as failed; the cleaned line keeps showing
        logger.warning("failure explanation %s: LLM call failed", fingerprint[:12], exc_info=True)
        status, title, detail = "failed", None, None
    else:
        status = "done"
        title = explained.title if explained else FAILURE_UNDETERMINED_TITLE
        detail = explained.detail if explained else FAILURE_UNDETERMINED_DETAIL
    with Session(engine) as session:
        session.execute(
            update(FailureExplanationRecord)
            .where(FailureExplanationRecord.error_fingerprint == fingerprint)  # type: ignore[arg-type]
            .values(status=status, title=title, detail=detail, completed_at=datetime.now(UTC))
        )
        session.commit()


async def _heal_kind(test_result_external_id: uuid.UUID) -> str:
    """"manual" while the "Retry with self-healing" workflow for this result
    (`heal_test_result`'s fixed `heal-{id}` id) is running; otherwise the
    claim belongs to the automatic heal. Asked only for results whose claim
    is live, so a poll costs at most one lookup per heal in flight. Temporal
    unreachable reads as "automatic" — the label still shows, only the
    tooltip's wording falls back."""
    try:
        client = await get_temporal_client()
        description = await client.get_workflow_handle(
            f"heal-{test_result_external_id}"
        ).describe()
    except (RPCError, RuntimeError):
        return "automatic"
    return "manual" if description.status == WorkflowExecutionStatus.RUNNING else "automatic"


@app.get(
    "/test-results/{external_id}/artifacts",
    response_model=list[TestResultArtifactRead],
)
def list_test_result_artifacts(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
) -> list[TestResultArtifactRead]:
    """Presigned URLs (mirrors the existing screenshot-URL pattern used
    elsewhere in this file) — never proxies the blob itself through this
    API."""
    test_result = session.exec(
        select(TestResult).where(TestResult.external_id == external_id)
    ).first()
    test_run = (
        session.get(TestRun, test_result.test_run_id) if test_result is not None else None
    )
    application = (
        session.get(Application, test_run.application_id) if test_run is not None else None
    )
    require_application(session, application, organization_id, "test result not found")

    artifacts = session.exec(
        select(TestResultArtifact).where(TestResultArtifact.test_result_id == test_result.id)
    ).all()
    object_store = ObjectStore()
    return [
        TestResultArtifactRead(
            id=a.external_id,
            artifact_type=a.artifact_type,
            content_type=a.content_type,
            size_bytes=a.size_bytes,
            url=object_store.presigned_get_url(
                a.object_store_key,
                response_content_type=a.content_type,
                filename=f"{a.artifact_type}.{'zip' if a.artifact_type == 'trace' else 'png'}",
            ),
        )
        for a in artifacts
    ]


@app.post("/test-results/{external_id}/heal", status_code=202)
async def heal_test_result(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: CurrentUserDep,
) -> dict[str, bool]:
    """Manual "Retry with self-heal" — starts the same HealTestActivity the
    automatic path runs (inside ApplicationTestExecutionWorkflow.run_one),
    via HealTestExecutionWorkflow with triggered_manually=True, drawing from
    its own independent manual_heal_attempt_count budget — entirely
    unaffected by how many automatic attempts (auto_heal_attempt_count)
    already ran against this same TestResult. The eligibility checks below
    mirror `heal_test_activity`'s own no-op condition and claim guard
    exactly (same HEALABLE_STATUSES, same `heal_eligibility` rule, same
    DiscoverySettings.max_heal_attempts
    against manual_heal_attempt_count specifically, same
    HEAL_CLAIM_STALE_AFTER staleness window) so this endpoint's 409s and the
    activity's own behavior never disagree."""
    test_result = session.exec(
        select(TestResult).where(TestResult.external_id == external_id)
    ).first()
    test_run = (
        session.get(TestRun, test_result.test_run_id) if test_result is not None else None
    )
    application = (
        session.get(Application, test_run.application_id) if test_run is not None else None
    )
    require_application(session, application, organization_id, "test result not found")

    discovery_settings = generation_settings_for(session, application.id)
    # Same rule as `heal_test_activity`: a heal rewrites the one test every
    # browser shares, so only the reference browser's failures are healed.
    if test_result.browser != HEAL_BROWSER:
        raise HTTPException(status_code=409, detail="self-heal only runs on Chrome results")
    if test_result.status not in HEALABLE_STATUSES:
        raise HTTPException(status_code=409, detail="test result is not in a healable state")
    # Same rule the heal activity applies: a failure raised inside an
    # assertion is never healed.
    blocked_reason = heal_eligibility(test_result.status, test_result.error_message)
    if blocked_reason is not None:
        raise HTTPException(status_code=409, detail=blocked_reason)
    if test_result.manual_heal_attempt_count >= discovery_settings.max_heal_attempts:
        raise HTTPException(status_code=409, detail="self-heal attempt budget already spent")
    if (
        test_result.heal_started_at is not None
        and test_result.heal_started_at >= datetime.now(UTC) - HEAL_CLAIM_STALE_AFTER
    ):
        raise HTTPException(status_code=409, detail="a self-heal attempt is already in progress")

    client = await get_temporal_client()
    if not await has_pollers(client, EXECUTION_TASK_QUEUE):
        raise HTTPException(status_code=503, detail="EXECUTION_UNAVAILABLE")
    try:
        await client.start_workflow(
            HealTestExecutionWorkflow.run,
            HealTestActivityInput(
                application_id=str(application.external_id),
                test_run_id=str(test_run.external_id),
                test_result_id=str(test_result.external_id),
                triggered_manually=True,
            ),
            # Deterministic — a duplicate/rapid double-click naturally
            # rejects via WorkflowAlreadyStartedError below, same
            # idempotency convention SuiteGenerationWorkflow's
            # `suite-{journey_id}-{attempt}` already uses.
            id=f"heal-{test_result.external_id}",
            task_queue=EXECUTION_TASK_QUEUE,
        )
    except WorkflowAlreadyStartedError:
        pass  # already in progress — not an error
    else:
        record_activity(
            session,
            user,
            "test_runs",
            f"Retried a failed test with self-heal in test run #{test_run.run_number}"
            f" on {application.name}",
            application=application,
        )
        session.commit()
    return {"started": True}


def _current_test_assets_for_application(
    session: Session, application: Application
) -> tuple[list[TestAsset], dict[uuid.UUID, Scenario]]:
    """The same `Journey(candidate) -> TestSuite(current) -> TestAsset(current)`
    join `list_test_suites` and `_prepare_test_run_sync`
    (`execution_worker/activities.py`) already use — factored out here so
    the Application Workspace's Suite-tab and Overview endpoints don't each
    duplicate it. Returns every current `TestAsset` plus a
    `Scenario.id -> Scenario` map (for name/type/steps)."""
    journeys = session.exec(
        select(Journey).where(
            Journey.application_id == application.id,
            Journey.status == "candidate",
        )
    ).all()
    if not journeys:
        return [], {}
    journey_ids = [j.id for j in journeys]

    test_suites = session.exec(
        select(TestSuite).where(
            TestSuite.journey_id.in_(journey_ids),  # type: ignore[attr-defined]
            TestSuite.current.is_(True),  # type: ignore[attr-defined]
        )
    ).all()
    if not test_suites:
        return [], {}
    suite_ids = [ts.id for ts in test_suites]

    test_assets = session.exec(
        select(TestAsset).where(
            TestAsset.test_suite_id.in_(suite_ids),  # type: ignore[attr-defined]
            TestAsset.current.is_(True),  # type: ignore[attr-defined]
        )
    ).all()
    scenario_ids = {a.scenario_id for a in test_assets}
    # See list_test_suites for why Scenario.current is required here too.
    scenarios_by_id = {
        s.id: s
        for s in (
            session.exec(
                select(Scenario).where(
                    Scenario.id.in_(scenario_ids),  # type: ignore[attr-defined]
                    Scenario.current.is_(True),  # type: ignore[attr-defined]
                )
            ).all()
            if scenario_ids
            else []
        )
    }
    return test_assets, scenarios_by_id


# `LiveExplorationTestWorkflow`'s internal execute+heal verification pass
# (see live_exploration_workflow.py's module docstring) creates its TestRuns
# via `PrepareSingleTestRunActivity` — the only place in the codebase that
# sets this exact `triggered_by_name` — and discards them once read, but not
# instantly: for however long that TestRun/TestResult exists before its
# matching `DiscardTestRunActivity` call, it's a real row like any other,
# and a caller polling for "this test case's status" mid-generation would
# see its pass/fail flash before the discard ever ran. Excluded here so the
# leak is closed at the query, not just at eventual cleanup.
#
# Every filter against this must use `.is_distinct_from(...)`, never `!=` —
# a plain manual run's `triggered_by_name` is NULL (Postgres's `NULL !=
# 'Add Test Case'` is NULL, not true, so `!=` silently drops every such row
# instead of keeping it).
_INTERNAL_VERIFICATION_TRIGGER_NAME = INTERNAL_VERIFICATION_TRIGGER_NAME


def _latest_result_by_scenario(
    session: Session, application: Application, scenario_ids: list[uuid.UUID]
) -> dict[uuid.UUID, TestResult]:
    """The most recent `TestResult` per `Scenario`, across every *real*
    `TestRun` the Application has ever had (never an internal verification
    run — see `_INTERNAL_VERIFICATION_TRIGGER_NAME`) — no window function
    exists elsewhere in this codebase, so this uses the same order-by-desc +
    `setdefault` idiom already established for "most recent X" lookups
    (mirrors `_latest_discovery_run` above, just keyed per-scenario instead
    of per-application).

    Keyed by `scenario_id`, not `test_asset_id`: `HealTestActivity`
    (`execution_worker/activities.py`) supersedes a healed scenario's
    `TestAsset` onto a brand-new row (`supersede_test_asset`) but every
    `TestResult` keeps pointing at whichever `TestAsset` was current when it
    ran — a scenario's post-heal `TestResult`s would otherwise sit under an
    id no longer in `asset_ids`, invisible to a caller that only asks about
    the *current* asset, so the row reads "Not Run" for a test that just
    passed (its `TestRun.passed_count` tally already counts it correctly —
    that's the mismatch this fixes). `scenario_id` is stable across a heal
    supersede, so this survives it. A scenario with no key in the returned
    dict has never been executed at all ("Not Run")."""
    if not scenario_ids:
        return {}
    results = session.exec(
        select(TestResult)
        .join(TestRun, TestResult.test_run_id == TestRun.id)  # type: ignore[arg-type]
        .where(
            TestRun.application_id == application.id,
            TestResult.scenario_id.in_(scenario_ids),  # type: ignore[attr-defined]
            TestRun.triggered_by_name.is_distinct_from(_INTERNAL_VERIFICATION_TRIGGER_NAME),  # type: ignore[union-attr]
        )
        .order_by(TestResult.created_at.desc())  # type: ignore[arg-type]
    ).all()
    # A run on several browsers has one result per browser. The row reads the
    # newest run's results as one: a failure on any browser shows as failed.
    latest_run_by_scenario: dict[uuid.UUID, uuid.UUID] = {}
    latest_run_results: dict[uuid.UUID, list[TestResult]] = {}
    for result in results:
        run_id = latest_run_by_scenario.setdefault(result.scenario_id, result.test_run_id)
        if run_id == result.test_run_id:
            latest_run_results.setdefault(result.scenario_id, []).append(result)
    return {
        scenario_id: min(rows, key=_suite_row_badness)
        for scenario_id, rows in latest_run_results.items()
    }


def _suite_row_badness(result: TestResult) -> int:
    """Lower is shown first: a failure beats a pass, which beats an unfinished
    result (`min` keeps the first of equals, so a one-browser run is unchanged)."""
    if result.status in ("failed", "timed_out", "errored"):
        return 0
    return 1 if result.status == "passed" else 2


def _collapse_to_suite_row_status(result: TestResult | None) -> str:
    """The Suite tab shows exactly 3 buckets (Passed/Failed/Not Run) —
    narrower than `TestResultStatus`'s full vocabulary. `timed_out`/
    `errored`/`blocked` all read as "Failed" here: an attempted-and-didn't-pass
    test is a more honest reading for a suite-health table than lumping it
    with never-attempted. The Runs tab's per-result detail view still shows
    the full status via `StatusPill`, so nothing is lost overall — only in
    this one summary."""
    if result is None or result.status == "pending":
        return "not_run"
    if result.status == "passed":
        return "passed"
    return "failed"


def _get_org_test_asset(
    session: Session, organization_id: uuid.UUID, external_id: uuid.UUID
) -> TestAsset:
    test_asset = session.exec(
        select(TestAsset).where(TestAsset.external_id == external_id)
    ).first()
    test_suite = session.get(TestSuite, test_asset.test_suite_id) if test_asset else None
    journey = session.get(Journey, test_suite.journey_id) if test_suite else None
    application = session.get(Application, journey.application_id) if journey else None
    require_application(session, application, organization_id, "test asset not found")
    return test_asset


class TestAssetStatusRead(BaseModel):
    id: uuid.UUID
    # Test Case Number feature: persistent, sequential, per-Application
    # display id — see Scenario.test_case_number's own docstring.
    test_case_number: int
    # Edit Test Data (Test Suite page) — this row's underlying Scenario,
    # since test_data lives there, not on the TestAsset itself. Same
    # defensive None-if-missing convention every other field below uses.
    scenario_id: uuid.UUID | None
    name: str
    journey_name: str
    type: str
    steps: list[str]
    status: str
    last_run_at: datetime | None
    duration_ms: int | None
    error_message: str | None
    latest_test_result_id: uuid.UUID | None
    # See TestCaseRead's own comment.
    source: str


class TestAssetStatusPageRead(BaseModel):
    items: list[TestAssetStatusRead]
    page: int
    page_size: int
    total: int
    # All / Author test cases / Record-and-play tabs (Test Suite tab) — lets
    # the frontend label each tab with how many it'll show without a
    # separate round trip. Reflects `q` (if set) but never `source` itself,
    # so switching tabs never changes any other tab's own count.
    source_counts: dict[str, int]


@app.get(
    "/applications/{external_id}/test-suite-status",
    response_model=TestAssetStatusPageRead,
)
def get_test_suite_status(
    external_id: uuid.UUID,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    page: int = 1,
    page_size: int = 10,
    q: str | None = None,
    source: str | None = None,
) -> TestAssetStatusPageRead:
    """Application Workspace's Test Suite tab — one row per current
    TestAsset, showing its most recent result (or "not_run" if it's never
    been executed) across every TestRun, not just the latest one.

    `q`, when set, filters (before pagination) by a case-insensitive
    substring match against the Test Case Number (`TC-001`, with or without
    the `TC-`/leading zeros), Test Case Name, or Journey name — Test Case
    Number & Journey feature.

    `source`, when set to `"nl"`/`"recorded"`, additionally filters to just
    that `Scenario.source` (All / Author test cases / Record-and-play tabs)
    — applied after `q` but before pagination, same "filter before slicing"
    shape `q` itself already uses. Omitted/`"all"` keeps every source."""
    application = _get_org_application(session, organization_id, external_id)
    test_assets, scenarios_by_id = _current_test_assets_for_application(session, application)
    journey_names_by_id = {
        j.id: j.name
        for j in session.exec(
            select(Journey).where(Journey.application_id == application.id)
        ).all()
    }

    def _journey_name(asset: TestAsset) -> str:
        scenario = scenarios_by_id.get(asset.scenario_id)
        return journey_names_by_id.get(scenario.journey_id, "") if scenario else ""

    def _matches_query(asset: TestAsset) -> bool:
        if not q:
            return True
        needle = q.strip().lower().removeprefix("tc-").lstrip("0")
        scenario = scenarios_by_id.get(asset.scenario_id)
        if scenario is None:
            return False
        if needle and needle == str(scenario.test_case_number):
            return True
        haystack = q.strip().lower()
        return haystack in scenario.name.lower() or haystack in _journey_name(asset).lower()

    def _asset_source(asset: TestAsset) -> str:
        scenario = scenarios_by_id.get(asset.scenario_id)
        return scenario.source if scenario else "discovery"

    test_assets = [a for a in test_assets if _matches_query(a)]
    source_counts = {"all": len(test_assets), "nl": 0, "recorded": 0}
    for asset in test_assets:
        asset_source = _asset_source(asset)
        if asset_source in source_counts:
            source_counts[asset_source] += 1
    if source and source != "all":
        test_assets = [a for a in test_assets if _asset_source(a) == source]
    test_assets = sorted(
        test_assets, key=lambda a: scenarios_by_id[a.scenario_id].test_case_number
    )
    total = len(test_assets)
    page_assets = test_assets[(page - 1) * page_size : (page - 1) * page_size + page_size]

    latest_by_scenario = _latest_result_by_scenario(
        session, application, [a.scenario_id for a in page_assets]
    )

    items = []
    for asset in page_assets:
        scenario = scenarios_by_id.get(asset.scenario_id)
        result = latest_by_scenario.get(asset.scenario_id)
        items.append(
            TestAssetStatusRead(
                id=asset.external_id,
                test_case_number=scenario.test_case_number if scenario else 0,
                scenario_id=scenario.external_id if scenario else None,
                name=scenario.name if scenario else "",
                journey_name=_journey_name(asset),
                type=scenario.type if scenario else "happy",
                steps=scenario.steps if scenario else [],
                status=_collapse_to_suite_row_status(result),
                last_run_at=result.completed_at if result else None,
                duration_ms=result.duration_ms if result else None,
                error_message=result.error_message if result else None,
                latest_test_result_id=result.external_id if result else None,
                source=scenario.source if scenario else "discovery",
            )
        )
    return TestAssetStatusPageRead(
        items=items, page=page, page_size=page_size, total=total, source_counts=source_counts
    )


class TestAssetCodeRead(BaseModel):
    code: str


@app.get("/test-assets/{external_id}/code", response_model=TestAssetCodeRead)
def get_test_asset_code(
    external_id: uuid.UUID, session: SessionDep, organization_id: CurrentOrgIdDep
) -> TestAssetCodeRead:
    """Lazy code fetch for the Suite tab's "View Code" button — keeps the
    (large, rarely-viewed) source text out of `get_test_suite_status`'s
    paginated rows."""
    test_asset = _get_org_test_asset(session, organization_id, external_id)
    return TestAssetCodeRead(code=test_asset.code)


class RunTrendPointRead(BaseModel):
    run_id: uuid.UUID
    run_number: int
    pass_rate: float | None
    created_at: datetime


class LatestRunSummaryRead(BaseModel):
    id: uuid.UUID
    created_at: datetime
    passed_count: int
    failed_count: int
    # `[FIXED]` `timed_out_count`/`errored_count` were missing entirely —
    # the frontend's own pass-rate tile computed its denominator from just
    # passed+failed+blocked, undercounting real outcomes and inflating the
    # shown percentage above what the same run's own trend-chart bar
    # correctly computes from the full `total_count`.
    timed_out_count: int
    errored_count: int
    blocked_count: int
    duration_ms: int | None
    # Same format as TestRunRead.trigger (both built by `_trigger_label`) —
    # kept as one formatted string rather than a separate `triggered_by_name`
    # field so the frontend has one parser (`parseTrigger`) for both the
    # Runs tab and this Overview tile.
    trigger: str
    # Same count Run details shows for this run (`_flaky_histories`); scoped to
    # the latest Full Suite run like every other field here.
    flaky_count: int = 0


class OverviewRead(BaseModel):
    health: HealthRead
    total_tests: int
    passed: int
    failed: int
    not_run: int
    pass_rate: float | None
    trend: list[RunTrendPointRead]
    latest_run: LatestRunSummaryRead | None
    # `DiscoveryRun` has no completion timestamp (only `created_at`, i.e.
    # start time, and `status`) — this is honestly the most recent
    # *completed* run's start time, not when it finished.
    last_discovery_started_at: datetime | None
    # Candidate journeys found by the most recent discovery — same
    # `Journey.status == "candidate"` count `get_home` computes per
    # application, just scoped to this one application instead of batched.
    journey_count: int


_OVERVIEW_TREND_RUN_COUNT = 10


@app.get("/applications/{external_id}/overview", response_model=OverviewRead)
def get_overview(
    external_id: uuid.UUID, session: SessionDep, organization_id: CurrentOrgIdDep
) -> OverviewRead:
    """Application Workspace's Overview tab — one bundled endpoint (health,
    stat counts, recent-run trend, latest run, last discovery) rather than
    several, mirroring `get_home`'s own "aggregate once, don't reintroduce a
    polling waterfall" rationale."""
    application = _get_org_application(session, organization_id, external_id)
    test_assets, scenarios_by_id = _current_test_assets_for_application(session, application)
    scenario_ids = [a.scenario_id for a in test_assets]
    latest_by_scenario = _latest_result_by_scenario(session, application, scenario_ids)

    total_tests = len(test_assets)
    passed = sum(
        1
        for a in test_assets
        if _collapse_to_suite_row_status(latest_by_scenario.get(a.scenario_id)) == "passed"
    )
    failed = sum(
        1
        for a in test_assets
        if _collapse_to_suite_row_status(latest_by_scenario.get(a.scenario_id)) == "failed"
    )
    not_run = total_tests - passed - failed
    pass_rate = (passed / total_tests) if total_tests else None

    recent_runs = session.exec(
        select(TestRun)
        .where(
            TestRun.application_id == application.id,
            TestRun.triggered_by_name.is_distinct_from(_INTERNAL_VERIFICATION_TRIGGER_NAME),  # type: ignore[union-attr]
            # `[FIXED]` A "Run Journey(s)" run (including running a single
            # test case alone) sets `suite_name` — see `TriggerTestRunRequest`
            # — and creates a real `TestRun` scoped to just those test cases.
            # Counting it here made a lone test case's pass/fail become this
            # tab's "latest run" and a 100%/0% bar in the trend, even though
            # it never touched the rest of the suite. Only an unscoped Full
            # Suite run (`suite_name IS NULL`) represents the suite's health.
            TestRun.suite_name.is_(None),  # type: ignore[union-attr]
        )
        .order_by(TestRun.created_at.desc())  # type: ignore[arg-type]
        .limit(_OVERVIEW_TREND_RUN_COUNT)
    ).all()
    trend = [
        RunTrendPointRead(
            run_id=r.external_id,
            run_number=r.run_number,
            pass_rate=(r.passed_count / r.total_count) if r.total_count else None,
            created_at=r.created_at,
        )
        for r in reversed(recent_runs)  # oldest first, for a left-to-right trend chart
    ]
    latest_run = None
    if recent_runs:
        latest = recent_runs[0]
        duration_ms = None
        if latest.started_at and latest.completed_at:
            duration_ms = int((latest.completed_at - latest.started_at).total_seconds() * 1000)
        # Flaky comes from the newest *completed* run so an in-progress run's
        # partial results never move the count (same rule as `get_home`).
        last_completed_run = next((r for r in recent_runs if r.status == "completed"), None)
        latest_run = LatestRunSummaryRead(
            id=latest.external_id,
            created_at=latest.created_at,
            passed_count=latest.passed_count,
            failed_count=latest.failed_count,
            timed_out_count=latest.timed_out_count,
            errored_count=latest.errored_count,
            blocked_count=latest.blocked_count,
            duration_ms=duration_ms,
            trigger=_trigger_label(latest),
            flaky_count=(
                _flaky_count_for_run(session, last_completed_run) if last_completed_run else 0
            ),
        )

    discovery_run = _latest_discovery_run(session, application.id)
    last_discovery_started_at = (
        discovery_run.created_at if discovery_run and discovery_run.status == "complete" else None
    )
    journey_count = session.exec(
        select(func.count())
        .select_from(Journey)
        .where(Journey.application_id == application.id, Journey.status == "candidate")
    ).one()

    return OverviewRead(
        health=_health_tier(pass_rate),
        total_tests=total_tests,
        passed=passed,
        failed=failed,
        not_run=not_run,
        pass_rate=pass_rate,
        trend=trend,
        latest_run=latest_run,
        last_discovery_started_at=last_discovery_started_at,
        journey_count=journey_count,
    )


class SettingsRead(BaseModel):
    max_pages: int
    max_discovery_duration_minutes: int | None
    navigation_timeout_seconds: float
    interaction_level: InteractionLevel
    max_journeys: int | None
    max_scenarios_per_journey: int | None
    max_test_cases_per_application: int | None
    delete_project_after: RetentionPeriod
    max_heal_attempts: int
    screenshot_capture: ScreenshotCapture


class SettingsUpdate(BaseModel):
    max_pages: int | None = None
    navigation_timeout_seconds: float | None = None
    interaction_level: InteractionLevel | None = None
    delete_project_after: RetentionPeriod | None = None
    max_heal_attempts: int | None = None
    screenshot_capture: ScreenshotCapture | None = None
    # Sentinel, not None: None already means "leave unchanged" for every
    # other field here, but these four need "leave unchanged" AND "clear to
    # unlimited" to be distinguishable.
    max_discovery_duration_minutes: int | None | Literal["__unset__"] = "__unset__"
    max_journeys: int | None | Literal["__unset__"] = "__unset__"
    max_scenarios_per_journey: int | None | Literal["__unset__"] = "__unset__"
    max_test_cases_per_application: int | None | Literal["__unset__"] = "__unset__"


def _to_settings_read(settings: DiscoverySettings) -> SettingsRead:
    return SettingsRead(
        max_pages=settings.max_pages,
        max_discovery_duration_minutes=settings.max_discovery_duration_minutes,
        navigation_timeout_seconds=settings.navigation_timeout_seconds,
        interaction_level=settings.interaction_level,  # type: ignore[arg-type]
        max_journeys=settings.max_journeys,
        max_scenarios_per_journey=settings.max_scenarios_per_journey,
        max_test_cases_per_application=settings.max_test_cases_per_application,
        delete_project_after=settings.delete_project_after,  # type: ignore[arg-type]
        max_heal_attempts=settings.max_heal_attempts,
        screenshot_capture=settings.screenshot_capture,  # type: ignore[arg-type]
    )


def _settings_in_force(
    session: Session, user: PlatformUser, workspace: Workspace | None
) -> tuple[Any, WorkspaceSettings | None]:
    """The organisation default row, or — in a workspace — a plain object holding
    its values with that workspace's own on top (never a database row, so
    changing it can't touch the default)."""
    default = session.exec(select(DiscoverySettings)).one()
    row = settings_row(session, user, workspace, create=False)
    if workspace is None:
        return default, None
    values = {k: getattr(default, k) for k in SettingsRead.model_fields}
    values.update({k: v for k, v in (row.discovery if row else {}).items() if k in values})
    return SimpleNamespace(**values), row


@app.get("/settings", response_model=SettingsRead)
def get_settings(session: SessionDep, user: CurrentUserDep, workspace: ActiveWorkspaceDep) -> SettingsRead:
    require_settings_editor(session, user, workspace)
    settings, _ = _settings_in_force(session, user, workspace)
    return _to_settings_read(settings)


@app.patch("/settings", response_model=SettingsRead)
def update_settings(
    payload: SettingsUpdate,
    session: SessionDep,
    admin: CurrentUserDep,
    workspace: ActiveWorkspaceDep,
) -> SettingsRead:
    """Changes the active workspace's own settings (a team's, for its team admins
    and super admins; a personal workspace's, for its owner). Without a workspace
    it changes the organisation default, for super admins."""
    require_settings_editor(session, admin, workspace)
    settings, _ = _settings_in_force(session, admin, workspace)
    before = _to_settings_read(settings).model_dump()
    if payload.max_pages is not None:
        settings.max_pages = payload.max_pages
    if payload.max_discovery_duration_minutes != "__unset__":
        settings.max_discovery_duration_minutes = payload.max_discovery_duration_minutes
    if payload.navigation_timeout_seconds is not None:
        settings.navigation_timeout_seconds = payload.navigation_timeout_seconds
    if payload.interaction_level is not None:
        settings.interaction_level = payload.interaction_level
    if payload.delete_project_after is not None:
        settings.delete_project_after = payload.delete_project_after
    if payload.max_journeys != "__unset__":
        settings.max_journeys = payload.max_journeys
    if payload.max_scenarios_per_journey != "__unset__":
        settings.max_scenarios_per_journey = payload.max_scenarios_per_journey
    if payload.max_test_cases_per_application != "__unset__":
        settings.max_test_cases_per_application = payload.max_test_cases_per_application
    if payload.max_heal_attempts is not None:
        settings.max_heal_attempts = payload.max_heal_attempts
    if payload.screenshot_capture is not None:
        settings.screenshot_capture = payload.screenshot_capture
    after = _to_settings_read(settings).model_dump()
    enforce_changed(session, admin.organization_id, before, after)
    changes = field_changes(before, after)
    if changes:
        record_activity(
            session, admin, "settings", changes_summary("", changes), details={"changes": changes}
        )
    if workspace is None:
        session.add(settings)
    else:
        # Store only what this workspace changed; the rest keeps following the default.
        row = settings_row(session, admin, workspace, create=True)
        assert row is not None
        row.discovery = {**row.discovery, **{key: after[key] for key in after if before[key] != after[key]}}
        session.add(row)
    session.commit()
    return SettingsRead(**after)


class GenerationSettings(BaseModel):
    """One application's test-case generation settings (Application settings)."""

    max_scenarios_per_journey: int | None
    max_test_cases_per_application: int | None
    max_heal_attempts: int
    screenshot_capture: ScreenshotCapture


@app.get("/applications/{application_id}/generation-settings", response_model=GenerationSettings)
def get_generation_settings(
    application_id: uuid.UUID, session: SessionDep, organization_id: CurrentOrgIdDep
) -> GenerationSettings:
    """Its own, or the organisation's until it has its own. Readable by
    everyone on the app; only admins change them."""
    application = _get_org_application(session, organization_id, application_id)
    settings = generation_settings_for(session, application.id)
    return GenerationSettings.model_validate(settings, from_attributes=True)


@app.put("/applications/{application_id}/generation-settings", response_model=GenerationSettings)
def update_generation_settings(
    application_id: uuid.UUID,
    payload: GenerationSettings,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    admin: CurrentUserDep,
) -> GenerationSettings:
    application = _get_org_application(session, organization_id, application_id, APP_ADMIN_ROLE)
    before = GenerationSettings.model_validate(
        generation_settings_for(session, application.id), from_attributes=True
    ).model_dump()
    enforce_changed(session, organization_id, before, payload.model_dump())
    application.generation_settings = payload.model_dump()
    session.add(application)
    changes = field_changes(before, payload.model_dump())
    if changes:
        record_activity(
            session,
            admin,
            "settings",
            changes_summary("", changes),
            application=application,
            details={"changes": changes},
        )
    session.commit()
    return payload
