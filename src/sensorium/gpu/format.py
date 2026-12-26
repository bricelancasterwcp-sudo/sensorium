"""On-disk GPU witness records. Version 1. Little-endian.

The injector (``c/gpu_witness/sensorium_gpu_witness.c``) and this module
are the two sides of one layout. Change either only together with
``c/gpu_witness/FORMAT.md``.

A missing or truncated footer is ``complete=False`` and ``dropped=None``.
That is not zero kernels and not zero dropped records. An unknown layout
id or record kind is counted as ``unparsed``; the reader does not guess
the fields.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = b"SGWU"
VERSION = 1
KNOWN_LAYOUTS = frozenset({1, 2, 3, 4})

REC_NAME = 2
REC_KERNEL = 3
REC_MEMCPY = 4
REC_MEMSET = 5
REC_SYNC = 6
REC_API = 7
REC_OVERHEAD = 8
REC_ANCHOR = 9
REC_FOOTER = 10

FOOTER_SNAPSHOT = 0
FOOTER_FINAL = 1

NO_STREAM = 4294967295

COPY_KIND_NAMES = {
    0: "other",
    1: "HtoD",
    2: "DtoH",
    3: "other",
    4: "other",
    5: "other",
    6: "other",
    7: "other",
    8: "DtoD",
    9: "HtoH",
    10: "PtoP",
}

_FILE_HEAD = struct.Struct("<4sIIIIIIHHHHH")  # through exe_len; exe follows
_PREFIX = struct.Struct("<BBH")
_NAME_HEAD = struct.Struct("<IH")
_KERNEL = struct.Struct("<IIIIQQQI6iHHII")
_MEMCPY = struct.Struct("<IIIIQQQB")
_MEMSET = struct.Struct("<IIIIQQQ")
_SYNC = struct.Struct("<IIIQQ")
_API = struct.Struct("<BBHIIIQQ")
_OVERHEAD = struct.Struct("<IQQ")
_ANCHOR = struct.Struct("<QQQQ")
_FOOTER = struct.Struct("<B7xQQQ")

# Payload sizes (prefix excluded), matching FORMAT.md.
KERNEL_PAYLOAD = _KERNEL.size
MEMCPY_PAYLOAD = _MEMCPY.size
MEMSET_PAYLOAD = _MEMSET.size
SYNC_PAYLOAD = _SYNC.size
API_PAYLOAD = _API.size
OVERHEAD_PAYLOAD = _OVERHEAD.size
ANCHOR_PAYLOAD = _ANCHOR.size
FOOTER_PAYLOAD = _FOOTER.size


class FormatError(ValueError):
    """The file is not a version-1 GPU witness record file."""


@dataclass(frozen=True)
class FileHeader:
    version: int
    pid: int
    ppid: int
    layout_id: int
    cupti_api_version: int
    buffer_bytes: int
    kernel_layout: int
    memcpy_layout: int
    memset_layout: int
    sync_layout: int
    exe: str


@dataclass(frozen=True)
class NameRecord:
    index: int
    name: str


@dataclass(frozen=True)
class KernelRecord:
    device: int
    stream: int
    correlation: int
    graph_id: int
    graph_node_id: int
    start: int
    end: int
    name_index: int
    grid: tuple[int, int, int]
    block: tuple[int, int, int]
    registers: int
    static_shared: int
    dynamic_shared: int
    name_mangled: str = ""


@dataclass(frozen=True)
class MemcpyRecord:
    device: int
    stream: int
    correlation: int
    graph_id: int
    start: int
    end: int
    bytes: int
    copy_kind: int


@dataclass(frozen=True)
class MemsetRecord:
    device: int
    stream: int
    correlation: int
    graph_id: int
    start: int
    end: int
    bytes: int


@dataclass(frozen=True)
class SyncRecord:
    sync_type: int
    stream: int
    correlation: int
    start: int
    end: int


@dataclass(frozen=True)
class ApiRecord:
    domain: int
    cbid: int
    correlation: int
    thread: int
    start: int
    end: int


@dataclass(frozen=True)
class OverheadRecord:
    kind: int
    start: int
    end: int


@dataclass(frozen=True)
class AnchorRecord:
    mono_before_ns: int
    cupti_ns: int
    realtime_ns: int
    mono_after_ns: int

    @property
    def mono_ns(self) -> int:
        return (self.mono_before_ns + self.mono_after_ns) // 2


@dataclass(frozen=True)
class FooterRecord:
    kind: int
    records: int
    dropped: int
    flushes: int

    @property
    def final(self) -> bool:
        return self.kind == FOOTER_FINAL


@dataclass
class DecodeResult:
    header: FileHeader
    names: dict[int, str] = field(default_factory=dict)
    kernels: list[KernelRecord] = field(default_factory=list)
    memcpys: list[MemcpyRecord] = field(default_factory=list)
    memsets: list[MemsetRecord] = field(default_factory=list)
    syncs: list[SyncRecord] = field(default_factory=list)
    apis: list[ApiRecord] = field(default_factory=list)
    overheads: list[OverheadRecord] = field(default_factory=list)
    anchors: list[AnchorRecord] = field(default_factory=list)
    footers: list[FooterRecord] = field(default_factory=list)
    unparsed: int = 0
    bytes_unread: int = 0
    complete: bool = False
    dropped: int | None = None
    truncated: bool = False

    @property
    def kernels_count(self) -> int:
        return len(self.kernels)


def copy_kind_name(kind: int) -> str:
    return COPY_KIND_NAMES.get(kind, "other")


def pack_prefix(kind: int, payload: bytes, flags: int = 0) -> bytes:
    size = _PREFIX.size + len(payload)
    if size > 0xFFFF:
        raise ValueError("record larger than u16 size")
    return _PREFIX.pack(kind, flags, size) + payload


def pack_file_header(header: FileHeader) -> bytes:
    exe = header.exe.encode("utf-8")
    if len(exe) > 0xFFFF:
        raise ValueError("exe basename longer than u16")
    return _FILE_HEAD.pack(
        MAGIC, header.version, header.pid, header.ppid, header.layout_id,
        header.cupti_api_version, header.buffer_bytes, header.kernel_layout,
        header.memcpy_layout, header.memset_layout, header.sync_layout,
        len(exe),
    ) + exe


def pack_name(index: int, name: str) -> bytes:
    raw = name.encode("utf-8")
    return pack_prefix(REC_NAME, _NAME_HEAD.pack(index, len(raw)) + raw)


def pack_kernel(rec: KernelRecord) -> bytes:
    gx, gy, gz = rec.grid
    bx, by, bz = rec.block
    payload = _KERNEL.pack(
        rec.device, rec.stream, rec.correlation, rec.graph_id,
        rec.graph_node_id, rec.start, rec.end, rec.name_index,
        gx, gy, gz, bx, by, bz, rec.registers, 0,
        rec.static_shared, rec.dynamic_shared,
    )
    return pack_prefix(REC_KERNEL, payload)


def pack_memcpy(rec: MemcpyRecord) -> bytes:
    payload = _MEMCPY.pack(
        rec.device, rec.stream, rec.correlation, rec.graph_id,
        rec.start, rec.end, rec.bytes, rec.copy_kind,
    )
    return pack_prefix(REC_MEMCPY, payload)


def pack_memset(rec: MemsetRecord) -> bytes:
    payload = _MEMSET.pack(
        rec.device, rec.stream, rec.correlation, rec.graph_id,
        rec.start, rec.end, rec.bytes,
    )
    return pack_prefix(REC_MEMSET, payload)


def pack_sync(rec: SyncRecord) -> bytes:
    payload = _SYNC.pack(
        rec.sync_type, rec.stream, rec.correlation, rec.start, rec.end,
    )
    return pack_prefix(REC_SYNC, payload)


def pack_api(rec: ApiRecord) -> bytes:
    payload = _API.pack(
        rec.domain, 0, 0, rec.cbid, rec.correlation, rec.thread,
        rec.start, rec.end,
    )
    return pack_prefix(REC_API, payload)


def pack_overhead(rec: OverheadRecord) -> bytes:
    payload = _OVERHEAD.pack(rec.kind, rec.start, rec.end)
    return pack_prefix(REC_OVERHEAD, payload)


def pack_anchor(rec: AnchorRecord) -> bytes:
    payload = _ANCHOR.pack(
        rec.mono_before_ns, rec.cupti_ns, rec.realtime_ns, rec.mono_after_ns,
    )
    return pack_prefix(REC_ANCHOR, payload)


def pack_footer(rec: FooterRecord) -> bytes:
    payload = _FOOTER.pack(rec.kind, rec.records, rec.dropped, rec.flushes)
    return pack_prefix(REC_FOOTER, payload)


def write_records(path, header: FileHeader, records: list[bytes]) -> None:
    blob = pack_file_header(header) + b"".join(records)
    Path(path).write_bytes(blob)


def _parse_header(data: bytes) -> tuple[FileHeader, int]:
    if len(data) < _FILE_HEAD.size:
        raise FormatError("file shorter than a GPU witness header")
    (magic, version, pid, ppid, layout_id, cupti, buf, klay, mlay,
     slay, ylay, exe_len) = _FILE_HEAD.unpack_from(data, 0)
    if magic != MAGIC:
        raise FormatError("not a GPU witness file (magic is not SGWU)")
    if version != VERSION:
        raise FormatError(f"GPU witness format {version}, reader knows {VERSION}")
    end = _FILE_HEAD.size + exe_len
    if end > len(data):
        raise FormatError("truncated exe basename in GPU witness header")
    exe = data[_FILE_HEAD.size:end].decode("utf-8", "replace")
    header = FileHeader(
        version=version, pid=pid, ppid=ppid, layout_id=layout_id,
        cupti_api_version=cupti, buffer_bytes=buf, kernel_layout=klay,
        memcpy_layout=mlay, memset_layout=slay, sync_layout=ylay, exe=exe,
    )
    return header, end


def decode_bytes(data: bytes, max_file_bytes: int | None = None) -> DecodeResult:
    """Decode one ``gpu.<pid>.bin``.

    ``max_file_bytes`` caps how much of the file is read. Bytes past the
    cap are ``bytes_unread`` and ``complete`` is false.
    """
    unread = 0
    if max_file_bytes is not None and len(data) > max_file_bytes:
        unread = len(data) - max_file_bytes
        data = data[:max_file_bytes]
    header, offset = _parse_header(data)
    result = DecodeResult(header=header, bytes_unread=unread)
    layout_known = header.layout_id in KNOWN_LAYOUTS
    last_footer_at = None
    i = offset
    n = len(data)
    while i < n:
        if i + _PREFIX.size > n:
            result.truncated = True
            break
        kind, _flags, size = _PREFIX.unpack_from(data, i)
        if size < _PREFIX.size or i + size > n:
            result.truncated = True
            break
        payload = data[i + _PREFIX.size:i + size]
        parsed = _consume(result, kind, payload, layout_known)
        if not parsed:
            result.unparsed += 1
        if kind == REC_FOOTER and parsed:
            last_footer_at = i + size
        i += size

    if unread:
        result.complete = False
        result.dropped = None
        return result

    final = bool(result.footers) and result.footers[-1].final
    trailing = last_footer_at is not None and last_footer_at < i
    if final and not trailing and not result.truncated:
        result.complete = True
        result.dropped = result.footers[-1].dropped
    else:
        result.complete = False
        result.dropped = None
    return result


def decode_file(path, max_file_bytes: int | None = None) -> DecodeResult:
    data = Path(path).read_bytes()
    return decode_bytes(data, max_file_bytes=max_file_bytes)


def _consume(result: DecodeResult, kind: int, payload: bytes,
             layout_known: bool) -> bool:
    if kind == REC_NAME:
        return _take_name(result, payload)
    if kind == REC_ANCHOR:
        return _take_anchor(result, payload)
    if kind == REC_FOOTER:
        return _take_footer(result, payload)
    if not layout_known:
        return False
    if kind == REC_KERNEL:
        return _take_kernel(result, payload)
    if kind == REC_MEMCPY:
        return _take_memcpy(result, payload)
    if kind == REC_MEMSET:
        return _take_memset(result, payload)
    if kind == REC_SYNC:
        return _take_sync(result, payload)
    if kind == REC_API:
        return _take_api(result, payload)
    if kind == REC_OVERHEAD:
        return _take_overhead(result, payload)
    return False


def _take_name(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _NAME_HEAD.size:
        return False
    index, length = _NAME_HEAD.unpack_from(payload, 0)
    if _NAME_HEAD.size + length > len(payload):
        return False
    name = payload[_NAME_HEAD.size:_NAME_HEAD.size + length].decode("utf-8", "replace")
    result.names[index] = name
    return True


def _take_kernel(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _KERNEL.size:
        return False
    (device, stream, corr, graph, node, start, end, name_index,
     gx, gy, gz, bx, by, bz, regs, _pad, static, dynamic) = _KERNEL.unpack_from(
        payload, 0)
    mangled = result.names.get(name_index, "")
    result.kernels.append(KernelRecord(
        device=device, stream=stream, correlation=corr, graph_id=graph,
        graph_node_id=node, start=start, end=end, name_index=name_index,
        grid=(gx, gy, gz), block=(bx, by, bz), registers=regs,
        static_shared=static, dynamic_shared=dynamic, name_mangled=mangled,
    ))
    return True


def _take_memcpy(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _MEMCPY.size:
        return False
    device, stream, corr, graph, start, end, nbytes, copy_kind = _MEMCPY.unpack_from(
        payload, 0)
    result.memcpys.append(MemcpyRecord(
        device=device, stream=stream, correlation=corr, graph_id=graph,
        start=start, end=end, bytes=nbytes, copy_kind=copy_kind,
    ))
    return True


def _take_memset(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _MEMSET.size:
        return False
    device, stream, corr, graph, start, end, nbytes = _MEMSET.unpack_from(payload, 0)
    result.memsets.append(MemsetRecord(
        device=device, stream=stream, correlation=corr, graph_id=graph,
        start=start, end=end, bytes=nbytes,
    ))
    return True


def _take_sync(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _SYNC.size:
        return False
    sync_type, stream, corr, start, end = _SYNC.unpack_from(payload, 0)
    result.syncs.append(SyncRecord(
        sync_type=sync_type, stream=stream, correlation=corr,
        start=start, end=end,
    ))
    return True


def _take_api(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _API.size:
        return False
    domain, _p8, _p16, cbid, corr, thread, start, end = _API.unpack_from(payload, 0)
    result.apis.append(ApiRecord(
        domain=domain, cbid=cbid, correlation=corr, thread=thread,
        start=start, end=end,
    ))
    return True


def _take_overhead(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _OVERHEAD.size:
        return False
    kind, start, end = _OVERHEAD.unpack_from(payload, 0)
    result.overheads.append(OverheadRecord(kind=kind, start=start, end=end))
    return True


def _take_anchor(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _ANCHOR.size:
        return False
    before, cupti, realtime, after = _ANCHOR.unpack_from(payload, 0)
    result.anchors.append(AnchorRecord(
        mono_before_ns=before, cupti_ns=cupti, realtime_ns=realtime,
        mono_after_ns=after,
    ))
    return True


def _take_footer(result: DecodeResult, payload: bytes) -> bool:
    if len(payload) < _FOOTER.size:
        return False
    kind, records, dropped, flushes = _FOOTER.unpack_from(payload, 0)
    result.footers.append(FooterRecord(
        kind=kind, records=records, dropped=dropped, flushes=flushes,
    ))
    return True


def read_maps(path) -> dict:
    """Parse ``gpu.<pid>.maps``. Missing keys stay absent."""
    out: dict = {}
    text = Path(path).read_text()
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in ("pid", "ppid", "start_mono_ns"):
            try:
                out[key] = int(value)
            except ValueError:
                continue
        else:
            out[key] = value
    return out
