"""Verify the frozen offline study reports, or refresh their SHA-256 digests."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "data/frozen_reports.json"

# Only deterministic replay outputs. Never discover paths from the filesystem
# or use keys from a supplied manifest to decide which files to read.
REPORTS = (
    "dist/study/audit_tables.tex",
    "dist/study/balanced_donors.json",
    "dist/study/benchmark_controls.json",
    "dist/study/benchmark_deepseek.csv",
    "dist/study/benchmark_deepseek.json",
    "dist/study/benchmark_extension.csv",
    "dist/study/benchmark_extension.json",
    "dist/study/benchmark_matched.json",
    "dist/study/benchmark_natural.csv",
    "dist/study/benchmark_tables.tex",
    "dist/study/benchmark_transfer.csv",
    "dist/study/benchmark_transfer.json",
    "dist/study/blind_replay.json",
    "dist/study/cf_replication.json",
    "dist/study/common_support.json",
    "dist/study/count_boundary.json",
    "dist/study/coverage_audit.json",
    "dist/study/eligibility_study.json",
    "dist/study/evidence_tables.csv",
    "dist/study/evidence_tables.tex",
    "dist/study/heldout_model.json",
    "dist/study/proposal_budget.json",
    "dist/study/target_overlap.json",
    "dist/study/exposure_sweep.csv",
    "dist/study/exposure_sweep.json",
    "dist/study/insertion_certificate.json",
    "dist/study/livebench.csv",
    "dist/study/livebench.json",
    "dist/study/matched_interventions.json",
    "dist/study/mbpp_balance.json",
    "dist/study/mbpp_control.json",
    "dist/study/model_sweep.csv",
    "dist/study/model_sweep.json",
    "dist/study/new_patterns.json",
    "dist/study/order_sensitivity.csv",
    "dist/study/order_sensitivity.json",
    "dist/study/placebo_study.json",
    "dist/study/position_study.csv",
    "dist/study/position_study.json",
    "dist/study/ranking_control.json",
    "dist/study/source_diagnostic.json",
    "dist/study/strict_sweep.csv",
    "dist/study/strict_sweep.json",
    "dist/study/sweep_tables.tex",
    "dist/study/task_uncertainty.json",
    "dist/study/width_attribution.json",
    "dist/study/window_study.json",
)


def regular_file(root, name, *, allow_missing=False):
    path = root
    for part in Path(name).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlink in {name}")
    if not path.is_file() and not (allow_missing and not path.exists()):
        raise ValueError(f"missing or non-regular file {name}")
    return path


def digests(root):
    results = {}
    for name in REPORTS:
        path = regular_file(root, name)
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        results[name] = digest.hexdigest()
    return results


def verify(root, *, write=False):
    manifest = regular_file(root, MANIFEST, allow_missing=write)
    records = digests(root)
    content = (json.dumps(records, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if write:
        manifest.parent.mkdir(exist_ok=True)
        # Keep the existing reference intact until the replacement is complete.
        with TemporaryDirectory(dir=manifest.parent) as folder:
            replacement = Path(folder) / manifest.name
            replacement.write_bytes(content)
            replacement.replace(manifest)
        return

    saved = manifest.read_bytes()
    if saved != content:
        expected = json.loads(saved)
        if not isinstance(expected, dict) or expected.keys() != records.keys():
            raise ValueError(f"{MANIFEST} does not match the report allowlist")
        changed = [name for name, digest in records.items() if expected[name] != digest]
        if changed:
            raise ValueError("digest mismatch for " + ", ".join(changed))
        raise ValueError(f"non-canonical or duplicate entries in {MANIFEST}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=ROOT, help="study root (defaults to the project root)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify without writing (default)")
    mode.add_argument("--write", action="store_true", help=f"write the reference digests to {MANIFEST}")
    args = parser.parse_args(argv)
    try:
        verify(args.root, write=args.write)
    except OSError as exc:
        parser.exit(1, f"Frozen report I/O failed - {exc.strerror}\n")
    except ValueError as exc:
        parser.exit(1, f"Frozen report verification failed - {exc}\n")
    print("Wrote" if args.write else "Verified", len(REPORTS), "report digests in", MANIFEST)


if __name__ == "__main__":
    main()
