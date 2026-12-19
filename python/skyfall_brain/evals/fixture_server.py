"""A tiny local web server for the test pages. Each page reports what it holds (field values,
what was clicked, the player's time) to `POST /state/<page>`; the runner reads it back to check
a task. It listens on 127.0.0.1 only and keeps everything in memory."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

PAGES_DIR = Path(__file__).resolve().parent / "pages"
DEFAULT_PORT = 8765
MAX_BODY = 64 * 1024
_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8"}


class PageStates:
    """The latest state each page reported, thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, dict[str, Any]] = {}

    def put(self, page: str, state: dict[str, Any]) -> None:
        with self._lock:
            self._states[page] = dict(state)

    def get(self, page: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._states.get(page)
            return dict(state) if state is not None else None

    def reset(self, page: str) -> None:
        with self._lock:
            self._states.pop(page, None)


def _handler(states: PageStates, pages: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path.startswith("/state/"):
                state = states.get(path.removeprefix("/state/"))
                self._send(HTTPStatus.OK, json.dumps(state).encode(), "application/json")
                return
            name = path.lstrip("/") or "index.html"
            target = (pages / name).resolve()
            if target.parent != pages.resolve() or not target.is_file() or target.suffix not in _TYPES:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                return
            self._send(HTTPStatus.OK, target.read_bytes(), _TYPES[target.suffix])

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            if not path.startswith("/state/") or not 0 < length <= MAX_BODY:
                self._send(HTTPStatus.BAD_REQUEST, b"bad request", "text/plain")
                return
            try:
                data = json.loads(self.rfile.read(length))
            except ValueError:
                data = None
            if not isinstance(data, dict):
                self._send(HTTPStatus.BAD_REQUEST, b"bad json", "text/plain")
                return
            states.put(path.removeprefix("/state/"), data)
            self._send(HTTPStatus.NO_CONTENT, b"", "text/plain")

    return Handler


class FixtureServer:
    """`with FixtureServer() as server:` serves the test pages on 127.0.0.1 in a thread."""

    def __init__(self, port: int = DEFAULT_PORT, pages: Path = PAGES_DIR) -> None:
        self.states = PageStates()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), _handler(self.states, pages))
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="eval-pages", daemon=True)

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def url(self, page: str, query: str = "") -> str:
        return f"http://127.0.0.1:{self.port}/{page}.html" + (f"?{query}" if query else "")

    def __enter__(self) -> FixtureServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
