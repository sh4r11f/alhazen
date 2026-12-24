"""``alhazen.agent.tuning.rubric``: the rubric as data and the score as a function."""

from __future__ import annotations

import pytest

from alhazen.agent.tuning import rubric
from alhazen.agent.tuning.rubric import FULL, NONE, PARTIAL, score

ALL_FULL = {item.id: FULL for item in rubric.ITEMS}


def test_the_items_their_weights_and_who_decides_them():
    assert [(item.id, item.weight) for item in rubric.ITEMS] == [
        ("runs", 10),
        ("design", 20),
        ("timing", 20),
        ("stimulus", 20),
        ("responses", 15),
        ("unstated", 10),
        ("code", 5),
    ]
    assert [item.id for item in rubric.ITEMS if item.decided_by == "code"] == ["runs"]
    for item in rubric.ITEMS:
        assert item.title and item.needs
        assert len({item.full, item.partial, item.none}) == 3
    assert rubric.VALUES == {FULL: 1.0, PARTIAL: 0.5, NONE: 0.0}


def test_the_total_is_the_weights_times_the_levels():
    assert score(ALL_FULL).total == 100.0 and score(ALL_FULL).complete
    found = score({**ALL_FULL, "timing": PARTIAL, "code": NONE})
    assert found.total == 85.0 and found.points["timing"] == 10.0 and found.points["code"] == 0.0
    lowest = score({**dict.fromkeys(ALL_FULL, NONE), "runs": PARTIAL})
    assert lowest.total == 5.0


def test_a_candidate_with_no_finished_session_scores_zero_whatever_else_was_found():
    found = score({**ALL_FULL, "runs": NONE})
    assert found.total == 0.0 and found.complete
    unseen = score({**dict.fromkeys(ALL_FULL), "runs": NONE})
    assert unseen.total == 0.0 and unseen.complete and "design" in unseen.not_assessed


@pytest.mark.parametrize("item", [item.id for item in rubric.ITEMS])
def test_an_item_that_was_not_assessed_gives_no_total_and_no_points(item):
    found = score({**ALL_FULL, item: None})
    assert found.total is None and not found.complete
    assert found.not_assessed == (item,) and found.points[item] is None


def test_levels_must_be_the_rubric_s_own():
    with pytest.raises(ValueError, match="exactly the rubric's items"):
        score({"runs": FULL})
    with pytest.raises(ValueError, match="'good' is not a level"):
        score({**ALL_FULL, "design": "good"})


def test_the_rubric_s_sha256_changes_with_its_words(monkeypatch):
    before = rubric.sha256()
    assert before == rubric.sha256() and len(before) == 64
    changed = (
        rubric.ITEMS[0].__class__(**{**rubric.as_data()[0], "weight": 11}),
        *rubric.ITEMS[1:],
    )
    monkeypatch.setattr(rubric, "ITEMS", changed)
    assert rubric.sha256() != before
