"""Regression checks for the authored HumanEval finite-domain references.

These tests check local code consistency. They are not an independently
adjudicated oracle and do not execute upstream or generated source.
"""

from __future__ import annotations

import pytest

from ucode.humaneval_references import REFERENCE_VERSION, REFERENCES, reference_for


def test_reference_registry_is_exactly_the_selected_18_task_panel():
    assert REFERENCE_VERSION == "humaneval_prompt_reference_v1"
    assert tuple(REFERENCES) == (
        "HumanEval/5",
        "HumanEval/6",
        "HumanEval/7",
        "HumanEval/8",
        "HumanEval/12",
        "HumanEval/14",
        "HumanEval/15",
        "HumanEval/18",
        "HumanEval/26",
        "HumanEval/29",
        "HumanEval/33",
        "HumanEval/37",
        "HumanEval/40",
        "HumanEval/43",
        "HumanEval/48",
        "HumanEval/56",
        "HumanEval/58",
        "HumanEval/62",
    )
    with pytest.raises(TypeError):
        REFERENCES["HumanEval/5"] = lambda *_: None


@pytest.mark.parametrize(
    "task_id,args,expected",
    [
        ("HumanEval/5", ([], 9), []),
        ("HumanEval/5", ([1, 1, 2], 0), [1, 0, 1, 0, 2]),
        ("HumanEval/6", ("() (()) ((()))",), [1, 2, 3]),
        ("HumanEval/7", (["alpha", "beta", "alphabet"], "alp"), ["alpha", "alphabet"]),
        ("HumanEval/8", ([],), (0, 1)),
        ("HumanEval/8", ([2, 3, 4],), (9, 24)),
        ("HumanEval/12", ([],), None),
        ("HumanEval/12", (["a", "bbb", "cc", "ddd"],), "bbb"),
        ("HumanEval/14", ("abc",), ["a", "ab", "abc"]),
        ("HumanEval/15", (3,), "0 1 2 3"),
        ("HumanEval/18", ("aaaa", "aa"), 3),
        ("HumanEval/26", ([1, 2, 2, 3, 4, 4],), [1, 3]),
        ("HumanEval/29", (["", "ab", "abc", "ax"], "a"), ["ab", "abc", "ax"]),
        ("HumanEval/33", ([9, 4, 7, 2, 8, 1, 3],), [2, 4, 7, 3, 8, 1, 9]),
        ("HumanEval/37", ([9, 4, 7, 2, 8, 1],), [7, 4, 8, 2, 9, 1]),
        ("HumanEval/40", ([1, 1, -2],), True),
        ("HumanEval/40", ([1, 1, 1],), False),
        ("HumanEval/43", ([3, -3],), True),
        ("HumanEval/43", ([3, 1],), False),
        ("HumanEval/48", ("racecar",), True),
        ("HumanEval/48", ("Racecar",), False),
        ("HumanEval/56", ("<<><>>",), True),
        ("HumanEval/56", (">>",), False),
        ("HumanEval/58", ([3, 1, 2, 2], [2, 3, 3]), [2, 3]),
        ("HumanEval/62", ([2, 3, 4],), [3, 8]),
        ("HumanEval/62", ([1],), []),
    ],
)
def test_prompt_derived_reference_examples(task_id, args, expected):
    assert reference_for(task_id)(*args) == expected


def test_overlapping_substring_matches_are_counted():
    assert reference_for("HumanEval/18")("aaaa", "aa") == 3


@pytest.mark.parametrize(
    "task_id,args",
    [
        ("HumanEval/6", ("(()",)),
        ("HumanEval/6", ("()  ()",)),
        ("HumanEval/18", ("abc", "")),
        ("HumanEval/56", ("<x>",)),
    ],
)
def test_out_of_domain_inputs_fail_closed(task_id, args):
    with pytest.raises(ValueError):
        reference_for(task_id)(*args)


def test_lookup_rejects_non_string_and_unknown_ids():
    with pytest.raises(TypeError):
        reference_for(5)
    with pytest.raises(KeyError):
        reference_for("HumanEval/999")
