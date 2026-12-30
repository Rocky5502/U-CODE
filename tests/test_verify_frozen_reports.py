from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from scripts import verify_frozen_reports as frozen


class FrozenReportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.study = self.root / "dist/study"
        self.study.mkdir(parents=True)
        for name in frozen.REPORTS:
            self.assertEqual(Path(name).parent, Path("dist/study"))
            (self.root / name).write_bytes(name.encode() + b"\r\n")
        self.manifest = self.root / frozen.MANIFEST

    def test_fixed_inputs_and_relocatable_exact_digests(self):
        (self.study / "selector_timing.json").write_bytes(b"ignored")
        with redirect_stdout(io.StringIO()):
            frozen.main(["--root", str(self.root), "--write"])
        first = self.manifest.read_bytes()
        records = json.loads(first)
        self.assertEqual(list(records), sorted(frozen.REPORTS))
        self.assertNotIn("dist/study/selector_timing.json", records)
        for name in ("dist/study/benchmark_extension.csv", "dist/study/benchmark_deepseek.csv"):
            self.assertEqual(records[name], hashlib.sha256(name.encode() + b"\r\n").hexdigest())
        other = self.root / "copy"
        other.mkdir()
        (self.root / "dist").rename(other / "dist")
        (other / "dist/study/selector_timing.json").unlink()
        frozen.verify(other, write=True)
        self.assertEqual(first, (other / frozen.MANIFEST).read_bytes())
        with redirect_stdout(io.StringIO()):
            frozen.main(["--root", str(other), "--check"])

    def test_changed_or_missing_reports_cannot_refresh_reference_on_check(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            frozen.verify(self.root)
        self.assertFalse(self.manifest.parent.exists())
        frozen.verify(self.root, write=True)
        original = self.manifest.read_bytes()
        report = self.study / "benchmark_extension.csv"
        report.write_bytes(report.read_bytes().replace(b"\r\n", b"\n"))
        errors = io.StringIO()
        with redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
            frozen.main(["--root", str(self.root)])
        self.assertEqual(failure.exception.code, 1)
        self.assertIn("dist/study/benchmark_extension.csv", errors.getvalue())
        self.assertEqual(self.manifest.read_bytes(), original)
        report.unlink()
        for write in (False, True):
            with self.assertRaisesRegex(ValueError, "missing"):
                frozen.verify(self.root, write=write)
            self.assertEqual(self.manifest.read_bytes(), original)

    def test_manifest_cannot_add_remove_or_repeat_paths(self):
        frozen.verify(self.root, write=True)
        original = self.manifest.read_bytes()
        records = json.loads(original)
        missing = records.copy()
        digest = missing.pop("dist/study/benchmark_deepseek.csv")
        extra = {**records, "../other.json": digest}
        duplicate = original.replace(b"{\n", b'{\n  "dist/study/benchmark_deepseek.csv": "",\n')
        for changed in (json.dumps(missing).encode(), json.dumps(extra).encode(), duplicate, b"{"):
            self.manifest.write_bytes(changed)
            with self.assertRaises(ValueError):
                frozen.verify(self.root)
            self.assertEqual(self.manifest.read_bytes(), changed)

    def test_symlinks_are_rejected_even_with_identical_bytes(self):
        frozen.verify(self.root, write=True)
        for path in (self.study / "audit_tables.tex", self.study, self.manifest):
            target = path.with_name("renamed")
            path.rename(target)
            path.symlink_to(target, target_is_directory=target.is_dir())
            for write in (False, True):
                with self.assertRaisesRegex(ValueError, "symlink"):
                    frozen.verify(self.root, write=write)
            path.unlink()
            target.rename(path)
