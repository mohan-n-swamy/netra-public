"""Apply pending SQL migrations in order; track in netra.schema_migrations.
Forward-only. Run: NETRA_DATABASE_URL=... python -m web.db.migrate
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from web.db import conn  # noqa: E402

MIG_DIR = Path(__file__).parent / "migrations"


def applied(c) -> set[str]:
    c.execute("CREATE SCHEMA IF NOT EXISTS netra")
    c.execute("CREATE TABLE IF NOT EXISTS netra.schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())")
    return {r["name"] for r in c.execute("SELECT name FROM netra.schema_migrations").fetchall()}


def main() -> int:
    files = sorted(MIG_DIR.glob("*.sql"))
    with conn() as c:
        # Serialize deploy/scorer migrations through commit, including first schema creation.
        c.execute("SELECT pg_advisory_xact_lock(%s, %s)", (0x4E455452, 1))  # NETR / migrations
        done = applied(c)
        ran = 0
        for f in files:
            if f.name in done:
                continue
            print(f"applying {f.name} …", flush=True)
            c.execute(f.read_text())
            c.execute("INSERT INTO netra.schema_migrations (name) VALUES (%s)", (f.name,))
            ran += 1
        print(f"migrations: {ran} applied, {len(done)} already present, {len(files)} total")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
