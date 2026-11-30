"""AccessibilityPage — one page of an `AccessibilityApplication`, found by
page discovery or added by the user. The scan (a later feature) checks every
page with `included=True`.

Unique per `(application_id, url)`; `url` is already normalized by the
discovery worker / API (fragment, default port, tracking params removed), so
a re-discovery updates the same row and never touches `included`, which is
the user's choice.

Provenance, kept per page so the UI can say how a page was found and why it
wasn't fully explored:
- `sources`: every way it was found, accumulated (`start | sitemap | link |
  added`).
- `discovery_method`: `http | manual | browser` — how it was last read.
- `strategy_decision` / `strategy_reason_code` / `strategy_reason`: the
  Discovery Strategy Manager's verdict (`HTTP_SUFFICIENT`,
  `BROWSER_REQUIRED`, `BROWSER_RECOMMENDED`, `FAILED`).
- `visit_status`: `visited | not_visited | failed`. `not_visited` rows are
  links found but left unchecked when a limit stopped the run — kept, not
  dropped, and excluded until the user includes them.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlmodel import Field, SQLModel


class AccessibilityPage(SQLModel, table=True):
    __tablename__ = "accessibility_page"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint("application_id", "url", name="uq_accessibility_page_app_url"),
        Index("ix_accessibility_page_app_pattern", "application_id", "url_pattern"),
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
            PGUUID(as_uuid=True), ForeignKey("accessibility_application.id"), nullable=False
        ),
    )
    url: str
    url_pattern: str
    title: str | None = Field(default=None)
    sources: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default="[]")
    )
    discovery_method: str = Field(default="http")
    strategy_decision: str | None = Field(default=None)
    strategy_reason_code: str | None = Field(default=None)
    strategy_reason: str | None = Field(default=None)
    visit_status: str = Field(default="visited")
    http_status: int | None = Field(default=None)
    fetch_error: str | None = Field(default=None)
    # Browser fallback (Release 2): `rendered | failed | skipped_budget`, or
    # None when the page never needed a browser. `browser_error` is a fixed
    # code from the worker's allow-list — never a message, URL or header.
    browser_status: str | None = Field(default=None)
    browser_error: str | None = Field(default=None)
    included: bool = Field(default=True)
    first_found_run_id: uuid.UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True), ForeignKey("accessibility_page_discovery.id"), nullable=True
        ),
    )
    last_seen_run_id: uuid.UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True), ForeignKey("accessibility_page_discovery.id"), nullable=True
        ),
    )
    last_seen_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
