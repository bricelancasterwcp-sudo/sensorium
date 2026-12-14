"""How `info` prints an OS witness. Absent and failed are not zeros."""
import json

from sensorium.query.caps import witness_gap
from sensorium.record.os_witness import PRINT_AGGREGATES


def os_event_lines(trace) -> list[str]:
    """Lines for `info`. Empty when this trace does not mention the witness.

    Rust, TypeScript, C, and any trace recorded before the flag existed omit
    the key. They stay silent here. A Python trace writes the key false
    unless `--witness` was passed, and that prints as not witnessed.
    """
    meta = trace.meta
    caps = meta.get("capabilities")
    if not isinstance(caps, dict) or "os_witness" not in caps:
        return []
    if not caps.get("os_witness"):
        return [(
            "os events: not witnessed (capabilities.os_witness: false). "
            "Absence of the record is not a record of absence."
        )]
    if "os_events_status" not in meta:
        return ["os events: " + witness_gap(trace, "os_witness", "os-event", "")]
    status = meta.get("os_events_status")
    backend = meta.get("os_events_backend")
    detail = meta.get("os_events_detail") or ""
    who = f" ({backend})" if backend else ""
    if status != "recorded":
        text = f"os events: {status}{who}."
        if detail:
            text = f"{text} {detail}"
        return [text]
    overflow = meta.get("os_events_overflow")
    over = overflow if isinstance(overflow, int) else 0
    schema = meta.get("os_events_schema")
    rows = trace.os_events()
    if rows is None:
        return [(
            f"os events: recorded with {backend or 'an unnamed backend'} "
            f"(schema {schema}). The os_events table is missing. "
            "Absence of the table is not zero aggregates."
        )]
    lines = [(
        f"os events: recorded with {backend or 'an unnamed backend'} "
        f"(schema {schema}). {len(rows)} aggregate(s), overflow {over}."
    )]
    if detail:
        lines.append(f"os events note: {detail}")
    limits = meta.get("os_witness_limits") or {}
    hit = limits.get("hit") or []
    if hit:
        names = ", ".join(str(item) for item in hit)
        lines.append(
            f"os events cap: {names}. overflow {over} counts observations "
            "that were not stored (a new aggregate past the key cap, or a "
            "log line past the byte cap).")
    unparsed = limits.get("unparsed") or 0
    if unparsed:
        lines.append(
            f"os events unparsed: {unparsed}. Those lines named a watched "
            "call whose address or path could not be read. They are not "
            "in the overflow count and they are not zero.")
    shown = rows[:PRINT_AGGREGATES]
    for row in shown:
        lines.append(_format_row(row))
    rest = len(rows) - len(shown)
    if rest:
        lines.append(f"  and {rest} more aggregate(s) in the trace.")
    return lines


def _format_row(row) -> str:
    flags = ""
    if row.inferred:
        flags += "  inferred"
    if row.truncated:
        flags += "  truncated"
    return (f"  {_shown(row.kind, row.key)}  count {row.count}  "
            f"first {row.first_event_id}  last {row.last_event_id}{flags}")


def _shown(kind: str, key: str) -> str:
    try:
        obj = json.loads(key)
    except json.JSONDecodeError:
        return f"{kind} {key}"
    if not isinstance(obj, dict):
        return f"{kind} {key}"
    if kind == "exec":
        return f"exec {obj.get('path', key)}"
    if kind == "connect":
        return (f"connect {obj.get('family', '?')} "
                f"{obj.get('addr', '?')}:{obj.get('port', '?')}")
    if kind == "file":
        return f"file {obj.get('path', key)}"
    if kind == "priv":
        extra = obj.get("target", obj.get("flags", obj.get("request", "")))
        call = obj.get("call", "priv")
        return f"priv {call}" + (f" {extra}" if extra else "")
    return f"{kind} {key}"
