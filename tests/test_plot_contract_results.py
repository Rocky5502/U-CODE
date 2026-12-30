from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from scripts.plot_contract_results import (
    ATTRITION_HEIGHT_PT, BASE_COUNTS, STRESS_HEIGHT_PT, WIDTH_PT,
    build_figures, collect_plot_data, load_plot_manifest, main, normalize_plot_data,
)

try:
    import matplotlib  # noqa: F401
except ImportError:  # Optional publication dependency
    HAS_MATPLOTLIB = False
else:
    HAS_MATPLOTLIB = True


class PlotContractResultsTests(unittest.TestCase):
    def _write_inputs(self, root: Path) -> None:
        (root / "dist").mkdir()
        # Synthetic 100-request panel with both failure modes and unequal outcomes.
        pilot = {
            "total": {
                "assigned": 100,
                "provider_error": 10,
                "parse_error": 20,
                "proved": 67,
                "counterexample": 3,
            }
        }
        smt = {
            "summary": {
                "checks": 200,
                "smt_counts": {"not_run": 60, "unsat": 134, "sat": 6, "unknown": 0},
                "validated_counterexamples": 6,
            }
        }
        rotations = {
            "rotating_k1": {"panels": 672, "wrong": 672, "fixed": 48,
                            "uniform": 48.0, "detected": 672, "guarded_expected": 360.0},
            "complementary_k1": {"panels": 672, "wrong": 2688, "fixed": 240,
                                 "uniform": 240.0, "detected": 1344, "guarded_expected": 792.0},
            "shared_error_k1": {"panels": 672, "wrong": 2016, "fixed": 240,
                                "uniform": 240.0, "detected": 672, "guarded_expected": 456.0},
            "unanimous_error_k1": {"panels": 672, "wrong": 672, "fixed": 48,
                                   "uniform": 48.0, "detected": 0, "guarded_expected": 48.0},
        }
        for name, value in (("pilot-audit.json", pilot), ("pilot-smt.json", smt),
                            ("rotations.json", rotations)):
            (root / "dist" / name).write_text(json.dumps(value), encoding="utf-8")

    def test_aggregates_request_and_check_denominators(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            data = collect_plot_data(root)
        attrition = data["attrition"]
        self.assertEqual(attrition["assigned"], 100)
        self.assertEqual(attrition["completed"], 90)
        self.assertEqual(attrition["parseable"], 70)
        self.assertEqual((attrition["reference_matches"], attrition["reference_mismatches"]), (67, 3))
        self.assertEqual((attrition["potential_contract_checks"], attrition["executed_contract_checks"]),
                         (200, 140))
        self.assertEqual((attrition["unsat_checks"], attrition["validated_counterexamples"],
                          attrition["not_run_contract_checks"]), (134, 6, 60))

    def test_normalized_stress_rates_keep_panel_specific_denominators(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            panels = collect_plot_data(root)["stress_panels"]
        self.assertEqual([panel["wrong_behaviors"] for panel in panels], [672, 2688, 2016, 672])
        self.assertAlmostEqual(panels[0]["policies"][2]["rate"], 1.0)
        self.assertAlmostEqual(panels[1]["policies"][3]["rate"], 792 / 2688)
        self.assertEqual(panels[3]["policies"][2]["rate"], 0)
        self.assertEqual(panels[3]["policies"][3]["estimate_kind"], "exact_expectation")

    @unittest.skipUnless(HAS_MATPLOTLIB, "install requirements-figures.txt to test vector rendering")
    def test_build_emits_vector_files_and_provenance_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            output = root / "figures"
            result = build_figures(root, output)
            expected = {
                "request_to_evidence_attrition.svg", "request_to_evidence_attrition.pdf",
                "normalized_error_detection.svg", "normalized_error_detection.pdf", "plot_data.json",
            }
            self.assertEqual({path.name for path in output.iterdir()}, expected)
            for path in output.iterdir():
                self.assertGreater(path.stat().st_size, 500)
            manifest = json.loads((output / "plot_data.json").read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["inputs"]), 3)
            self.assertEqual(set(manifest["outputs"]), expected - {"plot_data.json"})
            self.assertEqual(len(result["outputs"]), 4)
            self.assertTrue(all(len(item["sha256"]) == 64 for item in manifest["inputs"].values()))
            self.assertNotIn(str(root), (output / "plot_data.json").read_text(encoding="utf-8"))

    def test_rejects_inconsistent_request_partition(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            path = root / "dist/pilot-audit.json"
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["total"]["parse_error"] += 1
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "do not partition"):
                collect_plot_data(root)

    @unittest.skipUnless(HAS_MATPLOTLIB, "install requirements-figures.txt to test vector rendering")
    def test_manifest_mode_needs_no_original_audit_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            manifest_path = root / "plot_data.json"
            manifest_path.write_text(
                json.dumps(collect_plot_data(root)), encoding="utf-8"
            )
            clean_root = root / "clean-checkout"
            output = clean_root / "dist/figures"
            with patch("scripts.plot_contract_results.collect_plot_data",
                       side_effect=AssertionError("Manifest mode must not open audit files")):
                result = build_figures(clean_root, output, from_manifest=manifest_path)
            self.assertEqual(list((clean_root / "dist").iterdir()), [output])
            self.assertEqual(result["rendering"]["width_pt"], 380)
            self.assertEqual(len(result["output_paths"]), 4)
            self.assertTrue((output / "plot_data.json").is_file())

    def test_manifest_loader_drops_unrecognized_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            payload = collect_plot_data(root)
            payload["provider_receipts"] = [{"response": "must never be read"}]
            path = root / "plot_data.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded = load_plot_manifest(path)
            self.assertNotIn("provider_receipts", loaded)
            self.assertEqual(loaded["attrition"]["assigned"], 100)

    def _minimal_manifest(self, root):
        self._write_inputs(root)
        data = collect_plot_data(root)
        return {
            "attrition": {key: data["attrition"][key] for key in BASE_COUNTS},
            "stress_panels": [
                {"panel": panel["panel"], "constructed_panels": panel["constructed_panels"],
                 "wrong_behaviors": panel["wrong_behaviors"], "policies": [
                     {"policy": row["policy"], "detections": row["detections"]}
                     for row in panel["policies"]
                 ]}
                for panel in data["stress_panels"]
            ],
        }

    def test_minimal_counts_regenerate_derived_totals_and_rates(self):
        with tempfile.TemporaryDirectory() as temp:
            data = normalize_plot_data(self._minimal_manifest(Path(temp)))
        self.assertEqual(data["attrition"]["completed"], 90)
        self.assertEqual(data["attrition"]["executed_contract_checks"], 140)
        self.assertEqual(data["inputs"], {})
        self.assertAlmostEqual(data["stress_panels"][2]["policies"][3]["rate"], 456 / 2016)

    def test_manifest_rejects_invalid_counts_denominators_and_rates(self):
        cases = (
            (lambda d: d["attrition"].update(assigned=-1), "nonnegative integer"),
            (lambda d: d["attrition"].update(assigned=True), "nonnegative integer"),
            (lambda d: d["attrition"].update(completed=42), "derived attrition"),
            (lambda d: d["attrition"].update(contracts_per_request=3), "two contract"),
            (lambda d: d["attrition"].update(unknown_checks=1), "do not partition"),
            (lambda d: d["stress_panels"][0]["policies"][0].update(detections=48.5), "must be integers"),
            (lambda d: d["stress_panels"][0]["policies"][1].update(detections=float("nan")), "Invalid detections"),
            (lambda d: d["stress_panels"][0]["policies"][1].update(rate=0.5), "derived rate"),
            (lambda d: d["stress_panels"][0]["policies"][1].update(denominator_wrong_behaviors=1), "denominator"),
            (lambda d: d["stress_panels"][0]["policies"][1].update(policy="Fixed"), "duplicate policies"),
            (lambda d: d.update(schema_version=2), "schema_version"),
        )
        with tempfile.TemporaryDirectory() as temp:
            initial = json.dumps(self._minimal_manifest(Path(temp)))
            for edit, message in cases:
                with self.subTest(message=message):
                    payload = json.loads(initial)
                    edit(payload)
                    with self.assertRaisesRegex(ValueError, message):
                        normalize_plot_data(payload)

    def test_legacy_manifest_kinds_still_load(self):
        with tempfile.TemporaryDirectory() as temp:
            payload = self._minimal_manifest(Path(temp))
        for panel in payload["stress_panels"]:
            for row, kind in zip(panel["policies"], ("fixed", "uniform", "observed", "expected")):
                row["estimate_kind"] = kind
        data = normalize_plot_data(payload)
        self.assertEqual(data["stress_panels"][0]["policies"][1]["estimate_kind"], "exact_expectation")

    @unittest.skipUnless(HAS_MATPLOTLIB, "install requirements-figures.txt to test vector rendering")
    def test_audit_and_manifest_modes_are_identical_and_fixed_width(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            audit_dir, replay_dir = root / "audit", root / "replay"
            build_figures(root, audit_dir)
            source = audit_dir / "plot_data.json"
            original_bytes = source.read_bytes()
            build_figures(root / "absent-checkout", replay_dir, from_manifest=source)
            for path in audit_dir.iterdir():
                self.assertEqual(path.read_bytes(), (replay_dir / path.name).read_bytes(), path.name)
            # In-place manifest regeneration must also be stable.
            build_figures(root / "absent-checkout", audit_dir, from_manifest=source)
            self.assertEqual(source.read_bytes(), original_bytes)
            for stem, height in (("request_to_evidence_attrition", ATTRITION_HEIGHT_PT),
                                 ("normalized_error_detection", STRESS_HEIGHT_PT)):
                svg = ElementTree.parse(audit_dir / f"{stem}.svg").getroot()
                self.assertEqual(svg.attrib["width"], f"{WIDTH_PT}pt")
                self.assertEqual(svg.attrib["height"], f"{height}pt")
                self.assertEqual(svg.findall(".//{http://www.w3.org/2000/svg}image"), [])
                self.assertEqual(svg.findall(".//{http://www.w3.org/2000/svg}text"), [])
                pdf_bytes = (audit_dir / f"{stem}.pdf").read_bytes()
                match = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", pdf_bytes)
                self.assertIsNotNone(match)
                self.assertEqual(float(match[1]), WIDTH_PT)
                self.assertEqual(float(match[2]), height)
                self.assertNotIn(b"/Subtype /Image", pdf_bytes)

    @unittest.skipUnless(HAS_MATPLOTLIB, "install requirements-figures.txt to test vector rendering")
    def test_copied_cli_runs_with_only_script_and_minimal_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = self._minimal_manifest(root)
            clean_root = root / "clean"
            script = clean_root / "scripts/plot_contract_results.py"
            script.parent.mkdir(parents=True)
            shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts/plot_contract_results.py", script)
            source = clean_root / "counts.json"
            source.write_text(json.dumps(payload), encoding="utf-8")
            # This process has no project import dependency or original audits.
            run = subprocess.run(
                [sys.executable, str(script), "--from-manifest", "counts.json"],
                cwd=clean_root, capture_output=True, text=True, check=True,
            )
            summary = json.loads(run.stdout)
            self.assertEqual(summary["rendering"]["width_pt"], 380)
            self.assertEqual(list((clean_root / "dist").iterdir()), [clean_root / "dist/figures"])
            self.assertTrue((clean_root / "dist/figures/plot_data.json").is_file())

    def test_cli_missing_audits_suggests_manifest_mode(self):
        with tempfile.TemporaryDirectory() as temp, redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as error:
                main(["--repo-root", temp])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("--from-manifest", stderr.getvalue())

    @unittest.skipUnless(HAS_MATPLOTLIB, "install requirements-figures.txt to test vector rendering")
    def test_caller_styles_do_not_change_exported_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self._write_inputs(root)
            first = root / "first"
            second = root / "second"
            build_figures(root, first)
            with matplotlib.rc_context({"font.size": 24, "savefig.bbox": "tight", "svg.fonttype": "none"}):
                build_figures(root, second)
                self.assertEqual(matplotlib.rcParams["font.size"], 24)
            for path in first.iterdir():
                self.assertEqual(path.read_bytes(), (second / path.name).read_bytes(), path.name)


if __name__ == "__main__":
    unittest.main()
