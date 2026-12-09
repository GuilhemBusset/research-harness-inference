"""The command of the owner's runbook that reads Session Manager's preferences for the account
(docs/runbooks/owner-setup.md, hosts step 4): the owner records an idle limit and whether a maximum
session duration is set from what it prints, so it prints the settings a session gets, and a read
that failed never looks like one that succeeded. `aws` is a stand-in, so no test here reaches AWS."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

RUNBOOK = Path(__file__).resolve().parents[2] / "docs" / "runbooks" / "owner-setup.md"
# The stand-in prints the document's content, as `--query Content --output text` does, or fails
# as a refused read does: nothing on standard output, and a status that is not zero.
STAND_IN = "#!/bin/bash\n[[ -n $FAILS ]] && exit 254\nprintf '%s\\n' \"$DOCUMENT\"\n"


def command() -> str:
    """The shell block of hosts step 4 that reads the preferences document."""
    step = re.search(r"^### Hosts step 4\..*?(?=^###? )", RUNBOOK.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
    assert step is not None
    blocks = [
        block
        for block in re.findall(r"^```sh\n(.*?)^```$", step[0], re.MULTILINE | re.DOTALL)
        if "get-document" in block
    ]
    assert len(blocks) == 1
    return blocks[0]


def read(tmp_path: Path, document: dict | None) -> subprocess.CompletedProcess[str]:
    """The command's run against a preferences document, or against a read that fails. Its PATH
    holds `aws` and `jq` only: the step names no other program."""
    jq = shutil.which("jq")
    assert jq is not None
    (tmp_path / "jq").symlink_to(jq)
    (tmp_path / "aws").write_text(STAND_IN, encoding="utf-8")
    (tmp_path / "aws").chmod(0o700)
    env = {"PATH": str(tmp_path), "DOCUMENT": json.dumps(document), "FAILS": "1" if document is None else ""}
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-c", command()],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("document", "idle", "maximum"),
    [
        ({"inputs": {"idleSessionTimeout": "45", "maxSessionDuration": "120"}}, "45", "present, 120"),
        ({"inputs": {"idleSessionTimeout": "", "maxSessionDuration": ""}}, "20, the default", "absent"),
        ({"inputs": {"s3BucketName": ""}}, "20, the default", "absent"),
        (
            {
                "parameters": {
                    "IdleLimit": {"type": "String", "default": "45"},
                    "Longest": {"type": "String", "default": "120"},
                },
                "inputs": {"idleSessionTimeout": "{{IdleLimit}}", "maxSessionDuration": "{{ Longest }}"},
            },
            "45",
            "present, 120",
        ),
    ],
    ids=["set", "empty", "left out", "from parameters"],
)
def test_it_prints_the_settings_a_session_gets(tmp_path: Path, document: dict, idle: str, maximum: str) -> None:
    result = read(tmp_path, document)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [f"idle limit: {idle}", f"maximum session duration: {maximum}"]


@pytest.mark.parametrize(
    "document",
    [
        None,
        {"parameters": {"IdleLimit": {"type": "String"}}, "inputs": {"idleSessionTimeout": "{{IdleLimit}}"}},
        {"inputs": {"idleSessionTimeout": "{{IdleLimit}}"}},
        {"inputs": {"idleSessionTimeout": "soon"}},
    ],
    ids=["a failed read", "a parameter with no default", "an unknown parameter", "not a number"],
)
def test_a_read_that_gives_no_setting_fails_and_prints_none(tmp_path: Path, document: dict | None) -> None:
    result = read(tmp_path, document)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "not read" in result.stderr
