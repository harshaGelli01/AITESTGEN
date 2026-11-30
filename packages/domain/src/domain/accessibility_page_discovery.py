"""AccessibilityPageDiscovery — one run of the Accessibility module's page
discovery (sitemap + link crawl) for an `AccessibilityApplication`.

Its own table, like `AccessibilityApplication`: Functional Testing's
`DiscoveryRun` is never read or written for accessibility apps.

Status (str, not Literal, for the same SQLModel reason as elsewhere):
`running | complete | incomplete | cancelled | failed`. `complete` means the
crawl ran out of links with nothing cut short; anything cut short (page or
time limit, pages that need a browser or sign-in, pages that failed) is
`incomplete`, with each reason in `limitations` as `{code, count?}`.
`failed` means nothing could be saved, with the cause in `failure_reason`.

Only one run per application may be `running` at a time — enforced by a
partial unique index, so two concurrent starts can't both
win.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Column, DateTime, ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlmodel import Field, SQLModel

A11Y_DISCOVERY_ACTIVE_STATUSES = frozenset({"running"})
A11Y_DISCOVERY_FINAL_STATUSES = frozenset({"complete", "incomplete", "cancelled", "failed"})


class AccessibilityPageDiscovery(SQLModel, table=True):
    __tablename__ = "accessibility_page_discovery"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        Index(
            "ux_accessibility_page_discovery_one_running",
            "application_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )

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
            PGUUID(as_uuid=True), ForeignKey("organization.id"), nullable=False, index=True
        ),
    )
    application_id: uuid.UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey("accessibility_application.id"),
            nullable=False,
            index=True,
        ),
    )
    started_by: uuid.UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True), ForeignKey("platform_user.id", ondelete="SET NULL"), nullable=True
        ),
    )
    status: str = Field(default="running")
    # reading_sitemap | crawling | finishing
    stage: str = Field(default="reading_sitemap")
    pages_visited: int = Field(default=0)
    pages_failed: int = Field(default=0)
    pages_need_browser: int = Field(default=0)
    pages_need_sign_in: int = Field(default=0)
    not_visited: int = Field(default=0)
    pages_rendered: int = Field(default=0)
    # `signed_in | signed_in_browser_only | uncertain | failed`; None when the
    # application has no sign-in. Never holds anything from the credential.
    sign_in_status: str | None = Field(default=None)
    limitations: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default="[]")
    )
    # start_blocked | unreachable | worker_unavailable | error
    failure_reason: str | None = Field(default=None)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    finished_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
