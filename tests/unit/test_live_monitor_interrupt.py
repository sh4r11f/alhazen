"""A stop interrupts the whole process group; the monitor's server sits it out."""

from __future__ import annotations

import os
import signal
import sys
import time
import urllib.request

import pytest

from alhazen.live_monitor.runtime import LiveMonitorController


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX interrupts")
def test_an_interrupt_does_not_end_the_monitor_server_with_a_traceback(capfd):
    """Until this was handled, Stop run on a session with a live monitor left
    the server's KeyboardInterrupt traceback above "Stopped from the dashboard"."""
    controller = LiveMonitorController(auto_open=False)
    url = controller.start()
    try:
        os.kill(controller._process.pid, signal.SIGINT)
        time.sleep(0.5)
        assert controller.alive()
        with urllib.request.urlopen(url, timeout=2) as response:
            assert response.status == 200
    finally:
        controller.stop()
    assert not controller.alive()
    out = capfd.readouterr()
    assert "Traceback" not in out.err + out.out
