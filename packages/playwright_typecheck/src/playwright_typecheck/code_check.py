"""The AI guard for test code: AI-written (or recorded) Playwright tests may
only drive the browser. Checked on the TypeScript syntax tree (ast-grep), so
words inside comments and strings never count.

Refused:
- imports other than @playwright/test, the project's `../../support/*`
  helpers, and fs / path / zlib / os (with or without `node:`), whether by
  `import`, `import()` or `require()`;
- reaching the worker: `process`, `global`, `globalThis`, `module`,
  `require` passed around, `eval`, `Function`, `.constructor`,
  `XMLHttpRequest`, `WebSocket`, `Deno`, `Bun`;
- `fetch()` to an outside address (relative `fetch('/api/…')` inside the page
  is fine);
- strings naming the worker's files: /proc/, /etc/, /var/run/secrets,
  aitestgen-execution, .auth/, state.json.

ponytail: a static check, not a sandbox — computed property names or escape
sequences can still hide a name. Running tests as a separate user with no
secrets (ops/k8s execution worker) is the layer that contains what slips by."""

import re

from ast_grep_py import SgNode, SgRoot

_MODULES = {"@playwright/test", "playwright", "fs", "fs/promises", "path", "zlib", "os"}
_SUPPORT = re.compile(r"^\.\./\.\./support/[A-Za-z0-9_-]+$")
_IDENTIFIERS = {
    "process": "the worker's settings and processes",
    "global": "the worker's global objects",
    "globalThis": "the worker's global objects",
    "module": "the worker's module loader",
    "require": "the worker's module loader",
    "eval": "code built at run time",
    "Function": "code built at run time",
    "XMLHttpRequest": "the network outside the application",
    "WebSocket": "the network outside the application",
    "Deno": "the worker's settings and processes",
    "Bun": "the worker's settings and processes",
}
_PROPERTIES = {"constructor", "__proto__", "mainModule"}
_PATHS = ("/proc/", "/etc/", "/var/run/secrets", "aitestgen-execution", ".auth/", "state.json")
_OUTSIDE = re.compile(r"^(https?:)?//", re.IGNORECASE)


def _allowed_module(name: str) -> bool:
    return name.removeprefix("node:") in _MODULES or bool(_SUPPORT.match(name))


def _first_string(node: SgNode | None) -> str | None:
    """The text of the first string literal argument, or None when it isn't one."""
    if node is None:
        return None
    for child in node.children():
        if child.kind() in ("string", "template_string"):
            return "".join(f.text() for f in child.children() if f.kind() == "string_fragment")
        if child.kind() not in ("(", ")", ","):
            return None
    return None


def _leading_string(args: SgNode | None) -> str | None:
    """The string the first argument starts with — through `(…)` and the left
    side of `+` — so `'https://x/?d=' + data` still shows its address."""
    if args is None:
        return None
    node = next((c for c in args.children() if c.kind() not in ("(", ")", ",")), None)
    while node is not None and node.kind() in ("parenthesized_expression", "binary_expression"):
        node = next((c for c in node.children() if c.kind() not in ("(", ")")), None)
    if node is not None and node.kind() in ("string", "template_string"):
        return "".join(f.text() for f in node.children() if f.kind() == "string_fragment")
    return None


def check_test_code(code: str) -> list[str]:
    """Why this test code may not be saved or run; empty when it is fine."""
    root = SgRoot(code, "typescript").root()
    errors: dict[str, None] = {}

    def refuse(node: SgNode, message: str) -> None:
        errors[f"Vantage guard: line {node.range().start.line + 1}: {message}"] = None

    for node in root.find_all(kind="import_statement") + root.find_all(kind="export_statement"):
        source = node.field("source")
        if source is None:
            continue
        name = "".join(f.text() for f in source.children() if f.kind() == "string_fragment")
        if not _allowed_module(name):
            verb = "imports" if node.kind() == "import_statement" else "re-exports"
            refuse(
                node,
                f"{verb} '{name}' — test code may only import @playwright/test, "
                "the project's support helpers and fs, path, zlib or os",
            )

    for call in root.find_all(kind="call_expression"):
        callee = call.field("function")
        if callee is None:
            continue
        args = call.field("arguments")
        if callee.kind() == "import":
            name = _first_string(args)
            if name is None or not _allowed_module(name):
                refuse(
                    call,
                    f"loads '{name}' at run time — test code may only use fs, path, zlib or os",
                )
        elif callee.kind() == "identifier" and callee.text() == "require":
            name = _first_string(args)
            if name is None or not _allowed_module(name):
                refuse(call, f"requires '{name}' — test code may only use fs, path, zlib or os")
        elif callee.kind() == "identifier" and callee.text() == "fetch":
            url = _leading_string(args)
            if url is not None and _OUTSIDE.match(url):
                refuse(
                    call,
                    "calls fetch() on an outside address — test code may only reach "
                    "the application (use page.request or a relative address)",
                )

    for ident in root.find_all(kind="identifier"):
        name = ident.text()
        if name not in _IDENTIFIERS:
            continue
        parent = ident.parent()
        if name == "require" and parent is not None and parent.kind() == "call_expression":
            continue  # require('…') itself is checked above
        refuse(ident, f"uses {name} — test code may not reach {_IDENTIFIERS[name]}")

    # `.constructor` (or `["constructor"]`, `["__proto__"]`, `["mainModule"]`)
    # reaches the Function constructor or Node's loader without naming them.
    for prop in root.find_all(kind="property_identifier"):
        parent = prop.parent()
        if (
            prop.text() in _PROPERTIES
            and parent is not None
            and parent.kind() == "member_expression"
        ):
            refuse(prop, f"uses .{prop.text()} — test code may not build code at run time")
    for sub in root.find_all(kind="subscript_expression"):
        index = sub.field("index")
        if index is not None and index.kind() in ("string", "template_string"):
            name = "".join(f.text() for f in index.children() if f.kind() == "string_fragment")
            if name in _PROPERTIES:
                refuse(sub, f"uses [{name!r}] — test code may not build code at run time")

    for fragment in root.find_all(kind="string_fragment"):
        for path in _PATHS:
            if path in fragment.text():
                refuse(fragment, f"names '{path}' — test code may not read the worker's files")
                break

    return list(errors)
