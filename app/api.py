import json
import os
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

API_HOST = "127.0.0.1"   # locked: exposed via tailscale serve
API_PORT = 7071

APPROVAL_TOKEN = os.environ.get("RED_APPROVAL_TOKEN", "")
AUDIT_PATH = os.environ.get("RED_AUDIT_PATH", "/opt/red/runtime/audit.log")

# Only these can run without approval
UNAPPROVED_KINDS = {"echo"}

def _now() -> float:
    return time.time()

def _audit(event: dict):
    os.makedirs(os.path.dirname(AUDIT_PATH), exist_ok=True)
    event = {"ts": _now(), **event}
    with open(AUDIT_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")

def _send(h, code, obj):
    b = json.dumps(obj).encode("utf-8")
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    h.wfile.write(b)

def _read_json(h, max_bytes=1024 * 1024):
    n = int(h.headers.get("Content-Length", "0") or "0")
    if n <= 0:
        return {}
    if n > max_bytes:
        raise ValueError("payload_too_large")
    raw = h.rfile.read(n).decode("utf-8")
    return json.loads(raw)

def _get_approval(h) -> str:
    # Accept either header
    #  - X-Red-Approval: <token>
    #  - Authorization: Bearer <token>
    x = (h.headers.get("X-Red-Approval") or "").strip()
    if x:
        return x
    auth = (h.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""

def _require_approval(kind: str) -> bool:
    return kind not in UNAPPROVED_KINDS

def _validate_execute(body: dict):
    """
    ExecuteRequest schema (v1):
      {
        "request_id": "<optional string>",
        "kind": "echo" | "macro" | "runner_call" | ...,
        "payload": { ... }   # kind-specific
      }
    """
    if not isinstance(body, dict):
        return False, "body_must_be_object"

    kind = body.get("kind")
    payload = body.get("payload", {})

    if not isinstance(kind, str) or not kind:
        return False, "missing_kind"
    if not isinstance(payload, dict):
        return False, "payload_must_be_object"

    # minimal kind-specific checks
    if kind == "echo":
        msg = payload.get("message", "")
        if not isinstance(msg, (str, int, float, bool)):
            return False, "echo.message_must_be_scalar"

    return True, None

class ApiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/v1/health":
            return _send(self, 200, {"ok": True, "service": "red-api", "ts": _now()})

        if p == "/v1/schema":
            return _send(self, 200, {
                "ok": True,
                "execute_request": {
                    "request_id": "optional string",
                    "kind": "echo | macro | runner_call | ...",
                    "payload": "object (kind-specific)"
                },
                "unapproved_kinds": sorted(list(UNAPPROVED_KINDS)),
                "approval_header": "X-Red-Approval or Authorization: Bearer <token>",
            })

        return _send(self, 404, {"ok": False, "error": "not_found", "path": p})

    def do_POST(self):
        p = urlparse(self.path).path
        if p != "/v1/execute":
            return _send(self, 404, {"ok": False, "error": "not_found", "path": p})

        req_id = str(uuid.uuid4())
        try:
            body = _read_json(self)
        except Exception as e:
            _audit({"type": "execute_reject", "request_id": req_id, "error": "bad_json", "detail": str(e)})
            return _send(self, 400, {"ok": False, "request_id": req_id, "error": "bad_json"})

        ok, err = _validate_execute(body)
        if not ok:
            _audit({"type": "execute_reject", "request_id": req_id, "error": "schema", "detail": err, "body": body})
            return _send(self, 400, {"ok": False, "request_id": req_id, "error": "schema", "detail": err})

        kind = body["kind"]
        payload = body.get("payload", {})
        provided = _get_approval(self)

        needs = _require_approval(kind)
        approved = (not needs) or (APPROVAL_TOKEN and provided == APPROVAL_TOKEN)

        if needs and not approved:
            _audit({"type": "execute_reject", "request_id": req_id, "kind": kind, "error": "approval_required"})
            return _send(self, 403, {
                "ok": False,
                "request_id": req_id,
                "error": "approval_required",
                "kind": kind,
                "hint": "send X-Red-Approval or Authorization: Bearer <token>",
            })

        # --- Execute (currently only echo does real work) ---
        if kind == "echo":
            msg = str(payload.get("message", ""))
            _audit({"type": "execute_ok", "request_id": req_id, "kind": kind, "approved": approved, "result": {"echo": msg}})
            return _send(self, 200, {"ok": True, "request_id": req_id, "kind": kind, "approved": approved, "result": {"echo": msg}})

        # For now: accept other kinds but do not execute yet (next phase: runners)
        _audit({"type": "execute_accepted", "request_id": req_id, "kind": kind, "approved": approved, "payload": payload})
        return _send(self, 202, {
            "ok": True,
            "request_id": req_id,
            "kind": kind,
            "approved": approved,
            "status": "accepted_not_executed_yet",
        })

    def log_message(self, *_):
        return

def start_api():
    httpd = HTTPServer((API_HOST, API_PORT), ApiHandler)
    print(f"[red] api listening on {API_HOST}:{API_PORT}")
    httpd.serve_forever()
