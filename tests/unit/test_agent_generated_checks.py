"""Generated Python is parsed and its parameter sections checked; nothing is executed."""

import pytest

from alhazen.agent import drafts, prompts
from alhazen.config.sections import SECTIONS


def test_prompt_lists_exactly_the_closed_section_names():
    facts = prompts.api_facts()
    for name in SECTIONS:
        assert f'"{name}"' in facts
    assert "Operator keys" in facts and facts in prompts.batch_prompt("new")


@pytest.mark.parametrize("name", ["stream", "replay", "operator keys"])
def test_invented_section_stops_the_draft_naming_file_and_line(name):
    body = f'from alhazen import section\nX = section("{name}")\n'
    with pytest.raises(
        drafts.DraftStopped, match=f"task.py uses parameter section '{name}' \\(line 2\\)"
    ):
        drafts._check_python("src/x/task.py", body)


def test_valid_sections_and_dynamic_names_pass():
    drafts._check_python(
        "a.py", 'from alhazen import section\na = section("other")\nb = section(n)\n'
    )


def test_syntax_error_stops_before_more_requests():
    with pytest.raises(drafts.DraftStopped, match="not valid Python"):
        drafts._check_python("a.py", "def broken(:\n")
