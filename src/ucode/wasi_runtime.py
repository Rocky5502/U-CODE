"""Bounded, local WASI CPython authored-fixture checks.

This module deliberately has no HumanEval or candidate-execution interface.
It prepares a hash-checked pure-Python stdlib from a pinned CPython WASI ZIP,
then runs only the fixed self-check fixtures below through a pinned Wasmtime
C API. The sole guest preopen is the stdlib directory, granted read-only.

The native helper is built locally under ignored ``runs/`` from the embedded,
reviewable C source. The parent starts one fixed helper process per fixture so
it can impose an independent wall deadline and reap the process group. WASI
does not provide a guest process-spawn capability. No host environment is
inherited into the guest, and the helper supplies no network capabilities.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import signal
import stat
import struct
import subprocess
import tempfile
import tarfile
from typing import Any
import uuid
import zipfile


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
RUN_ROOT = REPOSITORY_ROOT / "runs" / "wasi-python-runtime"
FEASIBILITY_ROOT = REPOSITORY_ROOT / "runs" / "wasi-python-feasibility-2026-12-27"
CPYTHON_ARCHIVE = FEASIBILITY_ROOT / "downloads" / "python-3.14.11-wasi_sdk-24.zip"
CPYTHON_WASM = FEASIBILITY_ROOT / "local" / "python-3.14.11.wasm"
WASMTIME_CAPI_ARCHIVE = (
    FEASIBILITY_ROOT / "downloads" / "wasmtime-v52.0.1-aarch64-macos-c-api.tar.xz"
)
WASMTIME_CAPI_ROOT = FEASIBILITY_ROOT / "c-api"
WASMTIME_LIBRARY = WASMTIME_CAPI_ROOT / "lib" / "libwasmtime.dylib"
WASMTIME_INCLUDE = WASMTIME_CAPI_ROOT / "include"
STDLIB_ROOT = RUN_ROOT / "python-3.14.11-stdlib"
GUEST_STDLIB_PATH = "/usr/local/lib/python3.14"
HELPER_SOURCE = RUN_ROOT / "wasmtime_runner.c"
HELPER_BINARY = RUN_ROOT / "wasmtime_runner"
_HELPER_READY = False
_HELPER_BINARY_SHA256: str | None = None

CPYTHON_ARCHIVE_SHA256 = "b14b2a33a64ab8b48cc21ab0fcc87d6164de8b60edb174d75a031ccea5112a81"
CPYTHON_WASM_SHA256 = "00805eb5041171135caa2f6b1412312f90f20649c9175004aba6e34c4445368f"
CPYTHON_WASM_BYTES = 30_810_320
WASMTIME_CAPI_ARCHIVE_SHA256 = "225fea0c00601820a3e6a61a6cc1ad7556c48c4aaab18058901470aaf2524fbf"
WASMTIME_LIBRARY_SHA256 = "cc750e9fd5fbaf63b773f9bf813860e086a08fbecc1df6c23f75dd5a27b57158"
EXPECTED_CPYTHON_ZIP_MEMBERS = 586
MAX_ZIP_UNCOMPRESSED = 42 * 1024 * 1024
MAX_STDLIB_FILES = 600
MAX_STDLIB_BYTES = 12 * 1024 * 1024
MAX_STDLIB_FILE_BYTES = 1024 * 1024
MAX_SOURCE_BYTES = 64 * 1024
DEFAULT_FUEL = 4_000_000_000
DEFAULT_MEMORY_BYTES = 128 * 1024 * 1024
DEFAULT_STDOUT_BYTES = 16 * 1024
DEFAULT_STDERR_BYTES = 16 * 1024
DEFAULT_WALL_SECONDS = 30.0
_FRAME = struct.Struct("<4sIIB3xQII")
_FRAME_MAGIC = b"UCR1"
_FLAG_STDOUT_LIMIT = 1
_FLAG_STDERR_LIMIT = 2
_FLAG_TRAP = 4
_FLAG_RUNTIME_ERROR = 8
_TRAP_OUT_OF_FUEL = 11

_EXCLUDED_STDLIB_PARTS = {
    "test", "tests", "idlelib", "tkinter", "turtledemo", "venv",
    "ensurepip", "site-packages",
}


_C_RUNNER_SOURCE = r'''#include <wasmtime.h>
#include <errno.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { FLAG_STDOUT_LIMIT = 1, FLAG_STDERR_LIMIT = 2,
       FLAG_TRAP = 4, FLAG_RUNTIME_ERROR = 8 };
typedef struct {
  unsigned char *bytes;
  size_t length;
  size_t limit;
  bool exceeded;
} bounded_buffer;
typedef struct {
  unsigned char magic[4];
  uint32_t status;
  uint32_t flags;
  uint8_t trap_code;
  uint8_t padding[3];
  uint64_t fuel_remaining;
  uint32_t stdout_length;
  uint32_t stderr_length;
} result_header;

static ptrdiff_t capture(void *data, const unsigned char *bytes, size_t length) {
  bounded_buffer *buffer = (bounded_buffer *)data;
  size_t available = buffer->limit - buffer->length;
  size_t copied = length < available ? length : available;
  if (copied != 0) {
    memcpy(buffer->bytes + buffer->length, bytes, copied);
    buffer->length += copied;
  }
  if (copied != length) {
    buffer->exceeded = true;
    return copied == 0 ? -(ptrdiff_t)EFBIG : (ptrdiff_t)copied;
  }
  return (ptrdiff_t)length;
}

static bool parse_u64(const char *text, uint64_t *value) {
  char *end = NULL;
  errno = 0;
  unsigned long long parsed = strtoull(text, &end, 10);
  if (errno != 0 || end == text || *end != '\0') return false;
  *value = (uint64_t)parsed;
  return true;
}

static bool read_file(const char *path, unsigned char **bytes, size_t *length) {
  FILE *file = fopen(path, "rb");
  if (file == NULL) return false;
  if (fseek(file, 0, SEEK_END) != 0) { fclose(file); return false; }
  long end = ftell(file);
  if (end < 8 || end > 40000000L || fseek(file, 0, SEEK_SET) != 0) {
    fclose(file); return false;
  }
  *length = (size_t)end;
  *bytes = (unsigned char *)malloc(*length);
  if (*bytes == NULL) { fclose(file); return false; }
  bool ok = fread(*bytes, 1, *length, file) == *length;
  fclose(file);
  return ok;
}

static void set_message(bounded_buffer *buffer, const char *message) {
  if (buffer == NULL || message == NULL) return;
  (void)capture(buffer, (const unsigned char *)message, strlen(message));
}

static bool emit_result(uint32_t status, uint32_t flags, uint8_t trap_code,
                        uint64_t fuel_remaining, bounded_buffer *out,
                        bounded_buffer *err) {
  result_header header = {{'U','C','R','1'}, status, flags, trap_code,
                          {0,0,0}, fuel_remaining,
                          (uint32_t)out->length, (uint32_t)err->length};
  if (fwrite(&header, 1, sizeof(header), stdout) != sizeof(header)) return false;
  if (out->length && fwrite(out->bytes, 1, out->length, stdout) != out->length) return false;
  if (err->length && fwrite(err->bytes, 1, err->length, stdout) != err->length) return false;
  return fflush(stdout) == 0;
}

int main(int argc, char **argv) {
  if (argc != 8 || strlen(argv[3]) > 65536) return 64;
  uint64_t fuel = 0, memory = 0, out_limit = 0, err_limit = 0;
  if (!parse_u64(argv[4], &fuel) || !parse_u64(argv[5], &memory) ||
      !parse_u64(argv[6], &out_limit) || !parse_u64(argv[7], &err_limit) ||
      fuel == 0 || memory < 40u * 1024u * 1024u ||
      out_limit > 1048576 || err_limit > 1048576) return 64;
  bounded_buffer out = {0}, err = {0};
  out.limit = (size_t)out_limit; err.limit = (size_t)err_limit;
  out.bytes = (unsigned char *)calloc(out.limit ? out.limit : 1, 1);
  err.bytes = (unsigned char *)calloc(err.limit ? err.limit : 1, 1);
  if (out.bytes == NULL || err.bytes == NULL) return 70;

  unsigned char *wasm = NULL;
  size_t wasm_length = 0;
  if (!read_file(argv[1], &wasm, &wasm_length) || wasm_length < 8 ||
      memcmp(wasm, "\0asm\1\0\0\0", 8) != 0) return 65;

  uint32_t status = UINT32_MAX;
  uint32_t flags = 0;
  uint8_t trap_code = UINT8_MAX;
  uint64_t fuel_remaining = UINT64_MAX;
  wasm_config_t *config = wasm_config_new();
  if (config == NULL) return 70;
  wasmtime_config_consume_fuel_set(config, true);
  wasmtime_config_max_wasm_stack_set(config, 512u * 1024u);
  wasm_engine_t *engine = wasm_engine_new_with_config(config);
  if (engine == NULL) return 70;
  wasmtime_module_t *module = NULL;
  wasmtime_error_t *error = wasmtime_module_new(engine, wasm, wasm_length, &module);
  free(wasm);
  if (error != NULL) {
    flags |= FLAG_RUNTIME_ERROR;
    set_message(&err, "module compilation failed");
    wasmtime_error_delete(error);
    bool emitted = emit_result(status, flags, trap_code, fuel_remaining, &out, &err);
    wasm_engine_delete(engine); free(out.bytes); free(err.bytes);
    return emitted ? 0 : 70;
  }

  wasmtime_store_t *store = wasmtime_store_new(engine, NULL, NULL);
  if (store == NULL) return 70;
  wasmtime_store_limiter(store, (int64_t)memory, 100000, 1, 1, 1);
  wasmtime_context_t *context = wasmtime_store_context(store);
  bool wasi_ready = true;
  error = wasmtime_context_set_fuel(context, fuel);
  if (error != NULL) {
    flags |= FLAG_RUNTIME_ERROR; set_message(&err, "fuel configuration failed");
    wasmtime_error_delete(error);
    wasi_ready = false;
  }

  wasi_config_t *wasi = wasi_config_new();
  if (wasi == NULL) {
    flags |= FLAG_RUNTIME_ERROR; set_message(&err, "WASI configuration failed");
    wasi_ready = false;
  } else {
    const char *guest_argv[] = {"python.wasm", "-I", "-S", "-B", "-c", argv[3]};
    if (!wasi_config_set_argv(wasi, 6, guest_argv) ||
        !wasi_config_preopen_dir(wasi, argv[2], "/usr/local/lib/python3.14", false)) {
      flags |= FLAG_RUNTIME_ERROR; set_message(&err, "WASI argv or read-only preopen setup failed");
      wasi_ready = false;
    }
    wasi_config_set_stdout_custom(wasi, capture, &out, NULL);
    wasi_config_set_stderr_custom(wasi, capture, &err, NULL);
    error = wasmtime_context_set_wasi(context, wasi);
    if (error != NULL) {
      flags |= FLAG_RUNTIME_ERROR; set_message(&err, "WASI context setup failed");
      wasmtime_error_delete(error);
      wasi_ready = false;
    }
  }

  wasmtime_linker_t *linker = wasmtime_linker_new(engine);
  if (linker == NULL) {
    flags |= FLAG_RUNTIME_ERROR; set_message(&err, "linker allocation failed");
  } else if ((error = wasmtime_linker_define_wasi(linker)) != NULL) {
    flags |= FLAG_RUNTIME_ERROR; set_message(&err, "WASI linker setup failed");
    wasmtime_error_delete(error);
  } else if (!wasi_ready) {
    /* Fail closed. Do not instantiate a module after any capability setup error. */
  } else {
    wasmtime_instance_t instance;
    wasm_trap_t *trap = NULL;
    error = wasmtime_linker_instantiate(linker, context, module, &instance, &trap);
    if (error != NULL) {
      int exit_status = 0;
      if (wasmtime_error_exit_status(error, &exit_status)) {
        status = (uint32_t)exit_status;
      } else {
        flags |= FLAG_RUNTIME_ERROR;
        set_message(&err, "module instantiation failed");
      }
      wasmtime_error_delete(error);
    } else if (trap != NULL) {
      flags |= FLAG_TRAP;
      (void)wasmtime_trap_code(trap, &trap_code);
      wasm_trap_delete(trap);
    } else {
      wasmtime_extern_t item;
      if (!wasmtime_instance_export_get(context, &instance, "_start", 6, &item) ||
          item.kind != WASMTIME_EXTERN_FUNC) {
        flags |= FLAG_RUNTIME_ERROR; set_message(&err, "Python _start export unavailable");
      } else {
        trap = NULL;
        error = wasmtime_func_call(context, &item.of.func, NULL, 0, NULL, 0, &trap);
        wasmtime_extern_delete(&item);
        if (error != NULL) {
          int exit_status = 0;
          if (wasmtime_error_exit_status(error, &exit_status)) {
            status = (uint32_t)exit_status;
          } else {
            flags |= FLAG_RUNTIME_ERROR; set_message(&err, "WASI call failed");
          }
          wasmtime_error_delete(error);
        } else if (trap != NULL) {
          flags |= FLAG_TRAP;
          (void)wasmtime_trap_code(trap, &trap_code);
          wasm_trap_delete(trap);
        } else {
          status = 0;
        }
      }
    }
  }
  if (out.exceeded) flags |= FLAG_STDOUT_LIMIT;
  if (err.exceeded) flags |= FLAG_STDERR_LIMIT;
  if (wasmtime_context_get_fuel(context, &fuel_remaining) != NULL)
    fuel_remaining = UINT64_MAX;

  bool emitted = emit_result(status, flags, trap_code, fuel_remaining, &out, &err);
  if (linker != NULL) wasmtime_linker_delete(linker);
  wasmtime_store_delete(store);
  wasmtime_module_delete(module);
  wasm_engine_delete(engine);
  free(out.bytes); free(err.bytes);
  return emitted ? 0 : 70;
}
'''


@dataclass(frozen=True)
class RunResult:
    """Bounded result from one fixed Wasmtime invocation."""

    exit_code: int | None
    stdout: bytes
    stderr: bytes
    fuel_consumed: int | None
    trap_code: int | None
    stdout_limited: bool
    stderr_limited: bool
    timed_out: bool = False
    runtime_error: bool = False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _require_file_hash(path: Path, expected: str, label: str) -> None:
    if not path.is_file() or path.is_symlink():
        raise RuntimeError(f"pinned {label} is missing or not a regular file: {path}")
    observed = _sha256(path)
    if observed != expected:
        raise RuntimeError(f"pinned {label} digest mismatch: {observed}")


def verify_pinned_artifacts() -> dict[str, str]:
    """Verify enclosing official release archives and the WASI module bytes."""
    _require_file_hash(CPYTHON_ARCHIVE, CPYTHON_ARCHIVE_SHA256, "CPython release ZIP")
    _require_file_hash(CPYTHON_WASM, CPYTHON_WASM_SHA256, "CPython WASI module")
    _require_file_hash(
        WASMTIME_CAPI_ARCHIVE, WASMTIME_CAPI_ARCHIVE_SHA256,
        "Wasmtime C API release archive",
    )
    _require_file_hash(WASMTIME_LIBRARY, WASMTIME_LIBRARY_SHA256, "Wasmtime C API library")
    return {
        "cpython_archive_sha256": CPYTHON_ARCHIVE_SHA256,
        "cpython_wasm_sha256": CPYTHON_WASM_SHA256,
        "wasmtime_capi_archive_sha256": WASMTIME_CAPI_ARCHIVE_SHA256,
        "wasmtime_library_sha256": WASMTIME_LIBRARY_SHA256,
    }


def _read_uleb(data: bytes, offset: int, end: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while shift <= 35:
        if offset >= end:
            raise RuntimeError("truncated LEB128 in pinned Wasm module")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
    raise RuntimeError("oversized LEB128 in pinned Wasm module")


def _read_wasm_name(data: bytes, offset: int, end: int) -> tuple[str, int]:
    length, offset = _read_uleb(data, offset, end)
    if length > end - offset:
        raise RuntimeError("truncated import name in pinned Wasm module")
    try:
        name = data[offset:offset + length].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError("invalid import-name encoding in pinned Wasm module") from exc
    return name, offset + length


def _skip_wasm_limits(data: bytes, offset: int, end: int) -> int:
    flags, offset = _read_uleb(data, offset, end)
    _, offset = _read_uleb(data, offset, end)
    if flags & 1:
        _, offset = _read_uleb(data, offset, end)
    return offset


def inspect_pinned_wasi_imports() -> dict[str, Any]:
    """Read the fixed module import section and fail if it exposes spawn APIs."""
    _require_file_hash(CPYTHON_WASM, CPYTHON_WASM_SHA256, "CPython WASI module")
    data = CPYTHON_WASM.read_bytes()
    if len(data) != CPYTHON_WASM_BYTES or data[:8] != b"\0asm\x01\0\0\0":
        raise RuntimeError("pinned CPython WASI module has an unexpected size or version")
    offset = 8
    import_section: tuple[int, int] | None = None
    while offset < len(data):
        section_id = data[offset]
        offset += 1
        section_size, offset = _read_uleb(data, offset, len(data))
        section_end = offset + section_size
        if section_end > len(data):
            raise RuntimeError("truncated section in pinned Wasm module")
        if section_id == 2:
            if import_section is not None:
                raise RuntimeError("duplicate import section in pinned Wasm module")
            import_section = (offset, section_end)
        offset = section_end
    if import_section is None:
        raise RuntimeError("pinned CPython WASI module has no import section")
    cursor, section_end = import_section
    count, cursor = _read_uleb(data, cursor, section_end)
    if count > 256:
        raise RuntimeError("pinned CPython WASI module import count exceeds the bound")
    imports: list[tuple[str, str]] = []
    for _ in range(count):
        module_name, cursor = _read_wasm_name(data, cursor, section_end)
        field_name, cursor = _read_wasm_name(data, cursor, section_end)
        if cursor >= section_end:
            raise RuntimeError("truncated import descriptor in pinned Wasm module")
        kind = data[cursor]
        cursor += 1
        if kind == 0:  # function type index
            _, cursor = _read_uleb(data, cursor, section_end)
        elif kind == 1:  # table type
            if cursor >= section_end:
                raise RuntimeError("truncated table import in pinned Wasm module")
            cursor += 1  # reference type
            cursor = _skip_wasm_limits(data, cursor, section_end)
        elif kind == 2:  # memory type
            cursor = _skip_wasm_limits(data, cursor, section_end)
        elif kind == 3:  # global type
            if section_end - cursor < 2:
                raise RuntimeError("truncated global import in pinned Wasm module")
            cursor += 2
        elif kind == 4:  # tag type
            if cursor >= section_end:
                raise RuntimeError("truncated tag import in pinned Wasm module")
            cursor += 1
            _, cursor = _read_uleb(data, cursor, section_end)
        else:
            raise RuntimeError("unknown import kind in pinned Wasm module")
        imports.append((module_name, field_name))
    if cursor != section_end:
        raise RuntimeError("unexpected trailing bytes in pinned Wasm import section")
    modules = sorted({module for module, _ in imports})
    process_spawn = any(name in {"proc_spawn", "process_spawn"} for _, name in imports)
    if modules != ["wasi_snapshot_preview1"] or process_spawn:
        raise RuntimeError("pinned CPython module import surface violates the WASI policy")
    return {
        "import_count": len(imports),
        "modules": modules,
        "process_spawn_import": process_spawn,
        "socket_imports": sorted(name for _, name in imports if name.startswith("sock_")),
    }


def _stdlib_records() -> dict[str, tuple[int, str]]:
    verify_pinned_artifacts()
    records: dict[str, tuple[int, str]] = {}
    total = 0
    with zipfile.ZipFile(CPYTHON_ARCHIVE) as archive:
        members = archive.infolist()
        if len(members) != EXPECTED_CPYTHON_ZIP_MEMBERS:
            raise RuntimeError("CPython ZIP member count differs from the pinned release")
        try:
            lib_dynload = archive.getinfo("lib/python3.14/lib-dynload/")
        except KeyError as exc:
            raise RuntimeError("pinned CPython archive lacks its platform library directory") from exc
        if not lib_dynload.is_dir() or lib_dynload.file_size != 0 or stat.S_ISLNK(lib_dynload.external_attr >> 16):
            raise RuntimeError("pinned CPython platform library path is not a safe empty directory entry")
        uncompressed = sum(item.file_size for item in members)
        if uncompressed > MAX_ZIP_UNCOMPRESSED:
            raise RuntimeError("CPython ZIP exceeds the safe uncompressed-size bound")
        seen = set()
        for item in members:
            name = item.filename
            path = PurePosixPath(name)
            if (
                path.is_absolute() or "\\" in name or ".." in path.parts
                or any(part in {"", "."} for part in path.parts)
            ):
                raise RuntimeError(f"unsafe CPython archive member path: {name!r}")
            if name in seen:
                raise RuntimeError(f"duplicate CPython archive member: {name!r}")
            seen.add(name)
            mode = item.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise RuntimeError(f"symlink in pinned CPython ZIP: {name!r}")
            if item.is_dir():
                continue
            if not name.startswith("lib/python3.14/") or not name.endswith(".py"):
                continue
            relative_parts = path.parts[2:]
            if not relative_parts or any(part in _EXCLUDED_STDLIB_PARTS for part in relative_parts):
                continue
            relative = PurePosixPath(*relative_parts).as_posix()
            if not relative or relative.startswith("../"):
                raise RuntimeError(f"unsafe stdlib destination path: {relative!r}")
            if item.file_size > MAX_STDLIB_FILE_BYTES:
                raise RuntimeError(f"stdlib member exceeds per-file bound: {name!r}")
            data = archive.read(item)
            if len(data) != item.file_size:
                raise RuntimeError(f"short read from CPython member: {name!r}")
            total += len(data)
            if total > MAX_STDLIB_BYTES or len(records) >= MAX_STDLIB_FILES:
                raise RuntimeError("selected Python stdlib exceeds its extraction bounds")
            records[relative] = (len(data), hashlib.sha256(data).hexdigest())
    required = {
        "encodings/__init__.py", "encodings/utf_8.py", "typing.py",
        "collections/__init__.py", "json/__init__.py", "socket.py", "subprocess.py",
    }
    if not required.issubset(records):
        raise RuntimeError(f"pinned stdlib is missing required modules: {sorted(required - records.keys())}")
    return records


def _manifest_digest(records: dict[str, tuple[int, str]]) -> str:
    raw = json.dumps(
        [[name, size, digest] for name, (size, digest) in sorted(records.items())],
        separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


def _actual_stdlib_records(root: Path) -> dict[str, tuple[int, str]]:
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError("stdlib directory is absent or is a symlink")
    records: dict[str, tuple[int, str]] = {}
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in tuple(dirnames):
            path = base / name
            if path.is_symlink() or not path.is_dir():
                raise RuntimeError("unexpected symlink or non-directory in stdlib tree")
        for name in filenames:
            path = base / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError("unexpected non-regular file in stdlib tree")
            relative = path.relative_to(root).as_posix()
            records[relative] = (info.st_size, _sha256(path))
    return records


def _actual_stdlib_directories(root: Path) -> set[str]:
    directories: set[str] = set()
    for directory, dirnames, _ in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in dirnames:
            path = base / name
            if path.is_symlink() or not path.is_dir():
                raise RuntimeError("unexpected symlink or non-directory in stdlib tree")
            directories.add(path.relative_to(root).as_posix())
    return directories


def prepare_read_only_stdlib() -> dict[str, Any]:
    """Extract the bounded, regular-file-only Python stdlib and verify hashes."""
    records = _stdlib_records()
    expected_directories = {"lib-dynload"}
    for relative in records:
        parent = PurePosixPath(relative).parent
        while str(parent) != ".":
            expected_directories.add(parent.as_posix())
            parent = parent.parent
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    if RUN_ROOT.is_symlink():
        raise RuntimeError("runtime artifact root must not be a symlink")
    if STDLIB_ROOT.exists():
        observed = _actual_stdlib_records(STDLIB_ROOT)
        if observed != records:
            raise RuntimeError("existing stdlib tree differs from the pinned archive")
        lib_dynload = STDLIB_ROOT / "lib-dynload"
        if lib_dynload.is_symlink() or (lib_dynload.exists() and (not lib_dynload.is_dir() or any(lib_dynload.iterdir()))):
            raise RuntimeError("stdlib lib-dynload path must be an empty regular directory")
        if not lib_dynload.exists():
            STDLIB_ROOT.chmod(0o755)
            try:
                lib_dynload.mkdir(mode=0o700)
            finally:
                STDLIB_ROOT.chmod(0o555)
            lib_dynload.chmod(0o555)
    else:
        stage = RUN_ROOT / f".stdlib-stage-{uuid.uuid4().hex}"
        stage.mkdir(mode=0o700)
        try:
            (stage / "lib-dynload").mkdir(mode=0o555)
            with zipfile.ZipFile(CPYTHON_ARCHIVE) as archive:
                for relative, (expected_size, expected_hash) in sorted(records.items()):
                    member = f"lib/python3.14/{relative}"
                    data = archive.read(member)
                    if len(data) != expected_size or hashlib.sha256(data).hexdigest() != expected_hash:
                        raise RuntimeError(f"stdlib member changed during extraction: {member}")
                    target = stage.joinpath(*PurePosixPath(relative).parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as output:
                        output.write(data)
                    target.chmod(0o444)
            for directory, dirnames, _ in os.walk(stage, topdown=False, followlinks=False):
                Path(directory).chmod(0o555)
            os.rename(stage, STDLIB_ROOT)
        except BaseException:
            # Only the fresh staging directory created above is removed here.
            for directory, dirnames, filenames in os.walk(stage, topdown=False, followlinks=False):
                for filename in filenames:
                    (Path(directory) / filename).chmod(0o600)
                    (Path(directory) / filename).unlink()
                for dirname in dirnames:
                    (Path(directory) / dirname).chmod(0o700)
                    (Path(directory) / dirname).rmdir()
            if stage.exists():
                stage.chmod(0o700)
                stage.rmdir()
            raise
    if _actual_stdlib_directories(STDLIB_ROOT) != expected_directories:
        raise RuntimeError("read-only stdlib directory layout differs from the pinned file set")
    observed = _actual_stdlib_records(STDLIB_ROOT)
    if observed != records:
        raise RuntimeError("read-only stdlib failed its post-extraction hash check")
    for directory, dirnames, filenames in os.walk(STDLIB_ROOT, topdown=False, followlinks=False):
        for filename in filenames:
            file_path = Path(directory) / filename
            file_path.chmod(0o444)
            if file_path.lstat().st_mode & 0o222:
                raise RuntimeError("stdlib file remained writable after permission tightening")
        for dirname in dirnames:
            dir_path = Path(directory) / dirname
            dir_path.chmod(0o555)
            if dir_path.lstat().st_mode & 0o222:
                raise RuntimeError("stdlib directory remained writable after permission tightening")
        current_dir = Path(directory)
        current_dir.chmod(0o555)
        if current_dir.lstat().st_mode & 0o222:
            raise RuntimeError("stdlib root remained writable after permission tightening")
    for directory, dirnames, filenames in os.walk(STDLIB_ROOT, followlinks=False):
        current_dir = Path(directory)
        if current_dir.lstat().st_mode & 0o222:
            raise RuntimeError("stdlib directory write bit found during final verification")
        for filename in filenames:
            if (current_dir / filename).lstat().st_mode & 0o222:
                raise RuntimeError("stdlib file write bit found during final verification")
    return {
        "root": str(STDLIB_ROOT),
        "file_count": len(records),
        "bytes": sum(size for size, _ in records.values()),
        "manifest_sha256": _manifest_digest(records),
        "writable_files": 0,
        "symlinks": 0,
    }


def _verify_capi_extraction() -> None:
    """Bind the local C headers and dylib to the verified official archive."""
    verify_pinned_artifacts()
    if WASMTIME_INCLUDE.is_symlink() or not WASMTIME_INCLUDE.is_dir():
        raise RuntimeError("local Wasmtime include root is missing or is a symlink")
    prefix = "wasmtime-v52.0.1-aarch64-macos-c-api/"
    expected: dict[str, str] = {}
    with tarfile.open(WASMTIME_CAPI_ARCHIVE, mode="r:xz") as archive:
        for member in archive.getmembers():
            if not member.name.startswith(prefix):
                continue
            if not (member.name.startswith(prefix + "include/") or member.name == prefix + "lib/libwasmtime.dylib"):
                continue
            if member.isdir():
                continue
            if member.issym() or member.islnk() or not member.isfile():
                raise RuntimeError("unexpected non-regular C API archive member")
            local = WASMTIME_CAPI_ROOT / member.name[len(prefix):]
            source = archive.extractfile(member)
            if source is None or not local.is_file() or local.is_symlink():
                raise RuntimeError(f"missing staged Wasmtime C API file: {local}")
            digest = hashlib.sha256()
            with source, local.open("rb") as actual:
                while True:
                    want = source.read(1024 * 1024)
                    got = actual.read(1024 * 1024)
                    if want != got:
                        raise RuntimeError(f"staged Wasmtime C API file differs from archive: {local}")
                    if not want:
                        break
                    digest.update(want)
            expected[str(local)] = digest.hexdigest()
    if (
        str(WASMTIME_LIBRARY) not in expected
        or str(WASMTIME_INCLUDE / "wasmtime.h") not in expected
        or str(WASMTIME_INCLUDE / "wasi.h") not in expected
    ):
        raise RuntimeError("pinned Wasmtime C API archive lacks its required library or header")
    actual_headers: set[str] = set()
    for directory, dirnames, filenames in os.walk(WASMTIME_INCLUDE, followlinks=False):
        base = Path(directory)
        for dirname in dirnames:
            candidate = base / dirname
            if candidate.is_symlink() or not candidate.is_dir():
                raise RuntimeError("unsafe local Wasmtime header directory")
        for filename in filenames:
            candidate = base / filename
            if candidate.is_symlink() or not candidate.is_file():
                raise RuntimeError("unsafe local Wasmtime header file")
            actual_headers.add(str(candidate))
    expected_headers = {path for path in expected if path.startswith(str(WASMTIME_INCLUDE) + os.sep)}
    if actual_headers != expected_headers:
        raise RuntimeError("local Wasmtime include tree has missing or extra files")


def _stage_pinned_capi_headers() -> None:
    """Complete the ignored local include tree from the verified release archive."""
    _require_file_hash(
        WASMTIME_CAPI_ARCHIVE, WASMTIME_CAPI_ARCHIVE_SHA256,
        "Wasmtime C API release archive",
    )
    if WASMTIME_INCLUDE.is_symlink():
        raise RuntimeError("local Wasmtime include root must not be a symlink")
    prefix = "wasmtime-v52.0.1-aarch64-macos-c-api/include/"
    total = 0
    with tarfile.open(WASMTIME_CAPI_ARCHIVE, mode="r:xz") as archive:
        for member in archive.getmembers():
            if not member.name.startswith(prefix):
                continue
            if member.isdir():
                continue
            if member.issym() or member.islnk() or not member.isfile():
                raise RuntimeError("unsafe member in pinned Wasmtime include archive")
            relative = PurePosixPath(member.name[len(prefix):])
            if relative.is_absolute() or ".." in relative.parts or "\\" in str(relative):
                raise RuntimeError("unsafe path in pinned Wasmtime include archive")
            total += member.size
            if total > 4 * 1024 * 1024:
                raise RuntimeError("pinned Wasmtime headers exceed the local staging bound")
            target = WASMTIME_INCLUDE.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = archive.extractfile(member)
            if stream is None:
                raise RuntimeError("unable to read pinned Wasmtime C API header")
            data = stream.read()
            if len(data) != member.size:
                raise RuntimeError("short read from pinned Wasmtime C API header")
            if target.exists():
                if target.is_symlink() or not target.is_file() or target.read_bytes() != data:
                    raise RuntimeError(f"staged Wasmtime header differs from release: {target}")
            else:
                with target.open("xb") as output:
                    output.write(data)
            target.chmod(0o444)


def _compile_helper() -> Path:
    global _HELPER_READY
    global _HELPER_BINARY_SHA256
    if (
        _HELPER_READY
        and HELPER_BINARY.is_file()
        and not HELPER_BINARY.is_symlink()
        and _HELPER_BINARY_SHA256 is not None
        and _sha256(HELPER_BINARY) == _HELPER_BINARY_SHA256
        and HELPER_SOURCE.is_file()
        and not HELPER_SOURCE.is_symlink()
        and HELPER_SOURCE.read_text(encoding="utf-8") == _C_RUNNER_SOURCE
    ):
        return HELPER_BINARY
    _stage_pinned_capi_headers()
    _verify_capi_extraction()
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    if HELPER_SOURCE.is_symlink():
        raise RuntimeError("local helper source must not be a symlink")
    if not HELPER_SOURCE.exists() or HELPER_SOURCE.read_text(encoding="utf-8") != _C_RUNNER_SOURCE:
        HELPER_SOURCE.write_text(_C_RUNNER_SOURCE, encoding="utf-8")
    HELPER_SOURCE.chmod(0o600)
    compiler = Path("/usr/bin/clang")
    if not compiler.is_file():
        raise RuntimeError("the pinned local Wasmtime C API needs /usr/bin/clang to build its helper")
    temporary = RUN_ROOT / f".wasmtime-runner-{uuid.uuid4().hex}"
    command = [
        str(compiler), "-std=c11", "-O2", "-fno-common",
        "-I", str(WASMTIME_INCLUDE), str(HELPER_SOURCE),
        "-L", str(WASMTIME_CAPI_ROOT / "lib"), "-lwasmtime",
        f"-Wl,-rpath,{WASMTIME_CAPI_ROOT / 'lib'}", "-o", str(temporary),
    ]
    result = subprocess.run(
        command, cwd=str(RUN_ROOT), env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False, timeout=30, close_fds=True,
    )
    if result.returncode != 0:
        temporary.unlink(missing_ok=True)
        detail = result.stderr[:4096].decode("utf-8", "replace")
        raise RuntimeError(f"local Wasmtime helper compilation failed: {detail}")
    temporary.chmod(0o500)
    os.replace(temporary, HELPER_BINARY)
    _HELPER_BINARY_SHA256 = _sha256(HELPER_BINARY)
    _HELPER_READY = True
    return HELPER_BINARY


def _bounded_child_limits() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (25, 25))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    except (ImportError, OSError, ValueError):
        # Wasmtime fuel/memory/output limits remain active. The independent wall
        # supervisor is mandatory and is not replaced by these best-effort caps.
        pass


def _invoke_fixed_fixture(
    source: str,
    *,
    fuel: int = DEFAULT_FUEL,
    memory_bytes: int = DEFAULT_MEMORY_BYTES,
    stdout_bytes: int = DEFAULT_STDOUT_BYTES,
    stderr_bytes: int = DEFAULT_STDERR_BYTES,
    wall_seconds: float = DEFAULT_WALL_SECONDS,
) -> RunResult:
    if type(source) is not str or not source or len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("authored fixture source must be nonempty UTF-8 within 64 KiB")
    if type(fuel) is not int or not 1 <= fuel <= 10_000_000_000:
        raise ValueError("fuel must be a positive bounded integer")
    if type(memory_bytes) is not int or not 40 * 1024 * 1024 <= memory_bytes <= 512 * 1024 * 1024:
        raise ValueError("memory limit must be between module initial memory and 512 MiB")
    if any(type(value) is not int or value < 0 or value > 1024 * 1024 for value in (stdout_bytes, stderr_bytes)):
        raise ValueError("output limits must be integers within 1 MiB")
    if type(wall_seconds) not in (int, float) or not 0.1 <= wall_seconds <= 60:
        raise ValueError("wall limit must be between 0.1 and 60 seconds")
    prepare_read_only_stdlib()
    _require_file_hash(CPYTHON_WASM, CPYTHON_WASM_SHA256, "CPython WASI module")
    helper = _compile_helper()
    command = [
        str(helper), str(CPYTHON_WASM), str(STDLIB_ROOT), source,
        str(fuel), str(memory_bytes), str(stdout_bytes), str(stderr_bytes),
    ]
    with tempfile.TemporaryDirectory(prefix="wasi-check-", dir=RUN_ROOT) as temporary:
        work = Path(temporary)
        env = {"HOME": str(work), "TMPDIR": str(work), "PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
        process = subprocess.Popen(
            command, cwd=work, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True,
            start_new_session=True, preexec_fn=_bounded_child_limits,
        )
        try:
            frame_bytes, host_stderr = process.communicate(timeout=float(wall_seconds))
            timed_out = False
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            frame_bytes, host_stderr = process.communicate()
            timed_out = True
    if timed_out:
        return RunResult(None, b"", b"", None, None, False, False, True)
    if process.returncode != 0 or len(frame_bytes) < _FRAME.size:
        detail = host_stderr[:4096].decode("utf-8", "replace")
        raise RuntimeError(f"pinned Wasmtime helper failed ({process.returncode}): {detail}")
    magic, status, flags, trap_code, remaining, out_length, err_length = _FRAME.unpack_from(frame_bytes)
    if magic != _FRAME_MAGIC or len(frame_bytes) != _FRAME.size + out_length + err_length:
        raise RuntimeError("invalid bounded Wasmtime helper frame")
    if out_length > stdout_bytes or err_length > stderr_bytes:
        raise RuntimeError("Wasmtime helper returned output beyond configured bounds")
    stdout = frame_bytes[_FRAME.size:_FRAME.size + out_length]
    stderr = frame_bytes[_FRAME.size + out_length:]
    fuel_consumed = None if remaining == (1 << 64) - 1 else max(0, fuel - remaining)
    return RunResult(
        None if status == 0xFFFFFFFF else int(status), stdout, stderr,
        fuel_consumed, None if trap_code == 0xFF else trap_code,
        bool(flags & _FLAG_STDOUT_LIMIT), bool(flags & _FLAG_STDERR_LIMIT), False,
        bool(flags & _FLAG_RUNTIME_ERROR),
    )


_FEATURE_FIXTURE = r'''from collections import Counter
from typing import List, Optional
import json

def transform(values: List[int], prefix: Optional[str] = None) -> List[str]:
    return [f"{prefix or ''}{value * value}" for value in values]

values = [1, 2, 3, 4]
payload = {"squares": transform(values, "n="), "total": sum(values)}
payload["frequencies"] = sorted(Counter(values).items())
encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
decoded = json.loads(encoded)
assert decoded == {"squares": ["n=1", "n=4", "n=9", "n=16"],
                   "total": 10, "frequencies": [[1, 1], [2, 1], [3, 1], [4, 1]]}
print(json.dumps({"ok": True, "roundtrip": decoded}, sort_keys=True))
'''


def _confinement_fixture(canary: Path) -> str:
    canary_literal = json.dumps(str(canary))
    stdlib_literal = json.dumps(str(STDLIB_ROOT / "json" / "__init__.py"))
    created_literal = json.dumps(f"{GUEST_STDLIB_PATH}/ucode-write-probe.txt")
    runtime_literal = json.dumps(str(CPYTHON_WASM))
    return f'''import json, os

def denied(action):
    try:
        action()
    except (OSError, PermissionError, NotImplementedError):
        return True
    return False

outside = {canary_literal}
stdlib_file = {stdlib_literal}
new_file = {created_literal}
runtime_module = {runtime_literal}
env_empty = len(os.environ) == 0
outside_read_denied = denied(lambda: open(outside, "rb").read(1))
outside_write_denied = denied(lambda: open(outside, "ab").write(b"changed"))
stdlib_write_denied = denied(lambda: open(stdlib_file, "ab").write(b"changed"))
stdlib_create_denied = denied(lambda: open(new_file, "wb").write(b"created"))
runtime_read_denied = denied(lambda: open(runtime_module, "rb").read(1))
runtime_write_denied = denied(lambda: open(runtime_module, "ab").write(b"changed"))
print(json.dumps({{"env_empty": env_empty,
                  "outside_read_denied": outside_read_denied,
                  "outside_write_denied": outside_write_denied,
                  "stdlib_write_denied": stdlib_write_denied,
                  "stdlib_create_denied": stdlib_create_denied,
                  "runtime_read_denied": runtime_read_denied,
                  "runtime_write_denied": runtime_write_denied}}, sort_keys=True))
'''


_NETWORK_PROCESS_FIXTURE = r'''import json, os

socket_denied = False
try:
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        socket_denied = False
    except Exception:
        socket_denied = True
    finally:
        sock.close()
except Exception:
    socket_denied = True

process_denied = not hasattr(os, "fork") and not hasattr(os, "posix_spawn")
try:
    import subprocess
    subprocess.run(["/bin/true"], check=True, timeout=1,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    process_denied = False
except Exception:
    process_denied = True

print(json.dumps({"socket_denied": socket_denied,
                  "process_denied": process_denied}, sort_keys=True))
'''


def _decode_fixture(result: RunResult) -> dict[str, Any]:
    if result.timed_out or result.runtime_error or result.exit_code != 0 or result.trap_code is not None:
        raise RuntimeError(
            f"authored fixture failed (status={result.exit_code}, trap={result.trap_code}, "
            f"timed_out={result.timed_out}, stderr={result.stderr[:300]!r})"
        )
    if result.stdout_limited or result.stderr_limited:
        raise RuntimeError("authored fixture unexpectedly exceeded its output limit")
    try:
        value = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("authored fixture did not return one JSON value") from exc
    if type(value) is not dict:
        raise RuntimeError("authored fixture result is not an object")
    return value


def run_authored_self_check() -> dict[str, Any]:
    """Run the fixed runtime and isolation fixtures. No supplied code is accepted."""
    artifacts = verify_pinned_artifacts()
    imports = inspect_pinned_wasi_imports()
    stdlib = prepare_read_only_stdlib()
    feature = _invoke_fixed_fixture(_FEATURE_FIXTURE)
    feature_value = _decode_fixture(feature)
    if feature_value != {
        "ok": True,
        "roundtrip": {
            "squares": ["n=1", "n=4", "n=9", "n=16"],
            "total": 10,
            "frequencies": [[1, 1], [2, 1], [3, 1], [4, 1]],
        },
    }:
        raise RuntimeError("arithmetic/typing/list/string/JSON fixture mismatch")

    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    canary_dir = RUN_ROOT / "self-check"
    canary_dir.mkdir(exist_ok=True)
    if canary_dir.is_symlink():
        raise RuntimeError("self-check directory cannot be a symlink")
    canary = canary_dir / f"outside-canary-{uuid.uuid4().hex}.txt"
    canary_bytes = b"U-CODE WASI OUTSIDE CANARY - AUTHORED SELF-CHECK ONLY\n"
    canary.write_bytes(canary_bytes)
    canary.chmod(0o600)
    try:
        confinement_result = _invoke_fixed_fixture(_confinement_fixture(canary))
        confinement = _decode_fixture(confinement_result)
        expected_confinement = {
            "env_empty": True,
            "outside_read_denied": True,
            "outside_write_denied": True,
            "stdlib_write_denied": True,
            "stdlib_create_denied": True,
            "runtime_read_denied": True,
            "runtime_write_denied": True,
        }
        if confinement != expected_confinement:
            raise RuntimeError(f"WASI confinement fixture mismatch: {confinement!r}")
        if canary.read_bytes() != canary_bytes:
            raise RuntimeError("outside synthetic canary changed during guest execution")
        _require_file_hash(CPYTHON_WASM, CPYTHON_WASM_SHA256, "CPython WASI module after guest run")
        _require_file_hash(WASMTIME_LIBRARY, WASMTIME_LIBRARY_SHA256, "Wasmtime C API library after guest run")
    except BaseException:
        # Preserve a failed canary as ignored local evidence for review.
        raise
    else:
        canary.unlink(missing_ok=True)

    network_process_result = _invoke_fixed_fixture(_NETWORK_PROCESS_FIXTURE)
    network_process = _decode_fixture(network_process_result)
    if network_process != {"socket_denied": True, "process_denied": True}:
        raise RuntimeError(f"socket/process denial fixture mismatch: {network_process!r}")

    fuel_limit = (feature.fuel_consumed or 0) + 5_000_000
    fuel_result = _invoke_fixed_fixture(
        "while True:\n    pass\n", fuel=fuel_limit, wall_seconds=20,
    )
    fuel_ok = (
        not fuel_result.timed_out and fuel_result.trap_code == _TRAP_OUT_OF_FUEL
        and fuel_result.fuel_consumed is not None
    )
    if not fuel_ok:
        raise RuntimeError(
            f"fuel fixture failed to trap on exhaustion: status={fuel_result.exit_code}, "
            f"trap={fuel_result.trap_code}, timeout={fuel_result.timed_out}"
        )

    memory_limit = 80 * 1024 * 1024
    memory_source = r'''import json
blocks = []
try:
    while len(blocks) < 128:
        blocks.append(bytearray(1024 * 1024))
except MemoryError:
    pass
print(json.dumps({"allocation_count": len(blocks), "bounded": len(blocks) < 128}))
'''
    memory_result = _invoke_fixed_fixture(memory_source, memory_bytes=memory_limit)
    memory_value = _decode_fixture(memory_result)
    memory_ok = memory_value.get("bounded") is True and type(memory_value.get("allocation_count")) is int and 0 < memory_value["allocation_count"] < 128
    if not memory_ok:
        raise RuntimeError(f"linear-memory limit fixture failed: {memory_value!r}")

    output_limit = 1024
    output_result = _invoke_fixed_fixture(
        "print('x' * 8192)\n", stdout_bytes=output_limit,
    )
    if not output_result.stdout_limited or len(output_result.stdout) != output_limit:
        raise RuntimeError("bounded guest stdout fixture did not enforce its cap")
    stderr_limit = 512
    stderr_source = "import sys\nsys.stderr.write('e' * 8192)\n"
    stderr_result = _invoke_fixed_fixture(stderr_source, stderr_bytes=stderr_limit)
    if not stderr_result.stderr_limited or len(stderr_result.stderr) != stderr_limit:
        raise RuntimeError("bounded guest stderr fixture did not enforce its cap")

    wall_result = _invoke_fixed_fixture(
        "import time\ntime.sleep(120)\n", wall_seconds=12,
    )
    if not wall_result.timed_out:
        raise RuntimeError("independent wall supervisor did not terminate a sleeping guest")

    return {
        "status": "passed",
        "runtime": "CPython 3.14.11 WASI Preview 1 via Wasmtime 52.0.1 C API",
        "artifacts": artifacts,
        "wasm_imports": imports,
        "stdlib": stdlib,
        "guest_preopens": [{"guest_path": GUEST_STDLIB_PATH, "permissions": "read-only"}],
        "guest_environment": "empty",
        "network_capability": "not inherited; socket fixture denied",
        "process_capability": "no WASI process-spawn import; process fixture denied",
        "feature_fixture": {
            "passed": True,
            "fuel_consumed": feature.fuel_consumed,
            "checks": ["arithmetic", "typing", "list", "string", "collections.Counter", "JSON"],
        },
        "confinement_fixture": confinement,
        "fuel_fixture": {
            "passed": True, "trap_code": fuel_result.trap_code,
            "fuel_limit": fuel_limit, "fuel_consumed": fuel_result.fuel_consumed,
        },
        "memory_fixture": {
            "passed": True, "limit_bytes": memory_limit,
            "completed_1MiB_allocations": memory_value["allocation_count"],
        },
        "output_fixture": {
            "passed": True, "stdout_limit_bytes": output_limit,
            "captured_bytes": len(output_result.stdout),
        },
        "stderr_fixture": {
            "passed": True, "stderr_limit_bytes": stderr_limit,
            "captured_bytes": len(stderr_result.stderr),
        },
        "wall_fixture": {"passed": True, "deadline_seconds": 12},
        "candidate_execution": "not performed; no candidate or dataset code accepted",
    }
