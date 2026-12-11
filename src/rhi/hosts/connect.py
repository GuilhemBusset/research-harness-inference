"""What spike S13 adds to the fixture: a connect role for one session, and an SSH document with its
port fixed (agent hosts design, sections 6.2 and 12).

The role is the fallback of section 6.2, for the day the service refuses the hand-off of one
session (decision 14, section 15). It is built in the fixture of phase H0, measured by S13, and
given to no student unless a decision of its own takes it. In S13 the role gives a machine
credentials valid fifteen minutes, under a session policy that names one host and the stack's
document. The fixture has no API to assume such a role, so in phase H0 the S13 script assumes it
with the owner's credentials and writes the session policy itself. The role's own policy reaches
every host; the session policy narrows one set of credentials to one host and one document.
Nothing assumes the role and nothing starts a session with the document until the owner runs S13.

**The role** holds three statements, and nothing else (evidence E37):

- `ssm:StartSession` on the instances of the deploying account and region, under one condition:
  the instance carries the tag `rhi-host`, whatever its value. There is no condition on
  `ssm:SessionDocumentAccessCheck`, as AWS's current SSH page writes it. Under `Bool` on that key,
  every `StartSession` of S13's run `linux` was refused, with either document, which suggests that
  the request carries no such key; `BoolIfExists` holds wherever the key is absent, and would add
  nothing. So no operator on that key is written. Without it, a session that names no document,
  and so the default shell, is refused only while no policy in effect names the default shell's
  document, `SSM-SessionManagerRunShell`, which AWS's current page on the default session document
  asks for before it allows such a session (E37): neither this role nor S13's session policy
  names it;
- `ssm:StartSession` on two documents and no other: AWS's `AWS-StartSSHSession` of the region,
  whose ARN holds no account, and the stack's `rhi-host-ssh` below. IAM reads a condition on each
  resource a call names, and a document carries no host's tag, so the instances and the documents
  are two statements, as the spikes' role holds Run Command (`rhi.pipeline.spikes`). The fixture's
  role keeps AWS's document so that S13 can compare the two documents; S13's session policy names
  the stack's document only;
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
port 22 and declares no parameter. S13's run `linux` connected with it through the plugin (E37). A
change to its content is a new version of the same document.

The fallback as phase H1 would build it, if a decision takes it, does not keep AWS's document: its
role names the stack's document alone, so that port 22 does not rest on each session policy.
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
                # The tag exists, whatever its value: only a host carries it. No condition on the
                # document check, as AWS's SSH page writes it (see the module's docstring).
                "Null": {f"ssm:resourceTag/{HOST_TAG}": "false"},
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
