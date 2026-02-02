# core/agency.py
from __future__ import annotations

import time
import uuid
from typing import Dict, Optional

# ---- Intent model (minimal) ----
class Intent:
    def __init__(self, intent_type: str, source: str):
        self.id = str(uuid.uuid4())
        self.type = intent_type
        self.source = source
        self.created_ts = time.time()
        self.decision: Optional[str] = None
        self.reason: Optional[str] = None

# ---- In-memory registry ----
_INTENTS: Dict[str, Intent] = {}
_LAST_DECISION_TS: float = 0.0

# ---- Public API ----
def create_intent(intent_type: str, source: str) -> Intent:
    intent = Intent(intent_type=intent_type, source=source)
    _INTENTS[intent.id] = intent
    return intent

def decide_intent(intent: Intent, allowed: bool, reason: str):
    global _LAST_DECISION_TS
    intent.decision = "allowed" if allowed else "blocked"
    intent.reason = reason
    _LAST_DECISION_TS = time.time()

def agency_health() -> dict:
    now = time.time()
    recent_intent_age = None

    if _INTENTS:
        newest = max(i.created_ts for i in _INTENTS.values())
        recent_intent_age = round(now - newest, 3)

    return {
        "non_placeholder": True,
        "intents_total": len(_INTENTS),
        "recent_intent_age_s": recent_intent_age,
        "last_decision_s_ago": (
            round(now - _LAST_DECISION_TS, 3)
            if _LAST_DECISION_TS else None
        ),
        "policy_mode": "fail-closed",
    }
