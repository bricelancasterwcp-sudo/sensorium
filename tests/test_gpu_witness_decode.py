"""GPU witness binary decoder, clocks, and demangling. No GPU, no CUPTI."""
from sensorium.gpu.clock import UNALIGNED, convert_interval, convert_timestamp
from sensorium.gpu.demangle import demangle
from sensorium.gpu.format import (
    FOOTER_FINAL, FOOTER_SNAPSHOT, MAGIC, NO_STREAM, REC_KERNEL, VERSION,
    AnchorRecord, FileHeader, FooterRecord, KernelRecord, MemcpyRecord,
    MemsetRecord, SyncRecord, decode_bytes, pack_anchor, pack_file_header,
    pack_footer, pack_kernel, pack_memcpy, pack_memset, pack_name, pack_prefix,
    pack_sync, write_records,
)


def _header(**extra):
    fields = dict(
        version=VERSION, pid=4242, ppid=4200, layout_id=2,
        cupti_api_version=26, buffer_bytes=8 * 1024 * 1024,
        kernel_layout=11, memcpy_layout=6, memset_layout=4, sync_layout=0,
        exe="engine",
    )
    fields.update(extra)
    return FileHeader(**fields)


def _kernel(**extra):
    fields = dict(
        device=0, stream=7, correlation=11, graph_id=0, graph_node_id=0,
        start=1000, end=1600, name_index=1, grid=(128, 1, 1),
        block=(256, 1, 1), registers=32, static_shared=0, dynamic_shared=0,
    )
    fields.update(extra)
    return KernelRecord(**fields)


def _anchor(cupti, mono, span=20, realtime=None):
    return AnchorRecord(
        mono_before_ns=mono, cupti_ns=cupti,
        realtime_ns=cupti if realtime is None else realtime,
        mono_after_ns=mono + span,
    )


def test_decode_kernels_memcpy_memset_sync_anchors_and_final_footer(tmp_path):
    header = _header()
    records = [
        pack_anchor(_anchor(10_000, 50_000)),
        pack_name(1, "_Z7vec_addPKfS0_Pfi"),
        pack_kernel(_kernel()),
        pack_kernel(_kernel(graph_id=9, graph_node_id=3, correlation=12,
                            start=2000, end=2500)),
        pack_memcpy(MemcpyRecord(0, 7, 13, 0, 3000, 3400, 4096, 1)),
        pack_memcpy(MemcpyRecord(0, 7, 14, 9, 3500, 3600, 128, 2)),
        pack_memset(MemsetRecord(0, 7, 15, 0, 3700, 3800, 256)),
        pack_sync(SyncRecord(1, NO_STREAM, 16, 3900, 4000)),
        pack_anchor(_anchor(20_000, 60_000)),
        pack_footer(FooterRecord(FOOTER_FINAL, 6, 0, 1)),
    ]
    path = tmp_path / "gpu.4242.bin"
    write_records(path, header, records)
    got = decode_bytes(path.read_bytes())
    assert path.read_bytes()[:4] == MAGIC
    assert got.header.pid == 4242 and got.header.ppid == 4200
    assert got.header.layout_id == 2
    assert got.header.kernel_layout == 11 and got.header.memcpy_layout == 6
    assert got.header.exe == "engine"
    assert got.names[1] == "_Z7vec_addPKfS0_Pfi"
    assert len(got.kernels) == 2
    assert got.kernels[0].name_mangled == "_Z7vec_addPKfS0_Pfi"
    assert got.kernels[0].grid == (128, 1, 1)
    assert got.kernels[0].block == (256, 1, 1)
    assert got.kernels[0].registers == 32
    assert got.kernels[1].graph_id == 9 and got.kernels[1].graph_node_id == 3
    assert len(got.memcpys) == 2 and got.memcpys[0].bytes == 4096
    assert got.memcpys[0].copy_kind == 1 and got.memcpys[1].graph_id == 9
    assert len(got.memsets) == 1 and got.memsets[0].bytes == 256
    assert len(got.syncs) == 1 and got.syncs[0].stream == NO_STREAM
    assert len(got.anchors) == 2
    assert got.complete is True
    assert got.dropped == 0
    assert got.unparsed == 0


def test_unknown_layout_counts_activity_as_unparsed_and_keeps_anchors():
    header = _header(layout_id=99)
    blob = pack_file_header(header)
    blob += pack_anchor(_anchor(1, 2))
    blob += pack_name(1, "k")
    blob += pack_kernel(_kernel())
    blob += pack_memcpy(MemcpyRecord(0, 1, 1, 0, 1, 2, 8, 1))
    blob += pack_footer(FooterRecord(FOOTER_FINAL, 2, 4, 1))
    got = decode_bytes(blob)
    assert got.header.layout_id == 99
    assert got.kernels == [] and got.memcpys == []
    assert got.unparsed == 2
    assert len(got.anchors) == 1
    assert got.names[1] == "k"
    assert got.complete is True
    assert got.dropped == 4


def test_unknown_record_kind_is_unparsed_and_skipped_by_size():
    header = _header()
    blob = pack_file_header(header)
    blob += pack_prefix(77, b"\x00\x01\x02\x03")
    blob += pack_kernel(_kernel())
    blob += pack_footer(FooterRecord(FOOTER_FINAL, 1, 0, 1))
    got = decode_bytes(blob)
    assert got.unparsed == 1
    assert len(got.kernels) == 1
    assert got.complete is True


def test_missing_footer_is_incomplete_and_dropped_unknown():
    header = _header()
    blob = pack_file_header(header) + pack_kernel(_kernel())
    got = decode_bytes(blob)
    assert len(got.kernels) == 1
    assert got.complete is False
    assert got.dropped is None
    assert got.footers == []


def test_truncated_footer_is_incomplete_and_dropped_unknown():
    header = _header()
    footer = pack_footer(FooterRecord(FOOTER_FINAL, 1, 7, 1))
    blob = pack_file_header(header) + pack_kernel(_kernel()) + footer[:-3]
    got = decode_bytes(blob)
    assert len(got.kernels) == 1
    assert got.complete is False
    assert got.dropped is None
    assert got.truncated is True


def test_snapshot_footer_is_not_complete_and_later_records_still_count():
    header = _header()
    blob = pack_file_header(header)
    blob += pack_kernel(_kernel(correlation=1))
    blob += pack_footer(FooterRecord(FOOTER_SNAPSHOT, 1, 0, 1))
    blob += pack_kernel(_kernel(correlation=2, start=5000, end=5100))
    got = decode_bytes(blob)
    assert [k.correlation for k in got.kernels] == [1, 2]
    assert got.complete is False
    assert got.dropped is None


def test_final_footer_then_more_records_is_incomplete():
    header = _header()
    blob = pack_file_header(header)
    blob += pack_footer(FooterRecord(FOOTER_FINAL, 0, 0, 1))
    blob += pack_kernel(_kernel())
    got = decode_bytes(blob)
    assert len(got.kernels) == 1
    assert got.complete is False
    assert got.dropped is None


def test_dropped_count_comes_from_the_final_footer():
    header = _header()
    blob = pack_file_header(header)
    blob += pack_footer(FooterRecord(FOOTER_FINAL, 0, 17, 1))
    got = decode_bytes(blob)
    assert got.complete is True
    assert got.dropped == 17
    assert got.kernels == []


def test_clock_interpolation_between_two_anchors_absorbs_slew():
    # 1000 CUPTI ns map to 1000 mono ns at the first anchor, then realtime
    # slew makes the second 1000 CUPTI ns cover 1100 mono ns.
    a = _anchor(cupti=1000, mono=5000, span=0)
    b = _anchor(cupti=2000, mono=6100, span=0)
    assert convert_timestamp(1000, [a, b]) == 5000
    assert convert_timestamp(2000, [a, b]) == 6100
    assert convert_timestamp(1500, [a, b]) == 5550
    # Single-anchor formula: t - cupti + mono
    assert convert_timestamp(1600, [a]) == 5600
    start, end = convert_interval(1200, 1800, [a, b])
    assert (start, end) == (5220, 5880)


def test_no_anchors_leaves_times_unaligned():
    assert convert_timestamp(100, []) is None
    assert convert_interval(1, 2, []) == (UNALIGNED, UNALIGNED)


def test_demangle_vec_add_keeps_the_mangled_name():
    mangled = "_Z7vec_addPKfS0_Pfi"
    got = demangle(mangled)
    assert got.name_mangled == mangled
    assert got.name == "vec_add(float const*, float const*, float*, int)"
    assert got.demangler in ("cxxabi", "c++filt")
    plain = demangle("vec_add")
    assert plain.name == "vec_add" and plain.name_mangled == "vec_add"


def test_kernel_payload_size_matches_format_md():
    rec = pack_kernel(_kernel())
    # prefix 4 + payload 80
    assert len(rec) == 84
    memcpy = pack_memcpy(MemcpyRecord(0, 0, 0, 0, 0, 0, 0, 1))
    assert len(memcpy) == 45
    memset = pack_memset(MemsetRecord(0, 0, 0, 0, 0, 0, 0))
    assert len(memset) == 44
    sync = pack_sync(SyncRecord(1, 0, 0, 0, 0))
    assert len(sync) == 32
    # silence unused import if a future edit drops the constant
    assert REC_KERNEL == 3
