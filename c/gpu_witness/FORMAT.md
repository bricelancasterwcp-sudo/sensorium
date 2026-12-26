# GPU witness binary format (`gpu.<pid>.bin`)

Little-endian. One file per process the CUPTI injection library loads
into. The injector (`sensorium_gpu_witness.c`) is the writer. The Python
reader is `sensorium.gpu.format`. Change either only together with this
document.

A companion text file `gpu.<pid>.maps` records the process-tree edge the
injector saw at load (`pid`, `ppid`, start time, exe basename). Attach
uses those edges; this document is the `.bin` layout.

## File header

The file starts with a fixed header, then a stream of records.

| Offset | Type | Field |
|---|---|---|
| 0 | 4 bytes | Magic `SGWU` |
| 4 | u32 | Format version `1` |
| 8 | u32 | pid |
| 12 | u32 | ppid |
| 16 | u32 | layout id (see below) |
| 20 | u32 | `CUPTI_API_VERSION` the injector was compiled against |
| 24 | u32 | Activity buffer size in bytes |
| 28 | u16 | Kernel struct version (`11` for `CUpti_ActivityKernel11`, `0` if the header only offered the unnumbered alias) |
| 30 | u16 | Memcpy struct version (`6` for `CUpti_ActivityMemcpy6`) |
| 32 | u16 | Memset struct version |
| 34 | u16 | Synchronization struct version |
| 36 | u16 | Length of the exe basename in bytes |
| 38 | bytes | Exe basename, not NUL-terminated |

Layout ids the version-1 reader knows:

| Id | Meaning |
|---|---|
| 1 | Normalized records written from the installed header's current aliases (`CUpti_ActivityKernel` and friends). |
| 2 | `CUpti_ActivityKernel11` and `CUpti_ActivityMemcpy6` (CUDA 13.1). |
| 3 | Kernel11 or newer, and `CUpti_ActivityMemcpy7`. |
| 4 | `CUpti_ActivityKernel12` or newer with Memcpy6. |

An unknown layout id is not guessed. The reader still walks records by
their `size` field, keeps names, anchors and the footer, and counts every
activity record as `unparsed`.

## Record prefix

Every record after the file header starts with:

```
u8 type, u8 flags, u16 size
```

`size` is the whole record, prefix included. A reader that does not know
`type` skips `size` bytes and counts the record as `unparsed`. `flags` is
0 in format 1.

## Record types

| Type | Name | Payload after the prefix |
|---|---|---|
| 2 | name | `u32` index, `u16` length, `length` bytes. Index 0 is unused. Names are stored once and referenced by kernel records. |
| 3 | kernel | 80-byte payload: `u32` device, `u32` stream, `u32` correlation, `u32` graph_id, `u64` graph_node_id, `u64` start, `u64` end, `u32` name index, `i32` grid x/y/z, `i32` block x/y/z, `u16` registers, `u16` pad, `u32` static shared, `u32` dynamic shared |
| 4 | memcpy | 41-byte payload: `u32` device, `u32` stream, `u32` correlation, `u32` graph_id, `u64` start, `u64` end, `u64` bytes, `u8` copy_kind |
| 5 | memset | 40-byte payload: `u32` device, `u32` stream, `u32` correlation, `u32` graph_id, `u64` start, `u64` end, `u64` bytes |
| 6 | sync | 28-byte payload: `u32` sync_type, `u32` stream, `u32` correlation, `u64` start, `u64` end. Stream `4294967295` means no stream. |
| 7 | api | 32-byte payload: `u8` domain (`1` runtime, `2` driver), `u8` pad, `u16` pad, `u32` cbid, `u32` correlation, `u32` thread, `u64` start, `u64` end |
| 8 | overhead | 20-byte payload: `u32` kind, `u64` start, `u64` end |
| 9 | anchor | 32-byte payload: `u64` mono_before_ns, `u64` cupti_ns, `u64` realtime_ns, `u64` mono_after_ns. Taken as `CLOCK_MONOTONIC`, `cuptiGetTimestamp()`, `CLOCK_REALTIME`, `CLOCK_MONOTONIC`. |
| 10 | footer | 32-byte payload: `u8` kind (`0` snapshot, `1` final), `u8` pad[7], `u64` records, `u64` dropped, `u64` flushes |

Kernel `start` and `end` are CUPTI timestamps (nanoseconds on
`CLOCK_REALTIME`). Conversion onto `CLOCK_MONOTONIC` is a reader job and
uses the anchors: nearest anchors on each side, linear interpolation,
converted value `t - cupti_anchor + (mono_before + mono_after) / 2` at a
single anchor. Alignment is by clock, never by order.

`copy_kind` is the CUPTI memcpy kind: 1 HtoD, 2 DtoH, 8 DtoD, 9 HtoH,
10 PtoP. Other values stay as the integer CUPTI wrote.

## Completion

`atexit` writes a **final** footer after
`cuptiActivityFlushAll(CUPTI_ACTIVITY_FLAG_FLUSH_FORCED)` and the dropped
count. `SIGUSR1` writes a **snapshot** footer the same way; the process
keeps running and later records are appended after that footer.

The reader consumes every valid record in the file. The file is complete
only when the last footer is final and no valid record follows it. A
missing or truncated footer means `complete = False` and `dropped = None`.
A missing footer is not zero kernels, and `dropped = None` is not zero
dropped.

A snapshot footer is not a final footer. Records after a snapshot still
count. If the file ends on a snapshot, `complete` is false.

## Caps

The injector stops appending activity records once the file would exceed
`SENSORIUM_GPU_WITNESS_MAX_FILE_BYTES` (default 1 GiB). Anchors and the
footer are still written. The reader honours `max_file_bytes` the same
way and reports `bytes_unread`.
