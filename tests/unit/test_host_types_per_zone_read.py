"""The command of the owner's runbook that reads whether each zone of the private subnets offers
the hosts' instance types (docs/runbooks/owner-setup.md, hosts step 2): the owner records an outcome
per zone position from what it prints, so it reads the zones the private subnets are in, in the
order of their positions, and a read that failed never looks like one that succeeded. `aws` is a
stand-in, so no test here reaches AWS."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

RUNBOOK = Path(__file__).resolve().parents[2] / "docs" / "runbooks" / "owner-setup.md"
# The stand-in prints what `--output text` gives for the call, or fails as a refused read does.
STAND_IN = """#!/bin/bash
case $2 in
  describe-subnets) [[ $SUBNETS == fails ]] && exit 254; printf '%s' "$SUBNETS" ;;
  describe-instance-type-offerings) [[ $OFFERED == fails ]] && exit 254; printf '%s' "$OFFERED" ;;
  *) exit 2 ;;
esac
"""
TYPES = ("m7i-flex.large", "m7i-flex.xlarge", "m7i-flex.2xlarge", "m7i-flex.4xlarge")
# The private subnets as EC2 lists them, in no order: the first three zones CloudFormation gave
# the stack are a, c and d, not the region's first three by name.
SUBNETS = "".join(
    f"Rhi/Network/Network/Vpc/PrivateSubnet{position}\tzone-{letter}\n"
    for position, letter in ((3, "d"), (1, "a"), (2, "c"))
)


def offered(lacking: tuple[str, str]) -> str:
    """Every type in each of the region's four zones, but for one type in one zone."""
    pairs = [(f"zone-{letter}", kind) for letter in "abcd" for kind in TYPES]
    return "".join(f"{zone}\t{kind}\n" for zone, kind in pairs if (zone, kind) != lacking)


EVERY = offered(lacking=("", ""))


def read(tmp_path: Path, subnets: str, offers: str) -> subprocess.CompletedProcess[str]:
    """The command's run against those answers of EC2. Its PATH holds `aws` and the three programs
    the command names."""
    for program in ("sed", "sort", "grep"):
        found = shutil.which(program)
        assert found is not None
        (tmp_path / program).symlink_to(found)
    (tmp_path / "aws").write_text(STAND_IN, encoding="utf-8")
    (tmp_path / "aws").chmod(0o700)
    step = re.search(r"^### Hosts step 2\..*?(?=^###? )", RUNBOOK.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    assert step is not None
    blocks = re.findall(r"^```sh\n(.*?)^```$", step[0], re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", blocks[0]],
        env={"PATH": str(tmp_path), "SUBNETS": subnets, "OFFERED": offers},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_it_reads_the_zones_the_private_subnets_are_in_by_position(tmp_path: Path) -> None:
    # The third private subnet's zone lacks a type that the region's third zone by name offers.
    result = read(tmp_path, SUBNETS, offered(lacking=("zone-d", "m7i-flex.4xlarge")))
    assert result.returncode == 0, result.stderr
    expected = [f"zone {position}: {kind} present" for position in (1, 2, 3) for kind in TYPES]
    expected[-1] = "zone 3: m7i-flex.4xlarge absent"
    assert result.stdout.splitlines() == expected


def test_a_zone_with_no_private_subnet_does_not_count(tmp_path: Path) -> None:
    result = read(tmp_path, SUBNETS, offered(lacking=("zone-b", "m7i-flex.large")))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"zone {position}: {kind} present" for position in (1, 2, 3) for kind in TYPES
    ]


@pytest.mark.parametrize(
    ("subnets", "offers"),
    [("fails", EVERY), (SUBNETS, "fails"), ("", EVERY)],
    ids=["the subnets are not read", "the offerings are not read", "no private subnet"],
)
def test_a_read_that_gives_no_zone_fails_and_prints_none(tmp_path: Path, subnets: str, offers: str) -> None:
    result = read(tmp_path, subnets, offers)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "not read" in result.stderr
