"""The records of the spikes run by hand (agent hosts design, sections 10 and 12).

Spikes S12 to S16 run on the owner's machine, from a checkout and with the owner's own credentials.
No job posts their runs as commit statuses, so each script writes its own record under
`docs/measurements/`, in the format that folder's README defines, with this module. It launches
nothing and needs the standard library and `git` only. The folder is on the import path: a script
imports it as `hosts_record`.

**What a spike declares.** A `Spike` is its id, its pass condition and, for each label its rows
carry, what the label's value may be: an enumeration (its sizes, stages, cases or outcomes) or a
pattern, for the version of a program. It also declares the reasons a run of its may be pending for,
and, when its pass condition is about more runs than one script takes, the runs it waits for.

    S13 = Spike(
        "S13",
        "One of forms 1 and 2 meets every condition of its row on the three systems",
        enumerations={"system": ("macos", "linux", "windows"), "form": ("1", "2")},
        patterns={"plugin": r"\\d+(\\.\\d+){3}", "openssh": r"\\d+\\.\\d+p\\d+"},
        reasons=("The machine was not at hand.",),
    )

**The commit.** A run's commit is the checkout's `HEAD`, which names the code that ran only if no
file under `spikes/` holds an uncommitted change. A script calls `require_committed()` at its start,
and `record_run` calls it again once it holds all it was given, just before it records: both refuse
while a file under `spikes/` is modified, staged or not yet tracked. A file that git was told to
ignore or not to look at is no exception, for `HEAD` does not hold it either. Only the bytecode
that the running Python keeps under `__pycache__` is, and only when it is what a tracked source
compiles to: it then runs nothing that `HEAD` does not hold. Bytecode with no such source, of
another Python or of other code is refused like any other file: remove it. A change elsewhere in
the checkout stops neither, so a record written a moment ago does not stop the next. A script whose
run is long reads `head_of()` at its start and gives it to `record_run` as `commit`: `HEAD` may
have moved since, and a run is then refused rather than recorded with a commit it did not run on.

**A run.** `record_run(spike, run, verdict, rows)` writes one run: its label, the day in UTC, the
commit, its verdict (`pass`, `fail` or `pending`, the last with a reason) and its rows, each
labelled with the run. A record that does not exist yet is made, with the spike's pass condition.
In a record that exists, the run takes the place of the run of its label and of every row that
names it; the other runs and their rows, the record's pass condition, a waiver and the prose after
the front matter stay as they are. The record's verdict is then the one its runs give by the
README's rule, unless the owner wrote `waived`, which stands.

**Several runs.** A script whose record has one run for each of several things, its sizes say, gives
them together, each a `Run`, to `record_runs`: they are written in the one step or not at all. A
record never holds some of them, with a verdict that the others would have changed.

**The runs a spike waits for.** By that rule a record whose every run passed has passed. A spike
whose pass condition needs several runs, one for each system, say, declares them all in `awaited`,
each with the reason it is pending for until it is taken:

    Spike("S13", ..., reasons=("not taken yet",), awaited={"macos": "not taken yet", "windows": "not taken yet"})

In the same write as a run, each of those the record holds no run of becomes a pending run with
its reason, the day and the commit of that write, and no row. So the first run of three that
passes leaves the record pending, and the run that is taken later replaces the pending one of its
label. A run the record already holds, whatever its verdict, stays as it is.

**What the runs say together.** A pass condition may ask of those runs something no one of them
can say: S13's asks that one form meets its row on the three systems, and three runs that each
passed with another form have not met it. A spike declares it in `together`, a `Together`: the row
and the label, the values the label may take, the label of one more run, and the reason that run
is pending for:

    Spike("S13", ..., together=Together("three-systems", "form_meets_its_row", "form", ("1", "2"), "not measured"))

No script takes that run. Each write makes it again from the rows the record then holds, in the
same step. For each value, the row is true when it is true in every run the spike waits for,
false when it is false in one of them, and has no row otherwise. The run passes when the row of
one value is true, fails when the row of every value is false, and is pending otherwise. So by
the README's rule the record passes only when each run passed and they agree on one value.

A pass condition may also ask something of every run that no run's own verdict reads: S13's asks
for the plugin's current release, which only the owner can say. A `Together` names such rows in
`needs`, each with the reason the run is pending for while the row is not true in every run the
spike waits for:

    Together(..., needs={"plugin_is_current_release": "the plugin is not confirmed as the current release"})

The run that would pass is then pending with that reason, and holds the row too, without a label:
true, false, or no row, by the same rule. A run that fails still fails.

The new record takes the old one's place in one step, so a write that fails leaves the record as
it was, and one writer at a time holds a record's folder, so two scripts that write at once each
keep the other's run. On a POSIX system the hold is a lock on the folder itself. Windows has none
on a folder: there it is a lock on one empty file of the system's temporary folder, named after
the record's folder, which the module makes and leaves (`_lock_of`).

**What reaches a record** (section 10). Numbers and outcomes from fixed lists, and nothing else a
spike observed:

- a row's value is a finite number (an `int` or a `float`) with its unit, or true or false, which
  has none;
- a label's value is a member of the enumeration the spike declares for that label, or, when the
  spike declares a pattern for the label, a value the pattern matches whole that is at most 32
  letters, digits and dots, as `1.2.764.0` or `9.6p1` is. A label the spike declares nothing for
  is refused, and so is `run`, which the module writes;
- the run's label and a row's and a label's name have the syntax the README gives them. The label
  is the script's or the owner's name for the run, as for the spikes that run as jobs;
- the reason of a pending run is one of the reasons the spike declares, as an outcome is: a
  sentence the script holds, never a line it read. A spike that declares none has no pending run.

Anything else is refused with `Refused`, before the file is written: a refused run leaves the
record as it was. No refusal repeats what git printed. As the design says, these checks are no
guarantee: a script still gives this module only what it declared.
"""

from __future__ import annotations

import errno
import hashlib
import importlib
import importlib.util
import marshal
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

try:
    import fcntl
except ImportError:
    # Only a POSIX system has it: Windows holds a record's folder with its own module (`_alone`).
    fcntl = None

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Iterable, Mapping


def _by_name(name: str) -> Any:
    """A module of the standard library that only some systems have, or None."""
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


# Windows' C runtime, which locks a part of a file. It is loaded by its name: its functions are
# declared for Windows alone.
msvcrt: Any = None if fcntl is not None else _by_name("msvcrt")

REPO = Path(__file__).resolve().parents[1]
# Where the scripts are, and where the records are, in a checkout.
SPIKES = "spikes"
FOLDER = Path("docs") / "measurements"

RUN_VERDICTS = ("pass", "fail", "pending")
# The syntax of the format (docs/measurements/README.md).
RECORD_ID = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
RUN_LABEL = re.compile(r"[a-z0-9-]+")
NAME = re.compile(r"[a-z][a-z0-9_]*")
COMMIT = re.compile(r"[0-9a-f]{40}")
# What a label's value is held to when a pattern admits it, whatever the pattern.
VERSION = re.compile(r"[A-Za-z0-9.]{1,32}")
# The variables that would have git read another repository than the checkout it is given.
_ELSEWHERE = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)


class Refused(ValueError):
    """What stops a script or a record: uncommitted spikes, or something a record does not hold."""


def _measurements() -> Any:
    """`tools/measurements/record.py`, which reads and writes the format. It is loaded from its
    file: its folder is not on the import path, and the replay tests have a module of its name."""
    spec = importlib.util.spec_from_file_location(
        "rhi_measurements_record", REPO / "tools" / "measurements" / "record.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("tools/measurements/record.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_FORMAT = _measurements()


@dataclass(frozen=True)
class Together:
    """What a spike's pass condition asks of the runs it waits for together: that the row `row`
    is true in each of them for one of the `values` of the label `label`. `run` is the label of
    the run that says so, which each write makes from the record's rows, and `reason` the one of
    the spike's reasons it is pending for. `needs` are the rows that must also be true in each of
    those runs before that run passes, each with the one of the spike's reasons it is pending for
    until then."""

    run: str
    row: str
    label: str
    values: Collection[str]
    reason: str
    needs: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Spike:
    """A spike as it declares itself: its id, its pass condition, and what each label of its rows
    may hold, as an enumeration of values or as the pattern of a program's version, the reasons a
    run of its may be pending for, the runs its pass condition waits for, each with the one of
    those reasons it is pending for until it is taken, and what the condition asks of those runs
    together, if it asks something."""

    id: str
    pass_condition: str
    enumerations: Mapping[str, Collection[str]] = field(default_factory=dict)
    patterns: Mapping[str, str] = field(default_factory=dict)
    reasons: Collection[str] = ()
    awaited: Mapping[str, str] = field(default_factory=dict)
    together: Together | None = None


@dataclass(frozen=True)
class Row:
    """One number or outcome of a run: a number with its unit, or true or false with none."""

    name: str
    value: float | bool
    unit: str | None = None
    labels: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Run:
    """One run as a script gives it: its label, its verdict, its rows and, for a pending one, its
    reason."""

    label: str
    verdict: str
    rows: Iterable[Row] = ()
    reason: str | None = None


def _git(checkout: Path, *arguments: str) -> str:
    """What a git command that changes nothing prints about the checkout. git writes a path in
    the bytes the file system gives it, UTF-8 on Windows whatever the terminal's code page: it is
    read as Python reads the name of a file, not in the locale's encoding."""
    environment = {name: value for name, value in os.environ.items() if name not in _ELSEWHERE}
    try:
        ran = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(checkout), *arguments],
            check=True,
            capture_output=True,
            env=environment,
        )
        return os.fsdecode(ran.stdout)
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        raise Refused("git cannot read the checkout") from None


def _cached(top: Path, path: str, tracked: Collection[str]) -> bool:
    """Whether an untracked file is the bytecode that this Python keeps of a tracked source, and is
    what that source compiles to: such a file runs nothing that `HEAD` does not hold."""
    try:
        # git names a file with `/` on every system, and Python its source with the system's own.
        source = importlib.util.source_from_cache(path).replace(os.sep, "/")
        if source not in tracked:
            return False
        tags = PurePosixPath(path).name.split(".")[2:-1]  # `opt-1` in `name.cpython-313.opt-1.pyc`
        level = int(tags[0].removeprefix("opt-")) if tags else 0
        code = compile((top / source).read_bytes(), source, "exec", dont_inherit=True, optimize=level)
        held = (top / path).read_bytes()
        return held[:4] == importlib.util.MAGIC_NUMBER and marshal.loads(held[16:]) == code
    except (OSError, ValueError, EOFError, TypeError, SyntaxError, NotImplementedError):
        return False


def require_committed(checkout: Path = REPO) -> None:
    """Refuses while a file of the checkout under `spikes/` is modified, staged or not yet tracked:
    `HEAD` would not name the code that runs. A script calls it at its start."""
    top = Path(_git(checkout, "rev-parse", "--show-toplevel").removesuffix("\n"))
    changed = _git(top, "status", "--porcelain", "-z", "--untracked-files=no", "--", SPIKES)
    # Every file git does not track, whatever an ignore rule says of it.
    untracked = _git(top, "ls-files", "-z", "--others", "--", SPIKES).split("\0")
    # A file git was told not to look at (`H` is a file it does look at) shows no change it holds.
    seen = [entry for entry in _git(top, "ls-files", "-z", "-v", "--", SPIKES).split("\0") if entry]
    tracked = {entry[2:] for entry in seen}
    if (
        changed
        or any(entry[:2] != "H " for entry in seen)
        or any(path and not _cached(top, path, tracked) for path in untracked)
    ):
        raise Refused(
            "a file under spikes/ is modified, staged or not tracked: commit it, or remove the "
            "bytecode that is not of its source, then run again"
        )


def head_of(checkout: Path = REPO) -> str:
    """The commit a run is recorded with: the checkout's `HEAD`."""
    commit = _git(checkout, "rev-parse", "HEAD").strip()
    if not COMMIT.fullmatch(commit):
        raise Refused("the checkout's HEAD is not a full commit id")
    return commit


# What a script gives is checked and written as the plain value it holds, taken once with the
# method of `str`, `int` or `float` itself: a class of the script's own (an enumeration of texts or
# of numbers, say) is written as its value, not by its name, and no method it defines stands between
# the check of a value and the value written.


def _plain(value: object) -> str | None:
    """A text as the plain text it holds, or None for what is no text."""
    try:
        return str.__str__(value) if isinstance(value, str) else None
    except TypeError:
        return None


def _number(value: object) -> float | None:
    """A number as the plain number it holds, if TOML holds it: a finite `float` or an `int` of
    64 bits. None for anything else, true and false too."""
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            whole = int.__int__(value)
            return whole if -(2**63) <= whole < 2**63 else None
        if isinstance(value, float):
            number = float.__float__(value)
            return number if math.isfinite(number) else None
    except TypeError:
        pass
    return None


def _text(value: object) -> str | None:
    """A text that is not blank, as the plain text, or None."""
    text = _plain(value)
    return text if text is not None and text.strip() else None


def admitted(spike: Spike, label: str, value: object) -> bool:
    """Whether a label of the spike may hold a value: a member of the label's enumeration, or a
    whole match of the label's pattern that has the shape of a version."""
    name, text = _plain(label), _text(value)
    if name is None or text is None:
        return False
    members = spike.enumerations.get(name, ())
    if not isinstance(members, str) and any(_plain(member) == text for member in members):
        return True
    pattern = spike.patterns.get(name)
    return pattern is not None and VERSION.fullmatch(text) is not None and re.fullmatch(pattern, text) is not None


def _run_table(spike: Spike, run: str, verdict: str, reason: str | None) -> dict[str, Any]:
    """A run's table but for its day and its commit, or the refusal of what a run does not hold."""
    label, outcome = _plain(run), _plain(verdict)
    if label is None or not RUN_LABEL.fullmatch(label):
        raise Refused("the run's label is not lower-case letters, digits and hyphens")
    if outcome not in RUN_VERDICTS:
        raise Refused("the run's verdict is not pass, fail or pending")
    table = {"run": label, "verdict": outcome}
    if outcome != "pending":
        if reason is not None:
            raise Refused("only a pending run gives a reason")
        return table
    text, reasons = _text(reason), spike.reasons
    if text is None or isinstance(reasons, str) or not any(_plain(declared) == text for declared in reasons):
        raise Refused("a pending run gives one of the reasons its spike declares")
    return table | {"reason": text}


def _waited_for(spike: Spike) -> list[dict[str, Any]]:
    """The pending run of each label the spike waits for, but for its day and its commit, or the
    refusal of what a run does not hold."""
    try:
        awaited = dict(spike.awaited)
    except (TypeError, ValueError):
        raise Refused("the runs a spike waits for are not labels, each with its reason") from None
    return [_run_table(spike, other, "pending", why) for other, why in awaited.items()]


def _row_tables(spike: Spike, run: str, rows: Iterable[Row]) -> list[dict[str, Any]]:
    """The rows' tables, each labelled with the run, or the refusal of the first row that a
    record does not hold."""
    tables: list[dict[str, Any]] = []
    seen: set[tuple[str, frozenset[tuple[str, str]]]] = set()
    for row in rows:
        name, value, given_unit = _plain(row.name), row.value, row.unit
        if name is None or not NAME.fullmatch(name):
            raise Refused("a row's name is not lower-case letters, digits and underscores after a letter")
        table: dict[str, Any] = {"name": name}
        number, unit = _number(value), _text(given_unit)
        if value is True or value is False:
            if given_unit is not None:
                raise Refused("true or false has no unit")
            table["value"] = value
        elif number is not None:
            if unit is None:
                raise Refused("a number has no unit")
            table |= {"value": number, "unit": unit}
        else:
            raise Refused("a row's value is not a finite number or true or false")
        labels = {"run": run}
        for given_label, given in row.labels.items():
            label, text = _plain(given_label), _plain(given)
            if label is None or label == "run" or not NAME.fullmatch(label):
                raise Refused("a label's name is not one a row may give")
            if text is None or not admitted(spike, label, text):
                raise Refused("a label's value is neither in the enumeration nor a version its spike declares")
            labels[label] = text
        identity = (name, frozenset(labels.items()))
        if identity in seen:
            raise Refused("two rows of the run have one name and the same labels")
        seen.add(identity)
        tables.append({**table, "labels": labels})
    return tables


def _replaced(tables: list[dict[str, Any]], new: list[dict[str, Any]], old: list[bool]) -> list[dict[str, Any]]:
    """The tables without the old ones, and the new ones where the first of those was."""
    place = old.index(True) if True in old else len(tables)
    return [*tables[:place], *new, *(table for table, gone in zip(tables[place:], old[place:], strict=True) if not gone)]


def _put_run(held: dict[str, Any], table: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Puts a run into a record, in the place of the run of its label and of every row that names it."""
    label, runs_held, rows_held = table["run"], held["runs"], held["rows"]
    held["runs"] = _replaced(runs_held, [table], [other.get("run") == label for other in runs_held])
    held["rows"] = _replaced(
        rows_held,
        rows,
        [isinstance(row.get("labels"), dict) and row["labels"].get("run") == label for row in rows_held],
    )


def _asked_together(
    spike: Spike, taken: Collection[str]
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], list[tuple[dict[str, Any], dict[str, Any]]]] | None:
    """What a spike asks of its runs together, as plain values: the pending run that says so but
    for its day and its commit, the labels of the runs it is asked of, its row for each value
    of the label, here true, and each row it also needs, here true, with the pending run of its
    reason. None for a spike that asks nothing, and the refusal of what a record does not hold."""
    asked = spike.together
    if asked is None:
        return None
    pending = _run_table(spike, asked.run, "pending", asked.reason)
    awaited = [other["run"] for other in _waited_for(spike)]
    values = asked.values
    if not awaited or pending["run"] in awaited or pending["run"] in taken or isinstance(values, str):
        raise Refused("what a spike asks of its runs together names a run of its own and the runs it waits for")
    rows = _row_tables(spike, pending["run"], [Row(asked.row, True, labels={asked.label: value}) for value in values])
    if not rows:
        raise Refused("what a spike asks of its runs together names the values of a label")
    try:
        needs = dict(asked.needs)
    except (TypeError, ValueError):
        raise Refused("the rows a spike also needs of its runs are not names, each with its reason") from None
    if asked.row in needs:
        raise Refused("the rows a spike also needs of its runs are other rows than the one it asks of them")
    also = [
        (need, _run_table(spike, pending["run"], "pending", why))
        for need, why in zip(_row_tables(spike, pending["run"], [Row(name, True) for name in needs]), needs.values())
    ]
    return pending, awaited, rows, also


def _all_true(values: list[Any]) -> bool | None:
    """False when one of the values is false, true when each is true, and None otherwise: a
    number is neither."""
    if any(value is False for value in values):
        return False
    return True if all(value is True for value in values) else None


def _said_together(
    held: Mapping[str, Any],
    pending: dict[str, Any],
    awaited: list[str],
    rows: list[dict[str, Any]],
    also: list[tuple[dict[str, Any], dict[str, Any]]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The run that says what a record's runs say together, and its rows: for each value of the
    label, true when the row is true in each run asked, false when it is false in one, and no row
    otherwise. It passes when one is true, fails when each is false, and is pending otherwise.
    Each row it also needs is judged the same way: a run that would pass is pending, with that
    row's reason, while one of them is not true."""

    def said(row: dict[str, Any], run: str) -> bool | None:
        wanted = row["labels"] | {"run": run}
        found = [
            other.get("value")
            for other in held["rows"]
            if other.get("name") == row["name"]
            and isinstance(other.get("labels"), dict)
            and all(other["labels"].get(label) == value for label, value in wanted.items())
        ]
        return _all_true(found) if found else None

    judged = [(row, _all_true([said(row, run) for run in awaited])) for row in rows]
    met = [value for _, value in judged]
    table = pending
    if any(value is True for value in met):
        table = {"run": pending["run"], "verdict": "pass"}
    elif all(value is False for value in met):
        table = {"run": pending["run"], "verdict": "fail"}
    for need, waiting in also:
        needed = _all_true([said(need, run) for run in awaited])
        judged.append((need, needed))
        if needed is not True and table.get("verdict") == "pass":
            table = waiting
    return table, [row | {"value": value} for row, value in judged if value is not None]


def _held(identity: str, condition: str, path: Path) -> tuple[dict[str, Any], str]:
    """The record a file holds and the prose after it, each byte of it, or a new record of the
    spike, with its pass condition and no prose."""
    if path.exists():
        held, prose = _FORMAT.read(path.read_bytes().decode("utf-8"))
        if held.get("id") != identity:
            raise Refused("an existing file is the record of another measurement")
        return held, prose
    return {"id": identity, "pass_condition": condition, "runs": [], "rows": []}, ""


def _lock_of(folder: Path) -> Path:
    """The file that stands for a folder of records where a folder cannot be locked: one of the
    system's temporary folder, named after the folder's whole path as that system compares it.
    It is empty and is left there: removing it would let two writers each hold a file of the name."""
    name = hashlib.sha256(os.path.normcase(str(folder)).encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return Path(tempfile.gettempdir()) / f"rhi-records-{name}.lock"


@contextmanager
def _alone(folder: Path) -> Generator[None]:
    """One writer at a time in a folder of records: a second one waits here, then reads what the
    first one wrote. A POSIX system locks the folder. Windows locks the first byte of the file
    that stands for it (`_lock_of`): its lock waits ten seconds and then gives up, so it is asked
    for again until it is given. A system with neither holds nothing."""
    if fcntl is not None:
        held = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(held, fcntl.LOCK_EX)
            yield
        finally:
            os.close(held)
        return
    if msvcrt is None:
        yield
        return
    held = os.open(_lock_of(folder), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while True:
            try:
                os.lseek(held, 0, os.SEEK_SET)
                msvcrt.locking(held, msvcrt.LK_LOCK, 1)
                break
            except OSError as error:
                if error.errno not in (errno.EDEADLK, errno.EACCES):
                    raise
        try:
            yield
        finally:
            with suppress(OSError):
                os.lseek(held, 0, os.SEEK_SET)
                msvcrt.locking(held, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(held)


def _put(path: Path, content: bytes) -> None:
    """Puts a record's new content in the place of the old in one step: it is written whole to a
    file beside the record first, so a write that fails leaves the record as it was."""
    beside = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with open(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666), "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if path.exists():
            shutil.copymode(path, beside)
        os.replace(beside, path)
    finally:
        beside.unlink(missing_ok=True)


def record_run(
    spike: Spike,
    run: str,
    verdict: str,
    rows: Iterable[Row] = (),
    *,
    reason: str | None = None,
    checkout: Path = REPO,
    record: Path | None = None,
    commit: str | None = None,
) -> Path:
    """Writes one run of a spike into its record, `docs/measurements/<id in lower case>.md` of the
    checkout unless another file is given, and returns the file. `Refused`, with nothing written,
    for uncommitted spikes, for what the module's text lists and, when the script gives the
    `commit` its run started on, for a checkout whose `HEAD` is another."""
    return record_runs(spike, [Run(run, verdict, rows, reason)], checkout=checkout, record=record, commit=commit)


def record_runs(
    spike: Spike,
    runs: Iterable[Run],
    *,
    checkout: Path = REPO,
    record: Path | None = None,
    commit: str | None = None,
) -> Path:
    """Writes the runs of a spike into its record in one step, as `record_run` writes one, and
    returns the file. `Refused`, with nothing written, when any of them is, when two have one
    label and when there is none."""
    identity, condition = _plain(spike.id), _text(spike.pass_condition)
    if identity is None or not RECORD_ID.fullmatch(identity):
        raise Refused("the spike's id is not letters, digits and hyphens after a letter")
    if condition is None:
        raise Refused("the spike has no pass condition")
    new: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for run in list(runs):
        table = _run_table(spike, run.label, run.verdict, run.reason)
        label = table["run"]
        if label in new:
            raise Refused("two runs have one label")
        new[label] = (table, _row_tables(spike, label, list(run.rows)))
    if not new:
        raise Refused("no run is given")
    waited_for = _waited_for(spike)
    together = _asked_together(spike, new)
    # Everything the script gives is held by now: none of its code runs between this check and the write.
    require_committed(checkout)

    path = record if record is not None else checkout / FOLDER / f"{identity.lower()}.md"
    target = path.resolve()  # a record that is a link stays one
    target.parent.mkdir(parents=True, exist_ok=True)
    with _alone(target.parent):
        try:
            held, prose = _held(identity, condition, target)
            require_committed(checkout)  # again: the wait for another writer may have been long
            head = head_of(checkout)
            if commit is not None and head != commit:
                raise Refused("the checkout's HEAD is not the commit the run started on")
            stamp = {"date": datetime.now(UTC).date(), "commit": head}
            for table, new_rows in new.values():
                _put_run(held, table | stamp, new_rows)
            # The runs the spike waits for and the record does not hold: pending, with no row.
            labels = {other.get("run") for other in held["runs"]}
            held["runs"] = [*held["runs"], *(other | stamp for other in waited_for if other["run"] not in labels)]
            # What the runs the record now holds say together, made again at each write.
            if together is not None:
                table, said = _said_together(held, *together)
                _put_run(held, table | stamp, said)
            if held.get("verdict") != "waived":  # only the owner writes a waiver, and it stands
                held["verdict"] = _FORMAT.verdict_of([other.get("verdict") for other in held["runs"]])
            content = (_FORMAT.written(held) + prose).encode("utf-8")
        except Refused:
            raise
        except ValueError:  # the tool's refusal of a file it cannot write back whole, or text UTF-8 does not hold
            raise Refused("an existing file is not a measurement record, or a text of the run is not Unicode") from None
        _put(target, content)
    return path
