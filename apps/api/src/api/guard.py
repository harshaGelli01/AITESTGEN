"""The AI guard for text a user gives Vantage: requests, notes, mission goals,
answers, facts and documents. Called first in each endpoint, before anything
is saved or started; refuses with HTTP 422 and a plain reason.

Checks, cheapest first:
1. length;
2. hidden characters and the plain rules, including harmful requests
   (attacks, load floods, mass deletion, collecting personal data);
3. the prompt-injection classifier (not for documents or the App Summary:
   long prose and the model's own summary trip it too often to refuse on);
4. for requests that make Vantage act on an application, the gateway's fast
   model judges harmful intent. If it can't answer, the rules above stand."""

import asyncio
from typing import Any

from ai_guard.check import check_user
from ai_guard.rules import refusal
from ai_provider.hosted import judge_user_request
from fastapi import HTTPException

# Generous: the longest real values are far below these (2026-11-30:
# prompt 467, mission goal 199, title 67, answer 76 characters).
LIMITS = {
    "The request": 8000,
    "The test case description": 8000,
    "Your notes": 4000,
    "The mission instructions": 4000,
    "The mission goal": 1000,
    "The mission title": 200,
    "Your answer": 2000,
    "This fact": 2000,
}


def refuse_unsafe_sync(
    field: str, text: str | None, *, classifier: bool = True, harmful: bool = False
) -> None:
    """Raise HTTP 422 with a plain reason when `text` may not be used
    (length, hidden characters, plain rules, classifier). `harmful=True` only
    for text that asks Vantage to act on an application; facts, answers and
    documents describe the app and may say "delete all users"."""
    if not text or not text.strip():
        return
    _length_ok(field, text)
    findings = check_user(text, classifier=classifier, harmful=harmful)
    if findings:
        raise HTTPException(status_code=422, detail=refusal(field, findings))


# Findings the judge may overrule for a request that makes Vantage act: a
# harmful-sounding phrase can be a legitimate security test ("verify users
# cannot bypass login"), and the classifier is a probability. Everything else
# (rule overrides, fake system messages, secrets, hidden text) is refused.
_JUDGED = {"harmful", "injection", "address"}

_PRODUCTION_LABELS = {"production", "prod", "prd", "live"}


def is_production(application: Any) -> bool:
    """Production by either signal: the safety posture setting, or the free-text
    environment label (users type "Production", "prod", "live")."""
    label = str(getattr(application, "environment", "") or "").strip().lower()
    return getattr(application, "safety_posture", "") == "production" or label in _PRODUCTION_LABELS


def _length_ok(field: str, text: str) -> None:
    limit = LIMITS.get(field)
    if limit is not None and len(text) > limit:
        raise HTTPException(
            status_code=422,
            detail=f"{field} is too long ({len(text)} characters). "
            f"Keep it under {limit} characters.",
        )


async def refuse_unsafe(
    field: str,
    text: str | None,
    *,
    judge: bool = False,
    classifier: bool = True,
    environment: str | None = None,
) -> None:
    """For text that describes the app: `refuse_unsafe_sync`. For a request
    that makes Vantage act on an application (`judge=True`):
    - rule-breaking text (overrides, fake system messages, secrets, hidden
      characters) is refused outright;
    - a harmful-sounding request on a production application is refused —
      security tests run only on test environments;
    - otherwise the gateway judge decides, told the application's environment
      and what the checks flagged. It allows bounded security tests with the
      application's own test account; if it can't answer, flagged text is
      refused and unflagged text accepted."""
    if not judge:
        await asyncio.to_thread(refuse_unsafe_sync, field, text, classifier=classifier)
        return
    if not text or not text.strip():
        return
    _length_ok(field, text)
    findings = await asyncio.to_thread(check_user, text, classifier=classifier, harmful=True)
    hard = [f for f in findings if f.category not in _JUDGED]
    if hard:
        raise HTTPException(status_code=422, detail=refusal(field, hard))
    if environment == "production" and any(f.category == "harmful" for f in findings):
        # `environment` is already normalised by the caller (environment_for).
        raise HTTPException(
            status_code=422,
            detail=f"{field} was not accepted: security tests (sign-in bypass, lockout, load) "
            "run only on a test environment, and this application is set to production. "
            "Use a staging or test environment of the application.",
        )
    verdict = await judge_user_request(
        text, flagged=[f.phrase for f in findings], environment=environment
    )
    if verdict is None:
        if findings:
            raise HTTPException(status_code=422, detail=refusal(field, findings))
        return
    if verdict.allowed:
        return
    reason = (verdict.reason or "").strip().strip(".").strip()
    reason = reason or "it asks for something Vantage won't do to an application"
    if not reason.lower().startswith("it "):
        reason = f"it {reason[0].lower()}{reason[1:]}"
    raise HTTPException(
        status_code=422,
        detail=f"{field} was not accepted: {reason}. Remove that part and try again.",
    )


def environment_for(application: Any) -> str:
    """The environment the judge and the production check are told."""
    return "production" if is_production(application) else str(application.environment or "unknown")


def strings_in(value: object) -> list[str]:
    """Every string inside a JSON-like value (the App Summary is a nested dict)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings_in(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings_in(v)]
    return []
