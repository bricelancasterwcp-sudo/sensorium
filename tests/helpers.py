"""Test helpers: in-process recording against real sys.monitoring."""
import importlib.util
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from sensorium.record.tracer import FocusSpec, Tracer
from sensorium.store import db
from sensorium.store.reader import Trace
from sensorium.store.writer import TraceWriter


def load_module(path: Path):
    name = f"{path.stem}_{abs(hash(str(path))) % 10**6}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def record_inproc_full(tmp_path, source, focus=(), window=None, entry="main"):
    """Record `source` and return (Trace, exc | None, Tracer).

    The Tracer is handed back so tests can assert on recorder-internal state
    that survives the run (e.g. `tracer._tls.live` must be empty).
    """
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)   # tests pass tmp_path / "a"
    prog = tmp_path / "prog.py"
    prog.write_text(source)
    mod = load_module(prog)          # import BEFORE install: defs not traced
    writer = TraceWriter(tmp_path / "trace.db", batch=8)
    tracer = Tracer(writer, root=tmp_path, focus=FocusSpec(list(focus)),
                    window=window)
    err = None
    tracer.install()
    try:
        getattr(mod, entry)()
    except Exception as e:
        err = e
    finally:
        tracer.uninstall()
        writer.close()
    return Trace.open(tmp_path / "trace.db"), err, tracer


def record_inproc(tmp_path, source, focus=(), window=None, entry="main"):
    trace, err, _ = record_inproc_full(tmp_path, source, focus, window, entry)
    return trace, err


@contextmanager
def installed_tracer(tmp_path):
    """An installed Tracer with no recorded program.

    For asserting on recorder state that only exists *while* recording is
    live -- the retention table is cleared by `uninstall`, so a test that
    wants to see it must hold the tracer open itself. Exception bookkeeping
    runs for every exception in the process, traced or not, so the test can
    raise its own.
    """
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    writer = TraceWriter(tmp_path / "trace.db", batch=8)
    tracer = Tracer(writer, root=tmp_path, focus=FocusSpec([]))
    tracer.install()
    try:
        yield tracer
    finally:
        tracer.uninstall()
        writer.close()


def run_cli(args, cwd, sensorium_dir, stdin_text=None, env_extra=None):
    """Run the real CLI in a subprocess, against a disposable trace store.

    `env_extra` is for the variables a command READS rather than writes --
    the TypeScript driver's package location, a doctored PATH for its Node
    version check. It is applied last, so a test can override anything.
    """
    env = dict(os.environ, SENSORIUM_DIR=str(sensorium_dir),
               **(env_extra or {}))
    return subprocess.run(
        [sys.executable, "-m", "sensorium", *args],
        cwd=cwd, env=env, capture_output=True, text=True, input=stdin_text)


def record_script(tmp_path, source, extra=(), name="prog.py", argv=(),
                  stdin_text=None, env_extra=None):
    """Record `source` via `sensorium run`; returns (run_id, trace, result).

    `env_extra` reaches the recorded process's own environment (see
    `run_cli`), which is the only way to plant a variable the RECORDER
    reads: it runs in a subprocess, where this process's monkeypatches are
    not.
    """
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)   # tests pass tmp_path / "b"
    (tmp_path / name).write_text(source)
    sdir = tmp_path / "sdir"
    r = run_cli(["run", *extra, "--", name, *argv], cwd=tmp_path,
                sensorium_dir=sdir, stdin_text=stdin_text,
                env_extra=env_extra)
    m = re.search(r"^run: (\S+)$", r.stdout, re.M)
    run_id = m.group(1) if m else None
    trace = sdir / "traces" / f"{run_id}.db" if run_id else None
    return run_id, trace, r


# The newest format in which a trace may legitimately LACK a key format 4
# requires. A hand-built legacy shape -- no `cwd`, no `main_thread_ident`,
# no `fingerprint_basis` -- is not a format-4 trace, and a test must not
# make it claim to be one: format 4 refuses exactly that combination at
# open, and filling the key in would delete the very absence under test.
# Stamping the older format is how such a fixture says "this is what an
# older recorder left behind" without weakening the refusal.
LEGACY_FORMAT = 3

# Neutral values for every key a finalized format-4 trace must carry. A
# hand-built trace that sets `incomplete` False claims it finalized, and
# format 4 refuses that claim without these keys (db.REQUIRED_META).
FINAL_META = {
    "run_id": "synthetic", "argv": ["prog.py"], "cwd": "/tmp",
    "env_hash": "0" * 16, "start_ts": 0.0, "end_ts": 0.0, "exit_status": 0,
    "main_thread_ident": 1, "fingerprint_basis": "per-task",
    "truncated_count": 0, "source_hashes": {},
    "recorder": "sensorium (synthetic test trace)", "lang": "python",
    "capabilities": {"line": True, "locals": True, "return_value": True,
                     "tasks": True, "threads": True, "children": True,
                     "stdin": True, "output": True, "object_identity": True,
                     "refocus": True},
    "threads_started": 0, "live_threads": [], "children": [],
    "spawn_syscalls": 0, "audit_errors": 0, "stdin_consumed": False,
}


# Same map `db.missing_required` uses, so a hand-built trace that declares
# os_witness does not skip the keys a finalized trace has to carry.
_WITNESS = db.WITNESS_KEYS


def finalize_synthetic(w, **overrides) -> None:
    """Mark a hand-built trace finalized the way the recorder does: every
    required key present (existing values kept, `overrides` win), then
    `incomplete` False. Use in place of `w.set_meta("incomplete", False)`.

    Witness keys are written only for the capabilities the final dict
    declares TRUE -- a trace that declares `threads: false` must be able to
    have no `threads_started` at all, which is what the readers then print
    as a declaration. Pass a witness key explicitly to force it."""
    present = {k for (k,) in w._conn.execute("SELECT key FROM meta")}
    final = {**FINAL_META, **overrides}
    caps = final["capabilities"]
    skip = {k for cap, keys in _WITNESS.items() if not caps.get(cap)
            for k in keys if k not in overrides}
    for k, v in final.items():
        if k in skip:
            continue
        if k in overrides or k not in present:
            w.set_meta(k, v)
    w.set_meta("incomplete", False)


# -- Rust traces, hand-built ------------------------------------------------
# The rung-3 disposition rules are computed from facts a converter writes
# (`chain.terminal`, `exc.kind`, the `sites` marks), so their tests state a
# recording as data rather than compiling Rust: one §2a row per trace, built
# through the same `tests/vectors.py` builder the conformance suite uses so
# a test and a vector can never describe two different trace shapes.

# `refocus` reads TRUE by rule from `cargo-sensorium 0.5.0` on: the driver
# can be re-invoked, which is a fact about the recorder and not about one
# trace. Whether a PARTICULAR trace can be refocused -- one binary of
# several, a workspace since deleted -- is a refusal with a sentence, not a
# capability. A trace written by an EARLIER driver still declares False, and
# `tests/test_exceptions_rust_gate.py` and the `docs/trace-format/vectors`
# keep saying so on purpose.
RUST_CAPABILITIES = {
    "line": False, "locals": False, "return_value": True, "tasks": True,
    "threads": True, "children": False, "stdin": False, "output": False,
    "object_identity": False, "refocus": True, "err_flow": True,
}

RUST_META = {
    "trace_format": 4, "run_id": "$RUN",
    "argv": ["/w/target/debug/deps/demo-abc"], "cwd": "/w",
    "env_hash": "0" * 16, "start_ts": 0.0, "end_ts": 1.0, "exit_status": 0,
    "main_thread_ident": 1, "fingerprint_basis": "per-task",
    "truncated_count": 0, "source_hashes": {},
    "recorder": "sensorium-rt 0.4.0", "lang": "rust",
    "capabilities": RUST_CAPABILITIES,
    "threads_started": 0, "live_threads": [], "incomplete": False,
}


def rust_exc(type_, msg, serial, loc=None, kind="err", unread=None):
    """One `exc` object as a Rust recorder writes it (TRACE-FORMAT §5).

    `msg=None` OMITS the key, which is what a recorder does with a field it
    could not fill ("a payload key a recorder cannot fill is omitted, never
    filled with a zero or an empty string"); pair it with
    `unread=["type", "msg"]` for an unbound `Err(_) =>` arm.
    """
    exc = {"kind": kind, "type": type_, "serial": serial}
    if msg is not None:
        exc["msg"] = msg
    if loc is not None:
        exc["loc"] = loc
    if unread is not None:
        exc["unread"] = unread
    return exc


def err_flow(how, type_, msg, serial, hop=1, origin="workspace",
             translated=False, terminal=None, loc=None, unread=None):
    """A RAISE/HANDLED payload for an `Err` travelling: `exc` + `how` +
    `chain`. `terminal` is written ONLY where the caller passes one -- the
    converter omits the key on every event but the chain's last, and a
    reader that defaulted it would invent an ending."""
    chain = {"serial": serial, "hop": hop, "origin": origin,
             "translated": translated}
    if terminal is not None:
        chain["terminal"] = terminal
    return {"exc": rust_exc(type_, msg, serial, loc, unread=unread),
            "how": how, "chain": chain}


def fn_site(qualname, file="demo/src/lib.rs", line=1, test=False, main=False,
            unit="u0", site=0, kind="fn"):
    """One `meta.sites` row. `test`/`main` are the reason the table is in a
    trace at all: nothing else can say a chain went back to the harness."""
    return {"unit": unit, "site": site, "file": file, "qualname": qualname,
            "kind": kind, "line": line, "test": test, "main": main}


def rust_trace(tmp_path, monkeypatch, *, codes, events, frames=(), sites=(),
               run_id="20260101-000000-rust01", threads_with_rows=None,
               tasks=None, **meta):
    """Build a Rust-shaped trace from a vector body and point the CLI at it.

    `codes`/`frames`/`events` are the vector vocabulary (ids are 1-based
    positions; see docs/trace-format/VECTORS.md). Anything in `meta`
    overrides `RUST_META`, so a test can drop `err_flow`, mark the trace
    incomplete, or name a different recorder in one keyword.

    `threads_with_rows` names the threads that get a `fingerprints` row, for
    the one shape the default cannot express: the Rust converter writes ONE
    thread row -- the main thread's -- and puts every other thread's events
    in `task_fingerprints` (`convert/frames.rs`), so a multi-threaded Rust
    trace built with a row per thread is not the trace that recorder writes.

    `tasks` declares the `(id, name, thread_id)` rows the converter inserts
    per non-main thread. It is not optional decoration: `write_task_fingerprints`
    fills each row's name by `INSERT ... SELECT` from `tasks`, so a vector
    that names no task writes NO task fingerprints at all, silently
    (`store/writer.py` says so at length), and a trace meant to model this
    converter would carry none of the rows the converter's own output is
    mostly made of.
    """
    from tests.vectors import build
    body = {"id": "adhoc-rust", "codes": codes, "frames": list(frames),
            "events": events, "fingerprints": "compute",
            "meta": {**RUST_META, **meta}}
    if threads_with_rows is not None:
        body["threads_with_rows"] = list(threads_with_rows)
    if tasks is not None:
        body["tasks"] = [tuple(t) for t in tasks]
    if sites:
        body["meta"] = {**body["meta"], "sites": list(sites)}
    sdir = Path(tmp_path) / "sdir"
    build(body, sdir, [run_id])
    monkeypatch.setenv("SENSORIUM_DIR", str(sdir))
    return run_id
