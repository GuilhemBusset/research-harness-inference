"""The comparison of the hosts table's counts with its rows (agent hosts, section 5.1: "The sweeper
still compares them at every run and reports a difference as a metric, and `rhi_admin host check`
prints the comparison").

Each launch and each end moves the row and the two counts in one transaction, so the counts should
never drift from the rows. `compare` checks that from what a read of the hosts table returned:

- each student's count for each size against that student's rows of that size, in any state;
- the class record's vCPUs in use against the sum of the vCPUs of every row (`size_vcpus`).

A student is every student with a record or a row: a student with rows and no record counts 0 of
every size. The comparison also reduces to three numbers that name no student, which the sweeper
sends: the class's difference, the students' difference, and how many counts differ, since a
students' difference of 0 hides one student over and another under. The admin's check prints each
`CountDifference`. A comparison made from an incomplete read of the hosts table is no comparison:
whoever reads decides not to make one then.

Pure code: it calls no AWS, so that the sweeper and the admin's check, which does not import
`rhi_hosts`, share it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rhi_common.host_settings import SIZE_NAMES, size_vcpus

if TYPE_CHECKING:
    from collections.abc import Iterable

    from rhi_common.host_records import ClassRecord, HostRow, StudentRecord


@dataclass(frozen=True, order=True)
class CountDifference:
    """A student's count of a size that is not that student's number of rows of that size."""

    github_id: int
    size: str
    count: int
    rows: int


@dataclass(frozen=True)
class HostCounts:
    """The comparison: every count that differs, sorted, and the class's vCPUs on both sides."""

    differences: tuple[CountDifference, ...]
    class_vcpus: int
    rows_vcpus: int
    counted: int
    rows: int

    @property
    def class_difference(self) -> int:
        """The class record's vCPUs in use less the vCPUs of every row."""
        return self.class_vcpus - self.rows_vcpus

    @property
    def students_difference(self) -> int:
        """The sum of every student's counts less the number of rows."""
        return self.counted - self.rows

    @property
    def differing_counts(self) -> int:
        """How many of a student's counts differ from that student's rows."""
        return len(self.differences)


def compare(rows: Iterable[HostRow], students: Iterable[StudentRecord], class_record: ClassRecord) -> HostCounts:
    """The counts of the students' records and the class record, compared with the rows."""
    rows = tuple(rows)
    by_student = {student.github_id: student for student in students}
    held = Counter((row.github_id, row.size) for row in rows)
    differences = []
    for github_id in sorted(by_student.keys() | {row.github_id for row in rows}):
        record = by_student.get(github_id)
        for size in SIZE_NAMES:
            count = 0 if record is None else record.count(size)
            if count != held[github_id, size]:
                differences.append(CountDifference(github_id, size, count, held[github_id, size]))
    return HostCounts(
        differences=tuple(differences),
        class_vcpus=class_record.vcpus_in_use,
        rows_vcpus=sum(size_vcpus(row.size) for row in rows),
        counted=sum(sum(student.hosts.values()) for student in by_student.values()),
        rows=len(rows),
    )
