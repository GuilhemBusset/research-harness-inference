"""The records of the spikes run by hand (`spikes/hosts_record.py`): the format a record is written
in, what a record refuses, a run replaced, and the uncommitted spikes that stop a script and a
record. The checkout is a temporary git repository; no number here is a measurement.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hosts_record import Refused, Row, Spike, record_run, require_committed

REPO = Path(__file__).resolve().parents[3]
SPIKE = Spike(
    "S13",
    "One form meets every condition of its row on the three systems",
    enumerations={"system": ("macos", "linux", "windows"), "form": ("1", "2")},
    patterns={"plugin": r"\d+(\.\d+){3}", "openssh": r"\d+\.\d+p\d+", "build": r"[\w.-]+"},
)
PROSE = "\nThe run on Linux is the owner's second.\n"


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
    """A checkout with one commit: a script under `spikes/` and a file outside it. No git variable
    of the caller (a hook sets several) and no user or system git configuration reaches it."""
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
    git(path, "init", "--quiet", "--initial-branch=main")
    git(path, "add", ".")
    git(path, "commit", "--quiet", "--message=first")
    return path


def record_of(path: Path) -> dict[str, Any]:
    return measurement_format().front_matter(path.read_text(encoding="utf-8"))


def rows_of(record: dict[str, Any], run: str) -> list[dict[str, Any]]:
    return [row for row in record["rows"] if row["labels"]["run"] == run]


def test_a_record_meets_the_format(checkout: Path) -> None:
    head = git(checkout, "rev-parse", "HEAD").strip()
    before = datetime.now(UTC).date()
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
    assert path == checkout / "docs" / "measurements" / "s13.md"
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []

    record_run(
        SPIKE,
        "linux",
        "pending",
        [Row("quiet_minutes", 12, "min", {"system": "linux"})],
        reason="the hour's wait was not finished",
        checkout=checkout,
    )
    days = {before, datetime.now(UTC).date()}
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
    record = record_of(path)
    assert (record["id"], record["pass_condition"], record["verdict"]) == ("S13", SPIKE.pass_condition, "pending")
    macos, linux = record["runs"]
    assert macos == {"run": "macos", "date": macos["date"], "commit": head, "verdict": "pass"}
    assert linux == {**macos, "run": "linux", "verdict": "pending", "reason": "the hour's wait was not finished"}
    assert macos["date"] in days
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
        {"name": "quiet_minutes", "value": 12, "unit": "min", "labels": {"run": "linux", "system": "linux"}}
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
    with pytest.raises(Refused):
        record_run(SPIKE, "linux", "pending", reason="exit 255: connection refused (10.0.0.1)", checkout=checkout)
    assert path.read_bytes() == written
    # A refused first run makes no record.
    absent = checkout / "docs" / "measurements" / "s14.md"
    with pytest.raises(Refused):
        record_run(Spike("S14", "Each, on ten hosts"), "first", "pass", [Row("hosts", 10)], checkout=checkout)
    assert not absent.exists()

    versions = {"plugin": "1.2.764.0", "openssh": "9.6p1", "build": "1" * 32}
    record_run(SPIKE, "linux", "pass", [Row("copy_speed", 80, "MiB/s", versions)], checkout=checkout)
    assert measurement_format().file_problems(path.read_text(encoding="utf-8"), path.name) == []
    assert rows_of(record_of(path), "linux")[0]["labels"] == {"run": "linux", **versions}


def test_a_run_is_replaced(checkout: Path) -> None:
    path = record_run(SPIKE, "macos", "pass", [Row("copy_speed", 81.5, "MiB/s")], checkout=checkout)
    record_run(SPIKE, "linux", "pass", [Row("copy_speed", 80, "MiB/s"), Row("scp", True)], checkout=checkout)
    path.write_text(path.read_text(encoding="utf-8") + PROSE, encoding="utf-8")
    first = record_of(path)

    def replaced(verdict: str, rows: list[Row], reason: str | None = None) -> dict[str, Any]:
        """The record after another run `linux`, of a spike whose pass condition has changed."""
        spike = Spike("S13", "Another condition")
        record_run(spike, "linux", verdict, rows, reason=reason, checkout=checkout)
        text = path.read_text(encoding="utf-8")
        assert text.endswith("+++\n" + PROSE)
        assert measurement_format().file_problems(text, path.name) == []
        record = record_of(path)
        assert record["pass_condition"] == SPIKE.pass_condition
        assert [run["run"] for run in record["runs"]] == ["macos", "linux"]
        assert record["runs"][0] == first["runs"][0]
        assert rows_of(record, "macos") == rows_of(first, "macos")
        assert record["runs"][1]["verdict"] == verdict
        assert [(row["name"], row["value"]) for row in rows_of(record, "linux")] == [(r.name, r.value) for r in rows]
        return record

    assert replaced("fail", [Row("scp", False)])["verdict"] == "fail"
    assert replaced("pending", [], "the Linux machine was not at hand")["verdict"] == "pending"
    assert replaced("pass", [Row("copy_speed", 79, "MiB/s"), Row("port_forwarding", True)])["verdict"] == "pass"

    # Only the owner writes a waiver, and it stands whatever a later run gives.
    waived = path.read_text(encoding="utf-8").replace('verdict = "pass"\n', 'verdict = "waived"\nwaiver = "#1"\n', 1)
    path.write_text(waived, encoding="utf-8")
    record = replaced("fail", [Row("scp", False)])
    assert (record["verdict"], record["waiver"]) == ("waived", "#1")


@pytest.mark.parametrize("folder", ["spikes", "docs"])
@pytest.mark.parametrize("change", ["modified", "staged", "untracked"])
def test_uncommitted_spikes_are_refused(checkout: Path, folder: str, change: str) -> None:
    (checkout / "docs").mkdir()
    (checkout / "docs" / "guide.md").write_text("The guide.\n", encoding="utf-8")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message=second")
    require_committed(checkout)

    name = "s13.py" if folder == "spikes" else "guide.md"
    file = checkout / folder / ("new_" + name if change == "untracked" else name)
    file.write_text("# changed\n", encoding="utf-8")
    if change == "staged":
        git(checkout, "add", ".")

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
