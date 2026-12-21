"""A stand-in for the experiment platform a dashboard connects its library to.

It answers the routes a rig's dashboard asks (platform_client/library.py): the
copies and their archives, an upload, the account summary and the assistant.
It keeps no rig configs and no upload servers, as an older platform does not,
so those pages say so; ``Platform(store)`` keeps both, by the platform's own
rules (platform_client/rigsync.py and upload_servers.py). Everything it is
asked is kept in ``asked``.
"""

from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from alhazen.platform_client import rigsync
from alhazen.platform_client.errors import Conflict, InvalidRequest, NotFound
from alhazen.platform_client.upload_servers import UploadServers

UID = "u-1"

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
    def __init__(self, store: Path | None = None) -> None:
        # With a folder to keep them in, it keeps rig configs and upload servers.
        self.servers = UploadServers(store / "upload_servers.sqlite3") if store else None
        self.rigs: dict[str, dict[str, Any]] | None = {} if store else None
        self.lock = threading.Lock()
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
        if path.startswith("/api/rigs/machine/") and self.rigs is not None:
            return self.rig_route(method, path.split("/")[4:], sent)
        if path.startswith("/api/upload-servers") and self.servers is not None:
            try:
                return 200, self.server_route(method, path.split("/")[3:], query, sent)
            except Conflict as error:
                return 409, {"error": {"message": str(error)}}
            except NotFound as error:
                return 404, {"error": {"message": str(error)}}
            except InvalidRequest as error:
                return 400, {"error": {"message": str(error)}}
        return 404, {"error": {"message": "no such route"}}

    # ---- rig configs, as the platform keeps them for one machine ----
    def rig_route(self, method: str, rest: list[str], sent: bytes) -> tuple[int, Any]:
        assert self.rigs is not None
        mid = rest[0]
        with self.lock:
            if method == "GET" and len(rest) == 1:
                return 200, {"record": self.rigs.get(mid)}
            if method == "POST" and rest[1:] == ["sync"]:
                try:
                    record, results = rigsync.apply_push(
                        self.rigs.get(mid), mid, json.loads(sent), int(time.time())
                    )
                except rigsync.RigSyncError as error:
                    return 400, {"error": {"message": str(error)}}
                self.rigs[mid] = record
                return 200, {"record": record, "results": results}
        return 404, {"error": {"message": "no such route"}}

    def rig_config(self, name: str) -> tuple[str, dict[str, Any]]:
        """The machine's id and its config of that name, as kept here."""
        assert self.rigs is not None
        with self.lock:
            for mid, record in self.rigs.items():
                for config in record["configs"].values():
                    if config["name"] == name and not config["deleted"]:
                        return mid, json.loads(json.dumps(config))
        raise KeyError(name)

    def rig_edit(self, name: str, text: str) -> None:
        """The config's text changed on the platform's own page, from what it holds now."""
        assert self.rigs is not None
        mid, config = self.rig_config(name)
        with self.lock:
            self.rigs[mid] = rigsync.owner_put(
                self.rigs[mid],
                mid,
                config["id"],
                name=name,
                text=text,
                base=config["revision"],
                based_on=None,
                now=int(time.time()),
            )

    # ---- upload servers, as the platform keeps them for the account ----
    def server_route(
        self, method: str, rest: list[str], query: dict[str, list[str]], sent: bytes
    ) -> Any:
        assert self.servers is not None
        by = "stand-in rig"
        if method == "GET" and not rest:
            return self.servers.list(UID, secrets="secrets" in query, deleted="deleted" in query)
        body = json.loads(sent) if sent else {}
        if method == "PUT" and rest == ["default"]:
            return self.servers.set_default(UID, body.get("server"), body.get("base"), by=by)
        if method == "PUT" and len(rest) == 1:
            return {"server": self.servers.put(UID, rest[0], body, by=by)}
        if method == "DELETE" and len(rest) == 1:
            self.servers.delete(UID, rest[0], int(query["base"][0]), by=by)
            return {}
        raise NotFound("no such route")

    def account_server(self, name: str) -> dict[str, Any]:
        """The account's server of that name, with its credentials."""
        assert self.servers is not None
        listed = self.servers.list(UID, secrets=True)["servers"]
        return next(s for s in listed if s["name"] == name)

    def has_server(self, name: str) -> bool:
        assert self.servers is not None
        return any(s["name"] == name for s in self.servers.list(UID)["servers"])

    def server_edit(self, name: str, **changes: Any) -> None:
        """The server changed on the Account page, from what it holds now."""
        assert self.servers is not None
        now = self.account_server(name)
        fields = ("name", "protocol", "host", "port", "basePath", "username", "localPath")
        body = {k: now.get(k) for k in fields} | changes | {"base": now["revision"]}
        self.servers.put(UID, now["id"], body, by="the Account page")
