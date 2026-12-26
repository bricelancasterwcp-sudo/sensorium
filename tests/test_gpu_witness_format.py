"""GPU witness contract on a format-4 trace. No GPU and no CUPTI.

Phase 0 is the reader refusal and the optional tables: `gpu_events`,
`gpu_gaps`, `gpu_procs` are created only when a recorded witness is
attached, `open_trace` refuses a newer or non-integer `gpu_events_schema`,
and fingerprints stay a hash over program events.
"""
import json
import sqlite3

import pytest

from sensorium import paths
from sensorium.store import db
from sensorium.store.db import TraceFormatError
from sensorium.store.reader import GpuEvent, GpuGap, GpuProc, Trace
from tests.helpers import finalize_synthetic, record_script
from tests.programs import synthetic

RUN = "20260101-000000-abcdef"

GPU_DETAIL = {
    "recorded": "The GPU witness recorded CUPTI activity.",
    "pending": ("The GPU witness has not attached yet. Nothing was "
                "witnessed, and this is not zero kernels."),
    "unavailable": ("CUPTI was not found. The run was recorded without GPU "
                    "events. Nothing was witnessed, and this is not zero "
                    "kernels."),
    "blocked": ("no process in this run loaded the GPU witness; either CUDA "
                "was never initialized or the library could not be loaded. "
                "The run was recorded without GPU events. Nothing was "
                "witnessed, and this is not zero kernels."),
}


def _trace_path():
    return paths.traces_dir() / f"{RUN}.db"


def _gpu_caps(**extra):
    caps = {"line": True, "locals": True, "return_value": True,
            "tasks": True, "threads": True, "children": True,
            "stdin": True, "output": True, "object_identity": True,
            "refocus": True, "gpu_witness": True}
    caps.update(extra)
    return caps


def _gpu_keys(status="recorded", **extra):
    keys = {
        "gpu_events_schema": 1,
        "gpu_events_status": status,
        "gpu_events_backend": "cupti" if status == "recorded" else None,
        "gpu_events_overflow": 0,
        "gpu_events_detail": GPU_DETAIL[status],
    }
    keys.update(extra)
    return keys


def _finalize(tmp_path, monkeypatch, **overrides):
    w = synthetic(tmp_path, monkeypatch)
    finalize_synthetic(w, **overrides)
    w.close()
    return _trace_path()


def _kernel_key():
    return json.dumps(
        {"device": 0, "graph": False, "name": "vec_add(float const*, float const*, int)",
         "name_mangled": "_Z7vec_addPKfS0_Pfi", "stream": 7},
        sort_keys=True, separators=(",", ":"))


def _tables(conn):
    return {name for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def test_create_trace_does_not_create_gpu_tables(tmp_path):
    path = tmp_path / "fresh.db"
    conn = db.create_trace(path)
    try:
        names = _tables(conn)
    finally:
        conn.close()
    assert "gpu_events" not in names
    assert "gpu_gaps" not in names
    assert "gpu_procs" not in names
    assert "gpu_events" not in db.SCHEMA
    assert "gpu_gaps" not in db.SCHEMA
    assert "gpu_procs" not in db.SCHEMA
    assert db.TRACE_FORMAT == 4
    assert db.GPU_EVENTS_SCHEMA == 1
    assert "native" in db.KNOWN_LANGS
    assert db.WITNESS_KEYS["gpu_witness"] == (
        "gpu_events_schema", "gpu_events_status", "gpu_events_backend",
        "gpu_events_overflow", "gpu_events_detail")


def test_ordinary_format4_trace_without_gpu_schema_opens(tmp_path, monkeypatch):
    path = _finalize(tmp_path, monkeypatch)
    trace = Trace.open(path)
    assert "gpu_events_schema" not in trace.meta
    assert trace.gpu_events() is None
    assert trace.gpu_gaps() is None
    assert trace.gpu_procs() is None
    conn = db.open_trace(path)
    try:
        names = _tables(conn)
    finally:
        conn.close()
    assert "gpu_events" not in names


def test_gpu_tables_round_trip_on_a_format4_trace(tmp_path, monkeypatch):
    path = _finalize(
        tmp_path, monkeypatch,
        capabilities=_gpu_caps(), **_gpu_keys("recorded"))
    conn = db.open_trace(path)
    try:
        db.create_gpu_tables(conn)
        db.write_gpu_events(conn, [GpuEvent(
            id=1, pid=4242, kind="kernel", key=_kernel_key(), count=5,
            total_ns=28830, min_ns=5700, max_ns=5900, bytes=None,
            graph_count=0, first_obs_id=1, last_obs_id=5,
            first_ts_ns=1000, last_ts_ns=9000, truncated=False)])
        db.write_gpu_gaps(conn, [GpuGap(
            id=1, pid=4242, device_id=0, start_ts_ns=2000, end_ts_ns=2668,
            dur_ns=668, before_kind="kernel", before_name="head_topk",
            after_kind="kernel", after_name="gdn_commit_finish_kernel")])
        db.write_gpu_procs(conn, [
            GpuProc(pid=4242, ppid=4200, role="target", exe="engine",
                    loaded=True, cuda_initialized=True, flushed=True,
                    kernels=5, dropped=0, anchors=3),
            GpuProc(pid=4200, ppid=1, role="descendant", exe="python",
                    loaded=True, cuda_initialized=False, flushed=True,
                    kernels=0, dropped=None, anchors=1),
        ])
        conn.commit()
        names = _tables(conn)
    finally:
        conn.close()

    assert {"gpu_events", "gpu_gaps", "gpu_procs"} <= names
    trace = Trace.open(path)
    events = trace.gpu_events()
    gaps = trace.gpu_gaps()
    procs = trace.gpu_procs()
    assert events is not None and len(events) == 1
    row = events[0]
    assert row.pid == 4242 and row.kind == "kernel" and row.count == 5
    assert row.bytes is None and row.graph_count == 0
    assert row.first_obs_id == 1 and row.last_obs_id == 5
    assert row.truncated is False
    assert json.loads(row.key)["name_mangled"] == "_Z7vec_addPKfS0_Pfi"
    assert gaps is not None and gaps[0].dur_ns == 668
    assert gaps[0].before_name == "head_topk"
    assert procs is not None and {p.pid for p in procs} == {4242, 4200}
    wrapper = next(p for p in procs if p.pid == 4200)
    assert wrapper.cuda_initialized is False
    assert wrapper.dropped is None
    target = next(p for p in procs if p.pid == 4242)
    assert target.kernels == 5 and target.dropped == 0
    assert target.loaded is True and target.flushed is True


def test_empty_gpu_tables_are_a_measured_zero_not_absence(tmp_path, monkeypatch):
    path = _finalize(
        tmp_path, monkeypatch,
        capabilities=_gpu_caps(), **_gpu_keys("recorded"))
    conn = db.open_trace(path)
    try:
        db.create_gpu_tables(conn)
        conn.commit()
    finally:
        conn.close()
    trace = Trace.open(path)
    assert trace.gpu_events() == []
    assert trace.gpu_gaps() == []
    assert trace.gpu_procs() == []


def test_gpu_events_schema_1_is_accepted(tmp_path, monkeypatch):
    path = _finalize(
        tmp_path, monkeypatch,
        capabilities=_gpu_caps(), **_gpu_keys("recorded"))
    trace = Trace.open(path)
    assert trace.meta["gpu_events_schema"] == 1
    assert db.TRACE_FORMAT == 4
    assert trace.meta["trace_format"] == 4


@pytest.mark.parametrize("schema", [2, 99])
def test_newer_gpu_events_schema_is_refused(tmp_path, monkeypatch, schema):
    path = _finalize(
        tmp_path, monkeypatch,
        capabilities=_gpu_caps(), **_gpu_keys("recorded", gpu_events_schema=schema))
    with pytest.raises(TraceFormatError, match="gpu_events schema"):
        Trace.open(path)


@pytest.mark.parametrize("schema", ["1", True, False, 1.0, [1]])
def test_non_integer_gpu_events_schema_is_refused(tmp_path, monkeypatch, schema):
    path = _finalize(tmp_path, monkeypatch)
    conn = sqlite3.connect(path)
    try:
        db.set_meta(conn, "gpu_events_schema", schema)
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(TraceFormatError, match="gpu_events_schema"):
        db.open_trace(path)


@pytest.mark.parametrize("status", ["recorded", "pending", "unavailable", "blocked"])
def test_gpu_witness_keys_accepted_for_every_status(tmp_path, monkeypatch, status):
    path = _finalize(
        tmp_path, monkeypatch,
        capabilities=_gpu_caps(), **_gpu_keys(status))
    trace = Trace.open(path)
    assert trace.meta["gpu_events_status"] == status
    assert trace.meta["capabilities"]["gpu_witness"] is True
    if status != "recorded":
        assert trace.gpu_events() is None
        assert trace.gpu_gaps() is None
        assert trace.gpu_procs() is None


@pytest.mark.parametrize("missing", [
    "gpu_events_schema", "gpu_events_status", "gpu_events_backend",
    "gpu_events_overflow", "gpu_events_detail",
])
@pytest.mark.parametrize("status", ["recorded", "pending", "unavailable", "blocked"])
def test_missing_gpu_witness_key_is_refused(tmp_path, monkeypatch, missing, status):
    keys = _gpu_keys(status)
    del keys[missing]
    path = _finalize(
        tmp_path, monkeypatch, capabilities=_gpu_caps(), **keys)
    with pytest.raises(TraceFormatError, match=missing):
        Trace.open(path)


def test_gpu_witness_false_does_not_require_gpu_keys(tmp_path, monkeypatch):
    path = _finalize(
        tmp_path, monkeypatch,
        capabilities=_gpu_caps(gpu_witness=False))
    trace = Trace.open(path)
    assert trace.meta["capabilities"]["gpu_witness"] is False
    assert "gpu_events_status" not in trace.meta
    assert trace.gpu_events() is None


def test_lang_native_is_accepted_on_a_format4_trace(tmp_path, monkeypatch):
    path = _finalize(
        tmp_path, monkeypatch, lang="native",
        recorder="sensorium-gpu 0.18.5",
        capabilities=_gpu_caps(), **_gpu_keys("recorded"))
    conn = db.open_trace(path)
    try:
        assert db.get_meta(conn, "lang") == "native"
        assert db.get_meta(conn, "trace_format") == 4
    finally:
        conn.close()
    trace = Trace.open(path)
    assert trace.lang == "native"
    assert trace.meta["trace_format"] == 4


def test_native_lang_has_a_vocabulary_column(tmp_path, monkeypatch):
    from sensorium.query.vocab import NATIVE, terms
    path = _finalize(
        tmp_path, monkeypatch, lang="native",
        recorder="sensorium-gpu 0.18.5",
        capabilities=_gpu_caps(), **_gpu_keys("pending"))
    assert terms(Trace.open(path)) is NATIVE


def test_unknown_lang_is_still_refused(tmp_path, monkeypatch):
    path = _finalize(tmp_path, monkeypatch, lang="cobol",
                     recorder="cobol-rec 1.0")
    with pytest.raises(TraceFormatError, match="lang 'cobol'"):
        Trace.open(path)


def test_gpu_witness_tables_and_meta_do_not_change_fingerprints(tmp_path):
    run_id, trace_path, result = record_script(tmp_path, "print('hi')\n")
    assert result.returncode == 0, result.stderr
    before = Trace.open(trace_path)
    fingerprints = before.fingerprints()
    task_fingerprints = before.task_fingerprints()
    events = [(e.id, e.kind, e.ts_ns, e.thread_id) for e in before.events()]
    assert fingerprints

    conn = sqlite3.connect(trace_path)
    try:
        caps = db.get_meta(conn, "capabilities")
        caps = dict(caps)
        caps["gpu_witness"] = True
        db.set_meta(conn, "capabilities", caps)
        for key, value in _gpu_keys("recorded").items():
            db.set_meta(conn, key, value)
        db.create_gpu_tables(conn)
        db.write_gpu_events(conn, [GpuEvent(
            id=1, pid=1, kind="kernel", key=_kernel_key(), count=1,
            total_ns=100, min_ns=100, max_ns=100, bytes=None,
            graph_count=0, first_obs_id=1, last_obs_id=1,
            first_ts_ns=1, last_ts_ns=2, truncated=False)])
        db.write_gpu_gaps(conn, [GpuGap(
            id=1, pid=1, device_id=0, start_ts_ns=2, end_ts_ns=10,
            dur_ns=8, before_kind="kernel", before_name="k",
            after_kind=None, after_name=None)])
        db.write_gpu_procs(conn, [GpuProc(
            pid=1, ppid=0, role="target", exe="python",
            loaded=True, cuda_initialized=True, flushed=True,
            kernels=1, dropped=0, anchors=2)])
        conn.commit()
        event_rows = list(conn.execute(
            "SELECT id, ts_ns, thread_id, kind FROM events ORDER BY id"))
        fp_rows = list(conn.execute(
            "SELECT thread_id, hash, n_events FROM fingerprints "
            "ORDER BY thread_id"))
    finally:
        conn.close()

    after = Trace.open(trace_path)
    assert after.fingerprints() == fingerprints
    assert after.task_fingerprints() == task_fingerprints
    assert [(e.id, e.kind, e.ts_ns, e.thread_id) for e in after.events()] == events
    assert after.gpu_events() is not None
    assert event_rows == [(eid, ts, tid, kind) for eid, kind, ts, tid in events]
    assert fp_rows == [(tid, h, n) for tid, (h, n) in sorted(fingerprints.items())]
    assert run_id
