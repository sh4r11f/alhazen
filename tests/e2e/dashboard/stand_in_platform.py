"""A stand-in for the experiment platform a dashboard connects its library to.

It answers the routes a rig's dashboard asks (platform_client/library.py): the
copies and their archives, an upload, the account summary and the assistant.
It keeps no rig configs and no upload servers, as an older platform does not,
so those pages say so. Everything it is asked is kept in ``asked``.
"""

from __future__ import annotations

import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

TOKEN = "stand-in-machine-token"
PYPROJECT = """[project]
name = "{name}"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = []
"""


def archive(files: dict[str, str], top: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as packed:
        for path, text in files.items():
            packed.writestr(f"{top}/{path}", text.encode("utf-8"))
    return out.getvalue()


class Platform:
    def __init__(self) -> None:
        self.forks: dict[str, dict[str, Any]] = {}
        self.archives: dict[str, bytes] = {}
        self.asked: list[tuple[str, str]] = []
        self.uploads: list[dict[str, Any]] = []
        self.chats: list[dict[str, Any]] = []
        self.ai_ready = True
        self.takes_uploads = True
        self.down = False
        platform = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def answer(self, status: int, body: Any, kind: str = "application/json") -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_one(self, method: str) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                sent = self.rfile.read(length) if length else b""
                platform.asked.append((method, parts.path))
                if platform.down:
                    self.answer(503, {"error": {"message": "closed for maintenance"}})
                    return
                given = self.headers.get("X-Alhazen-Token") or (
                    self.headers.get("Authorization") or ""
                ).removeprefix("Bearer ")
                if given != TOKEN:
                    self.answer(401, {"error": {"message": "unknown token"}})
                    return
                status, body = platform.route(method, parts.path, parse_qs(parts.query), sent)
                if isinstance(body, bytes):
                    self.answer(status, body, "application/zip")
                else:
                    self.answer(status, body)

            def do_GET(self) -> None:  # noqa: N802 - the handler's own names
                self.handle_one("GET")

            def do_POST(self) -> None:  # noqa: N802
                self.handle_one("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self.handle_one("PUT")

            def do_DELETE(self) -> None:  # noqa: N802
                self.handle_one("DELETE")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def add_copy(self, copy_id: str, title: str, files: dict[str, str], revision: str) -> None:
        handle = f"F~{copy_id}~{revision}"
        self.archives[handle] = archive(files, copy_id)
        self.forks[copy_id] = {
            "title": title,
            "origin": {"title": title, "publisherName": "A lab"},
            "head": {"id": revision, "path": handle},
            "updatedAt": 1,
        }

    def route(
        self, method: str, path: str, query: dict[str, list[str]], sent: bytes
    ) -> tuple[int, Any]:
        if (method, path) == ("GET", "/api/forks"):
            offers = {"upload": True, "maxUploadBytes": 50_000_000} if self.takes_uploads else {}
            return 200, {"forks": self.forks, "library": offers}
        if method == "GET" and path.startswith("/api/bundles/") and path.endswith("/archive"):
            handle = path.split("/")[3]
            if handle not in self.archives:
                return 404, {"error": {"message": "gone"}}
            return 200, self.archives[handle]
        if (method, path) == ("POST", "/api/uploads"):
            with zipfile.ZipFile(io.BytesIO(sent)) as packed:
                names = sorted(packed.namelist())
            fields = {k: v[0] for k, v in query.items()}
            self.uploads.append({"fields": fields, "names": names})
            version = f"0.1.{len(self.uploads)}"
            self.forks["uploaded-1"] = {
                "title": fields.get("title") or "Experiment",
                "origin": {"upload": {"key": fields.get("key")}},
                "listing": {"visibility": "private", "version": version, "key": "uploaded"},
                "updatedAt": 2,
            }
            return 200, {
                "id": "uploaded-1",
                "status": "created" if len(self.uploads) == 1 else "updated",
                "version": version,
                "fork": "uploaded-1",
            }
        if (method, path) == ("GET", "/api/account/summary"):
            return 200, {
                "schema": 1,
                "host": "server",
                "account": {
                    "uid": "u-1",
                    "username": "example",
                    "name": "An Example",
                    "email": "someone@example.org",
                    "affiliation": "A lab",
                    "role": "owner",
                },
                "machine": {"id": "m-1", "name": "stand-in rig", "token": {"name": "rig token"}},
                "uploadServers": {"kept": False, "servers": []},
                "ai": {
                    "kept": True,
                    "providers": [{"provider": "example", "model": "model-1", "default": True}],
                },
                "githubTokens": {"kept": True, "tokens": []},
                "rigConfigs": {"kept": False},
                "copies": len(self.forks),
                "listings": {"total": 1, "private": 1},
                # A secret a careless platform might send: it must never reach the page.
                "apiKey": "sk-must-not-be-shown",
            }
        if (method, path) == ("GET", "/api/ai"):
            return 200, {"ready": self.ai_ready, "provider": "example", "model": "model-1"}
        if (method, path) == ("POST", "/api/ai/chat"):
            asked = json.loads(sent)
            self.chats.append(asked)
            last = asked["messages"][-1]["text"]
            if "refuse" in last:
                return 429, {"error": {"message": "the monthly limit is reached"}}
            return 200, {"text": f"You asked: {last}"}
        if (method, path) == ("POST", "/api/machines/events"):
            return 200, {}
        return 404, {"error": {"message": "no such route"}}
