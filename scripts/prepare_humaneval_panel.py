#!/usr/bin/env python3
"""Prepare a pinned, metadata-only HumanEval panel without executing source code."""

from __future__ import annotations

import argparse
import hashlib
import json
import keyword
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from typing import Iterable
import urllib.error
import urllib.parse
import urllib.request
import zlib


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPOSITORY = "openai/human-eval"
SOURCE_COMMIT = "b9453e8f1865df0a0057a1383767caa400acfbcf"
SOURCE_BASE_URL = f"https://raw.githubusercontent.com/{SOURCE_REPOSITORY}/{SOURCE_COMMIT}"
SOURCE_URL = f"{SOURCE_BASE_URL}/data/HumanEval.jsonl.gz"
LICENSE_URL = f"{SOURCE_BASE_URL}/LICENSE"
# Observed over verified TLS at the immutable public URLs, then validated locally.
EXPECTED_GZIP_SHA256 = "b796127e635a67f93fb35c04f4cb03cf06f38c8072ee7cee8833d7bee06979ef"
EXPECTED_LICENSE_SHA256 = "bcba3de214851cce46ed5af42d6698044616eeace887c3231bc7a20474ab639e"
EXPECTED_RECORDS = 164
MAX_COMPRESSED_BYTES = 2 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024
MAX_LINE_BYTES = 256 * 1024
MAX_FIELD_BYTES = 128 * 1024
MAX_LICENSE_BYTES = 16 * 1024
READ_CHUNK_BYTES = 64 * 1024
NETWORK_TIMEOUT_SECONDS = 30
NETWORK_DEADLINE_SECONDS = 120
SELECTED_TASKS = (
    (5, "intersperse"),
    (6, "parse_nested_parens"),
    (7, "filter_by_substring"),
    (8, "sum_product"),
    (12, "longest"),
    (14, "all_prefixes"),
    (15, "string_sequence"),
    (18, "how_many_times"),
    (26, "remove_duplicates"),
    (29, "filter_by_prefix"),
    (33, "sort_third"),
    (37, "sort_even"),
    (40, "triples_sum_to_zero"),
    (43, "pairs_sum_to_zero"),
    (48, "is_palindrome"),
    (56, "correct_bracketing"),
    (58, "common"),
    (62, "derivative"),
)
REQUIRED_FIELDS = frozenset(
    {"task_id", "prompt", "entry_point", "canonical_solution", "test"}
)
TEXT_FIELDS = ("prompt", "canonical_solution", "test")
MIT_LICENSE_TEXT = '''The MIT License

Copyright (c) OpenAI (https://openai.com)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
'''


class PreparationError(ValueError):
    """A source, transport, or destination failed validation."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise PreparationError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise PreparationError("nonfinite JSON constant")


def parse_records(compressed: bytes) -> tuple[dict[str, dict[str, str]], bytes]:
    """Bound a single gzip member and validate every record as inert UTF-8 data."""
    if type(compressed) is not bytes or not compressed:
        raise PreparationError("source must contain gzip bytes")
    if len(compressed) > MAX_COMPRESSED_BYTES:
        raise PreparationError("compressed source exceeds byte limit")
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decoder.decompress(compressed, MAX_DECOMPRESSED_BYTES + 1)
    except zlib.error as exc:
        raise PreparationError("invalid gzip data or checksum") from exc
    if len(raw) > MAX_DECOMPRESSED_BYTES or decoder.unconsumed_tail:
        raise PreparationError("decompressed source exceeds byte limit")
    if not decoder.eof:
        raise PreparationError("truncated gzip source")
    if decoder.unused_data:
        raise PreparationError("trailing data or multiple gzip members")
    lines = raw.splitlines()
    if len(lines) != EXPECTED_RECORDS:
        raise PreparationError("source must contain exactly 164 JSONL records")
    by_id = {}
    for line in lines:
        if not line or len(line) > MAX_LINE_BYTES:
            raise PreparationError("empty or oversized JSONL record")
        try:
            record = json.loads(
                line.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise PreparationError("malformed UTF-8 JSONL record") from exc
        if type(record) is not dict or set(record) != REQUIRED_FIELDS:
            raise PreparationError("record must have exactly the five required fields")
        for value in record.values():
            if type(value) is not str or not value or "\x00" in value:
                raise PreparationError("all record fields must be nonempty strings without NUL")
            try:
                length = len(value.encode("utf-8"))
            except UnicodeError as exc:
                raise PreparationError("record contains invalid Unicode") from exc
            if length > MAX_FIELD_BYTES:
                raise PreparationError("record field exceeds byte limit")
        task_id = record["task_id"]
        match = re.fullmatch(r"HumanEval/(0|[1-9][0-9]{0,2})", task_id)
        if not match or int(match.group(1)) >= EXPECTED_RECORDS:
            raise PreparationError("invalid HumanEval task ID")
        if task_id in by_id:
            raise PreparationError("duplicate HumanEval task ID")
        entry_point = record["entry_point"]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", entry_point) or keyword.iskeyword(entry_point):
            raise PreparationError("invalid Python entry point identifier")
        by_id[task_id] = record
    if set(by_id) != {f"HumanEval/{i}" for i in range(EXPECTED_RECORDS)}:
        raise PreparationError("task IDs must cover HumanEval/0 through HumanEval/163")
    for task_number, entry_point in SELECTED_TASKS:
        if by_id[f"HumanEval/{task_number}"]["entry_point"] != entry_point:
            raise PreparationError("selected task entry point differs from the source audit")
    return by_id, raw


def validate_license(license_bytes: bytes) -> None:
    if type(license_bytes) is not bytes or not 0 < len(license_bytes) <= MAX_LICENSE_BYTES:
        raise PreparationError("missing or oversized upstream LICENSE")
    try:
        normalized = " ".join(license_bytes.decode("utf-8").split())
    except UnicodeError as exc:
        raise PreparationError("upstream LICENSE must be UTF-8") from exc
    if normalized != " ".join(MIT_LICENSE_TEXT.split()):
        raise PreparationError("upstream LICENSE differs from the complete OpenAI MIT license")


def build_manifest(compressed: bytes, license_bytes: bytes) -> dict:
    validate_license(license_bytes)
    records, raw = parse_records(compressed)
    for data, expected, label in (
        (compressed, EXPECTED_GZIP_SHA256, "compressed source"),
        (license_bytes, EXPECTED_LICENSE_SHA256, "LICENSE"),
    ):
        if sha256(data) != expected:
            raise PreparationError(f"{label} SHA-256 differs from the pinned source")
    tasks = []
    for task_number, entry_point in SELECTED_TASKS:
        record = records[f"HumanEval/{task_number}"]
        item = {"task_id": record["task_id"], "entry_point": entry_point}
        for field in TEXT_FIELDS:
            encoded = record[field].encode("utf-8")
            item[field] = {
                "sha256": sha256(encoded),
                "utf8_bytes": len(encoded),
                "characters": len(record[field]),
            }
        tasks.append(item)
    return {
        "schema_version": 1,
        "dataset": "HumanEval",
        "purpose": "exploratory functional checking",
        "source": {
            "repository": SOURCE_REPOSITORY,
            "revision": SOURCE_COMMIT,
            "url": SOURCE_URL,
            "compressed_sha256": sha256(compressed),
            "compressed_bytes": len(compressed),
            "jsonl_sha256": sha256(raw),
            "jsonl_bytes": len(raw),
            "record_count": len(records),
        },
        "license": {
            "spdx_id": "MIT",
            "url": LICENSE_URL,
            "sha256": sha256(license_bytes),
            "bytes": len(license_bytes),
            "preserved_at": f"runs/humaneval/{SOURCE_COMMIT}/LICENSE",
        },
        "selection": {
            "method": "fixed screened task IDs in ascending numeric order",
            "audit": "docs/EXTERNAL_DATASET_FEASIBILITY_2026_12_27.md",
            "panel_count": len(tasks),
            "depends_on_model_outputs": False,
        },
        "tasks": tasks,
        "validation": {
            "dataset_code_executed": False,
            "dataset_code_imported": False,
            "model_api_requests": 0,
            "formal_proof": False,
            "independent_intent_validation": False,
            "task_admission_claim": False,
            "sandbox_validated": False,
        },
        "limitations": [
            "Finite upstream tests cannot establish correctness for all inputs.",
            "Prompts, reference implementations, and tests share one benchmark release.",
            "The screened panel has no independent intent adjudication or admission claim.",
            "HumanEval training-data contamination is possible.",
            "Generated Python execution remains blocked by an unproven local sandbox.",
        ],
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        raise PreparationError("HTTP redirects are disabled")


def _anonymous_https_proxy() -> dict[str, str]:
    proxy = urllib.request.getproxies().get("https")
    if not proxy:
        return {}
    try:
        parsed = urllib.parse.urlsplit(proxy)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or any(character.isspace() for character in proxy)):
            raise PreparationError("only anonymous HTTP(S) proxy configuration is supported")
        parsed.port
    except ValueError as exc:
        raise PreparationError("invalid anonymous HTTPS proxy configuration") from exc
    return {"https": proxy}


def fetch_public_file(url: str, limit: int) -> bytes:
    """Fetch one allowlisted raw file over verified TLS without authentication."""
    allowed = {SOURCE_URL: MAX_COMPRESSED_BYTES, LICENSE_URL: MAX_LICENSE_BYTES}
    if url not in allowed or limit != allowed[url]:
        raise PreparationError("fetch target or byte limit is outside the pinned allowlist")
    context = ssl.create_default_context()
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise PreparationError("verified TLS is required")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(_anonymous_https_proxy()),
        urllib.request.HTTPSHandler(context=context),
        _NoRedirect(),
    )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "U-CODE-HumanEval-preparer/1", "Accept-Encoding": "identity"},
    )
    deadline = time.monotonic() + NETWORK_DEADLINE_SECONDS
    try:
        with opener.open(request, timeout=NETWORK_TIMEOUT_SECONDS) as response:
            if response.status != 200 or response.geturl() != url:
                raise PreparationError("unexpected pinned source HTTP response")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise PreparationError("HTTP content encoding is disabled")
            declared = response.headers.get("Content-Length")
            if declared is not None and (
                not re.fullmatch(r"[0-9]{1,12}", declared) or int(declared) > limit
            ):
                raise PreparationError("invalid or oversized HTTP Content-Length")
            result = bytearray()
            while True:
                if time.monotonic() > deadline:
                    raise PreparationError("pinned source fetch exceeded time limit")
                chunk = response.read(min(READ_CHUNK_BYTES, limit + 1 - len(result)))
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > limit:
                    raise PreparationError("HTTP source exceeds byte limit")
            if declared is not None and len(result) != int(declared):
                raise PreparationError("HTTP Content-Length does not match the received bytes")
            return bytes(result)
    except (OSError, urllib.error.URLError) as exc:
        raise PreparationError("pinned public source fetch failed") from exc


def fetch_public_file_with_curl(url: str, limit: int) -> bytes:
    """Use explicitly selected native curl with verified TLS and bounded output."""
    allowed = {SOURCE_URL: MAX_COMPRESSED_BYTES, LICENSE_URL: MAX_LICENSE_BYTES}
    if url not in allowed or limit != allowed[url]:
        raise PreparationError("fetch target or byte limit is outside the pinned allowlist")
    proxy = _anonymous_https_proxy().get("https", "")
    command = [
        "curl", "--disable", "--silent", "--show-error", "--fail",
        "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "0",
        "--no-insecure", "--no-netrc", "--proxy", proxy,
        "--connect-timeout", str(NETWORK_TIMEOUT_SECONDS),
        "--max-time", str(NETWORK_DEADLINE_SECONDS),
        "--max-filesize", str(limit),
        "--header", "Accept-Encoding: identity",
        "--user-agent", "U-CODE-HumanEval-preparer/1",
        "--write-out", "\n%{http_code}", "--url", url,
    ]
    try:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                # Reserve four bytes for the HTTP status trailer and one for overflow.
                result = process.stdout.read(limit + 5)
                if len(result) > limit + 4:
                    raise PreparationError("HTTP source exceeds byte limit")
                status = process.wait(timeout=NETWORK_TIMEOUT_SECONDS)
                if status != 0:
                    raise PreparationError(f"verified native curl fetch failed (exit {status})")
                if not result.endswith(b"\n200"):
                    raise PreparationError("unexpected pinned source HTTP response")
                return result[:-4]
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PreparationError("verified native curl fetch failed") from exc


def checked_path(value: str | Path) -> Path:
    """Reject traversal, forbidden locations, and existing symlink components."""
    text = os.fspath(value)
    if not text or "\\" in text or "\x00" in text:
        raise PreparationError("unsafe filesystem path")
    candidate = Path(text)
    if any(part == ".." for part in candidate.parts):
        raise PreparationError("path traversal is disabled")
    if any(part.casefold() == "private-api" or part.casefold().startswith(".env")
           for part in candidate.parts):
        raise PreparationError("forbidden filesystem location")
    absolute = Path(os.path.abspath(candidate))
    for component in (*reversed(absolute.parents), absolute):
        try:
            mode = component.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise PreparationError("symlink filesystem paths are disabled")
    return absolute


def read_bounded(path: Path, limit: int) -> bytes:
    path = checked_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise PreparationError("input must be a regular file")
            if info.st_size > limit:
                raise PreparationError("local file exceeds byte limit")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise PreparationError("local file exceeds byte limit")
            return data
    except OSError as exc:
        raise PreparationError("cannot read required local file") from exc


def _aliases(first: Path, second: Path) -> bool:
    if first == second:
        return True
    try:
        return first.samefile(second)
    except FileNotFoundError:
        return False


def validate_layout(output: Path, gzip_path: Path, license_path: Path,
                    inputs: tuple[Path, Path]) -> None:
    if _aliases(inputs[0], inputs[1]):
        raise PreparationError("source and license input paths collide")
    for source in (gzip_path, license_path, *inputs):
        if _aliases(output, source) or output in source.parents or source in output.parents:
            raise PreparationError("output path collides with a source or license path")
    if output.suffix != ".json":
        raise PreparationError("manifest output must have a .json suffix")
    if output.exists() and not output.is_file():
        raise PreparationError("manifest output must be a regular file")


def _check_publication(path: Path, data: bytes) -> None:
    checked_path(path)
    if path.exists() and read_bounded(path, len(data)) != data:
        raise PreparationError("existing destination differs from validated bytes")


def publish_bytes(path: Path, data: bytes) -> None:
    """Publish atomically without replacing an existing different file."""
    _check_publication(path, data)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    checked_path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".humaneval-", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path, follow_symlinks=False)
        except FileExistsError:
            _check_publication(path, data)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fetch", action="store_true", help="fetch only the two pinned public files")
    mode.add_argument("--source-gzip", help="use a local copy of the exact pinned gzip file")
    parser.add_argument("--license-file", help="local upstream LICENSE paired with --source-gzip")
    parser.add_argument("--fetch-transport", choices=("urllib", "curl"), default="urllib",
                        help="verified TLS transport used only with --fetch (default urllib)")
    parser.add_argument("--output", default=str(REPO_ROOT / "data/external_control/humaneval_panel_manifest.json"))
    args = parser.parse_args(argv)
    if (args.source_gzip is None) != (args.license_file is None):
        parser.error("--source-gzip and --license-file must be supplied together")
    if args.fetch_transport != "urllib" and not args.fetch:
        parser.error("--fetch-transport curl requires --fetch")
    try:
        cache = checked_path(REPO_ROOT / "runs/humaneval" / SOURCE_COMMIT)
        gzip_path = checked_path(cache / "HumanEval.jsonl.gz")
        license_path = checked_path(cache / "LICENSE")
        output = checked_path(args.output)
        inputs = (
            (checked_path(args.source_gzip), checked_path(args.license_file))
            if args.source_gzip is not None else (gzip_path, license_path)
        )
        validate_layout(output, gzip_path, license_path, inputs)
        if args.fetch:
            fetcher = fetch_public_file_with_curl if args.fetch_transport == "curl" else fetch_public_file
            compressed = fetcher(SOURCE_URL, MAX_COMPRESSED_BYTES)
            license_bytes = fetcher(LICENSE_URL, MAX_LICENSE_BYTES)
        else:
            compressed = read_bounded(inputs[0], MAX_COMPRESSED_BYTES)
            license_bytes = read_bounded(inputs[1], MAX_LICENSE_BYTES)
        manifest = build_manifest(compressed, license_bytes)
        encoded = (json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        for path, data in ((license_path, license_bytes), (gzip_path, compressed), (output, encoded)):
            _check_publication(path, data)
        publish_bytes(license_path, license_bytes)
        publish_bytes(gzip_path, compressed)
        publish_bytes(output, encoded)
    except (PreparationError, OSError) as exc:
        print(f"HumanEval preparation failed. {exc}", file=sys.stderr)
        return 2
    print(f"Prepared {len(SELECTED_TASKS)} metadata-only task records at {output}")
    print(f"Source SHA-256 {manifest['source']['compressed_sha256']}")
    print(f"JSONL SHA-256 {manifest['source']['jsonl_sha256']}")
    print(f"LICENSE SHA-256 {manifest['license']['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
