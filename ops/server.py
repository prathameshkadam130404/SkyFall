"""Zero-dependency local Mission Control web server bound strictly to 127.0.0.1:7878."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OPS_DIR = Path(__file__).resolve().parent
if str(OPS_DIR) not in sys.path:
    sys.path.insert(0, str(OPS_DIR))

import tracker  # noqa: E402

DASHBOARD_FILE = OPS_DIR / "dashboard.html"


class MissionHandler(BaseHTTPRequestHandler):
    """Serves the SkyFall Mission Control UI and live JSON telemetry."""

    def log_message(self, format: str, *args: object) -> None:
        # Keep daemon stdout clean; only fatal server errors are emitted.
        return

    def _send_bytes(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status.value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            if not DASHBOARD_FILE.exists():
                self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"dashboard.html missing")
                return
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", DASHBOARD_FILE.read_bytes())
            return

        if path == "/api/state":
            state = tracker.load_state()
            data = json.dumps(state, ensure_ascii=False).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", data)
            return

        if path == "/health":
            self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", b'{"ok":true}')
            return

        self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"Not Found")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SkyFall Mission Control Web Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7878)
    args = parser.parse_args(argv)

    tracker.save_state(tracker.load_state())
    server = ThreadingHTTPServer((str(args.host), int(args.port)), MissionHandler)
    print(f"SkyFall Mission Control listening on http://{args.host}:{args.port}", flush=True)
    try:
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
