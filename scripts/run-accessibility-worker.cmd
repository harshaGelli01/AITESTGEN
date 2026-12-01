@echo off
cd /d "%~dp0.."
rem An absolute, forward-slash interpreter path: watchfiles runs the command
rem without a shell, and a relative ".venv/Scripts/python.exe" exits at once
rem on some Python 3.14 installs.
set "A11Y_PY=%CD:\=/%/.venv/Scripts/python.exe"
uv run --env-file .env --package accessibility-worker watchfiles --filter python "%A11Y_PY% -m accessibility_worker.worker" apps/workers/accessibility/src packages
