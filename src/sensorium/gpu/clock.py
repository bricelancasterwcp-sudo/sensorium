"""Map CUPTI timestamps onto CLOCK_MONOTONIC using calibration anchors.

CUPTI timestamps follow CLOCK_REALTIME. The injector writes anchors of
``(CLOCK_MONOTONIC, cuptiGetTimestamp(), CLOCK_REALTIME, CLOCK_MONOTONIC)``.
Conversion uses the nearest anchors on each side and interpolates
linearly, so NTP slew of CLOCK_REALTIME is absorbed. Alignment with
program events is by clock, never by order.

A PID with GPU records and no anchors cannot be converted: callers store
the sentinel ``-1`` rather than a guessed time.
"""
from __future__ import annotations

from sensorium.gpu.format import AnchorRecord

UNALIGNED = -1


def convert_timestamp(cupti_ns: int, anchors: list[AnchorRecord]) -> int | None:
    """Monotonic nanoseconds for one CUPTI timestamp, or None if unaligned."""
    if not anchors:
        return None
    points = sorted(
        ((a.cupti_ns, a.mono_ns) for a in anchors),
        key=lambda p: p[0],
    )
    if cupti_ns <= points[0][0]:
        cupti_a, mono_a = points[0]
        return cupti_ns - cupti_a + mono_a
    if cupti_ns >= points[-1][0]:
        cupti_a, mono_a = points[-1]
        return cupti_ns - cupti_a + mono_a
    lo = 0
    hi = len(points) - 1
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if points[mid][0] <= cupti_ns:
            lo = mid
        else:
            hi = mid
    cupti_a, mono_a = points[lo]
    cupti_b, mono_b = points[hi]
    span = cupti_b - cupti_a
    if span <= 0:
        return cupti_ns - cupti_a + mono_a
    # Linear interpolation between the two converted anchors.
    frac_num = cupti_ns - cupti_a
    return mono_a + (mono_b - mono_a) * frac_num // span


def convert_interval(start: int, end: int, anchors: list[AnchorRecord]
                     ) -> tuple[int, int]:
    """Converted ``(start, end)``, or ``(UNALIGNED, UNALIGNED)``."""
    a = convert_timestamp(start, anchors)
    b = convert_timestamp(end, anchors)
    if a is None or b is None:
        return UNALIGNED, UNALIGNED
    return a, b


def anchor_quality(anchors: list[AnchorRecord]) -> dict:
    """``gpu_clock`` fields derived from the anchors of one PID."""
    if not anchors:
        return {
            "cupti_clock": "realtime",
            "trace_clock": "monotonic",
            "anchors": 0,
            "max_anchor_span_ns": 0,
            "max_realtime_delta_ns": 0,
            "method": "anchor-interpolation",
        }
    max_span = max(a.mono_after_ns - a.mono_before_ns for a in anchors)
    max_delta = max(abs(a.cupti_ns - a.realtime_ns) for a in anchors)
    return {
        "cupti_clock": "realtime",
        "trace_clock": "monotonic",
        "anchors": len(anchors),
        "max_anchor_span_ns": max_span,
        "max_realtime_delta_ns": max_delta,
        "method": "anchor-interpolation",
    }
