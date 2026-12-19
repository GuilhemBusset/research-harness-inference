"""The one transport of a disposable trial's expiry, for both sites (docs/design/external-coursework-gpus.md,
section 5, "Loss of AWS or a site"; docs/runbooks/provider-trials-expiry.md).

**Who talks.** Three roles, each a separate identity with its own Ed25519 signing key, kept on its
own host and nowhere else:

- `controller`, on the operator's WSL host: writes `arm` (the one authorization, `expiry.py`)
  and `cancel`;
- `cleanup`, the site-local reconciler (`cleanup.py`) on the isolated CPU management host or in a
  provider-native job, which holds the cleanup credential and no workload access: writes `armed`,
  `bind-operation`, `bind-vm`, `deleting` (a delete it sent: the resource, the provider's
  operation and the account that sent it) and `reconciled`;
- `relay`, the site-local process that reaches the worker on the test network, which holds no
  provider credential: writes `ready` (the bound worker answered ready under its bound key) and
  `result`.

The worker has no key at all: nothing it says counts until the relay has signed it. A party holds
its own private key and the other roles' public keys, so a key on WSL cannot sign for the remote
cleanup path. `KINDS` is what each role may write; a message of another kind is refused on
sending and on receipt.

**Where.** A `Mailbox` is a private, access-controlled store that every party reaches by outbound
authenticated requests: no inbound listener on WSL, no public control service, no AWS link. A
message is a write-once object named `<attempt>/g<generation>/<sender>/<sequence>.json`.
`ObjectStoreMailbox` is the real one: a bucket of the provider's S3-compatible object storage in
the trial's isolated project, reached over HTTPS with requests signed by an access key of that
role alone, whose bucket policy lets it read the attempt's messages and write under its own role's
prefix only (the runbook sets this up). `DirectoryMailbox` is a private folder standing in for it
in tests and offline rehearsals.

**What counts.** A `Channel` signs each message over the attempt, generation, sender, sequence,
kind and body, and numbers each sender's messages from 1. A channel whose own key is also a peer's,
or two of whose peers share a key, is refused: each role's proof is its own. On receipt a message
counts only if its signature is the sender's, it is bound to this attempt and generation, its kind
is the sender's and its sequence is the next one expected. Accepted messages, the messages sent
and how many of them the mailbox took are kept in the party's private state folder (0700, files
0600, written whole), so a restarted reader never accepts a sequence twice and still has what it
accepted. A message is kept before it is written: one the mailbox did not take is written by the
next `flush`, in order, and nothing a sender does waits on the mailbox. A party whose state is
lost takes back from the mailbox what it sent itself, under its own signature, and goes on from
there. A missing sequence before a later one is a gap, and so is a sender's mailbox that could not
be read: nothing after it counts until it is read. The mailbox keeps every message, outside the
worker, until the owner removes it (the runbook), so a result is still there after the worker is
deleted and WSL restarted.

`certify` accepts a run only with, on both helper roles, no gap; the cleanup path's `armed` for
this authorization's nonce; exactly one VM bound by it; and the relay's `result` for the same
nonce naming that VM. Anything else certifies nothing. The cleanup path binds a VM only once the
provider has shown it as this attempt's own (`cleanup.py`): one the create's record names and
the provider shows as something else's is never bound, so no check on it certifies the attempt.

`Relay` is the relay role's loop: it reaches the bound worker through the provider's worker
channel (`controller.WorkerChannel`), says when that worker is ready (`ready`), starts its one
synthetic check and signs its outcome, with the worker's step code when its detail names one. A
worker channel that has `bind(resource, body)` is first given the cleanup path's `bind-vm` for
that VM, which may name its private address and its bootstrap key.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import http.client
import importlib
import json
import os
import re
import sys
import threading
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from . import plan as plans
from .controller import CheckResult, Refused, Resource, SystemClock, bounded, load_module, make_hooks
from .journal import _write_whole
from .results import private_folder

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from .controller import Clock, WorkerChannel

CONTROLLER, CLEANUP, RELAY = "controller", "cleanup", "relay"
KINDS: dict[str, frozenset[str]] = {
    CONTROLLER: frozenset({"arm", "cancel"}),
    CLEANUP: frozenset({"armed", "bind-operation", "bind-vm", "deleting", "reconciled"}),
    RELAY: frozenset({"ready", "result"}),
}
_NAME = re.compile(r"(\d{8})\.json")
_STEP = re.compile(r"[a-z][a-z-]{0,39}")  # a step code of the worker's fixed vocabulary
STATE_FILE = "channel-{role}.json"
RELAY_FILE = "relay.json"
DETAIL_FILE = "relay-detail.txt"  # what the worker said, in its own fixed words: the relay's private record
REQUEST_SECONDS = 10
WORKER_SECONDS = 60
TICK_SECONDS = 15


class MailboxError(Exception):
    """The mailbox did not answer as expected: nothing is known from it."""


class Exists(MailboxError):
    """A write-once name is already taken: nothing was written."""


class Mailbox(Protocol):
    def put(self, name: str, data: bytes) -> None: ...  # write once: `Exists` if the name is taken
    def get(self, name: str) -> bytes | None: ...  # None: no such message
    def names(self, prefix: str) -> tuple[str, ...]: ...


def ensure_private(folder: Path) -> Path:
    """`folder`, created 0700 if missing, refused unless it is this user's private folder."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not private_folder(folder.lstat(), os.getuid()):
        raise PermissionError("not a private folder")
    return folder


class DirectoryMailbox:
    """A private folder in the mailbox's place, for tests and offline rehearsals."""

    def __init__(self, root: Path) -> None:
        self.root = ensure_private(root)

    def _path(self, name: str) -> Path:
        if not name or name.startswith("/") or ".." in name.split("/"):
            raise MailboxError("a name outside the mailbox")
        return self.root / name

    def put(self, name: str, data: bytes) -> None:
        path = self._path(name)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            raise Exists(name) from None
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())

    def get(self, name: str) -> bytes | None:
        path = self._path(name)
        return path.read_bytes() if path.is_file() else None

    def names(self, prefix: str) -> tuple[str, ...]:
        folder = self._path(prefix.rstrip("/"))
        if not folder.is_dir():
            return ()
        return tuple(sorted(str(p.relative_to(self.root)) for p in folder.iterdir() if p.is_file()))


def _urlopen(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)


class ObjectStoreMailbox:
    """A bucket of the provider's S3-compatible object storage, path-style, every request signed
    with Signature Version 4 by one role's access key. Writes are conditional (`If-None-Match: *`)
    so that a name is written once. `opener` sends a request; tests pass their own."""

    def __init__(
        self,
        endpoint: str,
        region: str,
        bucket: str,
        access_key: tuple[str, str],
        opener: Callable[[urllib.request.Request, float], Any] = _urlopen,
    ) -> None:
        if urllib.parse.urlsplit(endpoint).scheme != "https" or not bucket or "/" in bucket:
            raise ValueError("the mailbox needs an https endpoint and a bucket")
        self.endpoint, self.region, self.bucket, self.access_key, self.opener = (
            endpoint.rstrip("/"),
            region,
            bucket,
            access_key,
            opener,
        )

    def _call(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        from botocore.auth import S3SigV4Auth
        from botocore.awsrequest import AWSRequest
        from botocore.credentials import Credentials

        url = f"{self.endpoint}/{self.bucket}/{urllib.parse.quote(key)}"
        if query:
            url += "?" + urllib.parse.urlencode(sorted(query.items()), quote_via=urllib.parse.quote)
        signed = AWSRequest(
            method=method,
            url=url,
            data=body,
            headers={**(headers or {}), "x-amz-content-sha256": hashlib.sha256(body).hexdigest()},
        )
        S3SigV4Auth(Credentials(*self.access_key), "s3", self.region).add_auth(signed)
        request = urllib.request.Request(
            url, data=body if method == "PUT" else None, headers=dict(signed.headers.items()), method=method
        )
        try:
            with self.opener(request, REQUEST_SECONDS) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, b""
        except (OSError, ValueError, http.client.HTTPException) as error:  # an interrupted answer is none
            raise MailboxError("no answer") from error

    def put(self, name: str, data: bytes) -> None:
        status, _ = self._call("PUT", name, body=data, headers={"If-None-Match": "*"})
        if status in (409, 412):
            raise Exists(name)
        if status != 200:
            raise MailboxError(f"put {status}")

    def get(self, name: str) -> bytes | None:
        status, data = self._call("GET", name)
        if status == 404:
            return None
        if status != 200:
            raise MailboxError(f"get {status}")
        return data

    def names(self, prefix: str) -> tuple[str, ...]:
        found: list[str] = []
        query = {"list-type": "2", "prefix": prefix}
        while True:
            status, data = self._call("GET", query=query)
            if status != 200:
                raise MailboxError(f"list {status}")
            try:
                root = ET.fromstring(data)
            except ET.ParseError as error:
                raise MailboxError("an unreadable listing") from error
            space = root.tag.partition("}")[0] + "}" if root.tag.startswith("{") else ""
            found += [k.text or "" for k in root.iter(f"{space}Key")]
            token = root.findtext(f"{space}NextContinuationToken")
            if root.findtext(f"{space}IsTruncated") != "true" or not token:
                return tuple(sorted(found))
            query = {**query, "continuation-token": token}


# Messages.


@dataclasses.dataclass(frozen=True)
class Envelope:
    attempt: str
    generation: int
    sender: str
    sequence: int
    kind: str
    body: dict[str, Any]
    signature: str = ""

    def signed_bytes(self) -> bytes:
        fields = {k: v for k, v in dataclasses.asdict(self).items() if k != "signature"}
        return json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()

    def to_bytes(self) -> bytes:
        return json.dumps(dataclasses.asdict(self), sort_keys=True).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> Envelope:
        raw = json.loads(data)
        envelope = cls(**raw)
        types = (str, int, str, int, str, dict, str)
        values = (
            envelope.attempt,
            envelope.generation,
            envelope.sender,
            envelope.sequence,
            envelope.kind,
            envelope.body,
            envelope.signature,
        )
        if not all(type(v) is t for v, t in zip(values, types, strict=True)):
            raise ValueError("a malformed message")
        return envelope


def seal(envelope: Envelope, key: Ed25519PrivateKey) -> Envelope:
    signature = base64.b64encode(key.sign(envelope.signed_bytes())).decode()
    return dataclasses.replace(envelope, signature=signature)


def authentic(envelope: Envelope, key: Ed25519PublicKey) -> bool:
    try:
        key.verify(base64.b64decode(envelope.signature, validate=True), envelope.signed_bytes())
    except (InvalidSignature, ValueError):
        return False
    return envelope.kind in KINDS.get(envelope.sender, frozenset())


def public_text(key: Ed25519PublicKey) -> str:
    return base64.b64encode(_raw(key)).decode()


def _raw(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def load_public(text: str) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(text, validate=True))


def _private_file(path: Path) -> bytes:
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("a key file must be this user's, mode 0600")
    return path.read_bytes()


def load_signer(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(_private_file(path), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("not an Ed25519 key")
    return key


def keygen(path: Path) -> str:
    """A new signing key in a new 0600 file at `path`; its public key, which is not secret."""
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(pem)
    return public_text(key.public_key())


class Channel:
    """One party's end of one attempt's channel."""

    def __init__(
        self,
        mailbox: Mailbox,
        *,
        attempt: str,
        generation: int,
        role: str,
        signer: Ed25519PrivateKey,
        peers: Mapping[str, Ed25519PublicKey],
        state: Path,
    ) -> None:
        if role not in KINDS:
            raise ValueError("an unknown role")
        self.mailbox, self.attempt, self.generation, self.role, self.signer, self.peers = (
            mailbox,
            attempt,
            generation,
            role,
            signer,
            dict(peers),
        )
        own = _raw(signer.public_key())
        held = [_raw(key) for key in self.peers.values()]
        if own in held or len(set(held)) != len(held):
            raise ValueError("each role signs with its own key")  # a key on WSL never signs for the site
        self.path = ensure_private(state) / STATE_FILE.format(role=role)
        self.state: dict[str, Any] = {"sent": [], "delivered": 0, "accepted": {}, "gap": {}}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state.get("attempt") != [attempt, generation]:
                raise ValueError("this state is another attempt's")
        self.state["attempt"] = [attempt, generation]
        if not self.path.exists():  # a lost state: what this role sent is in the mailbox, under its own signature
            self.peers[role] = signer.public_key()
            mine = self._read(role)
            del self.peers[role]
            if self.gap(role):  # nothing is kept: the next open reads it all back again
                raise MailboxError("what this role sent cannot be read back yet")
            self.state["sent"] = [json.loads(e.to_bytes()) for e in mine]
            self.state["delivered"] = len(mine)
            self.state["accepted"].pop(role, None)
            self.state["gap"].pop(role, None)
            self._save()

    def prefix(self, sender: str) -> str:
        return f"{self.attempt}/g{self.generation}/{sender}/"

    def _save(self) -> None:
        _write_whole(self.path, json.dumps(self.state, sort_keys=True))

    def send(self, kind: str, body: dict[str, Any]) -> Envelope:
        """Sign the next message, keep it, then write what is not written yet (`flush`). It is kept
        before any write, so a mailbox that does not answer, or a crash, delays it and never loses
        it nor puts two messages under one sequence: the next `flush` writes it."""
        if kind not in KINDS[self.role]:
            raise PermissionError(f"{self.role} may not send {kind}")
        sequence = len(self.state["sent"]) + 1
        envelope = seal(Envelope(self.attempt, self.generation, self.role, sequence, kind, body), self.signer)
        self.state["sent"].append(json.loads(envelope.to_bytes()))
        self._save()
        self.flush()
        return envelope

    def flush(self) -> bool:
        """Write, in sequence order, every message sent and not yet written; whether all are now.
        It stops at the first the mailbox does not take, so none is written after a missing one."""
        sent = self.state["sent"]
        while (done := self.state["delivered"]) < len(sent):
            data = Envelope(**sent[done]).to_bytes()
            name = f"{self.prefix(self.role)}{done + 1:08d}.json"
            try:
                try:
                    self.mailbox.put(name, data)
                except Exists:  # written before a crash, or not ours: only the first counts as delivered
                    if self.mailbox.get(name) != data:
                        return False
            except MailboxError:
                return False
            self.state["delivered"] = done + 1
            self._save()
        return True

    def undelivered(self) -> int:
        return len(self.state["sent"]) - self.state["delivered"]

    def sent(self, kind: str) -> tuple[Envelope, ...]:
        return tuple(e for e in (Envelope(**raw) for raw in self.state["sent"]) if e.kind == kind)

    def _accept(self, envelope: Envelope, sender: str, sequence: int) -> bool:
        key = self.peers.get(sender)
        bound = (envelope.attempt, envelope.generation, envelope.sender, envelope.sequence) == (
            self.attempt,
            self.generation,
            sender,
            sequence,
        )
        return key is not None and bound and authentic(envelope, key)

    def receive(self, sender: str) -> tuple[Envelope, ...]:
        """Every message of `sender` accepted so far, after reading what the mailbox holds beyond
        them. A mailbox that does not answer leaves what was accepted before, and a gap: what it
        holds beyond them is unknown, so nothing is complete until it answers again."""
        accepted = self._read(sender)
        self._save()
        return accepted

    def _read(self, sender: str) -> tuple[Envelope, ...]:
        """As `receive`, in memory only. What was accepted before counts only while it still
        authenticates under the key this end holds for `sender` now: a key replaced since drops
        every message it does not sign, and the mailbox is read again from there."""
        accepted: list[dict[str, Any]] = self.state["accepted"].setdefault(sender, [])
        kept = 0
        for raw in accepted:
            try:
                if not self._accept(Envelope(**raw), sender, kept + 1):
                    break
            except (TypeError, ValueError):
                break
            kept += 1
        del accepted[kept:]
        listed: set[int] = set()
        unread = False
        try:
            listed = {
                int(m.group(1))
                for n in self.mailbox.names(self.prefix(sender))
                if (m := _NAME.fullmatch(n.rpartition("/")[2]))
            }
            while (expected := len(accepted) + 1) in listed:
                data = self.mailbox.get(f"{self.prefix(sender)}{expected:08d}.json")
                try:
                    envelope = Envelope.from_bytes(data or b"")
                except (ValueError, TypeError):
                    break
                if not self._accept(envelope, sender, expected):
                    break  # neither this nor anything after it counts
                accepted.append(json.loads(envelope.to_bytes()))
        except MailboxError:
            unread = True
        self.state["gap"][sender] = unread or any(s > len(accepted) for s in listed)
        return tuple(Envelope(**raw) for raw in accepted)

    def gap(self, sender: str) -> bool:
        """Whether something of `sender` beyond what was accepted may be there and cannot count
        yet: listed and not accepted, or not readable at the last `receive`."""
        return bool(self.state["gap"].get(sender, False))


@dataclasses.dataclass(frozen=True)
class Certificate:
    vm: str
    passed: bool
    reconciled: str  # the cleanup path's last published result: pending, clean or attention
    step: str = ""  # the worker's step code, when the relay sent one


def certify(channel: Channel) -> Certificate | None:
    """The run's authenticated outcome, read by the controller's end from the mailbox alone, or None."""
    arms = channel.sent("arm")
    if len(arms) != 1:
        return None
    nonce = arms[0].body.get("nonce")
    cleanup, relay = channel.receive(CLEANUP), channel.receive(RELAY)
    if channel.gap(CLEANUP) or channel.gap(RELAY):
        return None
    if not any(e.kind == "armed" and e.body.get("nonce") == nonce for e in cleanup):
        return None
    vms = {e.body.get("vm") for e in cleanup if e.kind == "bind-vm" and e.body.get("nonce") == nonce}
    results = [e.body for e in relay if e.kind == "result" and e.body.get("nonce") == nonce]
    if len(vms) != 1 or len(results) != 1:
        return None
    (vm,), result = tuple(vms), results[0]
    if not isinstance(vm, str) or result.get("vm") != vm or type(result.get("passed")) is not bool:
        return None
    reconciled = [e.body.get("result") for e in cleanup if e.kind == "reconciled" and e.body.get("nonce") == nonce]
    step = result.get("step")
    step = step if isinstance(step, str) and _STEP.fullmatch(step) else ""
    return Certificate(vm, result["passed"], str(reconciled[-1]) if reconciled else "pending", step)


# One site's configuration, the same format at both sites (the runbook).


@dataclasses.dataclass(frozen=True)
class SiteConfig:
    role: str
    attempt: str
    generation: int
    state: Path
    signing_key: Path
    peers: dict[str, str]  # role -> public key text
    mailbox: dict[str, str]
    section: dict[str, Any]  # the whole file, for what else a site reads (cleanup.py)

    def open(self, opener: Callable[[urllib.request.Request, float], Any] = _urlopen) -> Channel:
        box = self.mailbox
        if "directory" in box:
            mailbox: Mailbox = DirectoryMailbox(Path(box["directory"]))
        else:
            lines = _private_file(Path(box["access_key_file"])).decode().split()
            if len(lines) != 2:
                raise ValueError("an access key file holds its id and its secret")
            mailbox = ObjectStoreMailbox(box["endpoint"], box["region"], box["bucket"], (lines[0], lines[1]), opener)
        peers = {role: load_public(text) for role, text in self.peers.items()}
        return Channel(
            mailbox,
            attempt=self.attempt,
            generation=self.generation,
            role=self.role,
            signer=load_signer(self.signing_key),
            peers=peers,
            state=self.state,
        )


def load_config(path: Path) -> SiteConfig:
    data = tomllib.loads(_private_file(path).decode())
    site = data["channel"]
    return SiteConfig(
        site["role"],
        site["attempt"],
        int(site["generation"]),
        Path(site["state"]),
        Path(site["signing_key"]),
        dict(site["peers"]),
        dict(data["mailbox"]),
        data,
    )


# The relay.


class Relay:
    """The relay role, at the site. Once the cleanup path said `armed` and bound exactly one VM for
    the controller's one authorization, and that authorization names this relay's own approved
    plan and scope, it waits for that worker to be ready on the test network, starts its synthetic
    check once and signs the outcome as `result`, for that VM and the authorization's nonce. The
    start is kept in its state folder before it is asked for, so neither a restart nor a start
    that did not answer ever starts another. It starts nothing after an authenticated
    cancellation of that authorization, nor while the controller's messages may hold one it could
    not read (a gap), nor at or past its deadline: all three are looked at again once the start
    is kept, however long keeping it took, and the clock once more on the thread that asks, as
    its last act before asking, however late that thread runs. A start kept and not asked for is
    withdrawn. It holds no provider credential: the worker is reached
    through the provider's worker channel alone, and what the worker said beyond passed or failed
    and its step code (`step <code>`, a fixed word of its report) is never sent: it is kept in
    the relay's state folder (`DETAIL_FILE`, 0600), for the owner's record. Once the worker
    is ready, and before its start is kept, it says so (`ready`), once, for that VM and nonce:
    the controller's evidence that the bound worker, not only its VM, is there."""

    def __init__(
        self, channel: Channel, worker: WorkerChannel, *, scope: str, plan_digest: str, latest: datetime, clock: Clock
    ) -> None:
        if channel.role != RELAY:
            raise ValueError("the relay signs as the relay")
        self.channel, self.worker, self.scope, self.digest, self.latest, self.clock = (
            channel,
            worker,
            scope,
            plan_digest,
            latest,
            clock,
        )
        self.file = channel.path.parent / RELAY_FILE
        self.started: str | None = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else None

    def _ask(self, call: Callable[[], object]) -> tuple[bool, object]:
        try:
            return bounded(call, WORKER_SECONDS)
        except Exception:  # noqa: BLE001 - a worker that does not answer said nothing
            return False, None

    def _authorization(self) -> tuple[str, datetime] | None:
        """The nonce and deadline of the controller's one authorization, if it is this relay's own
        plan and scope and has been neither cancelled nor reached its deadline."""
        controller = self.channel.receive(CONTROLLER)
        arms = [e for e in controller if e.kind == "arm"]
        if len(arms) != 1:
            return None
        body = arms[0].body
        bound = (body.get("attempt"), body.get("generation"), body.get("plan_digest"), body.get("scope")) == (
            self.channel.attempt,
            self.channel.generation,
            self.digest,
            self.scope,
        )
        try:
            deadline = datetime.fromisoformat(str(body.get("deadline")))
        except ValueError:
            return None
        nonce = body.get("nonce")
        cancelled = any(e.kind == "cancel" and e.body.get("nonce") == nonce for e in controller)
        if not bound or not isinstance(nonce, str) or cancelled or deadline.tzinfo is None or deadline > self.latest:
            return None
        return nonce, deadline

    def _may_start(self, nonce: str) -> bool:
        """Whether the check may be started now: the controller's messages were all read just now
        (none listed and unread, where a cancellation may be), and they hold the authorization,
        not cancelled and before its deadline."""
        found = self._authorization()
        if self.channel.gap(CONTROLLER):
            return False
        return found is not None and found[0] == nonce and self.clock.now() < found[1]

    def _start(self, resource: Resource, deadline: datetime) -> bool:
        """Ask the worker for its check, at most once; whether it was asked. The thread that asks
        reads the clock as its last act before asking: at or past the deadline it asks nothing,
        and neither does a thread that had not got that far when the wait for it ended."""
        gate = threading.Lock()  # held to decide, once, whether the start goes out
        sent = abandoned = False

        def send() -> None:
            nonlocal sent
            with gate:
                if abandoned or self.clock.now() >= deadline:
                    return
                sent = True
            self.worker.check(resource, deadline)

        answered, _ = self._ask(send)
        if not answered:
            with gate:
                abandoned = not sent
        return sent

    def tick(self) -> bool:
        """One look; whether the result is sent (written or still queued)."""
        self.channel.flush()
        if self.channel.sent("result"):
            return True
        found = self._authorization()
        if found is None:
            return False
        nonce, deadline = found
        site = self.channel.receive(CLEANUP)
        vms = {e.body.get("vm") for e in site if e.kind == "bind-vm" and e.body.get("nonce") == nonce}
        armed = any(e.kind == "armed" and e.body.get("nonce") == nonce for e in site)
        if not armed or len(vms) != 1 or not isinstance(vm := next(iter(vms)), str):
            return False
        resource = Resource(vm, self.scope, self.channel.attempt)
        bind = getattr(self.worker, "bind", None)
        if callable(bind):  # what the cleanup path bound with the VM (its private address), for the worker channel
            bind(resource, [e.body for e in site if e.kind == "bind-vm" and e.body.get("vm") == vm][-1])
        if self.started != vm:
            if not self._may_start(nonce):
                return False
            answered, ready = self._ask(lambda: self.worker.ready(resource))
            if not answered or ready is not True:
                return False
            if not any(e.body.get("vm") == vm and e.body.get("nonce") == nonce for e in self.channel.sent("ready")):
                self.channel.send("ready", {"nonce": nonce, "vm": vm})
            self.started = vm
            _write_whole(self.file, json.dumps(vm))  # kept before it is asked: never a second start
            # Looked at once the start is kept, and the clock again on the thread that asks.
            if not self._may_start(nonce) or not self._start(resource, deadline):
                self.file.unlink()  # nothing was asked
                self.started = None
                return False
        answered, outcome = self._ask(lambda: self.worker.result(resource))
        if not answered or not isinstance(outcome, CheckResult) or type(outcome.passed) is not bool:
            return False
        _write_whole(self.file.with_name(DETAIL_FILE), outcome.detail + "\n")
        body: dict[str, Any] = {"nonce": nonce, "vm": vm, "passed": outcome.passed}
        words = outcome.detail.split()
        if len(words) > 1 and words[0] == "step" and _STEP.fullmatch(words[1]):
            body["step"] = words[1]  # a fixed word of the worker's report: nothing else it said
        self.channel.send("result", body)
        return True


def build_relay(config_file: Path, clock: Clock, importer: Callable[[str], Any]) -> Relay:
    """The relay a relay configuration describes: the approved plan (refused unless it has the
    approved digest), the channel as the relay role, and the provider's worker channel. The plan
    is also compared with the controller's signed authorization before the worker is reached."""
    config = load_config(config_file)
    if config.role != RELAY:
        raise ValueError("wrong-role")
    section = config.section["relay"]
    plan, _ = plans.load(Path(section["plan"]))
    if plan is None or plan.attempt != config.attempt or plan.digest != section["plan_digest"]:
        raise ValueError("plan-changed")
    worker = make_hooks(load_module(plan.provider, importer), plan, site=config.section).channel
    return Relay(
        config.open(), worker, scope=plan.scope, plan_digest=plan.digest, latest=plan.expires_at, clock=clock
    )


USAGE = "usage: python -m tools.provider_trials.channel {keygen KEYFILE | retrieve --config FILE | relay {watch | once} --config FILE}"


def main(
    argv: Sequence[str], clock: Clock | None = None, importer: Callable[[str], Any] = importlib.import_module
) -> int:
    """`keygen KEYFILE` prints the new key's public half; `retrieve` first writes what the
    controller's end still holds unwritten, then prints the run's certified outcome in a fixed
    vocabulary, or `uncertified`; `relay` runs the relay until its result is
    in the mailbox (`watch`), or looks once."""
    match list(argv):
        case ["keygen", keyfile]:
            print(f"public {keygen(Path(keyfile))}")
            return 0
        case ["retrieve", "--config", file]:
            config = load_config(Path(file))
            if config.role != CONTROLLER:
                print("error wrong-role config", file=sys.stderr)
                return 2
            try:
                wsl = config.open()
                wsl.flush()  # what this end sent and the mailbox did not take yet, a `cancel` among them
                certificate = certify(wsl)
            except MailboxError:
                certificate = None
            if certificate is None:
                print("uncertified")
                return 1
            step = f" step {certificate.step}" if certificate.step else ""
            print(f"certified check {'passed' if certificate.passed else 'failed'}{step} cleanup {certificate.reconciled}")
            return 0
        case ["relay", ("watch" | "once") as command, "--config", file]:
            clock = clock or SystemClock()
            try:
                relay = build_relay(Path(file), clock, importer)
            except Refused as refusal:
                print(f"error {refusal.diagnostic.code.value} trial", file=sys.stderr)
                return 2
            except MailboxError:
                print("error mailbox-unavailable channel", file=sys.stderr)
                return 2
            except (OSError, KeyError, ValueError, TypeError) as error:
                print(f"error helper-config-invalid {type(error).__name__}", file=sys.stderr)
                return 2
            while True:
                if relay.tick() and relay.channel.undelivered() == 0:
                    print("relayed result", flush=True)
                    return 0
                if command == "once":
                    print("relayed nothing", flush=True)
                    return 1
                clock.sleep(TICK_SECONDS)
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main(sys.argv[1:]))
