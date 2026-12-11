"""The agent hosts' settings: their shape, their defaults and their rules (agent hosts, section 17).

The settings are read on both sides of the deployment. The stacks read them at synthesis, and the
hosts API, the sweeper and the admin CLI read them at run time. So they have one shape, decided
here and nowhere else. The configuration loader reads the key `hosts`, one table, with
`parse_host_settings`. A function's construct writes `settings_table` as JSON into the function's
environment, and the function parses it again with `parse_host_settings`. The module needs the
standard library and `rhi_common.host_causes` only, and knows nothing of where the table comes
from.

**Sizes.** A host has one of four sizes, named by the student, on one family of instance types
(section 4.1): `SIZES`, in order, each with its vCPUs and the suffix of its instance type. A size's
instance type is the family, a dot and the suffix. The family is one setting, which takes only a
value of `FAMILIES`: `m7i-flex`, or `m7i` when the flex family has no capacity (section 13).

**Not settings.** `LATEST_END` is the eight-hour mark after a host's launch. The image powers the
host off by its own unit shortly after it, the host's key expires at it, and the sweeper ends any
host past it (sections 6.3 and 8.4). A setting that moved it would leave the image behind.
`OLDEST_INSTANCE_ALARM` is the age at which the alarm on the oldest instance fires, a quarter of an
hour after the mark (section 11.3).

**The table.** Every entry may be left out, and then takes its default; so may each size of
`max_per_student`. These are refused:

- an entry, or a size, that the module does not know;
- a family that is not one of `FAMILIES`;
- a boolean where a number is asked;
- a maximum per student below zero;
- any other number that is not a whole number above zero;
- a minimum lifetime above the default lifetime, or a default lifetime past `LATEST_END`;
- a cap of vCPUs below the vCPUs of the largest size a student may launch, that is, whose maximum
  is above zero;
- a cap of vCPUs above `MAX_VCPUS_CEILING`, or a maximum per student above its size's ceiling in
  `MAX_PER_STUDENT_CEILINGS`.

A refusal is a `HostSettingsError` that names the entry, never a value: build logs show it.

**The ceilings.** The cap and the maximums per student are each held under a ceiling (section 5.5):
section 17's defaults, and 1 for `xlarge`, whose default is 0. Refusing a value above one here fails
the pipeline's synthesis of such a configuration and the hosts API's reading of its environment.
`tests/policy/test_fleet_cap.py` writes the same ceilings and holds this parser to them, so raising
one changes this module and that protected test together, in one reviewed change.

**Adding an entry.** The deployed configuration may lack the key or any entry of it, so an entry
added later has a default, like every other.
"""

from __future__ import annotations

import dataclasses
import datetime
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from rhi_common.host_causes import HostCause

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class Size:
    """A size of host: its name, its vCPUs and the suffix of its instance type after the family."""

    name: str
    vcpus: int
    suffix: str


# The four sizes of section 4.1, from the smallest.
SIZES: tuple[Size, ...] = (
    Size("small", 2, "large"),
    Size("medium", 4, "xlarge"),
    Size("large", 8, "2xlarge"),
    Size("xlarge", 16, "4xlarge"),
)
SIZE_NAMES: tuple[str, ...] = tuple(size.name for size in SIZES)
_SIZES_BY_NAME: dict[str, Size] = {size.name: size for size in SIZES}

# The families the configuration may choose: the default first, then the lever of section 13.
FAMILIES: tuple[str, ...] = ("m7i-flex", "m7i")

# The ceilings of the class cap and of each size's maximum per student (section 5.5), which
# tests/policy/test_fleet_cap.py writes again.
MAX_VCPUS_CEILING = 96
MAX_PER_STUDENT_CEILINGS: Mapping[str, int] = MappingProxyType({"small": 3, "medium": 2, "large": 1, "xlarge": 1})

# The latest end of a host, after its launch, and the age of the oldest instance that raises an alarm.
LATEST_END = datetime.timedelta(hours=8)
OLDEST_INSTANCE_ALARM = datetime.timedelta(hours=8, minutes=15)


def _retry_after(cause: HostCause) -> int:
    seconds = cause.retry_after
    if seconds is None:  # pragma: no cover - each cause named below carries Retry-After
        raise ValueError
    return seconds


def _max_per_student_defaults() -> dict[str, int]:
    return {"small": 3, "medium": 2, "large": 1, "xlarge": 0}


@dataclass(frozen=True)
class HostSettings:
    """The hosts' settings, each at its default of section 17, in that section's order."""

    # The family of every size's instance type, one of FAMILIES.
    family: str = FAMILIES[0]
    # The most hosts of each size a student may have at once, by size name in the order of SIZES.
    max_per_student: dict[str, int] = field(default_factory=_max_per_student_defaults)
    # The class cap: the most vCPUs of hosts at once (section 5.5).
    max_vcpus: int = 96
    # The seats of the hosts' network (section 5.5).
    seats: int = 48
    # A host's lifetime when the launch asks none, and the shortest one may ask, in minutes.
    lifetime_default_minutes: int = 60
    lifetime_min_minutes: int = 10
    # How long a launching host may take to be ready before the sweeper ends it.
    ready_timeout_minutes: int = 10
    # How long after a launch the sweeper leaves an instance that has no row yet.
    launch_grace_minutes: int = 2
    # The least time between the two complete reads that free a draining seat.
    seat_drain_minutes: int = 10
    # How long an `ending` row whose instance EC2 no longer lists is kept.
    ending_row_hours: int = 2
    # The alarm after that long without a completed run of the sweeper.
    sweeper_alarm_minutes: int = 5
    # The least time between two enrolment attempts of one host.
    enrolment_interval_seconds: int = 5
    # The hosts API's reserved concurrency, and the launches a student may make in a minute.
    api_reserved_concurrency: int = 10
    student_launches_per_minute: int = 6
    # How long a throttled launch is retried before it is answered `busy`.
    throttled_retry_seconds: int = 20
    # The seconds of Retry-After of the three causes that carry one (rhi_common.host_causes).
    retry_after_capacity_unavailable_seconds: int = _retry_after(HostCause.CAPACITY_UNAVAILABLE)
    retry_after_busy_seconds: int = _retry_after(HostCause.BUSY)
    retry_after_not_ready_seconds: int = _retry_after(HostCause.NOT_READY)

    def instance_type(self, size: str) -> str:
        """The instance type of a size, by its name, in this family."""
        return f"{self.family}.{_SIZES_BY_NAME[size].suffix}"

    def instance_types(self) -> tuple[str, ...]:
        """The instance types of the four sizes, in the order of SIZES."""
        return tuple(self.instance_type(size.name) for size in SIZES)


def size_vcpus(size: str) -> int:
    """The vCPUs of a size, by its name."""
    return _SIZES_BY_NAME[size].vcpus


class HostSettingsError(ValueError):
    """The hosts' table was refused. The message names the entry, never a value; `entry` is None
    when the table itself is refused."""

    def __init__(self, entry: str | None, problem: str) -> None:
        where = "the hosts' table" if entry is None else f"entry {entry!r}"
        super().__init__(f"{where}: {problem}")
        self.entry = entry


ENTRIES: tuple[str, ...] = tuple(each.name for each in dataclasses.fields(HostSettings))


def _whole_number_above_zero(entry: str, value: object) -> int:
    # A TOML or JSON boolean is a Python int: it is not a number.
    if type(value) is not int or value <= 0:
        raise HostSettingsError(entry, "must be a whole number above zero")
    return value


def _family(value: object) -> str:
    if not isinstance(value, str) or value not in FAMILIES:
        raise HostSettingsError("family", f"must be one of: {', '.join(FAMILIES)}")
    return value


def _max_per_student(value: object) -> dict[str, int]:
    entry = "max_per_student"
    if not isinstance(value, dict):
        raise HostSettingsError(entry, "must be a table of sizes")
    for size in value:
        if size not in SIZE_NAMES:
            raise HostSettingsError(entry, f"size {size!r} is not one of: {', '.join(SIZE_NAMES)}")
    maximums = _max_per_student_defaults() | value
    for size in SIZE_NAMES:
        maximum = maximums[size]
        if type(maximum) is not int or maximum < 0:
            raise HostSettingsError(entry, f"must give size {size!r} a whole number, zero or more")
        if maximum > MAX_PER_STUDENT_CEILINGS[size]:
            raise HostSettingsError(entry, f"must give size {size!r} a maximum at most its ceiling")
    return {size: maximums[size] for size in SIZE_NAMES}


def parse_host_settings(table: Mapping[str, object] | object) -> HostSettings:
    """The settings this table gives, each entry left out at its default."""
    if not isinstance(table, dict):
        raise HostSettingsError(None, "must be a table")
    for name in table:
        if name not in ENTRIES:
            raise HostSettingsError(name, "is not an entry of the hosts' settings")
    values: dict[str, object] = {}
    for name, value in table.items():
        if name == "family":
            values[name] = _family(value)
        elif name == "max_per_student":
            values[name] = _max_per_student(value)
        else:
            values[name] = _whole_number_above_zero(name, value)
    settings = HostSettings(**values)  # ty: ignore[invalid-argument-type] - each value was checked above against its entry
    if settings.lifetime_default_minutes * 60 > LATEST_END.total_seconds():
        raise HostSettingsError("lifetime_default_minutes", "must end a host by the eight-hour mark after its launch")
    if settings.lifetime_min_minutes > settings.lifetime_default_minutes:
        raise HostSettingsError("lifetime_min_minutes", "must be at most the default lifetime")
    if settings.max_vcpus > MAX_VCPUS_CEILING:
        raise HostSettingsError("max_vcpus", "must be at most its ceiling")
    allowed = [size_vcpus(size) for size, maximum in settings.max_per_student.items() if maximum > 0]
    if allowed and settings.max_vcpus < max(allowed):
        raise HostSettingsError("max_vcpus", "must be at least the vCPUs of the largest size a student may launch")
    return settings


def settings_table(settings: HostSettings) -> dict[str, object]:
    """The table of these settings, every entry included, in the order of ENTRIES, with
    `max_per_student` in the order of SIZES: `parse_host_settings` reads it back to the same
    settings, and it is the JSON a function's environment carries."""
    table: dict[str, object] = {}
    for name in ENTRIES:
        value = getattr(settings, name)
        table[name] = {size: value[size] for size in SIZE_NAMES} if name == "max_per_student" else value
    return table
