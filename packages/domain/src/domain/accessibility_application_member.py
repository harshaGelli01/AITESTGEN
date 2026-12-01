"""AccessibilityApplicationMember — who has access to an
`AccessibilityApplication`, and as what role.

The Accessibility module's copy of `ApplicationMember`: same roles
(`APP_ROLES`), same columns, same "the adder's row is locked" rule. Its own
table because `application_member.application_id` points at Functional
Testing's `application` table; sharing one table would let a grant on one
module's application be read as a grant on the other's.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlmodel import Field, SQLModel

from domain.application_member import VIEWER_APP_ROLE


class AccessibilityApplicationMember(SQLModel, table=True):
    __tablename__ = "accessibility_application_member"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        UniqueConstraint(
            "application_id", "user_id", name="uq_accessibility_application_member_app_user"
        ),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid7,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True, server_default=text("uuidv7()")),
    )
    application_id: uuid.UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey("accessibility_application.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    user_id: uuid.UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey("platform_user.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    role: str = Field(default=VIEWER_APP_ROLE, nullable=False)
    granted_by_id: uuid.UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True), ForeignKey("platform_user.id", ondelete="SET NULL"), nullable=True
        ),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
