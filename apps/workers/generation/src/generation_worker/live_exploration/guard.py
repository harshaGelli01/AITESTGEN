"""The AI guard for the live test-case agent (agent.run_exploration): the
model may only drive the application.

- Tools: only the ones the agent's prompt offers. Never `browser_evaluate`
  (JavaScript in the signed-in page), `browser_file_upload` (the worker's
  files), `browser_install`, network/console reads or tab creation.
- Addresses: `browser_navigate` only to the application's own hosts, its
  sign-in host and the organization's approved domains.
- Clicks: a destructive, money, approval or sign-out control only when the
  user's request asks for that action (ai_guard.rules.needs_approval).
- Network: the MCP browser blocks requests to internal addresses (cloud
  metadata, localhost, private ranges, the cluster's own services), except
  hosts the application itself lives on.

A refused action is not run; the agent's history says why, so the model
picks another step."""

from urllib.parse import urlsplit

from ai_guard.rules import needs_approval

ALLOWED_TOOLS = frozenset(
    {
        "browser_snapshot",
        "browser_wait_for",
        "browser_click",
        "browser_type",
        "browser_hover",
        "browser_select_option",
        "browser_press_key",
        "browser_navigate",
        "browser_navigate_back",
        "browser_handle_dialog",
        "browser_tabs",
    }
)
_TAB_ACTIONS = {"list", "select"}

# Internal destinations a page must never reach from the agent's browser.
_INTERNAL = [
    "169.254.169.254",
    "metadata.google.internal",
    "localhost",
    "127.0.0.1",
    "[::1]",
    "0.0.0.0",
    "10.*",
    "192.168.*",
    *[f"172.{n}.*" for n in range(16, 32)],
    "*.internal",
    "*.local",
    "*.svc",
    "*.svc.cluster.local",
    "vault",
    "temporal",
    "temporal-ui",
    "postgres",
    "api",
    "web",
    "recording-worker",
]


def _host(url: str) -> str | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return parts.hostname.lower().rstrip(".")


def app_domains(urls: list[str | None], approved: list[str]) -> list[str]:
    """Hosts the agent may open: the application's own URLs and the
    organization's approved domains (each also covers its subdomains)."""
    hosts = [h for u in urls if u and (h := _host(u))]
    return list(dict.fromkeys(hosts + [d.lower().rstrip(".") for d in approved if d]))


def _inside(host: str, domains: list[str]) -> bool:
    return any(host == d or host.endswith(f".{d}") for d in domains)


def internal_origins(app_hosts: list[str]) -> list[str]:
    """`--blocked-origins` for the agent's browser: every internal pattern
    that doesn't match a host the application itself uses."""

    def matches(pattern: str, host: str) -> bool:
        if pattern.startswith("*."):
            return host.endswith(pattern[1:])
        if pattern.endswith(".*"):
            return host.startswith(pattern[:-1])
        return host == pattern.strip("[]")

    return [p for p in _INTERNAL if not any(matches(p, h) for h in app_hosts)]


def refusal(
    tool_name: str,
    tool_args: dict,
    *,
    label: str,
    requirement: str,
    domains: list[str] | None,
) -> str | None:
    """Why the agent may not take this action, or None when it may."""
    if tool_name not in ALLOWED_TOOLS:
        return (
            f"Skipped: {tool_name} is not allowed for Vantage's test agent. "
            "Use the page's own controls."
        )
    if tool_name == "browser_tabs" and tool_args.get("action") not in _TAB_ACTIONS:
        return "Skipped: the test agent may only list or switch tabs."
    if tool_name == "browser_navigate" and domains is not None:
        url = str(tool_args.get("url") or "")
        host = _host(url)
        if host is None or not _inside(host, domains):
            return (
                f"Skipped: {url} is outside the application. Stay on the application's own pages."
            )
    if tool_name == "browser_click" and needs_approval(label, requirement):
        return (
            f"Skipped: '{label}' deletes data, moves money, approves or signs out, and the "
            "request didn't ask for that. Choose another step."
        )
    return None
