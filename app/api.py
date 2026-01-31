import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

API_HOST = "0.0.0.0"
API_PORT = 7071

def _send(h, code, obj):
    b = json.dumps(obj).encode("utf-8")
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    h.wfile.write(b)

class ApiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/v1/health":
            return _send(self, 200, {"ok": True, "service": "red-api"})
        return _send(self, 404, {"ok": False, "error": "not_found", "path": p})

    def do_POST(self):
        p = urlparse(self.path).path
        if p != "/v1/execute":
            return _send(self, 404, {"ok": False, "error": "not_found", "path": p})
        n = int(self.headers.get("Content-Length", "0") or "0")
        data = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        if data.get("action") != "echo":
            return _send(self, 403, {"ok": False, "allowed_actions": ["echo"]})
        msg = str((data.get("params") or {}).get("message", ""))
        return _send(self, 200, {"ok": True, "result": {"echo": msg}})

    def log_message(self, *_):
        return

def start_api():
    httpd = HTTPServer((API_HOST, API_PORT), ApiHandler)
    print(f"[red] api listening on {API_HOST}:{API_PORT}")
    httpd.serve_forever()
