# OS events (`os_events_schema` 1)

Optional table on a format-4 program trace. It is not part of `db.SCHEMA`.
Created only when a witness finishes with status `recorded`. Absence of the
table means it was not written, the same rule as the `strings` table.
`TRACE_FORMAT` stays 4. Format 5 stays the model-trace number.

`db.OS_EVENTS_SCHEMA` is 1. `db.open_trace` refuses a higher integer, and
refuses a value that is not an integer. A bool is not an integer here.
Absence of `os_events_schema` is an ordinary format-4 trace.

## When the keys are required

`capabilities.os_witness` is a witness capability. When it is true, a
finalized trace must carry:

`os_events_schema`, `os_events_status`, `os_events_backend`,
`os_events_overflow`, `os_events_detail`.

A missing key is a `TraceFormatError`, not a zero. When the capability is
false or absent, those keys are not required.

The Python recorder writes `os_witness: false` unless `sensorium run
--witness` was passed. The historical `CAPABILITIES` fill-in (a trace with
no `capabilities` key) does not include the key, and `info` stays silent.
Rust, TypeScript, and C traces omit it. Stage 1 does not wrap those
recorders.

`info` prints `not witnessed` for a false declaration, and it does not
print `0 aggregate(s)`. Status `unavailable`, `blocked`, or `pending` is
also not a measured zero: the detail says nothing was witnessed. Status
`recorded` with an empty table is a measured zero (the witness ran and
kept nothing).

## Table

```sql
CREATE TABLE os_events (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  key TEXT NOT NULL,
  count INTEGER NOT NULL,
  first_event_id INTEGER NOT NULL,
  last_event_id INTEGER NOT NULL,
  inferred INTEGER NOT NULL,
  truncated INTEGER NOT NULL
);
```

| Column | Meaning |
|---|---|
| `kind` | `exec`, `connect`, `file`, or `priv`. |
| `key` | Canonical JSON of the aggregate key. Sorted keys, no extra whitespace. |
| `count` | How many kept observations collapsed into this row. |
| `first_event_id`, `last_event_id` | Witness observation ids, in log order. These are not `events.id`. |
| `inferred` | 1 when the identity was guessed: a relative path, a path relative to a directory fd other than `AT_FDCWD`, or a `capset` whose bits were not decoded. |
| `truncated` | 1 when the stored key was cut to the key-byte cap, or the syscall text itself was cut. |

## Caps

`os_events_overflow` counts observations that were not stored: a new key
past `max_keys` (256), plus lines left unread past `max_log_bytes` (4 MiB).
Unread lines are an upper bound, because a leftover line is not always a
watched call. The counter is required when `os_witness` is true, including
when it is 0, so a missing counter is a refusal and not a silent zero.

`os_witness_limits` (`max_keys`, `max_key_bytes`, `max_log_bytes`, `hit`,
`keys_recorded`, `observations`, `unparsed`, `lines_unread`) is written on
a recorded witness and is optional. Absence is not read as a cap that was
not hit. `unparsed` counts lines that named a watched call whose path or
address could not be read. Those are not added to `os_events_overflow`.
`truncated_count` stays the capture-clip count. It does not include
OS-event loss.

## Status

`os_events_status` is `recorded`, `pending`, `unavailable`, or `blocked`.
`os_events_backend` is `strace`, `bpftrace`, or null. `os_events_detail`
is the sentence `info` prints after the status. `pending` means the parent
had not attached aggregates yet (strace closes its log when the traced
process exits). A trace left in `pending` is not zero events.

## What a row is not

Stage 1 stores no argv, no file contents, and no payload bytes. Unix-domain
connects and opens that miss the watch list are dropped on purpose and are
not overflow. The watch list is `watched()` in
`src/sensorium/record/os_witness_parse.py`. The launch exec of the
sensorium process itself is not an aggregate. The recorder's own `git`
lookup can appear, including PATH entries that were not executable.
