import json
import os
import time
import uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

API_HOST = "127.0.0.1"
API_PORT = 7071

RED_HOME = os.environ.get("RED_HOME", "/opt/red")
RUNTIME = Path(RED_HOME) / "runtime"
RUNTIME.mkdir(parents=True, exist_ok=True)

PENDING_PATH = RUNTIME / "approvals_pending.json"
AUDIT_PATH = RUNTIME / "audit.log"

ADMIN_TOKEN = os.environ.get("RED_ADMIN_TOKEN", "")

def audit(event: str, payload: dict):
    rec = {"ts": time.time(), "event": event, "payload": payload}
    with AUDIT_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")

def load_pending() -> dict:
    if not PENDING_PATH.exists():
        return {}
    try:
        return json.loads(PENDING_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def save_pending(p: dict) -> None:
    PENDING_PATH.write_text(json.dumps(p, indent=2, sort_keys=True), encoding="utf-8")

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
    return json.loads(h.rfile.read(n).decode("utf-8"))

def _auth_ok(h) -> bool:
    if not ADMIN_TOKEN:
        return False
    return (h.headers.get("X-Red-Token", "") == ADMIN_TOKEN)

class ApiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        p = urlparse(self.path).path

        if p == "/v1/health":
            return _send(self, 200, {"ok": True, "service": "red-api"})

        if p == "/v1/approvals/pending":
            pending = load_pending()
            # return as list for readability
            items = [{"request_id": k, **v} for k, v in pending.items()]
            return _send(self, 200, {"ok": True, "count": len(items), "pending": items})

        return _send(self, 404, {"ok": False, "error": "not_found", "path": p})

    def do_POST(self):
        p = urlparse(self.path).path

        # Approve: POST /v1/approvals/<id>/approve
        if p.startswith("/v1/approvals/") and p.endswith("/approve"):
            if not _auth_ok(self):
                audit("approve_denied", {"path": p})
                return _send(self, 401, {"ok": False, "error": "unauthorized"})

            request_id = p.split("/")[3] if len(p.split("/")) > 3 else ""
            pending = load_pending()

            if request_id not in pending:
                return _send(self, 404, {"ok": False, "error": "not_found", "request_id": request_id})

            pending[request_id]["status"] = "approved"
            pending[request_id]["approved_at"] = time.time()
            save_pending(pending)
            audit("approved", {"request_id": request_id})

            return _send(self, 200, {"ok": True, "request_id": request_id, "status": "approved"})

        # Execute: POST /v1/execute
        if p == "/v1/execute":
            try:
                data = _read_json(self)
            except Exception as e:
                audit("execute_bad_json", {"error": str(e)})
                return _send(self, 400, {"ok": False, "error": "bad_json", "detail": str(e)})

            action = data.get("action")
            params = data.get("params") or {}
            request_id = data.get("request_id") or uuid.uuid4().hex

            # Echo is always allowed (safe)
            if action == "echo":
                msg = str(params.get("message", ""))
                audit("execute_echo", {"request_id": request_id, "message": msg})
                return _send(self, 200, {"ok": True, "request_id": request_id, "result": {"echo": msg}})

            # Anything else requires approval
            pending = load_pending()
            rec = pending.get(request_id)

            if rec and rec.get("status") == "approved":
                # Approved, but we still do NOT execute real actions yet
                audit("execute_approved_stub", {"request_id": request_id, "action": action})
                return _send(self, 200, {
                    "ok": True,
                    "request_id": request_id,
                    "approved": True,
                    "result": {
                        "note": "approved, but execution is not enabled yet",
                        "action": action,
                    }
                })

            # Create/update pending
            pending[request_id] = {
                "status": "pending",
                "created_at": time.time(),
                "action": action,
                "params": params,
            }
            save_pending(pending)
            audit("execute_pending", {"request_id": request_id, "action": action})

            return _send(self, 202, {
                "ok": False,
                "request_id": request_id,
                "approved": False,
                "status": "pending",
                "next": f"/v1/approvals/{request_id}/approve"
            })

        return _send(self, 404, {"ok": False, "error": "not_found", "path": p})

    def log_message(self, *_):
        return

def start_api():
    httpd = HTTPServer((API_HOST, API_PORT), ApiHandler)
    print(f"[red] api listening on {API_HOST}:{API_PORT}")
    httpd.serve_forever()
