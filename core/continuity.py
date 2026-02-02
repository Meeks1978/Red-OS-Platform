from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

# ---- optional db dependency (fail-soft) ----
try:
    import psycopg  # type: ignore
    from psycopg.rows import dict_row  # type: ignore
    HAS_PSYCOPG = True
except Exception:
    psycopg = None  # type: ignore
    dict_row = None  # type: ignore
    HAS_PSYCOPG = False

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _dsn() -> Optional[str]:
    # fail-soft: missing DSN should degrade continuity, not crash Red
    dsn = os.environ.get("RED_DB_DSN", "").strip()
    return dsn or None

def connect():
    if not HAS_PSYCOPG:
        raise RuntimeError("psycopg not installed")
    dsn = _dsn()
    if not dsn:
        raise RuntimeError("RED_DB_DSN not set")
    return psycopg.connect(dsn, row_factory=dict_row)  # type: ignore

def _degraded(reason: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "pillar": "continuity",
        "score": 35,
        "status": "degraded",
        "reason": reason,
        "signals": {
            "db_enabled": False,
            "psycopg_installed": HAS_PSYCOPG,
            "dsn_set": bool(_dsn()),
        },
    }
    if extra:
        payload["signals"].update(extra)
    return payload


def _safe_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        # allow callers to degrade instead of crashing the process
        raise RuntimeError(f"{fn.__name__} failed: {e.__class__.__name__}: {e}") from e

def migrate():
    ddl = """
    CREATE TABLE IF NOT EXISTS red_state (
        key TEXT PRIMARY KEY,
        value_json JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL
    );

    CREATE TABLE IF NOT EXISTS red_events (
        id UUID PRIMARY KEY,
        ts TIMESTAMPTZ NOT NULL,
        kind TEXT NOT NULL,
        actor TEXT NOT NULL,
        idempotency_key TEXT,
        payload_json JSONB NOT NULL
    );

    CREATE UNIQUE INDEX IF NOT EXISTS red_events_idem_uq
      ON red_events (idempotency_key)
      WHERE idempotency_key IS NOT NULL;
    """
    with connect() as cx:
        with cx.cursor() as cur:
            cur.execute(ddl)
        cx.commit()


def set_state(key: str, value: Dict[str, Any]):
    with connect() as cx:
        with cx.cursor() as cur:
            cur.execute(
                """
                INSERT INTO red_state(key, value_json, updated_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (key)
                DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = EXCLUDED.updated_at
                """,
                (key, json.dumps(value), utc_now()),
            )
        cx.commit()


def get_state(key: str) -> Optional[Dict[str, Any]]:
    with connect() as cx:
        with cx.cursor() as cur:
            cur.execute("SELECT value_json FROM red_state WHERE key=%s", (key,))
            row = cur.fetchone()
            return row["value_json"] if row else None


def append_event(kind: str, actor: str, payload: Dict[str, Any], idempotency_key: Optional[str] = None):
    eid = uuid.uuid4()
    with connect() as cx:
        with cx.cursor() as cur:
            try:
                cur.execute(
                    """
                    INSERT INTO red_events(id, ts, kind, actor, idempotency_key, payload_json)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (eid, utc_now(), kind, actor, idempotency_key, json.dumps(payload)),
                )
            except psycopg.errors.UniqueViolation:
                cx.rollback()
                return
        cx.commit()


def reconcile_on_startup(service_name: str = "red"):
    """
    Called once during core startup. This is what makes Continuity real.
    Fail-soft: if DB isn't available, do not crash the entire Red core.
    """
    # If DB isn't configured, just do nothing (degraded continuity)
    if not HAS_PSYCOPG:
        return
    if not _dsn():
        return

    # DB is intended to be active; try to reconcile
    migrate()

    identity = get_state("identity")
    if not identity:
        identity = {
            "service": service_name,
            "created_at": utc_now().isoformat(),
            "instance": str(uuid.uuid4()),
        }
        set_state("identity", identity)

    runtime = get_state("runtime")
    if not runtime:
        runtime = {
            "boot_count": 0,
            "last_boot_at": None,
            "status": "cold_start",
            "pending": {"approvals": [], "tasks": []},
        }

    runtime["boot_count"] = int(runtime.get("boot_count", 0)) + 1
    runtime["last_boot_at"] = utc_now().isoformat()
    runtime["status"] = "running"
    set_state("runtime", runtime)

    append_event(
        kind="boot",
        actor="continuity",
        payload={"service": service_name, "boot_count": runtime["boot_count"], "runtime_status": runtime["status"]},
        idempotency_key=f"boot:{identity['instance']}:{runtime['boot_count']}",
    )

def continuity_summary() -> Dict[str, Any]:
    """
    In-process pillar provider for core/pillars.py
    Fail-soft: return degraded if DB dependency isn't available.
    """
    if not HAS_PSYCOPG:
        return _degraded("psycopg not installed")

    if not _dsn():
        return _degraded("RED_DB_DSN not set")

    try:
        runtime = get_state("runtime") or {}
        identity = get_state("identity") or {}

        score = 100
        if not identity:
            score -= 60
        if not runtime or runtime.get("status") != "running":
            score -= 40

        return {
            "pillar": "continuity",
            "score": max(0, min(100, int(score))),
            "status": "ok" if score >= 70 else "degraded",
            "signals": {
                "state_persisted": bool(identity) and bool(runtime),
                "boot_count": runtime.get("boot_count", 0),
                "last_boot_at": runtime.get("last_boot_at"),
                "db_enabled": True,
                "psycopg_installed": True,
                "dsn_set": True,
            },
        }
    except Exception as e:
        return _degraded(f"db error: {e.__class__.__name__}: {e}")
