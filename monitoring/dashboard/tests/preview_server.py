"""Local preview harness for the dashboard (standard library only).

It serves the dashboard page and the JSON API by calling the very same
handlers the FastAPI application registers, so the UI can be previewed in a
browser on a machine where fastapi/uvicorn are not installed (or during a
rehearsal without the cluster).

It is a development/QA helper, not a second application: the production path
is `python -m uvicorn server:app` (see ../README.md).

    python monitoring/dashboard/tests/preview_server.py --port 8088
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

TESTS_DIR = Path(__file__).resolve().parent
DASHBOARD_DIR = TESTS_DIR.parent
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

import server  # noqa: E402

STATIC_DIR = DASHBOARD_DIR / "static"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class PreviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003
        if os.environ.get("PACE_PREVIEW_VERBOSE"):
            print("[preview] " + (fmt % args))

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            return self._file(STATIC_DIR / "index.html")

        if path.startswith("/static/"):
            relative = path[len("/static/"):]
            target = (STATIC_DIR / relative).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())):
                return self._send(403, b"forbidden", "text/plain")
            return self._file(target)

        if path.startswith("/api/"):
            window = (params.get("window") or ["30m"])[0]
            if path == "/api/health":
                payload = server.api_health()
            elif path == "/api/config":
                payload = server.api_config()
            elif path == "/api/summary":
                payload = server.api_summary(window=window)
            elif path == "/api/series":
                payload = server.api_series(window=window)
            elif path == "/api/evaluations":
                payload = server.api_evaluations()
            elif path == "/api/evaluations/live":
                payload = server.api_evaluations_live(window=window)
            else:
                return self._send(404, b'{"error":"not found"}', "application/json")
            body = json.dumps(payload, default=str).encode("utf-8")
            return self._send(200, body, "application/json")

        self._send(404, b"not found", "text/plain")

    def _file(self, target: Path) -> None:
        if not target.is_file():
            return self._send(404, b"not found", "text/plain")
        content_type = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        self._send(200, target.read_bytes(), content_type)


def main() -> int:
    parser = argparse.ArgumentParser(description="Preview the PACE dashboard without fastapi.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    args = parser.parse_args()

    server_ = ThreadingHTTPServer((args.host, args.port), PreviewHandler)
    server_.daemon_threads = True
    print("PACE dashboard (preview harness) -> http://%s:%d" % (args.host, args.port))
    print("Prometheus -> %s" % server.CONFIG.get("prometheus", {}).get("url"))
    try:
        server_.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        server_.shutdown()
        server_.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
