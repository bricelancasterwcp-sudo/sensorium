"""Optional OS-event witness for one `sensorium run`.

Off unless `--witness` is passed. The default backend is strace, which traces
children of this process and does not need root when the kernel allows a
process to ptrace its own children. bpftrace is selected with
`--witness-backend bpftrace` and usually needs extra privileges.

Aggregates are bounded (key, count, first and last observation id, inferred,
truncated) plus an overflow counter. Observation ids are the witness's own
sequence. They are not `events.id`.

The idea (keyed counts, first and last, an overflow counter, per-record
inferred and truncated flags) follows the shape of a kernel observation
table. No code is taken from that project. Stage 1 is userspace only.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sensorium import paths
from sensorium.record.os_witness_parse import (MAX_LOG_BYTES, PRINT_AGGREGATES,
                                              STRACE_SYSCALLS, Aggregate,
                                              ParseResult, parse_bpftrace,
                                              parse_strace)
from sensorium.store import db

@dataclass
class Plan:
    """What `sensorium run` should do with the witness on this process."""
    wrap: bool
    stamp: dict | None
    note: str | None
    run_file: str | None
    backend: str


def stamp(*, status: str, backend: str | None, detail: str,
          overflow: int = 0, limits: dict | None = None) -> dict:
    """The meta keys a witnessed run must carry. `backend` may be null."""
    out = {
        "os_events_schema": db.OS_EVENTS_SCHEMA,
        "os_events_status": status,
        "os_events_backend": backend,
        "os_events_overflow": overflow,
        "os_events_detail": detail,
    }
    if limits is not None:
        out["os_witness_limits"] = limits
    return out


def cli_note(status: str, backend: str | None, detail: str, *,
             aggregates: int | None = None,
             overflow: int | None = None) -> str:
    if status == "recorded" and aggregates is not None:
        via = f" with {backend}" if backend else ""
        over = 0 if overflow is None else overflow
        return (f"os witness: recorded {aggregates} aggregate(s){via}, "
                f"overflow {over}.")
    who = f" ({backend})" if backend else ""
    return f"os witness: {status}{who}. {detail}"


def _not_zero(reason: str) -> str:
    return (f"{reason} The run was recorded without OS events. "
            "Nothing was witnessed, and this is not zero events.")


def plan_witness(*, requested: bool, backend: str) -> Plan:
    """Decide wrap vs in-process. Pops the wrapper's env markers first so
    they are not stored in the trace's environment."""
    run_file = os.environ.pop("SENSORIUM_OS_WITNESS_RUN_FILE", None)
    inner = os.environ.pop("SENSORIUM_OS_WITNESS_INNER", None)
    if not requested:
        return Plan(False, None, None, run_file, backend)
    if inner:
        detail = (
            "The witness log is written by the parent and closes when this "
            "process exits. Aggregates are attached after that. A status "
            "that is still pending means that attachment did not happen. "
            "Nothing was witnessed, and this is not zero events.")
        return Plan(False, stamp(status="pending", backend=backend,
                                 detail=detail), None, run_file, backend)
    failure = probe(backend)
    if failure is not None:
        status, detail = failure
        return Plan(False, stamp(status=status, backend=backend, detail=detail),
                    cli_note(status, backend, detail), None, backend)
    return Plan(True, None, None, None, backend)


def probe(backend: str) -> tuple[str, str] | None:
    """None when `backend` can start. Otherwise `(status, detail)`."""
    if sys.platform != "linux":
        return ("unavailable", _not_zero(
            f"The OS witness in this version runs on Linux. "
            f"This host is {sys.platform}."))
    if backend == "bpftrace":
        return _probe_bpftrace()
    if backend != "strace":
        return ("unavailable", _not_zero(
            f"Unknown witness backend {backend!r}."))
    return _probe_strace()


def _ptrace_scope() -> str | None:
    try:
        return Path("/proc/sys/kernel/yama/ptrace_scope").read_text().strip()
    except OSError:
        return None


def _one_line(text: str, limit: int = 240) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat or "no error text"
    return flat[: limit - 3] + "..."


def _probe_strace() -> tuple[str, str] | None:
    binary = shutil.which("strace")
    if not binary:
        return ("unavailable", _not_zero("strace was not found on PATH."))
    scope = _ptrace_scope()
    if scope == "3":
        return ("blocked", _not_zero(
            "kernel.yama.ptrace_scope is 3, so ptrace is disabled. "
            "strace cannot trace this process."))
    if scope == "2" and os.geteuid() != 0:
        return ("blocked", _not_zero(
            "kernel.yama.ptrace_scope is 2 (admin only) and this process "
            "is not root. strace cannot trace this process."))
    try:
        result = subprocess.run(
            [binary, "-o", os.devnull, "-e", "trace=none", "-f", "--",
             sys.executable, "-c", "pass"],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ("blocked", _not_zero(
            f"strace could not trace a child ({_one_line(str(exc))})."))
    if result.returncode != 0:
        err = result.stderr or result.stdout or f"exit {result.returncode}"
        return ("blocked", _not_zero(
            f"strace could not trace a child ({_one_line(err)})."))
    return None


def _probe_bpftrace() -> tuple[str, str] | None:
    binary = shutil.which("bpftrace")
    if not binary:
        return ("unavailable", _not_zero("bpftrace was not found on PATH."))
    script = bpftrace_script()
    with tempfile.TemporaryDirectory(prefix="sensorium-bpf-") as td:
        path = Path(td) / "witness.bt"
        path.write_text(script)
        os.chmod(path, 0o600)
        try:
            result = subprocess.run(
                [binary, "--dry-run", str(path)],
                capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ("blocked", _not_zero(
                f"bpftrace could not compile the witness script "
                f"({_one_line(str(exc))})."))
    if result.returncode != 0:
        err = result.stderr or result.stdout or f"exit {result.returncode}"
        return ("blocked", _not_zero(
            f"bpftrace could not compile the witness script "
            f"({_one_line(err)})."))
    return None


def bpftrace_script() -> str:
    """A short trace of the process tree bpftrace itself starts.

    Connect addresses are decoded for AF_INET only. Other families print
    `connect other`, which the parser drops. The startup race (a call that
    happens before the probe is attached) is not counted.
    """
    return r"""
BEGIN { @tree[cpid] = 1; @seq = 0; }

tracepoint:sched:sched_process_fork
/ @tree[args->parent_pid] /
{ @tree[args->child_pid] = 1; }

tracepoint:syscalls:sys_enter_execve
/ @tree[pid] /
{ @seq = @seq + 1; printf("%lld exec %s\n", @seq, str(args->filename)); }

tracepoint:syscalls:sys_enter_execveat
/ @tree[pid] /
{ @seq = @seq + 1; printf("%lld exec %s\n", @seq, str(args->filename)); }

tracepoint:syscalls:sys_enter_openat
/ @tree[pid] /
{ @seq = @seq + 1; printf("%lld file %s\n", @seq, str(args->filename)); }

tracepoint:syscalls:sys_enter_setuid
/ @tree[pid] /
{ @seq = @seq + 1; printf("%lld priv setuid %lld\n", @seq, args->uid); }

tracepoint:syscalls:sys_enter_connect
/ @tree[pid] /
{
  @seq = @seq + 1;
  $sa = (struct sockaddr_in *)args->uservaddr;
  if ($sa->sin_family == 2) {
    $port = ($sa->sin_port >> 8) | (($sa->sin_port & 0xff) << 8);
    $addr = $sa->sin_addr.s_addr;
    printf("%lld connect inet %d.%d.%d.%d %d\n", @seq,
           $addr & 0xff, ($addr >> 8) & 0xff, ($addr >> 16) & 0xff,
           ($addr >> 24) & 0xff, $port);
  } else {
    printf("%lld connect other\n", @seq);
  }
}

END { clear(@tree); clear(@seq); }
"""


def wrap_witness(backend: str, child_argv: list[str]) -> int:
    """Run the inner CLI under the backend, then attach aggregates.

    The user's program runs once. A probe already succeeded, so a failure
    here is reported and not retried.
    """
    with tempfile.TemporaryDirectory(prefix="sensorium-witness-") as td:
        root = Path(td)
        log_path = root / "witness.log"
        fd = os.open(log_path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        run_file = root / "run"
        fd = os.open(run_file, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        env = os.environ.copy()
        env["SENSORIUM_OS_WITNESS_INNER"] = "1"
        env["SENSORIUM_OS_WITNESS_RUN_FILE"] = str(run_file)
        cmd = _backend_command(backend, log_path, child_argv)
        proc = subprocess.run(cmd, env=env)
        code = proc.returncode
        if code < 0:
            code = 128 + (-code)
        if code > 255:
            code = 1
        note = _attach(backend, log_path, run_file, proc.returncode)
        print(note, file=sys.stderr)
        return code


def _backend_command(backend: str, log_path: Path,
                     child_argv: list[str]) -> list[str]:
    inner = [sys.executable, "-m", "sensorium", *child_argv]
    if backend == "bpftrace":
        script = Path(log_path.parent) / "witness.bt"
        script.write_text(bpftrace_script())
        os.chmod(script, 0o600)
        binary = shutil.which("bpftrace") or "bpftrace"
        # bpftrace -c takes one command string and runs it via the shell.
        return [binary, "-o", str(log_path), "-c",
                shlex.join(inner), str(script)]
    binary = shutil.which("strace") or "strace"
    return [binary, "-f", "-ttt", "-s", "192",
            "-e", "trace=" + ",".join(STRACE_SYSCALLS),
            "-o", str(log_path), "--", *inner]


def write_run_file(path: str, run_id: str, exit_status: int) -> None:
    dest = Path(path)
    dest.write_text(f"done\n{run_id}\n{exit_status}\n")
    os.chmod(dest, 0o600)


def _attach(backend: str, log_path: Path, run_file: Path,
            returncode: int) -> str:
    try:
        text = run_file.read_text() if run_file.exists() else ""
    except OSError as exc:
        return cli_note("blocked", backend, _not_zero(
            f"The witness could not read its run file ({_one_line(str(exc))})."))
    lines = text.splitlines()
    if len(lines) < 2 or lines[0] != "done" or not paths.is_valid_run_id(lines[1]):
        return cli_note("blocked", backend, _not_zero(
            "No run id was written, so OS events were not attached."))
    run_id = lines[1]
    trace = paths.traces_dir() / f"{run_id}.db"
    if not trace.is_file():
        return cli_note("blocked", backend, _not_zero(
            f"No trace file was found for run {run_id}."))
    try:
        os.chmod(log_path, 0o600)
        size = log_path.stat().st_size
    except OSError as exc:
        size = -1
        read_error = exc
    else:
        read_error = None
    if read_error is not None:
        detail = _not_zero(
            f"The witness log could not be read ({_one_line(str(read_error))}).")
        return _write_failure(trace, backend, detail)
    if size == 0 and not (backend == "bpftrace" and returncode == 0):
        detail = _not_zero(
            f"{backend} exited without writing a witness log.")
        return _write_failure(trace, backend, detail)
    try:
        body, unread = _read_capped(log_path)
        if backend == "bpftrace":
            parsed = parse_bpftrace(body, lines_unread=unread)
        else:
            parsed = parse_strace(body, lines_unread=unread)
    except OSError as exc:
        return _write_failure(trace, backend, _not_zero(
            f"The witness log could not be read ({_one_line(str(exc))})."))
    detail = _recorded_detail(backend)
    try:
        _write_recorded(trace, backend, parsed, detail)
    except Exception as exc:  # noqa: BLE001 -- attachment must not hide the run
        return cli_note("blocked", backend, _not_zero(
            f"Aggregates could not be attached ({_one_line(str(exc))}). "
            "The trace status stays pending."))
    return cli_note("recorded", backend, detail, aggregates=len(parsed.rows),
                    overflow=parsed.overflow)


def _recorded_detail(backend: str) -> str:
    base = ("Event ids on each aggregate are witness observation ids in "
            "log order. They are not program event ids from the events table.")
    if backend == "bpftrace":
        return (base + " The launch of this process is not an exec aggregate. "
                "bpftrace decodes IPv4 connect addresses. Other address "
                "families, calls before the probe attaches, and file opens "
                "outside the watch list are not stored.")
    return (base + " The launch of this process is not an exec aggregate. "
            "Unix sockets, unwatched files, and syscalls outside the witness "
            "list are not stored. The recorder's own git lookup is in this "
            "log too, including PATH entries that were not executable.")


def _write_failure(trace: Path, backend: str, detail: str) -> str:
    try:
        _replace_meta(trace, stamp(status="blocked", backend=backend,
                                   detail=detail, overflow=0))
    except Exception as exc:  # noqa: BLE001
        return cli_note("blocked", backend, _not_zero(
            f"Aggregates could not be attached ({_one_line(str(exc))})."))
    return cli_note("blocked", backend, detail)


def _write_recorded(trace: Path, backend: str, parsed: ParseResult,
                    detail: str) -> None:
    meta = stamp(status="recorded", backend=backend, detail=detail,
                 overflow=parsed.overflow, limits=parsed.limits())
    _replace_meta(trace, meta, rows=parsed.rows)


def _replace_meta(trace: Path, meta: dict,
                  rows: list[Aggregate] | None = None) -> None:
    conn = db.open_trace(trace)
    try:
        caps = db.get_meta(conn, "capabilities")
        if isinstance(caps, dict):
            caps = dict(caps)
            caps["os_witness"] = True
            db.set_meta(conn, "capabilities", caps)
        for key, value in meta.items():
            db.set_meta(conn, key, value)
        if rows is not None:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS os_events ("
                "id INTEGER PRIMARY KEY,"
                "kind TEXT NOT NULL,"
                "key TEXT NOT NULL,"
                "count INTEGER NOT NULL,"
                "first_event_id INTEGER NOT NULL,"
                "last_event_id INTEGER NOT NULL,"
                "inferred INTEGER NOT NULL,"
                "truncated INTEGER NOT NULL)")
            conn.execute("DELETE FROM os_events")
            conn.executemany(
                "INSERT INTO os_events (kind, key, count, first_event_id, "
                "last_event_id, inferred, truncated) VALUES (?,?,?,?,?,?,?)",
                [(row.kind, row.key, row.count, row.first_event_id,
                  row.last_event_id, int(row.inferred), int(row.truncated))
                 for row in rows])
        conn.commit()
    finally:
        conn.close()


def _read_capped(path: Path, max_bytes: int = MAX_LOG_BYTES) -> tuple[str, int]:
    """Return `(text, unread_lines)`. A cut keeps only whole lines.

    `unread_lines` counts lines not parsed. It is an upper bound on lost
    observations: a leftover line is not always a watched call.
    """
    with path.open("rb") as handle:
        blob = handle.read(max_bytes)
        rest = handle.read()
    if not rest:
        return blob.decode("utf-8", errors="replace"), 0
    text = blob.decode("utf-8", errors="replace")
    if not blob.endswith(b"\n"):
        text = text.rsplit("\n", 1)[0]
    unread = rest.count(b"\n")
    if not rest.endswith(b"\n"):
        unread += 1
    return text, unread


def write_witness_meta(w, witness) -> None:
    """Write the witness keys during finalize. `None` writes nothing.

    A run that asked for a witness and died before finalize keeps
    `capabilities.os_witness` true and lacks these keys. Readers print
    that as an unfinished record, not as zero events.
    """
    if not witness:
        return
    for meta_key in ("os_events_schema", "os_events_status",
                     "os_events_backend", "os_events_overflow",
                     "os_events_detail"):
        w.set_meta_final(meta_key, witness[meta_key])
    if "os_witness_limits" in witness:
        w.set_meta_final("os_witness_limits", witness["os_witness_limits"])


