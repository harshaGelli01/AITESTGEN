#!/usr/bin/env bash
set -uo pipefail

# Resolve the repo root from this script's own location (following symlinks)
# rather than from the caller's cwd, so logs always land in <repo>/logs no
# matter where dev-start.sh is invoked from.
src=${BASH_SOURCE[0]}
while [ -L "$src" ]; do
  dir=$(cd -P "$(dirname "$src")" && pwd)
  src=$(readlink "$src")
  case $src in /*) ;; *) src=$dir/$src ;; esac
done
ROOT=$(cd -P "$(dirname "$src")/.." && pwd)
LOG_DIR=$ROOT/logs

cd "$ROOT" || exit 1
mkdir -p "$LOG_DIR"

check_url() { curl -s -o /dev/null -w '%{http_code}' "$1" 2>/dev/null; }

# Web has no dependency on Postgres/Temporal/Vault - start it before/alongside
# docker instead of after it. (Deliberately NOT also backgrounding a `uv sync`
# prewarm here - measured on Windows that piling every sync on top of docker
# and npm install at once causes enough CPU/disk contention to be a net
# slowdown instead of a speedup.)
if [ "$(check_url http://localhost:5173)" != "200" ]; then
  echo "[dev-up] starting web in parallel with docker..."
  (cd "$ROOT/apps/web" && { [ -d node_modules ] || npm install; } && npm run dev) >"$LOG_DIR/web.log" 2>&1 &
fi

# recording-worker is the one worker that always runs containerized, even
# in local dev (Xvfb/x11vnc are Linux-only - see docker-compose.yml's own
# comment). Unlike the other three workers' `uv run`, a plain `docker
# compose up` won't pick up source edits on its own once an image already
# exists, so rebuild it explicitly before bringing the stack up.
echo "[dev-up] rebuilding recording-worker image..."
if ! docker compose build recording-worker; then
  echo "[dev-up] docker compose build failed for recording-worker"
  exit 1
fi

echo "[dev-up] docker compose up -d --wait ..."
if ! docker compose up -d --wait; then
  echo "[dev-up] docker compose failed - is Docker running?"
  exit 1
fi

if [ "$(check_url http://localhost:8000/openapi.json)" != "200" ]; then
  echo "[dev-up] starting API..."
  uv run --env-file .env --package api uvicorn api.main:app --reload --port 8000 >"$LOG_DIR/api.log" 2>&1 &
fi

if ! pgrep -f "discovery_worker.worker" >/dev/null 2>&1; then
  echo "[dev-up] starting discovery worker..."
  "$ROOT/scripts/run-discovery-worker.sh" >"$LOG_DIR/discovery-worker.log" 2>&1 &
fi

if ! pgrep -f "generation_worker.worker" >/dev/null 2>&1; then
  # PlaywrightGenerationActivity's typecheck gate (Checklist rule 3) shells
  # out to a real tsc here - without this install every Generate Suite run
  # fails the typecheck step for every Scenario, silently (SuiteGeneration-
  # Workflow reports COMPLETED with 0 TestAssets written, no error surfaced).
  # Lives in packages/playwright_typecheck/typecheck now (Record and Play
  # extracted it into a shared package so apps/workers/recording can reuse
  # the same gate) - generation_worker.typecheck is just a re-export shim.
  [ -d "$ROOT/packages/playwright_typecheck/typecheck/node_modules" ] || (cd "$ROOT/packages/playwright_typecheck/typecheck" && npm install)
  echo "[dev-up] starting generation worker..."
  "$ROOT/scripts/run-generation-worker.sh" >"$LOG_DIR/generation-worker.log" 2>&1 &
fi

if ! pgrep -f "execution_worker.worker" >/dev/null 2>&1; then
  echo "[dev-up] starting execution worker..."
  "$ROOT/scripts/run-execution-worker.sh" >"$LOG_DIR/execution-worker.log" 2>&1 &
fi

if ! pgrep -f "explorer_worker.worker" >/dev/null 2>&1; then
  echo "[dev-up] starting explorer worker..."
  "$ROOT/scripts/run-explorer-worker.sh" >"$LOG_DIR/explorer-worker.log" 2>&1 &
fi

if ! pgrep -f "accessibility_worker.worker" >/dev/null 2>&1; then
  echo "[dev-up] starting accessibility worker..."
  "$ROOT/scripts/run-accessibility-worker.sh" >"$LOG_DIR/accessibility-worker.log" 2>&1 &
fi

# Best-effort, backgrounded: refresh generated API types once the API
# responds. Web is already up by now - this never blocks it.
"$ROOT/scripts/wait-and-gen-types.sh" >"$LOG_DIR/typegen.log" 2>&1 &

cat <<EOF

[dev-up] AITestGen is up (or was already running):
  Web:      http://localhost:5173
  API:      http://localhost:8000/docs
  Temporal: http://localhost:8233
  Sign-in:  dev@example.com / devpassword123
  Logs:     $LOG_DIR/{web,api,discovery-worker,generation-worker,execution-worker,explorer-worker,accessibility-worker,typegen}.log
  Tail:     tail -f $LOG_DIR/*.log
  Stop:     $ROOT/scripts/dev-stop.sh        (add --keep-docker to leave Postgres/Temporal/Vault up)
EOF
