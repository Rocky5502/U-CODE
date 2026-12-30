"""Offline and adversarial tests for the inert HumanEval metadata preparer."""

import contextlib
import gzip
import importlib.util
import io
import json
import os
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/prepare_humaneval_panel.py"
SPEC = importlib.util.spec_from_file_location("prepare_humaneval_panel_under_test", SCRIPT)
panel = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(panel)
PINNED_GZIP_SHA256 = panel.EXPECTED_GZIP_SHA256
PINNED_LICENSE_SHA256 = panel.EXPECTED_LICENSE_SHA256


def records():
    selected = dict(panel.SELECTED_TASKS)
    return [
        {
            "task_id": f"HumanEval/{index}",
            "entry_point": selected.get(index, f"function_{index}"),
            "prompt": f"PROMPT_SENTINEL_{index} é\n",
            "canonical_solution": f"REFERENCE_SENTINEL_{index}\nthis is inert data\n",
            "test": f"ORACLE_SENTINEL_{index}\nraise RuntimeError('must never execute')\n",
        }
        for index in range(164)
    ]


def source_bytes(rows=None):
    rows = records() if rows is None else rows
    raw = ("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n").encode()
    return gzip.compress(raw, mtime=0)


class FakeResponse(io.BytesIO):
    def __init__(self, data, url=panel.SOURCE_URL, status=200, headers=None):
        super().__init__(data)
        self.url = url
        self.status = status
        self.headers = {} if headers is None else headers

    def geturl(self):
        return self.url


class FakeProcess:
    def __init__(self, data=b"content\n200", status=0):
        self.stdout = io.BytesIO(data)
        self.status = status
        self.returncode = None
        self.killed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stdout.close()

    def wait(self, timeout=None):
        self.returncode = self.status
        return self.status

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class HumanEvalPanelTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="humaneval-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.compressed = source_bytes()
        self.license = panel.MIT_LICENSE_TEXT.encode()
        self.output = self.root / "data/external_control/humaneval_panel_manifest.json"
        self.cache = self.root / "runs/humaneval" / panel.SOURCE_COMMIT
        proxies = mock.patch.object(panel.urllib.request, "getproxies", return_value={})
        proxies.start()
        self.addCleanup(proxies.stop)
        for name, value in (
            ("REPO_ROOT", self.root),
            ("EXPECTED_GZIP_SHA256", panel.sha256(self.compressed)),
            ("EXPECTED_LICENSE_SHA256", panel.sha256(self.license)),
        ):
            patcher = mock.patch.object(panel, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self, args=()):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return panel.main(args)

    def populate_cache(self):
        self.cache.mkdir(parents=True)
        (self.cache / "HumanEval.jsonl.gz").write_bytes(self.compressed)
        (self.cache / "LICENSE").write_bytes(self.license)

    def assert_bad_source(self, compressed, message):
        with self.assertRaisesRegex(panel.PreparationError, message):
            panel.build_manifest(compressed, self.license)

    def test_manifest_contains_only_selected_metadata_and_exact_field_digests(self):
        manifest = panel.build_manifest(self.compressed, self.license)
        self.assertEqual(manifest["source"]["record_count"], 164)
        self.assertEqual(manifest["source"]["revision"], panel.SOURCE_COMMIT)
        self.assertEqual(manifest["license"]["spdx_id"], "MIT")
        expected = [(f"HumanEval/{i}", entry) for i, entry in panel.SELECTED_TASKS]
        self.assertEqual([(row["task_id"], row["entry_point"]) for row in manifest["tasks"]], expected)
        self.assertEqual(len(manifest["tasks"]), 18)
        encoded = json.dumps(manifest)
        for sentinel in ("PROMPT_SENTINEL", "REFERENCE_SENTINEL", "ORACLE_SENTINEL", "RuntimeError"):
            self.assertNotIn(sentinel, encoded)
        for row in manifest["tasks"]:
            original = records()[int(row["task_id"].split("/")[1])]
            self.assertEqual(set(row), {"task_id", "entry_point", *panel.TEXT_FIELDS})
            for field in panel.TEXT_FIELDS:
                self.assertEqual(row[field], {
                    "sha256": panel.sha256(original[field].encode()),
                    "utf8_bytes": len(original[field].encode()),
                    "characters": len(original[field]),
                })
        self.assertFalse(manifest["validation"]["formal_proof"])
        self.assertFalse(manifest["validation"]["independent_intent_validation"])
        self.assertFalse(manifest["validation"]["task_admission_claim"])
        self.assertFalse(manifest["validation"]["sandbox_validated"])

    def test_manifest_is_deterministic_and_has_no_run_timestamp(self):
        first = panel.build_manifest(self.compressed, self.license)
        second = panel.build_manifest(self.compressed, self.license)
        self.assertEqual(first, second)
        self.assertNotIn("timestamp", json.dumps(first))
        self.assertFalse(first["selection"]["depends_on_model_outputs"])

    def test_license_template_matches_the_actual_pinned_license_hash(self):
        self.assertEqual(panel.sha256(self.license), PINNED_LICENSE_SHA256)

    def test_checked_in_manifest_has_pinned_metadata_and_exact_selection(self):
        path = SCRIPT.parents[1] / "data/external_control/humaneval_panel_manifest.json"
        if not path.exists():
            self.skipTest("validated public manifest has not been prepared")
        manifest = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["source"]["compressed_sha256"], PINNED_GZIP_SHA256)
        self.assertEqual(manifest["license"]["sha256"], PINNED_LICENSE_SHA256)
        self.assertEqual(manifest["source"]["record_count"], 164)
        self.assertEqual([row["task_id"] for row in manifest["tasks"]],
                         [f"HumanEval/{number}" for number, _ in panel.SELECTED_TASKS])
        for row in manifest["tasks"]:
            self.assertEqual(set(row), {"task_id", "entry_point", *panel.TEXT_FIELDS})
            for field in panel.TEXT_FIELDS:
                self.assertEqual(set(row[field]), {"sha256", "utf8_bytes", "characters"})
                self.assertRegex(row[field]["sha256"], r"^[0-9a-f]{64}$")
                self.assertGreater(row[field]["characters"], 0)
                self.assertGreaterEqual(row[field]["utf8_bytes"], row[field]["characters"])

    def test_selection_order_is_independent_of_record_order(self):
        reversed_source = source_bytes(list(reversed(records())))
        with mock.patch.object(panel, "EXPECTED_GZIP_SHA256", panel.sha256(reversed_source)):
            reversed_manifest = panel.build_manifest(reversed_source, self.license)
        self.assertEqual(reversed_manifest["tasks"], panel.build_manifest(self.compressed, self.license)["tasks"])

    def test_dataset_text_is_never_executed_or_imported(self):
        rows = records()
        marker = self.root / "executed"
        text = f"__import__('pathlib').Path({str(marker)!r}).write_text('executed')"
        for field in panel.TEXT_FIELDS:
            rows[5][field] = text
        compressed = source_bytes(rows)
        with mock.patch.object(panel, "EXPECTED_GZIP_SHA256", panel.sha256(compressed)):
            panel.build_manifest(compressed, self.license)
        self.assertFalse(marker.exists())

    def test_compressed_and_decompressed_bombs_are_rejected(self):
        self.assert_bad_source(b"x" * (panel.MAX_COMPRESSED_BYTES + 1), "compressed source exceeds")
        bomb = gzip.compress(b"x" * (panel.MAX_DECOMPRESSED_BYTES + 1), mtime=0)
        self.assertLess(len(bomb), panel.MAX_COMPRESSED_BYTES)
        self.assert_bad_source(bomb, "decompressed source exceeds")

    def test_exact_decompression_bound_is_allowed_by_decompressor(self):
        raw = gzip.decompress(self.compressed)
        with mock.patch.object(panel, "MAX_DECOMPRESSED_BYTES", len(raw)):
            panel.build_manifest(self.compressed, self.license)

    def test_invalid_truncated_corrupt_and_multimember_gzip_are_rejected(self):
        damaged = bytearray(self.compressed)
        damaged[-8] ^= 1
        cases = (
            (b"not gzip", "invalid gzip"),
            (b"", "gzip bytes"),
            (self.compressed[:-4], "truncated gzip"),
            (bytes(damaged), "invalid gzip"),
            (self.compressed + b"trailer", "trailing data"),
            (self.compressed + gzip.compress(b"extra"), "multiple gzip members"),
        )
        for compressed, message in cases:
            with self.subTest(message=message):
                self.assert_bad_source(compressed, message)

    def test_record_counts_and_duplicate_ids_are_rejected(self):
        for count in (0, 1, 163, 165):
            rows = records()[:count] if count <= 164 else records() + [records()[0]]
            with self.subTest(count=count):
                self.assert_bad_source(source_bytes(rows), "exactly 164")
        rows = records()
        rows[-1]["task_id"] = "HumanEval/5"
        self.assert_bad_source(source_bytes(rows), "duplicate HumanEval task ID")

    def test_schema_and_field_types_are_strict(self):
        changes = (
            lambda row: row.pop("test"),
            lambda row: row.update(extra="unexpected"),
            lambda row: row.update(prompt=None),
            lambda row: row.update(prompt=True),
            lambda row: row.update(prompt=7),
            lambda row: row.update(prompt=[]),
            lambda row: row.update(prompt={}),
            lambda row: row.update(prompt=""),
            lambda row: row.update(prompt="bad\x00text"),
            lambda row: row.update(prompt="\ud800"),
        )
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                rows = records()
                change(rows[100])
                raw = ("\n".join(json.dumps(row) for row in rows) + "\n").encode()
                with self.assertRaises(panel.PreparationError):
                    panel.build_manifest(gzip.compress(raw, mtime=0), self.license)
        rows = records()
        rows[0] = []
        self.assert_bad_source(source_bytes(rows), "five required fields")

    def test_unsafe_and_noncanonical_task_ids_are_rejected(self):
        for task_id in ("../../escape", "HumanEval/../5", "HumanEval/05", "HumanEval/-1",
                        "HumanEval/164", "HumanEval/999", "HumanEval/5/extra", "HumanEval/５"):
            with self.subTest(task_id=task_id):
                rows = records()
                rows[0]["task_id"] = task_id
                self.assert_bad_source(source_bytes(rows), "invalid HumanEval task ID")

    def test_entrypoints_and_audited_mapping_are_validated(self):
        for entry in ("../entry", "x.y", "class", "has space", "é", "1entry"):
            with self.subTest(entry=entry):
                rows = records()
                rows[100]["entry_point"] = entry
                self.assert_bad_source(source_bytes(rows), "entry point identifier")
        rows = records()
        rows[5]["entry_point"] = "unexpected_name"
        self.assert_bad_source(source_bytes(rows), "differs from the source audit")

    def test_duplicate_json_keys_including_nested_objects_are_rejected(self):
        raw = gzip.decompress(self.compressed)
        for fragment in (b'"prompt":"duplicate",', b'"extra":{"x":1,"x":2},'):
            with self.subTest(fragment=fragment):
                modified = raw.replace(b"{", b"{" + fragment, 1)
                self.assert_bad_source(gzip.compress(modified, mtime=0), "duplicate JSON key")

    def test_nonfinite_json_constants_are_rejected(self):
        raw = gzip.decompress(self.compressed)
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(constant=constant):
                modified = raw.replace(b"{", b'{"extra":' + constant + b",", 1)
                self.assert_bad_source(gzip.compress(modified, mtime=0), "nonfinite JSON constant")

    def test_malformed_json_encoding_and_oversized_fields_are_rejected(self):
        raw = gzip.decompress(self.compressed)
        for modified in (raw.replace(b"{", b"[", 1), raw.replace(b"{", b"\xff", 1), b"\n" + raw):
            with self.subTest(prefix=modified[:12]):
                with self.assertRaises(panel.PreparationError):
                    panel.build_manifest(gzip.compress(modified, mtime=0), self.license)
        rows = records()
        rows[0]["prompt"] = "x" * (panel.MAX_FIELD_BYTES + 1)
        self.assert_bad_source(source_bytes(rows), "field exceeds byte limit")
        rows[0]["prompt"] = "x" * (panel.MAX_LINE_BYTES + 1)
        self.assert_bad_source(source_bytes(rows), "oversized JSONL record")

    def test_full_license_and_exact_pinned_hashes_are_required(self):
        for bad in (b"MIT License", b"Apache License 2.0", b"", b"\xff",
                    self.license.replace(b"Copyright (c) OpenAI", b"Copyright (c) Someone"),
                    b"x" * (panel.MAX_LICENSE_BYTES + 1)):
            with self.subTest(license_bytes=bad[:30]):
                with self.assertRaises(panel.PreparationError):
                    panel.build_manifest(self.compressed, bad)
        with mock.patch.object(panel, "EXPECTED_GZIP_SHA256", "0" * 64):
            self.assert_bad_source(self.compressed, "compressed source SHA-256")
        with mock.patch.object(panel, "EXPECTED_LICENSE_SHA256", "0" * 64):
            self.assert_bad_source(self.compressed, "LICENSE SHA-256")

    def test_default_and_missing_cache_make_no_network_requests(self):
        with mock.patch.object(panel, "fetch_public_file", side_effect=AssertionError("network")):
            self.assertEqual(self.run_main(), 2)
            self.assertFalse(self.output.exists())
            self.populate_cache()
            self.assertEqual(self.run_main(), 0)
            first = self.output.read_bytes()
            self.assertEqual(self.run_main(), 0)
            self.assertEqual(self.output.read_bytes(), first)

    def test_explicit_fetch_requests_only_the_two_pinned_files(self):
        with mock.patch.object(panel, "fetch_public_file", side_effect=[self.compressed, self.license]) as fetch:
            self.assertEqual(self.run_main(["--fetch"]), 0)
        self.assertEqual(fetch.call_args_list, [
            mock.call(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES),
            mock.call(panel.LICENSE_URL, panel.MAX_LICENSE_BYTES),
        ])
        self.assertEqual((self.cache / "LICENSE").read_bytes(), self.license)
        self.assertEqual((self.cache / "HumanEval.jsonl.gz").read_bytes(), self.compressed)

    def test_native_curl_is_used_only_when_explicitly_selected_with_fetch(self):
        with mock.patch.object(panel, "fetch_public_file_with_curl",
                               side_effect=[self.compressed, self.license]) as fetch:
            self.assertEqual(self.run_main(["--fetch", "--fetch-transport", "curl"]), 0)
        self.assertEqual(fetch.call_args_list, [
            mock.call(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES),
            mock.call(panel.LICENSE_URL, panel.MAX_LICENSE_BYTES),
        ])
        with self.assertRaises(SystemExit):
            self.run_main(["--fetch-transport", "curl"])

    def test_invalid_fetch_publishes_no_source_or_manifest(self):
        with mock.patch.object(panel, "fetch_public_file", side_effect=[self.compressed, b"MIT"]):
            self.assertEqual(self.run_main(["--fetch"]), 2)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.cache.exists())

    def test_local_import_is_offline_and_preserves_license_bytes(self):
        source = self.root / "local.gz"
        license_path = self.root / "upstream-LICENSE"
        source.write_bytes(self.compressed)
        license_path.write_bytes(self.license)
        with mock.patch.object(panel, "fetch_public_file", side_effect=AssertionError("network")):
            self.assertEqual(self.run_main(["--source-gzip", str(source), "--license-file", str(license_path)]), 0)
        self.assertEqual((self.cache / "LICENSE").read_bytes(), self.license)

    def test_local_source_and_license_flags_must_be_paired(self):
        for args in (["--source-gzip", "source.gz"], ["--license-file", "LICENSE"],
                     ["--fetch", "--source-gzip", "source.gz"], ["--fetch", "--license-file", "LICENSE"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as raised:
                self.run_main(args)
            self.assertEqual(raised.exception.code, 2)

    def test_empty_local_paths_cannot_silently_fall_back_to_cache(self):
        self.populate_cache()
        self.assertEqual(self.run_main(["--source-gzip", "", "--license-file", ""]), 2)
        self.assertFalse(self.output.exists())
        with self.assertRaises(SystemExit):
            self.run_main(["--fetch", "--license-file", ""])

    def test_traversal_output_and_forbidden_paths_fail_before_fetch(self):
        targets = (str(self.root / "folder/../escape.json"), "../escape.json",
                   str(self.root / "Private-API/result.json"), str(self.root / ".env/result.json"),
                   str(self.root / "..\\escape.json"))
        with mock.patch.object(panel, "fetch_public_file", side_effect=AssertionError("network")):
            for target in targets:
                with self.subTest(target=target):
                    self.assertEqual(self.run_main(["--fetch", "--output", target]), 2)
        self.assertFalse(self.cache.exists())

    def test_output_cannot_collide_with_cached_source_or_license(self):
        self.populate_cache()
        for target in (self.cache / "HumanEval.jsonl.gz", self.cache / "LICENSE", self.cache):
            with self.subTest(target=target):
                self.assertEqual(self.run_main(["--output", str(target)]), 2)
        self.assertEqual((self.cache / "LICENSE").read_bytes(), self.license)
        self.assertEqual((self.cache / "HumanEval.jsonl.gz").read_bytes(), self.compressed)

    def test_output_cannot_alias_local_source_by_hardlink(self):
        self.populate_cache()
        alias = self.root / "alias.json"
        os.link(self.cache / "HumanEval.jsonl.gz", alias)
        self.assertEqual(self.run_main(["--output", str(alias)]), 2)
        self.assertEqual(alias.read_bytes(), self.compressed)

    def test_symlink_leaf_parent_and_cache_are_rejected(self):
        self.populate_cache()
        victim = self.root / "victim.json"
        victim.write_bytes(b"preserve")
        leaf = self.root / "alias.json"
        leaf.symlink_to(victim)
        parent = self.root / "linked"
        parent.symlink_to(self.root / "data", target_is_directory=True)
        for target in (leaf, parent / "manifest.json"):
            with self.subTest(target=target):
                self.assertEqual(self.run_main(["--output", str(target)]), 2)
        self.assertEqual(victim.read_bytes(), b"preserve")
        (self.cache / "LICENSE").unlink()
        (self.cache / "LICENSE").symlink_to(victim)
        self.assertEqual(self.run_main(), 2)

    def test_different_existing_output_and_cache_are_preserved(self):
        self.populate_cache()
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(b"existing other work")
        self.assertEqual(self.run_main(), 2)
        self.assertEqual(self.output.read_bytes(), b"existing other work")
        self.output.unlink()
        (self.cache / "LICENSE").write_bytes(b"existing upstream file")
        with mock.patch.object(panel, "fetch_public_file", side_effect=[self.compressed, self.license]):
            self.assertEqual(self.run_main(["--fetch"]), 2)
        self.assertEqual((self.cache / "LICENSE").read_bytes(), b"existing upstream file")
        self.assertFalse(self.output.exists())

    def test_nonregular_inputs_and_oversized_local_files_are_rejected(self):
        with self.assertRaises(panel.PreparationError):
            panel.read_bounded(self.root, 100)
        oversized = self.root / "oversized"
        oversized.write_bytes(b"x" * 101)
        with self.assertRaisesRegex(panel.PreparationError, "byte limit"):
            panel.read_bounded(oversized, 100)
        if hasattr(os, "mkfifo"):
            fifo = self.root / "fifo"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(panel.PreparationError, "regular file"):
                panel.read_bounded(fifo, 100)

    def test_publication_is_idempotent_and_never_replaces_other_work(self):
        target = self.root / "manifest.json"
        panel.publish_bytes(target, b"first")
        inode = target.stat().st_ino
        panel.publish_bytes(target, b"first")
        self.assertEqual(target.stat().st_ino, inode)
        with self.assertRaises(panel.PreparationError):
            panel.publish_bytes(target, b"second")
        self.assertEqual(target.read_bytes(), b"first")
        self.assertFalse(list(self.root.glob(".humaneval-*")))

    def test_fetch_enforces_verified_tls_no_proxy_no_auth_and_fixed_timeout(self):
        response = FakeResponse(b"content", headers={"Content-Length": "7"})
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(panel.urllib.request, "build_opener", return_value=opener) as build:
            result = panel.fetch_public_file(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES)
        self.assertEqual(result, b"content")
        handlers = build.call_args.args
        proxies = next(handler for handler in handlers if isinstance(handler, panel.urllib.request.ProxyHandler))
        self.assertEqual(proxies.proxies, {})
        https = next(handler for handler in handlers if isinstance(handler, panel.urllib.request.HTTPSHandler))
        self.assertTrue(https._context.check_hostname)
        self.assertEqual(https._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(any(isinstance(handler, panel._NoRedirect) for handler in handlers))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, panel.SOURCE_URL)
        self.assertNotIn("authorization", {name.lower() for name in request.headers})
        self.assertEqual(opener.open.call_args.kwargs["timeout"], panel.NETWORK_TIMEOUT_SECONDS)

    def test_fetch_rejects_unallowlisted_urls_and_limit_changes_without_network(self):
        with mock.patch.object(panel.urllib.request, "build_opener", side_effect=AssertionError("network")):
            for url, limit in (("http://example.com", 10), (panel.SOURCE_URL + "?token=anything", 10),
                               (panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES + 1)):
                with self.subTest(url=url), self.assertRaises(panel.PreparationError):
                    panel.fetch_public_file(url, limit)

    def test_anonymous_proxy_is_supported_without_authentication(self):
        proxy = "http://127.0.0.1:7897"
        with mock.patch.object(panel.urllib.request, "getproxies", return_value={"https": proxy}):
            self.assertEqual(panel._anonymous_https_proxy(), {"https": proxy})

    def test_proxy_credentials_and_malformed_configuration_are_rejected(self):
        for proxy in ("http://user:password@localhost:8080", "http://user@localhost:8080",
                      "file:///tmp/proxy", "http://localhost:bad", "http://localhost/path",
                      "http://localhost?secret=value", "http://local host:80", "localhost:80"):
            with self.subTest(proxy=proxy):
                with mock.patch.object(panel.urllib.request, "getproxies", return_value={"https": proxy}):
                    with self.assertRaises(panel.PreparationError):
                        panel._anonymous_https_proxy()

    def test_native_curl_keeps_tls_config_auth_redirect_and_byte_controls(self):
        process = FakeProcess()
        with mock.patch.object(panel.subprocess, "Popen", return_value=process) as popen:
            self.assertEqual(panel.fetch_public_file_with_curl(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES),
                             b"content")
        command = popen.call_args.args[0]
        self.assertEqual(command[:2], ["curl", "--disable"])
        for flag in ("--no-insecure", "--no-netrc", "--fail"):
            self.assertIn(flag, command)
        for flag in ("--insecure", "-k", "--location", "--user", "--proxy-user", "--netrc"):
            self.assertNotIn(flag, command)
        for flag, value in (("--proto", "=https"), ("--max-redirs", "0"), ("--proxy", ""),
                            ("--max-filesize", str(panel.MAX_COMPRESSED_BYTES)),
                            ("--url", panel.SOURCE_URL),
                            ("--max-time", str(panel.NETWORK_DEADLINE_SECONDS))):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertEqual(popen.call_args.kwargs["stderr"], panel.subprocess.DEVNULL)

    def test_native_curl_rejects_failures_redirects_oversize_and_missing_executable(self):
        for data, status in ((b"content\n200", 60), (b"content\n302", 0), (b"content", 0),
                             (b"x" * (panel.MAX_LICENSE_BYTES + 1) + b"\n200", 0)):
            process = FakeProcess(data, status)
            with self.subTest(status=status, length=len(data)):
                with mock.patch.object(panel.subprocess, "Popen", return_value=process):
                    with self.assertRaises(panel.PreparationError):
                        panel.fetch_public_file_with_curl(panel.LICENSE_URL, panel.MAX_LICENSE_BYTES)
        with mock.patch.object(panel.subprocess, "Popen", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(panel.PreparationError, "native curl fetch failed"):
                panel.fetch_public_file_with_curl(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES)

    def test_native_curl_rejects_unallowlisted_requests_before_launch(self):
        with mock.patch.object(panel.subprocess, "Popen", side_effect=AssertionError("launch")):
            with self.assertRaises(panel.PreparationError):
                panel.fetch_public_file_with_curl("https://example.com", panel.MAX_LICENSE_BYTES)
            with self.assertRaises(panel.PreparationError):
                panel.fetch_public_file_with_curl(panel.LICENSE_URL, panel.MAX_LICENSE_BYTES + 1)

    def test_native_curl_kills_overflowing_and_timed_out_processes(self):
        overflowing = FakeProcess(b"x" * (panel.MAX_LICENSE_BYTES + 5))
        with mock.patch.object(panel.subprocess, "Popen", return_value=overflowing):
            with self.assertRaisesRegex(panel.PreparationError, "byte limit"):
                panel.fetch_public_file_with_curl(panel.LICENSE_URL, panel.MAX_LICENSE_BYTES)
        self.assertTrue(overflowing.killed)
        timed_out = FakeProcess()
        with mock.patch.object(timed_out, "wait", side_effect=[panel.subprocess.TimeoutExpired("curl", 30), 0]):
            with mock.patch.object(panel.subprocess, "Popen", return_value=timed_out):
                with self.assertRaisesRegex(panel.PreparationError, "native curl fetch failed"):
                    panel.fetch_public_file_with_curl(panel.LICENSE_URL, panel.MAX_LICENSE_BYTES)
        self.assertTrue(timed_out.killed)

    def test_fetch_rejects_bad_status_redirects_encoding_lengths_and_stream_bombs(self):
        cases = (
            FakeResponse(b"x", status=302),
            FakeResponse(b"x", url="https://other.example/"),
            FakeResponse(b"x", headers={"Content-Encoding": "gzip"}),
            FakeResponse(b"x", headers={"Content-Length": "-1"}),
            FakeResponse(b"x", headers={"Content-Length": "invalid"}),
            FakeResponse(b"x", headers={"Content-Length": str(panel.MAX_COMPRESSED_BYTES + 1)}),
            FakeResponse(b"x", headers={"Content-Length": "2"}),
            FakeResponse(b"x" * (panel.MAX_COMPRESSED_BYTES + 1)),
        )
        for response in cases:
            with self.subTest(headers=response.headers, status=response.status):
                opener = mock.Mock()
                opener.open.return_value = response
                with mock.patch.object(panel.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(panel.PreparationError):
                        panel.fetch_public_file(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES)

    def test_tls_verification_cannot_be_disabled(self):
        insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        insecure.check_hostname = False
        insecure.verify_mode = ssl.CERT_NONE
        with mock.patch.object(panel.ssl, "create_default_context", return_value=insecure):
            with self.assertRaisesRegex(panel.PreparationError, "verified TLS"):
                panel.fetch_public_file(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES)

    def test_certificate_errors_fail_closed(self):
        opener = mock.Mock()
        opener.open.side_effect = panel.urllib.error.URLError(ssl.SSLCertVerificationError("untrusted"))
        with mock.patch.object(panel.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(panel.PreparationError, "fetch failed"):
                panel.fetch_public_file(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES)

    def test_redirect_handler_refuses_redirects(self):
        with self.assertRaisesRegex(panel.PreparationError, "redirects are disabled"):
            panel._NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://other.example")

    def test_fetch_has_an_overall_read_deadline(self):
        opener = mock.Mock()
        opener.open.return_value = FakeResponse(b"content")
        times = [0, panel.NETWORK_DEADLINE_SECONDS + 1]
        with mock.patch.object(panel.urllib.request, "build_opener", return_value=opener):
            with mock.patch.object(panel.time, "monotonic", side_effect=times):
                with self.assertRaisesRegex(panel.PreparationError, "time limit"):
                    panel.fetch_public_file(panel.SOURCE_URL, panel.MAX_COMPRESSED_BYTES)


if __name__ == "__main__":
    unittest.main()
