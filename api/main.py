from __future__ import annotations

import json
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from core.pillars import compute_pillars
from core.governance import gate_execute
from core.audit import append_audit_event
from core.continuity import reconcile_on_startup
from core.agency import create_intent, decide_intent


RUNNING = True
START_TS = time.time()
LAST_HEARTBEAT_TS = 0.0
LAST_PRESENCE_TS = 0.0
LAST_AUDIT_TS = 0.0

CONTINUITY = {"ok": None, "detail": None, "ts": None}

HOST = "0.0.0.0"
PORT = 7070


def shutdown(signum, frame):
    global RUNNING
    RUNNING = False
    print("[red] shutdown signal received")


signal.signal(signal.SIGINT, shutdown)
signal.signal(signal.SIGTERM, shutdown)


class HealthHandler(BaseHTTPRequestHandler):
    def _send(self, code: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global LAST_PRESENCE_TS, LAST_AUDIT_TS
        LAST_PRESENCE_TS = time.time()

        if self.path in ("/health", "/healthz"):
            payload = {
                "ok": True,
                "service": "red",
                "pid": os.getpid(),
                "uptime_s": round(time.time() - START_TS, 3),
                "last_heartbeat_s_ago": (
                    round(time.time() - LAST_HEARTBEAT_TS, 3)
                    if LAST_HEARTBEAT_TS else None
                ),
            }
            self._send(200, payload)

        elif self.path == "/health/pillars":
            payload = compute_pillars(
                start_ts=START_TS,
                last_heartbeat_ts=LAST_HEARTBEAT_TS,
                last_presence_ts=LAST_PRESENCE_TS,
                last_audit_ts=LAST_AUDIT_TS,
                host="127.0.0.1",
                health_port=PORT,
            )
            self._send(200, payload)

        elif self.path == "/pillars/continuity/health":
            self._send(200, {
                "pillar": "continuity",
                "ok": bool(CONTINUITY["ok"]),
                "status": "ok" if CONTINUITY["ok"] else "degraded",
                "ts": CONTINUITY["ts"],
                "detail": CONTINUITY["detail"],
                "uptime_s": round(time.time() - START_TS, 3),
            })


        else:
            self._send(404, {"ok": False, "error": "not_found", "path": self.path})

    def do_POST(self):
        global LAST_PRESENCE_TS, LAST_AUDIT_TS
        LAST_PRESENCE_TS = time.time()

        if self.path != "/v1/execute":
            self._send(404, {"ok": False, "error": "not_found", "path": self.path})
            return

        pillars_payload = compute_pillars(
            start_ts=START_TS,
            last_heartbeat_ts=LAST_HEARTBEAT_TS,
            last_presence_ts=LAST_PRESENCE_TS,
            last_audit_ts=LAST_AUDIT_TS,
            host="127.0.0.1",
            health_port=PORT,
        )
        
        intent = create_intent(
            intent_type="execute",
            source="http:/v1/execute"
        )

        allowed, gate = gate_execute(pillars_payload)

        try:
            ts, _ = append_audit_event({
                "type": "execute_attempt",
                "path": self.path,
                "allowed": allowed,
                "gate": gate,
            })
            LAST_AUDIT_TS = ts
        except Exception:
            pass

        if not allowed:
            decide_intent(
                intent,
                allowed=False,
                reason=gate
            )
            self._send(403, {
                "ok": False,
                "error": "governance_denied",
                "gate": gate
            })
            return

        decide_intent(
            intent,
            allowed=True,
            reason="governance_passed"
        )
        self._send(501, {
            "ok": False,
            "error": "not_implemented",
            "gate": gate
        })

    def log_message(self, format, *args):
        return


def run_health_server():
    print("[red] starting health server")

    class ReusableHTTPServer(HTTPServer):
        allow_reuse_address = True

    httpd = ReusableHTTPServer((HOST, PORT), HealthHandler)
    print(f"[red] listening on http://{HOST}:{PORT}")

    httpd.timeout = 1
    while RUNNING:
        httpd.handle_request()

    httpd.server_close()
    print("[red] health server stopped")


def main():
    global LAST_HEARTBEAT_TS

    print("[red] booting Red core")
    print("[red] pid:", os.getpid())

    # ---- CONTINUITY BOOT (FAIL SOFT) ----
    try:
        reconcile_on_startup(service_name=os.environ.get("RED_SERVICE_NAME", "red"))
        CONTINUITY.update({"ok": True, "detail": "reconcile_on_startup: ok", "ts": time.time()})
        print("[red] continuity: ok")
    except Exception as e:
        CONTINUITY.update({
            "ok": False,
            "detail": f"reconcile_on_startup: degraded ({e.__class__.__name__}: {e})",
            "ts": time.time()
        })
        print(f"[red] continuity: degraded ({e.__class__.__name__}: {e})")

    t = threading.Thread(target=run_health_server, daemon=True)
    t.start()

    while RUNNING:
        LAST_HEARTBEAT_TS = time.time()
        print("[red] heartbeat")
        time.sleep(5)

    print("[red] clean shutdown")


if __name__ == "__main__":
    main()
