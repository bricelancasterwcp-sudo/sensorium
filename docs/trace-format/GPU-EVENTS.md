# GPU events (`gpu_events_schema` 1)

Optional tables on a format-4 program trace. They are not part of
`db.SCHEMA`. They are created only when a GPU witness finishes with status
`recorded`. Absence of the tables means they were not written, the same
rule as `os_events` and `strings`. `TRACE_FORMAT` stays 4. Format 5 stays
the model-trace number (`MODEL-TRACES.md`).

`db.GPU_EVENTS_SCHEMA` is 1. `db.open_trace` refuses a higher integer, and
refuses a value that is not an integer. A bool is not an integer here.
Absence of `gpu_events_schema` is an ordinary format-4 trace. An older
sensorium that does not know the key opens the file and ignores the
tables, because the tables are not in `db.SCHEMA` and nothing in `events`
changes.

GPU records never enter `events`. `events.id` stays causal order and
`fingerprints` stays a rolling hash over `(file, qualname, kind)` of
`CALL`, `RETURN`, `RAISE`, `HANDLED`. A witnessed run and an unwitnessed
run of the same program therefore keep the same fingerprints, and `diff`
and `watch` are unaffected. GPU timing is also kept out of `ts_ns`.

A native CUDA binary is recorded by `sensorium gpu run -- <cmd>`. That
trace is format 4 with `lang: "native"` and no program events.
`db.KNOWN_LANGS` includes `"native"`. An older sensorium refuses an
unknown `lang` at open, so it will not open a `native` trace. Do not write
`lang: "c"` for that path: that would claim a C recording.

## When the keys are required

`capabilities.gpu_witness` is a witness capability. When it is true, a
finalized trace must carry:

`gpu_events_schema`, `gpu_events_status`, `gpu_events_backend`,
`gpu_events_overflow`, `gpu_events_detail`.

A missing key is a `TraceFormatError`, not a zero. When the capability is
false or absent, those keys are not required. This is
`db.WITNESS_KEYS["gpu_witness"]`, checked by `db.missing_required` on a
trace with `incomplete = False`.

The Python recorder writes `gpu_witness: false` unless `--gpu-witness` was
passed, next to `"os_witness": witness is not None`. The historical
`CAPABILITIES` fill-in does not include the key, and `info` stays silent.
Rust, TypeScript and C traces omit it unless the native entry point wrote
the trace.

`info` prints `not witnessed` for a false declaration and never prints
`0 kernel(s)`. Status `unavailable`, `blocked` or `pending` is not a
measured zero. Status `recorded` with zero kernels is a measured zero only
when the injector loaded and flushed; otherwise it is `blocked`.

## Tables

Three optional tables. `gpu_events` holds bounded aggregates. `gpu_gaps`
holds the longest GPU-idle gaps. `gpu_procs` holds one row per process the
injector loaded into, which is what makes per-PID files and "loaded but
never used CUDA" visible.

```sql
CREATE TABLE gpu_events (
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

CREATE TABLE gpu_gaps (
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

CREATE TABLE gpu_procs (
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
```

### `gpu_events`

| Column | Meaning |
|---|---|
| `pid` | The process that ran the work. One aggregate never spans two processes. |
| `kind` | `kernel`, `memcpy`, `memset`, `sync`, `api`, or `overhead`. |
| `key` | Canonical JSON of the aggregate key. Sorted keys, no extra whitespace, as `os_events.key`. |
| `count` | Records collapsed into this row. |
| `total_ns`, `min_ns`, `max_ns` | Sum, minimum and maximum device duration (`end - start`) of the collapsed records. For `api` and `sync` this is host time. |
| `bytes` | Bytes moved, for `memcpy` and `memset`. NULL otherwise. |
| `graph_count` | How many of the collapsed records ran from a CUDA graph (`graphId != 0`). |
| `first_obs_id`, `last_obs_id` | GPU witness observation ids, in file order within that PID. They are not `events.id` and not `os_events` observation ids. |
| `first_ts_ns`, `last_ts_ns` | Start of the first and end of the last collapsed record, converted to the trace's monotonic clock. |
| `truncated` | 1 when the stored name was cut to the key-byte cap. |

Aggregate keys:

| `kind` | Key fields |
|---|---|
| `kernel` | `name` (demangled, arguments kept), `name_mangled`, `device`, `stream`, `graph` (bool) |
| `memcpy` | `copy_kind` (`HtoD`, `DtoH`, `DtoD`, `HtoH`, `PtoP`, `other`), `device`, `stream`, `graph` |
| `memset` | `device`, `stream`, `graph` |
| `sync` | `sync_type` (CUPTI synchronization type name), `stream` (null when CUPTI reports `4294967295`) |
| `api` | `domain` (`runtime` or `driver`), `name` (for example `cudaLaunchKernel`) |
| `overhead` | `overhead_kind` (CUPTI overhead kind) |

Kernel keys include `stream` because overlap across streams is part of
what a breakdown has to show. If the key cap is hit, the fallback key
drops `stream` first and records that in
`gpu_witness_limits.stream_collapsed`.

### `gpu_gaps`

The longest GPU-idle gaps per process and device, at most `max_gaps`
(default 32), longest first. A gap is an interval inside the process's GPU
span during which no `kernel`, `memcpy` or `memset` was running on any
stream of that device. `before_*` and `after_*` name the GPU operation
that ended before the gap and the one that started after it, so a
recurring tail gap is readable without raw rows. Names here are demangled.

### `gpu_procs`

| Column | Meaning |
|---|---|
| `role` | `target` (the recorded process), `descendant`, or `unattributed` (a file in the run directory whose process could not be tied to the run; stored, not summed). |
| `exe` | `/proc/<pid>/exe` basename captured by the injector at load, or null. |
| `loaded` | 1 when the injector's constructor ran in this process. |
| `cuda_initialized` | 1 when CUPTI delivered at least one record or the subscriber registered. |
| `flushed` | 1 when the file ends with a complete footer. |
| `kernels` | Kernel records read for this PID, including ones past a cap. |
| `dropped` | CUPTI dropped-record count from the footer. NULL when the footer is missing, which is not zero dropped. |
| `anchors` | Calibration anchors read for this PID. |

## Processes and per-PID files

The wrapper creates one directory per run, `<tmp>/gpu/`, mode 0700, and
passes it as `SENSORIUM_GPU_WITNESS_DIR`. Each process the library loads
into writes its own files:

- `gpu.<pid>.bin`: header, records, anchors, footer.
- `gpu.<pid>.maps`: the process tree edges the injector saw (`pid`,
  `ppid`, start time), written at load.

Attach includes a PID when it is the recorded process or a descendant of
it through the recorded `ppid` edges. Python child processes that
`children.py` merges into the parent trace are descendants and are
included, with their own `pid` on every row. A file that cannot be tied to
the run is listed in `gpu_procs` with `role = unattributed` and left out
of every sum. A loaded process with no CUDA activity gets a `gpu_procs`
row with `cuda_initialized = 0`; it is not reported as a process with zero
kernels unless it initialized CUDA.

`CUDA_INJECTION64_PATH` and the `SENSORIUM_GPU_WITNESS_*` variables are
removed from the environment the trace stores, the same way `plan_witness`
pops `SENSORIUM_OS_WITNESS_INNER` and `SENSORIUM_OS_WITNESS_RUN_FILE`
before `boot._write_run_meta` stores `env`. A user's own pre-existing
`CUDA_INJECTION64_PATH` is not overwritten: the probe reports `blocked`
and says another injection library is already configured.

If `--witness` and `--gpu-witness` are both passed, one wrapper does both:
it starts strace (or bpftrace) around the inner `sensorium run`, and sets
the injection variables in that child's environment. Two nested wrappers
would each wait for the run file; one wrapper avoids that.

## Caps, overflow, dropped records

`gpu_events_overflow` counts GPU records that were read but not stored as
part of any aggregate row: records whose new key arrived after `max_keys`
(default 512) distinct keys for that PID. Their durations still count in
`gpu_summary` totals, and `gpu_witness_limits.overflow_ns` records how
much device time those records carried, so a capped table never shrinks
the totals silently. The counter is required when `gpu_witness` is true,
including when it is 0.

`gpu_witness_limits` (optional, written on a recorded witness):
`max_keys`, `max_key_bytes` (240, same as `MAX_KEY_BYTES`), `max_gaps`,
`max_file_bytes` (default 1 GiB per PID file), `buffer_bytes` (default
8 MiB), `hit` (list of cap names reached), `keys_recorded`, `records`,
`overflow_ns`, `stream_collapsed`, `bytes_unread`, `unparsed`, `raw_kept`
(bool).

- `bytes_unread` counts bytes past `max_file_bytes`. Unlike overflow, the
  records in them are unknown, so `gpu_summary.complete` is false.
- `unparsed` counts records of a kind or layout the reader does not know.
- CUPTI dropped records are not overflow. They are records CUPTI never
  wrote. They are summed from the footers into `gpu_summary.dropped`. If
  any footer is missing, `gpu_summary.dropped` is null and
  `gpu_events_detail` says the dropped count is unknown.

`truncated_count` stays the capture-clip count. It does not include GPU
loss.

Raw records are not stored in SQLite by default. `--gpu-witness-keep-raw`
copies the per-PID files next to the trace as
`<trace root>/gpu-raw/<run_id>/gpu.<pid>.bin`, mode 0600, and sets
`gpu_witness_limits.raw_kept`. `gc` must then remove that directory with
the trace.

## Clocks

`events.ts_ns` is monotonic nanoseconds (`time.monotonic_ns()` in the
Python recorder; `TRACE-FORMAT.md` section 3). CUPTI timestamps are on
`CLOCK_REALTIME`. The injector therefore writes an anchor record:

```
anchor: mono_before_ns, cupti_ns, realtime_ns, mono_after_ns
```

taken as `CLOCK_MONOTONIC`, `cuptiGetTimestamp()`, `CLOCK_REALTIME`,
`CLOCK_MONOTONIC` in that order. The anchor is written at library load, at
CUDA initialization, every 10 s while records are flowing, and at flush.
The conversion for a CUPTI time `t` uses the nearest anchors on each side
and interpolates linearly, which absorbs NTP slew of `CLOCK_REALTIME`.
The converted value is `t - cupti_anchor + (mono_before + mono_after) / 2`.

`gpu_clock` (meta, written on a recorded witness) holds: `cupti_clock`
(`"realtime"`), `trace_clock` (`"monotonic"`), `anchors` (count),
`max_anchor_span_ns` (largest `mono_after - mono_before`, the sampling
uncertainty), `max_realtime_delta_ns` (largest `|cupti - realtime|` at an
anchor), `method` (`"anchor-interpolation"`).

Alignment of a GPU record with a program event is **by clock, never by
order**, the wording `MODEL-TRACES.md` section 7 uses. It is only valid
within the same process, because `CLOCK_MONOTONIC` is system-wide on Linux
but `events.ts_ns` of a child merged into the parent trace must be checked
for the same clock before comparing. Stage 1 stores converted times and
does not write links from GPU rows to `events.id`. A later reader can
compute "kernel K ran during frame F" and must label it `by clock`.

Anchor quality gate: if a PID has GPU records but no anchor, its times
cannot be converted. Its `gpu_events` rows are stored with
`first_ts_ns = last_ts_ns = -1` (a sentinel meaning unaligned, never a
time), it is left out of gap computation and of `gpu_summary` span and
idle figures, and `gpu_events_detail` says its times are unaligned.

## What counts as GPU active time

- Active: `kernel`, `memcpy`, `memset`. Concurrent and graph-launched
  kernels are included.
- Not active: `sync` (host-side waits; stream `4294967295` means no
  stream), `api` (CPU-side CUDA runtime and driver calls), `overhead`.

`gpu_summary` (meta, written on a recorded witness):

| Field | Meaning |
|---|---|
| `complete` | false when any included PID file lacks a footer or was cut by `max_file_bytes`. |
| `span_start_ts_ns`, `span_end_ts_ns` | First GPU operation start to last GPU operation end, converted clock, over included PIDs. |
| `span_ns` | `span_end - span_start`. |
| `active_union_ns` | Length of the union of active intervals across streams, per device, summed over devices. Overlap is counted once. |
| `active_sum_ns` | Sum of active durations, overlap counted as many times as it happened. |
| `idle_ns` | `span_ns - active_union_ns`, per the same device basis. |
| `overlap_factor` | `active_sum_ns / active_union_ns`. |
| `kernels`, `graph_kernels` | Counts. `graph_kernels / kernels` is the graph share. |
| `memcpy_bytes` | Object keyed by `copy_kind`. |
| `memcpy_ns` | Object keyed by `copy_kind`. |
| `sync_host_ns` | Sum of host-side synchronization durations. Never added to active time. |
| `gap_histogram` | Gap counts in buckets: <10 us, 10-100 us, 100 us-1 ms, 1-10 ms, >=10 ms. |
| `dropped` | CUPTI dropped records, or null when unknown. |
| `pids_included` | PIDs summed. |

Per-cycle analysis is a reader feature over raw records, not a stored
summary. Stage 1 stores the top gaps.

## Names

Kernel names are demangled at attach with `abi::__cxa_demangle` from
`libstdc++` through `ctypes`, falling back to `c++filt` when it is on
`PATH`, falling back to the mangled name. `name_mangled` is always kept.
`gpu_witness_limits.demangler` records which one ran (`cxxabi`, `c++filt`,
or `none`). A name that does not start with `_Z` is stored as is.
Template arguments stay in the demangled name (`xt::gate_up_tma<2048>`),
because they distinguish kernels.

## Status

`gpu_events_status` is `recorded`, `pending`, `unavailable`, or `blocked`.
`gpu_events_backend` is `cupti` or null. `gpu_events_detail` is the
sentence `info` prints after the status.

| Status | When |
|---|---|
| `pending` | Written by the inner process at finalize, before the wrapper attaches. A trace left `pending` means attachment did not happen. Not zero kernels. |
| `unavailable` | Not Linux x86-64; no CUPTI library or headers found; no C compiler found. |
| `blocked` | The injector could not be built or loaded; another `CUDA_INJECTION64_PATH` is set; the run directory has no `gpu.<pid>.bin` although the target ran (the library was never loaded, for example a setuid binary or a static executable); every included PID file lacks a footer and holds no records. One `blocked` status covers both "CUDA never initialized" and "the injector failed to load". Stage 1 does not set `LD_PRELOAD`. |
| `recorded` | At least one included PID file was read. Zero kernels with a complete footer is a measured zero: the process ran and did no GPU work that CUPTI reported. |

A target killed by `SIGKILL` runs no `atexit` handler. Its file has no
footer. If it holds records, status is `recorded` with
`gpu_summary.complete = false`, and the detail says records still buffered
at the kill are missing and the count is unknown. If it holds none, status
is `blocked`.

Detail sentences follow `_not_zero` in `os_witness.py`: "<reason> The run
was recorded without GPU events. Nothing was witnessed, and this is not
zero kernels."

A process that never initializes CUDA does not load
`CUDA_INJECTION64_PATH`. For a target that never touched CUDA, no file is
indistinguishable from "not loaded". Stage 1 writes the `loaded` marker
only from processes that load the library, and reports `blocked` with the
sentence "no process in this run loaded the GPU witness; either CUDA was
never initialized or the library could not be loaded".

## What a row is not

Stage 1 stores no kernel arguments, no memory contents, no pointer values,
and no hardware performance counters (those are what
`RmProfilingAdminOnly` restricts). It does not attribute a kernel to a
Python or C frame. It does not measure GPU utilization from the driver;
active time is computed from CUPTI activity intervals only.
