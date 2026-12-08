"""Expiring dynamic client registrations, shared across Gateway workers."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import psycopg

from gateway_mcp.services.storage_core import _connect, ensure_schema, postgres_enabled


MAX_REGISTRATIONS = 8192
MAX_METADATA_BYTES = 16 * 1024


class ClientRegistryUnavailable(RuntimeError):
    pass


def _local_connection():
    # Standalone Gateways without PostgreSQL still need registrations after restart.
    folder = Path.home() / ".local" / "state" / "gateway-mcp"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "oauth-clients.sqlite3", timeout=5)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS clients "
                   "(lookup_key TEXT PRIMARY KEY, metadata TEXT NOT NULL, expires_at INTEGER NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS clients_expiry ON clients(expires_at)")
    except Exception:
        db.close()
        raise
    return db


def save_registration(key: str, metadata: dict, expires: int) -> None:
    data = json.dumps(metadata, ensure_ascii=False)
    if len(data.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValueError("OAuth registration metadata exceeds 16 KiB")
    try:
        if postgres_enabled():
            ensure_schema()
            with _connect() as db:
                # Serialize admission across workers on this public endpoint only.
                db.execute("LOCK TABLE gateway_oauth_registered_clients IN SHARE ROW EXCLUSIVE MODE")
                db.execute("DELETE FROM gateway_oauth_registered_clients WHERE expires_at <= now()")
                if db.execute("SELECT count(*) AS n FROM gateway_oauth_registered_clients").fetchone()["n"] >= MAX_REGISTRATIONS:
                    raise ClientRegistryUnavailable("OAuth client registry full")
                db.execute("INSERT INTO gateway_oauth_registered_clients (lookup_key, metadata, expires_at) "
                           "VALUES (%s, %s::jsonb, to_timestamp(%s))",
                           (key, data, expires))
        else:
            with closing(_local_connection()) as db, db:
                db.execute("DELETE FROM clients WHERE expires_at <= ?", (int(time.time()),))
                if db.execute("SELECT count(*) FROM clients").fetchone()[0] >= MAX_REGISTRATIONS:
                    raise ClientRegistryUnavailable("OAuth client registry full")
                db.execute("INSERT INTO clients (lookup_key, metadata, expires_at) VALUES (?, ?, ?)", (key, data, expires))
    except (psycopg.Error, sqlite3.Error, OSError, RuntimeError) as exc:
        raise ClientRegistryUnavailable("OAuth client registry unavailable") from exc


def get_registration(key: str) -> dict:
    try:
        if postgres_enabled():
            ensure_schema()
            with _connect() as db:
                row = db.execute("SELECT metadata FROM gateway_oauth_registered_clients "
                                 "WHERE lookup_key = %s AND expires_at > now()", (key,)).fetchone()
            if row:
                return row["metadata"]
        else:
            with closing(_local_connection()) as db:
                row = db.execute("SELECT metadata FROM clients WHERE lookup_key = ? AND expires_at > ?",
                                 (key, int(time.time()))).fetchone()
            if row:
                return json.loads(row[0])
    except (psycopg.Error, sqlite3.Error, OSError, RuntimeError) as exc:
        raise ClientRegistryUnavailable("OAuth client registry unavailable") from exc
    raise ValueError("unknown or expired OAuth client_id")
