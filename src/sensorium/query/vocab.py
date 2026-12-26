"""The words a reader uses about a trace, keyed on `meta["lang"]`.

WHY THIS IS A CORRECTNESS MODULE AND NOT A STYLE ONE
----------------------------------------------------
Every renderer in `query/` was written when one recorder existed, so its
sentences say `asyncio task`, `through Python's own threading/_thread` and
`python <version>` about facts that are not Python's. Rung 1 ran those
renderers over a real `sensorium-rt` trace and read back, verbatim:

    python ?
    ... (0 causal events outside any asyncio task)
    threads started: 26 besides the main one, through Python's own
    threading/_thread ...

The first names an interpreter that never ran. The last is a positive claim
about PROVENANCE the trace does not carry -- those 26 threads are libtest's,
and nothing in the file says otherwise. A reader that invents provenance is
the same failure as a reader that prints an absent record as a zero, which
is what format 4 exists to stop; this module is that rule applied to prose.

THE PYTHON COLUMN IS A MOVE, NOT A REWRITE
-------------------------------------------
Every string in `PYTHON` is the exact string the renderer printed before
this module existed, character for character. The legacy suite is the fence:
a reworded Python sentence is a regression, however much better it reads.
`RUST` is the new column, and it says only what a `sensorium-rt` trace
actually holds (`rust/HONESTY.md` sections 3 and 5).

A THIRD LANGUAGE, AND THE REFUSAL OF A FOURTH (amended 2026-09-09, S5)
----------------------------------------------------------------------
`TYPESCRIPT` is the third column, and it says only what a `sensorium-ts`
trace actually holds (`typescript/HONESTY.md` sections 1 to 6). `C` is
the fourth: OS threads, signal crashes, and functions compiled with
`-finstrument-functions`. `NATIVE` is the fifth: a process-tree trace
from `sensorium gpu run`, with no program events. The lookup stays
strict for any `lang` this table does not name.

Until S5 `terms()` FELL BACK to `PYTHON` for a `lang` no table knew. That
was defensible only while no trace could carry an unknown value; it is a
falsehood the moment one can, because the fallback tells a reader of a
COBOL trace about `asyncio tasks` and `python ?` -- the exact rung-1 bug
this module exists for, one language further out. So the lookup is now
STRICT, and the refusal lives one level down where every command reaches
it: `db.open_trace` refuses a trace whose `lang` is outside
`db.KNOWN_LANGS`, naming the language, the recorder and this sensorium's
version (exit 2). A `KeyError` from `_TABLES` is therefore unreachable
through the CLI and means a caller built a `Trace` around the store's
back. A trace with NO `lang` key still reads as Python: nothing else
existed before the key.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class Terms:
    """One language's words. Frozen: a renderer reads this table, never
    edits it, and two commands reading one trace must not differ."""

    #: `meta["lang"]` this table answers for.
    lang: str
    #: What one unit of work is called, singular.
    task_noun: str
    #: ...and in the plural, as the sentences that count them spell it.
    task_noun_plural: str
    #: The units a thread's fingerprint row leaves OUT under the per-task
    #: basis, as prose after a POSSESSIVE -- "...sequence outside its ...".
    #: Neither noun beside it fits that slot: `task_noun_plural` is written
    #: for sentences that COUNT ("2 asyncio task(s)") and its parentheses
    #: read wrongly in prose, and `blind_spot_tasks` is written for a slot
    #: with no possessive ("the order libtest's per-test threads and
    #: spawned threads interleaved in"), which after "its" would read "its
    #: libtest's". The singular slot -- "outside any ..." -- is `task_noun`
    #: and needs no field of its own.
    stream_scope: str
    #: The article `a_task` needs. "an asyncio task", "a test or spawned
    #: thread": the noun cannot carry it and the sentence must not guess.
    task_article: str
    #: How the threads this run started came to exist. Never a guess: it is
    #: the one clause that makes a provenance claim.
    thread_origin: str
    #: What a thread the RECORDER'S OWN harness started is called, and why
    #: it is left out of the counts of the program's threads -- printed
    #: wherever such a count is, so the exclusion is named and never
    #: silent. `None` for a recorder that starts no thread of its own, and
    #: then nothing is ever excluded from any count.
    harness_thread: str | None
    #: The label for a unit of work with no readable name -- and the two
    #: languages mean DIFFERENT things by it. In Python the name existed and
    #: `get_name()` raised; in Rust the thread was spawned by dependency
    #: code and has no name at all (`rust/HONESTY.md` section 3).
    unnamed_task: str
    #: How to describe the units a name cannot pick out, in `diff --task`.
    numbered_task_note: str
    #: `{name}` template for the refusal to compare a unit by a name its
    #: runtime minted rather than its program. `None` where the language
    #: mints no such names -- and then no name is ever read as "no name",
    #: because there is no numbering scheme to read it as.
    default_name_note: str | None
    #: What a reader may do INSTEAD, when `refocus` is refused. Naming a
    #: command that cannot read this trace is worse than naming none: it
    #: sends the reader to a second refusal.
    no_rerun_note: str
    #: What a `refocus` verdict on THIS recorder's traces additionally says
    #: nothing about, printed after the categorical blind-spot block. Empty
    #: where the language adds nothing to it. Each line is a bounded fact
    #: about the recorder or about the re-run mechanism, never an
    #: enumeration that could read as complete -- the categorical block
    #: above it is what bounds the claim.
    refocus_blind_spots: tuple[str, ...]
    #: The four lines of `refocus`'s categorical blind-spot block that name
    #: a LANGUAGE. The other five are the same statement about any recorder
    #: and stay in `refocus_cmd`; these four said "Python code", "Python's
    #: own threading/_thread", "site-packages / PYTHONPATH modules" and
    #: "__repr__" over a Rust verdict, which is the rung-1 bug this module
    #: exists for, printed on the one block whose whole job is to bound what
    #: a verdict claims. Each is the WHOLE line, prefix included, so the
    #: Python column stays byte-for-byte what it printed before.
    #:
    #: `blind_spot_scope` opens the block and ends in the colon the other
    #: lines hang off; the rest are bullets.
    blind_spot_scope: str
    blind_spot_threads: str
    blind_spot_outside: str
    blind_spot_footprint: str
    #: What the units of concurrent work are CALLED in the one shared
    #: blind-spot line that names them -- "the order <these> interleaved
    #: in". The rest of that line is the same statement about any recorder,
    #: so only the noun travels. Not `task_noun_plural`: that one is written
    #: for sentences that COUNT ("2 asyncio task(s)"), and its parentheses
    #: read wrongly in prose.
    blind_spot_tasks: str
    #: Why a frame has no local-variable timeline, and what to do about
    #: it. `{mod}` and `{qualname}` name the site. A language whose
    #: recorder produces no LINE events at all has no `--focus` to
    #: suggest, and says why instead of naming a command that refuses.
    #: Rust is not that language: per-statement LINE has been opt-in
    #: under `cargo sensorium --focus` since 0.4.0, and its hint names
    #: that command. An unfocused Rust trace still declares
    #: `capabilities.line: false`; the watch refusal for that fact is
    #: separate from this hint.
    timeline_hint: str
    #: Which language's formatter wrote a `dbg` capture, so `watch --expr`
    #: and `flow --value` read one text the same way (`query/dbg_dialects`
    #: turns the word into a read/write pair). `None` for a recorder whose
    #: captures are TYPED and so writes no `dbg` at all -- and a `None`
    #: here is a fact about the recorder, not a default: the pair such a
    #: trace would hand out is never consulted.
    dbg_dialect: str | None
    #: How one recorded site is SPELLED, wherever a reader is shown one --
    #: the no-match listing, the re-record guidance, a resolution note.
    #: `"module"` is the dotted name Python's recorder derives from the
    #: run's root, which Rust's printed listings already quote; `"rel"` is
    #: the root-relative path a TypeScript `--focus` is typed with, so
    #: `--at` and `--focus` share one spelling (plan P8).
    site_spelling: str
    #: What `flow --object` identity RESTS on, which decides both what its
    #: header may claim and whether the gap analysis runs at all.
    #: `"address"` is CPython's `id()`, recycled, and everything `flow`
    #: prints between two sightings exists to qualify it; `"serial"` is a
    #: number minted once per object and never reused, which needs no
    #: qualification; `"none"` is a recorder that records no identity, and
    #: the command is refused on its traces through `object_identity`
    #: before any of this is read.
    identity_basis: str
    #: The command that records this program again, as a template with
    #: `{focus}` (every `--focus` flag, already spelled and quoted) and
    #: `{command}` (what this recorder was pointed at). A hint carrying a
    #: literal placeholder is a template, not an answer, so `query/sites`
    #: instantiates this from the trace's own meta -- and the command named
    #: must be one that can read THIS trace: `sensorium run --focus` cannot
    #: read a TypeScript recording, so a hint naming it sends the reader to
    #: a second refusal.
    rerun_command: str
    #: The `meta` key holding what that command was pointed at: the
    #: program's argv, the harness command as typed, cargo's own arguments.
    command_key: str
    #: `meta` key naming what executed the program, and the line's shape.
    interp_key: str
    interp_fmt: str
    #: `frames.kind` -> the word this language calls that construct, for
    #: the `[...]` marker `tree` and `frame` print. The CONTRACT's
    #: enumeration is fixed (`function`, `coroutine`, `generator`,
    #: `async_generator`, TRACE-FORMAT section 3) and a converter writes
    #: those values whatever the language; what a READER prints for them is
    #: the language's own word, and JavaScript has no coroutines. Empty
    #: where the contract's spelling is already the language's, so a
    #: `.get(kind, kind)` leaves Python's and Rust's markers untouched.
    #:
    #: A `MappingProxyType` on every column: `frozen=True` freezes the
    #: ATTRIBUTE, not what it points at, and these three tables are module
    #: singletons every renderer shares. A renderer that wrote through
    #: `terms(trace).kind_labels[...]` would silently retune every later
    #: command in the process -- the one way a table whose whole purpose is
    #: that two commands cannot differ could make them differ.
    kind_labels: Mapping[str, str]
    #: Why `exceptions` cannot judge a trace in this language, or `None`
    #: where it can. Not a vocabulary problem and not a capability one:
    #: what is missing is a set of DISPOSITION RULES, and the sentence
    #: names the rung that owes them. `None` for every language that HAS
    #: rules: Python (whose rules these are), Rust and TypeScript, each
    #: dispatched to its own rule module before the refusal is read. The
    #: field survives for a fourth language, so the refusal stays a fact
    #: about a language rather than a fallback for everything that is not
    #: Python.
    exceptions_refusal: str | None
    #: How a name LEAVES scope in this language, as the tail of `watch`'s
    #: "not in scope" guidance -- the lines after "recorded at other sites
    #: in these frames, so this is scope, not capture depth:". A tuple
    #: because that guidance prints one list entry per line and the wrap is
    #: part of the text, not a rendering choice.
    #:
    #: Keyed because the guidance named `del` and `except E as e:` -- two
    #: Python statements -- on a Rust or a TypeScript trace, which is this
    #: module's founding bug one reader further out: a name that goes out
    #: of scope in a Rust or JavaScript program does it where its block
    #: ends, and neither language has a `del` to blame. Python's two
    #: entries are its pre-vocab strings character for character.
    scope_exit_note: tuple[str, ...]

    @property
    def a_task(self) -> str:
        return f"{self.task_article} {self.task_noun}"

    def interp_line(self, meta: dict) -> str:
        """What ran this program, from the trace's own key. `?` when the key
        is absent -- the reader does not substitute its own interpreter."""
        return self.interp_fmt.format(meta.get(self.interp_key) or "?")


PYTHON = Terms(
    lang="python",
    task_noun="asyncio task",
    task_noun_plural="asyncio task(s)",
    stream_scope="asyncio tasks",
    task_article="an",
    thread_origin="through Python's own threading/_thread",
    # `sensorium run` starts the program on the thread it was invoked from:
    # every other thread in a Python trace is the program's own.
    harness_thread=None,
    unnamed_task="(name unreadable)",
    numbered_task_note=("task(s) asyncio numbered by creation order, which "
                        "no name can pick"),
    default_name_note=("'{name}' is asyncio's default name and encodes "
                       "creation order, not identity; name the task in the "
                       "program (asyncio.create_task(..., name=...)) to "
                       "compare it by name"),
    no_rerun_note=("no rerun was attempted; `sensorium run --focus ...` "
                   "will record a fresh, UNVERIFIED trace if that is what "
                   "you want"),
    # The Python column adds nothing: the nine lines of `blind_spots` were
    # written for this recorder and already state every one of its limits.
    refocus_blind_spots=(),
    # Byte for byte the strings `refocus_cmd` held before this move. The
    # legacy suite is the fence: a reworded Python sentence is a regression.
    blind_spot_scope=(
        "what sensorium sees at all: Python code that this run traced, in "
        "files under the run's own root. Nothing else. No verdict here -- "
        "MATCH, DIVERGED or REFUSED -- says anything about:"),
    blind_spot_threads=(
        "  - any thread not started through Python's own threading/_thread"),
    blind_spot_outside=(
        "  - any code outside the run's root: the stdlib, site-packages, "
        "installed dependencies, PYTHONPATH modules, and whatever this "
        "run's own --include/--exclude filtered out"),
    blind_spot_footprint=(
        "  - the recorder's own footprint: deeper capture runs the "
        "program's __repr__ inside hooks that suppress themselves, so an "
        "instrument that changes the program leaves no mark on the "
        "fingerprint"),
    blind_spot_tasks="asyncio tasks",
    timeline_hint=("locals need line-level focus; refocus with --focus "
                   "{mod}:{qualname}"),
    # Python's captures are typed -- `num`, `str`, `seq`, `obj` -- and this
    # recorder writes no `dbg` at all, so there is no text to parse and no
    # dialect to name.
    dbg_dialect=None,
    site_spelling="module",
    # `capture_value` records `id(obj)`, and CPython recycles addresses:
    # measured in this project's own fixtures, three dicts made and dropped
    # in a plain loop share one. `flow`'s whole gap analysis exists for it.
    identity_basis="address",
    rerun_command="sensorium run{focus} -- {command}",
    command_key="argv",
    interp_key="python",
    interp_fmt="python {}",
    # The contract's kind words ARE Python's: `[coroutine]`,
    # `[async_generator]` are what every Python trace has printed, and the
    # legacy suite is the fence around them.
    kind_labels=MappingProxyType({}),
    exceptions_refusal=None,
    # Character for character what `watch_cmd._guidance` printed before this
    # field existed (the legacy fence): `del` and the handler unbind are
    # Python's two ways, and the second is by far the more common.
    scope_exit_note=("at those sites it was not bound yet, or had gone out of "
                     "scope again (`del`, or the",
                     "implicit unbind that ends an `except E as e:` block)"),
)

RUST = Terms(
    lang="rust",
    task_noun="test or spawned thread",
    task_noun_plural="tests or spawned threads",
    # A Rust thread row holds the MAIN thread's own events: every other
    # thread's stream is a `task_fingerprints` row (`convert/frames.rs`).
    # So what the row is "outside" is the test and spawned threads -- said
    # in the shortest form that survives a possessive.
    stream_scope="test and spawned threads",
    task_article="a",
    thread_origin=("as OS threads (libtest's per-test threads and threads "
                   "spawned by workspace code)"),
    # libtest runs every `#[test]` fn on a thread of its own, so a `cargo
    # test` trace carries one thread the program did not start -- and the
    # untraced-thread caveat fired on all 61 pairs of E4 for that reason
    # alone (design 2026-09-07 R1). Named, never quietly dropped: the
    # precedent is the recorder's own environment variables, which the same
    # licence already excludes by name.
    harness_thread="libtest's per-test thread, excluded as the recorder's own",
    unnamed_task="(unnamed: spawned by dependency code)",
    numbered_task_note=("task(s) with no name at all (spawned by dependency "
                        "code), which no name can pick"),
    default_name_note=None,
    # Retired with rung 4 (design 2026-09-07 section 3.2): refocus on a Rust
    # trace no longer "arrives" with anything, so the note says what a
    # reader may do INSTEAD of the re-run that was refused -- and names the
    # command that can read this trace, not `sensorium run`, which cannot.
    no_rerun_note=("no rerun was attempted; `cargo sensorium --focus ... "
                   "test|run` will record a fresh, UNVERIFIED trace if that "
                   "is what you want"),
    refocus_blind_spots=(
        "output not recorded (capabilities.output: false)",
        "threads from dependency code are unnamed",
        "the re-run's rebuild is its own cost: --focus keys a fresh shim "
        "and a rebuild of the matched units",
    ),
    # What this recorder actually sees, said in its own terms. The unit of
    # coverage is the workspace unit cargo rebuilt through the wrapper --
    # not "files under the run's root", which is Python's -- and the
    # instrument's footprint is a `Debug` impl run inside the probe, not a
    # `__repr__` run inside a suppressed hook.
    blind_spot_scope=(
        "what sensorium sees at all: Rust code in the workspace units cargo "
        "rebuilt through this recorder's wrapper. Nothing else. No verdict "
        "here -- MATCH, DIVERGED or REFUSED -- says anything about:"),
    blind_spot_threads=(
        "  - any thread whose body ran no instrumented code: it leaves no "
        "fingerprint, so it is not among the compared"),
    blind_spot_outside=(
        "  - any code outside the instrumented units: dependency crates, "
        "the standard library, build scripts and proc macros, and every "
        "unit that fell back uninstrumented"),
    blind_spot_footprint=(
        "  - the recorder's own footprint: capturing values runs the "
        "program's own Debug impls inside the probe, so an instrument that "
        "changes the program leaves no mark on the fingerprint"),
    blind_spot_tasks="libtest's per-test threads and spawned threads",
    timeline_hint=("record again with `cargo sensorium --focus {qualname} "
                   "test` or `cargo sensorium --focus {qualname} run`; "
                   "per-statement capture has existed since 0.4.0 and is "
                   "opt-in at record time"),
    dbg_dialect="rust",
    # NOT the file stem the spec first proposed: Rust's printed listing
    # today is `module_name_for`'s dotted spelling and a closed record
    # quotes it, so the column keeps the spelling its output already has
    # (plan P8). `--at` gains the basename and the root-relative path for
    # every language, which is additive and moves nothing.
    site_spelling="module",
    # `sensorium-rt` declares `object_identity: false` (design 2026-09-06
    # section 4.2): no capture it writes carries one, so `flow --object` is
    # refused on its traces rather than answered on an address it never
    # recorded.
    identity_basis="none",
    # A focused Rust trace whose matched frames recorded no LINE would have
    # been told to run `sensorium run --focus`, which cannot read it.
    rerun_command="cargo sensorium{focus} {command}",
    command_key="cargo_args",
    interp_key="toolchain",
    interp_fmt="toolchain: {}",
    # A Rust trace carries `function` frames and nothing else today, and a
    # future `coroutine` there would be an `async fn` -- which is what the
    # contract's word already says. Nothing to rename.
    kind_labels=MappingProxyType({}),
    # Dispatched to `exceptions_rust` before `_language_refusal` is ever
    # read, so this column has no refusal to offer: what an older Rust
    # recording lacks is a RECORD, and `capabilities.err_flow` says so in
    # its own sentence (`v19-err-flow-capability-refusal`).
    exceptions_refusal=None,
    # Rust has no `del` and no handler binding to unbind. A name leaves
    # scope where the block that bound it ends, which is the shape the
    # converter's `unbound` row records (design 2026-09-12 section 5.5, R4).
    scope_exit_note=("at those sites it was not bound yet, or had gone out of "
                     "scope again -- a `let` is unbound",
                     "where the block that bound it ends"),
)

TYPESCRIPT = Terms(
    lang="typescript",
    task_noun="test",
    task_noun_plural="test(s)",
    stream_scope="tests",
    task_article="a",
    # Never "the program started none": a worker thread and a forked child
    # are each their own container with their own spool, so they exist and
    # are recorded -- as separate traces this one cannot link to. The clause
    # says which of those two facts this is (`capabilities.threads: false`).
    thread_origin=("as worker threads or forked children of the harness "
                   "(not witnessed: each is its own trace)"),
    # `ts run` starts the harness, and the harness starts the containers:
    # every trace is one container, one thread, and no thread in it is the
    # recorder's own.
    harness_thread=None,
    # Not "the name was unreadable": the title expression evaluated to
    # something that is not a string, so vitest itself has no name for this
    # test either (`typescript/HONESTY.md` section 2).
    unnamed_task="(unnamed: title not a string)",
    numbered_task_note=("test(s) whose title was not a string, which no "
                        "name can pick"),
    # vitest mints no name of its own: an unnamed test is unnamed, and
    # `.each` rows are renamed by the harness into names that ARE the
    # program's. There is no numbering scheme to read as "no name".
    default_name_note=None,
    # The Python and Rust shape, now that `refocus` IS this recorder's:
    # the sentence is about THIS call, which re-ran nothing, and it names
    # the command that would record a fresh invocation instead. Never
    # `sensorium run --focus`, which cannot read a TypeScript trace -- the
    # E7 needle is the fence, and `sensorium ts run --focus` is the
    # spelling that passes it.
    no_rerun_note=("no rerun was attempted; `sensorium ts run --focus "
                   "<file>:<qualname> -- <harness command>` will record a "
                   "fresh, UNVERIFIED invocation if that is what you want"),
    # What a TypeScript `refocus` verdict says nothing about BEYOND the
    # categorical block above it. Three of the four bound the RE-RUN
    # MECHANISM, which is this recorder's own and no other's: a harness
    # cannot be asked for one container, so the whole invocation re-runs
    # and the containers that are not the pair are re-executed without ever
    # being compared; harness set 1 is the enumerated exemption the
    # environment check makes for the pool's slot bookkeeping, counted and
    # named but never compared; and a container the program starts for
    # itself is recorded as a trace of its own that nothing links to this
    # pair. The fourth is the recorder's declared scope, as before.
    #
    # `arguments are not read in this version (capabilities.locals: false)`
    # is RETIRED with the fact it stated: rung 4 gave a focused site its
    # arguments, and a refocus always deepens the focus -- so the line had
    # been false on every trace a refocus produces.
    refocus_blind_spots=(
        "output not recorded (capabilities.output: false)",
        "the whole recorded invocation was re-run; its other containers "
        "were not compared and stay UNVERIFIED",
        "the harness's worker-slot variables (harness set 1) were not "
        "compared",
        "a worker thread or forked child of the program is its own trace, "
        "unlinked to this pair",
    ),
    blind_spot_scope=(
        "what sensorium sees at all: TypeScript and JavaScript files under "
        "the invocation's root that the transform edited. Nothing else. No "
        "verdict here -- MATCH, DIVERGED or REFUSED -- says anything "
        "about:"),
    blind_spot_threads=(
        "  - any container the program spawned itself: a worker thread or "
        "a child process records as its own trace, unlinked"),
    blind_spot_outside=(
        "  - any code outside the transformed files: node_modules, Node's "
        "own modules, the harness, and every file the transform excluded"),
    blind_spot_footprint=(
        "  - the recorder's own footprint: capturing values runs the "
        "program's own inspect customisations inside the probe, so an "
        "instrument that changes the program leaves no mark on the "
        "fingerprint"),
    blind_spot_tasks="tests",
    # `{mod}` is the file's basename, which is one of the spellings
    # `--focus` takes (`query/sites`), so the hint names a command a reader
    # can run as printed. A frame in an unfocused container reaches this
    # line, and so does one in a focused container whose function the focus
    # did not select -- the same sentence answers both, because in both the
    # fix is to record again naming this site.
    timeline_hint=("record again with `sensorium ts run --focus "
                   "{mod}:{qualname} -- <harness command>`; per-statement "
                   "capture is opt-in at record time"),
    dbg_dialect="inspect",
    # The one spelling `--focus` is typed in and `focus_matched` records,
    # so a reader who focused a function can ask `--at` about it in the
    # words they already used.
    site_spelling="rel",
    # A serial from a `WeakMap`, minted once per object and never reused
    # (`typescript/src/dbg.mjs`): two sightings of one serial ARE one
    # object, which is a stronger claim than Python's and needs no gap
    # analysis to qualify it.
    identity_basis="serial",
    rerun_command="sensorium ts run{focus} -- {command}",
    # The harness command as it was TYPED (R26) -- never the worker argv,
    # which every container of one invocation shares and which nobody ran
    # on purpose.
    command_key="harness_command",
    interp_key="node",
    interp_fmt="node {}",
    # JavaScript's words for the contract's kinds (`typescript/HONESTY.md`
    # section 1). `generator` is already JavaScript's own and is not
    # renamed -- which is why `tests/test_vocab.py` may not forbid that
    # word on a TypeScript trace the way it forbids `coroutine`.
    kind_labels=MappingProxyType({"coroutine": "async",
                                 "async_generator": "async generator"}),
    # Dispatched to `exceptions_typescript` before `_language_refusal` is
    # ever read, so this column has no refusal to offer either: what an
    # 0.1.x TypeScript recording lacks is a RECORD, and
    # `capabilities.err_flow` says so in its own sentence
    # (`v32-err-flow-typescript-capability-refusal`). The sentence that
    # stood here named the rules S5 rung 2 owed; rung 2 shipped them.
    exceptions_refusal=None,
    # JavaScript has no `del` either (`delete` removes a property, never a
    # binding). A block-scoped declaration leaves scope where its block
    # ends, which is what `declaredIn` unbinds -- and blind spot 39 is the
    # cost of unbinding the NAME rather than the scope.
    scope_exit_note=("at those sites it was not bound yet, or had gone out of "
                     "scope again -- a `let` or `const` is",
                     "unbound where the block that declared it ends"),
)

C = Terms(
    lang="c",
    task_noun="thread",
    task_noun_plural="thread(s)",
    stream_scope="threads",
    task_article="a",
    thread_origin="as OS threads (pthreads the program started)",
    # The driver spawns the recorded process. It does not start a thread
    # inside that process, so no thread is the recorder's own to exclude.
    harness_thread=None,
    unnamed_task="(unnamed thread)",
    numbered_task_note="thread(s) with no name",
    # A C thread has the name the program set, or none. Nothing in the
    # runtime mints a numbered stand-in to be read as "no name".
    default_name_note=None,
    no_rerun_note="no rerun was attempted; the C recorder has no refocus",
    refocus_blind_spots=(
        "output captured only for the process the driver spawned",
        "no line events",
    ),
    blind_spot_scope=(
        "what sensorium sees at all: C functions compiled with "
        "-finstrument-functions. Nothing else. No verdict here -- "
        "MATCH, DIVERGED or REFUSED -- says anything about:"),
    blind_spot_threads=(
        "  - any thread whose body ran no function compiled with "
        "-finstrument-functions: it leaves no fingerprint, so it is not "
        "among the compared"),
    blind_spot_outside=(
        "  - any code compiled without -finstrument-functions: libraries "
        "and every translation unit the build left uninstrumented"),
    blind_spot_footprint=(
        "  - the recorder's own footprint: the enter and exit hooks "
        "-finstrument-functions inserts, so an instrument that changes "
        "the program leaves no mark on the fingerprint"),
    blind_spot_tasks="threads",
    # This recorder writes no LINE events. The hint must not send a reader
    # to `sensorium run --focus` or `cargo sensorium --focus`, which do
    # not record a C trace.
    timeline_hint="the C recorder writes no LINE events",
    # Struct text is `dbg`. The `c` dialect treats that text as opaque, so
    # a literal inside it is not read as Rust Debug or as JavaScript.
    dbg_dialect="c",
    site_spelling="module",
    # No capture carries an object identity. `flow --object` is refused
    # rather than answered on an address this recorder never wrote.
    identity_basis="none",
    rerun_command="sensorium c run -- {command}",
    command_key="driver_command",
    interp_key="compiler",
    interp_fmt="compiler: {}",
    # `function` is already the word a C frame uses.
    kind_labels=MappingProxyType({}),
    # Dispatched to `exceptions_c` before `_language_refusal` is read.
    exceptions_refusal=None,
    # A name leaves scope where the block that bound it ends. C has no
    # `del` and no handler binding to unbind.
    scope_exit_note=("at those sites it was not bound yet, or had gone out of "
                     "scope again: a name leaves scope",
                     "where the block that bound it ends"),
)

# A process-tree trace from `sensorium gpu run`. No program events, so the
# words name the witnessed processes rather than borrowing Python's.
NATIVE = Terms(
    lang="native",
    task_noun="process",
    task_noun_plural="process(es)",
    stream_scope="processes",
    task_article="a",
    thread_origin="as OS threads of the witnessed process tree",
    harness_thread=None,
    unnamed_task="(unnamed process)",
    numbered_task_note="process(es) with no name",
    default_name_note=None,
    no_rerun_note="no rerun was attempted; a native GPU trace has no refocus",
    refocus_blind_spots=(
        "no program events",
        "GPU activity from CUPTI only",
    ),
    blind_spot_scope=(
        "what sensorium sees at all: a native process tree witnessed for "
        "GPU activity. Nothing else. No verdict here -- MATCH, DIVERGED "
        "or REFUSED -- says anything about:"),
    blind_spot_threads=(
        "  - any thread: a native GPU trace records no program events, so "
        "it leaves no fingerprint"),
    blind_spot_outside=(
        "  - any program code: this trace holds no CALL, RETURN, RAISE or "
        "HANDLED events"),
    blind_spot_footprint=(
        "  - the GPU witness's own footprint: CUPTI activity injection, so "
        "an instrument that changes timings leaves no mark on a fingerprint "
        "this trace does not have"),
    blind_spot_tasks="processes",
    timeline_hint="a native GPU trace writes no LINE events",
    dbg_dialect=None,
    site_spelling="module",
    identity_basis="none",
    rerun_command="sensorium gpu run -- {command}",
    command_key="argv",
    interp_key="recorder",
    interp_fmt="recorder: {}",
    kind_labels=MappingProxyType({}),
    exceptions_refusal=(
        "exceptions on a native trace need program events; this recording "
        "holds a process tree and a GPU witness, not CALL/RETURN/RAISE"),
    scope_exit_note=("at those sites it was not bound yet, or had gone out of "
                     "scope again: a name leaves scope",
                     "where the block that bound it ends"),
)

_TABLES = {PYTHON.lang: PYTHON, RUST.lang: RUST, TYPESCRIPT.lang: TYPESCRIPT,
           C.lang: C, NATIVE.lang: NATIVE}


def terms(trace) -> Terms:
    """The table for `trace`, read from the trace and from nothing else.

    STRICT since S5: a `lang` with no column raises `KeyError` rather than
    borrowing Python's words. Nothing reachable through the CLI can do
    that -- `db.open_trace` refuses an unknown `lang` before any command
    holds a `Trace` -- so a raise here is a programming error, and the
    fallback it replaces was a wrong ANSWER (see this module's header).
    """
    return _TABLES[trace.lang]


# Five of the nine are the same statement about any recorder and live here.
# The other four NAME A LANGUAGE, and are the trace's own (`vocab.Terms`):
# printed flat, this block told a reader of a Rust verdict that what
# sensorium sees is "Python code that this run traced" and that no thread
# started "through Python's own threading/_thread" -- the rung-1 provenance
# bug, on the one block whose whole job is to bound what a verdict claims.
_SHARED_BLIND_SPOTS = (
    "  - any child process, by any mechanism. Some are noticed and listed "
    "above; an empty list is NOT evidence that none ran",
    "  - any file the program read or wrote. Only SOURCE files are hashed, "
    "so config, fixtures, databases and inputs move unseen",
    # NOT "and nothing outside the environment is compared at all": source
    # contents, stdout/stderr and exit status are all compared, and the
    # source line saying so prints twelve lines above this block.
    "  - any environment variable this run did not compare; the ones it "
    "skipped are named above",
    "  - the clock, the network, and everything else the machine did",
)

# The task clause is not decoration: this version deliberately compares task
# streams as a multiset, so an order flip comes back MATCH. The thing a
# verdict is built on NOT looking at has to be stated on every verdict, or
# the MATCH reads as "the tasks ran the same way" -- and it has to be stated
# in the words of the recorder that ran them. `{tasks}` is the ONE part of
# this line that names a language; everything else is true of any recorder,
# which is why the line lives here and the noun lives in `Terms`.
_VALUES_BLIND_SPOT = (
    "  - argument and return values, per-line state, timing, the order "
    "threads ran in relative to one another, and the order {tasks} "
    "interleaved in: recorded, never compared")


def blind_spots(trace) -> tuple[str, ...]:
    """The categorical block for `trace`, in the order it prints.

    Order is the Python column's, unchanged: scope, children, threads,
    files, outside, environment, machine, values, footprint -- then any
    line the recorder adds for itself (`refocus_blind_spots`). A recorder
    with nothing to add contributes nothing, so the Python output is what
    it always was, character for character.
    """
    t = terms(trace)
    child, files, env, machine = _SHARED_BLIND_SPOTS
    values = _VALUES_BLIND_SPOT.format(tasks=t.blind_spot_tasks)
    return ((t.blind_spot_scope, child, t.blind_spot_threads, files,
             t.blind_spot_outside, env, machine, values,
             t.blind_spot_footprint)
            + tuple(f"  - {line}" for line in t.refocus_blind_spots))


def print_blind_spots(trace) -> None:
    """Printed on EVERY verdict, and CATEGORICAL on purpose.

    An earlier version listed the mechanisms sensorium cannot see. Two more
    arrived within a day -- a `multiprocessing` child spawned through
    `_posixsubprocess.fork_exec`, and a `COLUMNS` change hidden by the
    volatile denylist -- and the list was worse than useless for them: it
    read as EXHAUSTIVE, so a reader who checked it concluded their
    multiprocessing child had been witnessed. An enumeration that looks
    complete is more dangerous than no enumeration. Every line is bounded by
    what the instrument IS rather than by what has been thought of so far,
    so the block stays true when the next mechanism appears -- and `trace`
    is required rather than defaulted for the same reason `_refuse` requires
    it: no call site may reach this line without saying which recorder it is
    speaking for.
    """
    for line in blind_spots(trace):
        print(line)


def exit_phrase(meta: dict) -> str:
    """How the recorded process ended, with the basis on which that is
    known -- `0`, `0 (waited)`, `0 (on_exit)`, `signal 9 (waited)`,
    `signal 11 (on_exit)`, `unwitnessed`.

    `exit_status` may be NULL, and a null is not a status: rendered as
    `None` (which is what `.get` + f-string did) it reads as an exit code
    the program actually ended with. `exit_status_basis` is the key that
    tells the two apart (spec D4): "waited" means a parent -- the cargo
    runner shim -- called `wait` and read the status; "on_exit" means the
    status or the signal was read as the process ended, and the
    parenthetical names that basis; "unwitnessed" means nobody did, which
    is the state of every process a test spawned itself. Any other
    non-null basis is unwitnessed too.

    A trace with no basis key at all predates the distinction and is the
    Python recorder's, whose parent always waited; it renders exactly as it
    always has, `?` included (a run that never finalized has no status, and
    `?` is not a status either).
    """
    basis = meta.get("exit_status_basis")
    core = exit_brief(meta)
    # The basis is worth a word only where it says something the status does
    # not: `unwitnessed` already IS the basis, and a trace with no basis key
    # predates the distinction and must read exactly as it always did.
    # `on_exit` prints like `waited` (the status, or `signal N`) and names
    # its own basis.
    return f"{core} ({basis})" if basis in ("waited", "on_exit") else core


def exit_brief(meta: dict) -> str:
    """The same fact without the basis, for the one-line listing.

    `runs` gives every trace one dense row and the basis does not fit in it:
    `exit:0`, `exit:signal 9`, `exit:unwitnessed`. Nothing is hidden by the
    shortening -- `unwitnessed` is exactly the case where the basis is the
    whole answer, and it is the word printed. `info` is where `(waited)`
    belongs, beside the room to say what it means.
    """
    basis = meta.get("exit_status_basis")
    if basis is None:
        return f"{meta.get('exit_status', '?')}"
    if basis not in ("waited", "on_exit"):
        # Nobody waited and this is not an on_exit witness, so nothing
        # about the ending is known -- not the code, not the signal.
        # Printing a signal here would name a witness that does not exist.
        # `on_exit` is a witness: the status or `signal N`, same as
        # `waited`, without the parenthetical.
        return "unwitnessed"
    status = meta.get("exit_status")
    if status is not None:
        return f"{status}"
    signal = meta.get("exit_signal")
    if signal is not None:
        return f"signal {signal}"
    return "?"
