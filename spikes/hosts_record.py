"""The records of the spikes run by hand (agent hosts design, sections 10 and 12).

Spikes S12 to S16 run on the owner's machine, from a checkout and with the owner's own credentials.
No job posts their runs as commit statuses, so each script writes its own record under
`docs/measurements/`, in the format that folder's README defines, with this module. It launches
nothing and needs the standard library and `git` only. The folder is on the import path: a script
imports it as `hosts_record`.

**What a spike declares.** A `Spike` is its id, its pass condition and, for each label its rows
carry, what the label's value may be: an enumeration (its sizes, stages, cases or outcomes) or a
pattern, for the version of a program.

    S13 = Spike(
        "S13",
        "One of forms 1 and 2 meets every condition of its row on the three systems",
        enumerations={"system": ("macos", "linux", "windows"), "form": ("1", "2")},
        patterns={"plugin": r"\\d+(\\.\\d+){3}", "openssh": r"\\d+\\.\\d+p\\d+"},
    )

**The commit.** A run's commit is the checkout's `HEAD`, which names the code that ran only if no
file under `spikes/` holds an uncommitted change. A script calls `require_committed()` at its start,
and `record_run` calls it again before it records: both refuse while a file under `spikes/` is
modified, staged or not yet tracked. A change elsewhere in the checkout stops neither, so a record
written a moment ago does not stop the next.

**A run.** `record_run(spike, run, verdict, rows)` writes one run: its label, the day in UTC, the
commit, its verdict (`pass`, `fail` or `pending`, the last with a reason) and its rows, each
labelled with the run. A record that does not exist yet is made, with the spike's pass condition.
In a record that exists, the run takes the place of the run of its label and of every row that
names it; the other runs and their rows, the record's pass condition, a waiver and the prose after
the front matter stay as they are. The record's verdict is then the one its runs give by the
README's rule, unless the owner wrote `waived`, which stands.

**What reaches a record** (section 10). Numbers and outcomes from fixed lists, and nothing else a
spike observed:

- a row's value is a finite number with its unit, or true or false, which has none;
- a label's value is a member of the enumeration the spike declares for that label, or, when the
  spike declares a pattern for the label, a value the pattern matches whole that is at most 32
  letters, digits and dots, as `1.2.764.0` or `9.6p1` is. A label the spike declares nothing for
  is refused, and so is `run`, which the module writes;
- the run's label and a row's and a label's name have the syntax the README gives them. The label
  is the script's or the owner's name for the run, as for the spikes that run as jobs;
- the reason of a pending run is the script's own words, never a line it read: one line of at most
  80 letters, digits, spaces, commas, hyphens and apostrophes.

Anything else is refused with `Refused`, before the file is written: a refused run leaves the
record as it was. No refusal repeats what git printed. As the design says, these checks are no
guarantee: a script still gives this module only what it declared.
"""

from __future__ import annotations

import importlib.util
import math
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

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
REASON = re.compile(r"(?=.{1,80}\Z)[A-Za-z0-9]+(?:[ ,'-]+[A-Za-z0-9]+)*")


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
class Spike:
    """A spike as it declares itself: its id, its pass condition, and what each label of its rows
    may hold, as an enumeration of values or as the pattern of a program's version."""

    id: str
    pass_condition: str
    enumerations: Mapping[str, Collection[str]] = field(default_factory=dict)
    patterns: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Row:
    """One number or outcome of a run: a number with its unit, or true or false with none."""

    name: str
    value: float | bool
    unit: str | None = None
    labels: Mapping[str, str] = field(default_factory=dict)


def _git(checkout: Path, *arguments: str) -> str:
    try:
        ran = subprocess.run(["git", "-C", str(checkout), *arguments], check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        raise Refused("git cannot read the checkout") from None
    return ran.stdout


def require_committed(checkout: Path = REPO) -> None:
    """Refuses while a file of the checkout under `spikes/` is modified, staged or not yet tracked:
    `HEAD` would not name the code that runs. A script calls it at its start."""
    if _git(checkout, "status", "--porcelain", "--untracked-files=all", "--", f":(top){SPIKES}").strip():
        raise Refused("a file under spikes/ holds an uncommitted change: commit it, then run again")


def head_of(checkout: Path = REPO) -> str:
    """The commit a run is recorded with: the checkout's `HEAD`."""
    commit = _git(checkout, "rev-parse", "HEAD").strip()
    if not COMMIT.fullmatch(commit):
        raise Refused("the checkout's HEAD is not a full commit id")
    return commit


def _is(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def admitted(spike: Spike, label: str, value: object) -> bool:
    """Whether a label of the spike may hold a value: a member of the label's enumeration, or a
    whole match of the label's pattern that has the shape of a version."""
    if not isinstance(value, str) or not value.strip():
        return False
    members = spike.enumerations.get(label, ())
    if not isinstance(members, str) and value in members:
        return True
    pattern = spike.patterns.get(label)
    return pattern is not None and _is(VERSION, value) and re.fullmatch(pattern, value) is not None


def _run_table(run: str, verdict: str, reason: str | None) -> dict[str, Any]:
    """A run's table but for its day and its commit, or the refusal of what a run does not hold."""
    if not _is(RUN_LABEL, run):
        raise Refused("the run's label is not lower-case letters, digits and hyphens")
    if verdict not in RUN_VERDICTS:
        raise Refused("the run's verdict is not pass, fail or pending")
    if verdict != "pending":
        if reason is not None:
            raise Refused("only a pending run gives a reason")
        return {"run": run, "verdict": verdict}
    if not _is(REASON, reason):
        raise Refused("a pending run gives its reason, in a line of at most 80 plain characters")
    return {"run": run, "verdict": verdict, "reason": reason}


def _row_tables(spike: Spike, run: str, rows: Iterable[Row]) -> list[dict[str, Any]]:
    """The rows' tables, each labelled with the run, or the refusal of the first row that a
    record does not hold."""
    tables: list[dict[str, Any]] = []
    seen: set[tuple[str, frozenset[tuple[str, str]]]] = set()
    for row in rows:
        if not _is(NAME, row.name):
            raise Refused("a row's name is not lower-case letters, digits and underscores after a letter")
        table: dict[str, Any] = {"name": row.name, "value": row.value}
        if isinstance(row.value, bool):
            if row.unit is not None:
                raise Refused("true or false has no unit")
        elif isinstance(row.value, int) or (isinstance(row.value, float) and math.isfinite(row.value)):
            if not isinstance(row.unit, str) or not row.unit.strip():
                raise Refused("a number has no unit")
            table["unit"] = row.unit
        else:
            raise Refused("a row's value is not a finite number or true or false")
        labels = {"run": run}
        for label, value in row.labels.items():
            if label == "run" or not _is(NAME, label):
                raise Refused("a label's name is not one a row may give")
            if not admitted(spike, label, value):
                raise Refused("a label's value is neither in the enumeration nor a version its spike declares")
            labels[label] = str(value)
        identity = (row.name, frozenset(labels.items()))
        if identity in seen:
            raise Refused("two rows of the run have one name and the same labels")
        seen.add(identity)
        tables.append({**table, "labels": labels})
    return tables


def _replaced(tables: list[dict[str, Any]], new: list[dict[str, Any]], old: list[bool]) -> list[dict[str, Any]]:
    """The tables without the old ones, and the new ones where the first of those was."""
    place = old.index(True) if True in old else len(tables)
    return [*tables[:place], *new, *(table for table, gone in zip(tables[place:], old[place:], strict=True) if not gone)]


def _held(spike: Spike, path: Path) -> tuple[dict[str, Any], str]:
    """The record a file holds and the prose after it, or a new record of the spike and none."""
    if path.exists():
        held, prose = _FORMAT.read(path.read_text(encoding="utf-8"))
        if held.get("id") != spike.id:
            raise Refused("an existing file is the record of another measurement")
        return held, prose
    if not isinstance(spike.pass_condition, str) or not spike.pass_condition.strip():
        raise Refused("a new record has no pass condition")
    return {"id": spike.id, "pass_condition": spike.pass_condition, "runs": [], "rows": []}, ""


def record_run(
    spike: Spike,
    run: str,
    verdict: str,
    rows: Iterable[Row] = (),
    *,
    reason: str | None = None,
    checkout: Path = REPO,
    record: Path | None = None,
) -> Path:
    """Writes one run of a spike into its record, `docs/measurements/<id in lower case>.md` of the
    checkout unless another file is given, and returns the file. `Refused`, with nothing written,
    for uncommitted spikes and for what the module's text lists."""
    require_committed(checkout)
    if not _is(RECORD_ID, spike.id):
        raise Refused("the spike's id is not letters, digits and hyphens after a letter")
    entry = _run_table(run, verdict, reason) | {"date": datetime.now(UTC).date(), "commit": head_of(checkout)}
    new_rows = _row_tables(spike, run, rows)

    path = record if record is not None else checkout / FOLDER / f"{spike.id.lower()}.md"
    try:
        held, prose = _held(spike, path)
        runs, held_rows = held["runs"], held["rows"]
        held["runs"] = _replaced(runs, [entry], [table.get("run") == run for table in runs])
        held["rows"] = _replaced(
            held_rows,
            new_rows,
            [isinstance(row.get("labels"), dict) and row["labels"].get("run") == run for row in held_rows],
        )
        if held.get("verdict") != "waived":  # only the owner writes a waiver, and it stands
            held["verdict"] = _FORMAT.verdict_of([table.get("verdict") for table in held["runs"]])
        text = _FORMAT.written(held) + prose
    except Refused:
        raise
    except ValueError:  # the tool's refusal of a file it cannot write back whole
        raise Refused("an existing file is not a measurement record") from None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
