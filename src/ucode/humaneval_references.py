"""Prompt-derived shared-team references for the fixed 18-task HumanEval panel.

These authored functions support local requirement cross-checks. They provide
no independent human oracle, candidate runtime, source loader, or pool labels.
Use the primary domains in the requirement audit. Behavior outside those
domains is unspecified, including any incidental return values or exceptions.
"""

from __future__ import annotations

from bisect import bisect_right
from math import prod
from types import MappingProxyType
from typing import Callable, Mapping


REFERENCE_VERSION = "humaneval_prompt_reference_v1"


def intersperse(numbers: list[int], delimeter: int) -> list[int]:
    """Place delimiters between original elements using alternating positions."""
    result = [delimeter] * max(0, 2 * len(numbers) - 1)
    result[::2] = numbers
    return result


def parse_nested_parens(paren_string: str) -> list[int]:
    """Count rounds of innermost-pair removal for each balanced group.

    Empty or malformed groups are outside the declared primary domain. Local
    ValueError checks keep the reduction finite and supply no benchmark oracle
    for unsupported inputs.
    """
    groups = paren_string.split(" ")
    if not paren_string or any(not group for group in groups):
        raise ValueError("requires nonempty balanced groups separated by one ASCII space")
    depths = []
    for group in groups:
        rounds = 0
        while group:
            reduced = group.replace("()", "")
            if reduced == group:
                raise ValueError("requires balanced parenthesis groups")
            group = reduced
            rounds += 1
        depths.append(rounds)
    return depths


def filter_by_substring(strings: list[str], substring: str) -> list[str]:
    """Retain matching strings through literal find calls in original order."""
    result = []
    for text in strings:
        if text.find(substring) >= 0:
            result.append(text)
    return result


def sum_product(numbers: list[int]) -> tuple[int, int]:
    """Use the standard additive and multiplicative reductions."""
    return sum(numbers), prod(numbers)


def longest(strings: list[str]) -> str | None:
    """Select the first maximum directly, with None as the empty default."""
    return max(strings, key=len, default=None)


def all_prefixes(string: str) -> list[str]:
    """Grow successive prefixes by appending one character at a time."""
    prefix = ""
    result = []
    for character in string:
        prefix += character
        result.append(prefix)
    return result


def string_sequence(n: int) -> str:
    """Collect a descending integer sequence, then reverse its string pieces."""
    pieces = []
    value = n
    while value >= 0:
        pieces.append(str(value))
        value -= 1
    pieces.reverse()
    return " ".join(pieces)


def how_many_times(string: str, substring: str) -> int:
    """Advance one position beyond each found match so overlaps remain visible."""
    if not substring:
        raise ValueError("empty substrings are outside the declared primary domain")
    count = 0
    start = string.find(substring)
    while start >= 0:
        count += 1
        start = string.find(substring, start + 1)
    return count


def remove_duplicates(numbers: list[int]) -> list[int]:
    """Keep a value only when no other input position contains an equal value."""
    result = []
    for index, value in enumerate(numbers):
        if value not in numbers[:index] and value not in numbers[index + 1:]:
            result.append(value)
    return result


def filter_by_prefix(strings: list[str], prefix: str) -> list[str]:
    """Compare a leading slice with the required literal prefix."""
    width = len(prefix)
    return list(filter(lambda text: text[:width] == prefix, strings))


def _sort_indexed_values(values: list[int], period: int) -> list[int]:
    """Insert selected values in order, then reconstruct all original positions."""
    ordered = []
    for index, value in enumerate(values):
        if index % period == 0:
            ordered.insert(bisect_right(ordered, value), value)
    selected = iter(ordered)
    return [next(selected) if index % period == 0 else value
            for index, value in enumerate(values)]


def sort_third(l: list[int]) -> list[int]:
    """Sort zero-based positions divisible by three with ordered insertion."""
    return _sort_indexed_values(l, 3)


def sort_even(l: list[int]) -> list[int]:
    """Sort zero-based even positions with ordered insertion."""
    return _sort_indexed_values(l, 2)


def triples_sum_to_zero(l: list[int]) -> bool:
    """Search a sorted copy with a fixed anchor and two distinct moving indices."""
    values = sorted(l)
    for anchor in range(len(values) - 2):
        left = anchor + 1
        right = len(values) - 1
        while left < right:
            total = values[anchor] + values[left] + values[right]
            if total == 0:
                return True
            if total < 0:
                left += 1
            else:
                right -= 1
    return False


def pairs_sum_to_zero(l: list[int]) -> bool:
    """Find a complement among earlier positions using a set."""
    seen = set()
    for value in l:
        if -value in seen:
            return True
        seen.add(value)
    return False


def is_palindrome(text: str) -> bool:
    """Compare the literal string directly with its reversed slice."""
    return text == text[::-1]


def correct_bracketing(brackets: str) -> bool:
    """Match each closing angle bracket against a stack of earlier openings."""
    openings = []
    for character in brackets:
        if character == "<":
            openings.append(character)
        elif character == ">":
            if not openings:
                return False
            openings.pop()
        else:
            raise ValueError("only angle brackets are in the declared primary domain")
    return not openings


def common(l1: list[int], l2: list[int]) -> list[int]:
    """Use set intersection, then sort the unique shared integer values."""
    return sorted(set(l1).intersection(l2))


def derivative(xs: list[int]) -> list[int]:
    """Form each positive-degree coefficient through repeated integer addition."""
    result = []
    for degree in range(1, len(xs)):
        coefficient = 0
        for _ in range(degree):
            coefficient += xs[degree]
        result.append(coefficient)
    return result


REFERENCES: Mapping[str, Callable[..., object]] = MappingProxyType({
    "HumanEval/5": intersperse,
    "HumanEval/6": parse_nested_parens,
    "HumanEval/7": filter_by_substring,
    "HumanEval/8": sum_product,
    "HumanEval/12": longest,
    "HumanEval/14": all_prefixes,
    "HumanEval/15": string_sequence,
    "HumanEval/18": how_many_times,
    "HumanEval/26": remove_duplicates,
    "HumanEval/29": filter_by_prefix,
    "HumanEval/33": sort_third,
    "HumanEval/37": sort_even,
    "HumanEval/40": triples_sum_to_zero,
    "HumanEval/43": pairs_sum_to_zero,
    "HumanEval/48": is_palindrome,
    "HumanEval/56": correct_bracketing,
    "HumanEval/58": common,
    "HumanEval/62": derivative,
})


def reference_for(task_id: str) -> Callable[..., object]:
    """Return the authored reference for an exact selected HumanEval ID."""
    if type(task_id) is not str:
        raise TypeError("task_id must be an exact HumanEval ID string")
    return REFERENCES[task_id]
