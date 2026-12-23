"""A provider's idle socket timeout is not the whole-request time limit."""

import io
from types import SimpleNamespace

import pytest

from alhazen.agent import providers


def test_read1_and_socket_timeout_use_the_remaining_deadline(monkeypatch):
    now = [10.0]
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])
    timeouts = []
    response = SimpleNamespace(
        fp=SimpleNamespace(raw=SimpleNamespace(_sock=SimpleNamespace(settimeout=timeouts.append))),
        read1=lambda n: b"abc",
        read=lambda n: pytest.fail("read(n) can keep blocking on trickled data"),
    )
    assert providers._read_chunk(response, 7, deadline=13.0, what="Stub") == b"abc"
    now[0] = 12.0
    assert providers._read_chunk(response, 7, deadline=13.0, what="Stub") == b"abc"
    assert timeouts == [3.0, 1.0]
    now[0] = 13.0
    with pytest.raises(providers.ProviderError, match="in time"):
        providers._read_chunk(response, 7, deadline=13.0, what="Stub")


def test_a_late_read_is_never_accepted(monkeypatch):
    clock = iter([10.0, 14.0])
    monkeypatch.setattr(providers.time, "monotonic", lambda: next(clock))
    with pytest.raises(providers.ProviderError, match="in time"):
        providers._read_chunk(io.BytesIO(b"{}"), 7, deadline=13.0, what="Stub")


def test_json_transport_stops_trickled_response_at_whole_deadline(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(providers.time, "monotonic", lambda: now[0])

    class Trickle(io.BytesIO):
        def read1(self, n):
            now[0] += 0.6
            return b" "

    with pytest.raises(providers.ProviderError, match="in time"):
        providers._call(
            "https://example.com",
            {},
            {},
            timeout=1.0,
            opener=lambda *a, **kw: Trickle(),
            what="Stub",
        )
