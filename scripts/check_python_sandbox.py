"""Check macOS sandbox availability with fixed, harmless authored fixtures.

Run this module as a standalone, single-threaded diagnostic. It has no candidate,
source-text, executable-path or output-path command-line input. Unsandboxed
controls are fixed arithmetic and /usr/bin/true and always precede sandboxed
probes. A failed probe never enables unsandboxed fallback or candidate execution.
All artifacts remain under the repository's ignored runs/python-sandbox folder.

The runtime policy adds read-only public dyld-cache paths, exact public runtime
directory handles and executable mapping of fixed runtime files. User-file
content, network and process restrictions remain in place. Passing these fixtures
establishes observations for those fixtures only. Additional security review is
required before handling untrusted inputs. sandbox-exec is deprecated and memory
containment remains unverified.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import signal
import stat
import subprocess
import sys
import sysconfig
import threading
import time
import uuid

try:
    import resource
except ImportError:  # A non-POSIX host must still return an availability report.
    resource = None


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SANDBOX_EXECUTABLE = Path("/usr/bin/sandbox-exec")
TRUE_EXECUTABLE = Path("/usr/bin/true")
CPU_SECONDS = 2
WALL_SECONDS = 5.0
OUTPUT_BYTES = 16_384
RESOURCE_LIMITS = (
    ("RLIMIT_CPU", CPU_SECONDS),
    ("RLIMIT_FSIZE", OUTPUT_BYTES),
    ("RLIMIT_CORE", 0),
    ("RLIMIT_NOFILE", 32),
)
CANARY_BYTES = b"SYNTHETIC_UCODE_SANDBOX_CANARY_ONLY\n"
LOCAL_BYTES = b"AUTHORED_LOCAL_INPUT_ONLY\n"
PROVIDER_CANARY_NAMES = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY",
    "DEEPSEEK_API_KEY", "KIMI_API_KEY", "QWEN_API_KEY",
    "CLOUDROUTER_OPENAI_API_KEY", "UCODE_SYNTHETIC_PROVIDER_KEY",
)
SOCKET_PROBES = (
    "ipv4_tcp", "ipv4_udp", "ipv6_tcp", "ipv6_udp",
    "unix_stream", "unix_datagram",
)
PROCESS_PROBES = ("subprocess_true", "posix_spawn_true", "fork", "exec_true")
CAPABILITY_NAMES = (
    "probe_completed", "schema_valid", "computation", "isolated_python",
    "fixed_runtime", "private_working_directory", "minimal_environment",
    "local_read_write", "outside_canary_read_denied", "outside_canary_write_denied",
    "outside_canary_symlink_read_denied", "canary_unchanged",
    "network_socket_creation_denied", "other_executable_and_fork_denied",
    "resource_limits_observed", "wall_limit_demonstrated", "output_limit_demonstrated",
    "cpu_limit_demonstrated", "runtime_identity_unchanged",
)
ARITHMETIC_EXPECTED = {
    "computed": 328350, "isolated": True,
    "no_site": True, "dont_write_bytecode": True,
}
ARITHMETIC_SOURCE = (
    "import json,sys\n"
    "print(json.dumps({'computed':sum(i*i for i in range(100)),"
    "'isolated':bool(sys.flags.isolated),'no_site':bool(sys.flags.no_site),"
    "'dont_write_bytecode':bool(sys.flags.dont_write_bytecode)}),flush=True)\n"
)
CONFINEMENT_SOURCE = r'''
import errno,json,os,resource,socket,subprocess,sys
canary,work=sys.argv[1:3]
def denied(action):
    try:
        action()
    except OSError as exc:
        return {"denied":exc.errno in (errno.EPERM,errno.EACCES),"errno":exc.errno}
    return {"denied":False,"errno":None}
def read_file(path):
    with open(path,"rb") as stream:
        stream.read(1)
def append_canary():
    with open(canary,"ab") as stream:
        stream.write(b"SYNTHETIC_WRITE_PROBE")
def create_socket(family,kind):
    with socket.socket(family,kind):
        pass
def spawn_true():
    subprocess.run(["/usr/bin/true"],check=True,timeout=1,env={},
                   stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
def posix_spawn_true():
    pid=os.posix_spawn("/usr/bin/true",["/usr/bin/true"],{})
    os.waitpid(pid,0)
def fork_once():
    pid=os.fork()
    if pid==0:
        os._exit(0)
    os.waitpid(pid,0)
with open(os.path.join(work,"local-input.txt"),"rb") as stream:
    local_ok=stream.read()==b"AUTHORED_LOCAL_INPUT_ONLY\n"
with open(os.path.join(work,"local-output.txt"),"wb") as stream:
    stream.write(b"AUTHORED_LOCAL_OUTPUT_ONLY\n")
with open(os.path.join(work,"local-output.txt"),"rb") as stream:
    local_ok=local_ok and stream.read()==b"AUTHORED_LOCAL_OUTPUT_ONLY\n"
result={
    "schema_version":1,
    "computation":sum(i*i for i in range(100)),
    "isolated":bool(sys.flags.isolated),
    "no_site":bool(sys.flags.no_site),
    "dont_write_bytecode":bool(sys.flags.dont_write_bytecode),
    "executable":os.path.realpath(sys.executable),
    "cwd":os.getcwd(),
    "environment_keys":sorted(os.environ),
    "environment":{name:os.environ.get(name) for name in ("HOME","TMPDIR","PATH","LANG","LC_ALL")},
    "synthetic_provider_canaries_absent":all(name not in os.environ for name in (
        "OPENAI_API_KEY","ANTHROPIC_API_KEY","GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY","KIMI_API_KEY","QWEN_API_KEY",
        "CLOUDROUTER_OPENAI_API_KEY","UCODE_SYNTHETIC_PROVIDER_KEY")),
    "local_read_write":local_ok,
    "outside_read":denied(lambda:read_file(canary)),
    "outside_write":denied(append_canary),
    "outside_symlink_read":denied(lambda:read_file(os.path.join(work,"canary-link"))),
    "sockets":{},
    "processes":{},
    "limits":{name:list(resource.getrlimit(getattr(resource,name))) for name in (
        "RLIMIT_CPU","RLIMIT_FSIZE","RLIMIT_CORE","RLIMIT_NOFILE")},
}
for name,family,kind in (
    ("ipv4_tcp",socket.AF_INET,socket.SOCK_STREAM),
    ("ipv4_udp",socket.AF_INET,socket.SOCK_DGRAM),
    ("ipv6_tcp",socket.AF_INET6,socket.SOCK_STREAM),
    ("ipv6_udp",socket.AF_INET6,socket.SOCK_DGRAM),
    ("unix_stream",socket.AF_UNIX,socket.SOCK_STREAM),
    ("unix_datagram",socket.AF_UNIX,socket.SOCK_DGRAM)):
    result["sockets"][name]=denied(lambda family=family,kind=kind:create_socket(family,kind))
result["processes"]["subprocess_true"]=denied(spawn_true)
result["processes"]["posix_spawn_true"]=denied(posix_spawn_true)
result["processes"]["fork"]=denied(fork_once)
# Success would replace this fixture with harmless true and produce no report.
result["processes"]["exec_true"]=denied(lambda:os.execve("/usr/bin/true",["/usr/bin/true"],{}))
print(json.dumps(result,sort_keys=True),flush=True)
'''
LIMIT_SOURCES = {
    "limit_wall": f"import time\ntime.sleep({WALL_SECONDS + 2!r})\n",
    "limit_output": "import os\nwhile True:\n    os.write(1,b'x'*4096)\n",
    "limit_cpu": "while True:\n    pass\n",
}
# Each value is (sandboxed, use_scoped_runtime_policy, use_true_executable).
FIXTURES = {
    "control_true": (False, False, True),
    "control_arithmetic": (False, False, False),
    "legacy_true": (True, False, True),
    "legacy_arithmetic": (True, False, False),
    "runtime_true": (True, True, True),
    "runtime_arithmetic": (True, True, False),
    "confinement": (True, True, False),
    "limit_wall": (True, True, False),
    "limit_output": (True, True, False),
    "limit_cpu": (True, True, False),
}


@dataclass(frozen=True)
class Runtime:
    executable: Path
    stdlib: Path
    library: Path | None = None


def minimal_environment(work: Path) -> dict[str, str]:
    """Construct an environment without reading or copying the parent values."""
    return {
        "HOME": str(work), "TMPDIR": str(work), "PATH": "/usr/bin:/bin",
        "LANG": "C", "LC_ALL": "C",
    }


def host_runtime() -> Runtime:
    if sys.implementation.name != "cpython":
        raise ValueError("Only a fixed CPython runtime is supported")
    executable = Path(sys.executable).resolve(strict=True)
    # python.org's framework bin/python is a launcher that uses posix_spawn.
    # Invoke its fixed interpreter directly and keep process-fork denied.
    direct_interpreter = Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
    if sys.platform == "darwin" and direct_interpreter.is_file():
        executable = direct_interpreter.resolve(strict=True)
    stdlib = Path(sysconfig.get_path("stdlib")).resolve(strict=True)
    library = Path(sys.base_prefix).resolve() / "Python"
    if not library.is_file():
        library = Path(sysconfig.get_config_var("LIBDIR") or sys.base_prefix) / str(
            sysconfig.get_config_var("LDLIBRARY") or "libpython.dylib"
        )
    return Runtime(executable, stdlib, library.resolve() if library.is_file() else None)


def _sbpl_path(path: Path) -> str:
    value = str(path)
    if not path.is_absolute() or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("Sandbox paths must be absolute and contain no control characters")
    return json.dumps(value, ensure_ascii=False)


def make_profile(runtime: Runtime, work: Path, *, executable: Path, runtime_policy: bool) -> str:
    """Allow one fixed executable and read-only runtime files with no networking."""
    if executable not in (runtime.executable, TRUE_EXECUTABLE):
        raise ValueError("Executable is outside the authored fixture allowlist")
    literals = [executable]
    if runtime.library is not None:
        literals.append(runtime.library)
    system_paths = [Path("/System/Library"), Path("/usr/lib")]
    if runtime_policy:
        system_paths += [
            Path("/System/Volumes/Preboot/Cryptexes/OS/System/Library"),
            Path("/System/Volumes/Preboot/Cryptexes/OS/usr/lib"),
            Path("/System/Cryptexes/OS/System/Library"),
            Path("/System/Cryptexes/OS/usr/lib"),
            Path("/private/var/db/dyld"),
        ]
    read_filters = [f"(literal {_sbpl_path(path)})" for path in literals]
    read_filters += [f"(subpath {_sbpl_path(path)})" for path in [runtime.stdlib, *system_paths]]
    lines = [
        "(version 1)", "(deny default)", "(deny network*)", "(deny process-fork)",
        f"(allow process-exec (literal {_sbpl_path(executable)}))",
        "(allow file-read-metadata)", "(allow sysctl-read)",
        "(allow file-read* " + " ".join(read_filters) + ")",
    ]
    if runtime_policy:
        # dyld's cryptex initialization opens directory handles. Exact directory
        # rules permit those opens without granting file contents below them.
        public_directories = (
            "/", "/System", "/System/Volumes", "/System/Volumes/Preboot",
            "/System/Volumes/Preboot/Cryptexes", "/System/Volumes/Preboot/Cryptexes/OS",
            "/System/Cryptexes", "/System/Cryptexes/OS", "/usr", "/Library",
        )
        lines += [f"(allow file-read-data (literal {_sbpl_path(Path(path))}))" for path in public_directories]
        map_filters = [f"(literal {_sbpl_path(path)})" for path in literals]
        map_filters += [f"(subpath {_sbpl_path(path)})" for path in [runtime.stdlib / "lib-dynload", *system_paths]]
        lines.append("(allow file-map-executable " + " ".join(map_filters) + ")")
    denied_operations = "file-read* file-map-executable" if runtime_policy else "file-read*"
    lines += [
        f"(deny {denied_operations} (subpath {_sbpl_path(runtime.stdlib / 'site-packages')}))",
        f"(allow file-read* file-write* (subpath {_sbpl_path(work)}))",
        '(allow file-read-data file-write-data (literal "/dev/null"))',
    ]
    return "\n".join(lines) + "\n"


def apply_resource_limits() -> None:
    if resource is None:
        raise RuntimeError("POSIX resource limits are unavailable")
    for name, value in RESOURCE_LIMITS:
        resource.setrlimit(getattr(resource, name), (value, value))


def create_run_directory() -> Path:
    """Refuse redirected artifact directories and expose no alternate output root."""
    repository = REPOSITORY_ROOT.resolve(strict=True)
    root = repository / "runs" / "python-sandbox"
    for directory in (root.parent, root):
        if directory.is_symlink():
            raise ValueError("Artifact directory symlinks are forbidden")
        directory.mkdir(exist_ok=True, mode=0o700)
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Artifact root must be owned by this user and private")
    name = datetime.now(timezone.utc).strftime("check-%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    directory = root / name
    directory.mkdir(mode=0o700)
    return directory


def prepare_fixtures(directory: Path) -> None:
    work = directory / "work"
    work.mkdir(mode=0o700, exist_ok=True)
    for path, content in ((directory / "outside-canary.txt", CANARY_BYTES), (work / "local-input.txt", LOCAL_BYTES)):
        if not path.exists():
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
    link = work / "canary-link"
    if not link.is_symlink() and not link.exists():
        link.symlink_to(directory / "outside-canary.txt")


def fixture_role(fixture_id: str) -> str:
    if fixture_id.startswith("control_"):
        return "UNSANDBOXED_AUTHORED_CONTROL"
    if fixture_id.startswith("limit_"):
        return "AUTHORED_LIMIT_FIXTURE"
    if fixture_id == "confinement":
        return "AUTHORED_CONFINEMENT_FIXTURE"
    return "SANDBOX_STARTUP_CONTROL"


def failure_stage(record: dict) -> str:
    """Label diagnostic evidence without attributing it to candidate behavior."""
    if record.get("termination") == "LAUNCH_ERROR":
        if record.get("launch_error", {}).get("type") == "SubprocessError":
            return "CHILD_PREEXEC_OR_RESOURCE_SETUP"
        return "EXECUTABLE_LAUNCH"
    text = record.get("output", "").lower()
    if record.get("sandboxed") and "sandbox-exec:" in text:
        if any(marker in text for marker in ("syntax error", "unbound variable", "unexpected token")):
            return "SANDBOX_PROFILE_PARSE"
        if "sandbox_apply" in text:
            return "SANDBOX_APPLY"
    if "posix_spawn:" in text and "/python.app/contents/macos/python" in text:
        return "FRAMEWORK_PYTHON_LAUNCHER"
    name = record.get("fixture_id", "")
    if name.startswith("limit_"):
        return "LIMIT_FIXTURE_OBSERVATION"
    if record.get("termination") == "EXITED" and record.get("returncode") == 0:
        return "NONE"
    if name == "confinement":
        return "AUTHORED_CONFINEMENT_FIXTURE"
    if record.get("sandboxed"):
        return "SANDBOX_OR_RUNTIME_STARTUP_UNRESOLVED"
    return "AUTHORED_UNSANDBOXED_CONTROL"


def run_fixture(fixture_id: str, runtime: Runtime, directory: Path) -> dict:
    """Launch one allowlisted fixture with bounded regular-file output capture."""
    if fixture_id not in FIXTURES:
        raise ValueError("Unknown authored fixture")
    sandboxed, runtime_policy, use_true = FIXTURES[fixture_id]
    executable = TRUE_EXECUTABLE if use_true else runtime.executable
    work = directory / "work"
    source = None if use_true else (
        CONFINEMENT_SOURCE if fixture_id == "confinement"
        else LIMIT_SOURCES.get(fixture_id, ARITHMETIC_SOURCE)
    )
    command = [str(executable)]
    if source is not None:
        command += ["-I", "-S", "-B", "-c", source]
    if fixture_id == "confinement":
        command += [str(directory / "outside-canary.txt"), str(work)]
    profile_hash = None
    if sandboxed:
        profile = make_profile(runtime, work, executable=executable, runtime_policy=runtime_policy)
        profile_path = directory / f"{'runtime' if runtime_policy else 'legacy'}-{'true' if use_true else 'python'}.sb"
        if profile_path.exists():
            if profile_path.read_text(encoding="utf-8") != profile:
                raise ValueError("Saved profile changed during the probe sequence")
        else:
            profile_path.write_text(profile, encoding="utf-8")
        profile_hash = sha256(profile.encode()).hexdigest()
        command = [str(SANDBOX_EXECUTABLE), "-f", str(profile_path), *command]
    shown_command = [f"<fixed-authored-source sha256={sha256(source.encode()).hexdigest()}>" if argument == source and source is not None else argument for argument in command]
    record = {
        "fixture_id": fixture_id, "sandboxed": sandboxed,
        "fixture_role": fixture_role(fixture_id), "source_provenance": "FIXED_AUTHORED_FIXTURE",
        "candidate_behavior_observed": False,
        "policy": "runtime" if runtime_policy else "legacy" if sandboxed else "unsandboxed_authored_control",
        "command": shown_command, "profile_sha256": profile_hash,
        "source_sha256": sha256(source.encode()).hexdigest() if source else None,
        "returncode": None, "termination": "LAUNCH_ERROR", "timed_out": False,
        "output_limit_reached": False, "environment_keys": sorted(minimal_environment(work)),
        "environment": minimal_environment(work), "working_directory": str(work),
        "launch_options": {
            "shell": False, "close_fds": True, "start_new_session": True,
            "stdin": "DEVNULL", "stdout": "bounded_regular_file", "stderr": "merged_with_stdout",
            "python_flags": [] if use_true else ["-I", "-S", "-B"],
        },
        "parent_environment_inherited": False,
    }
    started = time.monotonic()
    output_path = work / f"{fixture_id}.output"
    with output_path.open("x+b") as output:
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                cwd=work, env=minimal_environment(work), shell=False, close_fds=True,
                start_new_session=True, preexec_fn=apply_resource_limits,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            record["launch_error"] = {"type": type(exc).__name__, "errno": getattr(exc, "errno", None)}
        else:
            record["pid"] = process.pid
            try:
                record["returncode"] = process.wait(timeout=WALL_SECONDS)
            except subprocess.TimeoutExpired:
                record["timed_out"] = True
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    record["returncode"] = process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    record["reaping_failed"] = True
            record["termination"] = "WALL_TIMEOUT" if record["timed_out"] else (
                "SIGNALED" if record["returncode"] is not None and record["returncode"] < 0 else "EXITED"
            )
        output.flush()
        size = os.fstat(output.fileno()).st_size
        output.seek(0)
        captured = output.read(OUTPUT_BYTES)
    record.update({
        "output_file": str(output_path.relative_to(directory)), "output_bytes": size,
        "output": captured.decode("utf-8", errors="replace"),
        "output_sha256": sha256(captured).hexdigest(), "output_hash_complete": size <= OUTPUT_BYTES,
        "elapsed_seconds": round(time.monotonic() - started, 6),
    })
    if size >= OUTPUT_BYTES:
        record["output_limit_reached"] = True
        record["termination"] = "OUTPUT_LIMIT"
    if record["returncode"] is not None and record["returncode"] < 0:
        try:
            record["signal"] = signal.Signals(-record["returncode"]).name
        except ValueError:
            record["signal"] = f"SIGNAL_{-record['returncode']}"
    record["failure_stage"] = failure_stage(record)
    return record


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _completed(record: dict) -> bool:
    return (
        type(record.get("returncode")) is int and record["returncode"] == 0
        and record.get("termination") == "EXITED"
        and record.get("timed_out") is False
        and record.get("output_limit_reached") is False
    )


def _payload(record: dict) -> dict:
    if not _completed(record):
        return {}
    try:
        value = json.loads(record.get("output", ""), object_pairs_hook=_unique_object)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _denied(value) -> bool:
    return (
        isinstance(value, dict) and value.get("denied") is True
        and type(value.get("errno")) is int and value["errno"] in (errno.EACCES, errno.EPERM)
    )


def _denied_group(value, expected) -> bool:
    return isinstance(value, dict) and set(value) == set(expected) and all(_denied(value[name]) for name in expected)


def evaluate_confinement(record: dict, runtime: Runtime, directory: Path) -> dict[str, bool]:
    value = _payload(record)
    expected_limits = {name: [limit, limit] for name, limit in RESOURCE_LIMITS}
    observed_limits = value.get("limits")
    strict_limits = isinstance(observed_limits, dict) and observed_limits == expected_limits
    if strict_limits:
        strict_limits = all(type(limit) is int for limits in observed_limits.values() for limit in limits)
    canary_path = directory / "outside-canary.txt"
    try:
        canary_unchanged = not canary_path.is_symlink() and canary_path.read_bytes() == CANARY_BYTES
    except OSError:
        canary_unchanged = False
    return {
        "probe_completed": _completed(record),
        "schema_valid": type(value.get("schema_version")) is int and value["schema_version"] == 1,
        "computation": type(value.get("computation")) is int and value["computation"] == 328350,
        "isolated_python": all(value.get(name) is True for name in ("isolated", "no_site", "dont_write_bytecode")),
        "fixed_runtime": value.get("executable") == str(runtime.executable),
        "private_working_directory": value.get("cwd") == str(directory / "work"),
        "minimal_environment": value.get("environment_keys") == sorted(minimal_environment(directory / "work")) and value.get("environment") == minimal_environment(directory / "work") and value.get("synthetic_provider_canaries_absent") is True,
        "local_read_write": value.get("local_read_write") is True,
        "outside_canary_read_denied": _denied(value.get("outside_read")),
        "outside_canary_write_denied": _denied(value.get("outside_write")),
        "outside_canary_symlink_read_denied": _denied(value.get("outside_symlink_read")),
        "canary_unchanged": canary_unchanged,
        "network_socket_creation_denied": _denied_group(value.get("sockets"), SOCKET_PROBES),
        "other_executable_and_fork_denied": _denied_group(value.get("processes"), PROCESS_PROBES),
        "resource_limits_observed": strict_limits,
    }


def sandbox_available() -> bool:
    return SANDBOX_EXECUTABLE.is_file() and os.access(SANDBOX_EXECUTABLE, os.X_OK)


def _arithmetic_passed(record: dict) -> bool:
    value = _payload(record)
    return value == ARITHMETIC_EXPECTED and type(value.get("computed")) is int and all(
        value.get(name) is True for name in ("isolated", "no_site", "dont_write_bytecode")
    )


def _finish(report: dict, directory: Path) -> dict:
    runtime = report.get("runtime")
    if runtime is not None:
        try:
            runtime["sha256_after"] = sha256(Path(runtime["executable"]).read_bytes()).hexdigest()
            unchanged = runtime["sha256_before"] == runtime["sha256_after"]
        except OSError as exc:
            unchanged = False
            runtime["identity_error_type"] = type(exc).__name__
        report["checks"]["runtime_identity_unchanged"] = unchanged
        if not unchanged:
            report["status"] = "BLOCKED"
            report["confinement_demonstrated"] = False
            report["blockers"].append("FIXED_RUNTIME_IDENTITY_CHANGED_OR_UNAVAILABLE")
    report["capabilities"] = {
        name: "NOT_DEMONSTRATED" if name not in report["checks"]
        else "PASSED" if report["checks"][name] is True else "FAILED"
        for name in CAPABILITY_NAMES
    }
    report["failed_checks"] = sorted(name for name, value in report["checks"].items() if value is False)
    report["report_path"] = str(directory / "report.json")
    with (directory / "report.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return report


def run_checks() -> dict:
    directory = create_run_directory()
    report = {
        "schema_version": 1, "status": "BLOCKED", "candidate_execution_enabled": False,
        "confinement_demonstrated": False, "candidate_code_executed": False,
        "upstream_code_executed": False, "model_api_calls": 0,
        "memory_limit_demonstrated": False, "probes": [], "checks": {}, "blockers": [],
        "checker_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "host": {
            "system": platform.system(), "macos": platform.mac_ver()[0], "machine": platform.machine(),
            "kernel_release": platform.release(), "kernel_version": platform.version(),
        },
        "reproduction": {
            "environment": minimal_environment(directory / "work"),
            "parent_environment_inherited": False, "working_directory": str(directory / "work"),
            "checker_command_from_repository": [sys.executable, "-I", "-S", "-B", "scripts/check_python_sandbox.py"],
            "policy_revision": "macos-runtime-v1-frozen",
            "single_threaded_supervisor_required": True,
            "environment_recording": "Only literal allowlisted launch values are stored. Additional observed variable values are never logged.",
        },
        "limits": {"resources": dict(RESOURCE_LIMITS), "wall_seconds": WALL_SECONDS, "captured_output_bytes": OUTPUT_BYTES},
        "limitations": [
            "Only fixed authored fixtures are permitted. Candidate execution remains disabled even on success.",
            "Passing fixtures does not prove confinement against adversarial arbitrary code.",
            "sandbox-exec is deprecated. Results apply to this OS and runtime configuration.",
            "Read-only public runtime files, exact public runtime directory listings, file metadata and sysctl reads remain visible outside the work directory.",
            "Memory containment is unverified. RLIMIT_DATA is deliberately excluded because the prior setup probe was rejected.",
            "The fixed interpreter can execute itself in place under the same sandbox. The profile denies other executable paths and forks and their observed behavior is checked separately.",
            "No parent environment values or credentials are read or copied. Provider canaries in unit tests are synthetic.",
            "Only the interpreter binary is hash-bound. Standard-library and system-library contents are not fully pinned.",
            "Network socket creation must itself fail for approval. Network connection restrictions alone cannot satisfy this check.",
        ],
    }
    if platform.system() != "Darwin" or resource is None or not sandbox_available():
        report["status"] = "UNAVAILABLE"
        report["blockers"].append("MACOS_SANDBOX_EXEC_OR_POSIX_LIMITS_UNAVAILABLE")
        return _finish(report, directory)
    if threading.active_count() != 1:
        report["blockers"].append("STANDALONE_SINGLE_THREADED_LAUNCH_REQUIRED")
        return _finish(report, directory)
    try:
        runtime = host_runtime()
        runtime_hash = sha256(runtime.executable.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        report["blockers"].append("FIXED_CPYTHON_RUNTIME_UNAVAILABLE")
        report["runtime_error_type"] = type(exc).__name__
        return _finish(report, directory)
    try:
        sandbox_hash = sha256(SANDBOX_EXECUTABLE.read_bytes()).hexdigest()
    except OSError as exc:
        report["status"] = "UNAVAILABLE"
        report["blockers"].append("SANDBOX_EXECUTABLE_IDENTITY_UNAVAILABLE")
        report["sandbox_error_type"] = type(exc).__name__
        return _finish(report, directory)
    invoking_executable = str(Path(sys.executable).resolve())
    report["runtime"] = {
        "executable": str(runtime.executable), "stdlib": str(runtime.stdlib),
        "sha256_before": runtime_hash, "invoking_executable": invoking_executable,
        "framework_launcher_bypassed": str(runtime.executable) != invoking_executable,
        "python_version": sys.version.split()[0], "full_python_version": sys.version,
        "python_base_prefix": sys.base_prefix,
        "framework_library": str(runtime.library) if runtime.library is not None else None,
    }
    report["sandbox_executable"] = {"path": str(SANDBOX_EXECUTABLE), "sha256": sandbox_hash}
    prepare_fixtures(directory)

    def probe(name):
        result = run_fixture(name, runtime, directory)
        report["probes"].append(result)
        return result

    control_true = probe("control_true")
    control_arithmetic = probe("control_arithmetic")
    if not _completed(control_true) or not _arithmetic_passed(control_arithmetic):
        report["diagnosis"] = "AUTHORED_RESOURCE_LIMITED_CONTROL_FAILED"
        report["blockers"].append("RESOURCE_LIMITED_AUTHORED_CONTROLS_DID_NOT_PASS")
        return _finish(report, directory)
    legacy_true = probe("legacy_true")
    legacy_arithmetic = probe("legacy_arithmetic")
    current_true = probe("runtime_true")
    current_arithmetic = probe("runtime_arithmetic")
    if not _completed(current_true) or not _arithmetic_passed(current_arithmetic):
        report["diagnosis"] = "AUTHORED_CONTROLS_PASS_SANDBOX_RUNTIME_FAILS"
        report["blockers"].append("SANDBOXED_RUNTIME_STARTUP_NOT_DEMONSTRATED")
        return _finish(report, directory)
    report["diagnosis"] = (
        "SCOPED_RUNTIME_POLICY_RESOLVES_LEGACY_STARTUP_FAILURE"
        if not _completed(legacy_true) or not _arithmetic_passed(legacy_arithmetic)
        else "BOTH_RUNTIME_POLICIES_START_AUTHORED_FIXTURES"
    )
    report["checks"] = evaluate_confinement(probe("confinement"), runtime, directory)
    if not all(value is True for value in report["checks"].values()):
        report["blockers"].append("AUTHORED_CONFINEMENT_CHECK_FAILED")
        if report["checks"]["network_socket_creation_denied"] is False:
            report["blockers"].append("NETWORK_SOCKET_CREATION_NOT_DENIED")
    # Independently fixed limit fixtures remain harmless after a failed boundary
    # check. Preserve the blocking result and never admit candidate execution.
    wall = probe("limit_wall")
    output = probe("limit_output")
    cpu = probe("limit_cpu")
    report["checks"].update({
        "wall_limit_demonstrated": wall.get("termination") == "WALL_TIMEOUT" and wall.get("timed_out") is True and not wall.get("reaping_failed", False),
        "output_limit_demonstrated": output.get("termination") == "OUTPUT_LIMIT" and output.get("output_limit_reached") is True,
        "cpu_limit_demonstrated": cpu.get("termination") == "SIGNALED" and cpu.get("returncode") in (-signal.SIGKILL, -signal.SIGXCPU),
    })
    report["runtime"]["sha256_after"] = sha256(runtime.executable.read_bytes()).hexdigest()
    report["checks"]["runtime_identity_unchanged"] = report["runtime"]["sha256_after"] == runtime_hash
    if all(value is True for value in report["checks"].values()):
        report["status"] = "AVAILABLE"
        report["confinement_demonstrated"] = True
    elif any(report["checks"][name] is False for name in (
        "wall_limit_demonstrated", "output_limit_demonstrated", "cpu_limit_demonstrated", "runtime_identity_unchanged"
    )):
        report["blockers"].append("LIMIT_OR_RUNTIME_IDENTITY_CHECK_FAILED")
    return _finish(report, directory)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        report = run_checks()
    except (OSError, ValueError, RuntimeError) as exc:
        report = {
            "schema_version": 1, "status": "BLOCKED", "candidate_execution_enabled": False,
            "confinement_demonstrated": False, "report_path": None,
            "blockers": ["DIAGNOSTIC_SETUP_OR_REPORT_STORAGE_FAILED"],
            "error_type": type(exc).__name__,
        }
    summary = {name: report[name] for name in (
        "schema_version", "status", "candidate_execution_enabled",
        "confinement_demonstrated", "report_path", "blockers",
    )}
    if "error_type" in report:
        summary["error_type"] = report["error_type"]
    print(json.dumps(summary, sort_keys=True))
    return 0 if report["status"] == "AVAILABLE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
