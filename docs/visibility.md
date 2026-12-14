# Visibility

What a trace stores, and what no query can see. The file layout is
[TRACE-FORMAT.md](TRACE-FORMAT.md), with conformance vectors under
`trace-format/vectors/`.

## What a trace file holds

A trace is one SQLite file under `$SENSORIUM_DIR/traces` (default
`~/.sensorium/traces`), created **`0600` in a `0700` directory** from 0.15.0
on, `0644` under your umask before that. It holds:

- **the process environment** at record time, variable by variable, minus
  what **rule v1** withheld: a secret-*named* variable is stored as
  `<redacted>` beside an HMAC under a key that never leaves the store, so
  `refocus` can still say whether it changed; `info` names what it took;
- **everything the program wrote** to stdout and stderr, interleaved with the
  events it wrote them between;
- the command line, the working directory, the git commit, and content
  digests of every source file the run traced;
- **captured argument, return and local values**, clipped to the caps `info`
  prints and under that same rule by NAME, with any secret-shaped SPAN inside
  a stored text replaced where it stands ([redaction.md](redaction.md));
- which asyncio task each event ran in, and the tasks' names;
- one causal fingerprint per thread (events outside any task) and per
  asyncio task.

The file layout is trace format 4; `TRACE-FORMAT.md` is the contract, with
conformance vectors under `trace-format/vectors/`. A Rust trace holds the
environment, command line, source digests and captured `Debug` values the same
way; its tasks are libtest tests and spawned threads, its output is declared
absent, and its spool holds the same until conversion
([../rust/README.md](../rust/README.md)).

`info` refuses to print the environment and `refocus` the variables it
compared: both carry secrets. **What rule v1 does not reach is stored as it
was**, a secret in a variable named `x` or a bare `key`, one no content
pattern knows, the command line, a token split across two `write()`s,
anything under `SENSORIUM_NO_REDACT`, every mode bit on Windows, and every
trace already on disk until `sensorium redact` runs over it. Treat a trace as
you would a core dump or a `.env`: sharing one shares all of the above, and
`SENSORIUM_DIR` is the only control over where it lands.

## What sensorium sees at all

Code that this run traced, for the Python recorder, Python code in files
under the run's own root; for the Rust recorder, the workspace's own crates;
for the TypeScript recorder, the eligible ES modules under the invocation's
root. **Nothing else, unless `--witness` was passed on a Python run.** On a
Python trace recorded without that flag, no command here says anything about:

- any child process, by any mechanism;
- any thread not started through Python's own `threading` / `_thread`;
- any file the program read or wrote, only source files are hashed, so
  config, fixtures, databases and inputs move unseen;
- any code outside the run's root: the stdlib, site-packages, installed
  dependencies, `PYTHONPATH` modules, and whatever `--include` / `--exclude`
  filtered out;
- the environment beyond the variables a command names as compared;
- the clock, the network, and everything else the machine did.

This is stated as a category rather than as a list of mechanisms on purpose.
Five review rounds of `refocus` each found a mechanism the tool could not see;
an enumeration that looks complete is more dangerous than no enumeration,
because a reader who checks the list concludes their case was covered. The
Rust and TypeScript recorders draw their boundaries the same way, in
[../rust/HONESTY.md](../rust/HONESTY.md) and
[../typescript/HONESTY.md](../typescript/HONESTY.md) with their blind-spot files
beside them.

## OS witness (off unless asked)

`sensorium run --witness` records what that process tree did at the OS level, for the blind spots above that a userspace trace can see: execs (including a non-Python child), connects, opens of a watched set of files, and privilege changes. It is off by default. The trace declares `capabilities.os_witness`. False prints as not witnessed. It never prints as zero events. Rust, TypeScript, and C runs are not wrapped in this version. `refocus` re-runs the program and does not pass `--witness` on its own.

The default backend is `strace` (`--witness-backend strace`). It traces children of the sensorium process and does not need root when the kernel lets a process ptrace its own children (`kernel.yama.ptrace_scope` 0 or 1). Scope 2 without root, scope 3, a missing `strace`, or a failed attach does not fail the run. The trace status is `unavailable` or `blocked`, the detail says why, and stderr prints the same fact. `--witness-backend bpftrace` is the other backend. It needs the privileges bpftrace needs. If it cannot compile its script, the run still records and the trace says so.

Events are stored as bounded aggregates: a key, a count, the first and last witness observation id, and per-row `inferred` and `truncated` flags. An overflow counter counts keys that did not fit (256) and log lines past 4 MiB. Observation ids are the witness's own sequence. They are not program event ids. The layout is `os_events_schema` 1. Trace format stays 4. See [TRACE-FORMAT.md](TRACE-FORMAT.md).

What a recorded witness still does not see:

- the clock
- file contents, or writes that are not opens of a watched path
- DNS answers (a connect shows the address the process used, not the name it looked up)
- unix-domain sockets
- a rename or a hard link onto a watched path (the open of the new name is what would match)
- argv of an exec (the path is stored, the argument vector is not)
- calls the list does not include

`inferred` means the path was relative, or it was relative to a directory fd other than the current directory, or a `capset` was seen and its capability bits were not decoded. `truncated` means the stored key was cut. The watch list is credential files, key files, and a few persistence paths (`/etc/shadow`, `sudoers`, cron, `ld.so.preload`, `.netrc`, `.ssh/id_*`, and the same kind of path). The exact patterns are `watched()` in `src/sensorium/record/os_witness_parse.py`.

The witness follows the sensorium process and its children, so a syscall the recorder itself makes is in the same log. The recorder does not connect out. Its own launch exec is not an aggregate. It does run `git` while writing repository metadata, and that PATH search shows up as exec aggregates, including entries that were not executable. This is not a kernel proof. A process that can escape ptrace, or that calls a syscall the list does not name, is outside what stage 1 records. The design is in the same spirit as a kernel observation table (keyed counts, first and last, an overflow counter, inferred and truncated flags). No code was taken from that work, and nothing here loads a custom kernel or a TPM.
