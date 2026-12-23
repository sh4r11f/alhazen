"""Checks that used to give a wrong answer (alhazen.agent.sessions, drafts, providers).
Every fixture is invented; providers are scripted and nothing reaches a network."""

from __future__ import annotations

from typing import Any

from alhazen.agent import sessions


def expectation(**condition: Any) -> sessions.Expectation:
    found = sessions.parse(
        {
            "condition_column": "contrast",
            "conditions": [{"value": 0.5, "trials": 2, **condition}],
        }
    )
    assert found is not None
    return found


def compared(expected: sessions.Expectation, rows: list[dict[str, Any]]) -> sessions.Result:
    return sessions.compare(
        expected, rows, "trials file", finished=True, timed_out=False, seconds=1.0, limit=60.0
    )


# ---------------------------------------------------------------- sessions nobody answers in
def test_a_session_without_responses_needs_no_response_column():
    rows = [{"contrast": "0.5", "completed": "true"}, {"contrast": "0.5", "completed": "true"}]
    result = compared(expectation(), rows)
    assert result.ok and result.status == "completed", result.mismatches


def test_a_stated_response_still_needs_its_column():
    rows = [{"contrast": "0.5", "completed": "true"}, {"contrast": "0.5", "completed": "true"}]
    result = compared(expectation(response="left"), rows)
    assert not result.ok
    assert "the trial records have no response_key column" in result.mismatches
