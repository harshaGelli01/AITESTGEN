"""Accessibility Testing module — its own applications, kept completely
separate from Functional Testing's `Application` (see
`domain.accessibility_application`).

Saving an accessibility application only stores it: no Explorer/discovery
run, no schedules and no scan is started, and nothing is written to the
Activity feed (which stays Functional Testing's).

ponytail: create and list only — no edit or delete endpoints yet, and no
Activity entry. Add PATCH/DELETE (soft delete via `deleted_at`, plus Vault
cleanup) when the Applications list gets row actions, and an Activity entry
once the Activity feed can tell the two modules apart.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Literal

import httpx
from domain import AccessibilityApplication
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from secrets_client import SecretRef, VaultSecretsClient
from sqlmodel import col, select

from api.approved_domains import require_approved_domain
from api.auth import CurrentOrgIdDep, NotViewerDep, SessionDep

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


def _to_read(row: AccessibilityApplication) -> AccessibilityApplicationRead:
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
    )


@router.get("/applications", response_model=list[AccessibilityApplicationRead])
def list_accessibility_applications(
    session: SessionDep, organization_id: CurrentOrgIdDep
) -> list[AccessibilityApplicationRead]:
    rows = session.exec(
        select(AccessibilityApplication)
        .where(
            AccessibilityApplication.organization_id == organization_id,
            col(AccessibilityApplication.deleted_at).is_(None),
        )
        .order_by(col(AccessibilityApplication.created_at).desc())
    ).all()
    return [_to_read(row) for row in rows]


@router.post("/applications", response_model=AccessibilityApplicationRead, status_code=201)
async def create_accessibility_application(
    payload: AccessibilityApplicationCreate,
    session: SessionDep,
    organization_id: CurrentOrgIdDep,
    user: NotViewerDep,
) -> AccessibilityApplicationRead:
    require_approved_domain(session, organization_id, payload.url)
    async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
        await _main()._check_reachable(client, payload.url)

    # No sign-in: nothing to keep secret, so no Vault secret at all.
    secret_ref: SecretRef | None = None
    if payload.auth_method == "standard_login":
        credential = json.dumps(
            {"username": payload.username, "password": payload.password}
        ).encode()
        secret_ref = VaultSecretsClient().store(organization_id, credential)

    row = AccessibilityApplication(
        organization_id=organization_id,
        name=payload.name,
        url=payload.url,
        login_url=payload.login_url,
        environment=payload.environment,
        auth_method=payload.auth_method,
        secret_ref=secret_ref.path if secret_ref else None,
        country=payload.country,
        standards=payload.standards,
        created_by=user.id,
    )
    try:
        session.add(row)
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
    return _to_read(row)
