"""Verify a review ZIP against its in-archive SHA-256 manifest.

The verifier reads members directly from the ZIP and never extracts them. The
manifest is treated as the bundle's inventory, so every non-manifest member
must occur exactly once in it and every manifest entry must occur exactly once
in the ZIP.

Run with ``python -m scripts.verify_review_bundle PATH_TO_ZIP``.
"""
from __future__ import annotations

import argparse
import ast
from collections.abc import Iterator
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import unicodedata
import zipfile


MANIFEST_NAME = "MANIFEST.sha256.json"
MANIFEST_FORMAT = "anonymous-review-artifact-manifest-v1"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_CHUNK_SIZE = 1024 * 1024
_SCAN_OVERLAP = 2048

_CONFERENCE_URL_RE = re.compile(
    rb"(?i)\bhttps?://(?:conf\.researchr\.org(?:[/?#]|\b)[^\s\"'<>]*|"
    rb"[^\s\"'<>]{0,512}(?<![a-z0-9])(?:conference|icse|ase|fse|esem)"
    rb"(?![a-z0-9])[^\s\"'<>]*)"
)
_ISO_DATE_RE = re.compile(rb"(?<![0-9])20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])(?![0-9])")
_LOCAL_PATH_RE = re.compile(
    rb"(?i)(?:/(?:Users|home)/[A-Za-z0-9._-]{1,128}(?:/[^\s\"'<>]*)?|"
    rb"[A-Z]:[\\/]Users[\\/][A-Za-z0-9._-]{1,128}(?:[\\/][^\s\"'<>]*)?|"
    rb"~[\\/][^\s\"'<>]+)"
)
_EMAIL_RE = re.compile(
    rb"(?i)(?<![a-z0-9._%+-])[a-z0-9._%+-]{1,64}@"
    rb"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(?![a-z0-9-])"
)
_CREDENTIAL_RE = re.compile(
    rb"(?i)(?<![a-z0-9])(?:"
    rb"sk-(?:ant-)?[a-z0-9_-]{16,}|"
    rb"AIza[0-9a-z_-]{30,}|"
    rb"AKIA[0-9A-Z]{16}|"
    rb"gh[pousr]_[a-z0-9]{20,}|"
    rb"github_pat_[a-z0-9_]{20,}|"
    rb"xox[baprs]-[a-z0-9-]{16,}|"
    rb"bearer\s+[a-z0-9._~+/=-]{16,}|"
    rb"(?:api[_-]?key|access[_-]?token|secret|password)\s*[:=]\s*[\"']?"
    rb"(?!redacted\b|placeholder\b|your[_ -]?key\b|none\b|null\b)"
    rb"[a-z0-9/+=_-]{12,}"
    rb")(?![a-z0-9])"
)
_CONTENT_CHECKS: tuple[tuple[re.Pattern[bytes], str], ...] = (
    (_CONFERENCE_URL_RE, "conference URL"),
    (_ISO_DATE_RE, "ISO date"),
    # BEGIN repository-only checks
    (re.compile(rb"(?i)u[-_ ]?code|rocky5502"), "known project or repository marker"),
    # END repository-only checks
    (_LOCAL_PATH_RE, "local user path"),
    (_EMAIL_RE, "email address"),
    (_CREDENTIAL_RE, "credential-shaped token"),
)


def _static_string(node: ast.AST) -> str | bytes | None:
    """Resolve literal concatenation only. Never evaluate Python expressions."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_string(node.left)
        right = _static_string(node.right)
        if isinstance(left, str) and isinstance(right, str):
            return left + right
        if isinstance(left, bytes) and isinstance(right, bytes):
            return left + right
    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join" and not node.keywords and len(node.args) == 1
        and isinstance(node.args[0], (ast.List, ast.Tuple))
    ):
        separator = _static_string(node.func.value)
        if separator in ("", "-", "_", " ", b"", b"-", b"_", b" "):
            parts = [_static_string(item) for item in node.args[0].elts]
            if all(type(item) is type(separator) for item in parts):
                return separator.join(parts)
    return None


def python_literals(source: bytes, name: str) -> Iterator[bytes]:
    """Inspect decoded strings, including adjacent literals, without importing a member."""
    try:
        pending = [ast.parse(source, filename=name)]
        while pending:
            node = pending.pop()
            value = _static_string(node)
            if value is None:
                pending.extend(ast.iter_child_nodes(node))
            elif isinstance(value, str):
                yield unicodedata.normalize("NFKC", value).encode("utf-8", "surrogatepass")
            else:
                yield value
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError(f"cannot inspect Python literals in {name}") from exc


def _content_issue(payload: bytes) -> str | None:
    for pattern, description in _CONTENT_CHECKS:
        if pattern.search(payload):
            return description
    return None


def _safe_member_path(name: str) -> str:
    """Validate a canonical relative POSIX path suitable as a ZIP file name."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"invalid archive path: {name!r}")
    if "\\" in name or name.startswith("/") or name.endswith("/"):
        raise ValueError(f"unsafe archive path: {name!r}")
    if any(unicodedata.category(char) == "Cc" for char in name):
        raise ValueError(f"control character in archive path: {name!r}")

    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"unsafe archive path: {name!r}")
    if any(":" in part for part in parts):
        raise ValueError(f"drive-like or colon-containing archive path: {name!r}")

    path = PurePosixPath(name)
    if path.is_absolute() or path.as_posix() != name:
        raise ValueError(f"archive path is not normalized: {name!r}")
    normalized_name = unicodedata.normalize("NFKC", name).encode("utf-8")
    if issue := _content_issue(normalized_name):
        raise ValueError(f"non-neutral archive member path contains {issue}: {name!r}")
    return name


def _load_manifest(payload: bytes) -> list[dict[str, object]]:
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manifest is not valid UTF-8 JSON") from exc

    if not isinstance(document, dict):
        raise ValueError("manifest root must be a JSON object")
    if set(document) != {"format", "manifest_self_hash", "files"}:
        raise ValueError("manifest has missing or unexpected fields")
    if document["format"] != MANIFEST_FORMAT:
        raise ValueError("unsupported manifest format")
    if document["manifest_self_hash"] is not None:
        raise ValueError("manifest_self_hash must be null")
    rows = document["files"]
    if not isinstance(rows, list):
        raise ValueError("manifest files must be a list")

    seen: set[str] = set()
    validated: list[dict[str, object]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"path", "size_bytes", "sha256"}:
            raise ValueError(f"manifest row {index} has missing or unexpected fields")
        name = _safe_member_path(row["path"])
        if name == MANIFEST_NAME:
            raise ValueError("manifest must not list itself")
        if name in seen:
            raise ValueError(f"manifest contains duplicate path: {name}")
        size = row["size_bytes"]
        if type(size) is not int or size < 0:
            raise ValueError(f"invalid manifest size for {name}")
        digest = row["sha256"]
        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
            raise ValueError(f"invalid SHA-256 digest for {name}")
        seen.add(name)
        validated.append({"path": name, "size_bytes": size, "sha256": digest})
    return validated


def _check_regular_file(info: zipfile.ZipInfo) -> None:
    if info.is_dir():
        raise ValueError(f"directory entries are not allowed: {info.filename!r}")
    mode = (info.external_attr >> 16) & 0xFFFF
    file_type = stat.S_IFMT(mode)
    if file_type not in (0, stat.S_IFREG):
        raise ValueError(f"non-regular ZIP member is not allowed: {info.filename!r}")


def _measure_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> tuple[int, str]:
    size = 0
    digest = hashlib.sha256()
    overlap = b""
    python_source = bytearray() if info.filename.lower().endswith(".py") else None
    with archive.open(info, "r") as stream:
        while chunk := stream.read(_CHUNK_SIZE):
            size += len(chunk)
            digest.update(chunk)
            scan = overlap + chunk
            if issue := _content_issue(scan):
                raise ValueError(f"archive member contains {issue}: {info.filename}")
            overlap = scan[-_SCAN_OVERLAP:]
            if python_source is not None:
                python_source.extend(chunk)
    if python_source is not None:
        for literal in python_literals(bytes(python_source), info.filename):
            if issue := _content_issue(literal):
                raise ValueError(f"Python literal contains {issue}: {info.filename}")
    return size, digest.hexdigest()


def verify_review_bundle(path: Path | str) -> dict[str, int]:
    """Validate ZIP member names, exact inventory, sizes, and SHA-256 hashes."""
    archive_path = Path(path)
    try:
        with zipfile.ZipFile(archive_path, mode="r") as archive:
            if archive.comment:
                raise ValueError("ZIP archive comment must be empty")
            infos = archive.infolist()
            names: list[str] = []
            by_name: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                original_name = getattr(info, "orig_filename", info.filename)
                name = _safe_member_path(original_name)
                if name != info.filename:
                    raise ValueError(f"ZIP member name was altered while reading: {name!r}")
                if name in by_name:
                    raise ValueError(f"archive contains duplicate member: {name}")
                _check_regular_file(info)
                names.append(name)
                by_name[name] = info

            if MANIFEST_NAME not in by_name:
                raise ValueError(f"archive is missing {MANIFEST_NAME}")
            try:
                manifest_payload = archive.read(by_name[MANIFEST_NAME])
            except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                raise ValueError("could not read manifest member") from exc
            rows = _load_manifest(manifest_payload)
            expected = {str(row["path"]) for row in rows} | {MANIFEST_NAME}
            actual = set(names)
            extra = sorted(actual - expected)
            missing = sorted(expected - actual)
            if extra:
                raise ValueError(f"archive has unlisted member(s): {', '.join(extra)}")
            if missing:
                raise ValueError(f"archive is missing listed member(s): {', '.join(missing)}")

            for row in rows:
                name = str(row["path"])
                try:
                    actual_size, actual_digest = _measure_member(archive, by_name[name])
                except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                    raise ValueError(f"could not read archive member: {name}") from exc
                if actual_size != row["size_bytes"]:
                    raise ValueError(f"manifest size mismatch: {name}")
                if actual_digest != row["sha256"]:
                    raise ValueError(f"manifest hash mismatch: {name}")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"not a readable ZIP archive: {archive_path}") from exc
    except OSError as exc:
        raise ValueError(f"could not open ZIP archive: {archive_path}") from exc

    return {"members": len(names), "hashed_files": len(rows)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="review ZIP to verify")
    args = parser.parse_args(argv)
    try:
        result = verify_review_bundle(args.archive)
    except ValueError as exc:
        parser.exit(1, f"verification failed: {exc}\n")
    print(json.dumps({"verified": str(args.archive), **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
