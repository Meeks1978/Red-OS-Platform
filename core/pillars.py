from __future__ import annotations

import os
import socket
import time
from typing import Any, Dict, Tuple

from core.continuity import continuity_summary
from core.agency import agency_health

PILLARS = [
    "identity",
    "continuity",
    "agency",
    "governance",
    "awareness",
    "presence",
    "intentionality",
    "adaptation",
    "embodiment",
    "trust",
]


def _clamp(n: float, lo: float = 0.0, hi: float = 100.0) -> int:
    return int(max(lo, min(hi, n)))


def _tcp_connect_ok(host: str, port: int, timeout_s: float = 0.2) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def _git_clean() -> Tuple[bool, str]:
    path = os.environ.get("RED_GIT_DIRTY_FLAG", "runtime/git_dirty.flag")
    if not os.path.exists(path):
        return True, "missing_flag"
    try:
        with open(path, "r", encoding="utf-8") as f:
            val = f.read().strip()
        if val == "dirty":
            return False, "dirty"
        if val == "clean":
            return True, "clean"
        return True, f"unknown:{val}"
    except OSError as e:
        return True, f"read_error:{e.__class__.__name__}"


def compute_pillars(
    *,
    start_ts: float | None = None,
    last_heartbeat_ts: float | None = None,
    last_presence_ts: float | None = None,
    last_audit_ts: float | None = None,
    host: str = "127.0.0.1",
    health_port: int = 7070,
) -> Dict[str, Any]:
    now = time.time()

    uptime_s = round(now - start_ts, 3) if start_ts else None

    # ------------------------------------------------------------------
    # CONTINUITY — authoritative, in-process, fail-soft
    # ------------------------------------------------------------------
    try:
        cont = continuity_summary()
    except Exception as e:
        cont = {
            "pillar": "continuity",
            "score": 0,
            "signals": {
                "reachable": False,
                "error": f"{e.__class__.__name__}: {e}",
            },
        }

    # ------------------------------------------------------------------
    # AWARENESS — real (can we see our own health port?)
    # ------------------------------------------------------------------
    port_ok = _tcp_connect_ok(host, health_port)
    awareness_score = 100 if port_ok else 0

    # ------------------------------------------------------------------
    # GOVERNANCE — repo hygiene (v0)
    # ------------------------------------------------------------------
    git_ok, git_state = _git_clean()
    governance_score = 100 if git_ok else 70

    # ------------------------------------------------------------------
    # PRESENCE — recency of interaction (v0)
    # ------------------------------------------------------------------
    presence_age_s = round(now - last_presence_ts, 3) if last_presence_ts else None
    if presence_age_s is None:
        presence_score = 50
        presence_reason = "no_presence_yet"
    else:
        presence_score = _clamp(
            100 - max(0.0, presence_age_s - 10.0) * 1.0,
            lo=40,
            hi=100,
        )
        presence_reason = "recent" if presence_age_s <= 10 else "stale"

    # ------------------------------------------------------------------
    # TRUST — audit recency (v0)
    # ------------------------------------------------------------------
    audit_age_s = round(now - last_audit_ts, 3) if last_audit_ts else None
    audit_path = "runtime/audit.jsonl"
    audit_exists = os.path.exists(audit_path)

    if not audit_exists and audit_age_s is None:
        trust_score = 60
        trust_reason = "no_audit_yet"
    else:
        age = audit_age_s if audit_age_s is not None else 9999.0
        trust_score = _clamp(
            100 - max(0.0, age - 30.0) * 0.5,
            lo=50,
            hi=100,
        )
        trust_reason = "recent" if age <= 30 else "stale"

    # ------------------------------------------------------------------
    # FINAL PILLAR MAP
    # ------------------------------------------------------------------
    pillars: Dict[str, Any] = {
        "identity": {
            "score": 100,
            "signals": {"placeholder": True},
        },
        "continuity": {
            "score": cont["score"],
            "signals": cont["signals"],
        },
        "agency": {
            "score": 50,
            "signals": {"placeholder": True},
        },
        "governance": {
            "score": governance_score,
            "signals": {"git_state": git_state},
        },
        "awareness": {
            "score": awareness_score,
            "signals": {"health_port": health_port, "tcp_ok": port_ok},
        },
        "presence": {
            "score": presence_score,
            "signals": {
                "presence_age_s": presence_age_s,
                "reason": presence_reason,
            },
        },
        "intentionality": {
            "score": 100,
            "signals": {"placeholder": True},
        },
        "adaptation": {
            "score": 100,
            "signals": {"placeholder": True},
        },
        "embodiment": {
            "score": 100,
            "signals": {"placeholder": True},
        },
        "trust": {
            "score": trust_score,
            "signals": {
                "audit_exists": audit_exists,
                "audit_age_s": audit_age_s,
                "reason": trust_reason,
            },
        },
    }
# ---- overwrite placeholder agency with live signals ----
    agency_signals = agency_health()
    pillars["agency"] = {
        "score": 100 if agency_signals.get("non_placeholder") else 50,
        "signals": agency_signals,
    }

    total = sum(v["score"] for v in pillars.values())
    existence_score = round(total / len(PILLARS), 2)

    return {
        "existence_score": existence_score,
        "pillars": pillars,
    }
