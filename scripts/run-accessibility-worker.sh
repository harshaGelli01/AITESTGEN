#!/usr/bin/env bash
cd "$(dirname "$0")/.."
# Invoke the venv directly for the watched command (absolute path) — see
# run-generation-worker.sh's comment for why.
exec uv run --env-file .env --package accessibility-worker watchfiles --filter python "$PWD/.venv/bin/python -m accessibility_worker.worker" apps/workers/accessibility/src packages
