"""A save keeps the line endings the file has; a new file gets LF."""

from __future__ import annotations

import pytest

from alhazen._atomic import replace_atomically

CRLF = b"a: 1\r\nb: 2\r\n"
LF = b"a: 1\nb: 2\n"


@pytest.mark.parametrize("before", [LF, CRLF], ids=["lf", "crlf"])
def test_a_save_keeps_the_files_own_line_endings(tmp_path, before):
    path = tmp_path / "rig.yaml"
    path.write_bytes(before)
    replace_atomically(path, "a: 1\nb: 3\n")
    assert path.read_bytes() == before.replace(b"2", b"3")


def test_a_new_file_gets_lf_on_every_platform(tmp_path):
    path = tmp_path / "new.yaml"
    replace_atomically(path, "a: 1\nb: 2\n")
    assert path.read_bytes() == LF


def test_text_that_carries_crlf_is_not_doubled(tmp_path):
    path = tmp_path / "rig.yaml"
    path.write_bytes(CRLF)
    replace_atomically(path, "a: 1\r\nb: 2\r\n")
    assert path.read_bytes() == CRLF


def test_csv_output_is_still_written_byte_for_byte(tmp_path):
    path = tmp_path / "trials.csv"
    path.write_bytes(b"x\n")
    replace_atomically(path, "x\r\ny\r\n", newline="")
    assert path.read_bytes() == b"x\r\ny\r\n"


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_a_rig_config_saved_from_the_dashboard_keeps_its_line_endings(tmp_path, ending):
    from pathlib import Path

    from alhazen.cli.machine_rig import MachineRigs

    template = Path(__file__).parents[2] / "examples/minimal_fixation/rig-sim.yaml"
    rigs = MachineRigs(tmp_path)
    status = rigs.setup("lab", template, shared=None, template={})
    file = Path(status["file"])
    assert b"\r" not in file.read_bytes(), "a new config is written with LF"
    file.write_bytes(file.read_bytes().replace(b"\n", ending))
    machine = rigs.require()
    rigs.save_text(machine.id, machine.text + "# a note\n", machine.sha256, by="test")
    after = file.read_bytes()
    assert after.endswith(b"# a note" + ending)
    assert after.count(b"\n") == after.count(ending), "no line of the file changed its ending"
