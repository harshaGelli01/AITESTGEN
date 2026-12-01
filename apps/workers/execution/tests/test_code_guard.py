"""Every test run goes through `_run_playwright_test`; a spec that reaches
into the worker (Explorer's, recorded, generated or edited) is refused there,
reported as blocked with the reason, and never started."""

import execution_worker.activities as activities_module
import pytest


def _spec(tmp_path, code: str) -> str:
    (tmp_path / "tests").mkdir(exist_ok=True)
    (tmp_path / "tests" / "a.spec.ts").write_text(code)
    return "tests/a.spec.ts"


async def test_guarded_spec_is_blocked_without_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    async def must_not_run(*args, **kwargs):
        raise AssertionError("playwright ran")

    monkeypatch.setattr(activities_module, "run_process", must_not_run)
    spec = _spec(tmp_path, "import { test } from '@playwright/test';\nconsole.log(process.env);\n")
    outcome = await activities_module._run_playwright_test(tmp_path, spec, {}, 30.0, "r1")
    assert outcome["status"] == "blocked"
    assert outcome["blocked_reason"].startswith("Vantage guard: line 2: uses process")
    assert outcome["artifact_paths"] == []


async def test_clean_spec_runs(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    ran = []

    async def fake_run_process(*args, **kwargs):
        ran.append(args)
        return 0, b'{"suites": []}', b""

    monkeypatch.setattr(activities_module, "run_process", fake_run_process)
    spec = _spec(tmp_path, "import { test } from '@playwright/test';\ntest('a', async () => {});\n")
    await activities_module._run_playwright_test(tmp_path, spec, {}, 30.0, "r2")
    assert ran
