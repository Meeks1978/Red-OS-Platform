from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Dict, Tuple

AUDIT_PATH_DEFAULT = "runtime/audit.jsonl"
AUDIT_LASTHASH_DEFAULT = "runtime/audit.lasthash"

def _sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()

def _load_last_hash(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip() or "0" * 64
    except FileNotFoundError:
        return "0" * 64
    except OSError:
        return "0" * 64

def _save_last_hash(path: str, h: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(h)

def append_audit_event(
    event: Dict[str, Any],
    *,
    audit_path: str = AUDIT_PATH_DEFAULT,
    last_hash_path: str = AUDIT_LASTHASH_DEFAULT,
) -> Tuple[float, str]:
    """
    Append a single JSONL audit entry with hash chaining:
      entry_hash = sha256(prev_hash + canonical_json_bytes)
    Returns: (timestamp, entry_hash)
    """
    ts = time.time()
    prev = _load_last_hash(last_hash_path)

    payload = {
        "ts": ts,
        "event": event,
        "prev": prev,
    }

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    h = _sha256_hex((prev + "|").encode("utf-8") + canonical)

    record = dict(payload)
    record["hash"] = h

    os.makedirs(os.path.dirname(audit_path) or ".", exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    _save_last_hash(last_hash_path, h)
    return ts, h
