"""Compatibility of message-table reductions, including sparse recordings."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from alhazen.analysis.io.session import event_payloads
from alhazen.analysis.io.viewpixx import RecordingViews, event_times
from alhazen.analysis.report import _dropped_by_trial
from alhazen.errors import DataError


def legacy(frame):
    """The two columns event_times has always had; review 1.3 added
    t_message, event_index and time_base after them."""
    return frame[["trial_index", "t_session"]]


def recording(messages, samples=(20.0,)):
    result = RecordingViews()
    result.messages = messages
    result.samples = pd.DataFrame({"t_session": samples})
    return result


def test_trial_segments_and_events_preserve_order_and_nan():
    messages = pd.DataFrame(
        {
            "message": [
                "stim_on",
                "trial_end",
                "TRIAL 2 attempt 1",
                "stim_on",
                "TRIAL 2",
                "trial_end",
                "trial_end",
                None,
                "TRIAL -3 done",
                "stim_on",
            ],
            "session_time_s": [0, 1, 2, 3, 4, np.nan, 6, 7, 8, 9],
        },
        index=[4] * 10,
    )
    pd.testing.assert_frame_equal(
        recording(messages).trial_spans(),
        pd.DataFrame(
            {
                "trial_index": [2, 2, -3],
                "status": ["attempt 1", "", "done"],
                "t_start": [2.0, 4.0, 8.0],
                "t_end": [4.0, np.nan, 20.0],
            }
        ),
    )
    pd.testing.assert_frame_equal(
        legacy(event_times(messages, "STIM_ON")),
        pd.DataFrame({"trial_index": [-1, 2, -3], "t_session": [0.0, 3.0, 9.0]}),
    )
    assert np.isnan(recording(messages, ()).trial_spans().iloc[-1]["t_end"])


@pytest.mark.parametrize(
    "messages",
    [
        pd.DataFrame(),
        pd.DataFrame(columns=["message"]),
        pd.DataFrame({"message": [None, np.nan], "session_time_s": [0, 1]}),
    ],
)
def test_empty_outputs_have_original_dtypes(messages):
    expected = pd.DataFrame({"trial_index": [], "status": [], "t_start": [], "t_end": []})
    pd.testing.assert_frame_equal(recording(messages).trial_spans(), expected)
    pd.testing.assert_frame_equal(
        event_times(messages, "absent"),
        pd.DataFrame(columns=["trial_index", "t_session", "t_message", "event_index", "time_base"]),
    )


@pytest.mark.parametrize("function", [event_times, lambda m, _: recording(m).trial_spans()])
def test_bad_marks_and_missing_columns(function):
    with pytest.raises(DataError, match="malformed trial mark"):
        function(pd.DataFrame({"message": ["TRIAL bad"], "session_time_s": [0]}), "stim_on")
    with pytest.raises(KeyError, match="message"):
        function(pd.DataFrame({"session_time_s": [0]}), "stim_on")
    with pytest.raises(KeyError, match="session_time_s"):
        function(pd.DataFrame({"message": ["stim_on"]}), "stim_on")


def test_payloads_decode_in_order_with_missing_values():
    events = pd.DataFrame(
        {
            "event": ["on"] * 5 + ["off"],
            "payload_json": ['{"x":1}', None, np.nan, "[1]", "null", "bad"],
        }
    )
    assert event_payloads(events, "on") == [{"x": 1}, {}, {}, [1], None]
    assert event_payloads(events, "absent") == []
    assert event_payloads(pd.DataFrame(), "on") == []
    assert event_payloads(pd.DataFrame({"event": ["on"]}), "on") == [{}]
    with pytest.raises(DataError, match="event 'on' at t=2.5 has an unreadable payload"):
        event_payloads(pd.DataFrame({"event": ["on"], "t": [2.5], "payload_json": ["bad"]}), "on")


def test_string_messages_preserve_numeric_event_names():
    messages = pd.DataFrame({"message": ["1", "2"], "session_time_s": [0.5, 1.5]})
    pd.testing.assert_frame_equal(
        legacy(event_times(messages, "1")),
        pd.DataFrame({"trial_index": [-1], "t_session": [0.5]}),
    )


def test_large_trial_indices_remain_exact():
    index = 2**63 + 1
    messages = pd.DataFrame(
        {"message": [f"TRIAL {index}", "stim_on"], "session_time_s": [0.0, 1.0]}
    )
    pd.testing.assert_frame_equal(
        legacy(event_times(messages, "stim_on")),
        pd.DataFrame({"trial_index": [index], "t_session": [1.0]}),
    )


def test_drops_merge_duplicate_and_fractional_indices():
    trials = pd.DataFrame(
        {
            "trial_index": [2.0, 2.9, 1.0, np.nan, -1.0, 4.0],
            "n_dropped_frames": [1.0, 3.9, np.nan, 8.0, -2.0, 0.0],
        }
    )
    frames = pd.DataFrame({"trial_index": [1, 1, 2, 3]})
    assert _dropped_by_trial(SimpleNamespace(trials=trials), frames, pd.Series([True] * 4)) == {
        1: 2,
        2: 3,
        3: 1,
    }
    assert (
        _dropped_by_trial(
            SimpleNamespace(trials=pd.DataFrame()), pd.DataFrame(), pd.Series(dtype=bool)
        )
        == {}
    )
    with pytest.raises(ValueError):
        _dropped_by_trial(
            SimpleNamespace(trials=pd.DataFrame({"trial_index": [1], "n_dropped_frames": ["bad"]})),
            pd.DataFrame(),
            pd.Series(dtype=bool),
        )
