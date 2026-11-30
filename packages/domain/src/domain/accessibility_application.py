"""AccessibilityApplication — a target system registered for accessibility
testing (the Accessibility module's Add Application form).

Deliberately its own table, not a flag on `Application`: the Accessibility and
Functional Testing modules keep their data completely separate, and nothing in
Functional Testing (lists, home, overview stats, schedules, Activity) ever
reads this table — so an accessibility app can't leak into it.

Same id convention as `Application`: `id` (UUIDv7) never leaves the backend,
`external_id` (UUIDv4) is the only id in API responses. `secret_ref` is the
opaque Vault reference, never the credential — and is `None` when the app has
no sign-in, since no secret is created for it then.

Access follows Functional Testing's team model one-for-one (team or personal
workspace, the adder as locked app admin, viewer/contributor/app_admin grants),
but through its own `AccessibilityApplicationMember` table, so neither module's
grants can reach the other's applications.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlmodel import Field, SQLModel


class AccessibilityApplication(SQLModel, table=True):
    __tablename__ = "accessibility_application"  # pyright: ignore[reportAssignmentType]

    id: uuid.UUID = Field(
        default_factory=uuid.uuid7,
        sa_column=Column(
            PGUUID(as_uuid=True),
            primary_key=True,
            server_default=text("uuidv7()"),
        ),
    )
    external_id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False, index=True),
    )
    organization_id: uuid.UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey("organization.id"),
            nullable=False,
            index=True,
        ),
    )
    name: str
    url: str
    login_url: str | None = Field(default=None)
    environment: str
    # "standard_login" | "none" — str, not a Literal, for the same reason as
    # `Application.auth_method` (SQLModel can't infer a column from Literal).
    auth_method: str = Field(default="standard_login")
    secret_ref: str | None = Field(default=None)
    # ISO 3166-1 alpha-2, uppercase. Only suggests standards in the form; the
    # chosen `standards` are what a scan checks against.
    country: str = Field(sa_column=Column(String(2), nullable=False))
    # Stable standard ids (e.g. "wcag22", "s508"), validated by the API.
    standards: list[str] = Field(sa_column=Column(JSONB, nullable=False))
    # Team workspaces, exactly as on `Application`: `team_id` None = the adder's
    # personal workspace. Who can see it and as what role is
    # `AccessibilityApplicationMember` plus the team/super admin rules
    # (`api.accessibility_access`).
    team_id: uuid.UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True), ForeignKey("team.id"), nullable=True, index=True),
    )
    # Who added it. SET NULL if the user is later deleted; the name snapshot
    # keeps the "Added by" label (same as `Application.created_by_id`).
    created_by_id: uuid.UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True), ForeignKey("platform_user.id", ondelete="SET NULL"), nullable=True
        ),
    )
    created_by_name: str | None = Field(default=None)
    # Find pages automatically when the application is added (the Add form's
    # switch). Rows from before page discovery existed are False, so nothing
    # starts for them by surprise.
    discovery_required: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    # Soft delete, like `Application.deleted_at`: every read excludes it.
    deleted_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
