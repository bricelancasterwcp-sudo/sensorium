"""Parse strace and bpftrace witness logs into bounded aggregates.

Observation ids are this parser's own sequence, in log order. They are
not program event ids. No code here is copied from another project.
"""
from __future__ import annotations

import json
import re
import socket
from dataclasses import dataclass, field

# Caps. A chatty run must not grow the trace without a mark.
MAX_KEYS = 256
MAX_KEY_BYTES = 240
MAX_LOG_BYTES = 4 * 1024 * 1024
PRINT_AGGREGATES = 32

STRACE_SYSCALLS = (
    "execve", "execveat", "connect", "openat", "open",
    "setuid", "setreuid", "setresuid", "setgid", "setregid", "setresgid",
    "capset", "unshare", "ptrace",
)

# Credential files, key files, and persistence paths. Basenames are matched
# on their own so a relative open of `.netrc` still counts. `shadow` is not
# a basename: too many ordinary files use that word.
WATCHED_BASENAMES = frozenset({
    ".netrc", ".git-credentials", ".pypirc", ".npmrc", ".pgpass", ".my.cnf",
    ".bashrc", ".bash_profile", ".profile", ".zshrc", ".zprofile",
    "authorized_keys",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
})
WATCHED_SUFFIXES = (
    "/.netrc", "/.git-credentials", "/.pypirc", "/.npmrc", "/.pgpass",
    "/.my.cnf", "/.bashrc", "/.bash_profile", "/.profile", "/.zshrc",
    "/.zprofile", "/.ssh/authorized_keys", "/.docker/config.json",
    "/.kube/config", "/.aws/credentials", "/.aws/config",
    "/etc/shadow", "/etc/sudoers", "/etc/ld.so.preload", "/etc/crontab",
)
WATCHED_CONTAINS = (
    "/.ssh/id_",
    "/etc/sudoers.d/",
    "/etc/cron.d/",
    "/etc/cron.daily/",
    "/etc/cron.hourly/",
    "/etc/cron.weekly/",
    "/etc/cron.monthly/",
    "/var/spool/cron/",
    "/.config/systemd/user/",
)

_PTRACE_KEEP = frozenset({"PTRACE_ATTACH", "PTRACE_SEIZE", "PTRACE_TRACEME"})
_PREFIX = re.compile(r"^(?:(\d+)\s+)?(\d+\.\d+)\s+(.*)$")
_CALL = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(")
_HEX_BYTE = re.compile(r"^(?:0x)?([0-9a-fA-F]{2})$")


@dataclass
class Aggregate:
    kind: str
    key: str
    count: int
    first_event_id: int
    last_event_id: int
    inferred: bool
    truncated: bool


@dataclass
class ParseResult:
    rows: list[Aggregate]
    overflow: int
    observations: int
    unparsed: int
    lines_unread: int
    hit: list[str] = field(default_factory=list)
    empty_log: bool = False

    def limits(self) -> dict:
        return {
            "max_keys": MAX_KEYS,
            "max_key_bytes": MAX_KEY_BYTES,
            "max_log_bytes": MAX_LOG_BYTES,
            "hit": list(self.hit),
            "keys_recorded": len(self.rows),
            "observations": self.observations,
            "unparsed": self.unparsed,
            "lines_unread": self.lines_unread,
        }


def watched(path: str) -> bool:
    """True when `path` is on the stage-1 file list."""
    name = path.rsplit("/", 1)[-1]
    if name in WATCHED_BASENAMES or path in WATCHED_BASENAMES:
        return True
    if any(path.endswith(suffix) for suffix in WATCHED_SUFFIXES):
        return True
    return any(piece in path for piece in WATCHED_CONTAINS)



def parse_strace(text: str, *, max_keys: int = MAX_KEYS,
                 max_key_bytes: int = MAX_KEY_BYTES,
                 lines_unread: int = 0,
                 skip_first_exec: bool = True) -> ParseResult:
    """Parse `strace -f -ttt` output into bounded aggregates."""
    obs: list[_Obs] = []
    unparsed = 0
    skipped_launch = False
    next_id = 1
    for line in text.splitlines():
        if not line.strip():
            continue
        matched = _PREFIX.match(line)
        rest = matched.group(3) if matched else line.strip()
        parsed = _parse_call(rest)
        if parsed is None:
            continue
        name, args, cut = parsed
        if name in ("execve", "execveat") and skip_first_exec and not skipped_launch:
            skipped_launch = True
            continue
        built = _strace_observation(name, args, cut, max_key_bytes)
        if built is None:
            continue
        if built == "unparsed":
            unparsed += 1
            continue
        kind, key, inferred, truncated = built
        obs.append(_Obs(next_id, kind, key, inferred, truncated))
        next_id += 1
    return _finish(obs, unparsed, lines_unread, max_keys)


def parse_bpftrace(text: str, *, max_keys: int = MAX_KEYS,
                   max_key_bytes: int = MAX_KEY_BYTES,
                   lines_unread: int = 0,
                   skip_first_exec: bool = True) -> ParseResult:
    """Parse the line format `bpftrace_script` prints."""
    obs: list[_Obs] = []
    unparsed = 0
    skipped_launch = False
    next_id = 1
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("Attaching"):
            continue
        parts = line.split(" ", 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        kind_word, payload = parts[1], parts[2]
        if kind_word == "exec" and skip_first_exec and not skipped_launch:
            skipped_launch = True
            continue
        built = _bpf_observation(kind_word, payload, max_key_bytes)
        if built is None:
            continue
        if built == "unparsed":
            unparsed += 1
            continue
        kind, key, inferred, truncated = built
        obs.append(_Obs(next_id, kind, key, inferred, truncated))
        next_id += 1
    return _finish(obs, unparsed, lines_unread, max_keys)


@dataclass
class _Obs:
    id: int
    kind: str
    key: str
    inferred: bool
    truncated: bool


def _finish(obs: list[_Obs], unparsed: int, lines_unread: int,
            max_keys: int) -> ParseResult:
    rows, refused = _aggregate(obs, max_keys)
    hit: list[str] = []
    if refused:
        hit.append("max_keys")
    if lines_unread:
        hit.append("max_log_bytes")
    # The clip marker is written into the stored key. A strace line that was
    # cut without changing the key does not trip this cap.
    if any("..." in row.key for row in rows):
        hit.append("max_key_bytes")
    return ParseResult(
        rows=rows,
        overflow=refused + lines_unread,
        observations=len(obs),
        unparsed=unparsed,
        lines_unread=lines_unread,
        hit=hit,
    )


def _aggregate(obs: list[_Obs], max_keys: int) -> tuple[list[Aggregate], int]:
    groups: dict[tuple[str, str], Aggregate] = {}
    order: list[tuple[str, str]] = []
    refused = 0
    for item in obs:
        ident = (item.kind, item.key)
        found = groups.get(ident)
        if found is not None:
            found.count += 1
            found.last_event_id = item.id
            found.inferred = found.inferred or item.inferred
            found.truncated = found.truncated or item.truncated
            continue
        if len(groups) >= max_keys:
            refused += 1
            continue
        groups[ident] = Aggregate(
            kind=item.kind, key=item.key, count=1,
            first_event_id=item.id, last_event_id=item.id,
            inferred=item.inferred, truncated=item.truncated)
        order.append(ident)
    return [groups[ident] for ident in order], refused


def _strace_observation(name: str, args: list[str], cut: bool,
                        max_key_bytes: int):
    if name in ("execve", "execveat"):
        index = 1 if name == "execveat" else 0
        if len(args) <= index:
            return "unparsed"
        path, path_cut = _unquote(args[index])
        if not path:
            return "unparsed"
        cwd = True
        if name == "execveat":
            cwd = args[0].strip() == "AT_FDCWD"
        return _path_record("exec", path, cwd_dirfd=cwd,
                            cut=cut or path_cut, max_key_bytes=max_key_bytes)
    if name in ("open", "openat"):
        if name == "open":
            if not args:
                return "unparsed"
            path, path_cut = _unquote(args[0])
            cwd = True
        else:
            if len(args) < 2:
                return "unparsed"
            path, path_cut = _unquote(args[1])
            cwd = args[0].strip() == "AT_FDCWD"
        if not path or not watched(path):
            return None
        return _path_record("file", path, cwd_dirfd=cwd,
                            cut=cut or path_cut, max_key_bytes=max_key_bytes)
    if name == "connect":
        if len(args) < 2:
            return "unparsed"
        return _connect_record(args[1], cut, max_key_bytes)
    if name in ("setuid", "setgid", "setreuid", "setregid",
                "setresuid", "setresgid", "capset", "unshare", "ptrace"):
        return _priv_record(name, args, cut, max_key_bytes)
    return None


def _path_record(kind: str, path: str, *, cwd_dirfd: bool, cut: bool,
                 max_key_bytes: int):
    inferred = (not cwd_dirfd) or (not path.startswith("/"))
    key, truncated = _canonical({"kind": kind, "path": path}, max_key_bytes)
    return kind, key, inferred, cut or truncated


def _connect_record(blob: str, cut: bool, max_key_bytes: int):
    if "AF_UNIX" in blob or "AF_NETLINK" in blob:
        return None
    family = None
    addr = None
    port = None
    if "AF_INET6" in blob:
        family = "inet6"
        found = re.search(r'inet_pton\(AF_INET6,\s*"((?:\\.|[^"\\])*)"', blob)
        port_m = re.search(r"sin6_port=htons\((\d+)\)", blob)
        if found and port_m:
            addr = _unescape(found.group(1))
            port = int(port_m.group(1))
    elif "AF_INET" in blob:
        family = "inet"
        found = re.search(r'inet_addr\("((?:\\.|[^"\\])*)"\)', blob)
        port_m = re.search(r"sin_port=htons\((\d+)\)", blob)
        if found and port_m:
            addr = _unescape(found.group(1))
            port = int(port_m.group(1))
    if family is None or addr is None or port is None:
        return "unparsed"
    key, truncated = _canonical(
        {"kind": "connect", "family": family, "addr": addr, "port": port},
        max_key_bytes)
    return "connect", key, False, cut or truncated or ("..." in blob)


def _priv_record(name: str, args: list[str], cut: bool, max_key_bytes: int):
    inferred = False
    obj: dict
    if name in ("setuid", "setgid"):
        if not args:
            return "unparsed"
        target, cut_arg = _plain(args[0])
        obj = {"kind": "priv", "call": name, "target": target}
        cut = cut or cut_arg
    elif name in ("setreuid", "setregid", "setresuid", "setresgid"):
        need = 3 if name.startswith("setres") else 2
        if len(args) < need:
            return "unparsed"
        parts = []
        for arg in args[:need]:
            text, cut_arg = _plain(arg)
            parts.append(text)
            cut = cut or cut_arg
        obj = {"kind": "priv", "call": name, "target": ",".join(parts)}
    elif name == "capset":
        inferred = True
        obj = {"kind": "priv", "call": "capset"}
    elif name == "unshare":
        if not args:
            return "unparsed"
        flags, cut_arg = _plain(args[0])
        obj = {"kind": "priv", "call": "unshare", "flags": flags}
        cut = cut or cut_arg
    elif name == "ptrace":
        if not args:
            return "unparsed"
        request, cut_arg = _plain(args[0])
        if request not in _PTRACE_KEEP:
            return None
        obj = {"kind": "priv", "call": "ptrace", "request": request}
        cut = cut or cut_arg
    else:
        return None
    key, truncated = _canonical(obj, max_key_bytes)
    return "priv", key, inferred, cut or truncated


def _bpf_observation(kind_word: str, payload: str, max_key_bytes: int):
    if kind_word == "exec":
        return _path_record("exec", payload.strip(), cwd_dirfd=True, cut=False,
                            max_key_bytes=max_key_bytes)
    if kind_word == "file":
        path = payload.strip()
        if not watched(path):
            return None
        return _path_record("file", path, cwd_dirfd=True, cut=False,
                            max_key_bytes=max_key_bytes)
    if kind_word == "priv":
        bits = payload.split(" ", 1)
        if len(bits) != 2:
            return "unparsed"
        return _priv_record(bits[0], [bits[1]], False, max_key_bytes)
    if kind_word == "connect":
        if payload.strip() == "other":
            return None
        text = _bpf_connect(payload.strip())
        if text is None:
            return "unparsed"
        family, addr, port = text
        key, truncated = _canonical(
            {"kind": "connect", "family": family, "addr": addr, "port": port},
            max_key_bytes)
        return "connect", key, False, truncated
    return None


def _bpf_connect(payload: str):
    parts = payload.split()
    if len(parts) == 3 and parts[0] in ("inet", "inet6"):
        try:
            port = int(parts[2])
        except ValueError:
            return None
        return parts[0], parts[1], port
    raw = _hex_bytes(parts)
    if raw is None:
        return None
    if len(raw) >= 8 and int.from_bytes(raw[0:2], "little") == socket.AF_INET:
        port = int.from_bytes(raw[2:4], "big")
        addr = ".".join(str(b) for b in raw[4:8])
        return "inet", addr, port
    if len(raw) >= 24 and int.from_bytes(raw[0:2], "little") == socket.AF_INET6:
        port = int.from_bytes(raw[2:4], "big")
        try:
            addr = socket.inet_ntop(socket.AF_INET6, bytes(raw[8:24]))
        except OSError:
            return None
        return "inet6", addr, port
    return None


def _hex_bytes(parts: list[str]) -> list[int] | None:
    out = []
    for part in parts:
        found = _HEX_BYTE.match(part)
        if not found:
            return None
        out.append(int(found.group(1), 16))
    return out


def _canonical(obj: dict, max_bytes: int) -> tuple[str, bool]:
    def dump(value: dict) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    text = dump(obj)
    if len(text.encode("utf-8")) <= max_bytes:
        return text, False
    clipped = dict(obj)
    for field_name in ("path", "addr", "flags", "target", "request"):
        original = clipped.get(field_name)
        if not isinstance(original, str):
            continue
        keep = len(original)
        while keep > 8 and len(dump(clipped).encode("utf-8")) > max_bytes:
            keep = max(8, keep // 2)
            clipped[field_name] = original[:keep] + "..."
        if len(dump(clipped).encode("utf-8")) <= max_bytes:
            return dump(clipped), True
    tiny = {"kind": str(obj.get("kind", "?")), "cut": True}
    return dump(tiny), True


def _parse_call(rest: str):
    matched = _CALL.match(rest)
    if matched is None:
        return None
    name = matched.group(1)
    if name not in STRACE_SYSCALLS:
        return None
    args, cut = _split_args(rest[matched.end():])
    return name, args, cut


def _split_args(body: str) -> tuple[list[str], bool]:
    args: list[str] = []
    buf: list[str] = []
    depth_paren = depth_brace = depth_brack = 0
    quote = False
    cut = False
    i = 0
    n = len(body)
    while i < n:
        if body.startswith("<unfinished", i):
            cut = True
            if buf and (depth_paren or depth_brace or depth_brack or quote):
                args.append("".join(buf).strip())
            break
        char = body[i]
        if quote:
            buf.append(char)
            if char == "\\" and i + 1 < n:
                buf.append(body[i + 1])
                i += 2
                continue
            if char == '"':
                quote = False
                if body.startswith("...", i + 1):
                    cut = True
                    i += 4
                    continue
            i += 1
            continue
        if char == '"':
            quote = True
            buf.append(char)
            i += 1
            continue
        if char == "(":
            depth_paren += 1
        elif char == ")" and depth_paren:
            depth_paren -= 1
        elif char == ")" and not depth_brace and not depth_brack:
            args.append("".join(buf).strip())
            break
        elif char == "{":
            depth_brace += 1
        elif char == "}":
            depth_brace = max(0, depth_brace - 1)
        elif char == "[":
            depth_brack += 1
        elif char == "]":
            depth_brack = max(0, depth_brack - 1)
        elif char == "," and not (depth_paren or depth_brace or depth_brack):
            args.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(char)
        i += 1
    else:
        if quote or depth_paren or depth_brace or depth_brack:
            cut = True
        if buf:
            args.append("".join(buf).strip())
    return args, cut


def _unquote(token: str) -> tuple[str, bool]:
    text, cut = _plain(token)
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return _unescape(text[1:-1]), cut
    return text, cut


def _plain(token: str) -> tuple[str, bool]:
    text = token.strip()
    cut = False
    if text.endswith("..."):
        cut = True
        text = text[:-3].rstrip()
    return text, cut


def _unescape(body: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(body):
        if body[i] != "\\" or i + 1 >= len(body):
            out.append(body[i])
            i += 1
            continue
        nxt = body[i + 1]
        mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}
        if nxt in mapping:
            out.append(mapping[nxt])
            i += 2
            continue
        if nxt in "01234567":
            j = i + 1
            octal = []
            while j < len(body) and len(octal) < 3 and body[j] in "01234567":
                octal.append(body[j])
                j += 1
            out.append(chr(int("".join(octal), 8)))
            i = j
            continue
        out.append(nxt)
        i += 2
    return "".join(out)
