"""Summarize one trace: shape, exceptions, caps, honesty flags.

`meta` only guarantees every key for a run that finished normally. A run
whose `install()` failed is written with `incomplete=True` and never gets
its finalize pass, so it has no `exit_status`, no `uncaught`, no `children`
and no `truncated_count` at all -- every read below goes through `.get()`
with a fallback, and the INCOMPLETE flag is printed first, not buried.
"""
import re
from collections import Counter

from sensorium import paths, redact
from sensorium.exit import ANSWERED
from sensorium.query.os_events import os_event_lines
from sensorium.query.fmt import fmt_exc
from sensorium.query.help import RUN_HELP
from sensorium.query.info_rust import rust_lines
from sensorium.query.info_typescript import (interp_suffix,
                                             typescript_lines)
# `_capped` is private to `refocus_world` and stays there: it is the cap the
# licence's own printed lists use, and the `env:` field below is a printed
# list of names on the same terms. Importing it is how the two cannot drift
# to two different caps; a second spelling of "eight, then a count" would be
# a second answer to how much of an environment `info` shows.
from sensorium.query.refocus_world import (_capped, harness_exclusion,
                                           unverifiable_line)
from sensorium.query.caps import (print_elisions, print_truncated,
                                 witness_gap)
from sensorium.query.vocab import exit_phrase, terms
from sensorium.store.reader import Trace


def add_parser(sub) -> None:
    p = sub.add_parser(
        "info", help="summarize one trace",
        description="Recorder, language, the capabilities the trace "
                    "declares, what was recorded and what was not, focus, "
                    "the redaction stamp; read it before any other "
                    "question on a run.",
        epilog="exit: 0 yes, 1 no, 2 fix the call, 3 change the recording")
    p.add_argument("run", help=RUN_HELP)
    p.set_defaults(func=run)


_BOOKKEEPING = ("children", "threads_started", "spawn_syscalls",
                "audit_errors")
_THREAD_BOOKKEEPING = ("threads_started",)
_CHILD_BOOKKEEPING = ("children", "spawn_syscalls", "audit_errors")


def unwitnessed_lines(trace, m: dict) -> list[str]:
    """Everything the recorder NOTICED starting and could not witness, in
    the order a Python trace has always printed it.

    The two halves are separate functions because `info_rust` prints them
    in the other order (declaration first, then the counts it qualifies)
    and adds its own lines between them. Neither half's WORDING moves.
    """
    return witnessed_counts(trace, m) + declaration_lines(trace, m)


def witnessed_counts(trace, m: dict) -> list[str]:
    """The counts of what the recorder saw start and could not follow.

    `children` was for a long time the only one of these `info` printed, so a
    `multiprocessing` run whose child is visible ONLY as a spawn syscall, and
    every thread a run started, left no mark on the durable record at all --
    while `refocus` withholds its licence on exactly these keys. Two commands
    reading one trace must not answer the same question differently.

    Non-zero values only, on the `late_writes` precedent: a printed `spawn
    syscalls: 0` would be read as proof no child ran, which is precisely what
    it is not. A trace that never recorded the key at all is a third state,
    and says so rather than reading as a zero.
    """
    out = []
    started = m.get("threads_started")
    if started:
        # Partitioned the way the licence partitions it, and on the same
        # screen as the licence lines `info` replays below (design R1): the
        # recorder's own harness threads come out of the count and are
        # named. The emit test reads the raw count, so a run whose only
        # extra thread is the harness's still says so. Python starts none,
        # and both the number and the string are unchanged there.
        harness, harness_clause = harness_exclusion(trace)
        out.append(
            f"threads started: {started - harness} besides the main one"
            f"{harness_clause}, "
            f"{terms(trace).thread_origin} -- one that ran no traced code "
            "has no fingerprint above and was not otherwise seen")
    spawns = m.get("spawn_syscalls")
    if spawns:
        out.append(
            f"spawn syscalls: {spawns} -- low-level process starts, counted "
            "apart from any subprocess named above because one Popen nests "
            "one; a multiprocessing 'spawn'/'forkserver' child is visible "
            "here and nowhere else")
    errors = m.get("audit_errors")
    if errors:
        out.append(
            f"audit hook errors: {errors} -- the subprocess and thread "
            "records above are INCOMPLETE, and a short list there cannot be "
            "read as 'nothing was started'")
    return out


def declaration_lines(trace, m: dict) -> list[str]:
    """Why each absent bookkeeping key is absent -- as a declaration from
    format 4 on, as "predates" only for a trace that really does."""
    out: list[str] = []
    # An incomplete run is missing all of these for a reason already printed
    # at the top; saying it twice would bury the one that is news.
    if m.get("incomplete"):
        return out
    if trace.declares("threads") is None:
        # Predates declarations outright (no `capabilities` key): one
        # merged line, in the original key order and the original wording
        # -- this task changes nothing about a pre-format-4 trace's output.
        missing = [k for k in _BOOKKEEPING if k not in m]
        if missing:
            out.append("not recorded in this trace: " + ", ".join(missing)
                       + " -- it predates that bookkeeping, so absence of "
                         "the record is not a record of absence")
        return out
    # From format 4 an absence is a declaration, and `threads` and
    # `children` can be declared two different ways on the same trace --
    # grouped so a mixed case never borrows one capability's declaration to
    # describe the other's.
    missing_threads = [k for k in _THREAD_BOOKKEEPING if k not in m]
    if missing_threads:
        out.append("not recorded in this trace: "
                   + ", ".join(missing_threads) + " -- "
                   + witness_gap(trace, "threads", "thread", ""))
    missing_children = [k for k in _CHILD_BOOKKEEPING if k not in m]
    if missing_children:
        out.append("not recorded in this trace: "
                   + ", ".join(missing_children) + " -- "
                   + witness_gap(trace, "children", "child-process", ""))
    return out


def capabilities_line(trace) -> str:
    """What the trace DECLARES -- never what a reader assumed on its behalf.

    `Trace.capabilities` fills in `boot.CAPABILITIES` (every one true) for a
    Python trace carrying no `capabilities` key. That is the right reading
    for a command deciding whether to refuse -- the only recorder that
    existed had every capability -- but printing it here rendered an
    assumption as a declaration: a format-1 trace said `capabilities:
    children=yes line=yes ... tasks=yes threads=yes` two lines above
    `tasks: not recorded (format-1 trace; parentage assumed)`, about the
    same trace. `declares()` returns None for exactly that case and for no
    other, so it is what the branch reads.
    """
    if trace.declares("threads") is None:
        return ("undeclared (pre-format-4 Python recorder; read as full by "
                "every command)")
    return (" ".join(f"{k}={'yes' if v else 'no'}"
                     for k, v in sorted(trace.capabilities.items()))
            or "(none declared)")


def focus_matched_line(meta: dict) -> str | None:
    """What the focus SELECTED, beside what was typed (ruling R31).

    Two different facts, and the line prints only the keys the trace holds.
    `focus` is the spec as its author wrote it, which is what they will
    recognise; `focus_matched` is the `<file>:<qualname>` of every function
    it actually selected, which is what says whether the spelling meant
    what they thought -- a spec that matched one function where its author
    expected three is invisible on the `focus:` line above.

    `functions_focused` is a third number and only sometimes a different
    one: the matched specs are the INVOCATION's, shared by every container
    it started, while the tally is what THIS container's transform
    instrumented. Equal, it says nothing the count already said and is
    folded away; different, it is a fact about this container and is
    printed rather than reconciled.
    """
    matched = meta.get("focus_matched")
    if matched is None:
        return None
    line = f"focus matched: {len(matched)} \u2014 {', '.join(matched)}"
    count = meta.get("functions_focused")
    if count is not None and count != len(matched):
        line += f" ({count} function(s) focused by the transform)"
    return line


def env_field(meta: dict) -> str:
    """The `env:` field: the hash, and what rule v1 took out of the
    environment that hash is over (design section 6.1).

    NAMES only. A digest beside the name it belongs to is an offline
    guessing target for any short value, and this field exists to say what
    was redacted, never to carry it.

    Three forms, and the difference between the last two is the whole
    point: `(120 vars, 2 redacted: ...)` when the rule fired,
    `(120 vars, 0 redacted)` when it ran and fired on nothing -- a MEASURED
    zero, which is not the same fact as the bare hash a trace from before
    the rule prints. `mode: off` prints the bare hash too: nothing was
    taken, and the line below says so in words.
    """
    hashed = meta.get("env_hash", "?")
    redaction = meta.get("redaction") or {}
    if redaction.get("mode") != "on":
        return hashed
    names = sorted(redaction.get("env") or {})
    stored = f"{len(meta.get('env') or {})} vars"
    if not names:
        return f"{hashed} ({stored}, 0 redacted)"
    return f"{hashed} ({stored}, {len(names)} redacted: {_capped(names)})"


def redaction_line(meta: dict) -> str:
    """The rule this recording was made under, in one of four forms.

    `none` is the one a reader most needs: a trace with no `redaction` key
    was written before the rule existed and holds the launching shell's
    environment in plaintext, tokens and all. Absence of the key is not
    absence of secrets, and this line is the only place that is said.

    The key MODE rides the keyed form when the store's key is loose AND is
    the key that took these digests: a world-readable key makes every
    digest in the store guessable, and a note about some other store's file
    permissions would send a reader to the wrong file.

    `values redacted:` rides BOTH forms the rule ran under, and only when
    the recorder actually counted. It is a fact about the whole recording
    -- captures, output chunks and exception messages -- not about the
    environment, which is why it is here and not in the `env:` field. A
    recording made before the count existed carries no `values` key, and a
    zero invented for it would be a measurement nobody made; the two forms
    the rule did NOT run under (`OFF`, `none`) say in words that nothing
    was taken, and a count there would be a second, weaker way of saying
    it.
    """
    redaction = meta.get("redaction")
    if not redaction:
        return ("redaction: none -- recorded before redaction existed; "
                "plaintext throughout")
    if redaction.get("mode") != "on":
        return ("redaction: OFF (SENSORIUM_NO_REDACT) -- the environment "
                "and every captured value are stored in plaintext")
    rule, by = redaction.get("rule"), redaction.get("by")
    took = (f"; values redacted: {redaction['values']}"
            if "values" in redaction else "")
    if not redaction.get("keyed"):
        return (f"redaction: rule {rule}, UNKEYED (no redaction.key in the "
                f"store); by {by}{took}")
    key_id = redaction.get("key_id")
    # One read of the store's key answers both halves -- whether the file
    # is loose, and whether it is the file that took these digests.
    key = redact.Key.load(paths.trace_root())
    note = key.mode_note()
    mode = f" ({note})" if note and key_id == key.key_id else ""
    return (f"redaction: rule {rule}, keyed (key {key_id}), by {by}{mode}"
            f"{took}")


def run(args) -> int:
    t = Trace.open(paths.find_trace(args.run))
    m = t.meta
    counts = t.counts()

    print(f"run {m.get('run_id', t.path.stem)}  trace: {t.path}")
    if m.get("incomplete"):
        print("INCOMPLETE: recording ended without a finalize pass "
              "(process died mid-record); exit/uncaught/children/"
              "truncated-count fields below are UNKNOWN, not zero")
    print_truncated(t)
    print_elisions(t)

    dur = ""
    if m.get("end_ts") and m.get("start_ts"):
        dur = f"  duration: {m['end_ts'] - m['start_ts']:.2f}s"
    print(f"cmd: {' '.join(m.get('argv', []))}    cwd: {m.get('cwd', '?')}")
    # meta["env"] is the entire process environment -- never print it
    # wholesale; env_hash lets two runs be compared without leaking it.
    words = terms(t)
    # The gate the TypeScript block below shares. `interp_line` renders the
    # `node <version>` half from the vocabulary table like every other
    # language's; the harness and DOM environment beside it are keys only
    # this recorder writes, so the suffix is that module's and not a fourth
    # `Terms` field with two empty columns.
    ts = t.lang == "typescript"
    print(f"{words.interp_line(m)}{interp_suffix(m) if ts else ''}  "
          f"env:{env_field(m)}  "
          f"exit: {exit_phrase(m)}  events: {sum(counts.values())}"
          f"{dur}")
    print(f"recorder: {t.recorder}  lang: {t.lang}  "
          f"capabilities: {capabilities_line(t)}")
    for line in os_event_lines(t):
        print(line)
    print("recorded: " + "  ".join(f"{k} {counts.get(k, 0)}" for k in
                                   ("CALL", "RETURN", "RAISE", "HANDLED",
                                    "YIELD", "RESUME", "LINE")))
    # An ABSENT `focus` key and a RECORDED EMPTY one are two different
    # records and print as two different words. The converter writes no key
    # at all on a run that named no focus (`convert/meta.rs`: "no focus, no
    # key"), and `boot` always writes the list it was handed, so an
    # unfocused Rust trace is on one side of that fence and an unfocused
    # Python trace on the other. Collapsing both into the dash meant no
    # reader -- and no test -- could tell from this line which the trace
    # holds, and design section 6's "`info` shows no `focus` key" could be
    # pinned only as `focus: -` rather than literally. The dash keeps the
    # ABSENT key, which is what this line already prints for an absent
    # `window` and what the Rust corpus pins; the recorded empty list gets
    # the word `info` already uses for a counted nothing, `none`.
    focus = m.get("focus")
    shown = ", ".join(focus) if focus else ("none" if focus == [] else "-")
    print(f"focus: {shown}    window: {m.get('window') or '-'}")
    matched = focus_matched_line(m)
    if matched:
        print(matched)
    caps = m.get("caps", {})
    print("caps: " + " ".join(f"{k}={v}" for k, v in caps.items())
          + f"   truncated values: {m.get('truncated_count', 0)}")
    # Directly under `caps:`, because it is a parameter of the recording
    # like the capture limits above it, and the one line every trace prints
    # -- including one recorded before the rule existed, which is exactly
    # the trace whose reader most needs to be told.
    print(redaction_line(m))
    # A Rust trace's build facts, and its unwitnessed block, come BEFORE the
    # fingerprints: what a fingerprint row covers depends on which units
    # were instrumented at all, and a ceiling above it changes what every
    # count below means. A Python trace prints neither here and keeps its
    # unwitnessed block in its own place, below.
    rust = t.lang == "rust"
    if rust:
        for line in rust_lines(t, m):
            print(line)
    # Same place, same reason: a TypeScript container's harness, its test
    # file and how many of the harness's tests the transform actually
    # reached all change what every count below them means.
    if ts:
        for line in typescript_lines(t, m):
            print(line)
    # What a fingerprint row covers is not readable from the hash, and plan
    # 2b narrowed it: under the per-task basis a thread row holds only what
    # ran in no asyncio task, and each task has a row of its own. Two traces
    # whose rows mean different things print identically without this, and a
    # reader comparing them by eye has nothing to go on.
    per_task = t.fingerprint_basis == "per-task"
    # The narrowing is a fact about THIS run, not only about the recorder's
    # version: a run that never made a task had nothing narrowed away, and
    # "(4 causal events outside any asyncio task)" beside "0 task
    # fingerprint(s)" invites a reader to go looking for the tasks. So the
    # qualifier and the count are gated on the run having tasks -- which is
    # the same gate `refocus._thread_scope` uses, and the two commands must
    # not describe one trace differently.
    ran_tasks = per_task and bool(t.tasks())
    scope = f" outside any {words.task_noun}" if ran_tasks else ""
    for tid, (h, n) in sorted(t.fingerprints().items()):
        tag = " (main)" if tid == t.main_thread_id() else ""
        print(f"fingerprint thread {tid}{tag}: {h} ({n} causal events{scope})")
    if per_task:
        # The basis line stays whatever the run did: it says how this
        # recorder defines a thread row, which is what a reader comparing
        # two traces by eye needs. Under Ruling 9 every task has a
        # fingerprint row, so this count is the task count -- a zero-count
        # row means that task ran no causal event while traced.
        beside = (f"; {len(t.task_fingerprints())} task fingerprint(s) "
                  "beside it" if ran_tasks else "")
        print("fingerprints: per-task basis -- each thread row covers the "
              f"events that ran in no {words.task_noun}{beside}")
    else:
        # Never claimed retroactively: a trace recorded before the marker
        # existed was fingerprinted the other way, and saying "0 task
        # fingerprints" about it would read as "no task ran".
        print("fingerprints: per-thread basis -- each thread row covers "
              "every causal event on the thread, task events included; no "
              "task fingerprints were recorded (recorded before they "
              "existed)")
    if m.get("uncaught"):
        print(f"uncaught: {fmt_exc(m['uncaught'])}")
    for child in m.get("children") or []:
        print(f"unwitnessed subprocess: {' '.join(child)}")
    if not rust:
        for line in unwitnessed_lines(t, m):
            print(line)
    # Always the JOIN, on every format. Arc 2 opens a frame for every traced
    # code object -- function, generator, coroutine, or async generator -- so
    # a format-3 trace is expected to have none of these, and the zero SAYS
    # so: a bare "unframed calls: 0" on an older trace means only that this
    # run happened to make none. But the reason is printed for a counted
    # zero, never instead of counting: reading the format and reporting a
    # count is the instrument describing a version number as though it had
    # looked at the trace.
    unframed = t.unframed_calls()
    if t.format >= 3 and not unframed:
        print("unframed calls: 0 (all calls framed in format 3)")
    else:
        kinds: dict[str, int] = {}
        for ev in unframed:
            k = (ev.payload or {}).get("unframed", "generator/coroutine")
            kinds[k] = kinds.get(k, 0) + 1
        detail = ", ".join(f"{k} {n}" for k, n in sorted(kinds.items()))
        print(f"unframed calls: {len(unframed)}"
              + (f" ({detail})" if detail else ""))
    if t.format < 2:
        print("tasks: not recorded (format-1 trace; parentage assumed)")
    elif t.tasks():
        print(f"tasks: {len(t.tasks())} ({_task_names(t.tasks(), words)})")
    else:
        # Not "no loop ran": a loop can run and never make a task -- and
        # loop callbacks run inside it with no current task at all.
        print(f"tasks: none (no event ran inside {words.a_task})")
    task_errors = m.get("task_errors", 0)
    if task_errors:
        print(f"task identity errors: {task_errors} -- the task identity "
              "lookup raised that many times (current_task(), or a Task "
              "subclass's __hash__/__eq__); those events carry NULL task_id "
              "meaning 'could not tell', not 'no task'")
    # late_writes is a lower bound: writes that arrive after this count was
    # captured can never be counted either. Only surface it when non-zero,
    # so a reader never mistakes a printed "0" for proof nothing was lost.
    late_writes = t.dropped_writes()
    # ...unless the loss was already reported, key by key, above: a Rust
    # trace's `seq_gaps` and `records_dropped` are two different facts with
    # two different provenances, and "late writes dropped" is neither.
    if late_writes and not (m.get("seq_gaps") or m.get("records_dropped")):
        print(f"late writes dropped: >={late_writes} (trace is incomplete "
              "for still-live threads; the true count may be higher)")
    if m.get("refocus_of"):
        # The verdict never travels alone. A bare MATCH here would read as a
        # clean bill of health for a rerun whose licence was withheld on
        # every count, and a bare DIVERGED gives the reader no way to see
        # WHAT diverged without re-running the comparison by hand.
        licence = m.get("refocus_licence")
        print(f"refocus-of: {m['refocus_of']}  "
              f"verdict: {m.get('refocus_verdict', 'UNVERIFIED')}"
              + (f"  licence: {licence}" if licence else ""))
        # What ELSE that re-run produced, in the words the pair line used.
        # Only a TypeScript re-run has siblings -- its branch re-runs a
        # whole harness invocation and compares one container of it -- so
        # the sentence is imported from there rather than spelled a second
        # time here. Absent key, absent line: a re-run recorded before the
        # stamp existed did not have zero siblings, it has no record of
        # them, and `0` is a measurement.
        siblings = m.get("refocus_siblings")
        if siblings is not None:
            from sensorium.query.refocus_typescript import siblings_note
            print(f"  {siblings_note(siblings)}")
        # Three ways a rerun can part, three separate stamps -- and a rerun
        # is stamped with the ones that apply, never with all of them. The
        # positional line is absent for a divergence that was not a step of
        # the compared thread's stream at all (`refocus` deliberately writes
        # no index for one), which is precisely when the task line below is
        # the whole answer: without it `info` printed a bare DIVERGED and
        # left the reader to re-run the comparison by hand.
        index = m.get("refocus_diverge_index")
        if index is not None:
            # Indexed, not `.get(..., '?')`: `refocus._stamp` writes these
            # three keys in one block and always has, so a '?' here could
            # only ever be printed by a trace this project did not write. A
            # fallback for that case is a fallback nothing can reach, and it
            # reads as though the value were sometimes genuinely unknown.
            print(f"  diverged at causal step {index}: "
                  f"A {m['refocus_diverge_a']} / B {m['refocus_diverge_b']}")
        if m.get("refocus_thread_divergence"):
            print(f"  diverged on threads: {m['refocus_thread_divergence']}")
        if m.get("refocus_diverge_tasks"):
            print(f"  diverged on tasks: {m['refocus_diverge_tasks']}")
        for reason in m.get("refocus_licence_reasons") or []:
            print(f"  licence withheld: {reason}")
        # A granted licence without its points is the bad news keeping its
        # qualifications while the good news loses them. The terminal prints
        # five itemised facts and the blind spots; what persisted was the
        # word "granted", which reads as unbounded -- exactly the failure the
        # comment in `runs_cmd` names one level up. `refocus` has been
        # stamping these into the trace all along; nothing read them.
        verified = m.get("refocus_licence_verified") or []
        for fact in verified:
            print(f"  licence verified: {fact}")
        if licence == "granted" and not verified:
            print("  licence granted, but this trace does not record WHAT it "
                  "was granted on -- it predates that record; re-run "
                  "`sensorium refocus` for the bounded list")
        # The other half of what `refocus` stamped. A reader given the
        # `licence verified:` lines alone is left to infer that every other
        # check ran and failed -- and on a Rust pair two of them could not
        # run at all (design 2026-09-07 R7). Absent key, absent line: the
        # stamp's absence is not a claim that everything was checked.
        unrun = unverifiable_line(m.get("refocus_licence_unverifiable"))
        if unrun:
            print(f"  {unrun}")
        for reason in m.get("refocus_refused_reasons") or []:
            print(f"  refused: {reason}")
    counts_by_code = t.call_counts()
    hot = sorted(((c, counts_by_code.get(c.id, 0)) for c in t.codes()),
                 key=lambda x: -x[1])[:8]
    if hot:
        print("hot functions:")
        for code, n in hot:
            if n:
                print(f"  {n}x {code.file.rsplit('/', 1)[-1]}:{code.qualname}")
    return ANSWERED


_DEFAULT_TASK_NAME = re.compile(r"^Task-\d+\Z")
_TASK_LIST_CAP = 8


def _task_names(tasks, words) -> str:
    """Up to eight tasks: every one, `tN name`. More: names grouped and
    counted, most frequent first, asyncio's default `Task-N` names (a
    creation counter, not an identity) folded into one group. A FastAPI test
    run recorded 166 tasks and the flat list said nothing a reader could
    use; "2 distinct name(s): …coro x120, Task-N x46" does."""
    default_names = words.default_name_note is not None
    if len(tasks) <= _TASK_LIST_CAP:
        return ", ".join(
            f"t{k.id} {k.name if k.name is not None else words.unnamed_task}"
            for k in tasks)
    groups = Counter()
    for k in tasks:
        if k.name is None:
            label = words.unnamed_task
        elif default_names and _DEFAULT_TASK_NAME.match(k.name):
            label = "Task-N (asyncio default names)"
        else:
            label = k.name
        groups[label] += 1
    shown = groups.most_common(6)
    rest = len(groups) - len(shown)
    body = ", ".join(f"{name} x{n}" for name, n in shown)
    tail = f"; and {rest} more name(s)" if rest else ""
    return f"{len(groups)} distinct name(s): {body}{tail}"
