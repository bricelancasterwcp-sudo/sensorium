"""GPU witness discovery, cache keys, and unavailable paths. No GPU required."""
import os
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from sensorium.gpu import pkg

ROOT = Path(__file__).resolve().parents[1]
STUB = Path(__file__).resolve().parent / "fixtures" / "cupti_stub"


def _fake_cuda(root: Path, *, kernel=11, memcpy=6, api=26) -> Path:
    include = root / "targets" / "x86_64-linux" / "include"
    lib = root / "targets" / "x86_64-linux" / "lib"
    include.mkdir(parents=True)
    lib.mkdir(parents=True)
    (include / "cupti.h").write_text(
        f"#define CUPTI_API_VERSION {api}\n"
        f"typedef struct CUpti_ActivityKernel{kernel}_st CUpti_ActivityKernel{kernel};\n"
        f"typedef struct CUpti_ActivityMemcpy{memcpy}_st CUpti_ActivityMemcpy{memcpy};\n"
        "typedef struct CUpti_ActivityMemset4_st CUpti_ActivityMemset4;\n"
    )
    (include / "cupti_version.h").write_text(
        f"#define CUPTI_API_VERSION {api}\n")
    (lib / "libcupti.so").write_bytes(b"fake")
    return root


def test_locate_finds_the_checkout_sources(monkeypatch):
    found = pkg.locate()
    assert (found / "gpu_witness" / "sensorium_gpu_witness.c").is_file()
    files = pkg.source_files()
    assert files["source"].name == "sensorium_gpu_witness.c"
    assert files["format"].is_file()
    assert files["makefile"].is_file()


def test_find_cuda_discovers_targets_x86_64_linux(tmp_path):
    root = _fake_cuda(tmp_path / "cuda-13.1")
    got = pkg.find_cuda([root])
    assert got.cupti_h.name == "cupti.h"
    assert got.libcupti.name == "libcupti.so"
    assert got.lib_dir == root / "targets" / "x86_64-linux" / "lib"
    assert got.kernel_layout == 11
    assert got.memcpy_layout == 6
    assert got.layout_id == 2
    assert got.cupti_api_version == 26


def test_find_cuda_prefers_newest_numbered_structs(tmp_path):
    root = _fake_cuda(tmp_path / "cuda", kernel=12, memcpy=7)
    got = pkg.find_cuda([root])
    assert got.kernel_layout == 12
    assert got.memcpy_layout == 7
    assert got.layout_id == 4


def test_find_cuda_missing_is_typed_unavailable(tmp_path):
    with pytest.raises(pkg.GpuWitnessUnavailable) as caught:
        pkg.find_cuda([tmp_path / "no-cuda"])
    assert caught.value.status == "unavailable"
    assert caught.value.reason == pkg.REASON_NO_CUPTI
    assert "CUPTI" in str(caught.value)


def test_missing_compiler_is_typed_unavailable(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(pkg, "_usable_compiler", lambda path: False)
    with pytest.raises(pkg.GpuWitnessUnavailable) as caught:
        pkg.find_compiler()
    assert caught.value.reason == pkg.REASON_NO_COMPILER
    assert caught.value.status == "unavailable"


def test_probe_reports_unavailable_when_cupti_is_absent(monkeypatch):
    def boom(roots=None):
        raise pkg.GpuWitnessUnavailable("CUPTI missing", reason=pkg.REASON_NO_CUPTI)

    monkeypatch.setattr(pkg, "find_cuda", boom)
    got = pkg.probe()
    assert got.ok is False
    assert got.status == "unavailable"
    assert got.reason == pkg.REASON_NO_CUPTI


def test_witness_library_raises_when_probe_fails(monkeypatch):
    monkeypatch.setattr(
        pkg, "probe",
        lambda: pkg.Probe(False, "unavailable", pkg.REASON_NO_CUPTI,
                          "CUPTI missing", None, None, None),
    )
    with pytest.raises(pkg.GpuWitnessUnavailable) as caught:
        pkg.witness_library()
    assert caught.value.reason == pkg.REASON_NO_CUPTI


def test_cache_key_changes_when_source_or_cupti_header_changes(tmp_path):
    src = tmp_path / "sensorium_gpu_witness.c"
    src.write_text("one\n")
    cuda_root = _fake_cuda(tmp_path / "cuda")
    cuda = pkg.find_cuda([cuda_root])
    compiler = pkg.find_compiler()
    first = pkg.cache_key(src, compiler, cuda)
    src.write_text("two\n")
    second = pkg.cache_key(src, compiler, cuda)
    assert first != second
    cuda.cupti_h.write_text(cuda.cupti_h.read_text() + "/* changed */\n")
    third = pkg.cache_key(src, compiler, cuda)
    assert second != third


def test_cache_dir_is_under_the_trace_root(tmp_path, monkeypatch):
    monkeypatch.setenv("SENSORIUM_DIR", str(tmp_path / "store"))
    cache = pkg.cache_dir()
    assert cache == tmp_path / "store" / "gpu-witness"
    assert cache.is_dir()
    assert stat.S_IMODE(cache.stat().st_mode) == 0o700


def test_injector_compiles_against_the_cupti_stub(tmp_path):
    """CI has no CUDA toolkit. The stub header is enough to type-check the C."""
    src = ROOT / "c" / "gpu_witness" / "sensorium_gpu_witness.c"
    stub_o = tmp_path / "cupti_stub.o"
    out = tmp_path / "libsensorium_gpu_witness.so"
    subprocess.run(
        ["gcc", "-fPIC", "-O2", "-Wall", "-Wextra", "-I", str(STUB),
         "-c", str(STUB / "cupti_stub.c"), "-o", str(stub_o)],
        check=True, capture_output=True, text=True,
    )
    proc = subprocess.run(
        ["gcc", "-shared", "-fPIC", "-O2", "-Wall", "-Wextra",
         "-DSENSORIUM_LAYOUT_ID=2", "-DSENSORIUM_KERNEL_LAYOUT=11",
         "-DSENSORIUM_MEMCPY_LAYOUT=6",
         "-I", str(STUB), str(src), str(stub_o),
         "-o", str(out), "-ldl", "-lpthread"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert out.is_file()
    # InitializeInjection must be exported for CUDA_INJECTION64_PATH.
    nm = subprocess.run(["nm", "-D", str(out)], capture_output=True, text=True)
    assert nm.returncode == 0, nm.stderr
    assert "InitializeInjection" in nm.stdout


def test_real_cupti_build_skips_without_a_toolkit():
    try:
        pkg.find_cuda()
    except pkg.GpuWitnessUnavailable as e:
        pytest.skip(f"no CUPTI on this machine: {e}")
    lib = pkg.witness_library()
    assert lib.is_file()
    assert lib.name == "libsensorium_gpu_witness.so"


def test_wheel_ships_gpu_witness_sources(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    py = os.environ.get("PYTHON", "python3")
    subprocess.run(
        [py, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(dist), str(ROOT)],
        check=True, capture_output=True, text=True,
    )
    wheel = next(dist.glob("sensorium_trace-*.whl"))
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
    assert "sensorium/_gpu/gpu_witness/sensorium_gpu_witness.c" in names
    assert "sensorium/_gpu/gpu_witness/FORMAT.md" in names
    assert "sensorium/_gpu/gpu_witness/Makefile" in names
    assert "sensorium/gpu/pkg.py" in names
    assert "sensorium/gpu/format.py" in names
