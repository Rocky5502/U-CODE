from __future__ import annotations

import os
import stat

import pytest

from ucode import wasi_runtime


requires_wasi = pytest.mark.skipif(
    not wasi_runtime.FEASIBILITY_ROOT.exists(),
    reason="optional pinned CPython and Wasmtime distribution is absent",
)


def test_missing_runtime_fails_before_initialization(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(wasi_runtime, "CPYTHON_ARCHIVE", tmp_path / "missing.zip")
    with pytest.raises(RuntimeError, match="CPython release ZIP is missing"):
        wasi_runtime.verify_pinned_artifacts()


@requires_wasi
def test_pinned_artifacts_and_stdlib_tree_are_hash_bound_and_read_only() -> None:
    artifacts = wasi_runtime.verify_pinned_artifacts()
    assert artifacts["cpython_archive_sha256"] == wasi_runtime.CPYTHON_ARCHIVE_SHA256
    assert artifacts["wasmtime_capi_archive_sha256"] == wasi_runtime.WASMTIME_CAPI_ARCHIVE_SHA256

    stdlib = wasi_runtime.prepare_read_only_stdlib()
    root = wasi_runtime.STDLIB_ROOT
    assert stdlib["file_count"] == 529
    assert stdlib["bytes"] == 10_316_139
    assert stdlib["manifest_sha256"] == "240f68ff1176656ec3c00bb7a920524a0c90a194da907f7b20122c241f4a262d"
    assert stdlib["symlinks"] == 0
    assert stdlib["writable_files"] == 0
    assert (root / "lib-dynload").is_dir()
    assert list((root / "lib-dynload").iterdir()) == []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        assert not os.path.islink(directory)
        assert os.stat(directory, follow_symlinks=False).st_mode & 0o222 == 0
        for name in dirnames:
            assert not os.path.islink(os.path.join(directory, name))
            assert os.stat(os.path.join(directory, name), follow_symlinks=False).st_mode & 0o222 == 0
        for name in filenames:
            path = os.path.join(directory, name)
            mode = os.stat(path, follow_symlinks=False).st_mode
            assert stat.S_ISREG(mode)
            assert mode & 0o222 == 0

    imports = wasi_runtime.inspect_pinned_wasi_imports()
    assert imports["import_count"] == 42
    assert imports["modules"] == ["wasi_snapshot_preview1"]
    assert imports["process_spawn_import"] is False
    assert sorted(imports["socket_imports"]) == [
        "sock_accept", "sock_recv", "sock_send", "sock_shutdown"
    ]


@requires_wasi
def test_authored_fixture_suite_enforces_wasi_boundaries() -> None:
    report = wasi_runtime.run_authored_self_check()

    assert report["status"] == "passed"
    assert report["candidate_execution"].startswith("not performed")
    assert report["guest_environment"] == "empty"
    assert report["wasm_imports"]["process_spawn_import"] is False
    assert report["guest_preopens"] == [
        {"guest_path": "/usr/local/lib/python3.14", "permissions": "read-only"}
    ]
    assert report["feature_fixture"]["passed"] is True
    assert "collections.Counter" in report["feature_fixture"]["checks"]
    assert report["confinement_fixture"] == {
        "env_empty": True,
        "outside_read_denied": True,
        "outside_write_denied": True,
        "stdlib_write_denied": True,
        "stdlib_create_denied": True,
        "runtime_read_denied": True,
        "runtime_write_denied": True,
    }
    assert report["fuel_fixture"]["passed"] is True
    assert report["fuel_fixture"]["trap_code"] == wasi_runtime._TRAP_OUT_OF_FUEL
    assert report["memory_fixture"]["passed"] is True
    assert report["memory_fixture"]["limit_bytes"] == 80 * 1024 * 1024
    assert report["memory_fixture"]["completed_1MiB_allocations"] < 128
    assert report["output_fixture"]["passed"] is True
    assert report["output_fixture"]["captured_bytes"] == 1024
    assert report["stderr_fixture"]["passed"] is True
    assert report["stderr_fixture"]["captured_bytes"] == 512
    assert report["wall_fixture"]["passed"] is True
    assert "socket fixture denied" in report["network_capability"]
    assert "process fixture denied" in report["process_capability"]


def test_result_model_preserves_runtime_configuration_errors() -> None:
    result = wasi_runtime.RunResult(0, b"{}", b"", 1, None, False, False,
                                    runtime_error=True)
    with pytest.raises(RuntimeError, match="authored fixture failed"):
        wasi_runtime._decode_fixture(result)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fuel": 0},
        {"fuel": 10_000_000_001},
        {"memory_bytes": 39 * 1024 * 1024},
        {"stdout_bytes": 1024 * 1024 + 1},
        {"stderr_bytes": -1},
        {"wall_seconds": 0.01},
        {"wall_seconds": 61},
    ],
)
def test_runner_rejects_unbounded_or_invalid_limits(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        wasi_runtime._invoke_fixed_fixture("print(1)\n", **kwargs)


def test_runner_rejects_oversized_or_empty_source_without_execution() -> None:
    with pytest.raises(ValueError):
        wasi_runtime._invoke_fixed_fixture("")
    with pytest.raises(ValueError):
        wasi_runtime._invoke_fixed_fixture("#" + "x" * wasi_runtime.MAX_SOURCE_BYTES)
