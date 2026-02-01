from __future__ import annotations

import os
import socket
import time
from typing import Any, Dict, Tuple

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
    """
    Lightweight check: relies on a stamp file written by api/main.py.
    We do this to avoid shelling out from core (keep it pure-ish).
    """
    path = os.environ.get("RED_GIT_DIRTY_FLAG", "runtime/git_dirty.flag")
    if not os.path.exists(path):
        # Unknown; treat as clean but report missing signal.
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
    host: str = "127.0.0.1",
    health_port: int = 7070,
) -> Dict[str, Any]:
    now = time.time()
    presence_age_s = round(now - last_presence_ts, 3) if last_presence_ts else None

    if presence_age_s is None:
        presence_score = 50
        presence_reason = "no_presence_yet"
    else:
        # 100 if <=10s, then decay 1 point/sec until floor 40
        presence_score = _clamp(100 - max(0.0, presence_age_s - 10.0) * 1.0, lo=40, hi=100)
        presence_reason = "recent" if presence_age_s <= 10 else "stale"

    uptime_s = round(now - start_ts, 3) if start_ts else None
    hb_age_s = round(now - last_heartbeat_ts, 3) if last_heartbeat_ts else None

    # --- Continuity (real) ---
    # 100 if heartbeat age <= 2s, then decays linearly; hard floor at 0.
    if hb_age_s is None:
        continuity_score = 50
        continuity_reason = "no_heartbeat"
    else:
        continuity_score = _clamp(100 - max(0.0, (hb_age_s - 2.0)) * 10.0)
        continuity_reason = "ok" if hb_age_s <= 2.0 else "stale"

    # --- Awareness (real) ---
    # Can the node accept TCP connections on the health port?
    port_ok = _tcp_connect_ok(host, health_port)
    awareness_score = 100 if port_ok else 0

    # --- Governance (real-ish) ---
    # Simple v1: penalize if git dirty flag says dirty (we'll wire a stronger check later)
    git_ok, git_state = _git_clean()
    governance_score = 100 if git_ok else 70  # dirty is a warning, not total failure

    pillars: Dict[str, Any] = {
        "identity": {"score": 100, "signals": {"placeholder": True}},
        "continuity": {
            "score": continuity_score,
            "signals": {"uptime_s": uptime_s, "heartbeat_age_s": hb_age_s, "reason": continuity_reason},
        },
        "agency": {"score": 100, "signals": {"placeholder": True}},
        "governance": {"score": governance_score, "signals": {"git_state": git_state}},
        "awareness": {"score": awareness_score, "signals": {"health_port": health_port, "tcp_ok": port_ok}},
        "presence": {
            "score": presence_score,
            "signals": {"presence_age_s": presence_age_s, "reason": presence_reason},
        },
        "intentionality": {"score": 100, "signals": {"placeholder": True}},
        "adaptation": {"score": 100, "signals": {"placeholder": True}},
        "embodiment": {"score": 100, "signals": {"placeholder": True}},
        "trust": {"score": 100, "signals": {"placeholder": True}},
    }

    total = sum(v["score"] for v in pillars.values())
    existence_score = round(total / len(PILLARS), 2)

    return {"existence_score": existence_score, "pillars": pillars}
