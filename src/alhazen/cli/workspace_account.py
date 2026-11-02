"""The dashboard's Account page (``?view=account``): the account behind its library, read
only.

The page shows the library connection (which platform, whether it answers, when it last
did), the account (who it is), this machine as the account knows it, and what the account
holds by name: upload servers, AI providers, GitHub tokens, rig configs, copies and
listings. Every change is made on the platform: each section links to the platform page
where it is changed. Nothing here writes anything.

What is shown comes from ``GET /api/account/summary`` (account_summary.py on the platform),
cleaned again here field by field, so a password, a key or a token can never reach the
page: not the platform's credentials, and not this machine's own token, which stays in
``library.json``. A Mana library (its service has no Account page) answers with the
identity it knows, and the page says account settings live on the Mana platform page.

Routes (dashboard.py): ``GET /api/account`` (a recent answer, read again after
``MAX_AGE_S``) and ``POST /api/account/refresh`` (read now).
"""

from __future__ import annotations

import threading
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

from alhazen.experiment_platform import account_summary
from alhazen.experiment_platform.library import (
    AccountUnsupported,
    LibraryError,
    LibrarySource,
)

MAX_AGE_S = 60
# Where each section is changed on a standalone platform (its page's ?ehv=/&ehtab= address).
_PLATFORM_PAGES = {
    "library": "?ehv=machines",
    "account": "?ehv=account&ehtab=profile",
    "machine": "?ehv=machines",
    "servers": "?ehv=account&ehtab=servers",
    "ai": "?ehv=account&ehtab=ai",
    "github": "?ehv=account&ehtab=github",
    "experiments": "?ehv=mine",
}
_MANA_PAGES = {
    "library": "",
    "account": "",
    "machine": "?ehv=machines",
    "servers": "",
    "ai": "",
    "github": "",
    "experiments": "?ehv=mine",
}


def _ms(seconds: float | None) -> int | None:
    return int(seconds * 1000) if seconds is not None else None


def library_kind(source: LibrarySource, summary: dict[str, Any] | None) -> str:
    """``local`` (alhazen platform local), ``mana`` (Mana's library service) or ``server``."""
    if summary and summary.get("host") in account_summary.HOSTS:
        return str(summary["host"])
    if source.auth == "alhazen-token":
        return "local"
    path = urllib.parse.urlsplit(source.url).path
    if "/ingress/" in path or source.label.strip().lower() == "mana":
        return "mana"
    return "server"


def address(source: LibrarySource, kind: str) -> str:
    """The platform's address as the page may show it: a Mana address's path is itself a
    credential, so only its origin is shown."""
    return source.origin if kind == "mana" else source.url


def links(source: LibrarySource, kind: str, summary: dict[str, Any] | None) -> dict[str, str]:
    """Where each section is changed: the platform's own pages. None for a Mana library
    whose page is not known yet."""
    if kind == "mana":
        page = (summary or {}).get("accountPage")
        if not page:
            return {}
        return {k: page + v for k, v in _MANA_PAGES.items()}
    base = source.url.rstrip("/") + "/"
    return {k: base + v for k, v in _PLATFORM_PAGES.items()}


class AccountView:
    """The Account page's answer for one dashboard workspace. ``library`` is the dashboard's
    Library (workspace_library.py): its connection and its client."""

    def __init__(self, library: Any, *, clock: Callable[[], float] = time.time) -> None:
        self.library = library
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: str | None = None
        self._summary: dict[str, Any] | None = None
        self._read_at: float | None = None
        self._checked_at: float | None = None
        self._state = "not-read"
        self._message = ""

    def get(self, *, refresh: bool = False) -> dict[str, Any]:
        try:
            source = self.library.source()
        except LibraryError as error:
            return self._answer(None, "error", str(error))
        if source is None:
            with self._lock:
                self._seen, self._summary, self._read_at = None, None, None
            return self._answer(
                None,
                "not-connected",
                "No library is connected, so there is no account to show. Connect one on the "
                "Experiments page with the platform's address and a machine token from its "
                "Machines page.",
            )
        now = self._clock()
        with self._lock:
            if source.fingerprint != self._seen:
                self._seen, self._summary, self._read_at = source.fingerprint, None, None
                self._checked_at, self._state, self._message = None, "not-read", ""
            due = refresh or self._checked_at is None or now - self._checked_at > MAX_AGE_S
        if source.expires is not None and source.expires <= now * 1000:
            with self._lock:
                self._checked_at, self._state = now, "expired"
                self._message = (
                    f"This machine's link to {source.label} expired "
                    f"{time.strftime('%d %b %Y %H:%M', time.localtime(source.expires / 1000))}. "
                    "Connect again from the platform to see the account."
                )
        elif due:
            self._read(source, now)
        with self._lock:
            state, message = self._state, self._message
        return self._answer(source, state, message)

    def _read(self, source: LibrarySource, now: float) -> None:
        try:
            raw = self.library._client_factory(source).account_summary()
        except AccountUnsupported as error:
            state, message, summary = "unsupported", str(error), None
        except LibraryError as error:
            status = getattr(error, "status", None)
            if status in (401, 403):
                state = "signed-out"
                message = (
                    f"{source.label} refused this machine's token: it was revoked, or the "
                    "account can no longer sign in. Make a new token on the platform's Machines "
                    "page and connect again on the Experiments page."
                )
            elif status is None:
                state, message = "unreachable", str(error)
            else:
                state, message = "error", str(error)
            summary = None
        else:
            state, message, summary = "connected", "", account_summary.clean(raw)
        with self._lock:
            self._checked_at, self._state, self._message = now, state, message
            if summary is not None:
                self._summary, self._read_at = summary, now

    def _answer(self, source: LibrarySource | None, state: str, message: str) -> dict[str, Any]:
        if source is None:
            return {
                "configured": state != "not-connected",
                "state": state,
                "message": message,
                "library": None,
                "summary": None,
                "stale": False,
                "links": {},
            }
        with self._lock:
            summary = self._summary
            read_at, checked_at = self._read_at, self._checked_at
        kind = library_kind(source, summary)
        read = self.library.read_state() if hasattr(self.library, "read_state") else {}
        return {
            "configured": True,
            "state": state,
            "message": message,
            "library": {
                "label": source.label,
                "address": address(source, kind),
                "kind": kind,
                "machine": source.machine,
                "copies": str(source.copies_dir),
                "expires": source.expires,
                "checkedAt": _ms(checked_at),
                "readAt": _ms(read_at),
                "copiesReadAt": _ms(read.get("fetched")),
            },
            "summary": summary,
            # A summary read earlier, shown with its time while the platform does not answer.
            "stale": summary is not None and state != "connected",
            "links": links(source, kind, summary),
        }
