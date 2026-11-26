"""A stop the dashboard asked for: which console lines are the interrupt's traceback."""

from __future__ import annotations

import pytest

from alhazen.cli.stop_fold import STOP_LINE, interrupt_tracebacks, stop_report

OLD = """\
RIGHT or SPACE   next display
Traceback (most recent call last):
  File "/exp/run.py", line 9, in <module>
    raise SystemExit(main())
  File "/venv/alhazen/modes/demo.py", line 280, in run
    display.flip()
KeyboardInterrupt
"""
CHILD = """\
trial 3 of 20
Process alhazen-live-monitor:
Traceback (most recent call last):
  File "/venv/alhazen/live_monitor/runtime.py", line 1317, in _serve
    selector.poll()
KeyboardInterrupt
Traceback (most recent call last):
  File "/exp/run.py", line 9, in <module>
    time.sleep(1)
KeyboardInterrupt: interrupted
"""
ERROR = """\
Traceback (most recent call last):
  File "/exp/run.py", line 9, in <module>
    1 / 0
ZeroDivisionError: division by zero
"""
CHAINED_ERROR = """\
Traceback (most recent call last):
  File "/exp/run.py", line 9, in <module>
    time.sleep(1)
KeyboardInterrupt

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/exp/run.py", line 12, in <module>
    close()
RuntimeError: the device did not close
"""
CHAINED_INTERRUPT = """\
Traceback (most recent call last):
  File "/exp/run.py", line 9, in <module>
    read()
OSError: interrupted system call

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/exp/run.py", line 12, in <module>
    wait()
KeyboardInterrupt
"""


def folded(log: str) -> list[str]:
    lines = log.split("\n")
    return ["\n".join(lines[a : b + 1]) for a, b in interrupt_tracebacks(log)]


class TestInterruptTracebacks:
    def test_the_whole_traceback_of_an_older_alhazen_and_nothing_else(self):
        (block,) = folded(OLD)
        assert block.startswith("Traceback (most recent call last):")
        assert block.endswith("KeyboardInterrupt")
        assert "next display" not in block

    def test_a_child_process_and_the_run_each_have_theirs(self):
        child, run = folded(CHILD)
        assert child.startswith("Process alhazen-live-monitor:")
        assert run.endswith("KeyboardInterrupt: interrupted")
        assert interrupt_tracebacks(CHILD) == [[1, 5], [6, 9]]

    @pytest.mark.parametrize("log", [ERROR, CHAINED_ERROR, "", "no traceback\n"])
    def test_a_traceback_that_does_not_end_in_the_interrupt_is_left(self, log):
        assert interrupt_tracebacks(log) == []

    def test_a_chain_that_ends_in_the_interrupt_is_one_block(self):
        (block,) = folded(CHAINED_INTERRUPT)
        assert block == CHAINED_INTERRUPT.rstrip("\n")

    def test_a_traceback_still_being_written_is_left(self):
        assert interrupt_tracebacks(OLD.rsplit("KeyboardInterrupt", 1)[0]) == []

    def test_an_error_before_the_interrupt_stays_while_the_interrupt_folds(self):
        log = ERROR + OLD
        assert interrupt_tracebacks(log) == [[5, 10]]

    def test_windows_line_endings(self):
        assert interrupt_tracebacks(OLD.replace("\n", "\r\n")) == [[1, 6]]


class TestStopReport:
    @pytest.mark.parametrize("status", ["completed", "failed", "running", "interrupted", None])
    def test_a_run_the_dashboard_did_not_stop_has_none(self, status):
        assert stop_report({"status": status}, OLD) is None

    def test_a_clean_stop_of_an_older_alhazen_gets_the_line_and_the_fold(self):
        assert stop_report({"status": "cancelled"}, OLD) == {"folds": [[1, 6]], "line": STOP_LINE}

    def test_a_run_that_said_so_itself_is_not_told_twice(self):
        log = "showing: fixation (1 of 1)\nStopped from the dashboard\n"
        assert stop_report({"status": "cancelled"}, log) == {"folds": [], "line": None}

    @pytest.mark.parametrize("status", ["stopping", "killed"])
    def test_a_stop_that_has_not_ended_cleanly_folds_without_the_line(self, status):
        assert stop_report({"status": status}, OLD) == {"folds": [[1, 6]], "line": None}
