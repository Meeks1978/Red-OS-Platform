from __future__ import annotations

import os
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


DB_DSN = os.environ.get("RED_DB_DSN", "")
PORT = int(os.environ.get("RED_PORT", "7071"))
SERVICE = os.environ.get("RED_SERVICE_NAME", "red")


app = FastAPI(title="Red", version="1.0.0-continuity")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)

def connect():
    if not DB_DSN:
        raise RuntimeError("RED_DB_DSN not set")
    return psycopg.connect(DB_DSN, row_factory=dict_row)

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

def reconcile_on_startup():
    migrate()

    identity = get_state("identity")
    if not identity:
        identity = {
            "service": SERVICE,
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
        payload={
            "service": SERVICE,
            "boot_count": runtime["boot_count"],
            "runtime_status": runtime["status"],
        },
        idempotency_key=f"boot:{identity['instance']}:{runtime['boot_count']}",
    )

@app.on_event("startup")
def on_startup():
    reconcile_on_startup()


class EventIn(BaseModel):
    kind: str = Field(..., examples=["decision", "action", "health"])
    actor: str = Field(..., examples=["router", "agent", "user"])
    payload: Dict[str, Any]
    idempotency_key: Optional[str] = None


@app.get("/health")
def health():
    runtime = get_state("runtime") or {}
    identity = get_state("identity") or {}
    return {
        "ok": True,
        "service": SERVICE,
        "time_utc": utc_now().isoformat(),
        "identity": identity,
        "runtime": runtime,
    }

@app.get("/state/{key}")
def api_get_state(key: str):
    value = get_state(key)
    if value is None:
        raise HTTPException(status_code=404, detail="state key not found")
    return {"key": key, "value": value}

@app.put("/state/{key}")
def api_set_state(key: str, body: Dict[str, Any]):
    set_state(key, body)
    append_event(kind="state_set", actor="api", payload={"key": key})
    return {"ok": True}

@app.post("/events")
def api_event(e: EventIn):
    append_event(e.kind, e.actor, e.payload, e.idempotency_key)
    return {"ok": True}

@app.get("/continuity/summary")
def continuity_summary():
    runtime = get_state("runtime") or {}
    identity = get_state("identity") or {}

    score = 100
    if not identity:
        score -= 60
    if not runtime or runtime.get("status") != "running":
        score -= 40

    return {
        "pillar": "continuity",
        "score": max(0, min(100, score)),
        "signals": {
            "state_persisted": bool(identity) and bool(runtime),
            "boot_count": runtime.get("boot_count", 0),
            "last_boot_at": runtime.get("last_boot_at"),
        },
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, reload=False)
