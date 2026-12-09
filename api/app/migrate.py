"""Apply plain SQL migrations idempotently (forward-only, checksummed, advisory-locked).

Usage: python -m app.migrate
"""

import hashlib
import os
from pathlib import Path

import psycopg

LOCK_ID = 811231988


def migrations_dir() -> Path:
    override = os.environ.get("EVALPLANE_MIGRATIONS_DIR")
    if override:
        return Path(override)
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "db" / "migrations", here.parent.parent / "db" / "migrations"):
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("migrations directory not found; set EVALPLANE_MIGRATIONS_DIR")


def migrate(database_url: str | None = None) -> list[str]:
    url = database_url or os.environ["DATABASE_URL"]
    applied_now: list[str] = []
    with psycopg.connect(url, connect_timeout=10) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                   name text PRIMARY KEY,
                   checksum text NOT NULL,
                   applied_at timestamptz NOT NULL DEFAULT now()
               )"""
        )
        applied = dict(conn.execute("SELECT name, checksum FROM schema_migrations").fetchall())
        for path in sorted(migrations_dir().glob("[0-9][0-9][0-9]_*.sql")):
            source = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(source.encode()).hexdigest()
            if path.name in applied:
                if applied[path.name] != checksum:
                    raise ValueError(f"Previously applied migration changed: {path.name}")
                continue
            conn.execute(source)
            conn.execute(
                "INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)",
                (path.name, checksum),
            )
            applied_now.append(path.name)
    return applied_now


if __name__ == "__main__":
    done = migrate()
    print(f"EvalPlane migrations applied: {done or 'none (up to date)'}")
