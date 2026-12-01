"""Checklist rule 3 — mandatory typecheck gate: `tsc --noEmit` against real
`@playwright/test` types catches undefined-variable/hallucinated-matcher bugs
in LLM-generated code at compile time, before it's ever persisted as a
TestAsset or run as a real test. Needs `npm install` run once in ../../typecheck.

Extracted from `generation_worker.typecheck` (generation-worker re-imports it
unchanged, via a thin re-export shim) so `apps/workers/recording` — a
different app, not generation-worker — can run the exact same gate on
Codegen's own recorded output before persisting it, without depending on the
whole generation worker for one function."""

import os
import shutil
import uuid

from playwright_typecheck.code_check import check_test_code
from playwright_typecheck.process_tree import run_process

_TYPECHECK_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "typecheck")
)
_TSC_JS = os.path.join(_TYPECHECK_DIR, "node_modules", "typescript", "bin", "tsc")


class TypecheckUnavailable(Exception):
    """node_modules for packages/playwright_typecheck/typecheck isn't
    installed — run `npm install` there."""


async def typecheck_playwright_code(code: str) -> list[str]:
    """Returns tsc's error lines; an empty list means it type-checks clean.
    Invokes `node <typescript/bin/tsc>` directly rather than the npm-installed
    `tsc`/`tsc.cmd` shim — a real executable (`node`) runs identically on
    Windows/Linux, no shell needed either way."""
    if not os.path.exists(_TSC_JS):
        raise TypecheckUnavailable(f"{_TSC_JS} not found — run `npm install` in {_TYPECHECK_DIR}")
    # AI guard first: code that reaches into the worker is never type-checked,
    # saved or run. Every caller already treats a non-empty list as unusable.
    if guard_errors := check_test_code(code):
        return guard_errors

    # Unique per-call subdirectory (not a single fixed filename) so two
    # concurrent generation calls on the same worker process never typecheck
    # each other's files together — Node's module resolution still walks up
    # to the parent's node_modules from here.
    #
    # The generated code always imports the shared helpers via
    # '../../support/auth' and '../../support/config' — the prompt tells the
    # LLM the real exported spec lives two directories below the project
    # root (tests/<suite>/<name>.spec.ts, see hosted.py's
    # _PLAYWRIGHT_PROMPT_SYSTEM). Mirror that same two-level depth here
    # (tests/suite/generated.spec.ts) with stub support/ modules alongside,
    # or that import never resolves and every auth-requiring spec fails
    # typecheck regardless of whether the generated code is actually correct.
    run_id = uuid.uuid4().hex
    run_root = os.path.join(_TYPECHECK_DIR, ".runs", run_id)
    spec_dir = os.path.join(run_root, "tests", "suite")
    support_dir = os.path.join(run_root, "support")
    os.makedirs(spec_dir)
    os.makedirs(support_dir)
    spec_path = os.path.join(spec_dir, "generated.spec.ts")
    try:
        with open(spec_path, "w", encoding="utf-8") as f:
            f.write(code)
        with open(os.path.join(support_dir, "config.ts"), "w", encoding="utf-8") as f:
            f.write("export const CREDENTIALS = { username: '', password: '' }\n")
        with open(os.path.join(support_dir, "auth.ts"), "w", encoding="utf-8") as f:
            f.write(
                "import type { Page } from '@playwright/test'\n"
                "export async function fillCredentials("
                "page: Page, username?: string, password?: string): Promise<void> {}\n"
            )
        with open(os.path.join(support_dir, "interactions.ts"), "w", encoding="utf-8") as f:
            f.write(
                "import type { Locator } from '@playwright/test'\n"
                "export async function ensureVisible("
                "locator: Locator, timeout?: number): Promise<Locator> { return locator }\n"
            )
        returncode, stdout, stderr = await run_process(
            "node",
            _TSC_JS,
            "--noEmit",
            "--skipLibCheck",
            "--target",
            "ES2022",
            "--module",
            "commonjs",
            "--moduleResolution",
            "node",
            "--esModuleInterop",
            spec_path,
            cwd=_TYPECHECK_DIR,
        )
        if returncode == 0:
            return []
        output = (stdout.decode(errors="replace") + stderr.decode(errors="replace")).strip()
        return output.splitlines() if output else [f"tsc exited {returncode} with no output"]
    finally:
        shutil.rmtree(run_root, ignore_errors=True)
