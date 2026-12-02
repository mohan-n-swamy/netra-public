"""Postgres access for the Netra review webapp (psycopg 3, raw SQL, no ORM).

Connection by DSN precedence:
  1. NETRA_DATABASE_URL  (full DSN — compose-internal on the VPS)
  2. composed from PG_HOST/PG_PORT/PG_DB/NETRA_PG_PASSWORD (+ user netra_app)

The webapp + the migrate runner + Netra's dual-write all go through here.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row


def dsn() -> str:
    url = os.environ.get("NETRA_DATABASE_URL")
    if url:
        return url
    host = os.environ.get("PG_HOST", "127.0.0.1")
    port = os.environ.get("PG_PORT", "5432")
    db = os.environ.get("PG_DB", "netra")
    user = os.environ.get("NETRA_PG_USER", "netra_app")
    pw = os.environ.get("NETRA_PG_PASSWORD", "")
    return f"postgresql://{user}:{pw}@{host}:{port}/{db}"


@contextmanager
def conn() -> Iterator[psycopg.Connection]:
    c = psycopg.connect(dsn(), row_factory=dict_row)
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def fetchall(sql: str, params: tuple = ()) -> list[dict]:
    with conn() as c:
        return c.execute(sql, params).fetchall()


def fetchone(sql: str, params: tuple = ()) -> dict | None:
    with conn() as c:
        return c.execute(sql, params).fetchone()


def execute(sql: str, params: tuple = ()) -> None:
    with conn() as c:
        c.execute(sql, params)


# ── RBAC read (cross-DB, read-only) ──────────────────────────────────────────
# Roles live in VOC CT's own DB (rbac.user_role in voc_control_tower), NOT in netra-db.
# netra-app reads it over a SEPARATE read-only DSN so role resolution uses the single
# source of truth (VOC CT RBAC) instead of duplicating the table. If NETRA_RBAC_DATABASE_URL
# is unset/unreachable, fetchone_rbac returns None → caller degrades to viewer (fail-safe).
def rbac_dsn() -> str | None:
    return os.environ.get("NETRA_RBAC_DATABASE_URL") or None


def fetchone_rbac(sql: str, params: tuple = ()) -> dict | None:
    url = rbac_dsn()
    if not url:
        return None
    # short connect timeout — a slow/down RBAC DB must not hang page loads
    c = psycopg.connect(url, row_factory=dict_row, connect_timeout=3)
    try:
        return c.execute(sql, params).fetchone()
    finally:
        c.close()


def fetchall_rbac(sql: str, params: tuple = ()) -> list[dict]:
    url = rbac_dsn()
    if not url:
        return []
    c = psycopg.connect(url, row_factory=dict_row, connect_timeout=3)
    try:
        return c.execute(sql, params).fetchall()
    finally:
        c.close()
