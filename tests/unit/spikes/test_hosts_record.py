"""The records of the spikes run by hand (`spikes/hosts_record.py`): the format a record is written
in, what a record refuses, a run replaced, the runs a spike waits for and what they say together,
the uncommitted spikes that stop a script and a record,
and the record kept whole by a write that fails or that overlaps another, and the module on a
system that is not POSIX, as S13's client run needs it on Windows: its start check, and its hold
on a record's folder. The checkout is a temporary git repository; no number here is a measurement.
"""

from __future__ import annotations

import fcntl
import importlib.util
import locale
import os
import py_compile
import resource
import signal
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime
from enum import IntEnum
from pathlib import Path
from threading import Barrier, BrokenBarrierError
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from hosts_record import Refused, Row, Run, Spike, Together, record_run, record_runs, require_committed

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO = Path(__file__).resolve().parents[3]
NOT_FINISHED, NOT_AT_HAND = "The hour's wait was not finished.", "The Linux machine was not at hand."
SPIKE = Spike(
    "S13",
    # The separator ends a line for a reader of lines: the record holds it and still parses.
    "One form meets every condition of its row\u2028on the three systems",
    enumerations={"system": ("macos", "linux", "windows"), "form": ("1", "2")},
    patterns={"plugin": r"\d+(\.\d+){3}", "openssh": r"\d+\.\d+p\d+", "build": r"[\w.-]+"},
    reasons=(NOT_FINISHED, NOT_AT_HAND),
)
PROSE = b"\r\nThe run on Linux is the owner's second.\r\n\r\nIt took an hour.\r\n"


class Wait(IntEnum):
    HOUR = 60


class Unbounded(float):
    """A number of a script's own class, whose conversion gives another number than it holds."""

    def __float__(self) -> float:
        return float("inf")


def measurement_format() -> Any:
    """The format's own test, `tests/unit/test_measurements.py`."""
    spec = importlib.util.spec_from_file_location("measurement_format", REPO / "tests/unit/test_measurements.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(checkout: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=checkout, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout with one commit: a script under `spikes/` and a file outside it, and the bytecode
    Python keeps of the script, which git ignores and which stops nothing. No git variable of the
    caller (a hook sets several) and no user or system git configuration reaches it."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    path = tmp_path / "checkout"
    (path / "spikes").mkdir(parents=True)
    (path / "spikes" / "s13.py").write_text("# the script\n", encoding="utf-8")
    (path / "notes.md").write_text("Notes.\n", encoding="utf-8")
    (path / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    py_compile.compile(str(path / "spikes" / "s13.py"), doraise=True)
    return path


def record_of(path: Path) -> dict[str, Any]:
    return measurement_format().front_matter(path.read_text(encoding="utf-8"))


def rows_of(record: dict[str, Any], run: str) -> list[dict[str, Any]]:
    return [row for row in record["rows"] if row["labels"]["run"] == run]


def today() -> date:
    return datetime.now(UTC).date()


def test_a_record_meets_the_format(checkout: Path) -> None:
    head = git(checkout, "rev-parse", "HEAD").strip()
    days = [today()]
    path = record_run(
        SPIKE,
        "macos",
        "pass",
        [
            Row("copy_speed", 81.5, "MiB/s", {"system": "macos", "form": "1"}),
            Row("known_hosts_read", True, labels={"system": "macos", "form": "1"}),
        ],
        checkout=checkout,
    )
    days.append(today())
    assert path == checkout / "docs" / "measurements" / "s13.md"
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []

    # A number that an enumeration names is written as the number.
    waited = [Row("quiet_minutes", Wait.HOUR, "min", {"system": "linux"})]
    record_run(SPIKE, "linux", "pending", waited, reason=NOT_FINISHED, checkout=checkout)
    days.append(today())
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
    record = record_of(path)
    assert (record["id"], record["pass_condition"], record["verdict"]) == ("S13", SPIKE.pass_condition, "pending")
    macos, linux = record["runs"]
    assert macos == {"run": "macos", "date": macos["date"], "commit": head, "verdict": "pass"}
    assert linux == {"run": "linux", "date": linux["date"], "commit": head, "verdict": "pending", "reason": NOT_FINISHED}
    # Each run has the day of its own write, whichever side of midnight that was.
    assert macos["date"] in days[:2]
    assert linux["date"] in days[1:]
    assert rows_of(record, "macos") == [
        {
            "name": "copy_speed",
            "value": 81.5,
            "unit": "MiB/s",
            "labels": {"run": "macos", "system": "macos", "form": "1"},
        },
        {"name": "known_hosts_read", "value": True, "labels": {"run": "macos", "system": "macos", "form": "1"}},
    ]
    assert rows_of(record, "linux") == [
        {"name": "quiet_minutes", "value": 60, "unit": "min", "labels": {"run": "linux", "system": "linux"}}
    ]


def test_what_a_record_refuses(checkout: Path) -> None:
    path = record_run(SPIKE, "macos", "pass", [Row("copy_speed", 81.5, "MiB/s")], checkout=checkout)
    written = path.read_bytes()
    refused = {
        "a text value": Row("copy_speed", "fast", "MiB/s"),  # ty: ignore[invalid-argument-type] - what is refused
        "a value that is not a number": Row("copy_speed", float("nan"), "MiB/s"),
        "an infinite value": Row("copy_speed", float("inf"), "MiB/s"),
        "a number with no unit": Row("copy_speed", 81.5),
        "a value outside its enumeration": Row("copy_speed", 81.5, "MiB/s", {"system": "solaris"}),
        "a label the spike does not declare": Row("copy_speed", 81.5, "MiB/s", {"host": "linux"}),
        "a partial match of its pattern": Row("copy_speed", 81.5, "MiB/s", {"plugin": "1.2.764.0beta"}),
        "a pattern's match inside a value": Row("copy_speed", 81.5, "MiB/s", {"openssh": "OpenSSH9.6p1"}),
        "a character that is no letter, digit or dot": Row("copy_speed", 81.5, "MiB/s", {"build": "1.2-rc_1"}),
        "more than 32 characters": Row("copy_speed", 81.5, "MiB/s", {"build": "1" * 33}),
    }
    for case, row in refused.items():
        with pytest.raises(Refused):
            record_run(SPIKE, "linux", "pass", [Row("quiet_minutes", 60, "min"), row], checkout=checkout)
        assert path.read_bytes() == written, case
    # A pending run's reason is one the spike declares, never a line the script read.
    for reason in ("ssh: connect to host example.com port 22: Connection refused", NOT_AT_HAND[:-1], None):
        with pytest.raises(Refused):
            record_run(SPIKE, "linux", "pending", reason=reason, checkout=checkout)
        assert path.read_bytes() == written, reason
    # A refused first run makes no record.
    absent = checkout / "docs" / "measurements" / "s14.md"
    with pytest.raises(Refused):
        record_run(Spike("S14", "Each, on ten hosts"), "first", "pass", [Row("hosts", 10)], checkout=checkout)
    assert not absent.exists()

    versions = {"plugin": "1.2.764.0", "openssh": "9.6p1", "build": "1" * 32}
    record_run(SPIKE, "linux", "pass", [Row("copy_speed", 80, "MiB/s", versions)], checkout=checkout)
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
    assert rows_of(record_of(path), "linux")[0]["labels"] == {"run": "linux", **versions}

    # The number checked is the number written: no conversion of the script's stands between them.
    record_run(SPIKE, "linux", "pass", [Row("copy_speed", Unbounded(80.5), "MiB/s")], checkout=checkout)
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
    assert rows_of(record_of(path), "linux")[0]["value"] == 80.5


def test_a_run_is_replaced(checkout: Path) -> None:
    path = record_run(SPIKE, "macos", "pass", [Row("copy_speed", 81.5, "MiB/s")], checkout=checkout)
    record_run(SPIKE, "linux", "pass", [Row("copy_speed", 80, "MiB/s"), Row("scp", True)], checkout=checkout)
    path.write_bytes(path.read_bytes() + PROSE)
    first = record_of(path)

    def replaced(verdict: str, rows: list[Row], reason: str | None = None) -> dict[str, Any]:
        """The record after another run `linux`, of a spike whose pass condition has changed."""
        spike = Spike("S13", "Another condition", reasons=[NOT_AT_HAND])
        record_run(spike, "linux", verdict, rows, reason=reason, checkout=checkout)
        assert path.read_bytes().endswith(b"+++\n" + PROSE)
        assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
        record = record_of(path)
        assert record["pass_condition"] == SPIKE.pass_condition
        assert [run["run"] for run in record["runs"]] == ["macos", "linux"]
        assert record["runs"][0] == first["runs"][0]
        assert rows_of(record, "macos") == rows_of(first, "macos")
        assert record["runs"][1]["verdict"] == verdict
        assert [(row["name"], row["value"]) for row in rows_of(record, "linux")] == [(r.name, r.value) for r in rows]
        return record

    assert replaced("fail", [Row("scp", False)])["verdict"] == "fail"
    assert replaced("pending", [], NOT_AT_HAND)["verdict"] == "pending"
    assert replaced("pass", [Row("copy_speed", 79, "MiB/s"), Row("port_forwarding", True)])["verdict"] == "pass"

    # Only the owner writes a waiver, and it stands whatever a later run gives.
    path.write_bytes(path.read_bytes().replace(b'verdict = "pass"\n', b'verdict = "waived"\nwaiver = "#1"\n', 1))
    record = replaced("fail", [Row("scp", False)])
    assert (record["verdict"], record["waiver"]) == ("waived", "#1")


def test_a_record_stays_pending_while_a_run_its_spike_waits_for_is_not_taken(checkout: Path) -> None:
    # The pass condition is about three systems, and each script takes one.
    spike = replace(SPIKE, awaited=dict.fromkeys(("macos", "linux", "windows"), NOT_AT_HAND))
    head = git(checkout, "rev-parse", "HEAD").strip()

    def verdicts(path: Path) -> tuple[str, dict[str, str]]:
        assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
        record = record_of(path)
        return record["verdict"], {run["run"]: run["verdict"] for run in record["runs"]}

    # The first run passes: the two others are pending, with their reason and no row, and so is the record.
    path = record_run(spike, "linux", "pass", [Row("scp", True)], checkout=checkout)
    assert verdicts(path) == ("pending", {"linux": "pass", "macos": "pending", "windows": "pending"})
    record = record_of(path)
    assert record["runs"][1] == {
        "run": "macos",
        "date": record["runs"][0]["date"],
        "commit": head,
        "verdict": "pending",
        "reason": NOT_AT_HAND,
    }
    assert [row["labels"]["run"] for row in record["rows"]] == ["linux"]

    # A run taken later takes the pending one's place, and a run the record holds is not made pending again.
    record_run(spike, "macos", "pass", [Row("scp", True)], checkout=checkout)
    assert verdicts(path) == ("pending", {"linux": "pass", "macos": "pass", "windows": "pending"})
    record_run(spike, "linux", "pass", [Row("scp", True)], checkout=checkout)
    assert verdicts(path) == ("pending", {"linux": "pass", "macos": "pass", "windows": "pending"})
    record_run(spike, "windows", "pass", [Row("scp", True)], checkout=checkout)
    assert verdicts(path) == ("pass", {"linux": "pass", "macos": "pass", "windows": "pass"})

    # A run that is waited for is pending for a reason the spike declares, like any other.
    written = path.read_bytes()
    not_held: list[Any] = [{"ios": "ssh: connection refused"}, {"Not a label": NOT_AT_HAND}, ["ios"]]
    for awaited in not_held:
        with pytest.raises(Refused):
            record_run(replace(SPIKE, awaited=awaited), "linux", "pass", checkout=checkout)
        assert path.read_bytes() == written


def test_runs_that_each_passed_pass_together_only_when_they_agree(checkout: Path) -> None:
    # S13's pass condition: one form meets its row on the three systems. Each run says which
    # forms met it on its system, and the record holds one more run for what the three say.
    systems = ("linux", "macos", "windows")
    spike = replace(
        SPIKE,
        awaited=dict.fromkeys(systems, NOT_AT_HAND),
        together=Together("three-systems", "meets", "form", ("1", "2"), NOT_FINISHED),
    )

    def take(system: str, **forms: bool) -> Path:
        rows = [
            Row("meets", met, labels={"form": form.removeprefix("form_"), "system": system})
            for form, met in forms.items()
        ]
        return record_run(spike, system, "pass", [Row("scp", True), *rows], checkout=checkout)

    def said(path: Path) -> tuple[str, tuple[str, str | None], dict[str, bool]]:
        assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
        record = record_of(path)
        runs = {run["run"]: (run["verdict"], run.get("reason")) for run in record["runs"]}
        assert {system: runs[system][0] for system in systems if system in taken} == dict.fromkeys(taken, "pass")
        together = {row["labels"]["form"]: row["value"] for row in rows_of(record, "three-systems")}
        assert all(
            row["labels"] == {"run": "three-systems", "form": row["labels"]["form"]}
            for row in rows_of(record, "three-systems")
        )
        return record["verdict"], runs["three-systems"], together

    # Until the three are taken, no form is true in each: the run is pending, for its reason. A
    # form that is false in one run is false already, whatever the runs not taken yet will say.
    taken = ["linux"]
    path = take("linux", form_1=True, form_2=False)
    assert said(path) == ("pending", ("pending", NOT_FINISHED), {"2": False})
    # Three runs that each passed, with a form of their own: no form met its row on the three.
    taken = list(systems)
    take("macos", form_1=False, form_2=True)
    take("windows", form_1=True, form_2=True)
    assert said(path) == ("fail", ("fail", None), {"1": False, "2": False})
    # A form with no row in one run is undetermined there, and so on the three.
    take("macos", form_2=True)
    assert said(path) == ("pending", ("pending", NOT_FINISHED), {"2": False})
    # One form true in the three runs: they pass together, and so does the record.
    take("macos", form_1=True, form_2=True)
    assert said(path) == ("pass", ("pass", None), {"1": True, "2": False})
    assert [run["run"] for run in record_of(path)["runs"]] == [*systems, "three-systems"]

    # What a spike asks of its runs together is held to what a record holds: a run of its own, a
    # reason it declares, runs it waits for, and a label and values it declares.
    written = path.read_bytes()
    asked = spike.together
    assert asked is not None
    not_held = [
        replace(spike, together=replace(asked, run="linux")),
        replace(spike, together=replace(asked, reason="ssh: connection refused")),
        replace(spike, together=replace(asked, values=("1", "a form the spike does not declare"))),
        replace(spike, together=replace(asked, values=())),
        replace(spike, awaited={}),
    ]
    for other in not_held:
        with pytest.raises(Refused):
            record_run(other, "linux", "pass", checkout=checkout)
        assert path.read_bytes() == written
    with pytest.raises(Refused):
        record_run(spike, "three-systems", "pass", checkout=checkout)
    assert path.read_bytes() == written


def test_runs_that_agree_pass_together_only_once_each_holds_the_rows_they_also_need(checkout: Path) -> None:
    # S13's pass condition also asks for the plugin's current release, which no run's own verdict
    # reads: the three runs pass together only once each of them says so.
    systems = ("linux", "macos", "windows")
    asked = Together("three-systems", "meets", "form", ("1", "2"), NOT_FINISHED, needs={"current": NOT_AT_HAND})
    spike = replace(SPIKE, awaited=dict.fromkeys(systems, NOT_AT_HAND), together=asked)

    def take(system: str, met: bool, current: bool | None) -> tuple[str, tuple[str, str | None], dict[str, bool]]:
        rows = [Row("meets", met, labels={"form": "1"}), Row("meets", False, labels={"form": "2"})]
        rows += [] if current is None else [Row("current", current)]
        record = record_of(record_run(spike, system, "pass" if met else "fail", rows, checkout=checkout))
        runs = {run["run"]: (run["verdict"], run.get("reason")) for run in record["runs"]}
        said = {row["name"]: row["value"] for row in rows_of(record, "three-systems") if row["labels"].get("form") != "2"}
        return record["verdict"], runs["three-systems"], said

    # One form met its row in the three runs, and none of them says that its plugin was current.
    take("linux", True, None)
    take("macos", True, True)
    assert take("windows", True, True) == ("pending", ("pending", NOT_AT_HAND), {"meets": True})
    # A run whose plugin was not the current release: the three still do not pass together.
    assert take("linux", True, False) == ("pending", ("pending", NOT_AT_HAND), {"meets": True, "current": False})
    # Each run says so: they pass together, and the record with them.
    assert take("linux", True, True) == ("pass", ("pass", None), {"meets": True, "current": True})
    # A form that failed fails the runs together, whatever the plugin was.
    assert take("macos", False, None)[1] == ("fail", None)

    # A row that is also needed is another row than the one asked, with a reason the spike declares.
    for needs in ({"meets": NOT_AT_HAND}, {"current": "ssh: connection refused"}, {"Not a name": NOT_AT_HAND}):
        with pytest.raises(Refused):
            record_run(replace(spike, together=replace(asked, needs=needs)), "linux", "pass", checkout=checkout)


@pytest.mark.parametrize("folder", ["spikes", "docs"])
@pytest.mark.parametrize("change", ["modified", "staged", "untracked", "ignored", "unseen", "orphan", "other"])
def test_uncommitted_spikes_are_refused(checkout: Path, folder: str, change: str) -> None:
    (checkout / "docs").mkdir()
    (checkout / "docs" / "guide.md").write_text("The guide.\n", encoding="utf-8")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message=second")
    require_committed(checkout)

    # An untracked file that git ignores, and a modified one that git was told not to look at,
    # are no more in `HEAD` than the others.
    name = "s13.py" if folder == "spikes" else "guide.md"
    file = checkout / folder / ("new_" + name if change in ("untracked", "ignored", "orphan") else name)
    if change == "ignored":
        (checkout / ".git" / "info").mkdir(exist_ok=True)
        (checkout / ".git" / "info" / "exclude").write_text("new_*\n", encoding="utf-8")
    if change == "unseen":
        git(checkout, "update-index", "--assume-unchanged", f"{folder}/{name}")
    file.write_text("changed = True\n", encoding="utf-8")
    if change == "staged":
        git(checkout, "add", ".")
    # Nor is bytecode that Python can run: of a source the checkout holds no more, or, in the place
    # of a tracked source's, of other code. The checkout's other files are then as in `HEAD`.
    if change in ("orphan", "other"):
        py_compile.compile(str(file), doraise=True)
        if change == "orphan":
            file.unlink()
        else:
            git(checkout, "checkout", "--", f"{folder}/{name}")

    record = checkout / "docs" / "measurements" / "s13.md"
    if folder == "spikes":
        with pytest.raises(Refused):
            require_committed(checkout)
        with pytest.raises(Refused):
            record_run(SPIKE, "macos", "pass", [Row("scp", True)], checkout=checkout)
        assert not record.exists()
    else:
        require_committed(checkout)
        assert record_run(SPIKE, "macos", "pass", [Row("scp", True)], checkout=checkout) == record
        # The record just written is itself a change outside `spikes/`: it stops nothing.
        require_committed(checkout)
        record_run(SPIKE, "linux", "pass", [Row("scp", True)], checkout=checkout)
        assert [run["run"] for run in record_of(record)["runs"]] == ["macos", "linux"]


def test_a_run_of_another_commit_than_head_is_refused(checkout: Path) -> None:
    # A long run gives the commit it started on: it is recorded while `HEAD` is that commit.
    started = git(checkout, "rev-parse", "HEAD").strip()
    path = record_run(SPIKE, "macos", "pass", [Row("scp", True)], checkout=checkout, commit=started)
    written = path.read_bytes()
    assert record_of(path)["runs"][0]["commit"] == started
    # Once `HEAD` has moved, with no change to a spike, the run is not recorded with the new commit.
    git(checkout, "commit", "--quiet", "--allow-empty", "--message=second")
    with pytest.raises(Refused):
        record_run(SPIKE, "linux", "pass", [Row("scp", True)], checkout=checkout, commit=started)
    assert path.read_bytes() == written


def test_several_runs_are_written_together_or_not_at_all(checkout: Path) -> None:
    path = record_run(SPIKE, "macos", "pass", [Row("scp", True)], checkout=checkout)
    written = path.read_bytes()
    started = git(checkout, "rev-parse", "HEAD").strip()
    linux = Run("linux", "pass", [Row("copy_speed", 80, "MiB/s")])
    windows = Run("windows", "fail", [Row("scp", False)])

    # One run that a record does not hold, two of one label, none at all, or a `HEAD` that moved:
    # the record keeps the verdict it had, and holds none of the runs given with it.
    for runs in (
        [linux, Run("windows", "pending", reason="A line the script read.")],
        [linux, Run("linux", "fail")],
        [],
    ):
        with pytest.raises(Refused):
            record_runs(SPIKE, runs, checkout=checkout)
        assert path.read_bytes() == written
    git(checkout, "commit", "--quiet", "--allow-empty", "--message=second")
    with pytest.raises(Refused):
        record_runs(SPIKE, [linux, windows], checkout=checkout, commit=started)
    assert path.read_bytes() == written

    # Given together, they are in the record together, in the order given, and its verdict is theirs.
    record_runs(SPIKE, [linux, windows], checkout=checkout)
    record = record_of(path)
    assert [(run["run"], run["verdict"]) for run in record["runs"]] == [
        ("macos", "pass"),
        ("linux", "pass"),
        ("windows", "fail"),
    ]
    assert record["verdict"] == "fail"
    assert [row["name"] for row in rows_of(record, "linux")] == ["copy_speed"]
    assert [row["value"] for row in rows_of(record, "windows")] == [False]


def test_runs_given_together_leave_pending_only_the_runs_still_waited_for(checkout: Path) -> None:
    spike = replace(SPIKE, awaited=dict.fromkeys(("macos", "linux", "windows"), NOT_AT_HAND))
    runs = [Run("linux", "pass", [Row("scp", True)]), Run("windows", "pass", [Row("scp", True)])]
    record = record_of(record_runs(spike, runs, checkout=checkout))
    # Neither run given is made pending, and the one not taken is pending once, after them.
    assert [(run["run"], run["verdict"]) for run in record["runs"]] == [
        ("linux", "pass"),
        ("windows", "pass"),
        ("macos", "pending"),
    ]
    assert record["verdict"] == "pending"
    assert {row["labels"]["run"] for row in record["rows"]} == {"linux", "windows"}


def test_spikes_changed_while_a_run_is_given_are_refused(checkout: Path) -> None:
    path = record_run(SPIKE, "macos", "pass", [Row("scp", True)], checkout=checkout)
    written = path.read_bytes()

    def rows() -> Iterator[Row]:
        (checkout / "spikes" / "new_s13.py").write_text("# written as the rows are read\n", encoding="utf-8")
        yield Row("scp", False)

    with pytest.raises(Refused):
        record_run(SPIKE, "macos", "fail", rows(), checkout=checkout)
    assert path.read_bytes() == written


def test_a_write_that_fails_keeps_the_record(checkout: Path) -> None:
    path = record_run(SPIKE, "macos", "pass", [Row("scp", True)], checkout=checkout)
    written = path.read_bytes()
    # No file of this process grows past one byte: the write stops after its first.
    limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1, limit[1]))
    try:
        with pytest.raises(OSError):
            record_run(SPIKE, "macos", "fail", [Row("scp", False)], checkout=checkout)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limit)
        signal.signal(signal.SIGXFSZ, handler)
    assert path.read_bytes() == written
    assert [file.name for file in path.parent.iterdir()] == [path.name]


def test_overlapping_writes_keep_each_run(checkout: Path) -> None:
    labels = [f"host-{number}" for number in range(6)]
    together = Barrier(len(labels))

    def write(label: str) -> Path:
        together.wait()
        return record_run(SPIKE, label, "pass", [Row("scp", True)], checkout=checkout)

    with ThreadPoolExecutor(len(labels)) as writers:
        path = set(writers.map(write, labels)).pop()
    record = record_of(path)
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
    assert sorted(run["run"] for run in record["runs"]) == labels
    assert sorted(row["labels"]["run"] for row in record["rows"]) == labels


def test_a_system_that_is_not_posix_starts_and_records(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows, where S13's client run records: there is no `fcntl`, and Python names the source
    # of a bytecode file with the system's separator, where git names every file with `/`.
    monkeypatch.setitem(sys.modules, "fcntl", None)
    spec = importlib.util.spec_from_file_location("hosts_record_on_windows", REPO / "spikes" / "hosts_record.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    source_from_cache = importlib.util.source_from_cache
    monkeypatch.setattr(importlib.util, "source_from_cache", lambda path: source_from_cache(path).replace("/", "\\"))
    monkeypatch.setattr(os, "sep", "\\")

    # The bytecode Python keeps of the tracked script stops nothing there either.
    assert git(checkout, "ls-files", "--others", "--", "spikes").strip().endswith(".pyc")
    module.require_committed(checkout)
    spike = module.Spike(SPIKE.id, SPIKE.pass_condition, enumerations=SPIKE.enumerations, patterns=SPIKE.patterns)
    path = module.record_run(spike, "windows", "pass", [module.Row("scp", True)], checkout=checkout)
    assert [(run["run"], run["verdict"]) for run in record_of(path)["runs"]] == [("windows", "pass")]
    # An untracked script still stops it.
    (checkout / "spikes" / "new_s13.py").write_text("# not committed\n", encoding="utf-8")
    with pytest.raises(module.Refused):
        module.require_committed(checkout)


def test_the_start_check_reads_a_path_as_git_writes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # git writes a checkout's path in UTF-8 on Windows, where Python reads a program's text in the
    # terminal's code page: a checkout in a folder whose name has an accent starts all the same.
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    path = tmp_path / "caf\u00e9"
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")
    monkeypatch.setattr(locale, "getpreferredencoding", lambda _do_setlocale=True: "cp1252")
    # As Python reads it there, the path git writes is another one.
    assert "\u00c3" in git(path, "rev-parse", "--show-toplevel")
    require_committed(path)


def test_overlapping_writes_keep_each_run_where_a_folder_cannot_be_locked(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows: no `fcntl`, and its C runtime locks a part of a file, here with this system's lock.
    def locking(descriptor: int, mode: int, _bytes: int) -> None:
        assert os.lseek(descriptor, 0, os.SEEK_CUR) == 0
        fcntl.flock(descriptor, fcntl.LOCK_UN if mode == 0 else fcntl.LOCK_EX)

    spec = importlib.util.spec_from_file_location("hosts_record_with_msvcrt", REPO / "spikes" / "hosts_record.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as windows:
        windows.setitem(sys.modules, spec.name, module)
        windows.setitem(sys.modules, "fcntl", None)
        windows.setitem(sys.modules, "msvcrt", SimpleNamespace(locking=locking, LK_UNLCK=0, LK_LOCK=1))
        spec.loader.exec_module(module)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    held, labels = module._held, ["macos", "windows"]
    overlap = Barrier(len(labels))

    def read_together(*arguments: Any) -> Any:
        # Two writers that both hold the record as it was would each write it without the other's run.
        read = held(*arguments)
        try:
            overlap.wait(timeout=0.5)
        except BrokenBarrierError:
            pass
        return read

    monkeypatch.setattr(module, "_held", read_together)
    spike = module.Spike(SPIKE.id, SPIKE.pass_condition)

    def write(label: str) -> Path:
        return module.record_run(spike, label, "pass", [module.Row("scp", True)], checkout=checkout)

    with ThreadPoolExecutor(len(labels)) as writers:
        path = set(writers.map(write, labels)).pop()
    record = record_of(path)
    assert sorted(run["run"] for run in record["runs"]) == labels
    assert sorted(row["labels"]["run"] for row in record["rows"]) == labels
    # The file that is locked is one of the system's temporary folder: the checkout holds the record alone.
    assert [file.name for file in path.parent.iterdir()] == [path.name]
    assert [file.suffix for file in tmp_path.iterdir() if file.is_file()] == [".lock"]
