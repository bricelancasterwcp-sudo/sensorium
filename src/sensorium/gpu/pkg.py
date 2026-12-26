"""Where the GPU witness sources live, and the injection library a run needs.

`locate` finds ``c/gpu_witness/sensorium_gpu_witness.c``. `find_cuda`
walks the CUDA install paths for ``cupti.h`` and ``libcupti.so``.
`witness_library` compiles the injector once against the installed
header, with an rpath to the CUPTI library directory so
``LD_LIBRARY_PATH`` is not required at runtime. The ``.so`` is cached
under ``<trace root>/gpu-witness/``, keyed by source hash and
compiler/CUPTI metadata.

Missing CUDA, CUPTI, or a C compiler is a typed unavailable result, never
a silent skip.
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from sensorium import paths

_SOURCE_REL = Path("gpu_witness") / "sensorium_gpu_witness.c"
_FORMAT_REL = Path("gpu_witness") / "FORMAT.md"
_MAKEFILE_REL = Path("gpu_witness") / "Makefile"
_LIB_NAME = "libsensorium_gpu_witness.so"

STATUS_UNAVAILABLE = "unavailable"
STATUS_BLOCKED = "blocked"

REASON_NOT_LINUX = "not_linux_x86_64"
REASON_NO_CUPTI = "no_cupti"
REASON_NO_COMPILER = "no_compiler"
REASON_NO_SOURCE = "no_source"
REASON_COMPILE_FAILED = "compile_failed"


class GpuWitnessError(Exception):
    """The GPU witness cannot be built or loaded. ``status`` is the trace status."""

    def __init__(self, message: str, *, status: str, reason: str):
        super().__init__(message)
        self.status = status
        self.reason = reason


class GpuWitnessUnavailable(GpuWitnessError):
    """CUPTI, a compiler, or the sources are missing. Status ``unavailable``."""

    def __init__(self, message: str, *, reason: str):
        super().__init__(message, status=STATUS_UNAVAILABLE, reason=reason)


class GpuWitnessBlocked(GpuWitnessError):
    """The injector could not be built. Status ``blocked``."""

    def __init__(self, message: str, *, reason: str = REASON_COMPILE_FAILED):
        super().__init__(message, status=STATUS_BLOCKED, reason=reason)


@dataclass(frozen=True)
class CudaInstall:
    root: Path
    cupti_h: Path
    libcupti: Path
    include_dirs: tuple[Path, ...]
    lib_dir: Path
    cupti_api_version: int | None
    kernel_layout: int
    memcpy_layout: int
    memset_layout: int
    sync_layout: int
    layout_id: int


@dataclass(frozen=True)
class Probe:
    """What this machine can do. ``ok`` is true only when a library can be built."""
    ok: bool
    status: str | None
    reason: str | None
    detail: str | None
    source: Path | None
    cuda: CudaInstall | None
    compiler: str | None


def locate() -> Path:
    """Directory that contains ``gpu_witness/sensorium_gpu_witness.c``.

    Walks up from this file looking for ``c/gpu_witness/``, then checks
    the wheel location ``sensorium/_gpu``.
    """
    looked: list[str] = []
    here = Path(__file__).resolve().parent
    for directory in (here, *here.parents):
        candidate = directory / "c" / _SOURCE_REL
        looked.append(str(candidate))
        if candidate.is_file():
            return candidate.parent.parent
    wheel = _wheel_source()
    if wheel is not None:
        looked.append(str(wheel))
        if wheel.is_file():
            return wheel.parent.parent
    raise GpuWitnessUnavailable(
        "cannot find the GPU witness source gpu_witness/sensorium_gpu_witness.c. "
        "Looked for: " + "; ".join(looked),
        reason=REASON_NO_SOURCE,
    )


def _wheel_source() -> Path | None:
    try:
        import sensorium
    except ImportError:
        return None
    origin = getattr(sensorium, "__file__", None)
    if not origin:
        return None
    return Path(origin).resolve().parent / "_gpu" / _SOURCE_REL


def source_files() -> dict[str, Path]:
    root = locate()
    return {
        "source": root / _SOURCE_REL,
        "format": root / _FORMAT_REL,
        "makefile": root / _MAKEFILE_REL,
    }


def linux_x86_64() -> bool:
    machine = platform.machine().lower()
    return platform.system() == "Linux" and machine in ("x86_64", "amd64")


def find_compiler() -> str:
    """A C compiler that is not this project's ``sensorium-cc`` shim."""
    skipped = set()
    root = os.environ.get("SENSORIUM_C_ROOT")
    if root:
        skipped.add(os.path.abspath(os.path.join(root, "bin")))
    for name in ("gcc", "cc", "clang"):
        found = _which_compiler(name, skipped)
        if found:
            return found
    for fallback in ("/usr/bin/gcc", "/usr/bin/cc", "/usr/bin/clang"):
        if _usable_compiler(fallback):
            return fallback
    raise GpuWitnessUnavailable(
        "no C compiler (gcc, cc, or clang) was found; the GPU witness "
        "injector cannot be built",
        reason=REASON_NO_COMPILER,
    )


def _which_compiler(name: str, skipped: set[str]) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            directory = os.curdir
        if os.path.abspath(directory) in skipped:
            continue
        candidate = os.path.join(directory, name)
        if _usable_compiler(candidate):
            return os.path.abspath(candidate)
    return None


def _usable_compiler(path: str) -> bool:
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        return False
    return not _looks_like_wrapper(path)


def _looks_like_wrapper(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(400)
    except OSError:
        return False
    return b"sensorium.c.cc" in head or b"sensorium-cc" in head


def cuda_search_roots() -> list[Path]:
    """CUDA install roots, newest ``/usr/local/cuda-*`` first."""
    roots: list[Path] = []
    seen: set[str] = set()

    def add(path: Path | None) -> None:
        if path is None:
            return
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            resolved = path
        key = str(resolved)
        if key in seen:
            return
        seen.add(key)
        roots.append(resolved)

    for env_name in ("CUDA_HOME", "CUDA_PATH"):
        value = os.environ.get(env_name)
        if value:
            add(Path(value))
    nvcc = shutil.which("nvcc")
    if nvcc:
        add(Path(nvcc).resolve().parent.parent)
    add(Path("/usr/local/cuda"))
    local = Path("/usr/local")
    if local.is_dir():
        versioned = sorted(local.glob("cuda-*"), reverse=True)
        for path in versioned:
            add(path)
    return roots


def find_cuda(roots: list[Path] | None = None) -> CudaInstall:
    """Locate ``cupti.h`` and ``libcupti.so``. Raises unavailable when missing."""
    looked: list[str] = []
    for root in (roots if roots is not None else cuda_search_roots()):
        found = _cuda_at(root, looked)
        if found is not None:
            return found
    raise GpuWitnessUnavailable(
        "CUPTI headers or libcupti.so were not found. Looked for: "
        + ("; ".join(looked) if looked else "no CUDA install roots"),
        reason=REASON_NO_CUPTI,
    )


def _cuda_at(root: Path, looked: list[str]) -> CudaInstall | None:
    include_candidates = [
        root / "include",
        root / "targets" / "x86_64-linux" / "include",
        root / "extras" / "CUPTI" / "include",
    ]
    lib_candidates = [
        root / "lib64",
        root / "lib",
        root / "targets" / "x86_64-linux" / "lib",
        root / "extras" / "CUPTI" / "lib64",
        root / "lib" / "x86_64-linux-gnu",
    ]
    cupti_h = None
    include_dirs: list[Path] = []
    for directory in include_candidates:
        header = directory / "cupti.h"
        looked.append(str(header))
        if header.is_file() and cupti_h is None:
            cupti_h = header
        if directory.is_dir():
            include_dirs.append(directory)
    libcupti = None
    lib_dir = None
    for directory in lib_candidates:
        looked.append(str(directory / "libcupti.so"))
        match = _libcupti_in(directory)
        if match is not None:
            libcupti = match
            lib_dir = directory
            break
    if cupti_h is None or libcupti is None or lib_dir is None:
        return None
    layouts = _layouts_from_header(cupti_h)
    return CudaInstall(
        root=root, cupti_h=cupti_h, libcupti=libcupti,
        include_dirs=tuple(include_dirs), lib_dir=lib_dir,
        cupti_api_version=_cupti_api_version(cupti_h, include_dirs),
        **layouts,
    )


def _libcupti_in(directory: Path) -> Path | None:
    if not directory.is_dir():
        return None
    direct = directory / "libcupti.so"
    if direct.is_file() or direct.is_symlink():
        return direct
    matches = sorted(directory.glob("libcupti.so.*"))
    return matches[-1] if matches else None


_KERNEL_RE = re.compile(r"CUpti_ActivityKernel(\d+)")
_MEMCPY_RE = re.compile(r"CUpti_ActivityMemcpy(\d+)")
_MEMSET_RE = re.compile(r"CUpti_ActivityMemset(\d+)")
_SYNC_RE = re.compile(r"CUpti_ActivitySynchronization(\d+)")
_API_VER_RE = re.compile(r"#\s*define\s+CUPTI_API_VERSION\s+(\d+)")


def _max_version(pattern: re.Pattern, text: str) -> int:
    found = [int(n) for n in pattern.findall(text)]
    return max(found) if found else 0


def _layouts_from_header(cupti_h: Path) -> dict:
    texts = [cupti_h.read_text(errors="replace")]
    activity = cupti_h.parent / "cupti_activity.h"
    if activity.is_file():
        texts.append(activity.read_text(errors="replace"))
    text = "\n".join(texts)
    kernel = _max_version(_KERNEL_RE, text)
    memcpy = _max_version(_MEMCPY_RE, text)
    memset = _max_version(_MEMSET_RE, text)
    sync = _max_version(_SYNC_RE, text)
    if kernel >= 12 and memcpy >= 6:
        layout_id = 4
    elif memcpy >= 7:
        layout_id = 3
    elif kernel >= 11 and memcpy >= 6:
        layout_id = 2
    else:
        layout_id = 1
    return {
        "kernel_layout": kernel,
        "memcpy_layout": memcpy,
        "memset_layout": memset,
        "sync_layout": sync,
        "layout_id": layout_id,
    }


def _cupti_api_version(cupti_h: Path, include_dirs: list[Path]) -> int | None:
    candidates = [cupti_h, cupti_h.parent / "cupti_version.h"]
    for directory in include_dirs:
        candidates.append(directory / "cupti_version.h")
        candidates.append(directory / "cupti.h")
    seen: set[Path] = set()
    for path in candidates:
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        match = _API_VER_RE.search(path.read_text(errors="replace"))
        if match:
            return int(match.group(1))
    return None


def probe() -> Probe:
    """Discover sources, CUDA/CUPTI, and a compiler without compiling."""
    source = None
    try:
        source = locate() / _SOURCE_REL
    except GpuWitnessUnavailable as e:
        return Probe(False, e.status, e.reason, str(e), None, None, None)
    if not linux_x86_64():
        detail = ("GPU witness is Linux x86-64 only. The run was recorded "
                  "without GPU events. Nothing was witnessed, and this is "
                  "not zero kernels.")
        return Probe(False, STATUS_UNAVAILABLE, REASON_NOT_LINUX, detail,
                     source, None, None)
    cuda = None
    compiler = None
    try:
        cuda = find_cuda()
    except GpuWitnessUnavailable as e:
        return Probe(False, e.status, e.reason, str(e), source, None, None)
    try:
        compiler = find_compiler()
    except GpuWitnessUnavailable as e:
        return Probe(False, e.status, e.reason, str(e), source, cuda, None)
    return Probe(True, None, None, None, source, cuda, compiler)


def cache_dir() -> Path:
    """``<trace root>/gpu-witness``, created 0700 one level at a time."""
    root = paths.trace_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = root / "gpu-witness"
    cache.mkdir(exist_ok=True, mode=0o700)
    return cache


def cache_key(source: Path, compiler: str, cuda: CudaInstall) -> str:
    """Hash of source bytes plus compiler and CUPTI metadata."""
    h = hashlib.sha256()
    h.update(source.read_bytes())
    h.update(b"\0")
    h.update(compiler.encode())
    h.update(b"\0")
    h.update(_compiler_id(compiler).encode())
    h.update(b"\0")
    h.update(str(cuda.cupti_h).encode())
    h.update(b"\0")
    h.update(cuda.cupti_h.read_bytes())
    h.update(b"\0")
    h.update(str(cuda.libcupti).encode())
    h.update(b"\0")
    h.update(str(cuda.layout_id).encode())
    h.update(b"\0")
    h.update(str(cuda.kernel_layout).encode())
    h.update(b"\0")
    h.update(str(cuda.memcpy_layout).encode())
    return h.hexdigest()


def _compiler_id(compiler: str) -> str:
    try:
        proc = subprocess.run(
            [compiler, "--version"], capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    line = (proc.stdout or proc.stderr or "").splitlines()
    return line[0] if line else "unknown"


def witness_library() -> Path:
    """Compiled injection library, building it when the cache key misses."""
    info = probe()
    if not info.ok:
        raise GpuWitnessUnavailable(
            info.detail or "GPU witness is unavailable",
            reason=info.reason or REASON_NO_CUPTI,
        )
    assert info.source is not None and info.cuda is not None
    assert info.compiler is not None
    key = cache_key(info.source, info.compiler, info.cuda)
    dest_dir = cache_dir() / key
    dest = dest_dir / _LIB_NAME
    if dest.is_file():
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _compile(info.source, dest, info.compiler, info.cuda)
    return dest


def _compile(src: Path, dest: Path, compiler: str, cuda: CudaInstall) -> None:
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    cmd = [
        compiler, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra",
        f"-DSENSORIUM_LAYOUT_ID={cuda.layout_id}",
        f"-DSENSORIUM_KERNEL_LAYOUT={cuda.kernel_layout}",
        f"-DSENSORIUM_MEMCPY_LAYOUT={cuda.memcpy_layout}",
        f"-DSENSORIUM_MEMSET_LAYOUT={cuda.memset_layout}",
        f"-DSENSORIUM_SYNC_LAYOUT={cuda.sync_layout}",
    ]
    for directory in cuda.include_dirs:
        cmd.extend(["-I", str(directory)])
    cmd.extend([
        str(src),
        "-o", str(tmp),
        f"-L{cuda.lib_dir}",
        "-lcupti", "-ldl", "-lpthread",
        f"-Wl,-rpath,{cuda.lib_dir}",
    ])
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise GpuWitnessBlocked(
            f"cannot run {compiler} to compile {src}: {e.strerror}") from e
    if completed.returncode != 0:
        tmp.unlink(missing_ok=True)
        detail = (completed.stderr or completed.stdout or "").strip()
        raise GpuWitnessBlocked(
            f"{compiler} failed to compile {src} (exit {completed.returncode})"
            + (f": {detail}" if detail else ""))
    try:
        os.replace(tmp, dest)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
