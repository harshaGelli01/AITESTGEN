import pytest
from ai_guard.personal import mask, unmask

TEXT = (
    "Mail ana@acme.io or call +1 415 555 0100, card 4111 1111 1111 1111, "
    "IBAN GB82 WEST 1234 5698 7654 32"
)


def test_masks_patterns():
    vault: dict[str, str] = {}
    out = mask(TEXT, vault)
    for value in (
        "ana@acme.io",
        "+1 415 555 0100",
        "4111 1111 1111 1111",
        "GB82 WEST 1234 5698 7654 32",
    ):
        assert value not in out
    assert "<EMAIL_ADDRESS_1>" in out
    assert len(vault) == 4


def test_round_trip_restores_values():
    vault: dict[str, str] = {}
    masked = mask(TEXT, vault)
    assert unmask(masked, vault) == TEXT
    reply = "page.fill('#email', '<EMAIL_ADDRESS_1>')"
    assert unmask(reply, vault) == "page.fill('#email', 'ana@acme.io')"


def test_same_value_same_placeholder():
    vault: dict[str, str] = {}
    out = mask("ana@acme.io then ana@acme.io and bo@acme.io", vault)
    assert out == "<EMAIL_ADDRESS_1> then <EMAIL_ADDRESS_1> and <EMAIL_ADDRESS_2>"


def test_vault_carries_across_texts_of_one_call():
    vault: dict[str, str] = {}
    mask("ana@acme.io", vault)
    assert mask("bo@acme.io and ana@acme.io", vault) == "<EMAIL_ADDRESS_2> and <EMAIL_ADDRESS_1>"


@pytest.mark.parametrize(
    "text",
    [
        "Ana Smith",  # names need a language model; not masked
        "Policy AB-12345 renews on 2026-01-02",
        "Order 1234 5678 9012 3456",  # 16 digits that fail the Luhn check
        "Version 10.2.3, build 20261130",
        "Total: $1,234.56",
        "Sign in with {{username}} and {{password}}",
    ],
)
def test_ordinary_text_is_unchanged(text):
    assert mask(text, {}) == text


@pytest.mark.parametrize(
    "secret",
    [
        "AKIAIOSFODNN7EXAMPLE",
        "sk-proj-abcdefghijklmnopqrstuvwxyz012345",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "xoxb-123456789012-abcdefghijkl",
        "AIzaSyA1234567890abcdefghijklmnopqrstuv",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.abcdefghijklmnopqrstu",
        "Bearer abcdefghijklmnopqrstuvwxyz0123",
    ],
)
def test_secrets_are_masked_and_never_restored(secret):
    vault: dict[str, str] = {}
    out = mask(f"key: {secret} end", vault)
    assert secret not in out
    assert "<SECRET_1>" in out
    assert secret not in unmask(out, vault)


def test_private_key_block_is_masked():
    block = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----"
    out = mask(f"cfg {block} done", {})
    assert "MIIEow" not in out


def test_unmask_without_vault_entries_is_identity():
    assert unmask("nothing <EMAIL_ADDRESS_9> here", {}) == "nothing <EMAIL_ADDRESS_9> here"
