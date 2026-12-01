"""Personal data and secrets are swapped for placeholders before text goes to
the model, and personal data is put back in the model's reply.

Masked: email addresses, phone numbers (Google's `phonenumbers`), card numbers
that pass the Luhn check, IBANs that pass the mod-97 check, and well-known
secret formats (cloud/API keys, tokens, JWTs, private keys).

Names are not masked: that needs a language model, and a wrong guess hides
words the model has to read.

A vault is a plain dict, placeholder → original value, kept for one model call
(all of the call's messages and its reply). The same value always gets the
same placeholder. Secrets are never restored: a model repeating `<SECRET_1>`
must not write a live key into a test."""

import os
import re

import phonenumbers

_SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*"),
]
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")

_SECRET = "SECRET"
_PLACEHOLDER = re.compile(r"<([A-Z_]+)_(\d+)>")


def _luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _iban_ok(raw: str) -> bool:
    iban = raw.replace(" ", "")
    if not 15 <= len(iban) <= 34:
        return False
    moved = iban[4:] + iban[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _spans(text: str) -> list[tuple[int, int, str]]:
    """(start, end, kind) of every value to mask; earlier kinds win overlaps."""
    found: list[tuple[int, int, str]] = []
    for pattern in _SECRETS:
        found += [(m.start(), m.end(), _SECRET) for m in pattern.finditer(text)]
    found += [(m.start(), m.end(), "EMAIL_ADDRESS") for m in _EMAIL.finditer(text)]
    found += [
        (m.start(), m.end(), "IBAN_CODE") for m in _IBAN.finditer(text) if _iban_ok(m.group())
    ]
    found += [
        (m.start(), m.end(), "CREDIT_CARD")
        for m in _CARD.finditer(text)
        if 13 <= len(digits := re.sub(r"\D", "", m.group())) <= 19 and _luhn(digits)
    ]
    region = os.environ.get("GUARD_PHONE_REGION", "US")
    found += [
        (m.start, m.end, "PHONE_NUMBER")
        for m in phonenumbers.PhoneNumberMatcher(text, region, leniency=phonenumbers.Leniency.VALID)
    ]
    kept: list[tuple[int, int, str]] = []
    taken: list[tuple[int, int]] = []
    for start, end, kind in found:  # in priority order
        if not any(start < e and s < end for s, e in taken):
            kept.append((start, end, kind))
            taken.append((start, end))
    return sorted(kept)


def _placeholder(kind: str, value: str, vault: dict[str, str]) -> str:
    for placeholder, known in vault.items():
        if known == value and placeholder.startswith(f"<{kind}_"):
            return placeholder
    n = sum(1 for p in vault if p.startswith(f"<{kind}_")) + 1
    placeholder = f"<{kind}_{n}>"
    vault[placeholder] = value
    return placeholder


def mask(text: str, vault: dict[str, str]) -> str:
    """`text` with personal data and secrets replaced by placeholders recorded in `vault`."""
    if not text:
        return text
    out, last = [], 0
    for start, end, kind in _spans(text):
        out.append(text[last:start])
        out.append(_placeholder(kind, text[start:end], vault))
        last = end
    out.append(text[last:])
    return "".join(out)


def unmask(text: str, vault: dict[str, str]) -> str:
    """Placeholders in a model reply replaced by the original values (never secrets)."""
    if not text or not vault:
        return text

    def restore(m: re.Match[str]) -> str:
        if m.group(1) == _SECRET:
            return m.group()
        return vault.get(m.group(), m.group())

    return _PLACEHOLDER.sub(restore, text)
