from __future__ import annotations

import os
from typing import Any, Dict, Tuple

DEFAULT_MODE = "DISARMED"  # safest default

def get_mode() -> str:
    # DISARMED / ARMED_IDLE / ARMED_ACTIVE (later)
    return os.environ.get("RED_MODE", DEFAULT_MODE).strip().upper()

def gate_execute(pillars_payload: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    """
    Returns (allowed, details).
    Hard gates:
      - If DISARMED: deny everything except safe endpoints (we only use this for /v1/execute).
      - If awareness is 0: deny.
      - If continuity too low: deny.
      - If governance too low: deny.
    """
    mode = get_mode()

    pillars = pillars_payload.get("pillars", {})
    continuity = int(pillars.get("continuity", {}).get("score", 0))
    governance = int(pillars.get("governance", {}).get("score", 0))
    awareness = int(pillars.get("awareness", {}).get("score", 0))

    thresholds = {
        "continuity_min": int(os.environ.get("RED_CONTINUITY_MIN", "85")),
        "governance_min": int(os.environ.get("RED_GOVERNANCE_MIN", "80")),
        "awareness_min": int(os.environ.get("RED_AWARENESS_MIN", "100")),
    }

    reasons = []

    if mode == "DISARMED":
        reasons.append("mode_disarmed")

    if awareness < thresholds["awareness_min"]:
        reasons.append(f"awareness<{thresholds['awareness_min']}")

    if continuity < thresholds["continuity_min"]:
        reasons.append(f"continuity<{thresholds['continuity_min']}")

    if governance < thresholds["governance_min"]:
        reasons.append(f"governance<{thresholds['governance_min']}")

    allowed = (len(reasons) == 0)
    details = {
        "allowed": allowed,
        "mode": mode,
        "scores": {"awareness": awareness, "continuity": continuity, "governance": governance},
        "thresholds": thresholds,
        "reasons": reasons,
    }
    return allowed, details
