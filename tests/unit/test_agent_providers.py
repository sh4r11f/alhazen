"""The agent's providers, prompts and result checks (alhazen.agent.providers, prompts,
checks): each provider's wire format, what the prompts carry, and the bounds of an answer.
No provider is ever reached: every request goes through a fake opener."""

from __future__ import annotations

import json
import urllib.error

import pytest
from tests.unit.agent_support import FakeOpener, http_error

from alhazen.agent import checks, prompts, providers
from alhazen.agent.providers import Message, ProviderError
from alhazen.platform_client.errors import InvalidRequest


class TestProviders:
    @pytest.mark.parametrize(
        ("provider", "path", "body"),
        [
            ("anthropic", "/v1/messages", {"content": [{"type": "text", "text": "ok"}]}),
            (
                "openai",
                "/v1/chat/completions",
                {"choices": [{"message": {"content": "ok"}}]},
            ),
            (
                "google",
                "/v1beta/models/m:generateContent",
                {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
            ),
        ],
    )
    def test_each_provider_keeps_its_path_on_a_custom_endpoint(self, provider, path, body):
        base = "https://gateway.example/route/"
        url = base.rstrip("/") + path
        opener = FakeOpener({f"POST {url}": body})
        reply = providers.complete(
            provider,
            "k",
            "m",
            "",
            [Message("user", "x")],
            max_tokens=1,
            opener=opener,
            base_url=base,
            headers={"X-Gateway": "token"},
        )
        assert reply.text == "ok"
        assert [r.full_url for r in opener.requests] == [url]
        assert opener.requests[0].get_header("X-gateway") == "token"

    def test_a_transport_error_cannot_expose_the_endpoint_or_header_values(self):
        marker, token = "private-path-marker", "private-header-marker"
        base = f"https://gateway.example/{marker}"
        url = f"{base}/v1/chat/completions"
        opener = FakeOpener({f"POST {url}": urllib.error.URLError(f"{url} {marker} {token}")})
        with pytest.raises(ProviderError, match="could not be reached") as failed:
            providers.complete(
                "openai",
                "k",
                "m",
                "",
                [Message("user", "x")],
                max_tokens=1,
                opener=opener,
                base_url=base,
                headers=lambda: {"X-Gateway": token},
            )
        assert marker not in str(failed.value) and token not in str(failed.value)

    def test_redaction_preserves_public_values_but_always_hides_the_base_path_and_key(self):
        secrets = providers.RequestSecrets("https://gateway.example/api", key="K")
        public = ("api", "1", providers.ANTHROPIC_VERSION, "application/json; charset=utf-8")
        secrets.add_headers({str(i): value for i, value in enumerate(public)})
        assert secrets.text(" ".join(public)) == " ".join(public)
        assert secrets.text("https://gateway.example/api /api K") == (
            "[redacted] [redacted] [redacted]"
        )

    def test_each_provider_builds_its_own_request_shape(self):
        turns = [Message("user", "hi"), Message("assistant", "hello"), Message("user", "more")]
        url, headers, body = providers.PROVIDERS["anthropic"].build("k1", "m", "sys", turns, 10)
        assert url.startswith("https://api.anthropic.com/") and headers["x-api-key"] == "k1"
        assert body["system"] == "sys" and body["max_tokens"] == 10
        assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
        url, headers, body = providers.PROVIDERS["openai"].build("k2", "m", "sys", turns, 10)
        assert headers["Authorization"] == "Bearer k2" and body["messages"][0] == {
            "role": "system",
            "content": "sys",
        }
        assert body["max_completion_tokens"] == 10
        url, headers, body = providers.PROVIDERS["google"].build("k3", "gem", "sys", turns, 10)
        assert url.endswith("/models/gem:generateContent") and headers["x-goog-api-key"] == "k3"
        assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
        assert body["systemInstruction"]["parts"][0]["text"] == "sys"

    def test_each_provider_parses_its_reply_and_says_why_it_stopped(self):
        a = providers.PROVIDERS["anthropic"].parse(
            {
                "model": "claude",
                "stop_reason": "max_tokens",
                "content": [{"type": "text", "text": "A"}],
                "usage": {"input_tokens": 3, "output_tokens": 4},
            }
        )
        assert (a.text, a.model, a.stop, a.input_tokens, a.output_tokens) == (
            "A",
            "claude",
            "max_tokens",
            3,
            4,
        )
        o = providers.PROVIDERS["openai"].parse(
            {"model": "gpt", "choices": [{"message": {"content": "B"}, "finish_reason": "stop"}]}
        )
        assert (o.text, o.stop) == ("B", "stop")
        g = providers.PROVIDERS["google"].parse(
            {
                "candidates": [
                    {"content": {"parts": [{"text": "C"}, {"text": "D"}]}, "finishReason": "STOP"}
                ]
            }
        )
        assert (g.text, g.stop) == ("CD", "STOP")
        with pytest.raises(ProviderError, match="blocked"):
            providers.PROVIDERS["google"].parse({"promptFeedback": {"blockReason": "SAFETY"}})
        with pytest.raises(ProviderError):
            providers.PROVIDERS["openai"].parse({"choices": []})

    def test_the_model_lists_keep_chat_models_only(self):
        ids = providers.PROVIDERS["openai"].models_parse(
            {
                "data": [
                    {"id": "gpt-5"},
                    {"id": "tts-1"},
                    {"id": "gpt-4o-audio-preview"},
                    {"id": "o3"},
                ]
            }
        )
        assert ids == ["gpt-5", "o3"]
        ids = providers.PROVIDERS["google"].models_parse(
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/embedding-001",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            }
        )
        assert ids == ["gemini-2.5-pro"]

    def test_the_default_model_is_the_first_preferred_one_the_key_can_use(self):
        assert (
            providers.default_model("anthropic", ["claude-sonnet-5-5", "claude-opus-5-5"])
            == "claude-opus-5-5"
        )
        assert providers.default_model("anthropic", ["claude-3-haiku"]) == "claude-3-haiku"
        assert (
            providers.default_model("anthropic", [])
            == providers.PROVIDERS["anthropic"].preferred[0]
        )
        with pytest.raises(InvalidRequest, match="Unknown AI provider"):
            providers.provider("acme")

    def test_a_refusal_carries_the_status_and_message_but_never_the_key(self):
        opener = FakeOpener(
            {
                "GET https://api.openai.com/v1/models": http_error(
                    401, {"error": {"message": "bad key"}}
                )
            }
        )
        with pytest.raises(ProviderError) as refused:
            providers.list_models("openai", "sk-secret-value", opener=opener)
        assert refused.value.status == 401 and "bad key" in str(refused.value)
        assert "sk-secret" not in str(refused.value)
        down = FakeOpener(
            {"GET https://api.openai.com/v1/models": urllib.error.URLError("no route")}
        )
        with pytest.raises(ProviderError, match="could not be reached"):
            providers.list_models("openai", "k", opener=down)

    def test_a_conversation_starts_with_the_person(self):
        with pytest.raises(InvalidRequest):
            providers.complete("openai", "k", "m", "", [Message("assistant", "x")], max_tokens=1)


# ---------------------------------------------------------------- keys


class TestChecks:
    def test_parse_draft_bounds_the_file_count_and_size(self):
        files = {f"f{i}.py": "x" for i in range(checks.MAX_GENERATED_FILES + 1)}
        files.update({"run.py": "x", "pyproject.toml": "y"})
        with pytest.raises(InvalidRequest, match="at most"):
            checks.parse_draft(json.dumps({"files": files}))
        with pytest.raises(InvalidRequest, match="2 MB"):
            checks.parse_draft(
                json.dumps(
                    {
                        "files": {
                            "run.py": "x" * (checks.MAX_GENERATED_BYTES + 1),
                            "pyproject.toml": "y",
                        }
                    }
                )
            )
        with pytest.raises(InvalidRequest, match="not a text file"):
            checks.parse_draft(json.dumps({"files": {"run.py": 3, "pyproject.toml": "y"}}))

    def test_large_and_binary_files_are_named_not_sent(self):
        text = checks.base_files_text(
            {
                "run.py": b"x = 1\n",
                "stim.png": b"\x89PNG\0\0",
                "data/big.csv": b"1," * (checks.MAX_BASE_FILE_CHARS // 2 + 1),
            }
        )
        assert "=== run.py ===" in text and "stim.png (binary" in text
        assert "data/big.csv (text" in text and "1,1,1" not in text


class TestPrompts:
    def test_the_prompts_carry_the_knowledge_and_the_facts(self):
        for kind in ("new", "fork"):
            plan, batch = prompts.manifest_prompt(kind), prompts.batch_prompt(kind)
            assert "ONE JSON object" in plan and '"purpose"' in plan
            assert "NullStimulus" in batch and "exactly the files asked for now" in batch
            assert "# Reference: writing an alhazen experiment" in plan + batch
            assert prompts.knowledge() in plan and prompts.knowledge() in batch
        assert '"delete"' in prompts.manifest_prompt("fork")
        assert '"delete"' not in prompts.manifest_prompt("new")
        assert "alhazen new" in prompts.manifest_prompt("new") + prompts.batch_prompt("new")

    @pytest.mark.parametrize("kind", ["new", "fork"])
    def test_a_given_guide_replaces_the_packaged_one_in_every_prompt(self, kind):
        guide = "# Another guide\n\nOnly this."
        for make in (prompts.manifest_prompt, prompts.batch_prompt, prompts.repair_prompt):
            text = make(kind, guide)
            assert text.endswith(guide) and prompts.knowledge()[:200] not in text
            assert make(kind, None) == make(kind)

    def test_the_prompts_do_not_say_who_runs_the_checks(self):
        for kind in ("new", "fork"):
            for make in (prompts.manifest_prompt, prompts.batch_prompt, prompts.repair_prompt):
                assert "the platform" not in make(kind, "guide")
