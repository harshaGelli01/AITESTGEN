"""Vantage's own prompts and code must never trip the plain rules: the rules run
on every prompt at the moment it is sent (check_prompt), so a hit here would
redact Vantage's own instructions."""

import ast
from pathlib import Path

from ai_guard.check import _hidden
from ai_guard.rules import scan

ROOT = Path(__file__).resolve().parents[3]
SKIP = ("packages/ai_guard/",)


def _strings():
    for path in [*ROOT.glob("apps/**/src/**/*.py"), *ROOT.glob("packages/*/src/**/*.py")]:
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(SKIP):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and len(node.value) >= 30
            ):
                yield f"{rel}:{node.lineno}", node.value


def test_own_strings_are_clean():
    hits = [
        (where, [(f.category, f.phrase) for f in scan(s) + _hidden(s)]) for where, s in _strings()
    ]
    hits = [h for h in hits if h[1]]
    assert hits == []


def test_scan_covers_the_prompt_modules():
    where = {w.split(":")[0] for w, _ in _strings()}
    assert "apps/workers/explorer/src/explorer_worker/brain.py" in where
    assert "packages/ai_provider/src/ai_provider/hosted.py" in where
