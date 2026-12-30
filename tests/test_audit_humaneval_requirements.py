"""Offline coverage and source-binding tests with no dataset-code execution."""

import contextlib
import copy
import gzip
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/audit_humaneval_requirements.py"
DOCUMENT = ROOT / "docs/HUMANEVAL_REQUIREMENT_AUDIT_2026-12-27.md"
SPEC = importlib.util.spec_from_file_location("humaneval_source_audit_under_test", SCRIPT)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def encoded(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False).encode("utf-8")


def synthetic_bundle():
    entrypoints = dict(audit.TASKS)
    rows = []
    for number in range(164):
        entry = entrypoints.get(number, f"function_{number}")
        rows.append({
            "task_id": f"HumanEval/{number}",
            "entry_point": entry,
            "prompt": f"def {entry}(value):\n    \"\"\"Description é.\n    >>> {entry}([])\n    []\n    \"\"\"\n",
            "canonical_solution": "    INERT_REFERENCE_SENTINEL\n",
            "test": "INERT_TEST_SENTINEL\n",
        })
    raw = b"\n".join(encoded(row) for row in rows) + b"\n"
    compressed = gzip.compress(raw, mtime=0)
    license_bytes = b"synthetic-license-evidence\n"
    selected = []
    task_audits = []
    for number, entry in audit.TASKS:
        row = rows[number]
        provenance = {field: audit.field_metadata(row[field]) for field in audit.TEXT_FIELDS}
        selected.append({"task_id": row["task_id"], "entry_point": entry, **provenance})
        task_audits.append({
            "task_id": row["task_id"], "entry_point": entry,
            "provenance": provenance,
            "evidence": [
                {"id": "p1", "field": "prompt", "quote": "Description é."},
                {"id": "c1", "field": "canonical_solution", "quote": "INERT_REFERENCE_SENTINEL"},
                {"id": "t1", "field": "test", "quote": "INERT_TEST_SENTINEL"},
            ],
            "requirements": {key: f"Descriptive {key} inspection." for key in audit.DIMENSIONS},
            "example_consistency": {"status": "no_contradiction_observed", "assessment": "Inspected only."},
            "findings": [{"kind": "boundary", "observation": "Boundary is descriptive.",
                          "evidence_ids": ["p1", "c1"], "recommendation": "Keep the finite domain explicit."}],
            "visible_checks": [f"{entry}([])"],
            "input_pool_proposal": {
                "status": "proposal_only", "primary_domain": "Exact bounded integers.",
                "bounds": "List lengths zero through three.",
                "strata": ["Empty inputs.", "Short nonempty inputs."],
                "sensitivity": ["Wrong-type inputs."],
                "policy": "The separate builder owns the frozen input pool.",
            },
        })
    manifest_bytes = encoded({"tasks": selected})
    pins = {
        "GZIP_SHA256": audit.digest(compressed), "JSONL_SHA256": audit.digest(raw),
        "LICENSE_SHA256": audit.digest(license_bytes), "MANIFEST_SHA256": audit.digest(manifest_bytes),
    }
    document = {
        "schema_version": 1, "method": "descriptive inspection of pinned source text",
        "source": {
            "repository": "openai/human-eval", "revision": audit.REVISION,
            "gzip_sha256": pins["GZIP_SHA256"], "jsonl_sha256": pins["JSONL_SHA256"],
            "license_sha256": pins["LICENSE_SHA256"], "panel_manifest_sha256": pins["MANIFEST_SHA256"],
            "record_count": 164,
        },
        "guards": copy.deepcopy(audit.GUARDS), "tasks": task_audits,
    }
    return document, compressed, license_bytes, manifest_bytes, pins


class RequirementAuditTests(unittest.TestCase):
    def setUp(self):
        self.document, self.compressed, self.license, self.manifest, self.pins = synthetic_bundle()
        for key, value in self.pins.items():
            patcher = mock.patch.object(audit, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.directory = tempfile.TemporaryDirectory(prefix="humaneval-source-audit-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()

    def validate(self, document=None):
        return audit.validate_audit(self.document if document is None else document,
                                    self.compressed, self.license, self.manifest)

    def assert_invalid(self, change, pattern):
        modified = copy.deepcopy(self.document)
        change(modified)
        with self.assertRaisesRegex(audit.AuditError, pattern):
            self.validate(modified)

    def test_complete_synthetic_audit_validates_coverage_and_boundaries(self):
        summary = self.validate()
        self.assertEqual(summary["tasks"], 18)
        self.assertEqual(summary["source_fields"], 54)
        self.assertEqual(summary["verbatim_excerpts"], 54)
        self.assertEqual(summary["visible_prompt_checks"], 18)
        self.assertFalse(summary["independent_oracle"])
        self.assertFalse(summary["dataset_code_executed"])
        self.assertIn("blocked", summary["implementation_status"])

    def test_all_source_and_fixed_manifest_hashes_are_mandatory(self):
        for index, name in enumerate(("gzip", "LICENSE", "panel manifest")):
            inputs = [self.compressed, self.license, self.manifest]
            inputs[index] += b"changed"
            with self.subTest(name=name), self.assertRaisesRegex(audit.AuditError, name):
                audit.validate_audit(self.document, *inputs)
        with mock.patch.object(audit, "JSONL_SHA256", "0" * 64):
            with self.assertRaisesRegex(audit.AuditError, "JSONL SHA-256"):
                self.validate()

    def test_manifest_tasks_are_cross_checked_even_if_its_pin_is_changed(self):
        manifest = json.loads(self.manifest)
        manifest["tasks"][0]["entry_point"] = "wrong_entry"
        data = encoded(manifest)
        with mock.patch.object(audit, "MANIFEST_SHA256", audit.digest(data)):
            with self.assertRaisesRegex(audit.AuditError, "panel task metadata"):
                audit.validate_audit(self.document, self.compressed, self.license, data)
        data = b"[]"
        with mock.patch.object(audit, "MANIFEST_SHA256", audit.digest(data)):
            with self.assertRaisesRegex(audit.AuditError, "invalid panel manifest"):
                audit.validate_audit(self.document, self.compressed, self.license, data)

    def test_task_coverage_order_and_uniqueness_are_exact(self):
        changes = (
            lambda doc: doc["tasks"].pop(),
            lambda doc: doc["tasks"].append(copy.deepcopy(doc["tasks"][0])),
            lambda doc: doc["tasks"].reverse(),
            lambda doc: doc["tasks"][0].update(task_id="HumanEval/163"),
            lambda doc: doc["tasks"].__setitem__(1, copy.deepcopy(doc["tasks"][0])),
            lambda doc: doc["tasks"].__setitem__(0, []),
        )
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                self.assert_invalid(change, "18 selected tasks|ordered fixed panel")

    def test_entry_points_field_digests_and_lengths_are_bound(self):
        self.assert_invalid(lambda doc: doc["tasks"][0].update(entry_point="wrong"), "entry point")
        for field in audit.TEXT_FIELDS:
            for key in ("sha256", "utf8_bytes", "characters"):
                with self.subTest(field=field, key=key):
                    value = "0" * 64 if key == "sha256" else -1
                    self.assert_invalid(lambda doc: doc["tasks"][0]["provenance"][field].update({key: value}),
                                        "digest or length")
        self.assert_invalid(lambda doc: doc["tasks"][0]["provenance"].pop("test"), "digest or length")

    def test_provenance_lengths_cannot_be_float_equivalents(self):
        self.assert_invalid(lambda doc: doc["tasks"][0]["provenance"]["prompt"].update(
            characters=float(doc["tasks"][0]["provenance"]["prompt"]["characters"])), "exact integers")

    def test_evidence_must_be_short_exact_and_cover_every_source_field(self):
        changes = (
            (lambda doc: doc["tasks"][0]["evidence"][0].update(quote="not present"), "absent"),
            (lambda doc: doc["tasks"][0]["evidence"][0].update(quote="Description  é."), "absent"),
            (lambda doc: doc["tasks"][0]["evidence"][0].update(quote="x" * (audit.MAX_QUOTE + 1)), "short verbatim"),
            (lambda doc: doc["tasks"][0]["evidence"][0].update(quote="  "), "short verbatim"),
            (lambda doc: doc["tasks"][0]["evidence"].pop(), "all three"),
            (lambda doc: doc["tasks"][0]["evidence"][2].update(field="prompt", quote="Description é."), "coverage"),
            (lambda doc: doc["tasks"][0]["evidence"][0].update(field="source"), "source field"),
            (lambda doc: doc["tasks"][0]["evidence"][0].update(id="c1"), "duplicate evidence"),
            (lambda doc: doc["tasks"][0]["evidence"][0].update(id="../quote"), "evidence ID"),
        )
        for index, (change, pattern) in enumerate(changes):
            with self.subTest(index=index):
                self.assert_invalid(change, pattern)

    def test_findings_must_reference_existing_evidence(self):
        self.assert_invalid(lambda doc: doc["tasks"][0]["findings"][0].update(evidence_ids=["p99"]),
                            "unknown source evidence")
        self.assert_invalid(lambda doc: doc["tasks"][0]["findings"][0].update(evidence_ids=[]),
                            "finding evidence references")
        self.assert_invalid(lambda doc: doc["tasks"][0]["findings"][0].update(evidence_ids=["p1", "p1"]),
                            "duplicate")
        self.assert_invalid(lambda doc: doc["tasks"][0]["findings"][0].update(kind="proof"), "finding kind")
        self.assert_invalid(lambda doc: doc["tasks"][0].update(findings=[]), "descriptive findings")

    def test_all_requirement_dimensions_must_be_present_and_nonempty(self):
        for dimension in audit.DIMENSIONS:
            with self.subTest(dimension=dimension):
                self.assert_invalid(lambda doc: doc["tasks"][0]["requirements"].pop(dimension),
                                    "requirement dimensions")
                self.assert_invalid(lambda doc: doc["tasks"][0]["requirements"].update({dimension: ""}),
                                    "requirement inspection")
        self.assert_invalid(lambda doc: doc["tasks"][0]["requirements"].update(behavior="\ud800"),
                            "invalid Unicode")

    def test_visible_checks_are_exact_complete_ordered_prompt_calls(self):
        self.assert_invalid(lambda doc: doc["tasks"][0].update(visible_checks=[]), "missing visible")
        self.assert_invalid(lambda doc: doc["tasks"][0]["visible_checks"].append("extra([])"), "exactly cover")
        self.assert_invalid(lambda doc: doc["tasks"][0].update(visible_checks=["intersperse( [])"]), "exactly cover")
        self.assert_invalid(lambda doc: doc["tasks"][0].update(visible_checks=["intersperse([1])"]), "exactly cover")

    def test_audit_cannot_upgrade_claims_or_implementation_status(self):
        for key, value in audit.GUARDS.items():
            replacement = True if type(value) is bool else "ready"
            with self.subTest(key=key):
                self.assert_invalid(lambda doc: doc["guards"].update({key: replacement}), "cannot claim")
        self.assert_invalid(lambda doc: doc["guards"].update(dataset_code_executed=0), "cannot claim")
        self.assert_invalid(lambda doc: doc["guards"].pop("independent_oracle"), "claim boundaries")

    def test_source_provenance_and_schema_are_required(self):
        self.assert_invalid(lambda doc: doc.update(schema_version=True), "schema version")
        self.assert_invalid(lambda doc: doc.update(method="independent oracle adjudication"), "method")
        self.assert_invalid(lambda doc: doc["source"].update(revision="main"), "source provenance")
        self.assert_invalid(lambda doc: doc.update(extra="unreviewed"), "audit schema")
        self.assert_invalid(lambda doc: doc["tasks"][0].update(extra="unreviewed"), "task audit schema")

    def test_example_consistency_status_and_assessment_are_explicit(self):
        self.assert_invalid(lambda doc: doc["tasks"][0]["example_consistency"].update(status="proved_correct"),
                            "consistency status")
        self.assert_invalid(lambda doc: doc["tasks"][0]["example_consistency"].update(assessment=""),
                            "consistency assessment")

    def test_pool_plan_needs_bounds_strata_sensitivity_and_proposal_status(self):
        for key in ("primary_domain", "bounds", "policy"):
            with self.subTest(key=key):
                self.assert_invalid(lambda doc: doc["tasks"][0]["input_pool_proposal"].update({key: ""}),
                                    "pool " + key)
        self.assert_invalid(lambda doc: doc["tasks"][0]["input_pool_proposal"].update(status="frozen"),
                            "cannot declare a frozen")
        self.assert_invalid(lambda doc: doc["tasks"][0]["input_pool_proposal"].update(strata=["one"]), "pool strata")
        self.assert_invalid(lambda doc: doc["tasks"][0]["input_pool_proposal"].update(sensitivity=[]), "sensitivity")

    def test_document_accepts_only_one_fenced_json_object(self):
        block = b"```json\n" + encoded(self.document) + b"\n```\n"
        self.assertEqual(audit.parse_document(b"# Heading\n\n" + block), self.document)
        for bad in (b"", b"{}", block + block, b"```json\n[]\n```\n", b"\xff",
                    b"x" * (audit.MAX_DOCUMENT + 1)):
            with self.subTest(length=len(bad)), self.assertRaises(audit.AuditError):
                audit.parse_document(bad)

    def test_json_rejects_duplicates_nonfinite_floats_and_malformed_input(self):
        for text in (b'{"x":1,"x":2}', b'{"nested":{"x":1,"x":2}}',
                     b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}',
                     b'{"x":1e9999}', b'{"x":1.0}', b"\xff", b"{", b"[" * 2000,
                     b'{"x":' + b"9" * 5000 + b"}"):
            with self.subTest(prefix=text[:30]), self.assertRaises(audit.AuditError):
                audit.parse_json(text)

    def test_source_count_duplicate_ids_and_invalid_entry_points_fail(self):
        rows = [json.loads(line) for line in gzip.decompress(self.compressed).splitlines()]
        for count in (0, 163, 165):
            chosen = rows[:count] if count < 164 else rows + [rows[0]]
            data = gzip.compress(b"\n".join(encoded(row) for row in chosen) + b"\n", mtime=0)
            with self.subTest(count=count), self.assertRaisesRegex(audit.AuditError, "164 records"):
                audit.parse_source(data)
        changes = (
            (lambda rows: rows[-1].update(task_id=rows[0]["task_id"]), "duplicate source"),
            (lambda rows: rows[0].update(task_id="HumanEval/005"), "invalid task ID"),
            (lambda rows: rows[0].update(task_id="../escape"), "invalid task ID"),
            (lambda rows: rows[0].update(entry_point="class"), "invalid entry point"),
            (lambda rows: rows[5].update(entry_point="other"), "entry point mismatch"),
        )
        for change, pattern in changes:
            modified = copy.deepcopy(rows)
            change(modified)
            with self.subTest(pattern=pattern), self.assertRaisesRegex(audit.AuditError, pattern):
                audit.parse_source(gzip.compress(b"\n".join(encoded(row) for row in modified) + b"\n", mtime=0))

    def test_source_schemas_and_string_encoding_are_strict(self):
        rows = [json.loads(line) for line in gzip.decompress(self.compressed).splitlines()]
        changes = (
            lambda row: row.pop("test"), lambda row: row.update(extra="unexpected"),
            lambda row: row.update(prompt=None), lambda row: row.update(prompt=True),
            lambda row: row.update(prompt=[]), lambda row: row.update(prompt=""),
            lambda row: row.update(prompt="x\x00y"), lambda row: row.update(prompt="\ud800"),
            lambda row: row.update(prompt="x" * (audit.MAX_STRING + 1)),
        )
        for index, change in enumerate(changes):
            modified = copy.deepcopy(rows)
            change(modified[0])
            with self.subTest(index=index), self.assertRaises(audit.AuditError):
                audit.parse_source(gzip.compress(b"\n".join(encoded(row) for row in modified) + b"\n", mtime=0))

    def test_source_rejects_gzip_bombs_corruption_truncation_and_members(self):
        data = bytearray(self.compressed)
        data[-8] ^= 1
        cases = (
            b"", b"not gzip", bytes(data), self.compressed[:-3],
            self.compressed + b"junk", self.compressed + gzip.compress(b"extra"),
            b"x" * (audit.MAX_GZIP + 1),
            gzip.compress(b"x" * (audit.MAX_JSONL + 1), mtime=0),
        )
        for index, compressed in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(audit.AuditError):
                audit.parse_source(compressed)

    def test_source_decoder_allows_exact_decompression_bound(self):
        with mock.patch.object(audit, "MAX_JSONL", len(gzip.decompress(self.compressed))):
            records, _ = audit.parse_source(self.compressed)
        self.assertEqual(len(records), 164)

    def test_dataset_python_text_is_never_executed_or_imported(self):
        marker = self.root / "must-not-exist"
        payload = f"__import__('pathlib').Path({str(marker)!r}).write_text('executed')\n"
        rows = [json.loads(line) for line in gzip.decompress(self.compressed).splitlines()]
        for field in audit.TEXT_FIELDS:
            rows[0][field] = payload
        rows[1]["canonical_solution"] = "import imaginary_dataset_module_that_must_never_be_imported\n"
        compressed = gzip.compress(b"\n".join(encoded(row) for row in rows) + b"\n", mtime=0)
        source, _ = audit.parse_source(compressed)
        self.assertEqual(source["HumanEval/0"]["prompt"], payload)
        self.assertFalse(marker.exists())
        self.assertNotIn("imaginary_dataset_module_that_must_never_be_imported", sys.modules)

    def test_read_local_refuses_traversal_and_forbidden_paths_before_inspection(self):
        for path in ("../escape", "Private-API/audit.json", ".env", ".env.production/x",
                     "folder\\file", ""):
            with self.subTest(path=path), mock.patch.object(Path, "is_symlink", side_effect=AssertionError("inspection")):
                with self.assertRaises(audit.AuditError):
                    audit.read_local(path, 100)

    def test_read_local_refuses_symlinks_directories_fifos_and_oversized_files(self):
        file = self.root / "data.json"
        file.write_bytes(b"12345")
        alias = self.root / "alias.json"
        alias.symlink_to(file)
        for path in (alias, self.root):
            with self.subTest(path=str(path)), self.assertRaises(audit.AuditError):
                audit.read_local(path, 10)
        with self.assertRaisesRegex(audit.AuditError, "bounded regular"):
            audit.read_local(file, 4)
        self.assertEqual(audit.read_local(file, 5), b"12345")
        if hasattr(os, "mkfifo"):
            fifo = self.root / "fifo"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(audit.AuditError, "regular"):
                audit.read_local(fifo, 10)

    def test_cli_is_read_only_has_no_fetch_option_and_reports_failures(self):
        source = self.root / "source.gz"
        license_path = self.root / "LICENSE"
        manifest = self.root / "manifest.json"
        document = self.root / "audit.md"
        for path, data in ((source, self.compressed), (license_path, self.license),
                           (manifest, self.manifest),
                           (document, b"```json\n" + encoded(self.document) + b"\n```\n")):
            path.write_bytes(data)
        before = {path: path.read_bytes() for path in self.root.iterdir()}
        args = ["--audit", str(document), "--source-gzip", str(source),
                "--license-file", str(license_path), "--manifest", str(manifest), "--json"]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main(args), 0)
        self.assertEqual(json.loads(output.getvalue())["tasks"], 18)
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.iterdir()})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(audit.main(["--audit", str(self.root / "missing.md")]), 2)
            with self.assertRaises(SystemExit):
                audit.main(["--fetch"])


@unittest.skipUnless(DOCUMENT.is_file(), "optional local HumanEval requirements audit is absent")
class RealAuditDocumentTests(unittest.TestCase):
    def test_real_document_keeps_all_18_tasks_and_critical_recommendations(self):
        document = audit.parse_document(DOCUMENT.read_bytes())
        self.assertEqual([task["task_id"] for task in document["tasks"]],
                         [f"HumanEval/{number}" for number, _ in audit.TASKS])
        tasks = {task["task_id"]: task for task in document["tasks"]}
        self.assertIn("every occurrence", tasks["HumanEval/26"]["requirements"]["behavior"])
        self.assertIn("exactly once", tasks["HumanEval/26"]["requirements"]["behavior"])
        self.assertTrue(any(finding["kind"] == "test_binding" for finding in tasks["HumanEval/33"]["findings"]))
        self.assertEqual(tasks["HumanEval/40"]["example_consistency"]["status"], "wording_clarified_by_example")
        self.assertIn("pairwise-distinct", tasks["HumanEval/43"]["input_pool_proposal"]["primary_domain"])
        self.assertIn("nonempty", tasks["HumanEval/18"]["input_pool_proposal"]["primary_domain"])
        self.assertIn("one ASCII space", tasks["HumanEval/6"]["input_pool_proposal"]["primary_domain"])
        self.assertIn("nonzero final", tasks["HumanEval/62"]["input_pool_proposal"]["primary_domain"])
        self.assertIn("explicitly expects", tasks["HumanEval/62"]["requirements"]["empty"])
        self.assertIn("None", tasks["HumanEval/12"]["requirements"]["empty"])

    def test_real_pinned_files_validate_when_local_cache_is_available(self):
        cache = ROOT / "runs/humaneval" / audit.REVISION
        if not (cache / "HumanEval.jsonl.gz").is_file() or not (cache / "LICENSE").is_file():
            self.skipTest("local pinned cache is absent, and this test never fetches")
        summary = audit.validate_audit(audit.parse_document(DOCUMENT.read_bytes()),
            audit.read_local(cache / "HumanEval.jsonl.gz", audit.MAX_GZIP),
            audit.read_local(cache / "LICENSE", 16 * 1024),
            audit.read_local(ROOT / "data/external_control/humaneval_panel_manifest.json", audit.MAX_DOCUMENT))
        self.assertEqual(summary["tasks"], 18)
        self.assertEqual(summary["source_fields"], 54)
        self.assertEqual(summary["verbatim_excerpts"], 74)
        self.assertEqual(summary["visible_prompt_checks"], 45)

    def test_real_cli_never_uses_network_subprocess_or_write_calls(self):
        cache = ROOT / "runs/humaneval" / audit.REVISION
        if not (cache / "HumanEval.jsonl.gz").is_file():
            self.skipTest("local pinned cache is absent")
        code = r'''
import runpy
import sys
sys.dont_write_bytecode = True
def guard(event, args):
    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system', 'os.remove', 'os.rename', 'os.mkdir', 'os.link'):
        raise AssertionError('validator attempted a prohibited side effect')
    if event == 'open':
        mode = args[1]
        flags = args[2]
        if (isinstance(mode, str) and any(letter in mode for letter in 'wax+')) or (isinstance(flags, int) and flags & 3):
            raise AssertionError('validator attempted a write')
sys.addaudithook(guard)
sys.argv = [sys.argv[1], '--json']
runpy.run_path(sys.argv[0], run_name='__main__')
'''
        completed = subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPT)],
                                   capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["visible_prompt_checks"], 45)


if __name__ == "__main__":
    unittest.main()
