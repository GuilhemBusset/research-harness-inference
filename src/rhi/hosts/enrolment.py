"""The enrolment of a host: the Systems Manager document `rhi-host-enrol` (agent hosts design,
sections 4.3 and 5.1).

A host becomes ready, and gets its inference key with no secret sent to it, through one command:
the program `/usr/local/bin/rhi-host-enrol`, which the image holds (`services/hosts/image/`), run
with the one thing a host must be told, the endpoint's address. The document is that command, sent
through Run Command as the pools' contract check is (`rhi.pools.contract_check`).

The document is of type Command and takes no parameter, so its content carries the address:
`https://` followed by the configuration's `domain`, the form `rhi login --endpoint` takes
(`client/rhi_cli/login.py`). Synthesis reads the domain from the configuration, with no lookup, and
a change of the domain is a change of the content: a new version of the same document.

Its one step runs the program and nothing else. Run Command runs a step as root, and the program
keeps the host's key in a file that only `ubuntu` can read, in ubuntu's home: so the step's one line
is `sudo`, as the user ubuntu and with ubuntu's home as `HOME`, then the program and the address.
The line is built from its words, each quoted for the shell: whatever the configuration holds as
its domain, the shell reads the address as one argument of the program and as nothing else. Nothing
is echoed and no command follows, so what Run Command returns is what the program printed, the two
lines the host issuer accepts, and the step's exit status is the program's.

Whoever may send the document can run that one command on a host, and no other. Run Command
reaches the host's agent through `ssmmessages`, whose actions the hosts' instance role holds
already (`rhi.hosts.role`): this module grants nothing, to the hosts or to anyone who would send
it. In phase H0 the spikes send it with the owner's credentials; phase H1's host issuer is the
first role of the app that may.
"""

from __future__ import annotations

import shlex

from aws_cdk import aws_ssm as ssm
from constructs import Construct

DOCUMENT_NAME = "rhi-host-enrol"
# Where install.sh puts the program (`services/hosts/image/install.sh`).
PROGRAM = "/usr/local/bin/rhi-host-enrol"
# The user that owns the host's key file, and whose home the program writes in.
USER = "ubuntu"
# How long the step may run. The program writes three small files and reads one, under a lock that
# a run still going holds for as long: a minute is far more than either takes. The plugin
# `aws:runShellScript` takes it as a string of decimal digits, so the content carries it so.
TIMEOUT_SECONDS = 60


def address(domain: str) -> str:
    """The endpoint's address, as `rhi login --endpoint` takes it."""
    return f"https://{domain}"


def command(domain: str) -> str:
    """The step's one line: the program as `USER`, with that user's home (`-H`), and the address
    as its one argument. `shlex.join` quotes each word that the shell would not read as it is."""
    return shlex.join(["sudo", "-H", "-u", USER, PROGRAM, address(domain)])


def content(domain: str) -> dict[str, object]:
    """The document's content, in the schema of a Command document."""
    return {
        "schemaVersion": "2.2",
        "description": "Runs the host's enrolment program with the endpoint's address.",
        "mainSteps": [
            {
                "action": "aws:runShellScript",
                "name": "enrol",
                "inputs": {"runCommand": [command(domain)], "timeoutSeconds": str(TIMEOUT_SECONDS)},
            }
        ],
    }


class HostEnrolment(Construct):
    """The document `rhi-host-enrol` for the endpoint of `domain`, as `document`."""

    def __init__(self, scope: Construct, construct_id: str, *, domain: str) -> None:
        super().__init__(scope, construct_id)
        self.document = ssm.CfnDocument(
            self,
            "Document",
            name=DOCUMENT_NAME,
            document_type="Command",
            content=content(domain),
            update_method="NewVersion",
        )
