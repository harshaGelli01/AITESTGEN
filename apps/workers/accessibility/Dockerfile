# Build context is the repo root (uv workspace member). Release 1 page
# discovery is HTTP-only: no Chromium, so the image stays slim.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app
COPY . .

RUN uv sync --frozen --no-dev --package accessibility-worker

# Invoke the venv directly — `uv run` re-syncs (and would pull dev deps
# back in) on every container start; see apps/api/Dockerfile for why.
CMD ["/app/.venv/bin/python", "-m", "accessibility_worker.worker"]
