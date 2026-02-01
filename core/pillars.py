from typing import Dict, Any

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

def compute_pillars() -> Dict[str, Any]:
    pillars = {}
    total = 0

    for name in PILLARS:
        pillars[name] = {
            "score": 100,
            "signals": {"placeholder": True},
        }
        total += 100

    return {
        "existence_score": round(total / len(PILLARS), 2),
        "pillars": pillars,
    }
