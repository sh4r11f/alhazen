"""The AI providers the agent can talk to, and each one's wire format.

One table, ``PROVIDERS``, names what a provider is called, where its API lives, which models
to prefer, and how a request and its reply look. ``complete()`` turns a provider-neutral
conversation (a system prompt plus ``[{role: user|assistant, text}]``) into that provider's
request, sends it with ``urllib`` (the standard library's transport; no SDK, so
a rig or a laptop with plain alhazen installed needs nothing more) and returns the reply's
text. ``list_models()`` is the cheap request used to check a key when it is saved.

The decision this module hides is the shape of each provider's API. Adding a provider is one
entry in ``PROVIDERS`` with its two adapters; nothing else names a provider.
Generation can use a caller-configured gateway without changing the provider's wire format.
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlsplit

from alhazen.agent.attachments import Attachment
from alhazen.platform_client.errors import InvalidRequest, PlatformError

# How long a chat reply may take; experiment generation (a whole repository of files) longer.
CHAT_TIMEOUT = 60
GENERATION_TIMEOUT = 240
# A drafted or changed experiment is a whole repository of files: ask for up to this many output
# tokens where the model allows it (generation_budget), and allow at most this long for it.
GENERATION_TARGET_TOKENS = 64_000
GENERATION_TIMEOUT_MAX = 600
TEST_TIMEOUT = 20
# Replies larger than this are not a chat answer or an experiment; the bytes are not read.
MAX_REPLY_BYTES = 8 * 1024 * 1024


class ProviderError(PlatformError):
    """A provider refused or failed a request: its status and message, never the key.
    ``status`` is the HTTP status it answered with (0 when it could not be reached)."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Message:
    """One turn of a conversation as the agent sees it."""

    role: str  # "user" or "assistant"
    text: str
    images: tuple[Attachment, ...] = ()


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    # Why the model stopped, in the provider's own words ("end_turn", "stop", "max_tokens",
    # "refusal", ...), so a cut-off or refused answer can be said to be one.
    stop: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Provider:
    """One provider: its names, its API and its adapters."""

    id: str
    name: str
    key_hint: str  # what a key looks like, for the form
    models_url: str
    preferred: tuple[str, ...]  # the first of these the account can use is the default
    # (key, model, system, messages, max_tokens) -> (url, headers, body)
    build: Callable[[str, str, str, Sequence[Message], int], tuple[str, dict[str, str], Any]]
    # the decoded JSON reply -> Reply
    parse: Callable[[Any], Reply]
    # (key) -> (url, headers) of the models listing; (decoded JSON) -> model ids
    models_request: Callable[[str], tuple[str, dict[str, str]]]
    models_parse: Callable[[Any], list[str]]
    headers: dict[str, str] = field(default_factory=dict)
    # Server-sent events of a streamed reply -> Reply; None when the provider is not streamed.
    # complete() streams when ``stream_above`` output tokens are asked for (large outputs).
    stream_parse: Callable[[Iterator[tuple[str, str]]], Reply] | None = None
    stream_above: int = 0


def model_name(provider_id: str, model: Any) -> str:
    """``model`` as the tables and request paths here name it. Google's API also calls a
    model by its resource name, ``models/<name>``; both spellings mean the same model."""
    name = str(model or "").strip()
    return name.removeprefix("models/") if provider_id == "google" else name


def supports_images(provider_id: str, model: str) -> bool:
    """Conservative model-family capability, not a promise of upstream key access."""
    model = model_name(provider_id, model).lower()
    if provider_id == "anthropic":
        return model.startswith(
            (
                "claude-3",
                "claude-sonnet-4",
                "claude-opus-4",
                "claude-haiku-4",
                "claude-sonnet-5",
                "claude-opus-5",
            )
        )
    if provider_id == "google":
        return model.startswith(
            ("gemini-1.5-", "gemini-2.", "gemini-3.", "gemini-pro-vision")
        ) and not any(x in model for x in ("audio", "tts", "embedding"))
    if provider_id == "openai":
        return model.startswith(
            ("gpt-4o", "gpt-4.1", "gpt-4-turbo", "gpt-4-vision", "gpt-5", "gpt-6", "o3", "o4")
        ) or model in ("o1", "o1-2024-12-17")
    return False


def _image_parts(provider_id: str, message: Message) -> Any:
    if not message.images:
        return [{"text": message.text}] if provider_id == "google" else message.text
    parts: list[dict[str, Any]] = (
        [{"text": message.text}]
        if provider_id == "google"
        else [{"type": "text", "text": message.text}]
    )
    for image in message.images:
        encoded = base64.b64encode(image.image).decode("ascii")
        if provider_id == "anthropic":
            parts.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": image.image_mime, "data": encoded},
                }
            )
        elif provider_id == "openai":
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{image.image_mime};base64,{encoded}"},
                }
            )
        else:
            parts.append({"inlineData": {"mimeType": image.image_mime, "data": encoded}})
    return parts


# ---------------------------------------------------------------- Anthropic
ANTHROPIC_VERSION = "2023-06-01"


def _anthropic_build(
    key: str, model: str, system: str, messages: Sequence[Message], max_tokens: int
) -> tuple[str, dict[str, str], Any]:
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": m.role, "content": _image_parts("anthropic", m)} for m in messages],
    }
    if system:
        body["system"] = system
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    return "https://api.anthropic.com/v1/messages", headers, body


def _anthropic_parse(reply: Any) -> Reply:
    blocks = reply.get("content") if isinstance(reply, dict) else None
    if not isinstance(blocks, list):
        raise ProviderError("Anthropic answered without content blocks")
    text = "".join(
        b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
    )
    usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
    return Reply(
        text=text,
        model=str(reply.get("model", "")),
        stop=str(reply.get("stop_reason") or ""),
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
    )


def _anthropic_stream_parse(events: Iterator[tuple[str, str]]) -> Reply:
    """A streamed Messages reply: text from ``content_block_delta`` text deltas, the model and
    input usage from ``message_start``, the stop reason and output usage from
    ``message_delta``. An ``error`` event, a malformed event or a stream that ends before
    ``message_stop`` is a ProviderError (a cut-off answer is never passed off as complete)."""
    text: list[str] = []
    model, stop, input_tokens, output_tokens, finished = "", "", 0, 0, False

    def obj(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    for event, data in events:
        if event == "ping" or not data:
            continue
        try:
            payload = json.loads(data)
        except ValueError:
            raise ProviderError("Anthropic sent a malformed stream event") from None
        if not isinstance(payload, dict):
            raise ProviderError("Anthropic sent a malformed stream event")
        kind = str(payload.get("type") or event)
        if kind == "error":
            err = obj(payload.get("error"))
            detail = ": ".join(str(x) for x in (err.get("type"), err.get("message")) if x)
            raise ProviderError(
                "Anthropic's answer stream failed" + (f" ({detail})" if detail else "")
            )
        if kind == "message_start":
            message = obj(payload.get("message"))
            model = str(message.get("model") or model)
            usage = obj(message.get("usage"))
            input_tokens = int(usage.get("input_tokens") or input_tokens)
            output_tokens = int(usage.get("output_tokens") or output_tokens)
        elif kind == "content_block_start":
            block = payload.get("content_block")
            if isinstance(block, dict) and block.get("type") == "text":
                text.append(str(block.get("text") or ""))
        elif kind == "content_block_delta":
            delta = payload.get("delta")
            if isinstance(delta, dict) and delta.get("type") == "text_delta":
                text.append(str(delta.get("text") or ""))
        elif kind == "message_delta":
            delta = obj(payload.get("delta"))
            stop = str(delta.get("stop_reason") or stop)
            usage = obj(payload.get("usage"))
            # Anthropic reports output usage as a running total.
            output_tokens = int(usage.get("output_tokens") or output_tokens)
            input_tokens = int(usage.get("input_tokens") or input_tokens)
        elif kind == "message_stop":
            finished = True
            break
    if not finished:
        raise ProviderError("Anthropic's answer stream ended before the message was complete")
    return Reply("".join(text), model, stop, input_tokens, output_tokens)


def _anthropic_models(key: str) -> tuple[str, dict[str, str]]:
    return (
        "https://api.anthropic.com/v1/models?limit=100",
        {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
    )


def _anthropic_models_parse(reply: Any) -> list[str]:
    data = reply.get("data") if isinstance(reply, dict) else None
    return [str(m["id"]) for m in data or [] if isinstance(m, dict) and m.get("id")]


# ---------------------------------------------------------------- OpenAI
def _openai_build(
    key: str, model: str, system: str, messages: Sequence[Message], max_tokens: int
) -> tuple[str, dict[str, str], Any]:
    turns: list[dict[str, Any]] = []
    if system:
        turns.append({"role": "system", "content": system})
    turns += [{"role": m.role, "content": _image_parts("openai", m)} for m in messages]
    body = {"model": model, "messages": turns, "max_completion_tokens": max_tokens}
    return (
        "https://api.openai.com/v1/chat/completions",
        {"Authorization": f"Bearer {key}"},
        body,
    )


def _openai_parse(reply: Any) -> Reply:
    choices = reply.get("choices") if isinstance(reply, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError("OpenAI answered without a choice")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):  # some models answer with parts
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
    return Reply(
        text=str(content or ""),
        model=str(reply.get("model", "")),
        stop=str(choices[0].get("finish_reason") or ""),
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
    )


def _openai_models(key: str) -> tuple[str, dict[str, str]]:
    return "https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}


def _openai_models_parse(reply: Any) -> list[str]:
    data = reply.get("data") if isinstance(reply, dict) else None
    ids = [str(m["id"]) for m in data or [] if isinstance(m, dict) and m.get("id")]
    # The listing names every model the key can use (audio, image, embeddings, ...); only
    # the chat models are of use here.
    return [
        m
        for m in ids
        if m.startswith(("gpt-", "o1", "o3", "o4"))
        and "realtime" not in m
        and "audio" not in m
        and "image" not in m
        and "transcribe" not in m
        and "tts" not in m
    ]


# ---------------------------------------------------------------- Google
GOOGLE_BASE = "https://generativelanguage.googleapis.com/v1beta"


def _google_build(
    key: str, model: str, system: str, messages: Sequence[Message], max_tokens: int
) -> tuple[str, dict[str, str], Any]:
    body: dict[str, Any] = {
        "contents": [
            {"role": "user" if m.role == "user" else "model", "parts": _image_parts("google", m)}
            for m in messages
        ],
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    name = model_name("google", model)
    return f"{GOOGLE_BASE}/models/{name}:generateContent", {"x-goog-api-key": key}, body


def _google_parse(reply: Any) -> Reply:
    candidates = reply.get("candidates") if isinstance(reply, dict) else None
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        feedback = reply.get("promptFeedback") if isinstance(reply, dict) else None
        reason = (feedback or {}).get("blockReason") if isinstance(feedback, dict) else None
        raise ProviderError(
            "Google answered without a candidate"
            + (f" (the prompt was blocked: {reason})" if reason else "")
        )
    first = candidates[0]
    parts = (
        ((first.get("content") or {}).get("parts"))
        if isinstance(first.get("content"), dict)
        else None
    )
    text = "".join(p.get("text", "") for p in parts or [] if isinstance(p, dict))
    usage = reply.get("usageMetadata") if isinstance(reply.get("usageMetadata"), dict) else {}
    return Reply(
        text=text,
        model=str(reply.get("modelVersion", "")),
        stop=str(first.get("finishReason") or ""),
        input_tokens=int(usage.get("promptTokenCount") or 0),
        output_tokens=int(usage.get("candidatesTokenCount") or 0),
    )


def _google_models(key: str) -> tuple[str, dict[str, str]]:
    return f"{GOOGLE_BASE}/models?pageSize=200", {"x-goog-api-key": key}


def _google_models_parse(reply: Any) -> list[str]:
    models = reply.get("models") if isinstance(reply, dict) else None
    out = []
    for m in models or []:
        if not isinstance(m, dict) or "generateContent" not in (
            m.get("supportedGenerationMethods") or []
        ):
            continue
        name = str(m.get("name", ""))
        out.append(name.removeprefix("models/"))
    return out


PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider(
        id="anthropic",
        name="Anthropic",
        key_hint="sk-ant-...",
        models_url="https://console.anthropic.com/settings/keys",
        preferred=(
            "claude-opus-5-5",
            "claude-sonnet-5-5",
            "claude-opus-5",
            "claude-sonnet-5",
            "claude-opus-4-8",
            "claude-sonnet-4-6",
        ),
        build=_anthropic_build,
        parse=_anthropic_parse,
        models_request=_anthropic_models,
        models_parse=_anthropic_models_parse,
        stream_parse=_anthropic_stream_parse,
        # Anthropic refuses long non-streaming requests; generation always streams.
        stream_above=8_192,
    ),
    "openai": Provider(
        id="openai",
        name="OpenAI",
        key_hint="sk-...",
        models_url="https://platform.openai.com/api-keys",
        preferred=("gpt-5", "gpt-5-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-4o"),
        build=_openai_build,
        parse=_openai_parse,
        models_request=_openai_models,
        models_parse=_openai_models_parse,
    ),
    "google": Provider(
        id="google",
        name="Google",
        key_hint="AIza...",
        models_url="https://aistudio.google.com/apikey",
        preferred=("gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash"),
        build=_google_build,
        parse=_google_parse,
        models_request=_google_models,
        models_parse=_google_models_parse,
    ),
}


def provider(provider_id: Any) -> Provider:
    """The provider ``provider_id`` names, or InvalidRequest naming the known ones."""
    found = PROVIDERS.get(str(provider_id or ""))
    if found is None:
        raise InvalidRequest("Unknown AI provider; choose one of " + ", ".join(sorted(PROVIDERS)))
    return found


def describe() -> list[dict[str, Any]]:
    """What a caller choosing a provider is shown: ``[{id, name, keyHint, keysUrl, preferred}]``."""
    return [
        {
            "id": p.id,
            "name": p.name,
            "keyHint": p.key_hint,
            "keysUrl": p.models_url,
            "preferred": list(p.preferred),
            "imageTypes": ["image/png", "image/jpeg", "image/webp", "image/gif"],
        }
        for p in PROVIDERS.values()
    ]


def default_model(provider_id: str, available: Sequence[str]) -> str:
    """The model to use by default: the first preferred one the account can use, else the
    first the account lists, else the first preferred one (the listing may be empty when
    the provider does not list models for that key)."""
    p = provider(provider_id)
    for name in p.preferred:
        if name in available:
            return name
    if available:
        return str(available[0])
    return p.preferred[0]


# Synchronous output-token ceilings per model family, first match wins (checked against the
# providers' model pages on 2026-11-02. A family not
# listed gets the provider's fallback, a value every current model of that provider accepts.
_OUTPUT_LIMITS: dict[str, tuple[tuple[str, int], ...]] = {
    "anthropic": (
        (r"claude-3-5-(haiku|sonnet)", 8_192),
        (r"claude-3-7-sonnet", 64_000),
        (r"claude-3-", 4_096),
        (r"claude-opus-4-5", 64_000),
        (r"claude-opus-4-[6-9]", 128_000),
        (r"claude-opus-4", 32_000),  # Opus 4 and 4.1 (claude-opus-4-0, -4-1, dated ids)
        (r"claude-(sonnet|haiku)-4", 64_000),
        (r"claude-[a-z]+-([5-9]|[1-9][0-9])(-|$)", 128_000),
    ),
    "openai": (
        (r"gpt-5(\.\d+)?-chat", 16_384),
        (r"gpt-(5|6)", 128_000),
        (r"gpt-4\.1", 32_768),
        (r"gpt-4o", 16_384),
        (r"gpt-4", 4_096),
        (r"o1-mini", 65_536),
        (r"o(1|3|4)", 100_000),
    ),
    "google": (
        (r"gemini-.*(image|tts|audio|live)", 8_192),
        (r"gemini-(2\.5|3|4)", 65_536),
        (r"gemini-(1\.5|2\.0)", 8_192),
    ),
}
_OUTPUT_FALLBACK = {"anthropic": 8_192, "openai": 16_384, "google": 8_192}


def max_output_tokens(provider_id: str, model: str) -> int:
    """The most output tokens ``model`` at ``provider_id`` may be asked for in one request, as
    far as this table knows; the provider's safe fallback for a model it does not know."""
    provider(provider_id)
    name = model_name(provider_id, model).lower()
    for pattern, limit in _OUTPUT_LIMITS.get(provider_id, ()):
        if re.match(pattern, name):
            return limit
    return _OUTPUT_FALLBACK.get(provider_id, 8_192)


def generation_budget(provider_id: str, model: str) -> tuple[int, int]:
    """(max_tokens, timeout in seconds) for drafting or changing a whole experiment with
    ``model``: up to GENERATION_TARGET_TOKENS where the model allows them, never more than it
    accepts, and time to write them (at least GENERATION_TIMEOUT, at most
    GENERATION_TIMEOUT_MAX). The support chat and key checks keep their own budgets."""
    tokens = min(GENERATION_TARGET_TOKENS, max_output_tokens(provider_id, model))
    timeout = min(GENERATION_TIMEOUT_MAX, max(GENERATION_TIMEOUT, 60 + tokens // 120))
    return tokens, timeout


# A urlopen-shaped callable; tests pass their own, so no provider is reached.
Opener = Callable[..., Any]
Headers = Mapping[str, str] | Callable[[], Mapping[str, str]]

_CONTENT_TYPE = re.compile(
    r"(?:application|audio|example|font|haptics|image|message|model|multipart|text|video)"
    r"/[a-z0-9!#$&^_.+*-]+(?:\s*;.*)?",
    re.IGNORECASE,
)


def _possible_credential(value: str) -> bool:
    return (
        len(value) >= 16
        and value not in (ANTHROPIC_VERSION, "alhazen")
        and not _CONTENT_TYPE.fullmatch(value.strip())
    )


class RequestSecrets:
    """Redact endpoint and header values, including headers from earlier requests."""

    def __init__(self, base_url: str | None = None, *, key: str = "") -> None:
        self._values = {key} if key else set()
        if base_url:
            self._values.update(value for value in (base_url, base_url.rstrip("/")) if value)
            try:
                path = urlsplit(base_url).path
            except ValueError:
                return
            path = path.rstrip("/")
            if path:
                self._values.update((path, unquote(path)))
                for segment in path.split("/"):
                    self._values.update(
                        value
                        for value in (segment, unquote(segment))
                        if _possible_credential(value)
                    )

    def add_headers(self, values: Mapping[str, str]) -> None:
        self._values.update(value for value in values.values() if _possible_credential(value))

    def text(self, text: str) -> str:
        if not self._values:
            return text
        pattern = "|".join(re.escape(v) for v in sorted(self._values, key=len, reverse=True))
        return re.sub(pattern, "[redacted]", text)


def _endpoint(url: str, base_url: str) -> str:
    try:
        base = urlsplit(base_url)
        valid = (
            base.scheme in ("http", "https")
            and base.hostname
            and "?" not in base_url
            and "#" not in base_url
        )
    except ValueError:
        valid = False
    if not valid:
        raise InvalidRequest(
            "The provider base URL must be an HTTP(S) URL without query or fragment"
        )
    upstream = urlsplit(url)
    return base_url.rstrip("/") + upstream.path + (f"?{upstream.query}" if upstream.query else "")


def _read_chunk(response: Any, size: int, *, deadline: float, what: str) -> bytes:
    """One network read, bounded by the remaining whole-request time, not an idle timer.

    urllib responses expose their socket through fp.raw._sock. read1 performs at most
    one underlying read; read(n) can otherwise keep waiting while a server trickles bytes.
    In-memory test responses may expose only read and need no socket timeout.
    """
    left = deadline - time.monotonic()
    if left <= 0:
        raise ProviderError(f"{what} did not finish its answer in time")
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is not None:
        sock.settimeout(left)
    read = getattr(response, "read1", None) or response.read
    chunk = read(size)
    if time.monotonic() > deadline:
        raise ProviderError(f"{what} did not finish its answer in time")
    return chunk


def _call(
    url: str,
    headers: dict[str, str],
    body: Any,
    *,
    timeout: float,
    opener: Opener | None,
    what: str,
) -> Any:
    """One request to a provider, decoded as JSON. A refusal becomes a ProviderError with
    the provider's message; the key is never part of any message."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "alhazen",
            **headers,
        },
        method="POST" if body is not None else "GET",
    )
    opener = opener or urllib.request.urlopen
    deadline = time.monotonic() + timeout
    try:
        with opener(request, timeout=timeout) as response:
            chunks: list[bytes] = []
            total = 0
            # urlopen returns HTTPResponse with read1; a legacy custom opener may only
            # implement a one-shot read(n), which keeps the original extension contract.
            once = not callable(getattr(response, "read1", None))
            while total <= MAX_REPLY_BYTES:
                chunk = _read_chunk(
                    response,
                    MAX_REPLY_BYTES + 1 if once else min(64 * 1024, MAX_REPLY_BYTES + 1 - total),
                    deadline=deadline,
                    what=what,
                )
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if once:
                    break
            raw = b"".join(chunks)
    except urllib.error.HTTPError as error:
        raise ProviderError(_refusal(what, error), error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise ProviderError(f"{what} could not be reached: {reason}") from None
    if len(raw) > MAX_REPLY_BYTES:
        raise ProviderError(f"{what} answered with more than {MAX_REPLY_BYTES // (1024 * 1024)} MB")
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as error:
        raise ProviderError(f"{what} did not answer with JSON") from error


def _refusal(what: str, error: urllib.error.HTTPError) -> str:
    detail = ""
    try:
        body = json.loads(error.read(64 * 1024))
        got = body.get("error") if isinstance(body, dict) else None
        if isinstance(got, dict):
            detail = str(got.get("message") or got.get("status") or "")
        elif got:
            detail = str(got)
    except (ValueError, OSError, AttributeError, TypeError):
        detail = ""
    if error.code in (401, 403):
        return f"{what} refused the API key ({error.code}{': ' + detail if detail else ''})"
    if error.code == 429:
        return (
            f"{what} is rate-limiting this key (429{': ' + detail if detail else ''}); "
            "try again in a moment"
        )
    return f"{what} answered {error.code}{': ' + detail if detail else ''}"


def _sse_events(response: Any, *, what: str, deadline: float) -> Iterator[tuple[str, str]]:
    """``(event, data)`` of a ``text/event-stream`` body, read in bounded chunks: at most
    MAX_REPLY_BYTES in all and no later than ``deadline`` (time.monotonic)."""
    buffer = b""
    total = 0
    event, data = "", list[str]()
    while True:
        if time.monotonic() > deadline:
            raise ProviderError(f"{what} did not finish its answer in time")
        chunk = _read_chunk(response, 64 * 1024, deadline=deadline, what=what)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_REPLY_BYTES:
            raise ProviderError(
                f"{what} answered with more than {MAX_REPLY_BYTES // (1024 * 1024)} MB"
            )
        buffer += chunk
        *lines, buffer = buffer.split(b"\n")
        for raw in lines:
            line = raw.rstrip(b"\r").decode("utf-8", "replace")
            if not line:
                if data or event:
                    yield event, "\n".join(data)
                event, data = "", list[str]()
            elif line.startswith(":"):
                continue
            else:
                name, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if name == "event":
                    event = value
                elif name == "data":
                    data.append(value)
    tail = buffer.rstrip(b"\r").decode("utf-8", "replace")
    if tail.startswith("data:"):
        data.append(tail[5:].lstrip(" "))
    if data or event:
        yield event, "\n".join(data)


def _stream(
    url: str,
    headers: dict[str, str],
    body: Any,
    parse: Callable[[Iterator[tuple[str, str]]], Reply],
    *,
    timeout: float,
    opener: Opener | None,
    what: str,
) -> Reply:
    """One streamed request: the same refusals as _call, then the events parsed while they
    arrive. ``timeout`` bounds each read and the whole answer."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": "alhazen",
            **headers,
        },
        method="POST",
    )
    opener = opener or urllib.request.urlopen
    deadline = time.monotonic() + timeout
    try:
        with opener(request, timeout=timeout) as response:
            return parse(_sse_events(response, what=what, deadline=deadline))
    except urllib.error.HTTPError as error:
        raise ProviderError(_refusal(what, error), error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise ProviderError(f"{what} could not be reached: {reason}") from None


def complete(
    provider_id: str,
    key: str,
    model: str,
    system: str,
    messages: Sequence[Message],
    *,
    max_tokens: int,
    timeout: float = CHAT_TIMEOUT,
    opener: Opener | None = None,
    base_url: str | None = None,
    headers: Headers | None = None,
    _secrets: RequestSecrets | None = None,
) -> Reply:
    """One completion from ``provider_id`` with ``key``."""
    p = provider(provider_id)
    if not messages or messages[0].role != "user":
        raise InvalidRequest("A conversation starts with a message from the person")
    if not supports_images(provider_id, model):
        messages = [Message(m.role, m.text) for m in messages]
    url, request_headers, body = p.build(key, model, system, messages, max_tokens)
    if base_url:
        url = _endpoint(url, base_url)
    secrets = _secrets if _secrets is not None else RequestSecrets(base_url, key=key)
    if headers is not None:
        try:
            extra = dict(headers() if callable(headers) else headers)
            if any(not isinstance(k, str) or not isinstance(v, str) for k, v in extra.items()):
                raise TypeError
        except Exception:
            raise ProviderError("Could not prepare the custom provider headers") from None
        secrets.add_headers(extra)
        request_headers = {
            name.lower(): value for name, value in (*request_headers.items(), *extra.items())
        }
    try:
        if p.stream_parse is not None and max_tokens > p.stream_above:
            body = {**body, "stream": True}
            reply = _stream(
                url,
                request_headers,
                body,
                p.stream_parse,
                timeout=timeout,
                opener=opener,
                what=p.name,
            )
        else:
            reply = p.parse(
                _call(url, request_headers, body, timeout=timeout, opener=opener, what=p.name)
            )
    except ProviderError as error:
        raise ProviderError(secrets.text(str(error)), error.status) from None
    except (ValueError, TypeError, http.client.HTTPException) as error:
        raise ProviderError(secrets.text(f"{p.name} request failed: {error}")) from None
    return (
        reply
        if reply.model
        else Reply(reply.text, model, reply.stop, reply.input_tokens, reply.output_tokens)
    )


def list_models(
    provider_id: str, key: str, *, timeout: float = TEST_TIMEOUT, opener: Opener | None = None
) -> list[str]:
    """The models ``key`` may use at ``provider_id``: the request that checks a key."""
    p = provider(provider_id)
    url, headers = p.models_request(key)
    return p.models_parse(_call(url, headers, None, timeout=timeout, opener=opener, what=p.name))
