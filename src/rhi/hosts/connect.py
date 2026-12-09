"""What spike S13 adds to the fixture: a connect role for one session, and an SSH document with its
port fixed (agent hosts design, sections 6.2 and 12).

S13 settles which form of section 6.2 hands a session to a machine with no AWS identity. Form 2
gives that machine credentials of a connect role, valid fifteen minutes, under a session policy
that names one host and the SSH document. The fixture has no API to assume such a role, so in
phase H0 the S13 script assumes it with the owner's credentials and writes the session policy
itself. The role's own policy reaches every host; the session policy narrows one set of
credentials to one host and one document. Nothing assumes the role and nothing starts a session
with the document until the owner runs S13.

**The role** holds three statements, and nothing else (evidence E37):

- `ssm:StartSession` on the instances of the deploying account and region, under two conditions:
  the instance carries the tag `rhi-host`, whatever its value, and
  `ssm:SessionDocumentAccessCheck` is true, so that a session that names no document, and so the
  default shell, is refused. The second is written under `Bool`, which a request that carries no
  such key does not meet: under `BoolIfExists` the statement would hold without the check;
- `ssm:StartSession` on two documents and no other: AWS's `AWS-StartSSHSession` of the region,
  whose ARN holds no account, and the stack's `rhi-host-ssh` below. IAM reads a condition on each
  resource a call names, and a document carries no host's tag, so the instances and the documents
  are two statements, as the spikes' role holds Run Command (`rhi.pipeline.spikes`);
- `ssmmessages:OpenDataChannel` on the sessions of the deploying account and region, under the
  condition AWS's sample policies give for a caller's own sessions: the session's tag
  `aws:ssmmessages:session-id` is the caller's user ID.

No action of EC2, of EC2 Instance Connect or of Run Command, and neither `ssm:ResumeSession` nor
`ssm:TerminateSession`, which the design does not name: S13 records whether the plugin needs them.
No action is granted on every resource. The instances and the sessions are named by pattern, their
IDs being AWS's to choose, and `tests/policy/acknowledged/hosts_connect.toml` acknowledges both
findings with their reasons.

The role trusts the deploying account and no other, which is what `tests/policy/test_trust.py`
admits: a principal of the account that IAM allows to assume it can, the owner's credentials in
phase H0. The fifteen minutes are the caller's to ask, a duration of 900 seconds; the role's own
maximum stays at one hour, the least IAM allows. The role is under the IAM path `ROLE_PATH`, by
which the S13 script finds it, as the GPU pools' instance roles are under their own
(`rhi.pools.role`). It holds no managed policy, and carries the stage's permissions boundary as
every role of the stage does (`rhi.stage`).

**The document** `rhi-host-ssh` is of type Session and of session type Port. AWS's SSH document
takes the port as a parameter, and no IAM condition fixes a parameter's value; this one gives the
port 22 and declares no parameter. That such a document works with the plugin is from memory, and
S13's to check. A change to its content is a new version of the same document.

After S13, phase H1 gives the role to the hosts API and narrows its trust, or removes it; whether
it keeps the document follows from what S13 records.
"""

from __future__ import annotations

import aws_cdk as cdk
from aws_cdk import aws_iam as iam
from aws_cdk import aws_ssm as ssm
from constructs import Construct

# The IAM path of the connect role, and of no other role: the S13 script finds the role by it.
ROLE_PATH = "/rhi/hosts-connect/"
# The role's own maximum, the least IAM allows. A caller asks for less, 900 seconds.
MAX_SESSION = cdk.Duration.hours(1)

# The tag every host carries from its creation, whose value is its launch ID (section 4.3).
HOST_TAG = "rhi-host"

START_SESSION = "ssm:StartSession"
OPEN_DATA_CHANNEL = "ssmmessages:OpenDataChannel"
# The tag Session Manager gives a session, whose value is the user ID of the caller that started it.
SESSION_OWNER_TAG = "aws:ssmmessages:session-id"

# AWS's SSH document, which takes the port as a parameter, and the stack's, which fixes it.
AWS_SSH_DOCUMENT = "AWS-StartSSHSession"
DOCUMENT_NAME = "rhi-host-ssh"
# The port of `sshd` on a host. A Session document carries a port as a string of decimal digits.
SSH_PORT = 22


def content() -> dict[str, object]:
    """The document's content, in the schema of a Session document: a port session to the port
    22, with no parameter for a caller to set."""
    return {
        "schemaVersion": "1.0",
        "description": "Opens a session to the SSH port of a host, and to no other port.",
        "sessionType": "Port",
        "properties": {"portNumber": str(SSH_PORT)},
    }


def statements(stack: cdk.Stack) -> list[iam.PolicyStatement]:
    """The three statements of the connect role, for the account and region of `stack`."""
    instances = stack.format_arn(service="ec2", resource="instance", resource_name="*")
    sessions = stack.format_arn(service="ssm", resource="session", resource_name="*")
    documents = [
        # AWS's own document: its ARN holds the region and no account.
        stack.format_arn(service="ssm", account="", resource="document", resource_name=AWS_SSH_DOCUMENT),
        stack.format_arn(service="ssm", resource="document", resource_name=DOCUMENT_NAME),
    ]
    return [
        iam.PolicyStatement(
            actions=[START_SESSION],
            resources=[instances],
            conditions={
                # The tag exists, whatever its value: only a host carries it.
                "Null": {f"ssm:resourceTag/{HOST_TAG}": "false"},
                # The call names a document, and the statement below must allow it. `Bool` and
                # not `BoolIfExists`: a request with no such key is refused, not let through.
                "Bool": {"ssm:SessionDocumentAccessCheck": "true"},
            },
        ),
        iam.PolicyStatement(actions=[START_SESSION], resources=documents),
        iam.PolicyStatement(
            actions=[OPEN_DATA_CHANNEL],
            resources=[sessions],
            # `${aws:userid}` is IAM's policy variable, resolved when the call is made.
            conditions={"StringEquals": {f"ssm:resourceTag/{SESSION_OWNER_TAG}": "${aws:userid}"}},
        ),
    ]


class Connect(Construct):
    """The connect role, as `role`, its one policy, as `policy`, and the document `rhi-host-ssh`,
    as `document`."""

    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)

        # ty reads the CDK's generated classes as unlike the protocols they implement where a method
        # names a parameter otherwise (`grantee` for `identity`): jsii passes it by position.
        account = iam.AccountRootPrincipal()
        self.role = iam.Role(
            self,
            "Role",
            assumed_by=account,  # ty: ignore[invalid-argument-type]
            description="Spike S13: starts a session to the SSH port of a host, and opens its own.",
            path=ROLE_PATH,
            max_session_duration=MAX_SESSION,
        )
        self.policy = iam.Policy(
            self,
            "Policy",
            statements=statements(cdk.Stack.of(self)),
            roles=[self.role],  # ty: ignore[invalid-argument-type] - as above
        )

        self.document = ssm.CfnDocument(
            self,
            "Document",
            name=DOCUMENT_NAME,
            document_type="Session",
            content=content(),
            update_method="NewVersion",
        )
