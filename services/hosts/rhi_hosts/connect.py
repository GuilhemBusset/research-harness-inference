"""The hand-off of one session to a host (agent hosts, sections 6.1, 6.2, 15 and 17).

A connection takes the student's public key, `ssh-ed25519`, one space and the base64 of the key's
wire form, which is the type's name and a key of 32 bytes, with no comment: the form the host
issuer checks a host's key in (`rhi_issuer.host_command.is_host_key`). Then, for a host that is
`ready`:

1. `push` sends the key to the host's instance with EC2 Instance Connect, for the user `ubuntu`:
   the host accepts it for new logins for 60 seconds;
2. `start` starts a Session Manager session on the instance with the stack's document
   `rhi-host-ssh`, which opens port 22 and takes no parameter;
3. `handed` signs the session's stream address with SigV4 query signing for the service
   `ssmmessages`, in the function's region, valid 60 seconds, and gives the three strings the
   Session Manager plugin reads.

The client of step 2 and the signature of step 3 are made from one frozen set of the function's
credentials, read once for the request: the SDK renews credentials that near their end, so two
readings may be two sets, and the signature must be of the principal that started the session.

Nothing here catches an error of either service: the API answers a throttled call `busy` and lets
any other reach the function. A push the service answers as not done raises `NotPushed`, before
any session is started. A body that names a member twice is refused like any other body.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any

from botocore.auth import SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials, ReadOnlyCredentials

from rhi_common.host_causes import HostCause
from rhi_common.hosts import HostRefusal

# The only member of a connection's body.
MEMBER = "public_key"
# The user of the hosts' image that a pushed key logs in as.
USER = "ubuntu"
# The stack's Session document (`rhi.hosts.connect.DOCUMENT_NAME`), which fixes port 22.
DOCUMENT_NAME = "rhi-host-ssh"
# The service and the life of the stream address's signature (section 17).
SERVICE = "ssmmessages"
ADDRESS_SECONDS = 60

_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]+={0,2})")
_KEY_START = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)


def is_public_key(text: object) -> bool:
    """Whether a value is `ssh-ed25519`, one space and a base64 body with nothing after it, which
    decodes to the type's name and the 32 bytes of a key and is written as OpenSSH writes them."""
    found = _KEY.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        return False
    try:
        blob = base64.b64decode(found[1], validate=True)
    except binascii.Error:
        return False
    whole = len(blob) == len(_KEY_START) + 32 and blob.startswith(_KEY_START)
    return whole and base64.b64encode(blob).decode("ascii") == found[1]


def public_key(body: object) -> str:
    """The public key of a connection's body, a JSON object of `public_key` alone; `request_refused`
    for any other body."""
    if not isinstance(body, dict) or set(body) != {MEMBER} or not is_public_key(body[MEMBER]):
        raise HostRefusal(HostCause.REQUEST_REFUSED)
    return str(body[MEMBER])


class NotPushed(Exception):
    """EC2 Instance Connect answered that it did not push the key: no session is started."""


def unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object's members, for `json.loads`'s `object_pairs_hook`: a `ValueError` for a member
    named twice, which `json.loads` would otherwise keep the last of."""
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError("a member is named twice")
    return members


def push(instance_connect: Any, instance_id: str, key: str) -> None:
    """Sends the key to the instance with EC2 Instance Connect, for the user `USER`; `NotPushed` if
    the service answers that it did not."""
    pushed = instance_connect.send_ssh_public_key(InstanceId=instance_id, InstanceOSUser=USER, SSHPublicKey=key)
    if not pushed.get("Success"):
        raise NotPushed("EC2 Instance Connect did not push the key")


def start(ssm: Any, instance_id: str) -> dict[str, Any]:
    """Starts a session on the instance with the document `DOCUMENT_NAME` and no parameter: what
    `StartSession` answered."""
    return dict(ssm.start_session(Target=instance_id, DocumentName=DOCUMENT_NAME))


def signed(address: str, credentials: ReadOnlyCredentials, region: str) -> str:
    """A stream address with a SigV4 query signature of a GET, for the service `SERVICE` in
    `region`, with `credentials`, valid `ADDRESS_SECONDS` seconds: the SDK's own query signer."""
    request = AWSRequest(method="GET", url=address)
    owner = Credentials(credentials.access_key, credentials.secret_key, credentials.token)
    SigV4QueryAuth(owner, SERVICE, region, expires=ADDRESS_SECONDS).add_auth(request)
    return str(request.url)


def handed(started: dict[str, Any], credentials: ReadOnlyCredentials, region: str) -> dict[str, str]:
    """The session as the plugin reads it: its ID, its signed stream address and its token."""
    return {
        "SessionId": str(started["SessionId"]),
        "StreamUrl": signed(str(started["StreamUrl"]), credentials, region),
        "TokenValue": str(started["TokenValue"]),
    }
