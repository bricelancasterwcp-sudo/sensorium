"""OS witness: fixture parsing (no strace), info wording, and the CLI.

The fixture test is the one CI runs without strace. The live strace test
skips itself when the probe says the backend cannot start.
"""
import json
import shutil
from pathlib import Path

import pytest

from sensorium.cli import main
from sensorium.query.os_events import os_event_lines
from sensorium.record import boot
from sensorium.record.os_witness import (parse_bpftrace, parse_strace,
                                        probe)
from sensorium.store.db import TraceFormatError
from sensorium.store.reader import Trace
from tests.helpers import finalize_synthetic, record_script, run_cli
from tests.programs import synthetic

FIXTURE = Path(__file__).parent / "fixtures" / "os_witness" / "strace.log"

PROG = "print('hi')\n"


def _key(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _by_key(parsed):
    return {row.key: row for row in parsed.rows}


def test_strace_fixture_aggregates_and_drops_noise():
    parsed = parse_strace(FIXTURE.read_text())
    rows = _by_key(parsed)
    assert parsed.unparsed == 0
    assert parsed.overflow == 0
    assert parsed.lines_unread == 0

    launch = _key({"kind": "exec", "path": "/usr/bin/python3"})
    assert launch not in rows

    inet = rows[_key({"kind": "connect", "family": "inet",
                      "addr": "127.0.0.1", "port": 9})]
    assert (inet.count, inet.first_event_id, inet.last_event_id) == (2, 1, 7)
    assert inet.inferred is False and inet.truncated is False

    inet6 = rows[_key({"kind": "connect", "family": "inet6",
                       "addr": "::1", "port": 9})]
    assert inet6.count == 1 and inet6.first_event_id == 2

    hung = rows[_key({"kind": "connect", "family": "inet",
                      "addr": "203.0.113.5", "port": 81})]
    assert hung.count == 1
    # The resume line is not a second observation.
    assert hung.first_event_id == hung.last_event_id

    true = rows[_key({"kind": "exec", "path": "/bin/true"})]
    assert true.count == 1 and true.inferred is False

    tool = rows[_key({"kind": "exec", "path": "./tool"})]
    assert tool.inferred is True

    shadow = rows[_key({"kind": "file", "path": "/etc/shadow"})]
    assert shadow.inferred is False and shadow.truncated is False

    netrc = rows[_key({"kind": "file", "path": ".netrc"})]
    assert netrc.inferred is True

    npmrc = rows[_key({"kind": "file", "path": ".npmrc"})]
    assert npmrc.inferred is True

    keyfile = rows[_key({"kind": "file", "path": "/home/ada/.ssh/id_ed25519"})]
    assert keyfile.inferred is False

    uid = rows[_key({"kind": "priv", "call": "setuid", "target": "1000"})]
    assert uid.count == 1 and uid.inferred is False

    attached = rows[_key({"kind": "priv", "call": "ptrace",
                          "request": "PTRACE_ATTACH"})]
    assert attached.count == 1
    assert _key({"kind": "priv", "call": "ptrace",
                 "request": "PTRACE_PEEKDATA"}) not in rows

    unshare = rows[_key({"kind": "priv", "call": "unshare",
                         "flags": "CLONE_NEWUSER"})]
    assert unshare.count == 1

    capset = rows[_key({"kind": "priv", "call": "capset"})]
    assert capset.inferred is True

    assert not any("/tmp/not-a-secret" in row.key for row in parsed.rows)
    assert not any("/tmp/sock" in row.key for row in parsed.rows)
    assert parsed.observations == 14


def test_bpftrace_fixture_skips_launch_and_other_connects():
    text = "\n".join([
        "Attaching 5 probes...",
        "1 exec /usr/bin/python3",
        "2 exec /bin/true",
        "3 connect inet 127.0.0.1 9",
        "4 connect other",
        "5 file /etc/shadow",
        "6 file /tmp/not-a-secret",
        "7 priv setuid 1000",
        "8 connect 02 00 00 09 7f 00 00 01",
    ])
    parsed = parse_bpftrace(text)
    rows = _by_key(parsed)
    assert _key({"kind": "exec", "path": "/usr/bin/python3"}) not in rows
    assert rows[_key({"kind": "exec", "path": "/bin/true"})].count == 1
    inet = rows[_key({"kind": "connect", "family": "inet",
                      "addr": "127.0.0.1", "port": 9})]
    # The text form and the sockaddr hex are the same peer.
    assert inet.count == 2
    assert inet.first_event_id == 2 and inet.last_event_id == 5
    assert rows[_key({"kind": "file", "path": "/etc/shadow"})].count == 1
    assert not any("not-a-secret" in row.key for row in parsed.rows)
    assert parsed.unparsed == 0


def test_overflow_counts_refused_keys_not_silent_drop():
    lines = [
        '1  1.0 execve("/bin/true", ["/bin/true"], 0x1 /* 1 vars */) = 0',
    ]
    for i in range(5):
        lines.append(
            f'1  1.{i} connect(3, {{sa_family=AF_INET, sin_port=htons({i}), '
            f'sin_addr=inet_addr("10.0.0.{i}")}}, 16) = 0')
    parsed = parse_strace("\n".join(lines), max_keys=2, skip_first_exec=False)
    assert len(parsed.rows) == 2
    assert parsed.overflow == 4
    assert parsed.observations == 6
    assert "max_keys" in parsed.hit


def test_long_path_is_truncated_on_the_record():
    path = "/home/" + ("n" * 400) + "/.netrc"
    line = (f'9  1.5 openat(AT_FDCWD, "{path}", O_RDONLY) = 3')
    parsed = parse_strace(line, max_key_bytes=80, skip_first_exec=False)
    assert len(parsed.rows) == 1
    row = parsed.rows[0]
    assert row.truncated is True
    assert row.kind == "file"
    assert len(row.key.encode("utf-8")) <= 80
    assert "max_key_bytes" in parsed.hit


def test_read_capped_counts_the_unparsed_tail(tmp_path):
    from sensorium.record.os_witness import _read_capped
    path = tmp_path / "log"
    path.write_bytes(b"line1\nline2\n")
    text, unread = _read_capped(path, max_bytes=100)
    assert text == "line1\nline2\n" and unread == 0
    path.write_bytes(b"line1\nli" + b"ne2\nline3\n")
    text, unread = _read_capped(path, max_bytes=8)
    assert text == "line1"
    assert unread == 2


def test_unread_log_tail_is_overflow():
    parsed = parse_strace(
        '1  1.0 execve("/bin/true", ["/bin/true"], 0x1 /* 1 vars */) = 0\n',
        lines_unread=4, skip_first_exec=False)
    assert parsed.lines_unread == 4
    assert parsed.overflow == 4
    assert "max_log_bytes" in parsed.hit
    assert len(parsed.rows) == 1


def test_default_run_declares_os_witness_false(tmp_path):
    run_id, trace, result = record_script(tmp_path, PROG)
    assert result.returncode == 0, result.stderr
    meta = Trace.open(trace).meta
    assert meta["capabilities"]["os_witness"] is False
    assert "os_events_status" not in meta
    assert "os_events_overflow" not in meta
    info = run_cli(["info", run_id], cwd=tmp_path,
                   sensorium_dir=tmp_path / "sdir")
    assert info.returncode == 0, info.stderr
    assert "os_witness=no" in info.stdout
    assert "os events: not witnessed" in info.stdout
    assert "0 aggregate" not in info.stdout
    assert "Absence of the record is not a record of absence" in info.stdout


def test_info_unavailable_is_not_a_zero(tmp_path, monkeypatch):
    w = synthetic(tmp_path, monkeypatch)
    caps = {**boot.CAPABILITIES, "os_witness": True}
    finalize_synthetic(
        w, capabilities=caps, os_events_schema=1,
        os_events_status="unavailable", os_events_backend="strace",
        os_events_overflow=0,
        os_events_detail=("strace was not found on PATH. Nothing was "
                          "witnessed, and this is not zero events."))
    w.close()
    from sensorium import paths
    trace = Trace.open(paths.traces_dir() / "20260101-000000-abcdef.db")
    text = "\n".join(os_event_lines(trace))
    assert "unavailable" in text
    assert "not zero events" in text
    assert "0 aggregate" not in text
    assert trace.os_events() is None


def test_info_recorded_zero_is_a_measured_zero(tmp_path, monkeypatch):
    w = synthetic(tmp_path, monkeypatch)
    caps = {**boot.CAPABILITIES, "os_witness": True}
    finalize_synthetic(
        w, capabilities=caps, os_events_schema=1,
        os_events_status="recorded", os_events_backend="strace",
        os_events_overflow=0,
        os_events_detail="Event ids are witness observation ids.")
    w.close()
    from sensorium.record.os_witness import _replace_meta
    from sensorium import paths
    path = paths.traces_dir() / "20260101-000000-abcdef.db"
    # The table exists and is empty: the witness ran and kept nothing.
    _replace_meta(path, {
        "os_events_schema": 1,
        "os_events_status": "recorded",
        "os_events_backend": "strace",
        "os_events_overflow": 0,
        "os_events_detail": "Event ids are witness observation ids.",
    }, rows=[])
    trace = Trace.open(path)
    text = "\n".join(os_event_lines(trace))
    assert "0 aggregate(s), overflow 0" in text
    assert trace.os_events() == []


def test_missing_witness_keys_are_refused(tmp_path, monkeypatch):
    w = synthetic(tmp_path, monkeypatch)
    caps = {**boot.CAPABILITIES, "os_witness": True}
    finalize_synthetic(w, capabilities=caps)
    w.close()
    from sensorium import paths
    with pytest.raises(TraceFormatError, match="os_events_schema"):
        Trace.open(paths.traces_dir() / "20260101-000000-abcdef.db")


def test_newer_os_events_schema_is_refused(tmp_path, monkeypatch):
    w = synthetic(tmp_path, monkeypatch)
    caps = {**boot.CAPABILITIES, "os_witness": True}
    finalize_synthetic(
        w, capabilities=caps, os_events_schema=2,
        os_events_status="recorded", os_events_backend="strace",
        os_events_overflow=0, os_events_detail="newer")
    w.close()
    from sensorium import paths
    with pytest.raises(TraceFormatError, match="os_events schema 2"):
        Trace.open(paths.traces_dir() / "20260101-000000-abcdef.db")


def test_run_help_mentions_witness():
    result = run_cli(["run", "--help"], cwd=".", sensorium_dir="/tmp")
    assert result.returncode == 0
    assert "--witness" in result.stdout
    assert "--witness-backend" in result.stdout
    assert "not zero events" in result.stdout
    assert "bpftrace" in result.stdout


def test_missing_strace_does_not_fail_the_run(tmp_path, monkeypatch, capsys):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    git = shutil.which("git")
    if git:
        (bindir / "git").symlink_to(git)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SENSORIUM_DIR", str(tmp_path / "sdir"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "prog.py").write_text("import sys\nsys.exit(7)\n")
    code = main(["run", "--witness", "--", "prog.py"])
    captured = capsys.readouterr()
    assert code == 7
    assert "os witness: unavailable" in captured.err
    assert "not zero events" in captured.err
    assert "run: " in captured.out
    run_id = next(line.split()[1] for line in captured.out.splitlines()
                  if line.startswith("run: "))
    trace = Trace.open(tmp_path / "sdir" / "traces" / f"{run_id}.db")
    meta = trace.meta
    assert meta["capabilities"]["os_witness"] is True
    assert meta["os_events_status"] == "unavailable"
    assert meta["os_events_backend"] == "strace"
    assert meta["os_events_overflow"] == 0
    assert meta["os_events_schema"] == 1
    assert trace.os_events() is None
    text = "\n".join(os_event_lines(trace))
    assert "0 aggregate" not in text
    assert "not zero events" in text


def test_witness_backend_without_flag_stays_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SENSORIUM_DIR", str(tmp_path / "sdir"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "prog.py").write_text(PROG)
    code = main(["run", "--witness-backend", "bpftrace", "--", "prog.py"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    run_id = next(line.split()[1] for line in captured.out.splitlines()
                  if line.startswith("run: "))
    meta = Trace.open(tmp_path / "sdir" / "traces" / f"{run_id}.db").meta
    assert meta["capabilities"]["os_witness"] is False
    assert "os witness:" not in captured.err


@pytest.mark.skipif(probe("strace") is not None,
                    reason=probe("strace")[1] if probe("strace") else "")
def test_strace_witness_records_exec_connect_and_file(tmp_path):
    # A subprocess, not in-process: the witness's child inherits the
    # captured pipes. capsys does not see that grandchild's stdout.
    (tmp_path / "prog.py").write_text(
        "import socket, subprocess\n"
        "s = socket.socket()\n"
        "try:\n"
        "    s.connect(('127.0.0.1', 9))\n"
        "except OSError:\n"
        "    pass\n"
        "subprocess.run(['/bin/true'])\n"
        "try:\n"
        "    open('/etc/shadow')\n"
        "except OSError:\n"
        "    pass\n")
    result = run_cli(["run", "--witness", "--", "prog.py"], cwd=tmp_path,
                     sensorium_dir=tmp_path / "sdir")
    assert result.returncode == 0, result.stderr
    assert "os witness: recorded" in result.stderr
    assert "overflow" in result.stderr
    run_id = next(line.split()[1] for line in result.stdout.splitlines()
                  if line.startswith("run: "))
    trace = Trace.open(tmp_path / "sdir" / "traces" / f"{run_id}.db")
    meta = trace.meta
    assert meta["os_events_status"] == "recorded"
    assert meta["os_events_backend"] == "strace"
    assert meta["os_events_schema"] == 1
    assert meta["capabilities"]["os_witness"] is True
    rows = trace.os_events()
    assert rows is not None and rows
    keys = " ".join(row.key for row in rows)
    assert "127.0.0.1" in keys
    assert "/bin/true" in keys
    assert "/etc/shadow" in keys
    assert "/usr/bin/python" not in keys
    assert "SENSORIUM_OS_WITNESS_INNER" not in (meta.get("env") or {})
    text = "\n".join(os_event_lines(trace))
    assert "aggregate(s)" in text
    assert "not program event ids" in text
