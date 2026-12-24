"""Generation budgets per model and Anthropic's streamed replies. No provider is reached:
every request goes to a stub opener that answers with scripted bytes."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import pytest

from alhazen.agent import providers
from alhazen.agent.providers import Message, ProviderError

KEY = "sk-ant-secret-key"


def sse(*events: tuple[str, Any]) -> bytes:
    out = b""
    for name, data in events:
        out += f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()
    return out


def full_stream(stop: str = "end_turn") -> list[tuple[str, Any]]:
    return [
        (
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 1234, "output_tokens": 1},
                },
            },
        ),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        ("ping", {"type": "ping"}),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": '{"files": '},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "{}}"},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop},
                "usage": {"output_tokens": 64000},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]


class Chunked:
    """A response that hands its bytes over in small pieces, splitting lines and events."""

    def __init__(self, body: bytes, size: int = 7):
        self.body, self.size, self.at = body, size, 0

    def read(self, n: int = -1) -> bytes:
        piece = self.body[self.at : self.at + min(self.size, n if n > 0 else self.size)]
        self.at += len(piece)
        return piece

    def __enter__(self) -> Chunked:
        return self

    def __exit__(self, *a: Any) -> None:
        return None


class Opener:
    def __init__(self, response: Any):
        self.response = response
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: float) -> Any:
        self.requests.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_a_gateway_stream_error_cannot_echo_transport_secrets():
    marker, token = "private-stream-path", "private-stream-header"
    base = f"https://gateway.example/{marker}/"
    events = sse(("error", {"type": "error", "error": {"message": f"{base} {marker} {token}"}}))
    opener = Opener(Chunked(events))
    with pytest.raises(ProviderError, match="answer stream failed") as failed:
        providers.complete(
            "anthropic",
            KEY,
            "claude-opus-5-5",
            "",
            [Message("user", "x")],
            max_tokens=64_000,
            opener=opener,
            base_url=base,
            headers={"X-Gateway": token},
        )
    assert marker not in str(failed.value) and token not in str(failed.value)


def generate(opener: Opener, max_tokens: int = 64000) -> providers.Reply:
    return providers.complete(
        "anthropic",
        KEY,
        "claude-opus-5-5",
        "sys",
        [Message("user", "draft it")],
        max_tokens=max_tokens,
        timeout=600,
        opener=opener,
    )


class TestBudget:
    @pytest.mark.parametrize(
        "provider,model,tokens",
        [
            ("anthropic", "claude-opus-5-5", 64000),
            ("anthropic", "claude-sonnet-5-5", 64000),
            ("anthropic", "claude-haiku-5-5", 64000),
            ("anthropic", "claude-fable-5-1", 64000),
            ("anthropic", "claude-opus-5", 64000),
            ("anthropic", "claude-opus-4-8", 64000),
            ("anthropic", "claude-opus-4-5", 64000),
            ("anthropic", "claude-opus-4-1", 32000),
            ("anthropic", "claude-opus-4-20250514", 32000),
            ("anthropic", "claude-sonnet-4-5", 64000),
            ("anthropic", "claude-sonnet-4-20250514", 64000),
            ("anthropic", "claude-3-7-sonnet-latest", 64000),
            ("anthropic", "claude-3-5-sonnet-20241022", 8192),
            ("anthropic", "claude-3-haiku-20240307", 4096),
            ("openai", "gpt-5", 64000),
            ("openai", "gpt-6.1-sol", 64000),
            ("openai", "gpt-5-chat-latest", 16384),
            ("openai", "gpt-4.1", 32768),
            ("openai", "gpt-4.1-mini", 32768),
            ("openai", "gpt-4o", 16384),
            ("openai", "o3", 64000),
            ("google", "gemini-2.5-pro", 64000),
            ("google", "models/gemini-3.8-flash", 64000),
            ("google", "gemini-2.0-flash", 8192),
            ("google", "gemini-2.5-flash-image", 8192),
        ],
    )
    def test_known_models_get_a_whole_project_where_they_allow_it(self, provider, model, tokens):
        got, timeout = providers.generation_budget(provider, model)
        assert got == tokens and got <= providers.max_output_tokens(provider, model)
        assert providers.GENERATION_TIMEOUT <= timeout <= providers.GENERATION_TIMEOUT_MAX

    def test_unknown_models_get_a_value_every_model_of_the_provider_accepts(self):
        assert providers.generation_budget("anthropic", "claude-mystery") == (8192, 240)
        assert providers.generation_budget("openai", "custom-model")[0] == 16384
        assert providers.generation_budget("google", "")[0] == 8192
        with pytest.raises(Exception, match="Unknown AI provider"):
            providers.generation_budget("nope", "x")

    def test_timeouts_grow_with_the_budget_and_stay_bounded(self):
        assert providers.generation_budget("anthropic", "claude-opus-5-5")[1] == 593
        assert providers.generation_budget("openai", "gpt-4.1")[1] == 333
        assert providers.CHAT_TIMEOUT == 60 and providers.TEST_TIMEOUT == 20


class TestAnthropicStream:
    def test_large_generation_streams_and_assembles_text_stop_and_usage(self):
        opener = Opener(Chunked(sse(*full_stream("max_tokens"))))
        reply = generate(opener)
        assert reply.text == '{"files": {}}'
        assert (reply.model, reply.stop, reply.input_tokens, reply.output_tokens) == (
            "claude-opus-5-5",
            "max_tokens",
            1234,
            64000,
        )
        request, timeout = opener.requests[0]
        body = json.loads(request.data)
        assert body["stream"] is True and body["max_tokens"] == 64000 and timeout == 600
        assert request.get_header("Accept") == "text/event-stream"
        assert len(opener.requests) == 1  # no retries, no hidden calls

    def test_crlf_lines_multi_line_data_and_comments_parse(self):
        raw = sse(*full_stream()).replace(b"\n", b"\r\n")
        raw = b": keep-alive\r\n\r\n" + raw
        assert generate(Opener(Chunked(raw, 3))).text == '{"files": {}}'

    def test_small_requests_and_chat_stay_unstreamed(self):
        class Plain:
            def read(self, n: int = -1) -> bytes:
                return json.dumps(
                    {"content": [{"type": "text", "text": "hi"}], "model": "claude-opus-5-5"}
                ).encode()

            def __enter__(self):  # type: ignore[no-untyped-def]
                return self

            def __exit__(self, *a: Any) -> None:
                return None

        opener = Opener(Plain())
        reply = generate(opener, max_tokens=2048)
        assert reply.text == "hi" and "stream" not in json.loads(opener.requests[0][0].data)

    def test_stream_error_event_is_a_provider_error_without_the_key(self):
        raw = sse(
            full_stream()[0],
            (
                "error",
                {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
            ),
        )
        with pytest.raises(ProviderError, match="overloaded_error: Overloaded") as caught:
            generate(Opener(Chunked(raw)))
        assert KEY not in str(caught.value)

    def test_a_stream_that_stops_early_is_not_a_complete_answer(self):
        raw = sse(*full_stream()[:5])
        with pytest.raises(ProviderError, match="ended before the message was complete"):
            generate(Opener(Chunked(raw)))
        with pytest.raises(ProviderError, match="ended before"):
            generate(Opener(Chunked(b"")))

    def test_malformed_events_and_oversized_streams_are_refused(self, monkeypatch):
        with pytest.raises(ProviderError, match="malformed"):
            generate(Opener(Chunked(b"event: message_start\ndata: {nope\n\n")))
        monkeypatch.setattr(providers, "MAX_REPLY_BYTES", 40)
        with pytest.raises(ProviderError, match="more than"):
            generate(Opener(Chunked(sse(*full_stream()), 64)))

    def test_refusals_and_unreachable_hosts_keep_their_messages(self):
        refused = urllib.error.HTTPError(
            "https://x", 401, "no", {}, io.BytesIO(b'{"error": {"message": "bad key"}}')
        )
        with pytest.raises(ProviderError, match="refused the API key") as caught:
            generate(Opener(refused))
        assert caught.value.status == 401 and KEY not in str(caught.value)
        with pytest.raises(ProviderError, match="could not be reached"):
            generate(Opener(urllib.error.URLError("down")))

    def test_a_stream_past_its_deadline_is_stopped(self, monkeypatch):
        clock = iter([0.0, 0.0, 999.0, 999.0, 999.0])
        monkeypatch.setattr(providers.time, "monotonic", lambda: next(clock))
        with pytest.raises(ProviderError, match="in time"):
            generate(Opener(Chunked(sse(*full_stream()), 5)))
