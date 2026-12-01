"""The three checks callers use.

`check_untrusted` is for text Vantage didn't write and the user didn't type,
applied where it enters: screens of the app under test, the live agent's page
snapshots. Hidden characters, plain rules and the classifier; bad parts are
redacted.

`check_prompt` is for a whole prompt at the moment it is sent to the model.
Hidden characters and plain rules only: the classifier flags about 5% of
Vantage's own instructions, so it never sees assembled prompts.

`check_user` is for text a user typed. Nothing is redacted; the caller refuses
the request when there are findings."""

import os
import re

from ai_guard import model
from ai_guard.rules import INVISIBLE, Finding, redact, scan

# Unicode "tag" characters mirror ASCII and are used to smuggle whole sentences.
_TAG_RUN = re.compile("[\U000e0000-\U000e007f]+")
# Direction overrides/embeddings reorder what a person sees ("\u202e" flips text).
_BIDI_OVERRIDE = re.compile("[\u202a-\u202e]")
# Zero-width characters inside a word, used to split a keyword past filters.
_ZERO_WIDTH_IN_WORD = re.compile(r"(?<=\w)[\u200b\u200c\u2060\ufeff]+(?=\w)")


def _hidden(text: str) -> list[Finding]:
    found = [Finding("hidden", m.group(), m.start(), m.end()) for m in _TAG_RUN.finditer(text)]
    for pattern in (_BIDI_OVERRIDE, _ZERO_WIDTH_IN_WORD):
        found += [Finding("hidden", m.group(), m.start(), m.end()) for m in pattern.finditer(text)]
    return found


def _threshold(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _sorted(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (f.start, -f.end))


def _clean(text: str, findings: list[Finding]) -> tuple[str, list[Finding]]:
    findings = _sorted(findings)
    # Tag runs carry whole hidden sentences and are redacted; overrides and
    # split-word marks are only removed, so the visible text stays readable.
    to_redact = [f for f in findings if f.category != "hidden" or _TAG_RUN.fullmatch(f.phrase)]
    return INVISIBLE.sub("", redact(text, to_redact)), findings


def check_untrusted(text: str) -> tuple[str, list[Finding]]:
    """`text` with flagged parts replaced by REDACTION and hidden characters
    removed, plus what was found (offsets refer to the original `text`)."""
    if not text:
        return text, []
    return _clean(
        text,
        _hidden(text)
        + scan(text)
        + model.injection_findings(text, threshold=_threshold("GUARD_PAGE_THRESHOLD", 0.9)),
    )


def check_prompt(text: str) -> tuple[str, list[Finding]]:
    """Like `check_untrusted` without the classifier, for whole prompts."""
    if not text:
        return text, []
    return _clean(text, _hidden(text) + scan(text))


def check_user(text: str, *, classifier: bool = True, harmful: bool = True) -> list[Finding]:
    """What makes text a user typed unacceptable (empty when it's fine).
    `classifier=False` for long prose (documents) the model over-flags;
    `harmful=False` for text that describes the app ("Admins can delete all
    users") rather than asks Vantage to do something."""
    if not text:
        return []
    found = _hidden(text) + scan(text, user_text=harmful)
    if classifier:
        found += model.injection_findings(text, threshold=_threshold("GUARD_USER_THRESHOLD", 0.85))
    return _sorted(found)
