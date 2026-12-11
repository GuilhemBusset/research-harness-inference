"""The comparison of the students' and the class's counts with the host rows."""

from __future__ import annotations

from rhi_common.host_counts import CountDifference, compare
from rhi_common.host_records import ClassRecord, HostRow, HostState, Launches, StudentRecord
from rhi_common.host_settings import size_vcpus

NOW = 1_800_000_000


def row(github_id: int, name: str, size: str = "small", state: HostState = HostState.LAUNCHING) -> HostRow:
    return HostRow(
        github_id=github_id,
        name=name,
        alias="otter",
        launch_id=f"launch-{github_id}-{name}",
        size=size,
        state=state,
        version=1,
        created_at=NOW,
        ends_at=NOW + 3600,
        latest_end=NOW + 8 * 3600,
        seat=1,
        attempt=1,
        attempt_subnet="subnet-1234567890abcdef0",
        instance_id=None,
        private_address=None,
        zone=None,
        generation=0,
        enrolment_command=None,
        enrolment_asked_at=None,
        key_hash=None,
        ssh_host_key=None,
        ending_since=NOW if state is HostState.ENDING else None,
        unseen_since=None,
        expires_at=NOW + 90 * 86_400,
    )


def student(github_id: int, **hosts: int) -> StudentRecord:
    return StudentRecord(github_id=github_id, hosts=hosts, seat=1, recent_launches=(), expires_at=NOW + 90 * 86_400)


def klass(vcpus: int) -> ClassRecord:
    return ClassRecord(vcpus_in_use=vcpus, launches=Launches.OPEN, cutoff=None)


ROWS = (row(1, "a"), row(1, "b", "large", HostState.ENDING), row(2, "c", "medium"))
VCPUS = 2 + 8 + 4


def test_matching_counts_give_no_difference_and_three_zeros() -> None:
    counts = compare(ROWS, [student(1, small=1, large=1), student(2, medium=1)], klass(VCPUS))
    assert counts.differences == ()
    assert (counts.class_difference, counts.students_difference, counts.differing_counts) == (0, 0, 0)


def test_a_count_over_under_or_with_no_row_is_a_difference_by_github_id_and_size() -> None:
    over = compare(ROWS, [student(1, small=2, large=1), student(2, medium=1)], klass(VCPUS))
    assert over.differences == (CountDifference(1, "small", 2, 1),)
    assert (over.students_difference, over.differing_counts) == (1, 1)

    under = compare(ROWS, [student(1, small=1), student(2, medium=1)], klass(VCPUS))
    assert under.differences == (CountDifference(1, "large", 0, 1),)
    assert (under.students_difference, under.differing_counts) == (-1, 1)

    no_row = compare(ROWS, [student(1, small=1, large=1), student(2, medium=1, xlarge=1)], klass(VCPUS))
    assert no_row.differences == (CountDifference(2, "xlarge", 1, 0),)
    assert (no_row.students_difference, no_row.differing_counts) == (1, 1)


def test_a_class_record_off_by_one_size_gives_the_class_difference() -> None:
    counts = compare(ROWS, [student(1, small=1, large=1), student(2, medium=1)], klass(VCPUS + size_vcpus("large")))
    assert counts.class_difference == size_vcpus("large")
    assert (counts.differences, counts.students_difference, counts.differing_counts) == ((), 0, 0)


def test_one_student_over_and_another_under_differ_twice_with_no_students_difference() -> None:
    counts = compare(ROWS, [student(1, small=2, large=1), student(2)], klass(VCPUS))
    assert counts.differences == (CountDifference(1, "small", 2, 1), CountDifference(2, "medium", 0, 1))
    assert (counts.class_difference, counts.students_difference, counts.differing_counts) == (0, 0, 2)
