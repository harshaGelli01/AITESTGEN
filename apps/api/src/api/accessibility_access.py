"""Who may see an `AccessibilityApplication`, and as what role.

The same rule as Functional Testing (`api.access` / `domain.application_role`),
applied to the Accessibility module's own tables:

* **Super admin** — `app_admin` on every *team* accessibility application of
  their organisation. Personal ones are private, even from them.
* **Team admin** — `app_admin` on every accessibility application of their team.
* **Anyone else** — the role on their `accessibility_application_member` row;
  no row means the application does not exist for them (404, never 403).

Everything that isn't table-specific is `api.access`'s own code, imported, not
copied: the signed-in actor, the method-based minimum role, the role order, the
`X-Team-Id` workspace and the Default team. Functional Testing's helpers are
not changed.

ponytail: a parallel set of ~6 small helpers rather than one access layer
generic over both modules — making `api.access` generic means editing the code
every Functional Testing route goes through, which this change must not touch.
Fold the two together (parameterise on the application and member models) if a
third module needs the same rules.
"""

import uuid
from datetime import datetime

from domain import (
    APP_ADMIN_ROLE,
    TEAM_ADMIN_ROLE,
    AccessibilityApplication,
    AccessibilityApplicationMember,
    PlatformUser,
    TeamMember,
)
from fastapi import HTTPException
from sqlalchemy import ColumnElement, func, or_, true
from sqlmodel import Session, col, select

from api.access import ApplicationHidden, Workspace, actor, default_min_role, role_at_least
from api.auth import SUPER_ADMIN_ROLE

_Member = AccessibilityApplicationMember
_App = AccessibilityApplication


def accessibility_application_role(
    session: Session, user: PlatformUser, application: AccessibilityApplication
) -> str | None:
    """The user's role on the application, or None if it is hidden from them."""
    if application.organization_id != user.organization_id:
        return None
    if application.team_id is not None:
        if user.role == SUPER_ADMIN_ROLE:
            return APP_ADMIN_ROLE
        team_role = session.exec(
            select(TeamMember.role).where(
                TeamMember.team_id == application.team_id, TeamMember.user_id == user.id
            )
        ).first()
        if team_role == TEAM_ADMIN_ROLE:
            return APP_ADMIN_ROLE
    return session.exec(
        select(_Member.role).where(
            _Member.application_id == application.id, _Member.user_id == user.id
        )
    ).first()


def require_accessibility_application(
    session: Session,
    application: AccessibilityApplication | None,
    organization_id: uuid.UUID,
    not_found: str,
    min_role: str | None = None,
) -> tuple[AccessibilityApplication, str]:
    """The application and the caller's role on it. 404 with `not_found` when it
    is missing or hidden; 403 when the role is too low (same wording as
    `api.access.authorize`)."""
    user = actor(session)
    try:
        if application is None or application.organization_id != organization_id:
            raise ApplicationHidden
        role = accessibility_application_role(session, user, application)
        if role is None:
            raise ApplicationHidden
    except ApplicationHidden:
        raise HTTPException(status_code=404, detail=not_found) from None
    needed = min_role or default_min_role(session)
    if not role_at_least(role, needed):
        raise HTTPException(
            status_code=403,
            detail="admin role required" if needed == APP_ADMIN_ROLE else "view-only access",
        )
    return application, role


def accessibility_visibility_clause(user: PlatformUser) -> ColumnElement[bool]:
    """SQL filter: the accessibility applications this user can see (any role)."""
    granted = col(_App.id).in_(select(_Member.application_id).where(_Member.user_id == user.id))
    if user.role == SUPER_ADMIN_ROLE:
        return or_(granted, col(_App.team_id).is_not(None))
    administers = col(_App.team_id).in_(
        select(TeamMember.team_id).where(
            TeamMember.user_id == user.id, TeamMember.role == TEAM_ADMIN_ROLE
        )
    )
    return or_(granted, administers)


def accessibility_workspace_clause(workspace: Workspace | None) -> ColumnElement[bool]:
    """SQL filter for the active workspace; none = no filter."""
    if workspace is None:
        return true()
    if workspace.team is None:
        return col(_App.team_id).is_(None)
    return _App.team_id == workspace.team.id


def add_accessibility_application_admin(
    session: Session, application: AccessibilityApplication, user: PlatformUser
) -> None:
    """Records who added the application and makes them its locked admin."""
    application.created_by_id = user.id
    application.created_by_name = user.name
    session.add(
        _Member(
            application_id=application.id,
            user_id=user.id,
            role=APP_ADMIN_ROLE,
            granted_by_id=user.id,
        )
    )


def accessibility_access_summary(
    session: Session, user: PlatformUser, application: AccessibilityApplication
) -> tuple[bool, bool, int]:
    """(added by me, shared with me, shared with how many besides the adder)."""
    added_by_me = application.created_by_id == user.id
    shared_with_me = (
        not added_by_me
        and session.exec(
            select(_Member.id).where(
                _Member.application_id == application.id, _Member.user_id == user.id
            )
        ).first()
        is not None
    )
    shared_with = session.exec(
        select(func.count(col(_Member.id))).where(
            _Member.application_id == application.id, _Member.user_id != application.created_by_id
        )
    ).one()
    return added_by_me, shared_with_me, shared_with


# --- team lifecycle ----------------------------------------------------------
# Called from Team Management (`api.teams`, `api.main`) so its existing steps
# also cover accessibility applications. Each one is a no-op for an
# organisation without any, so Functional Testing behaves exactly as before.


def team_accessibility_application_count(session: Session, team_id: uuid.UUID) -> int:
    return session.exec(
        select(func.count(col(_App.id))).where(
            _App.team_id == team_id, col(_App.deleted_at).is_(None)
        )
    ).one()


def release_team_accessibility_applications(session: Session, team_id: uuid.UUID) -> None:
    """Before a team row goes: soft-deleted accessibility applications keep
    their `team_id` (no ON DELETE), so let go of it."""
    for application in session.exec(select(_App).where(_App.team_id == team_id)).all():
        application.team_id = None
        session.add(application)


def drop_team_accessibility_grants(
    session: Session, team_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """Someone left the team: their grants on its accessibility applications go."""
    team_applications = select(_App.id).where(_App.team_id == team_id)
    for grant in session.exec(
        select(_Member).where(
            _Member.user_id == user_id, col(_Member.application_id).in_(team_applications)
        )
    ).all():
        session.delete(grant)


def retire_personal_accessibility_applications(
    session: Session, user_id: uuid.UUID, now: datetime
) -> None:
    """Someone is removed from Vantage: their personal accessibility
    applications are soft-deleted, like their Functional Testing ones.

    ponytail: the removal-impact dialog still counts Functional Testing
    applications only, so it under-states what goes. Add an accessibility count
    to `RemovalImpactRead` (and its dialog copy) when that dialog is next touched."""
    for application in session.exec(
        select(_App).where(
            col(_App.team_id).is_(None),
            _App.created_by_id == user_id,
            col(_App.deleted_at).is_(None),
        )
    ).all():
        application.deleted_at = now
        session.add(application)
