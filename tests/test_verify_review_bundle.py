"""Adversarial tests for the standalone anonymous review ZIP verifier."""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path, PurePosixPath
import tempfile
import unittest
import warnings
import zipfile

from scripts.verify_review_bundle import MANIFEST_NAME, verify_review_bundle


def manifest_for(files: dict[str, bytes]) -> bytes:
    return json.dumps(
        {
            "format": "anonymous-review-artifact-manifest-v1",
            "manifest_self_hash": None,
            "files": [
                {
                    "path": name,
                    "size_bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
                for name, payload in sorted(files.items())
            ],
        },
        sort_keys=True,
    ).encode("utf-8")


def write_archive(path: Path, members: list[tuple[str, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members:
            archive.writestr(name, payload)
    return path


class VerifyReviewBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def make_valid_archive(self) -> Path:
        files = {"README.md": b"anonymous replay\n", "src/check.py": b"print('ok')\n"}
        members = [(name, payload) for name, payload in files.items()]
        members.append((MANIFEST_NAME, manifest_for(files)))
        return write_archive(self.directory / "valid.zip", members)

    def make_archive_with_payload(self, payload: bytes, name: str = "README.md") -> Path:
        files = {name: payload}
        return write_archive(
            self.directory / "adversarial.zip",
            [(name, payload), (MANIFEST_NAME, manifest_for(files))],
        )

    def test_accepts_valid_manifested_archive_without_extracting(self):
        archive = self.make_valid_archive()
        result = verify_review_bundle(archive)
        self.assertEqual(result, {"members": 3, "hashed_files": 2})
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()), ["valid.zip"])

    def test_rejects_duplicate_zip_member(self):
        files = {"README.md": b"first"}
        members = [
            ("README.md", b"first"),
            ("README.md", b"second"),
            (MANIFEST_NAME, manifest_for(files)),
        ]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            archive = write_archive(self.directory / "duplicate.zip", members)
        with self.assertRaisesRegex(ValueError, "duplicate member"):
            verify_review_bundle(archive)

    def test_rejects_unsafe_member_names_without_writing_outside(self):
        unsafe_names = ("../escape", "/absolute", "a\\b", "a//b", "a/./b", "C:/drive")
        for index, unsafe in enumerate(unsafe_names):
            with self.subTest(unsafe=unsafe):
                archive = write_archive(
                    self.directory / f"unsafe-{index}.zip",
                    [(unsafe, b"payload"), (MANIFEST_NAME, manifest_for({unsafe: b"payload"}))],
                )
                with self.assertRaises(ValueError):
                    verify_review_bundle(archive)
        self.assertFalse((self.directory.parent / "escape").exists())

    def test_rejects_non_neutral_member_path(self):
        name = f"{date(2030, 1, 2).isoformat()}/results.json"
        files = {name: b"anonymous result"}
        archive = write_archive(
            self.directory / "identity-path.zip",
            [(name, files[name]), (MANIFEST_NAME, manifest_for(files))],
        )
        with self.assertRaisesRegex(ValueError, "non-neutral archive member path"):
            verify_review_bundle(archive)

    def test_rejects_conference_urls_and_iso_dates(self):
        site = "https://example.invalid"
        cases = (
            (f"{site}/conference/track".encode(), "conference URL"),
            (date(2030, 3, 14).isoformat().encode(), "ISO date"),
        )
        for index, (payload, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                archive = self.make_archive_with_payload(payload)
                archive.rename(self.directory / f"privacy-{index}.zip")
                with self.assertRaisesRegex(ValueError, expected):
                    verify_review_bundle(self.directory / f"privacy-{index}.zip")

    def test_allows_dataset_url_without_matching_venue_substrings(self):
        archive = self.make_archive_with_payload(
            b"https://huggingface.co/datasets/nebius/SWE-rebench-V2"
        )
        self.assertEqual(verify_review_bundle(archive)["hashed_files"], 1)

    def test_rejects_local_paths_email_and_credential_shaped_tokens(self):
        domain = b"example.invalid"
        synthetic = b"A" * 24
        cases = (
            (str(PurePosixPath("/", "home", "example", "input.txt")).encode(), "local user path"),
            (b"contact author@" + domain, "email address"),
            (b"api_key=" + synthetic, "credential-shaped token"),
            (b"Authorization: Bearer " + synthetic, "credential-shaped token"),
        )
        for index, (payload, expected) in enumerate(cases):
            with self.subTest(expected=expected, payload=payload):
                archive = self.make_archive_with_payload(payload)
                target = self.directory / f"sensitive-{index}.zip"
                archive.rename(target)
                with self.assertRaisesRegex(ValueError, expected):
                    verify_review_bundle(target)

    def test_inspects_decoded_python_literals_without_running_code(self):
        for source in (
            br'contact = "review\x40example.invalid"',
            br'contact = b"review@" b"example.invalid"',
            br'contact = "review" + ("@" + "example.invalid")',
        ):
            payload = b"raise RuntimeError()\n" + source
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "Python literal contains email"):
                verify_review_bundle(self.make_archive_with_payload(payload, "script.py"))

    def test_rejects_sensitive_text_split_across_stream_chunks(self):
        boundary = 1024 * 1024
        payload = b"x" * (boundary - 6) + date(2030, 4, 19).isoformat().encode() + b"y"
        archive = self.make_archive_with_payload(payload)
        with self.assertRaisesRegex(ValueError, "ISO date"):
            verify_review_bundle(archive)

    def test_rejects_nonempty_zip_comment(self):
        archive = self.make_valid_archive()
        with zipfile.ZipFile(archive, "a") as writable:
            writable.comment = b"generated from a private checkout"
        with self.assertRaisesRegex(ValueError, "ZIP archive comment"):
            verify_review_bundle(archive)

    def test_rejects_raw_nul_in_zip_member_name(self):
        files = {"badname": b"payload"}
        original = write_archive(
            self.directory / "nul-source.zip",
            [("badname", b"payload"), (MANIFEST_NAME, manifest_for(files))],
        )
        raw = original.read_bytes()
        self.assertEqual(raw.count(b"badname"), 2)
        malformed = self.directory / "nul-name.zip"
        malformed.write_bytes(raw.replace(b"badname", b"bad\x00ame"))
        with self.assertRaisesRegex(ValueError, "control character"):
            verify_review_bundle(malformed)

    def test_rejects_extra_zip_member(self):
        files = {"README.md": b"readme"}
        members = [
            ("README.md", files["README.md"]),
            ("extra.txt", b"unlisted"),
            (MANIFEST_NAME, manifest_for(files)),
        ]
        with self.assertRaisesRegex(ValueError, "unlisted member"):
            verify_review_bundle(write_archive(self.directory / "extra.zip", members))

    def test_rejects_missing_zip_member(self):
        listed = {"README.md": b"readme", "src/check.py": b"check"}
        members = [
            ("README.md", listed["README.md"]),
            (MANIFEST_NAME, manifest_for(listed)),
        ]
        with self.assertRaisesRegex(ValueError, "missing listed member"):
            verify_review_bundle(write_archive(self.directory / "missing.zip", members))

    def test_rejects_manifest_size_mismatch(self):
        files = {"README.md": b"readme"}
        manifest = json.loads(manifest_for(files))
        manifest["files"][0]["size_bytes"] += 1
        archive = write_archive(
            self.directory / "bad-size.zip",
            [("README.md", files["README.md"]), (MANIFEST_NAME, json.dumps(manifest).encode())],
        )
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            verify_review_bundle(archive)

    def test_rejects_manifest_hash_mismatch(self):
        files = {"README.md": b"readme"}
        manifest = json.loads(manifest_for(files))
        manifest["files"][0]["sha256"] = "0" * 64
        archive = write_archive(
            self.directory / "bad-hash.zip",
            [("README.md", files["README.md"]), (MANIFEST_NAME, json.dumps(manifest).encode())],
        )
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            verify_review_bundle(archive)

    def test_rejects_duplicate_manifest_path(self):
        files = {"README.md": b"readme"}
        manifest = json.loads(manifest_for(files))
        manifest["files"].append(dict(manifest["files"][0]))
        archive = write_archive(
            self.directory / "bad-manifest.zip",
            [("README.md", files["README.md"]), (MANIFEST_NAME, json.dumps(manifest).encode())],
        )
        with self.assertRaisesRegex(ValueError, "duplicate path"):
            verify_review_bundle(archive)

    def test_rejects_symlink_and_directory_entries(self):
        for index, (name, mode) in enumerate((("link", 0o120777), ("folder/", 0o040755))):
            with self.subTest(name=name):
                archive_path = self.directory / f"special-{index}.zip"
                with zipfile.ZipFile(archive_path, "w") as archive:
                    info = zipfile.ZipInfo(name)
                    info.external_attr = mode << 16
                    archive.writestr(info, b"target")
                with self.assertRaises(ValueError):
                    verify_review_bundle(archive_path)

    def test_cli_module_succeeds_for_valid_archive(self):
        archive = self.make_valid_archive()
        from scripts.verify_review_bundle import main

        self.assertEqual(main([str(archive)]), 0)


if __name__ == "__main__":
    unittest.main()
