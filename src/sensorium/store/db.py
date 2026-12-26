"""Trace file creation, opening, and run-metadata access."""
import importlib.metadata
import json
import os
import sqlite3
from pathlib import Path

from sensorium import paths

TRACE_FORMAT = 4

# Shape of the optional os_events table and its meta keys. Program traces
# stay at TRACE_FORMAT 4 (format 5 is the model-trace number). A higher
# os_events_schema is a layout this process must not guess at.
OS_EVENTS_SCHEMA = 1

# Shape of the optional GPU-witness tables (`gpu_events`, `gpu_gaps`,
# `gpu_procs`) and their meta keys. Same rule as OS_EVENTS_SCHEMA: not
# part of SCHEMA, created only when a recorded GPU witness is attached.
GPU_EVENTS_SCHEMA = 1

# The languages this sensorium has a vocabulary column for
# (`query/vocab._TABLES`). A trace naming any other is refused at open,
# ONCE, rather than narrated in another language's words by every renderer
# in turn: until S5 an unknown `lang` fell back to the Python column, which
# told a reader of such a trace about `asyncio tasks` and `python ?`. The
# order is the order the columns were written, and it is the order the
# refusal lists them in. `native` is a process-tree trace from
# `sensorium gpu run`: no program events, GPU witness only. An older
# sensorium refuses it by the unknown-lang rule.
KNOWN_LANGS = ("python", "rust", "typescript", "c", "native")

# Keys a finalized format-4 trace MUST carry (spec §5.1). Every reader
# defaults these when absent; on a trace that claims `incomplete = False`
# that default would print as a measured zero, so absence is refused here,
# once, instead of guarded at every `.get(key, 0)`.
REQUIRED_META = ("run_id", "argv", "cwd", "env_hash", "start_ts", "end_ts",
                 "exit_status", "main_thread_ident", "fingerprint_basis",
                 "truncated_count", "source_hashes",
                 "recorder", "lang", "capabilities")
# Witness keys, required only when the recorder declares the capability
# that produces them. A capability declared False means "not witnessed",
# which every reader prints as such -- never as zero, never as "predates".
WITNESS_KEYS = {"threads": ("threads_started", "live_threads"),
                "children": ("children", "spawn_syscalls", "audit_errors"),
                "stdin": ("stdin_consumed",),
                # Present only when capabilities.os_witness is true. A false
                # declaration writes none of these, so a reader cannot turn
                # a missing table into zero events.
                "os_witness": ("os_events_schema", "os_events_status",
                               "os_events_backend", "os_events_overflow",
                               "os_events_detail"),
                # Present only when capabilities.gpu_witness is true. A false
                # declaration writes none of these, so a reader cannot turn
                # a missing table into zero kernels.
                "gpu_witness": ("gpu_events_schema", "gpu_events_status",
                                "gpu_events_backend", "gpu_events_overflow",
                                "gpu_events_detail")}


# Optional GPU-witness tables. Not part of SCHEMA. Created only when a
# recorded GPU witness is attached. Raw CUPTI records stay out of SQLite.
GPU_TABLES = """
CREATE TABLE IF NOT EXISTS gpu_events (
  id INTEGER PRIMARY KEY,
  pid INTEGER NOT NULL,
  kind TEXT NOT NULL,
  key TEXT NOT NULL,
  count INTEGER NOT NULL,
  total_ns INTEGER NOT NULL,
  min_ns INTEGER NOT NULL,
  max_ns INTEGER NOT NULL,
  bytes INTEGER,
  graph_count INTEGER NOT NULL,
  first_obs_id INTEGER NOT NULL,
  last_obs_id INTEGER NOT NULL,
  first_ts_ns INTEGER NOT NULL,
  last_ts_ns INTEGER NOT NULL,
  truncated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS gpu_gaps (
  id INTEGER PRIMARY KEY,
  pid INTEGER NOT NULL,
  device_id INTEGER NOT NULL,
  start_ts_ns INTEGER NOT NULL,
  end_ts_ns INTEGER NOT NULL,
  dur_ns INTEGER NOT NULL,
  before_kind TEXT,
  before_name TEXT,
  after_kind TEXT,
  after_name TEXT
);
CREATE TABLE IF NOT EXISTS gpu_procs (
  pid INTEGER PRIMARY KEY,
  ppid INTEGER,
  role TEXT NOT NULL,
  exe TEXT,
  loaded INTEGER NOT NULL,
  cuda_initialized INTEGER NOT NULL,
  flushed INTEGER NOT NULL,
  kernels INTEGER NOT NULL,
  dropped INTEGER,
  anchors INTEGER NOT NULL
);
"""


class TraceFormatError(Exception):
    """A trace this sensorium must not read: written by a NEWER sensorium,
    or a format-4 trace that claims to be finalized without the keys the
    format requires.

    `trace_format` is stamped at creation; a higher value means the file's
    layout may differ from what these queries assume. A trace with no
    `trace_format` at all predates the key and is read as format 1. Format
    2 (async attribution) added events.task_id, the tasks table and
    CALL-payload keys. Format 3 (inspectable coroutines) added frames.kind,
    the YIELD/RESUME event kinds, and task_fingerprints. Format 4 (the
    trace-format contract, docs/TRACE-FORMAT.md) adds no column: it makes
    `recorder`, `lang` and `capabilities` required meta, and requires the
    finalize keys above on any trace that says `incomplete = False`, so a
    second recorder can never render an absent record as a zero.
    """

SCHEMA = """
CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE code_objects (
  id INTEGER PRIMARY KEY,
  file TEXT NOT NULL,
  qualname TEXT NOT NULL,
  firstlineno INTEGER NOT NULL
);
CREATE TABLE frames (
  id INTEGER PRIMARY KEY,
  parent_id INTEGER,
  code_id INTEGER NOT NULL,
  call_event_id INTEGER NOT NULL,
  return_event_id INTEGER,
  depth INTEGER NOT NULL,
  thread_id INTEGER NOT NULL,
  closed_by TEXT,
  unwind_exc TEXT,
  kind TEXT
);
CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  ts_ns INTEGER NOT NULL,
  thread_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  frame_id INTEGER,
  code_id INTEGER,
  line INTEGER,
  payload TEXT,
  task_id INTEGER
);
CREATE TABLE output (
  id INTEGER PRIMARY KEY,
  after_event_id INTEGER NOT NULL,
  stream TEXT NOT NULL,
  data TEXT NOT NULL
);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY,
  name TEXT,
  thread_id INTEGER NOT NULL
);
CREATE TABLE fingerprints (
  thread_id INTEGER PRIMARY KEY,
  hash TEXT NOT NULL,
  n_events INTEGER NOT NULL
);
CREATE TABLE task_fingerprints (
  task_id INTEGER PRIMARY KEY,
  name TEXT,
  hash TEXT NOT NULL,
  n_events INTEGER NOT NULL
);
CREATE INDEX idx_events_code ON events(code_id);
CREATE INDEX idx_events_frame ON events(frame_id);
CREATE INDEX idx_events_kind ON events(kind);
CREATE INDEX idx_frames_code ON frames(code_id);
"""


def _create_parent(parent: Path) -> None:
    """The directory a trace is about to be written into, 0700 (R35).

    This was `parent.mkdir(parents=True, exist_ok=True)` -- the last
    default-mode creator left inside the store after E16 part A. It is
    normally preceded by `paths.traces_dir()`, so the hole was latent (E16
    read `traces/` at 0700), but a caller reaching here first would have
    made the directory holding every trace on the box world-listable.

    Routed through `paths.traces_dir()` when the parent IS the store's own
    `traces/`, so that directory has ONE owner and one rule. Otherwise the
    same two-level idiom that function documents: `mkdir(parents=True,
    mode=...)` applies the mode to the directory it NAMES and gives every
    parent it creates the default, so the level above is created explicitly
    too. An existing directory is never chmod'ed.

    The comparison is against `trace_root() / "traces"` and not against
    `traces_dir()`, because the latter CREATES what it names: asking it
    where the store is would mint a `~/.sensorium` for a caller writing a
    trace somewhere else entirely. `RuntimeError` is `Path.home()`'s answer
    when there is no home and `SENSORIUM_DIR` is unset -- then this is not
    the store's `traces/` by definition.
    """
    try:
        is_the_store = parent == paths.trace_root() / "traces"
    except RuntimeError:
        is_the_store = False
    if is_the_store:
        paths.traces_dir()
        return
    parent.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    parent.mkdir(exist_ok=True, mode=0o700)


def create_trace(path: Path) -> sqlite3.Connection:
    path = Path(path)
    _create_parent(path.parent)
    # The trace exists at 0600 from its first instant. sqlite would create
    # it 0666-under-the-umask -- 0644 on most boxes -- and a trace holds the
    # whole recorded environment, so the window between "file appears" and
    # "we chmod it" is the window the spec closes (design §5.5).
    #
    # No `O_EXCL`: `ts/ingest.py` reserves a run id by creating the file
    # itself, `O_EXCL`, and hands TraceWriter the zero-byte result, which
    # sqlite opens as a new database exactly as it would its own. The guard
    # against an explicit `--run-id` colliding with a real trace stays where
    # it was, in `boot.run_target`'s `trace_path.exists()` refusal.
    #
    # `fchmod` behind the open because `O_CREAT`'s mode applies only when
    # the open CREATES the file: on ingest's reserved file it is ignored,
    # and that file was made 0600 by its own creator -- fchmod is what makes
    # this function's promise hold whichever of the two paths arrived.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    # The tracer flushes on whichever thread fills the batch, so the write
    # connection outlives its creating thread. TraceWriter serialises every
    # access under its own lock, which is the invariant check_same_thread
    # approximates. (open_trace stays checked: the read path is single-threaded.)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    set_meta(conn, "trace_format", TRACE_FORMAT)
    conn.commit()
    return conn


def missing_required(conn: sqlite3.Connection) -> list[str]:
    """Required keys absent from a trace that claims to be finalized, in
    a stable order; [] when nothing is missing or the claim is not made.

    A `capabilities` that is present but not a dict counts as absent. This
    is a validation boundary for a recorder nobody here wrote: a list, a
    string or a null is not a declaration this reader can act on, and
    reporting it by name is the whole point of the mechanism. Reading it
    anyway would raise AttributeError out of `open_trace`, which the CLI
    does not catch, or -- for null -- pass silently and be rendered
    downstream as the full Python capability set.
    """
    if get_meta(conn, "incomplete") is not False:
        return []
    present = {k for (k,) in conn.execute("SELECT key FROM meta")}
    missing = [k for k in REQUIRED_META if k not in present]
    caps = get_meta(conn, "capabilities")
    if not isinstance(caps, dict):
        if "capabilities" not in missing:
            missing.append("capabilities")
        caps = {}
    for cap, keys in WITNESS_KEYS.items():
        if caps.get(cap):
            missing += [k for k in keys if k not in present]
    return missing


def open_trace(path: Path) -> sqlite3.Connection:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"no trace at {path}")
    conn = sqlite3.connect(path)
    fmt = get_meta(conn, "trace_format")
    if fmt is not None and fmt > TRACE_FORMAT:
        conn.close()
        raise TraceFormatError(
            f"{path} is trace format {fmt}, newer than this sensorium reads "
            f"(up to {TRACE_FORMAT}); upgrade sensorium to open it")
    _refuse_optional_schema(conn, path, "os_events_schema",
                            OS_EVENTS_SCHEMA, "os_events")
    _refuse_optional_schema(conn, path, "gpu_events_schema",
                            GPU_EVENTS_SCHEMA, "gpu_events")
    if fmt is not None and fmt >= 4:
        missing = missing_required(conn)
        if missing:
            who = _recorder_name(conn)
            conn.close()
            raise TraceFormatError(
                f"{path} claims to be finalized (incomplete = false) but "
                f"lacks required meta {', '.join(missing)} -- written by "
                f"{who}; format 4 refuses rather than read those as zero")
    # A `lang` no reader has words for, refused HERE and nowhere else: one
    # choke point every command goes through, so `info`, `tree`, `grep` and
    # `diff` cannot answer it differently -- and so no renderer has to
    # remember the check. An ABSENT `lang` is not unknown: it predates the
    # key and is the Python recorder's, which is what `Trace.lang` reads it
    # as. `cli.main` turns this into `error: ...` at exit 2.
    lang = get_meta(conn, "lang")
    if lang is not None and lang not in KNOWN_LANGS:
        who = _recorder_name(conn)
        conn.close()
        raise TraceFormatError(
            f"{path} was written by {who} for lang {lang!r}, which this "
            f"sensorium ({_version()}) has no vocabulary for "
            f"({', '.join(KNOWN_LANGS)}); upgrade sensorium to read it")
    return conn


def _refuse_optional_schema(conn: sqlite3.Connection, path: Path, key: str,
                            current: int, label: str) -> None:
    """Refuse a present optional-table schema this process must not guess.

    Absence of the key is an ordinary format-4 trace. A bool is not an
    integer here: JSON true is not a schema number. A higher integer is a
    layout newer than this sensorium reads.
    """
    schema = get_meta(conn, key)
    if schema is None:
        return
    if isinstance(schema, bool) or not isinstance(schema, int):
        conn.close()
        raise TraceFormatError(
            f"{path} has {key} {schema!r}, which is not an "
            f"integer this sensorium can read")
    if schema > current:
        conn.close()
        raise TraceFormatError(
            f"{path} is {label} schema {schema}, newer than this "
            f"sensorium reads (up to {current}); upgrade "
            f"sensorium to open it")


def create_gpu_tables(conn: sqlite3.Connection) -> None:
    """Create the optional GPU-witness tables. Never part of SCHEMA.

    Call only when a recorded GPU witness is being attached. Absence of
    the tables means they were not written.
    """
    conn.executescript(GPU_TABLES)


def write_gpu_events(conn: sqlite3.Connection, rows) -> None:
    """Replace `gpu_events` with `rows`. The table must already exist."""
    conn.execute("DELETE FROM gpu_events")
    conn.executemany(
        "INSERT INTO gpu_events (id, pid, kind, key, count, total_ns, "
        "min_ns, max_ns, bytes, graph_count, first_obs_id, last_obs_id, "
        "first_ts_ns, last_ts_ns, truncated) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(row.id, row.pid, row.kind, row.key, row.count, row.total_ns,
          row.min_ns, row.max_ns, row.bytes, row.graph_count,
          row.first_obs_id, row.last_obs_id, row.first_ts_ns, row.last_ts_ns,
          int(row.truncated))
         for row in rows])


def write_gpu_gaps(conn: sqlite3.Connection, rows) -> None:
    """Replace `gpu_gaps` with `rows`. The table must already exist."""
    conn.execute("DELETE FROM gpu_gaps")
    conn.executemany(
        "INSERT INTO gpu_gaps (id, pid, device_id, start_ts_ns, end_ts_ns, "
        "dur_ns, before_kind, before_name, after_kind, after_name) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(row.id, row.pid, row.device_id, row.start_ts_ns, row.end_ts_ns,
          row.dur_ns, row.before_kind, row.before_name, row.after_kind,
          row.after_name)
         for row in rows])


def write_gpu_procs(conn: sqlite3.Connection, rows) -> None:
    """Replace `gpu_procs` with `rows`. The table must already exist."""
    conn.execute("DELETE FROM gpu_procs")
    conn.executemany(
        "INSERT INTO gpu_procs (pid, ppid, role, exe, loaded, "
        "cuda_initialized, flushed, kernels, dropped, anchors) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(row.pid, row.ppid, row.role, row.exe, int(row.loaded),
          int(row.cuda_initialized), int(row.flushed), row.kernels,
          row.dropped, row.anchors)
         for row in rows])


def _recorder_name(conn: sqlite3.Connection) -> str:
    """Who wrote this trace, for a refusal to name. `meta["recorder"]` when
    it is a name, and the words for its absence otherwise -- absent, null
    or not a string are one case to a reader: nobody said."""
    who = get_meta(conn, "recorder")
    if not isinstance(who, str) or not who:
        return "an unnamed recorder"
    return who


def _version() -> str:
    """This sensorium's own version, for the sentence that says an upgrade
    is what would read the file. `?` from a source tree that was never
    installed: a refusal must not fail while explaining itself."""
    try:
        return importlib.metadata.version("sensorium-trace")
    except importlib.metadata.PackageNotFoundError:
        return "?"


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        (key, json.dumps(value, separators=(",", ":"))),
    )


def get_meta(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return default if row is None else json.loads(row[0])


def all_meta(conn: sqlite3.Connection) -> dict:
    return {k: json.loads(v)
            for k, v in conn.execute("SELECT key, value FROM meta")}
