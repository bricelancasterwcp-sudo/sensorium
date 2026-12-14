"""Resolve and execute a target program in-process under recording.

The target runs inside this interpreter, not a child: that is what makes its
frames visible to sys.monitoring at all. Everything here therefore has to put
the interpreter back the way it found it -- streams, argv, sys.path, the
monitoring tool id, the audit hook -- because `refocus` re-runs a program a
second time in the same process and must not inherit the first run's state.

Two orderings matter and are deliberate:

* The target is resolved *before* monitoring is installed, so import
  machinery, entry-point loading and runpy's own setup never land in the
  trace.
* The tracer is uninstalled *before* the writer closes, and every write goes
  through `_LateWriteGuard` so a callback a thread was already inside cannot
  write into a closed database.

A run that cannot record is a failed run: if monitoring will not install, or
the target cannot be resolved, nothing reports success. `incomplete` is
written true up front and cleared only after a clean finish, so a trace that
died mid-run says so.
"""
import hashlib
import importlib.metadata
import json
import os
import runpy
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from sensorium import paths, redact
from sensorium import redact_values as rv
from sensorium.record import capture
# The stream interception, split out at this file's 800-line ceiling.
# Re-exported so `boot._Tee` and `boot._StdinProxy` keep resolving:
# these are one recorder's internals across two files, not separate
# modules with surfaces of their own.
from sensorium.record.boot_io import _StdinProxy, _Tee  # noqa: F401
from sensorium.record.children import (arm_children, children_enabled,
                                       disarm_children, merge_children)
from sensorium.record.thread_starts import (arm_thread_starts,
                                            finish_thread_starts)
from sensorium.record.tracer import FocusSpec, Tracer
from sensorium.store.writer import TraceWriter


class TargetError(Exception):
    pass


# What this recorder produces, declared into every trace (spec §5.2). Every
# query command reads the declaration of the trace it was given; a
# recorder that cannot produce something says so here, and the command
# refuses instead of rendering an empty result as a finding.
CAPABILITIES = {"line": True, "locals": True, "return_value": True,
                "tasks": True, "threads": True, "children": True,
                "stdin": True, "output": True, "object_identity": True,
                "refocus": True}


def _recorder_id() -> str:
    try:
        return f"sensorium {importlib.metadata.version('sensorium-trace')}"
    except importlib.metadata.PackageNotFoundError:
        return "sensorium (uninstalled source tree)"


# -- target resolution -----------------------------------------------------
def resolve_target(argv: list[str]):
    """Return a zero-argument callable that runs `argv`, or raise TargetError.

    Called before monitoring is installed, so nothing it imports is traced.
    """
    if not argv:
        raise TargetError("no target command given")
    cmd = argv[0]
    if cmd == "-m":
        return _module_target(argv)
    if cmd.endswith(".py"):
        return _script_target(argv)
    return _console_script_target(argv)


def _module_target(argv: list[str]):
    if len(argv) < 2:
        raise TargetError("-m requires a module name")
    mod, rest = argv[1], argv[2:]

    def run_module():
        sys.path.insert(0, os.getcwd())      # what `python -m` puts first
        sys.argv = [mod, *rest]
        runpy.run_module(mod, run_name="__main__", alter_sys=True)
    return run_module


def _script_target(argv: list[str]):
    p = Path(argv[0]).resolve()
    if not p.exists():
        raise TargetError(f"cannot resolve target: no such file: {argv[0]}")

    def run_file():
        sys.path.insert(0, str(p.parent))    # what `python script.py` does
        sys.argv = [str(p), *argv[1:]]
        runpy.run_path(str(p), run_name="__main__")
    return run_file


def _console_script_target(argv: list[str]):
    cmd = argv[0]
    for ep in importlib.metadata.entry_points(group="console_scripts",
                                              name=cmd):
        fn = ep.load()

        def run_script():
            sys.argv = list(argv)
            # Exactly what pip's generated wrapper does: `sys.exit(main())`.
            # A console script's `main` usually RETURNS its status (assay,
            # pytest's own wrapper, every `return 2` refusal) rather than
            # raising SystemExit; dropping that return recorded exit 0 for
            # a program that exited 2, and `runs`/`info`/refocus's "ended
            # differently" check all read the recorded status. None -> 0,
            # an int -> that int, anything else -> CPython's own exit-1
            # answer, all via `_exit_status_of`.
            raise SystemExit(fn())
        return run_script
    raise TargetError(
        f"cannot resolve target {cmd!r}: not a .py file, -m module, "
        "or installed console script")


# -- writes from threads that outlive the target ---------------------------
class _LateWriteGuard:
    """Serialise every trace write against close.

    Uninstalling the tracer stops new callbacks, but a thread already inside
    one runs to completion and writes afterwards -- a daemon thread parked in
    a captured value's `__repr__` when the target's main function returns is
    the reachable case. Sealing under the same lock that guards each
    delegated write makes such a write either land before the close or be
    dropped and counted; it can never reach a closed sqlite connection.
    (Measured: with the writer's default batching a late write is merely
    buffered and lost, but any flush it triggers raises
    `sqlite3.ProgrammingError` from inside the monitoring callback and kills
    that thread.)

    Dropping is the only available answer -- the database has to close, and
    the thread may run forever -- so nothing is dropped quietly: `seal()`
    stops accepting writes while the connection is still open, which is what
    lets the drop count reach `late_writes` in the run metadata, and
    `run_target` reports both that count and the threads still alive.
    """

    def __init__(self, writer: TraceWriter) -> None:
        self._w = writer
        self._lock = threading.Lock()
        self._sealed = False
        self._closed = False
        self.late_writes = 0

    @property
    def last_event_id(self) -> int:
        return self._w.last_event_id

    @property
    def bytes_estimate(self) -> int:
        return self._w.bytes_estimate

    def _call(self, name, *args, **kwargs):
        with self._lock:
            if self._sealed:
                self.late_writes += 1
                return 0
            return getattr(self._w, name)(*args, **kwargs)

    def intern_code(self, *a, **k):
        return self._call("intern_code", *a, **k)

    def add_event(self, *a, **k):
        return self._call("add_event", *a, **k)

    def open_frame(self, *a, **k):
        return self._call("open_frame", *a, **k)

    def close_frame(self, *a, **k):
        return self._call("close_frame", *a, **k)

    def add_task(self, *a, **k):
        return self._call("add_task", *a, **k)

    def add_output(self, *a, **k):
        return self._call("add_output", *a, **k)

    def set_meta(self, *a, **k):
        return self._call("set_meta", *a, **k)

    def write_fingerprint(self, *a, **k):
        return self._call("write_fingerprint", *a, **k)

    def write_task_fingerprint(self, *a, **k):
        return self._call("write_task_fingerprint", *a, **k)

    def write_task_fingerprints(self, *a, **k):
        return self._call("write_task_fingerprints", *a, **k)

    def seal(self) -> None:
        """Stop accepting writes; the connection stays open to finalize."""
        with self._lock:
            self._sealed = True

    def set_meta_final(self, key, value) -> None:
        """Write metadata after the seal: the finalizer is not a late write."""
        with self._lock:
            if not self._closed:
                self._w.set_meta(key, value)

    def interned_files(self) -> list[str]:
        """Deliberately not routed through `_call`: this is a read, and a
        sealed writer must still be able to answer it for the finalizer."""
        return self._w.interned_files()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._sealed = self._closed = True
            self._w.close()


# -- child processes -------------------------------------------------------
_audit_lock = threading.Lock()
_audit_sink: list | None = None    # the `children` list of the run in progress
_audit_threads: list | None = None  # one entry per thread the run created
_audit_errors: list | None = None   # one entry per hook malfunction
_audit_spawns: list | None = None   # one entry per low-level spawn syscall
_audit_installs = 0                # audit hooks added, ever, by this process

# Thread creation, which the recorder cannot otherwise see. A thread whose
# body is entirely stdlib runs no traced code, so it gets no fingerprint row,
# and if it is joined before the run ends it is absent from `live_threads`
# too -- invisible on both counts while doing file I/O of its own. Every
# Python-level thread goes through one of these, measured:
#
#   threading.Thread(...).start() -> _thread.start_joinable_thread
#   _thread.start_new_thread(...) -> _thread.start_new_thread
#
# so counting them is sound rather than a heuristic. A thread started by a C
# extension without going through `_thread` still cannot be seen; that gap is
# named in refocus's blind spots rather than papered over.
_THREAD_EVENTS = ("_thread.start_new_thread", "_thread.start_joinable_thread")

# The syscall layer under every spawn, counted SEPARATELY from `children`.
# Measured:
#
#   subprocess.run(...)              -> subprocess.Popen, os.posix_spawn
#   subprocess.run(preexec_fn=...)   -> subprocess.Popen, ...fork_exec
#   multiprocessing 'spawn'          -> _posixsubprocess.fork_exec (no Popen)
#   multiprocessing 'forkserver'     -> _posixsubprocess.fork_exec (no Popen)
#   multiprocessing 'fork'           -> os.fork
#
# so these cannot join `_CHILD_EVENTS`: Popen nests one of them and would be
# counted twice. They go in their own list instead. Each list may over-count
# within itself, but "was ANY child witnessed" -- the only question the
# licence gate asks -- is answered correctly by either being non-empty, and
# `multiprocessing` with spawn/forkserver is visible here and nowhere else --
# but ONLY from 3.14 on. See `_SPAWN_WITNESSED`.
_SPAWN_SYSCALLS = ("os.posix_spawn", "_posixsubprocess.fork_exec")

# The `_posixsubprocess.fork_exec` audit event -- the ONLY parent-side signal a
# `multiprocessing` spawn/forkserver child raises -- was added in CPython 3.14.
# Measured on this project: a spawn is counted in `_SPAWN_SYSCALLS` on 3.14,
# and NOTHING on 3.12/3.13 (the syscall runs, but silently). So on an older
# interpreter `spawn_syscalls == 0` is not evidence a spawn did not happen, and
# a consumer must not read it as one. The recorder records the capability so
# `refocus` can withhold the "no child witnessed" claim it cannot support here.
_SPAWN_WITNESSED = sys.version_info >= (3, 14)


# Audit events that start another process, mapped to the positional argument
# carrying the command (None where the event carries no command at all).
#
# `subprocess.Popen` alone was not enough: `os.system` spawns a shell without
# ever touching `subprocess`, so a run that shelled out recorded
# `children == []` and was reported as having witnessed everything it did.
#
# The set is chosen from measurement, not from the audit-event list, because
# the events nest. Measured on this platform:
#
#   subprocess.run(...)     -> subprocess.Popen, os.posix_spawn
#   subprocess.run(shell=1) -> subprocess.Popen, os.posix_spawn
#   os.system(...)          -> os.system
#   os.spawnv(...)          -> os.fork
#   os.posix_spawn(...)     -> os.posix_spawn
#
# so `os.posix_spawn` is absent from THIS table: it is how CPython implements
# `subprocess.Popen` here, and listing it beside Popen would count every
# subprocess twice. It is not unwatched -- it is counted in `_SPAWN_SYSCALLS`
# below, a separate list that is never summed with this one. `os.exec*` is
# absent for a different reason: it replaces this process rather than
# starting a child, so there is no run left to attach the note to.
_CHILD_EVENTS = {
    "subprocess.Popen": 1,     # (executable, args, cwd, env)
    "os.system": 0,            # (command,)
    "os.fork": None,           # no args; also how os.spawn* reaches the OS
}


def _audit(event, args) -> None:
    """Note child processes and thread creation. One hook for the whole
    process, armed per run.

    `sys.addaudithook` cannot be removed, so a hook per run would accumulate:
    after `refocus` re-runs a program, the first run's hook would still be
    appending into a list nobody reads for every subprocess anything spawns
    for the rest of the process's life. One module-level hook, armed and
    disarmed around each run, has neither problem.

    It must never raise: an audit hook that raises breaks the operation being
    audited, which would mean the recorder killing the program it is meant to
    observe. But swallowing silently is how a hook bug becomes an empty
    `children` list that reads as "no subprocess ran" -- a false all-clear for
    the licence gate downstream. So failures are swallowed AND counted, and
    `refocus` withholds on a non-zero count.
    """
    try:
        if event in _THREAD_EVENTS:
            threads = _audit_threads
            if threads is not None:
                threads.append(1)          # list.append is atomic; no lock
            return
        if event in _SPAWN_SYSCALLS:
            spawns = _audit_spawns
            if spawns is not None:
                spawns.append(1)
            return
        if event not in _CHILD_EVENTS:
            return
        sink = _audit_sink
        if sink is None:
            return
        index = _CHILD_EVENTS[event]
        if index is None:
            sink.append([f"<{event}>"])    # a child with no command to name
            return
        # Deliberately unguarded: an index past the end of `args` means the
        # table above is wrong about this event, and returning quietly would
        # leave `children == []` reading as "no subprocess ran". Let it raise
        # into the counter below, where a wrong table becomes visible.
        cmd = args[index]
        if not cmd:
            return
        if isinstance(cmd, (str, bytes, os.PathLike)):
            cmd = [cmd]           # a bare command line, as Windows reports it
        # Rule v1's CONTENT half over each element, at the write (R25). A
        # child's command line is text this recorder STORES -- `meta.children`,
        # which `info` prints back verbatim -- so
        # `subprocess.run(["curl", "-H", f"Authorization: Bearer {tok}"])`
        # would otherwise put a live token in run metadata. Only after the
        # slice: `values` counts what the trace HOLDS (B3), and the ninth
        # argument is not held.
        sink.append([_content_ruled(a)
                     for a in [_as_text(a) for a in cmd][:8]])
    # BaseException, not Exception. The arguments in `args` are the program's
    # own objects -- `isinstance` consults `__class__`, `str()` runs
    # `__str__`, and `for a in cmd` runs `__iter__` -- so a dunder raising
    # anything at all would escape a narrower clause and break the very
    # operation being audited. The docstring above already says this hook must
    # never raise; this is what makes that true rather than nearly true.
    except BaseException:
        errors = _audit_errors
        if errors is not None:
            errors.append(1)      # swallowed, but never silently


def _as_text(arg) -> str:
    """Every recorded argument must be a str, or json.dumps kills the run.

    `Popen` takes bytes anywhere a str is allowed -- `Popen(b"...",
    shell=True)` reaches the hook as `['/bin/sh', '-c', b'...']` -- and
    `str(b"x")` would record the literal `"b'x'"`, so decode rather than
    stringify. `db.set_meta` json-encodes `children` inside the finalizer,
    which runs before the writer closes: an unserializable entry there aborts
    finalization, leaks the connection, and masks the program's exit status.
    """
    if isinstance(arg, bytes):
        return arg.decode("utf-8", "replace")
    # `str()` honours a `__str__` override and can hand back a `str` SUBCLASS
    # (measured), which would put a live object into `children` and keep it
    # alive in run metadata until the finalizer. Same normalisation as every
    # other payload; found by the item-7 sweep.
    return capture.plain_str(str(arg))


def _content_ruled(text: str) -> str:
    """One element of a spawned command line, under rule v1's CONTENT half.

    There is no NAME to read on a command line -- a child's argv has
    positions, not bindings -- so the span operation is the whole of the rule
    at this site (ruling R25): `--token sk-live-…` becomes
    `--token <redacted>` and the shape of the invocation survives, which is
    what `meta.children` is FOR.

    Counted per element that CHANGED, by the hand that writes it, exactly as
    the tee counts a chunk it stores (B3). `rv.text` honours the `off` knob
    itself and never raises, which is what lets it be called from inside an
    audit hook that must not.
    """
    after, hit = rv.text(text)
    if hit:
        rv.stats["values"] += 1
    return after


def _arm_audit(sink: list, threads: list, errors: list,
               spawns: list) -> None:
    global _audit_sink, _audit_threads, _audit_errors, _audit_spawns
    global _audit_installs
    with _audit_lock:
        if _audit_installs == 0:
            sys.addaudithook(_audit)
            _audit_installs += 1
        _audit_sink, _audit_threads = sink, threads
        _audit_errors, _audit_spawns = errors, spawns


def _disarm_audit() -> None:
    global _audit_sink, _audit_threads, _audit_errors, _audit_spawns
    with _audit_lock:
        _audit_sink = _audit_threads = None
        _audit_errors = _audit_spawns = None


# -- run metadata ----------------------------------------------------------
def git_info(cwd: Path) -> dict:
    """Repository context for the run. NOT a change detector.

    `git_dirty_hash` hashes the OUTPUT of `git status --porcelain`, which is
    a list of paths and their status letters -- not file contents. A file
    that is already dirty when a run is recorded can then be edited
    arbitrarily, including the program being executed, and this hash does not
    move; nor does it see gitignored or out-of-repo files. It answers "which
    paths were dirty", and nothing that needs "did the code change" may be
    built on it. `source_hashes` below is the check with that meaning.
    """
    def _git(*args):
        r = subprocess.run(["git", *args], cwd=cwd,
                           capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    sha = _git("rev-parse", "HEAD")
    if sha is None:
        return {"git_sha": None, "git_dirty_hash": None}
    status = _git("status", "--porcelain") or ""
    return {"git_sha": sha,
            "git_dirty_hash": hashlib.sha256(status.encode()).hexdigest()[:16]}


def hash_file(path: str) -> str | None:
    """sha256 of a file's bytes, or None if it cannot be read now."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:16]
    except OSError:
        return None


def _source_hashes(files) -> dict:
    """Content digests for every file this run executed traced code from.

    This is what makes "the source is unchanged" a claim the tool has
    actually verified. Its limit is precise and worth knowing: it covers the
    files the ORIGINAL run interned code from, plus the entry target. Code
    that was never traced -- stdlib, site-packages, anything `--include` /
    `--exclude` filtered out -- is not in the map and its changes are
    invisible here.
    """
    return {f: hash_file(f) for f in sorted(files)}


def _write_run_meta(w, run_id, argv, focus, include, exclude, window,
                    refocus_of, *, key, knobs, witness) -> dict:
    # Rule v1 applies HERE, at the writer, before anything reaches disk:
    # `env` is what the trace holds and there is no moment at which the
    # plaintext was in the file. `env_hash` is taken over that stored
    # environment and not over `os.environ`, so two runs of one unchanged
    # shell hash alike whatever their secrets were -- a hash of the
    # plaintext would report a world change whose evidence the trace no
    # longer holds. `table` is the name -> digest map; `redact.meta` is the
    # only thing that decides the `redaction` object's shape.
    env, table = redact.env(os.environ, key, knobs)
    redaction = redact.meta(key, knobs, table)
    w.set_meta("run_id", run_id)
    w.set_meta("argv", list(argv))
    w.set_meta("cwd", str(Path.cwd()))
    w.set_meta("env", env)
    w.set_meta("env_hash", hashlib.sha256(
        json.dumps(env, sort_keys=True).encode()).hexdigest()[:16])
    w.set_meta("redaction", redaction)
    w.set_meta("python", sys.version.split()[0])
    w.set_meta("recorder", _recorder_id())
    w.set_meta("lang", "python")
    w.set_meta("capabilities", {**CAPABILITIES, "os_witness": witness is not None})
    for k, v in git_info(Path.cwd()).items():
        w.set_meta(k, v)
    # main_thread_ident is written after the Tracer exists (its serial for the
    # calling thread IS the value); see run_target.
    w.set_meta("focus", list(focus))
    w.set_meta("include", list(include))
    w.set_meta("exclude", list(exclude))
    w.set_meta("window", window)
    w.set_meta("caps", capture.CAPS)
    # Which definition this recorder's per-thread fingerprints follow (spec
    # D6): events that ran in an asyncio task go to that task's own
    # fingerprint, so the thread's covers only the rest. A trace without
    # this key was recorded before the distinction existed.
    w.set_meta("fingerprint_basis", "per-task")
    w.set_meta("start_ts", time.time())
    w.set_meta("incomplete", True)      # cleared only after a clean finish
    if refocus_of:
        w.set_meta("refocus_of", refocus_of)
    # Returned, not re-read: `_finalize_meta` rewrites this same object with
    # the run's `values` count, and a second `redact.meta(...)` there could
    # drift from the one the trace already holds.
    return redaction


def _finalize_meta(w, *, exit_status, uncaught, stdin_consumed, children,
                   truncated_count, live_threads, entry, threads_started,
                   audit_errors, spawn_syscalls, task_errors,
                   redaction, values, thread_starts, child_stats, witness) -> None:
    """Close out the run. Runs after `w.seal()`, hence `set_meta_final`."""
    # How many values rule v1 took, counted by the hand that wrote them (B3)
    # -- captures taken by name or by content, output chunks and exception
    # messages alike. Written only under `mode: on`: a recording made with
    # the rule off counted nothing, and a `values: 0` there would read as
    # "the rule ran and found none" (B26).
    if redaction.get("mode") == "on":
        w.set_meta_final("redaction", {**redaction, "values": values})
    w.set_meta_final("uncaught", uncaught)
    w.set_meta_final("stdin_consumed", stdin_consumed)
    w.set_meta_final("children", children)
    w.set_meta_final("truncated_count", truncated_count)
    # Threads still running when recording stopped. Already computed for the
    # stderr gap warning; stored because a thread that ran only stdlib code
    # produces NO fingerprint row, so counting fingerprints alone reports a
    # single-threaded run while a second thread is doing file I/O.
    w.set_meta_final("live_threads", live_threads)
    # Threads CREATED, from the audit hook. `live_threads` answers "still
    # running at seal time", which a worker that finished has already left --
    # and if it ran only stdlib it has no fingerprint either, so it would be
    # invisible on both counts.
    w.set_meta_final("threads_started", threads_started)
    # Which frame called Thread.start / Executor.submit, keyed by the tracer
    # serial -- not the OS ident, which events do not use. Always written,
    # even empty, so `tree` can tell "this recorder saw no starts" from "this
    # trace predates the key". An absent key must not grow a heading.
    w.set_meta_final("thread_starts", thread_starts)
    # Present even when zero, so a reader can tell this recorder followed
    # Python children from a trace that predates that merge.
    w.set_meta_final("python_children", child_stats["python_children"])
    w.set_meta_final("child_record_errors", child_stats["child_record_errors"])
    w.set_meta_final("non_python_children", child_stats["non_python_children"])
    # Times the audit hook malfunctioned. Non-zero means `children` above is
    # not to be trusted, and refocus withholds rather than reading a short
    # list as "nothing was spawned".
    w.set_meta_final("audit_errors", audit_errors)
    # Low-level spawns, counted apart from `children` because Popen nests one
    # and would otherwise be counted twice. A Python child is also recorded
    # into this run (children.py); this count stays the licence signal.
    w.set_meta_final("spawn_syscalls", spawn_syscalls)
    # Times the task IDENTITY lookup raised: `current_task()` itself, or a
    # Task subclass's `__hash__`/`__eq__` during the serial lookup. Those
    # events carry `task_id NULL`, which there means "could not tell", not
    # "no task" -- which is why the count has to be on the run. An unreadable
    # task NAME is NOT counted here: the serial was still minted and the
    # events are still attributed, and the fact is already on the record as a
    # NULL `name` in `tasks`.
    w.set_meta_final("task_errors", task_errors)
    w.set_meta_final("spawn_witnessing", _SPAWN_WITNESSED)
    files = set(w.interned_files())
    if entry:
        files.add(entry)       # the target itself, even if it traced nothing
    w.set_meta_final("source_hashes", _source_hashes(files))
    w.set_meta_final("exit_status", exit_status)
    w.set_meta_final("end_ts", time.time())
    from sensorium.record.os_witness import write_witness_meta
    write_witness_meta(w, witness)
    w.set_meta_final("late_writes", w.late_writes)   # read as late as possible
    w.set_meta_final("incomplete", False)


# -- running ---------------------------------------------------------------
def _exit_status_of(exc: SystemExit) -> int:
    """The status CPython would exit with, computed without letting the code
    object's own dunders crash the recorder.

    `sys.exit(obj)` arrives as `exc.code`. `isinstance(obj, int)` consults
    `obj.__class__` for a non-int, which a property can make raise -- the
    recorder killing the program from inside its own SystemExit handler. The
    fast path is dunder-free for genuine ints (and bool/IntEnum, real int
    subclasses); the guards cover a hostile `__class__`, a hostile `__int__` on
    an int subclass, and a hostile `__str__` on the printed fallback. Any
    failure takes the interpreter's own non-int answer, exit 1, not a traceback.
    """
    code = exc.code
    if code is None:
        return 0
    try:
        if isinstance(code, int):
            return int(code)
    except BaseException:
        return 1
    try:
        print(code, file=sys.stderr)    # what the interpreter itself does
    except BaseException:
        pass
    return 1


def _live_thread_names() -> list[str]:
    # `plain_str`, because a thread name is a str the PROGRAM chose: a str
    # subclass whose `__str__` returns self survives threading's own
    # `str(name)`, and its `__lt__`/`__eq__` then run when these names are
    # sorted or stored. Normalise to an exact str at the boundary so no
    # downstream consumer runs a program dunder.
    return [capture.plain_str(t.name) for t in threading.enumerate()
            if t is not threading.current_thread() and t.is_alive()]


def _recording_gaps(live: list[str], dropped: int) -> str | None:
    """Say what the trace does not contain. Silence would be the failure."""
    parts = []
    if live:
        names = ", ".join(sorted(live)[:4])
        parts.append(f"{len(live)} thread(s) still alive when recording "
                     f"stopped ({names}); anything they run after this point "
                     "is not in the trace")
    if dropped:
        parts.append(f"{dropped} trace write(s) arrived after the recorder "
                     "stopped accepting them and were dropped")
    if not parts:
        return None
    return "sensorium: " + "; ".join(parts) + "."


def run_target(argv, *, focus=(), include=(), exclude=(), window=None,
               run_id=None, refocus_of=None, limits=None,
               record_children=None, witness=None):
    """Record one execution of `argv`. Returns (run_id, exit_status)."""
    run_id = run_id or paths.new_run_id()
    if not paths.is_valid_run_id(run_id):
        raise TargetError(
            f"invalid run id {run_id!r}: a run id names one file in the trace "
            "store, so it may not contain a path separator or '..'")
    trace_path = paths.traces_dir() / f"{run_id}.db"
    if trace_path.exists():
        # Only reachable via an explicit --run-id (minted ids are unique).
        # Without this, create_trace's executescript hits "table meta already
        # exists" and escapes cli.main as a raw sqlite traceback.
        raise TargetError(
            f"run id {run_id!r} already has a trace at {trace_path}")
    # The key and the knobs are read from the store and the environment as
    # they are NOW, before the target is even resolved: a program that
    # chdirs, or that rewrites `SENSORIUM_DIR` or one of the knobs in its
    # own `os.environ` during import, cannot move the key the digests are
    # taken under or change the rule the recording was made under.
    key = redact.Key.load_or_create(paths.trace_root())
    knobs = redact.Knobs.from_environ(os.environ)
    # The value half of the rule reads the same key and the same knobs, from
    # the same moment: one recording is made under one rule.
    rv.install(key, knobs)
    target = resolve_target(list(argv))   # resolve before hooks: never traced
    # Resolved here, before the program can chdir underneath us.
    entry = (str(Path(argv[0]).resolve())
             if argv and str(argv[0]).endswith(".py") else None)
    w = _LateWriteGuard(TraceWriter(trace_path))
    redaction = _write_run_meta(
        w, run_id, argv, focus, include, exclude, window, refocus_of,
        key=key, knobs=knobs, witness=witness)
    truncated_before = capture.capture_stats["truncated"]
    values_before = rv.stats["values"]
    if limits is None:
        from sensorium.limits import resolve
        limits = resolve()
    tracer = Tracer(w, root=Path.cwd(), focus=FocusSpec(list(focus)),
                    include=include, exclude=exclude, window=window,
                    limits=limits)
    # The thread constructing the Tracer -- this one, which runs `target()`
    # below synchronously -- is its first thread serial, and that serial is the
    # identity all of this thread's events carry. It names the thread that
    # actually ran the target, not the interpreter's global main thread: a
    # caller invoking run_target from a worker gets that worker's identity,
    # which is the point. `Trace.main_thread_id()` prefers this key.
    w.set_meta("main_thread_ident", tracer.main_thread_serial)
    if record_children is None:
        record_children = children_enabled()
    w.set_meta("record_children", bool(record_children))
    try:
        tracer.install()
    except BaseException:
        w.set_meta("end_ts", time.time())
        w.close()          # a trace still marked incomplete, and a loud raise
        raise

    children: list[list[str]] = []
    started: list[int] = []
    audit_errors: list[int] = []
    spawns: list[int] = []
    _arm_audit(children, started, audit_errors, spawns)
    # Armed even when children are not recorded: a fork would otherwise
    # keep this tracer and write the child into this trace file.
    child_dir = None
    child_arm_failed = False
    try:
        child_dir = arm_children(
            tracer, record=bool(record_children), focus=focus,
            include=include, exclude=exclude, window=window,
            limits=limits)
    except Exception:
        child_arm_failed = True
    saved = (sys.stdin, sys.stdout, sys.stderr, sys.argv, list(sys.path))
    stdin_proxy = _StdinProxy(sys.stdin)
    sys.stdin = stdin_proxy
    sys.stdout = _Tee(saved[1], "stdout", w)
    sys.stderr = _Tee(saved[2], "stderr", w)
    exit_status, uncaught = 0, None
    try:
        # Before the target, so a Thread.start in the program is wrapped,
        # and restored in the finally: refocus runs another target in this
        # same process and must not wrap `start` a second time.
        arm_thread_starts(tracer)
        target()
    except SystemExit as e:
        exit_status = _exit_status_of(e)
    except BaseException as e:
        exit_status = 1
        # Ask the tracer for this object's serial before uninstalling it, so
        # the uncaught record names the exact RAISE row that produced it
        # rather than being matched back by a recyclable address.
        uncaught = rv.exc(capture.capture_exc(e, tracer.serial_of(e)))
        rv.stats["values"] += rv.count_capture(uncaught)
        traceback.print_exception(e)   # tee'd: the trace holds what was shown
    finally:
        # `finish` puts `Thread.start` back even when uninstall itself
        # fails: a wrapped start left installed would wrap again on the
        # next run in this process.
        try:
            tracer.uninstall()         # stop callbacks before closing the db
            _disarm_audit()
        finally:
            thread_starts = finish_thread_starts(tracer)
            child_stats = {"python_children": 0, "child_record_errors": 0,
                           "non_python_children": 0}
            if child_dir is not None:
                try:
                    child_stats = merge_children(w, child_dir)
                except Exception:
                    child_stats["child_record_errors"] += 1
            if child_arm_failed:
                child_stats["child_record_errors"] += 1
            disarm_children()
        sys.stdin, sys.stdout, sys.stderr, sys.argv = saved[:4]
        sys.path[:] = saved[4]
        w.seal()                       # in-flight callbacks stop writing here
        live = _live_thread_names()
        try:
            _finalize_meta(
                w, exit_status=exit_status, uncaught=uncaught,
                stdin_consumed=stdin_proxy.consumed, children=children,
                truncated_count=(capture.capture_stats["truncated"]
                                 - truncated_before),
                live_threads=live, entry=entry,
                threads_started=len(started),
                audit_errors=len(audit_errors),
                spawn_syscalls=len(spawns),
                task_errors=tracer.task_errors,
                redaction=redaction,
                values=rv.stats["values"] - values_before,
                thread_starts=thread_starts, child_stats=child_stats, witness=witness)
        finally:
            w.close()                  # never skipped: no leaked connection
            gaps = _recording_gaps(live, w.late_writes)
            if gaps:
                print(gaps, file=sys.stderr)
    _auto_gc()
    return run_id, exit_status


def _auto_gc() -> None:
    """The store's own budget. A failure here does not change the exit."""
    try:
        from sensorium.store.gc import maybe_auto
        note = maybe_auto()
    except Exception as e:
        print(f"sensorium: gc failed: {e}", file=sys.stderr)
        return
    if note:
        print(note, file=sys.stderr)
