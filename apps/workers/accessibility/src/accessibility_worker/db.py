"""Database engine for the accessibility worker — the same `DATABASE_URL`
convention as the other workers, without importing `apps/api`."""

import os

from sqlmodel import create_engine

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:5433/aitestgen",
)

engine = create_engine(
    DATABASE_URL,
    echo=False,
    connect_args={"connect_timeout": 10, "options": "-c statement_timeout=30000"},
)
