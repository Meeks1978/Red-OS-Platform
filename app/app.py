from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import os
import re
import statistics
import time
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

# -----------------------------
# App
# -----------------------------
app = FastAPI(title="Red", version="1.2.0+decisions")

# -----------------------------
# Env / helpers
# -----------------------------
def env_str(name: str, default: str) -> str:
    v = os.getenv(name)
    return default if v is None or v == "" else str(v)

def env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")

def env_int(name: str, default: int) -> int:
    v = os.getenv(name)
    try:
        return int(str(v).strip()) if v not in (None, "") else default
    except Exception:
        return default

def env_float(name: str, default: float) -> float:
    v = os.getenv(name)
    try:
        return float(str(v).strip()) if v not in (None, "") else default
    except Exception:
        return default

def _now() -> float:
    return time.time()

# -----------------------------
# Core config
# -----------------------------
MEEKS_BRAIN_URL = env_str("MEEKS_BRAIN_URL", "http://meeks-brain:8088").rstrip("/")
HTTP_TIMEOUT_SEC = env_float("RED_UPSTREAM_TIMEOUT_SEC", 300.0)

# Feature flags (defaults)
RED_FEATURE_SCENES = env_bool("RED_FEATURE_SCENES", True)
RED_FEATURE_APPROVALS = env_bool("RED_FEATURE_APPROVALS", False)
RED_FEATURE_AUDIT = env_bool("RED_FEATURE_AUDIT", True)
RED_FEATURE_STRESS = env_bool("RED_FEATURE_STRESS", False)
RED_FEATURE_UPGRADES = env_bool("RED_FEATURE_UPGRADES", False)

# Approvals
RED_APPROVAL_TOKEN = env_str("RED_APPROVAL_TOKEN", "")
RED_APPROVAL_TTL_SEC = env_int("RED_APPROVAL_TTL_SEC", 120)

# Audit logging
RED_AUDIT_LOG_ENABLED = env_bool("RED_AUDIT_LOG_ENABLED", True)
RED_AUDIT_LOG_PATH = env_str("RED_AUDIT_LOG_PATH", "/opt/openwebui/shared/red_audit.jsonl")

# Wayfarer / real-world ingestion storage
RED_WORLD_DIR = env_str("RED_WORLD_DIR", "/opt/openwebui/shared/red_world")
Path(RED_WORLD_DIR).mkdir(parents=True, exist_ok=True)

# Proxy policy
RED_DISABLE_COT = env_bool("RED_DISABLE_COT", False)
RED_COT_SYSTEM_RULE = (
    "Do not reveal chain-of-thought or hidden reasoning. "
    "Provide only the final answer. Be direct and concise."
)

# Intent detection
INTENT_TOOL_REGEX = env_str(
    "RED_INTENT_TOOL_REGEX",
    r"\b(open app|click|type|press|run command|powershell|macro|execute|tool)\b",
)
_TOOL_RE = re.compile(INTENT_TOOL_REGEX, re.I)

# -----------------------------
# Decision Memory Layer config
# -----------------------------
DECISION_DB_URL = env_str("DECISION_DB_URL", "")  # postgresql://...
DECISION_QDRANT_URL = env_str("DECISION_QDRANT_URL", "http://qdrant:6333").rstrip("/")
DECISION_QDRANT_COLLECTION = env_str("DECISION_QDRANT_COLLECTION", "decision_memory")
DECISION_QDRANT_ENABLED = env_bool("DECISION_QDRANT_ENABLED", True)

# Embeddings via Ollama (recommended)
DECISION_EMBED_OLLAMA_URL = env_str("DECISION_EMBED_OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/")
DECISION_EMBED_MODEL = env_str("DECISION_EMBED_MODEL", "nomic-embed-text:latest")
DECISION_VECTOR_SIZE = env_int("DECISION_VECTOR_SIZE", 768)  # adjust if your embedder differs

# Optional: auto-inject constraints into chat
RED_DECISION_INJECT_ENABLED = env_bool("RED_DECISION_INJECT_ENABLED", False)
RED_DECISION_INJECT_LIMIT = env_int("RED_DECISION_INJECT_LIMIT", 5)
RED_DECISION_INJECT_STATUS = env_str("RED_DECISION_INJECT_STATUS", "active")

# -----------------------------
# Red Policy Contract (v1)
# -----------------------------
RED_POLICY_CONTRACT_VERSION = env_str("RED_POLICY_CONTRACT_VERSION", "1")
RED_POLICY_TEXT_PATH = env_str("RED_POLICY_TEXT_PATH", "")

def _load_policy_text() -> str:
    if RED_POLICY_TEXT_PATH:
        try:
            p = Path(RED_POLICY_TEXT_PATH)
            if p.exists():
                return p.read_text(encoding="utf-8")
        except Exception:
            pass

    return (
        "Red System Personality Contract v1\n"
        "- Calm, low frequency, high signal.\n"
        "- Protective, not controlling.\n"
        "- Observe before act.\n"
        "- Reversible actions only; approvals required when enabled.\n"
        "Intervention ladder: Log → Insight → Recommendation → Approval → Action\n"
    )

# -----------------------------
# Trace / Correlation
# -----------------------------
trace_id_var = contextvars.ContextVar("trace_id", default=None)

def new_trace_id() -> str:
    return uuid.uuid4().hex

def get_trace_id() -> str:
    tid = trace_id_var.get()
    return tid if tid else "no-trace"

@app.middleware("http")
async def trace_mw(request: Request, call_next):
    tid = request.headers.get("x-trace-id") or request.headers.get("x-request-id") or new_trace_id()
    token = trace_id_var.set(tid)
    try:
        resp = await call_next(request)
        resp.headers["x-trace-id"] = tid
        return resp
    finally:
        trace_id_var.reset(token)

# -----------------------------
# Scene state
# -----------------------------
SCENES = ("DISARMED", "ARMED_IDLE", "ARMED_ACTIVE", "FROZEN", "ENDED")

@dataclass
class SceneState:
    scene: str = "DISARMED"
    armed_until: float = 0.0
    last_change_ts: float = 0.0
    reason: str = ""

STATE = SceneState()

def _set_scene(scene: str, reason: str = "") -> None:
    if scene not in SCENES:
        raise ValueError("invalid scene")
    STATE.scene = scene
    STATE.last_change_ts = _now()
    STATE.reason = reason

def _is_armed() -> bool:
    if STATE.scene in ("FROZEN", "ENDED"):
        return False
    if STATE.scene in ("ARMED_IDLE", "ARMED_ACTIVE"):
        return _now() < float(STATE.armed_until)
    return False

# -----------------------------
# Audit log + receipts
# -----------------------------
def _audit_append(event: Dict[str, Any]) -> None:
    if not (RED_FEATURE_AUDIT and RED_AUDIT_LOG_ENABLED):
        return
    try:
        p = Path(RED_AUDIT_LOG_PATH)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")
    except Exception:
        pass

def _hash_obj(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def _receipt(action: str, payload: Any, decision: str, approved: bool, meta: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ts": _now(),
        "trace_id": get_trace_id(),
        "action_id": uuid.uuid4().hex,
        "action": action,
        "decision": decision,
        "approved": approved,
        "inputs_hash": _hash_obj(payload),
        "meta": meta,
    }

# -----------------------------
# Approval handling
# -----------------------------
APPROVAL_CACHE: Dict[str, float] = {}  # token -> expiry

def _approve_token(token: str) -> None:
    APPROVAL_CACHE[token] = _now() + float(RED_APPROVAL_TTL_SEC)

def _is_token_approved(token: str) -> bool:
    exp = APPROVAL_CACHE.get(token) or 0.0
    return _now() < float(exp)

def _require_approval() -> bool:
    if not RED_FEATURE_APPROVALS:
        return False
    return bool(RED_APPROVAL_TOKEN)

def _check_approval(request: Request) -> bool:
    if not _require_approval():
        return True

    auth = request.headers.get("authorization", "")
    x_token = request.headers.get("x-approval-token", "")
    token = ""
    if auth.lower().startswith("bearer "):
        token = auth.split(" ", 1)[1].strip()
    if not token and x_token:
        token = x_token.strip()

    if token != RED_APPROVAL_TOKEN:
        return False
    return _is_token_approved(token)

# -----------------------------
# Intent detection
# -----------------------------
def detect_intent(messages: List[Dict[str, Any]]) -> str:
    txt = " ".join([str(m.get("content", "")) for m in messages if isinstance(m, dict)]).lower()
    if _TOOL_RE.search(txt):
        return "tool_request"
    return "chat_only"

# -----------------------------
# Telemetry (v1)
# -----------------------------
TELEM_WINDOW = env_int("RED_TELEM_WINDOW", 200)
TELEM_POLL_SEC = env_int("RED_TELEM_POLL_SEC", 10)
TELEM_ENABLED = env_bool("RED_TELEM_ENABLED", True)

MEEKS_HEALTH_URL = env_str("RED_MEEKS_BRAIN_HEALTH_URL", f"{MEEKS_BRAIN_URL}/health")
QDRANT_HEALTH_URL = env_str("RED_QDRANT_HEALTH_URL", "")
PIPELINES_HEALTH_URL = env_str("RED_PIPELINES_HEALTH_URL", "")

OLLAMA_TARGETS = {
    "ai-control": env_str("RED_OLLAMA_CONTROL_TAGS", "http://host.docker.internal:11434/api/tags"),
    "ai-simrig":  env_str("RED_OLLAMA_SIMRIG_TAGS",  "http://ai-simrig:11434/api/tags"),
    "ai-laptop":  env_str("RED_OLLAMA_LAPTOP_TAGS",  "http://ai-laptop:11434/api/tags"),
    "ai-nuc":     env_str("RED_OLLAMA_NUC_TAGS",     "http://ai-nuc:11434/api/tags"),
}

TELEMETRY: Dict[str, Any] = {
    "services": {},
    "ollama": {},
    "metrics": {},
    "insights": deque(maxlen=200),
    "last_poll_ts": 0.0,
}

async def _ping(url: str, timeout_s: float = 3.0) -> Dict[str, Any]:
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            r = await client.get(url)
        dt = (time.perf_counter() - t0) * 1000.0
        return {"ok": r.status_code < 500, "lat_ms": round(dt, 2), "status_code": r.status_code, "url": url}
    except Exception as e:
        dt = (time.perf_counter() - t0) * 1000.0
        return {"ok": False, "lat_ms": round(dt, 2), "error": str(e), "url": url}

def _push_telem_insight(kind: str, msg: str, **meta):
    TELEMETRY["insights"].appendleft({"ts": time.time(), "kind": kind, "message": msg, "meta": meta})

async def _telemetry_poller():
    while True:
        if not TELEM_ENABLED:
            await asyncio.sleep(max(3, TELEM_POLL_SEC))
            continue

        TELEMETRY["last_poll_ts"] = time.time()

        TELEMETRY["services"]["meeks-brain"] = await _ping(MEEKS_HEALTH_URL, 3.0)
        if QDRANT_HEALTH_URL:
            TELEMETRY["services"]["qdrant"] = await _ping(QDRANT_HEALTH_URL, 3.0)
        if PIPELINES_HEALTH_URL:
            TELEMETRY["services"]["pipelines"] = await _ping(PIPELINES_HEALTH_URL, 3.0)

        for name, url in OLLAMA_TARGETS.items():
            TELEMETRY["ollama"][name] = await _ping(url, 3.0)

        mb = TELEMETRY["services"].get("meeks-brain", {})
        if mb and not mb.get("ok", True):
            _push_telem_insight("health", "meeks-brain unhealthy", detail=mb)

        await asyncio.sleep(max(3, TELEM_POLL_SEC))

# -----------------------------
# Decision Memory: models
# -----------------------------
DECISION_STATUSES = {"draft", "active", "deprecated", "superseded"}

class DecisionCreate(BaseModel):
    decision_id: Optional[str] = None
    title: str
    status: str = Field(default="active")
    type: str = Field(default="architecture")
    scope: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    made_by: str = Field(default="user")
    context: str = Field(default="")
    decision: str = Field(default="")
    rationale: List[str] = Field(default_factory=list)
    constraints: List[str] = Field(default_factory=list)
    tradeoffs: List[str] = Field(default_factory=list)
    options_considered: List[Dict[str, Any]] = Field(default_factory=list)
    related: Dict[str, Any] = Field(default_factory=dict)
    review_by: Optional[str] = None  # ISO string

class DecisionPatch(BaseModel):
    title: Optional[str] = None
    status: Optional[str] = None
    type: Optional[str] = None
    scope: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    made_by: Optional[str] = None
    context: Optional[str] = None
    decision: Optional[str] = None
    rationale: Optional[List[str]] = None
    constraints: Optional[List[str]] = None
    tradeoffs: Optional[List[str]] = None
    options_considered: Optional[List[Dict[str, Any]]] = None
    related: Optional[Dict[str, Any]] = None
    review_by: Optional[str] = None  # ISO string

class EvidenceCreate(BaseModel):
    kind: str = Field(default="doc")  # doc|log|benchmark|screenshot|pr|issue
    ref: str
    note: str = Field(default="")

class DecisionSearch(BaseModel):
    query: str = Field(default="")
    status: Optional[str] = Field(default="active")
    scope_any: List[str] = Field(default_factory=list)
    tags_any: List[str] = Field(default_factory=list)
    type: Optional[str] = None
    limit: int = Field(default=10, ge=1, le=50)

# -----------------------------
# Decision Memory: DB + Qdrant helpers
# -----------------------------
async def _db_connect():
    if not DECISION_DB_URL:
        raise HTTPException(status_code=500, detail="DECISION_DB_URL not set")
    return await psycopg.AsyncConnection.connect(DECISION_DB_URL, row_factory=dict_row)

async def _db_init_schema() -> None:
    if not DECISION_DB_URL:
        return
    ddl = """
    CREATE TABLE IF NOT EXISTS decisions (
      decision_id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      status TEXT NOT NULL,
      type TEXT NOT NULL,
      scope JSONB NOT NULL DEFAULT '[]'::jsonb,
      tags JSONB NOT NULL DEFAULT '[]'::jsonb,
      made_by TEXT NOT NULL DEFAULT 'unknown',
      context TEXT NOT NULL DEFAULT '',
      decision TEXT NOT NULL DEFAULT '',
      rationale JSONB NOT NULL DEFAULT '[]'::jsonb,
      constraints JSONB NOT NULL DEFAULT '[]'::jsonb,
      tradeoffs JSONB NOT NULL DEFAULT '[]'::jsonb,
      options_considered JSONB NOT NULL DEFAULT '[]'::jsonb,
      related JSONB NOT NULL DEFAULT '{}'::jsonb,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      review_by TIMESTAMPTZ NULL
    );

    CREATE TABLE IF NOT EXISTS decision_relations (
      from_id TEXT NOT NULL,
      rel_type TEXT NOT NULL,
      to_id TEXT NOT NULL,
      PRIMARY KEY (from_id, rel_type, to_id)
    );

    CREATE TABLE IF NOT EXISTS decision_evidence (
      evidence_id TEXT PRIMARY KEY,
      decision_id TEXT NOT NULL,
      kind TEXT NOT NULL,
      ref TEXT NOT NULL,
      note TEXT NOT NULL DEFAULT '',
      created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE TABLE IF NOT EXISTS decision_usage_log (
      usage_id TEXT PRIMARY KEY,
      ts TIMESTAMPTZ NOT NULL DEFAULT now(),
      decision_id TEXT NOT NULL,
      caller TEXT NOT NULL,
      request_hash TEXT NOT NULL,
      outcome TEXT NOT NULL DEFAULT ''
    );
    """
    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(ddl)
        await conn.commit()

def _decision_id_default() -> str:
    # stable-ish, readable id
    return f"DEC-{time.strftime('%Y-%m-%d')}-{uuid.uuid4().hex[:6]}"

def _render_decision_card(d: Dict[str, Any]) -> str:
    scope = ", ".join(d.get("scope") or [])
    tags = ", ".join(d.get("tags") or [])
    rationale = d.get("rationale") or []
    constraints = d.get("constraints") or []
    tradeoffs = d.get("tradeoffs") or []
    related = d.get("related") or {}

    def _bullets(xs: List[str]) -> str:
        if not xs:
            return "- (none)"
        return "\n".join([f"- {x}" for x in xs])

    return (
        f"[DECISION] {d.get('decision_id')}\n"
        f"Title: {d.get('title')}\n"
        f"Status: {d.get('status')}\n"
        f"Type: {d.get('type')}\n"
        f"Scope: {scope or '(none)'}\n"
        f"Tags: {tags or '(none)'}\n"
        f"Made_by: {d.get('made_by')}\n"
        f"Context: {d.get('context','')}\n"
        f"Decision: {d.get('decision','')}\n"
        f"Rationale:\n{_bullets(rationale)}\n"
        f"Constraints:\n{_bullets(constraints)}\n"
        f"Tradeoffs:\n{_bullets(tradeoffs)}\n"
        f"Related: {json.dumps(related, ensure_ascii=False)}\n"
    )

async def _ollama_embed(text: str) -> List[float]:
    # Try /api/embeddings (classic) then /api/embed (newer)
    async with httpx.AsyncClient(timeout=30.0) as client:
        # classic
        try:
            r = await client.post(
                f"{DECISION_EMBED_OLLAMA_URL}/api/embeddings",
                json={"model": DECISION_EMBED_MODEL, "prompt": text},
            )
            if r.status_code < 400:
                j = r.json()
                emb = j.get("embedding")
                if isinstance(emb, list) and emb:
                    return [float(x) for x in emb]
        except Exception:
            pass

        # newer
        try:
            r = await client.post(
                f"{DECISION_EMBED_OLLAMA_URL}/api/embed",
                json={"model": DECISION_EMBED_MODEL, "input": text},
            )
            if r.status_code < 400:
                j = r.json()
                # common shapes: {"embeddings":[[...]]} or {"embedding":[...]}
                if isinstance(j.get("embedding"), list):
                    return [float(x) for x in j["embedding"]]
                embs = j.get("embeddings")
                if isinstance(embs, list) and embs and isinstance(embs[0], list):
                    return [float(x) for x in embs[0]]
        except Exception:
            pass

    raise HTTPException(status_code=500, detail="Embedding failed (check DECISION_EMBED_OLLAMA_URL/MODEL)")

async def _qdrant_ensure_collection() -> None:
    if not DECISION_QDRANT_ENABLED:
        return
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(f"{DECISION_QDRANT_URL}/collections/{DECISION_QDRANT_COLLECTION}")
        if r.status_code == 200:
            return
        if r.status_code not in (404,):
            # If Qdrant is up but returning something weird, don't crash Red
            _push_telem_insight("decision", "Qdrant collection check failed", status=r.status_code, body=r.text[:400])
            return

        payload = {
            "vectors": {
                "size": DECISION_VECTOR_SIZE,
                "distance": "Cosine",
            }
        }
        cr = await client.put(
            f"{DECISION_QDRANT_URL}/collections/{DECISION_QDRANT_COLLECTION}",
            json=payload,
        )
        if cr.status_code >= 400:
            _push_telem_insight("decision", "Qdrant collection create failed", status=cr.status_code, body=cr.text[:400])

def _qdrant_point_id(decision_id: str) -> str:
    # Qdrant point id supports UUID; make deterministic from decision_id.
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, decision_id))

async def _qdrant_upsert(decision: Dict[str, Any]) -> bool:
    if not DECISION_QDRANT_ENABLED:
        return False
    try:
        card = _render_decision_card(decision)
        vec = await _ollama_embed(card)

        if len(vec) != DECISION_VECTOR_SIZE:
            _push_telem_insight(
                "decision",
                "Embedding dim mismatch",
                expected=DECISION_VECTOR_SIZE,
                got=len(vec),
            )
            return False

        point = {
            "id": _qdrant_point_id(decision["decision_id"]),
            "vector": vec,
            "payload": {
                "decision_id": decision["decision_id"],
                "status": decision.get("status"),
                "type": decision.get("type"),
                "scope": decision.get("scope") or [],
                "tags": decision.get("tags") or [],
                "date": (
    decision.get("created_at").isoformat()
    if hasattr(decision.get("created_at"), "isoformat")
    else str(decision.get("created_at") or "")
),
            },
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.put(
                f"{DECISION_QDRANT_URL}/collections/{DECISION_QDRANT_COLLECTION}/points?wait=true",
                json={"points": [point]},
            )

        if r.status_code >= 400:
            _push_telem_insight(
                "decision",
                "Qdrant upsert failed",
                status=r.status_code,
                body=r.text[:400],
            )
            return False

        return True

    except Exception as e:
        _push_telem_insight("decision", "Qdrant upsert exception", error=str(e))
        return False

def _qdrant_filter(status: Optional[str], scope_any: List[str], tags_any: List[str], typ: Optional[str]) -> Dict[str, Any]:
    must = []
    if status:
        must.append({"key": "status", "match": {"value": status}})
    if typ:
        must.append({"key": "type", "match": {"value": typ}})
    if scope_any:
        must.append({"key": "scope", "match": {"any": scope_any}})
    if tags_any:
        must.append({"key": "tags", "match": {"any": tags_any}})
    if not must:
        return {}
    return {"must": must}

async def _qdrant_search(query: str, status: Optional[str], scope_any: List[str], tags_any: List[str], typ: Optional[str], limit: int) -> List[Tuple[str, float]]:
    # Returns list of (decision_id, score)
    if not DECISION_QDRANT_ENABLED:
        return []
    try:
        qvec = await _ollama_embed(query)
        if len(qvec) != DECISION_VECTOR_SIZE:
            return []
        flt = _qdrant_filter(status, scope_any, tags_any, typ)
        payload: Dict[str, Any] = {
            "vector": qvec,
            "limit": int(limit),
            "with_payload": True,
        }
        if flt:
            payload["filter"] = flt

        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.post(
                f"{DECISION_QDRANT_URL}/collections/{DECISION_QDRANT_COLLECTION}/points/search",
                json=payload,
            )
        if r.status_code >= 400:
            return []
        hits = r.json().get("result") or []
        out: List[Tuple[str, float]] = []
        for h in hits:
            payload = h.get("payload") or {}
            did = payload.get("decision_id")
            score = float(h.get("score") or 0.0)
            if did:
                out.append((str(did), score))
        return out
    except Exception:
        return []

async def _db_get_decision(decision_id: str) -> Optional[Dict[str, Any]]:
    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT * FROM decisions WHERE decision_id=%s", (decision_id,))
            row = await cur.fetchone()
            return row

async def _db_list_decisions_by_ids(ids_in_order: List[str]) -> List[Dict[str, Any]]:
    if not ids_in_order:
        return []
    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT * FROM decisions WHERE decision_id = ANY(%s)",
                (ids_in_order,),
            )
            rows = await cur.fetchall() or []
    by_id = {r["decision_id"]: r for r in rows}
    return [by_id[i] for i in ids_in_order if i in by_id]

async def _db_fallback_search(query: str, status: Optional[str], scope_any: List[str], tags_any: List[str], typ: Optional[str], limit: int) -> List[Dict[str, Any]]:
    # Simple lexical search for when Qdrant isn't usable
    q = (query or "").strip()
    wh = []
    args: List[Any] = []
    if status:
        wh.append("status = %s")
        args.append(status)
    if typ:
        wh.append("type = %s")
        args.append(typ)
    if scope_any:
        wh.append("scope ?| %s")
        args.append(scope_any)
    if tags_any:
        wh.append("tags ?| %s")
        args.append(tags_any)
    if q:
        wh.append("(title ILIKE %s OR context ILIKE %s OR decision ILIKE %s)")
        like = f"%{q}%"
        args.extend([like, like, like])

    where_sql = ("WHERE " + " AND ".join(wh)) if wh else ""
    sql = f"SELECT * FROM decisions {where_sql} ORDER BY updated_at DESC LIMIT %s"
    args.append(int(limit))

    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, tuple(args))
            rows = await cur.fetchall() or []
            return rows

async def _usage_log(decision_id: str, caller: str, request_obj: Any, outcome: str = "") -> None:
    try:
        async with await _db_connect() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT INTO decision_usage_log (usage_id, decision_id, caller, request_hash, outcome) VALUES (%s,%s,%s,%s,%s)",
                    (
                        uuid.uuid4().hex,
                        decision_id,
                        caller,
                        _hash_obj(request_obj),
                        outcome,
                    ),
                )
            await conn.commit()
    except Exception:
        pass

# -----------------------------
# Startup tasks
# -----------------------------
@app.on_event("startup")
async def _startup():
    if TELEM_ENABLED:
        asyncio.create_task(_telemetry_poller())
    # Decision memory init
    try:
        await _db_init_schema()
    except Exception as e:
        _push_telem_insight("decision", "Decision DB init failed", error=str(e))
    try:
        await _qdrant_ensure_collection()
    except Exception as e:
        _push_telem_insight("decision", "Decision Qdrant init failed", error=str(e))
    # Auto-backfill if Qdrant is empty
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(
                f"{DECISION_QDRANT_URL}/collections/{DECISION_QDRANT_COLLECTION}/points/count",
                json={"exact": True},
            )
        if r.status_code == 200 and (r.json().get("result", {}).get("count", 0) == 0):
            await decisions_backfill()
    except Exception:
        pass

# -----------------------------
# Public endpoints
# -----------------------------
@app.get("/health", response_class=PlainTextResponse)
def health() -> str:
    return "ok"

@app.get("/red/state")
def red_state():
    return {
        "ok": True,
        "scene": STATE.scene,
        "armed": _is_armed(),
        "armed_until": STATE.armed_until,
        "last_change_ts": STATE.last_change_ts,
        "reason": STATE.reason,
        "features": {
            "scenes": RED_FEATURE_SCENES,
            "approvals": RED_FEATURE_APPROVALS,
            "audit": RED_FEATURE_AUDIT,
            "stress": RED_FEATURE_STRESS,
            "upgrades": RED_FEATURE_UPGRADES,
            "telemetry": TELEM_ENABLED,
            "decision_inject": RED_DECISION_INJECT_ENABLED,
            "decision_qdrant": DECISION_QDRANT_ENABLED,
        },
        "trace_id": get_trace_id(),
    }

@app.get("/red/policy")
def red_policy():
    return {
        "ok": True,
        "contract_version": RED_POLICY_CONTRACT_VERSION,
        "policy_text": _load_policy_text(),
    }

@app.get("/red/telemetry/summary")
def telemetry_summary():
    return {
        "ok": True,
        "ts": time.time(),
        "last_poll_ts": TELEMETRY["last_poll_ts"],
        "services": TELEMETRY["services"],
        "ollama": TELEMETRY["ollama"],
        "insights": list(TELEMETRY["insights"])[:10],
    }

@app.get("/red/telemetry/raw")
def telemetry_raw():
    return {
        "ok": True,
        "telemetry": {
            "services": TELEMETRY["services"],
            "ollama": TELEMETRY["ollama"],
            "insights": list(TELEMETRY["insights"]),
            "last_poll_ts": TELEMETRY["last_poll_ts"],
        }
    }

@app.post("/red/telemetry/probe")
async def telemetry_probe():
    out: Dict[str, Any] = {}
    out["meeks-brain"] = await _ping(MEEKS_HEALTH_URL, 3.0)
    for name, url in OLLAMA_TARGETS.items():
        out[f"ollama:{name}"] = await _ping(url, 3.0)
    return {"ok": True, "ts": time.time(), "results": out}

@app.get("/red/telemetry/insights")
def telemetry_insights(limit: int = 25):
    items = list(TELEMETRY["insights"])[: max(1, min(limit, 200))]
    return {"ok": True, "count": len(items), "items": items}

# -----------------------------
# Decision Memory endpoints (v1)
# -----------------------------
@app.post("/v1/decisions")
async def decisions_create(req: DecisionCreate):
    if req.status not in DECISION_STATUSES:
        raise HTTPException(status_code=400, detail=f"invalid status: {req.status}")

    did = req.decision_id or _decision_id_default()
    review_by = None
    if req.review_by:
        # let postgres parse
        review_by = req.review_by

    record = {
        "decision_id": did,
        "title": req.title,
        "status": req.status,
        "type": req.type,
        "scope": req.scope,
        "tags": req.tags,
        "made_by": req.made_by,
        "context": req.context,
        "decision": req.decision,
        "rationale": req.rationale,
        "constraints": req.constraints,
        "tradeoffs": req.tradeoffs,
        "options_considered": req.options_considered,
        "related": req.related,
    }

    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO decisions
                (decision_id, title, status, type, scope, tags, made_by, context, decision,
                 rationale, constraints, tradeoffs, options_considered, related, review_by)
                VALUES
                (%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s::jsonb,%s)
                """,
                (
                    did,
                    req.title,
                    req.status,
                    req.type,
                    json.dumps(req.scope),
                    json.dumps(req.tags),
                    req.made_by,
                    req.context,
                    req.decision,
                    json.dumps(req.rationale),
                    json.dumps(req.constraints),
                    json.dumps(req.tradeoffs),
                    json.dumps(req.options_considered),
                    json.dumps(req.related),
                    review_by,
                ),
            )
        await conn.commit()

    row = await _db_get_decision(did)
    if row:
        await _qdrant_upsert(row)
        await _usage_log(did, "api:create", req.model_dump() if hasattr(req, "model_dump") else req.dict(), "ok")

    _audit_append(_receipt("decision_create", {"decision_id": did}, "allow", True, {"status": req.status}))
    return {"ok": True, "decision": row}

@app.get("/v1/decisions/{decision_id}")
async def decisions_get(decision_id: str):
    row = await _db_get_decision(decision_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    await _usage_log(decision_id, "api:get", {"decision_id": decision_id}, "ok")
    return {"ok": True, "decision": row}

@app.patch("/v1/decisions/{decision_id}")
async def decisions_patch(decision_id: str, patch: DecisionPatch):
    row = await _db_get_decision(decision_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")

    p = patch.model_dump(exclude_unset=True) if hasattr(patch, "model_dump") else patch.dict(exclude_unset=True)
    if "status" in p and p["status"] and p["status"] not in DECISION_STATUSES:
        raise HTTPException(status_code=400, detail=f"invalid status: {p['status']}")

    sets = []
    args: List[Any] = []
    for k, v in p.items():
        if k in ("scope", "tags", "rationale", "constraints", "tradeoffs", "options_considered", "related") and v is not None:
            sets.append(f"{k} = %s::jsonb")
            args.append(json.dumps(v))
        elif k == "review_by":
            sets.append("review_by = %s")
            args.append(v)
        else:
            sets.append(f"{k} = %s")
            args.append(v)

    if not sets:
        return {"ok": True, "decision": row, "note": "no changes"}

    sets.append("updated_at = now()")
    args.append(decision_id)

    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"UPDATE decisions SET {', '.join(sets)} WHERE decision_id = %s",
                tuple(args),
            )
        await conn.commit()

    updated = await _db_get_decision(decision_id)
    if updated:
        await _qdrant_upsert(updated)
        await _usage_log(decision_id, "api:patch", p, "ok")

    _audit_append(_receipt("decision_patch", {"decision_id": decision_id}, "allow", True, {"fields": list(p.keys())}))
    return {"ok": True, "decision": updated}

@app.post("/v1/decisions/{decision_id}/evidence")
async def decisions_add_evidence(decision_id: str, ev: EvidenceCreate):
    row = await _db_get_decision(decision_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")

    evidence_id = uuid.uuid4().hex
    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO decision_evidence (evidence_id, decision_id, kind, ref, note) VALUES (%s,%s,%s,%s,%s)",
                (evidence_id, decision_id, ev.kind, ev.ref, ev.note),
            )
        await conn.commit()

    await _usage_log(decision_id, "api:evidence", {"kind": ev.kind, "ref": ev.ref}, "ok")
    _audit_append(_receipt("decision_evidence", {"decision_id": decision_id, "evidence_id": evidence_id}, "allow", True, {"kind": ev.kind}))
    return {"ok": True, "evidence_id": evidence_id}

@app.get("/v1/decisions/{decision_id}/render", response_class=PlainTextResponse)
async def decisions_render(decision_id: str):
    row = await _db_get_decision(decision_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return _render_decision_card(row)

@app.post("/v1/decisions/search")
async def decisions_search(req: DecisionSearch):
    status = req.status
    if status and status not in DECISION_STATUSES:
        raise HTTPException(status_code=400, detail=f"invalid status: {status}")

    q = (req.query or "").strip()
    limit = int(req.limit)

    # 1) Try semantic search first (Qdrant)
    ordered_ids: List[str] = []
    scores: Dict[str, float] = {}
    if q and DECISION_QDRANT_ENABLED:
        hits = await _qdrant_search(q, status, req.scope_any, req.tags_any, req.type, limit)
        ordered_ids = [did for did, _s in hits]
        scores = {did: float(_s) for did, _s in hits}

    # 2) HARD fallback to DB if semantic returned nothing (or q empty / qdrant disabled)
    if not ordered_ids:
        results = await _db_fallback_search(q, status, req.scope_any, req.tags_any, req.type, limit)
        # usage log
        for r in results[: min(10, len(results))]:
            await _usage_log(r["decision_id"], "api:search", {"query": q}, "ok")
        return {"ok": True, "count": len(results), "items": results}

    # 3) Otherwise return semantic-ranked results
    results = await _db_list_decisions_by_ids(ordered_ids)
    for r in results:
        r["_score"] = scores.get(r["decision_id"], 0.0)

    # usage log
    for r in results[: min(10, len(results))]:
        await _usage_log(r["decision_id"], "api:search", {"query": q}, "ok")

    return {"ok": True, "count": len(results), "items": results}

@app.post("/v1/decisions/backfill")
async def decisions_backfill(limit: int = 0, sleep_ms: int = 100):
    if not DECISION_DB_URL:
        raise HTTPException(status_code=500, detail="DECISION_DB_URL not set")
    if not DECISION_QDRANT_ENABLED:
        raise HTTPException(status_code=400, detail="DECISION_QDRANT_ENABLED=false")

    # 🔑 ENSURE COLLECTION EXISTS
    await _qdrant_ensure_collection()

    async with await _db_connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT * FROM decisions ORDER BY created_at ASC")
            rows = await cur.fetchall() or []

    if limit and limit > 0:
        rows = rows[:limit]

    ok = 0
    failed = []

    for d in rows:
        success = await _qdrant_upsert(d)
        if success:
            ok += 1
        else:
            failed.append(d["decision_id"])

        if sleep_ms > 0:
            await asyncio.sleep(sleep_ms / 1000)

    return {
        "ok": True,
        "embedded": ok,
        "failed": failed,
        "total_seen": len(rows),
    }

# -----------------------------
# Real-world ingestion (Wayfarer 2 / iPhone)
# -----------------------------
def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

def _latest_path() -> Path:
    return Path(RED_WORLD_DIR) / "latest.json"

@app.post("/red/ingest/transcript")
async def ingest_transcript(request: Request):
    body = await request.json()
    text = str(body.get("text", "")).strip()
    if not text:
        raise HTTPException(status_code=400, detail="missing text")

    event = {
        "event_id": uuid.uuid4().hex,
        "ts": time.time(),
        "source": body.get("source", "wayfarer2/iphone"),
        "type": "transcript",
        "text": text,
        "meta": body.get("meta", {}),
        "trace_id": get_trace_id(),
    }

    _write_json(_latest_path(), event)

    log_path = Path(RED_WORLD_DIR) / "events.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")

    _audit_append(_receipt("ingest_transcript", {"len": len(text)}, "allow", True, {"source": event["source"]}))
    _push_telem_insight("world", "New transcript ingested", event_id=event["event_id"], source=event["source"])

    return {"ok": True, "event": event}

@app.post("/red/ingest/photo_b64")
async def ingest_photo_b64(request: Request):
    body = await request.json()
    b64 = str(body.get("image_b64", "")).strip()
    if not b64:
        raise HTTPException(status_code=400, detail="missing image_b64")

    import base64
    event_id = uuid.uuid4().hex
    ts = time.time()
    img_path = Path(RED_WORLD_DIR) / f"{int(ts)}_{event_id}.jpg"

    try:
        img_path.write_bytes(base64.b64decode(b64))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"invalid base64: {e}")

    event = {
        "event_id": event_id,
        "ts": ts,
        "source": body.get("source", "wayfarer2/iphone"),
        "type": "photo",
        "file": str(img_path),
        "caption": body.get("caption", ""),
        "meta": body.get("meta", {}),
        "trace_id": get_trace_id(),
    }

    _write_json(_latest_path(), event)

    log_path = Path(RED_WORLD_DIR) / "events.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")

    _audit_append(_receipt("ingest_photo", {"file": str(img_path)}, "allow", True, {"source": event["source"]}))
    _push_telem_insight("world", "New photo ingested", event_id=event_id, file=str(img_path))

    return {"ok": True, "event": event}

@app.get("/red/context/latest")
def world_latest():
    p = _latest_path()
    if not p.exists():
        return {"ok": True, "latest": None}
    return {"ok": True, "latest": json.loads(p.read_text(encoding="utf-8"))}

# -----------------------------
# Scene controls
# -----------------------------
@app.post("/red/arm")
async def red_arm(request: Request):
    if not RED_FEATURE_SCENES:
        raise HTTPException(status_code=400, detail="scenes disabled")

    if not _require_approval():
        dur = env_int("RED_ARM_DURATION_SEC", 900)
        STATE.armed_until = _now() + float(dur)
        _set_scene("ARMED_IDLE", reason="armed (no approval required)")
        rec = _receipt("arm", {"duration_sec": dur}, "allow", True, {"mode": "no-approval"})
        _audit_append(rec)
        return {"ok": True, **rec}

    auth = request.headers.get("authorization", "")
    token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
    if token != RED_APPROVAL_TOKEN:
        raise HTTPException(status_code=401, detail="invalid token")
    if not _is_token_approved(token):
        raise HTTPException(status_code=403, detail="token not approved yet (call /red/approve first)")

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    dur = int(body.get("duration_sec") or env_int("RED_ARM_DURATION_SEC", 900))
    STATE.armed_until = _now() + float(dur)
    _set_scene("ARMED_IDLE", reason="armed")
    rec = _receipt("arm", {"duration_sec": dur}, "allow", True, {"mode": "approved"})
    _audit_append(rec)
    return {"ok": True, **rec}

@app.post("/red/disarm")
def red_disarm():
    if not RED_FEATURE_SCENES:
        raise HTTPException(status_code=400, detail="scenes disabled")
    STATE.armed_until = 0.0
    _set_scene("DISARMED", reason="disarmed")
    rec = _receipt("disarm", {}, "allow", True, {})
    _audit_append(rec)
    return {"ok": True, **rec}

@app.post("/red/freeze")
def red_freeze():
    if not RED_FEATURE_SCENES:
        raise HTTPException(status_code=400, detail="scenes disabled")
    _set_scene("FROZEN", reason="frozen")
    rec = _receipt("freeze", {}, "allow", True, {})
    _audit_append(rec)
    return {"ok": True, **rec}

@app.post("/red/approve")
def red_approve(request: Request):
    if not _require_approval():
        return {"ok": True, "note": "approvals disabled"}

    auth = request.headers.get("authorization", "")
    token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
    if token != RED_APPROVAL_TOKEN:
        raise HTTPException(status_code=401, detail="invalid token")

    _approve_token(token)
    rec = _receipt("approve", {}, "allow", True, {"ttl_sec": RED_APPROVAL_TTL_SEC})
    _audit_append(rec)
    return {"ok": True, **rec}

# -----------------------------
# Upgrades (service pack skeleton)
# -----------------------------
UPGRADES_PENDING: List[Dict[str, Any]] = []

@app.post("/red/upgrades/propose")
async def upgrades_propose(request: Request):
    if not RED_FEATURE_UPGRADES:
        raise HTTPException(status_code=400, detail="upgrades disabled")

    sp_id = f"red-{time.strftime('%Y.%m.%d')}-sp{len(UPGRADES_PENDING)+1:02d}"
    proposal = {
        "service_pack_id": sp_id,
        "created_ts": _now(),
        "status": "pending",
        "changes": [],
        "notes": "Skeleton proposal. Extend with real diffs/tests later.",
    }
    UPGRADES_PENDING.append(proposal)
    rec = _receipt("upgrade_propose", proposal, "allow", True, {"service_pack_id": sp_id})
    _audit_append(rec)
    return {"ok": True, "proposal": proposal, **rec}

@app.get("/red/upgrades/pending")
def upgrades_pending():
    return {"ok": True, "items": UPGRADES_PENDING}

# -----------------------------
# OpenAI-compatible proxy helpers
# -----------------------------
def _inject_no_cot_system(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not messages:
        return [{"role": "system", "content": RED_COT_SYSTEM_RULE}]
    first = messages[0] if isinstance(messages[0], dict) else {}
    if first.get("role") != "system":
        return [{"role": "system", "content": RED_COT_SYSTEM_RULE}] + messages
    existing = str(first.get("content", ""))
    first = dict(first)
    first["content"] = RED_COT_SYSTEM_RULE + "\n\n" + existing
    return [first] + messages[1:]

def _cap_max_tokens(body: Dict[str, Any], cap: int) -> None:
    try:
        if "max_tokens" in body:
            body["max_tokens"] = min(int(body.get("max_tokens") or cap), cap)
        else:
            body["max_tokens"] = cap
    except Exception:
        body["max_tokens"] = cap

def _inject_decision_constraints(messages: List[Dict[str, Any]], constraints: List[str], decision_ids: List[str]) -> List[Dict[str, Any]]:
    if not constraints:
        return messages
    block = (
        "[Decision Memory Constraints]\n"
        f"Decisions: {', '.join(decision_ids)}\n"
        + "\n".join([f"- {c}" for c in constraints])
        + "\n[/Decision Memory Constraints]\n"
    )
    if not messages:
        return [{"role": "system", "content": block}]
    first = messages[0] if isinstance(messages[0], dict) else {}
    if first.get("role") != "system":
        return [{"role": "system", "content": block}] + messages
    first = dict(first)
    first["content"] = str(first.get("content", "")) + "\n\n" + block
    return [first] + messages[1:]

async def _maybe_get_constraints_from_decisions(query_text: str, limit: int) -> Tuple[List[str], List[str]]:
    if not (DECISION_DB_URL and RED_DECISION_INJECT_ENABLED):
        return ([], [])
    # Search active decisions by semantic (or fallback) and extract constraints
    req = DecisionSearch(
        query=query_text,
        status=RED_DECISION_INJECT_STATUS,
        limit=max(1, min(limit, 20)),
    )
    # call internal search logic directly
    q = req.query.strip()
    ordered_ids: List[str] = []
    if q and DECISION_QDRANT_ENABLED:
        hits = await _qdrant_search(q, req.status, req.scope_any, req.tags_any, req.type, req.limit)
        ordered_ids = [did for did, _ in hits]
    items: List[Dict[str, Any]]
    if ordered_ids:
        items = await _db_list_decisions_by_ids(ordered_ids)
    else:
        items = await _db_fallback_search(q, req.status, req.scope_any, req.tags_any, req.type, req.limit)

    constraints: List[str] = []
    ids: List[str] = []
    for d in items:
        ids.append(d["decision_id"])
        for c in (d.get("constraints") or []):
            if isinstance(c, str) and c.strip():
                constraints.append(c.strip())
        # usage log
        await _usage_log(d["decision_id"], "inject:chat", {"query": query_text[:500]}, "ok")

    # Deduplicate while preserving order
    seen = set()
    uniq = []
    for c in constraints:
        if c not in seen:
            uniq.append(c)
            seen.add(c)

    return (uniq[:50], ids[:10])

# -----------------------------
# OpenAI-compatible proxy
# -----------------------------
@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    messages = body.get("messages") or []
    if not isinstance(messages, list) or not messages:
        return JSONResponse(status_code=400, content={"error": "bad_request", "detail": "messages must be a non-empty list"})

    intent = detect_intent(messages)

    # Scene / approval gating for tool-like intent
    if RED_FEATURE_SCENES and intent == "tool_request":
        if STATE.scene in ("FROZEN", "ENDED"):
            rec = _receipt("chat", {"intent": intent}, "deny", False, {"scene": STATE.scene})
            _audit_append(rec)
            return JSONResponse(status_code=403, content={"error": "frozen", "detail": f"scene={STATE.scene}", "trace_id": get_trace_id()})
        if not _is_armed():
            rec = _receipt("chat", {"intent": intent}, "deny", False, {"scene": STATE.scene})
            _audit_append(rec)
            return JSONResponse(status_code=403, content={"error": "disarmed", "detail": "arm required for tool-like requests", "trace_id": get_trace_id()})
        if not _check_approval(request):
            rec = _receipt("chat", {"intent": intent}, "deny", False, {"approval": "required"})
            _audit_append(rec)
            return JSONResponse(status_code=403, content={"error": "approval_required", "detail": "call /red/approve then /red/arm", "trace_id": get_trace_id()})

    clean_body: Dict[str, Any] = {"messages": messages}
    for k in ("model", "temperature", "top_p", "presence_penalty", "frequency_penalty", "stop", "seed", "stream", "max_tokens"):
        if k in body:
            clean_body[k] = body[k]

    _cap_max_tokens(clean_body, cap=env_int("RED_MAX_TOKENS_DEFAULT", 1024))

    if RED_DISABLE_COT:
        clean_body["messages"] = _inject_no_cot_system(clean_body["messages"])

    # Optional: decision constraint injection (OFF by default)
    if RED_DECISION_INJECT_ENABLED:
        # pull last user content as query
        last_user = ""
        for m in reversed(clean_body["messages"]):
            if isinstance(m, dict) and m.get("role") == "user":
                last_user = str(m.get("content", "")).strip()
                break
        if last_user:
            constraints, decision_ids = await _maybe_get_constraints_from_decisions(last_user[:1200], RED_DECISION_INJECT_LIMIT)
            if constraints:
                clean_body["messages"] = _inject_decision_constraints(clean_body["messages"], constraints, decision_ids)

    headers: Dict[str, str] = {"x-origin": "red", "x-trace-id": get_trace_id()}
    auth = request.headers.get("authorization")
    if auth:
        headers["authorization"] = auth

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC) as client:
        r = await client.post(f"{MEEKS_BRAIN_URL}/v1/chat/completions", json=clean_body, headers=headers)

    rec = _receipt("chat", {"intent": intent}, "allow" if r.status_code < 400 else "upstream_error", True, {"upstream_status": r.status_code})
    _audit_append(rec)

    try:
        return JSONResponse(status_code=r.status_code, content=r.json())
    except Exception:
        return JSONResponse(status_code=r.status_code, content={"error": "upstream_non_json", "status": r.status_code, "body": r.text[:2000]})

@app.get("/v1/models")
def list_models():
    return {"object": "list", "data": [{"id": "auto", "object": "model"}, {"id": "fast", "object": "model"}, {"id": "deep", "object": "model"}]}