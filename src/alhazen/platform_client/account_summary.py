"""What a rig's dashboard shows of its owner's account (``GET /api/account/summary``).

The dashboard's Account page is read-only: it shows who the account is, which machine this
is to the account, and what the account holds, by name. Every change is made on the
platform's own pages. This module builds that answer from the platform's stores and keeps
to an explicit list of fields, so no secret (a password, a key, a token or any part of one)
can reach it, whatever the stores add later.

Only a machine of the owner asks for it (its machine token, or the local platform's own
token); a browser reads the Account page instead (webapp.py).
"""

from __future__ import annotations

from typing import Any

from alhazen.platform_client import access as access_rules

SCHEMA = 1
# The Account page sections a dashboard links to (?ehv=account&ehtab=<section>).
SECTIONS = ("profile", "ai", "github", "servers")


def _text(value: Any, limit: int = 200) -> str | None:
    return str(value)[:limit] if isinstance(value, str) and value else None


def _stamp(value: Any) -> int | None:
    """A time in milliseconds. Some stores keep seconds (accounts, GitHub tokens): a value
    before 1973 in milliseconds is read as seconds."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return None
    return int(value * 1000) if value < 1e11 else int(value)


def profile(raw: dict[str, Any], *, role: str | None) -> dict[str, Any]:
    """The account's identity: uid, username, name, email, affiliation, created, role."""
    return {
        "uid": _text(raw.get("uid")),
        "username": _text(raw.get("username")),
        "name": _text(raw.get("name")),
        "email": _text(raw.get("email")),
        "affiliation": _text(raw.get("affiliation")),
        "created": _stamp(raw.get("created")) or None,
        "role": role,
    }


def machine(described: Any) -> dict[str, Any] | None:
    """This machine as the account knows it: its id and name, and its token's name and times
    (never the token)."""
    if not isinstance(described, dict):
        return None
    raw = described.get("token")
    token: dict[str, Any] = raw if isinstance(raw, dict) else {}
    return {
        "id": _text(described.get("id")),
        "name": _text(described.get("name")),
        "created": _stamp(described.get("created")),
        "token": {
            "name": _text(token.get("name")),
            "created": _stamp(token.get("created")),
            "lastUsed": _stamp(token.get("lastUsed")),
        },
    }


def upload_servers(listed: dict[str, Any] | None) -> dict[str, Any]:
    """Names, protocols and hosts; never a credential (``listed`` is read without them)."""
    if not isinstance(listed, dict):
        return {"kept": False, "servers": [], "default": None}
    default = listed.get("default")
    servers = []
    for s in listed.get("servers") or []:
        if not isinstance(s, dict) or s.get("deleted"):
            continue
        servers.append(
            {
                "name": _text(s.get("name"), 80),
                "protocol": _text(s.get("protocol"), 20),
                "host": _text(s.get("host"), 255),
                "default": s.get("id") == default,
            }
        )
    return {"kept": True, "servers": servers}


def ai_providers(rows: list[dict[str, Any]] | None, default: str | None) -> dict[str, Any]:
    """The providers a key is saved for and the model each uses; never the key or its tail."""
    if rows is None:
        return {"kept": False, "providers": []}
    return {
        "kept": True,
        "providers": [
            {
                "provider": _text(r.get("provider"), 40),
                "model": _text(r.get("model"), 120),
                "default": r.get("provider") == default,
            }
            for r in rows
            if isinstance(r, dict)
        ],
    }


def github_tokens(rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    """What each saved token is for (an owner, or owner/repository); never the token."""
    if rows is None:
        return {"kept": False, "tokens": []}
    return {
        "kept": True,
        "tokens": [
            {"repo": _text(r.get("repo"), 200), "updated": _stamp(r.get("updated"))}
            for r in rows
            if isinstance(r, dict)
        ],
    }


def rig_configs(records: list[dict[str, Any]] | None) -> dict[str, Any]:
    if records is None:
        return {"kept": False, "machines": 0, "configs": 0}
    configs = sum(len(r.get("configs") or {}) for r in records if isinstance(r, dict))
    return {"kept": True, "machines": len(records), "configs": configs}


def listings(own: dict[str, Any] | None) -> dict[str, int]:
    """How many experiments the account lists, by who may see them."""
    counts = {"total": 0, "public": 0, "people": 0, "private": 0}
    for listing in (own or {}).values():
        if not isinstance(listing, dict):
            continue
        counts["total"] += 1
        seen = access_rules.of(listing).get("visibility")
        if seen in counts:
            counts[seen] += 1
    return counts


def summary(
    *,
    host: str,
    account: dict[str, Any],
    this_machine: dict[str, Any] | None,
    servers: dict[str, Any],
    ai: dict[str, Any],
    tokens: dict[str, Any],
    rigs: dict[str, Any],
    copies: int,
    listed: dict[str, int],
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "host": host,
        "account": account,
        "machine": this_machine,
        "uploadServers": servers,
        "ai": ai,
        "githubTokens": tokens,
        "rigConfigs": rigs,
        "copies": int(copies),
        "listings": listed,
        "sections": list(SECTIONS),
    }


# ---------------------------------------------------------------------- the dashboard side
HOSTS = ("server", "local", "mana")
_MANA_PAGES = ("https://www.mana.space/", "https://mana.space/", "https://staging.mana.space/")


def _count(value: Any) -> int:
    return (
        int(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
    )


def _rows(value: Any, limit: int = 200) -> list[dict[str, Any]]:
    return [r for r in value[:limit] if isinstance(r, dict)] if isinstance(value, list) else []


def clean(raw: Any) -> dict[str, Any]:
    """A summary as a dashboard keeps and shows it: the same fields again, rebuilt one by one
    from what the platform sent, so a platform that sends more (an older or a foreign one)
    still puts nothing else on the page."""
    raw = raw if isinstance(raw, dict) else {}
    account = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    servers = raw.get("uploadServers") if isinstance(raw.get("uploadServers"), dict) else {}
    ai = raw.get("ai") if isinstance(raw.get("ai"), dict) else {}
    tokens = raw.get("githubTokens") if isinstance(raw.get("githubTokens"), dict) else {}
    rigs = raw.get("rigConfigs") if isinstance(raw.get("rigConfigs"), dict) else {}
    listed = raw.get("listings") if isinstance(raw.get("listings"), dict) else {}
    page = raw.get("accountPage")
    out = {
        "schema": SCHEMA,
        "host": raw.get("host") if raw.get("host") in HOSTS else "server",
        "account": profile(account, role=_text(account.get("role"), 80)),
        "machine": machine(raw.get("machine")),
        "uploadServers": {
            "kept": servers.get("kept") is True,
            "servers": [
                {
                    "name": _text(s.get("name"), 80),
                    "protocol": _text(s.get("protocol"), 20),
                    "host": _text(s.get("host"), 255),
                    "default": s.get("default") is True,
                }
                for s in _rows(servers.get("servers"))
            ],
        },
        "ai": {
            "kept": ai.get("kept") is True,
            "providers": [
                {
                    "provider": _text(r.get("provider"), 40),
                    "model": _text(r.get("model"), 120),
                    "default": r.get("default") is True,
                }
                for r in _rows(ai.get("providers"))
            ],
        },
        "githubTokens": {
            "kept": tokens.get("kept") is True,
            "tokens": [
                {"repo": _text(r.get("repo"), 200), "updated": _stamp(r.get("updated"))}
                for r in _rows(tokens.get("tokens"))
            ],
        },
        "rigConfigs": {
            "kept": rigs.get("kept") is True,
            "machines": _count(rigs.get("machines")),
            "configs": _count(rigs.get("configs")),
        },
        "copies": _count(raw.get("copies")),
        "listings": {k: _count(listed.get(k)) for k in ("total", "public", "people", "private")},
    }
    if (
        out["host"] == "mana"
        and isinstance(page, str)
        and len(page) <= 400
        and page.startswith(_MANA_PAGES)
        and not any(c in page for c in "\"'<> ")
    ):
        out["accountPage"] = page
    return out
