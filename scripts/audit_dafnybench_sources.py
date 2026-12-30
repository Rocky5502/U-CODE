#!/usr/bin/env python3
"""Bounded, offline, source-free lexical diagnostics for a DafnyBench manifest.

This is a lexical audit, with limited delimiter and include syntax checks. It
does not parse the Dafny language, establish semantic/specification preservation,
or establish soundness. Findings never admit, reject, or remove benchmark tasks.
Only manifest source digests have an expected value. Recursively discovered
dependency digests bind the bytes observed during this audit.

Source access uses directory-relative, no-follow POSIX opens. Symlinks, special
files, and dependencies without a .dfy extension are reported without reading
their contents. An incomplete audit has no complete dependency-closure digest.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from collections import Counter, deque
from dataclasses import asdict, dataclass, fields
from pathlib import Path, PureWindowsPath


class AuditError(ValueError):
    """An audit setup error represented by a fixed, source-free error code."""


@dataclass(frozen=True)
class AuditLimits:
    max_manifest_bytes: int = 8 * 1024 * 1024
    max_tasks: int = 10_000
    max_files: int = 20_000
    max_file_bytes: int = 4 * 1024 * 1024
    max_total_source_bytes: int = 128 * 1024 * 1024
    max_tokens_per_file: int = 200_000
    max_nesting: int = 128
    max_includes_per_file: int = 2_048
    max_include_edges: int = 50_000
    max_path_bytes: int = 4_096
    max_path_components: int = 128


COUNT_KEYS = (
    "tokens", "line_comments", "block_comments", "ordinary_strings",
    "verbatim_strings", "character_literals", "include_tokens",
    "include_directives", "assume_tokens", "attribute_blocks",
    "verify_attributes", "verify_false_attributes", "verify_true_attributes", "verify_nonliteral_attributes",
    "axiom_attributes", "options_attributes", "extern_attributes", "decreases_star",
    "unexpanded_include_directives",
)
INCLUDE_STATUSES = ("RESOLVED", "UNRESOLVED", "EXTERNAL", "CYCLIC")
FLAG_COUNTS = {
    "assume_tokens_present": "assume_tokens",
    "decreases_star_present": "decreases_star",
    "verify_false_attributes_present": "verify_false_attributes",
    "axiom_attributes_present": "axiom_attributes",
    "options_attributes_present": "options_attributes",
    "extern_attributes_present": "extern_attributes",
}
VARIANTS = ("ground_truth", "hints_removed")


def _checked_limits(limits: AuditLimits | None) -> AuditLimits:
    limits = AuditLimits() if limits is None else limits
    if not isinstance(limits, AuditLimits) or any(
        type(getattr(limits, item.name)) is not int or getattr(limits, item.name) < 1
        for item in fields(AuditLimits)
    ):
        raise AuditError("invalid_audit_limits")
    return limits


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _counts() -> dict[str, int]:
    return dict.fromkeys(COUNT_KEYS, 0)


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    value: str | None


@dataclass(frozen=True, slots=True)
class _Include:
    target: str | None
    error: str | None = None


@dataclass
class _Scan:
    counts: dict[str, int]
    errors: Counter
    includes: list[_Include]
    include_inventory_complete: bool = True

    def public(self) -> dict:
        complete = not self.errors
        no_tokens = self.counts["tokens"] == 0
        comments = self.counts["line_comments"] + self.counts["block_comments"]
        return {
            "counts": dict(self.counts),
            "errors": dict(sorted(self.errors.items())),
            "scan_complete": complete,
            "include_inventory_complete": self.include_inventory_complete,
            "comment_only": (no_tokens and comments > 0) if complete else None,
            "empty_or_whitespace_only": (no_tokens and comments == 0) if complete else None,
        }


def _literal(text: str, start: int, *, verbatim: bool, character: bool) -> tuple[int, str | None, Counter]:
    """Consume a literal without exposing its contents to the public report."""
    errors: Counter = Counter()
    quote = "'" if character else '"'
    index = start + (2 if verbatim else 1)
    decoded: list[str] = []
    closed = False
    escapes = {"0": "\0", "n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"', "\\": "\\"}
    while index < len(text):
        char = text[index]
        if char == quote:
            if verbatim and index + 1 < len(text) and text[index + 1] == '"':
                decoded.append('"')
                index += 2
                continue
            index += 1
            closed = True
            break
        if not verbatim and char == "\\":
            index += 1
            if index >= len(text):
                break
            escape = text[index]
            if escape in escapes:
                decoded.append(escapes[escape])
                index += 1
                continue
            if escape == "u":
                digits = text[index + 1:index + 5]
                index += 1 + len(digits)
                if len(digits) != 4 or not re.fullmatch(r"[0-9a-fA-F]{4}", digits):
                    errors["invalid_unicode_escape"] += 1
                    continue
                codepoint = int(digits, 16)
            elif escape == "U" and text[index + 1:index + 2] == "{":
                end = text.find("}", index + 2, index + 10)
                digits = text[index + 2:end] if end >= 0 else ""
                if not re.fullmatch(r"[0-9a-fA-F]{1,6}", digits):
                    errors["invalid_unicode_escape"] += 1
                    index += 1
                    continue
                index = end + 1
                codepoint = int(digits, 16)
            else:
                errors["invalid_escape"] += 1
                index += 1
                continue
            if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
                errors["invalid_unicode_escape"] += 1
            else:
                decoded.append(chr(codepoint))
            continue
        if not verbatim and char in "\r\n\x85\u2028\u2029":
            errors["newline_in_character_literal" if character else "newline_in_string"] += 1
        decoded.append(char)
        index += 1
    if not closed:
        errors[
            "unterminated_character_literal" if character else
            "unterminated_verbatim_string" if verbatim else "unterminated_string"
        ] += 1
    value = "".join(decoded)
    if closed and character and len(value) != 1:
        errors["invalid_character_literal"] += 1
    return index, value if not errors else None, errors


def _identifier_start(char: str) -> bool:
    return char.isalpha() or char in "_?" or unicodedata.category(char) == "Nl"


def _identifier_part(char: str) -> bool:
    return _identifier_start(char) or char.isdigit() or char == "'" or unicodedata.category(char) in {"Mn", "Mc", "Pc"}


def _delimiters(tokens: list[_Token], limits: AuditLimits, errors: Counter) -> tuple[dict[int, int], list[int | None]]:
    stack: list[tuple[str, int]] = []
    matches: dict[int, int] = {}
    depths: list[int | None] = [None] * len(tokens)
    closing = {")": "(", "]": "[", "}": "{"}
    for index, token in enumerate(tokens):
        depths[index] = len(stack)
        if token.kind != "symbol":
            continue
        if token.value in {"(", "[", "{"}:
            if len(stack) >= limits.max_nesting:
                errors["delimiter_depth_limit"] += 1
                break
            stack.append((token.value, index))
        elif token.value in closing:
            if not stack:
                errors["unmatched_closing_delimiter"] += 1
            else:
                opener, start = stack.pop()
                if opener != closing[token.value]:
                    errors["mismatched_delimiter"] += 1
                else:
                    matches[start] = index
    if stack:
        errors["unclosed_delimiter"] += len(stack)
    return matches, depths


def _scan_source(text: str, limits: AuditLimits) -> _Scan:
    result = _Scan(_counts(), Counter(), [])
    tokens: list[_Token] = []
    index = 1 if text.startswith("\ufeff") else 0
    while index < len(text):
        char = text[index]
        if char in " \t\r\n\f":
            index += 1
            continue
        if text.startswith("//", index):
            result.counts["line_comments"] += 1
            index += 2
            while index < len(text) and text[index] not in "\r\n":
                if text[index] in "\x85\u2028\u2029":
                    result.errors["unsupported_line_separator"] += 1
                    result.include_inventory_complete = False
                index += 1
            continue
        if text.startswith("/*", index):
            depth = 1
            result.counts["block_comments"] += 1
            index += 2
            while index < len(text) and depth:
                if text.startswith("/*", index):
                    depth += 1
                    result.counts["block_comments"] += 1
                    if depth > limits.max_nesting:
                        result.errors["comment_depth_limit"] += 1
                        result.include_inventory_complete = False
                        index = len(text)
                        break
                    index += 2
                elif text.startswith("*/", index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth and not result.errors["comment_depth_limit"]:
                result.errors["unterminated_block_comment"] += 1
                result.include_inventory_complete = False
            continue
        if len(tokens) >= limits.max_tokens_per_file:
            result.errors["token_limit"] += 1
            result.include_inventory_complete = False
            break
        if text.startswith('@"', index) or char in {'"', "'"}:
            verbatim, character = text.startswith('@"', index), char == "'"
            key = "character_literals" if character else "verbatim_strings" if verbatim else "ordinary_strings"
            result.counts[key] += 1
            index, value, errors = _literal(text, index, verbatim=verbatim, character=character)
            result.errors.update(errors)
            if errors:
                result.include_inventory_complete = False
            tokens.append(_Token("character" if character else "string", value))
        elif _identifier_start(char):
            end = index + 1
            while end < len(text) and _identifier_part(text[end]):
                end += 1
            tokens.append(_Token("identifier", text[index:end]))
            index = end
        elif char.isdigit():
            # Numeric literals must not swallow a following keyword in malformed
            # input. This inventory does not otherwise validate number syntax.
            hexadecimal = text[index:index + 2].lower() == "0x"
            end = index + (2 if hexadecimal else 1)
            allowed = "0123456789abcdefABCDEF_" if hexadecimal else "0123456789_"
            while end < len(text) and text[end] in allowed:
                end += 1
            tokens.append(_Token("number", text[index:end]))
            index = end
        else:
            if unicodedata.category(char).startswith("C"):
                result.errors["unsupported_character"] += 1
            tokens.append(_Token("symbol", char))
            index += 1
    result.counts["tokens"] = len(tokens)
    matches, depths = _delimiters(tokens, limits, result.errors)
    attribute_ranges = [0] * (len(tokens) + 1)
    for index in range(len(tokens) - 1):
        if tokens[index] != _Token("symbol", "{") or tokens[index + 1] != _Token("symbol", ":"):
            continue
        result.counts["attribute_blocks"] += 1
        end = matches.get(index)
        if end is None:
            result.errors["unterminated_attribute"] += 1
            end = len(tokens)
        attribute_ranges[index] += 1
        attribute_ranges[min(end + 1, len(tokens))] -= 1
        if index + 2 >= end or tokens[index + 2].kind != "identifier":
            result.errors["malformed_attribute"] += 1
            continue
        name = tokens[index + 2].value
        if name in {"axiom", "options", "extern"}:
            result.counts[f"{name}_attributes"] += 1
        elif name == "verify":
            result.counts["verify_attributes"] += 1
            lo, hi = index + 3, end
            while lo < hi and tokens[lo] == _Token("symbol", "(") and matches.get(lo) == hi - 1:
                lo, hi = lo + 1, hi - 1
            if hi - lo == 1 and tokens[lo] == _Token("identifier", "false"):
                result.counts["verify_false_attributes"] += 1
            elif hi - lo == 1 and tokens[lo] == _Token("identifier", "true"):
                result.counts["verify_true_attributes"] += 1
            else:
                result.counts["verify_nonliteral_attributes"] += 1
    attribute_depth = 0
    for index, token in enumerate(tokens):
        attribute_depth += attribute_ranges[index]
        if token == _Token("identifier", "assume"):
            result.counts["assume_tokens"] += 1
        # Count every lexical include keyword before applying syntactic context.
        # Delimiter/attribute diagnostics cannot mask this independent inventory.
        if token == _Token("identifier", "include"):
            result.counts["include_tokens"] += 1
        if attribute_depth:
            continue
        if token == _Token("identifier", "decreases") and index + 1 < len(tokens) and tokens[index + 1] == _Token("symbol", "*"):
            result.counts["decreases_star"] += 1
        if token != _Token("identifier", "include"):
            continue
        result.counts["include_directives"] += 1
        if len(result.includes) >= limits.max_includes_per_file:
            result.errors["include_count_limit"] += 1
            result.counts["unexpanded_include_directives"] += 1
            continue
        if depths[index] != 0:
            result.errors["include_not_top_level"] += 1
            result.includes.append(_Include(None, "include_not_top_level"))
            continue
        argument = index + 1
        while argument + 1 < len(tokens) and tokens[argument] == _Token("symbol", "{") and tokens[argument + 1] == _Token("symbol", ":"):
            end = matches.get(argument)
            if end is None:
                break
            argument = end + 1
        if argument >= len(tokens) or tokens[argument].kind != "string":
            result.errors["malformed_include"] += 1
            result.includes.append(_Include(None, "malformed_include"))
        elif tokens[argument].value is None:
            result.errors["invalid_include_literal"] += 1
            result.includes.append(_Include(None, "invalid_include_literal"))
        else:
            result.includes.append(_Include(tokens[argument].value))
    return result


def scan_source(text: str, *, limits: AuditLimits | None = None) -> dict:
    """Return counts and fixed error codes, with no token or literal contents."""
    limits = _checked_limits(limits)
    if not isinstance(text, str):
        raise AuditError("invalid_source_text")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeError:
        return _Scan(_counts(), Counter({"invalid_unicode_source": 1}), [], False).public()
    if size > limits.max_file_bytes:
        return _Scan(_counts(), Counter({"file_byte_limit": 1}), [], False).public()
    return _scan_source(text, limits).public()


def _safe_parts(relative: str, limits: AuditLimits) -> list[str] | None:
    if (
        not relative or len(relative.encode("utf-8")) > limits.max_path_bytes
        or "\\" in relative or ":" in relative or relative.startswith("/")
        or any(unicodedata.category(char).startswith("C") for char in relative)
    ):
        return None
    parts = relative.split("/")
    if len(parts) > limits.max_path_components or any(part in {"", ".", ".."} for part in parts):
        return None
    return parts


def _read_manifest(path: Path, limits: AuditLimits) -> tuple[bytes, list[dict], dict[str, str]]:
    try:
        with path.open("rb") as stream:
            data = stream.read(limits.max_manifest_bytes + 1)
    except OSError:
        raise AuditError("manifest_unavailable") from None
    if len(data) > limits.max_manifest_bytes:
        raise AuditError("manifest_byte_limit")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise AuditError("duplicate_json_key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise AuditError("invalid_manifest_json")

    try:
        manifest = json.loads(data, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except AuditError:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise AuditError("invalid_manifest_json") from None
    if not isinstance(manifest, dict) or type(manifest.get("manifest_version")) is not int or manifest["manifest_version"] != 2:
        raise AuditError("unsupported_manifest_version")
    tasks = manifest.get("tasks")
    if not isinstance(tasks, list) or not tasks or len(tasks) > limits.max_tasks:
        raise AuditError("invalid_manifest_tasks")
    selection = manifest.get("selection", {})
    if not isinstance(selection, dict):
        raise AuditError("invalid_manifest_selection")
    if "panel_count" in selection and (type(selection["panel_count"]) is not int or selection["panel_count"] != len(tasks)):
        raise AuditError("manifest_panel_count_mismatch")
    expected: dict[str, str] = {}
    task_ids: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict) or not isinstance(task.get("task_id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task["task_id"]):
            raise AuditError("invalid_manifest_task")
        if task["task_id"] in task_ids:
            raise AuditError("duplicate_task_id")
        task_ids.add(task["task_id"])
        for variant in VARIANTS:
            relative, sha = task.get(f"{variant}_path"), task.get(f"{variant}_sha256")
            try:
                safe = isinstance(relative, str) and _safe_parts(relative, limits) and relative.endswith(".dfy")
            except UnicodeError:
                safe = False
            if not safe:
                raise AuditError("unsafe_manifest_source_path")
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
                raise AuditError("invalid_manifest_digest")
            if relative in expected:
                raise AuditError("duplicate_manifest_source_path")
            expected[relative] = sha.lower()
    if len(expected) > limits.max_files:
        raise AuditError("manifest_file_limit")
    return data, tasks, expected


class _SourceReader:
    """Read regular files through the held root fd, without following links."""

    def __init__(self, root: Path, limits: AuditLimits):
        if os.name != "posix" or not all(hasattr(os, name) for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")):
            raise AuditError("secure_source_io_unavailable")
        self.limits = limits
        self.bytes_read = 0
        try:
            self.root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise AuditError("source_root_unavailable") from None

    def close(self):
        os.close(self.root_fd)

    def check_include_route(self, parent: str, target: str) -> str | None:
        """Reject links even in components subsequently cancelled by '..'."""
        descriptors: list[int] = []
        current = self.root_fd
        try:
            components = parent.split("/")[:-1] + target.split("/")[:-1]
            for component in components:
                if component in {"", "."}:
                    continue
                if component == "..":
                    if not descriptors:
                        return "include_escapes_source_root"
                    os.close(descriptors.pop())
                    current = descriptors[-1] if descriptors else self.root_fd
                    continue
                info = os.stat(component, dir_fd=current, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    return "symlink_not_followed"
                if not stat.S_ISDIR(info.st_mode):
                    return "non_directory_component"
                current = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                descriptors.append(current)
            return None
        except FileNotFoundError:
            return "missing_source"
        except PermissionError:
            return "unreadable_source"
        except OSError as error:
            return "symlink_not_followed" if error.errno == errno.ELOOP else "source_io_error"
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def read(self, relative: str) -> tuple[bytes | None, str | None]:
        parts = _safe_parts(relative, self.limits)
        if parts is None:
            return None, "unsafe_source_path"
        descriptors: list[int] = []
        parent = self.root_fd
        try:
            for component in parts[:-1]:
                info = os.stat(component, dir_fd=parent, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    return None, "symlink_not_followed"
                if not stat.S_ISDIR(info.st_mode):
                    return None, "non_directory_component"
                parent = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                descriptors.append(parent)
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                return None, "symlink_not_followed"
            if not stat.S_ISREG(info.st_mode):
                return None, "non_regular_source"
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            descriptors.append(descriptor)
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                return None, "non_regular_source"
            if (before.st_dev, before.st_ino) != (info.st_dev, info.st_ino):
                return None, "source_changed_during_read"
            if before.st_size > self.limits.max_file_bytes:
                return None, "file_byte_limit"
            if before.st_size > self.limits.max_total_source_bytes - self.bytes_read:
                return None, "total_source_byte_limit"
            chunks = []
            remaining = before.st_size
            while remaining:
                chunk = os.read(descriptor, min(65_536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                self.bytes_read += len(chunk)
                remaining -= len(chunk)
            after = os.fstat(descriptor)
            signature = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
            if remaining or signature(before) != signature(after):
                return None, "source_changed_during_read"
            return b"".join(chunks), None
        except FileNotFoundError:
            return None, "missing_source"
        except PermissionError:
            return None, "unreadable_source"
        except OSError as error:
            return None, "symlink_not_followed" if error.errno == errno.ELOOP else "source_io_error"
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)


def _include_edge(parent: str, include: _Include, limits: AuditLimits) -> dict:
    edge = {
        "status": "UNRESOLVED", "path": None, "sha256": None,
        "target_literal_sha256": None, "duplicate": False, "errors": {},
    }

    def fail(code: str, *, external: bool = False):
        edge["status"] = "EXTERNAL" if external else "UNRESOLVED"
        edge["errors"] = {code: 1}
        return edge

    if include.error:
        return fail(include.error)
    target = include.target
    if target is None:
        return fail("invalid_include_literal")
    edge["target_literal_sha256"] = _sha256(target.encode("utf-8"))
    if not target:
        return fail("empty_include_path")
    if len(target.encode("utf-8")) > limits.max_path_bytes or any(unicodedata.category(char).startswith("C") for char in target):
        return fail("unsafe_include_path")
    if len(target.split("/")) > limits.max_path_components:
        return fail("unsafe_include_path")
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", target):
        return fail("external_include_scheme", external=True)
    windows = PureWindowsPath(target)
    if target.startswith("/") or windows.drive or windows.root:
        return fail("absolute_include_path", external=True)
    if "\\" in target:
        return fail("unsupported_path_separator")
    if ":" in target:
        return fail("external_include_scheme", external=True)
    parts = parent.split("/")[:-1]
    for component in target.split("/"):
        if component in {"", "."}:
            continue
        if component == "..":
            if not parts:
                return fail("include_escapes_source_root", external=True)
            parts.pop()
        else:
            parts.append(component)
    relative = "/".join(parts)
    if _safe_parts(relative, limits) is None:
        return fail("unsafe_include_path")
    if not relative.endswith(".dfy"):
        return fail("unsupported_source_extension")
    edge["path"] = relative
    edge["status"] = "PENDING"
    return edge


def _new_record(path: str, expected: str | None) -> dict:
    return {
        "path": path, "expected_sha256": expected, "sha256": None, "bytes": None,
        "hash_binding": None, "counts": None, "scan_complete": False,
        "include_inventory_complete": False,
        "comment_only": None, "empty_or_whitespace_only": None, "errors": {},
        "includes": [], "dependency_closure_complete": False,
        "dependency_closure_sha256": None,
    }


def _finish_graph(rows: dict[str, dict]) -> None:
    """Iterative SCC and leaf processing keep arbitrarily deep graphs bounded."""
    adjacency = {
        path: sorted({edge["path"] for edge in row["includes"] if edge["status"] == "RESOLVED"})
        for path, row in rows.items()
    }
    reverse: dict[str, list[str]] = {path: [] for path in rows}
    for parent, children in adjacency.items():
        for child in children:
            reverse[child].append(parent)
    visited: set[str] = set()
    finished: list[str] = []
    for start in sorted(rows):
        if start in visited:
            continue
        visited.add(start)
        stack = [(start, iter(adjacency[start]))]
        while stack:
            current, children = stack[-1]
            child = next(children, None)
            if child is None:
                finished.append(current)
                stack.pop()
            elif child not in visited:
                visited.add(child)
                stack.append((child, iter(adjacency[child])))
    components: dict[str, int] = {}
    sizes: list[int] = []
    for start in reversed(finished):
        if start in components:
            continue
        component = len(sizes)
        pending = [start]
        components[start] = component
        size = 0
        while pending:
            current = pending.pop()
            size += 1
            for parent in reverse[current]:
                if parent not in components:
                    components[parent] = component
                    pending.append(parent)
        sizes.append(size)
    for parent, row in rows.items():
        for edge in row["includes"]:
            child = edge["path"]
            if edge["status"] == "RESOLVED" and components[parent] == components[child] and (sizes[components[parent]] > 1 or parent == child):
                edge["status"] = "CYCLIC"
                edge["errors"] = {"cyclic_include": 1}
    remaining = {path: len(children) for path, children in adjacency.items()}
    leaves = deque(sorted(path for path, count in remaining.items() if count == 0))
    while leaves:
        path = leaves.popleft()
        row = rows[path]
        complete = row["scan_complete"] and not row["errors"] and all(
            edge["status"] == "RESOLVED" and rows[edge["path"]]["dependency_closure_complete"]
            for edge in row["includes"]
        )
        row["dependency_closure_complete"] = bool(complete)
        if complete:
            binding = {
                "path": path, "sha256": row["sha256"],
                "includes": [{
                    "path": edge["path"], "sha256": edge["sha256"],
                    "dependency_closure_sha256": rows[edge["path"]]["dependency_closure_sha256"],
                } for edge in row["includes"]],
            }
            row["dependency_closure_sha256"] = _sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        for parent in reverse[path]:
            remaining[parent] -= 1
            if remaining[parent] == 0:
                leaves.append(parent)


def _flags(row: dict) -> dict:
    counts = row["counts"]
    result = {
        name: (True if counts[key] else False if row["scan_complete"] else None) if counts is not None else None
        for name, key in FLAG_COUNTS.items()
    }
    result["comment_only"] = row["comment_only"]
    # Prefix observations are retained, while this flag distinguishes incomplete scans.
    result["lexical_scan_incomplete"] = not row["scan_complete"]
    return result


def _group_summary(group: list[dict]) -> dict:
    totals = _counts()
    flags: Counter = Counter()
    for row in group:
        if row["counts"] is not None:
            for key, count in row["counts"].items():
                totals[key] += count
        flags.update(name for name, value in row["diagnostic_flags"].items() if value is True)
    return {
        "files": len(group), "counts": totals,
        "files_with_errors": sum(bool(row["errors"]) for row in group),
        "comment_only_files": sum(row["comment_only"] is True for row in group),
        "empty_or_whitespace_only_files": sum(row["empty_or_whitespace_only"] is True for row in group),
        "diagnostic_flag_counts": {name: flags[name] for name in (*FLAG_COUNTS, "comment_only", "lexical_scan_incomplete")},
    }


def audit_manifest(manifest_path: str | Path, source_root: str | Path, *, limits: AuditLimits | None = None) -> dict:
    """Audit every manifest pair and its bounded, root-confined include graph."""
    limits = _checked_limits(limits)
    manifest_data, tasks, expected = _read_manifest(Path(manifest_path), limits)
    rows = {path: _new_record(path, expected[path]) for path in sorted(expected)}
    pending = deque(rows)
    include_count = 0
    reader = _SourceReader(Path(source_root), limits)
    try:
        while pending:
            path = pending.popleft()
            row = rows[path]
            data, read_error = reader.read(path)
            if read_error:
                row["errors"] = {read_error: 1}
                continue
            assert data is not None
            row["sha256"], row["bytes"] = _sha256(data), len(data)
            if row["expected_sha256"] is not None and row["sha256"] != row["expected_sha256"]:
                row["errors"] = {"manifest_digest_mismatch": 1}
                continue
            row["hash_binding"] = "manifest_match" if row["expected_sha256"] else "observed_dependency"
            try:
                text = data.decode("utf-8-sig")
            except UnicodeError:
                row["errors"] = {"invalid_utf8": 1}
                continue
            scanned = _scan_source(text, limits)
            row.update(scanned.public())
            errors = Counter(row["errors"])
            seen: set[tuple[str, str]] = set()
            for include in scanned.includes:
                if include_count >= limits.max_include_edges:
                    errors["total_include_limit"] += 1
                    row["counts"]["unexpanded_include_directives"] += 1
                    continue
                include_count += 1
                edge = _include_edge(path, include, limits)
                if edge["status"] == "PENDING":
                    route_error = reader.check_include_route(path, include.target)
                    if route_error:
                        edge["status"] = "UNRESOLVED"
                        edge["errors"] = {route_error: 1}
                key = ("path", edge["path"]) if edge["path"] is not None else ("literal", edge["target_literal_sha256"])
                if key[1] is not None:
                    edge["duplicate"] = key in seen
                    seen.add(key)
                if edge["status"] == "PENDING" and edge["path"] not in rows:
                    if len(rows) >= limits.max_files:
                        edge["status"] = "UNRESOLVED"
                        edge["errors"] = {"file_count_limit": 1}
                    else:
                        rows[edge["path"]] = _new_record(edge["path"], expected.get(edge["path"]))
                        pending.append(edge["path"])
                row["includes"].append(edge)
            row["errors"] = dict(sorted(errors.items()))
        bytes_read = reader.bytes_read
    finally:
        reader.close()
    for row in rows.values():
        for edge in row["includes"]:
            if edge["status"] != "PENDING":
                continue
            dependency = rows[edge["path"]]
            if dependency["hash_binding"] is not None:
                edge["status"], edge["sha256"] = "RESOLVED", dependency["sha256"]
            else:
                edge["status"] = "UNRESOLVED"
                edge["errors"] = dict(dependency["errors"])
    _finish_graph(rows)
    for row in rows.values():
        row["diagnostic_flags"] = _flags(row)
    pairs = []
    for task in tasks:
        truth, hints = (rows[task[f"{variant}_path"]] for variant in VARIANTS)
        complete = truth["scan_complete"] and hints["scan_complete"]
        values = [row["counts"]["decreases_star"] if row["counts"] is not None else None for row in (truth, hints)]
        pairs.append({
            "task_id": task["task_id"],
            "ground_truth_path": truth["path"], "hints_removed_path": hints["path"],
            "decreases_star": {
                "ground_truth": values[0], "hints_removed": values[1],
                "hints_removed_minus_ground_truth": values[1] - values[0] if complete else None,
                "comparison_complete": bool(complete),
            },
            "diagnostic_flags": {
                "assume_token_count_differs": truth["counts"]["assume_tokens"] != hints["counts"]["assume_tokens"] if complete else None,
                "decreases_star_count_differs": values[0] != values[1] if complete else None,
                "comment_only_status_differs": truth["comment_only"] != hints["comment_only"] if complete else None,
                "verification_attribute_counts_differ": any(truth["counts"][key] != hints["counts"][key] for key in ("verify_false_attributes", "axiom_attributes", "options_attributes", "extern_attributes")) if complete else None,
            },
        })
    ordered = [rows[path] for path in sorted(rows)]
    aggregate = _group_summary(ordered)
    file_errors: Counter = Counter()
    include_errors: Counter = Counter()
    statuses: Counter = Counter()
    for row in ordered:
        file_errors.update(row["errors"])
        for edge in row["includes"]:
            include_errors.update(edge["errors"])
            statuses[edge["status"]] += 1
    aggregate.update({
        "tasks": len(tasks), "manifest_files": len(expected),
        "dependency_files": len(rows) - len(expected),
        "files_hashed": sum(row["sha256"] is not None for row in ordered),
        "files_scanned": sum(row["counts"] is not None for row in ordered),
        "files_with_complete_include_inventory": sum(row["include_inventory_complete"] for row in ordered),
        "files_with_complete_dependency_closure": sum(row["dependency_closure_complete"] for row in ordered),
        "source_bytes_read": bytes_read,
        "file_error_counts": dict(sorted(file_errors.items())),
        "include_error_counts": dict(sorted(include_errors.items())),
        "include_status_counts": {status: statuses[status] for status in INCLUDE_STATUSES},
        "duplicate_include_directives": sum(edge["duplicate"] for row in ordered for edge in row["includes"]),
        "pairs_with_complete_decreases_comparison": sum(pair["decreases_star"]["comparison_complete"] for pair in pairs),
        "pairs_with_decreases_star_differences": sum(pair["diagnostic_flags"]["decreases_star_count_differs"] is True for pair in pairs),
        "by_variant": {variant: _group_summary([rows[task[f"{variant}_path"]] for task in tasks]) for variant in VARIANTS},
    })
    return {
        "audit_schema_version": 1, "audit_kind": "bounded_lexical_source_audit",
        "audit_complete": all(row["dependency_closure_complete"] for row in ordered),
        "include_inventory_complete": all(row["include_inventory_complete"] for row in ordered),
        "dependency_resolution_complete": all(
            row["include_inventory_complete"] and row["hash_binding"] is not None
            and not row["counts"]["unexpanded_include_directives"]
            and all(edge["status"] == "RESOLVED" for edge in row["includes"])
            for row in ordered
        ),
        "manifest_sha256": _sha256(manifest_data), "limits": asdict(limits),
        "interpretation": [
            "Diagnostic findings do not admit, reject, or remove tasks.",
            "Lexical counts and limited syntax checks do not establish semantic or specification preservation or soundness.",
            "Manifest source digests are checked against expected values. Dependency digests bind observed bytes only.",
            "Incomplete scans retain prefix counts. Pair differences are reported only for two complete lexical scans.",
            "include_inventory_complete means all bytes were tokenized with unambiguous comment/literal masking and every include keyword was counted, including attribute payloads. It does not establish valid syntax or transitive dependency resolution.",
            "dependency_resolution_complete separately requires complete inventories in all discovered files, hash binding, no omitted include expansion, and no unresolved, external, or cyclic edges. Delimiter diagnostics alone do not make this flag false.",
            "A complete closure digest binds the source and every resolved transitive include, with no unresolved edges or cycles.",
            "Symlinks and non-.dfy dependencies are reported without reading their contents.",
        ],
        "execution": {"network_calls": 0, "model_api_calls": 0, "verifier_calls": 0},
        "aggregate": aggregate, "file_records": ordered, "pair_records": pairs,
    }


def _write_report(path: Path, report: dict) -> None:
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, path)
        temporary = None
    except OSError:
        raise AuditError("output_unavailable") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output == args.manifest.resolve() or output.is_relative_to(args.source_root.resolve()) or args.output.is_symlink():
            raise AuditError("unsafe_output_path")
        report = audit_manifest(args.manifest, args.source_root)
        _write_report(args.output, report)
    except (AuditError, OSError, RuntimeError) as error:
        code = str(error) if isinstance(error, AuditError) else "audit_io_error"
        print(json.dumps({"error": code}), file=sys.stderr)
        return 2
    print(json.dumps({
        "audit_complete": report["audit_complete"],
        "include_inventory_complete": report["include_inventory_complete"],
        "dependency_resolution_complete": report["dependency_resolution_complete"],
        "aggregate": report["aggregate"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
