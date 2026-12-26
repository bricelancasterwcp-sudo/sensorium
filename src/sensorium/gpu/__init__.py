"""GPU witness: CUPTI injection library, on-disk records, and the builder.

Phase 1 ships the injector sources, the binary decoder, clock conversion
and demangling. CLI flags and trace attach are later phases. The trace
contract is ``docs/trace-format/GPU-EVENTS.md``. The on-disk layout is
``c/gpu_witness/FORMAT.md``.
"""
