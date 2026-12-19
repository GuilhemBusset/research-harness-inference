"""Only the site's authenticated observations certify a run, over one mailbox both sites reach
outbound, and they outlast the worker and a restart of WSL."""

from __future__ import annotations

import dataclasses
import email.message
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Self

import pytest
from botocore.auth import S3SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from provider_trials import channel, expiry
from provider_trials import plan as plans
from provider_trials.channel import (
    CLEANUP,
    CONTROLLER,
    RELAY,
    Certificate,
    Channel,
    Envelope,
    Exists,
    MailboxError,
    ObjectStoreMailbox,
    certify,
    seal,
)
from provider_trials.cleanup import Flag
from provider_trials.controller import Resource
from provider_trials.journal import OperationStatus

if TYPE_CHECKING:
    from pathlib import Path

Sites = Any  # conftest.Sites: a fixture, not importable by name
ATTEMPT, NONCE, VM = "attempt-0001", "ab" * 16, "server-1"


def exchange(ends: dict[str, Channel], vm: str = VM, *, result: bool = True) -> None:
    """A genuine run's messages: the arm, the cleanup path's armed and VM binding, the relay's
    result, and the reconciled outcome."""
    ends[CONTROLLER].send("arm", {"nonce": NONCE})
    ends[CLEANUP].send("armed", {"nonce": NONCE})
    ends[CLEANUP].send("bind-vm", {"nonce": NONCE, "vm": VM})
    if result:
        ends[RELAY].send("result", {"nonce": NONCE, "vm": vm, "passed": True})
    ends[CLEANUP].send("reconciled", {"nonce": NONCE, "result": "clean", "flags": []})


def ends(sites: Sites, **changes: Any) -> dict[str, Channel]:
    return {role: sites.channel(role, **changes) for role in (CONTROLLER, CLEANUP, RELAY)}


def test_a_genuine_result_is_certified_after_the_worker_is_gone_and_wsl_restarts(
    sites: Sites, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sites.scope.create(VM)
    exchange(ends(sites))
    sites.scope.live.pop(VM)  # the worker is deleted: nothing of the result was kept on it
    # WSL restarts: a new process, from its configuration, reads the result from the mailbox.
    key = tmp_path / "controller.pem"
    pem = sites.keys[CONTROLLER].private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    key.write_bytes(pem)
    key.chmod(0o600)
    peers = "\n".join(f'{role} = "{channel.public_text(sites.keys[role].public_key())}"' for role in (CLEANUP, RELAY))
    config = tmp_path / "wsl.toml"
    config.write_text(
        f'[channel]\nrole = "controller"\nattempt = "{ATTEMPT}"\ngeneration = 1\nstate = "{sites.root / CONTROLLER}"\nsigning_key = "{key}"\n'
        f'[channel.peers]\n{peers}\n[mailbox]\ndirectory = "{sites.mailbox.root}"\n'
    )
    config.chmod(0o600)
    assert channel.main(["retrieve", "--config", str(config)]) == 0
    assert capsys.readouterr().out == "certified check passed cleanup clean\n"
    assert certify(sites.channel(CONTROLLER)) == Certificate(VM, True, "clean")
    # Even with WSL's state folder lost, its own arm and the site's messages are in the mailbox.
    assert certify(sites.channel(CONTROLLER, state=tmp_path / "lost")) == Certificate(VM, True, "clean")


def test_a_new_signing_key_is_private_and_only_its_public_half_is_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert channel.main(["keygen", str(tmp_path / "relay.pem")]) == 0
    assert (tmp_path / "relay.pem").stat().st_mode & 0o777 == 0o600
    public = capsys.readouterr().out.removeprefix("public ").strip()
    assert (
        channel.load_public(public).public_bytes_raw()
        == channel.load_signer(tmp_path / "relay.pem").public_key().public_bytes_raw()
    )


@pytest.mark.parametrize("source", [{"attempt": "attempt-0000"}, {"generation": 2}])
def test_a_result_replayed_from_another_attempt_or_generation_certifies_nothing(
    sites: Sites, source: dict[str, Any]
) -> None:
    exchange(ends(sites, state=sites.root / "earlier", **source))  # an earlier run's genuine messages
    mine = ends(sites)
    old = sites.channel(RELAY, state=sites.root / "earlier", **source).prefix(RELAY)
    exchange(mine, result=False)
    sites.mailbox.put(mine[RELAY].prefix(RELAY) + "00000001.json", sites.mailbox.get(old + "00000001.json"))
    assert certify(mine[CONTROLLER]) is None


def test_a_message_replayed_under_a_later_sequence_counts_once_even_after_a_restart(sites: Sites) -> None:
    run = ends(sites)
    exchange(run)
    assert certify(run[CONTROLLER]) is not None
    prefix = run[RELAY].prefix(RELAY)
    sites.mailbox.put(prefix + "00000002.json", sites.mailbox.get(prefix + "00000001.json"))
    restarted = sites.channel(CONTROLLER)
    assert len(restarted.receive(RELAY)) == 1 and restarted.gap(RELAY)
    assert certify(restarted) is None


def test_a_result_for_another_vm_certifies_nothing(sites: Sites) -> None:
    run = ends(sites)
    exchange(run, vm="server-9")
    assert certify(run[CONTROLLER]) is None


def test_a_vm_the_provider_shows_as_another_attempts_is_never_bound_checked_or_certified(
    sites: Sites, bench: Any
) -> None:
    cloud = bench.cloud
    cloud.clock = sites.clock
    cloud.ready_after = cloud.check_seconds = 0
    helper = sites.start_helper()
    sites.arm()
    # The create's record names a server that is another attempt's, ready and passing its check.
    sites.scope.status, sites.scope.made = OperationStatus.SUCCEEDED, VM
    sites.scope.live[VM] = Resource(VM, sites.scope.scope, "another-attempt")
    assert cloud._make("another-attempt").ident == VM  # as the worker channel reaches it
    relay = channel.build_relay(sites.configure(RELAY, "relay", ""), sites.clock, bench.importer)
    sites.clock.others.append(relay.tick)
    for _ in range(4):
        sites.clock.sleep(15)
    wsl = sites.channel(CONTROLLER)
    assert certify(wsl) is None and "check" not in cloud.calls
    kinds = {e.kind: e.body for e in wsl.receive(CLEANUP)}
    assert "bind-vm" not in kinds and not relay.channel.sent("result")
    # The warning is the owner's, kept and published.
    assert helper.flags == (Flag.OWNERSHIP_UNCERTAIN,) and kinds["reconciled"]["flags"] == ["ownership-uncertain"]


def test_a_lost_message_certifies_nothing_until_it_arrives(sites: Sites) -> None:
    run = ends(sites)
    exchange(run)
    binding = run[CLEANUP].prefix(CLEANUP) + "00000002.json"
    held = sites.mailbox.get(binding)
    os.unlink(sites.mailbox.root / binding)  # the bind-vm message is lost on the way
    assert certify(run[CONTROLLER]) is None and run[CONTROLLER].gap(CLEANUP)
    sites.mailbox.put(binding, held)
    assert certify(run[CONTROLLER]) == Certificate(VM, True, "clean")


def test_a_listed_message_that_cannot_be_read_certifies_nothing_even_after_a_restart(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = ends(sites)
    exchange(run)
    prefix = run[RELAY].prefix(RELAY)
    sites.mailbox.put(prefix + "00000002.json", sites.mailbox.get(prefix + "00000001.json"))  # a replay
    get = sites.mailbox.get

    def unavailable(name: str) -> bytes | None:
        if name == prefix + "00000002.json":
            raise MailboxError("unavailable")
        return get(name)

    monkeypatch.setattr(sites.mailbox, "get", unavailable)
    assert certify(run[CONTROLLER]) is None
    assert certify(sites.channel(CONTROLLER)) is None  # a restarted reader is no less uncertain


def test_without_the_relays_result_nothing_is_certified(sites: Sites) -> None:
    run = ends(sites)
    exchange(run, result=False)
    assert certify(run[CONTROLLER]) is None


def test_the_worker_holds_no_key_and_each_role_writes_only_its_own_kinds(sites: Sites) -> None:
    run = ends(sites)
    exchange(run, result=False)
    body = {"nonce": NONCE, "vm": VM, "passed": True}
    forged = seal(Envelope(ATTEMPT, 1, RELAY, 1, "result", body), Ed25519PrivateKey.generate())
    sites.mailbox.put(run[RELAY].prefix(RELAY) + "00000001.json", forged.to_bytes())
    assert certify(run[CONTROLLER]) is None
    for role, kind in ((RELAY, "bind-vm"), (CLEANUP, "result"), (CONTROLLER, "armed"), (CLEANUP, "arm")):
        with pytest.raises(PermissionError):
            run[role].send(kind, body)


def test_the_relay_signs_the_bound_workers_check_once_and_the_run_is_certified(
    sites: Sites, bench: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.cloud.clock = sites.clock
    config = sites.configure(RELAY, "relay", "")
    assert channel.main(["relay", "once", "--config", str(config)], sites.clock, bench.importer) == 1  # nothing armed yet
    sites.start_helper()
    sites.arm()
    sites.scope.create(VM)
    bench.cloud._make(ATTEMPT)  # the same server, as the worker channel reaches it
    relay = channel.build_relay(config, sites.clock, bench.importer)
    sites.clock.others.append(relay.tick)
    while not relay.channel.sent("result"):
        sites.clock.sleep(15)
    assert certify(sites.channel(CONTROLLER)) == Certificate(VM, True, "pending")
    assert bench.cloud.calls.count("check") == 1
    capsys.readouterr()
    assert channel.main(["relay", "watch", "--config", str(config)], sites.clock, bench.importer) == 0
    assert capsys.readouterr().out == "relayed result\n" and bench.cloud.calls.count("check") == 1


def unreadable(monkeypatch: pytest.MonkeyPatch, when: Any) -> None:
    """While `when()`, no mailbox answers a read of what the controller wrote after its `arm`."""
    get = channel.DirectoryMailbox.get

    def broken(self: channel.DirectoryMailbox, name: str) -> bytes | None:
        if when() and f"/{CONTROLLER}/" in name and not name.endswith("00000001.json"):
            raise MailboxError("no answer")
        return get(self, name)

    monkeypatch.setattr(channel.DirectoryMailbox, "get", broken)


def slow_start_record(monkeypatch: pytest.MonkeyPatch, meanwhile: Any) -> None:
    """Keeping the relay's start takes long enough for `meanwhile()` to happen first."""
    write = channel._write_whole

    def slow(path: Path, text: str) -> None:
        if path.name == channel.RELAY_FILE:
            meanwhile()
        write(path, text)

    monkeypatch.setattr(channel, "_write_whole", slow)


STOPS = (
    "another-plan",
    "cancelled",
    "cancellation-unread",
    "deadline-during-readiness",
    "deadline-while-the-start-is-kept",
    "deadline-before-the-start-is-sent",
    "start-unanswered",
)


@pytest.mark.parametrize("stop", STOPS)
def test_the_relay_starts_the_check_only_for_its_own_live_authorization_and_only_once(
    sites: Sites, bench: Any, stop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = bench.cloud
    cloud.clock = sites.clock
    sites.start_helper()
    auth = sites.arm()
    sites.scope.create(VM)
    cloud._make(ATTEMPT)
    cloud.ready_after = cloud.check_seconds = 0
    sites.clock.sleep(15)  # armed and bound
    other, _ = plans.parse_table({**bench.plan, "scope": "other-project"})
    assert other is not None
    config = sites.configure(RELAY, "relay", "", digest=other.digest if stop == "another-plan" else None)
    if stop == "another-plan":  # the relay's own plan is approved, but it is not the one authorized
        copy = config.parent / "plan.toml"
        copy.write_text(copy.read_text().replace(sites.binding.scope, other.scope))
        cloud.scope = cloud.bound = other.scope
    elif stop == "cancelled":
        expiry.cancel(sites.channel(CONTROLLER))
    elif stop == "cancellation-unread":  # it is in the mailbox, listed, and the relay cannot read it
        expiry.cancel(sites.channel(CONTROLLER))
        unreadable(monkeypatch, lambda: True)
    elif stop == "deadline-during-readiness":
        sites.clock.moment = auth.deadline - timedelta(seconds=1)
        cloud.on["ready"] = lambda: setattr(sites.clock, "moment", auth.deadline)
    elif stop == "deadline-while-the-start-is-kept":
        sites.clock.moment = auth.deadline - timedelta(seconds=1)
        slow_start_record(monkeypatch, lambda: setattr(sites.clock, "moment", auth.deadline))
    elif stop == "deadline-before-the-start-is-sent":  # the thread that sends it runs late
        sites.clock.moment = auth.deadline - timedelta(seconds=1)
        bounded = channel.bounded

        def delayed(call: Any, seconds: float) -> tuple[bool, object]:
            if (sites.root / RELAY / channel.RELAY_FILE).exists():  # the start is kept, and all was read again
                sites.clock.moment = auth.deadline
            return bounded(call, seconds)

        monkeypatch.setattr(channel, "bounded", delayed)
    else:

        def unanswered() -> None:  # the start may have reached the worker: its answer did not come back
            raise TimeoutError

        cloud.on["check"] = unanswered

    relay = channel.build_relay(config, sites.clock, bench.importer)
    sites.clock.others.clear()
    for _ in range(3):
        relay.tick()
        relay = channel.build_relay(config, sites.clock, bench.importer)  # and after a restart
    assert cloud.calls.count("check") == (1 if stop == "start-unanswered" else 0)
    if stop != "start-unanswered":
        assert certify(sites.channel(CONTROLLER)) is None


def test_a_cancellation_the_relay_cannot_read_while_keeping_its_start_delays_the_one_start(
    sites: Sites, bench: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = bench.cloud
    cloud.clock = sites.clock
    sites.start_helper()
    sites.arm()
    sites.scope.create(VM)
    cloud._make(ATTEMPT)
    cloud.ready_after = cloud.check_seconds = 0
    sites.clock.sleep(15)  # armed and bound
    relay = channel.build_relay(sites.configure(RELAY, "relay", ""), sites.clock, bench.importer)
    wsl = sites.channel(CONTROLLER)
    with monkeypatch.context() as patch:
        unreadable(patch, lambda: True)
        # While the start is kept, the controller writes something the relay cannot read yet.
        slow_start_record(patch, lambda: wsl.sent("cancel") or wsl.send("cancel", {"nonce": "00" * 16}))
        assert relay.tick() is False and cloud.calls.count("check") == 0  # it may cancel this authorization
    assert relay.tick() is True and relay.tick() is True  # read: it was another's, and stops nothing
    assert cloud.calls.count("check") == 1
    assert certify(sites.channel(CONTROLLER)) == Certificate(VM, True, "pending")


def test_a_read_back_the_mailbox_interrupted_is_read_again_on_the_next_open(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange(ends(sites))
    state = sites.root / "rebuilt"  # WSL's state is lost

    def offline(prefix: str) -> tuple[str, ...]:
        raise MailboxError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(sites.mailbox, "names", offline)
        with pytest.raises(MailboxError):
            sites.channel(CONTROLLER, state=state)
    assert certify(sites.channel(CONTROLLER, state=state)) == Certificate(VM, True, "clean")

# The real transport: an S3-compatible bucket, here in memory, that checks each request's
# signature against its access key's secret and lets each role's key write under its own prefix.


@dataclasses.dataclass
class Answer:
    status: int
    data: bytes

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.data


@dataclasses.dataclass
class ObjectStore:
    keys: dict[str, tuple[str, str]]  # access key id -> (secret, the role it writes for)
    page: int = 2
    objects: dict[str, bytes] = dataclasses.field(default_factory=dict)

    def refuse(self, request: urllib.request.Request, code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(request.full_url, code, "refused", email.message.Message(), None)

    def __call__(self, request: urllib.request.Request, timeout: float) -> Answer:
        assert request.full_url.startswith("https://objects.example.com/rhi-trials/")
        url = urllib.parse.urlsplit(request.full_url)
        key = urllib.parse.unquote(url.path.removeprefix("/rhi-trials/"))
        found = re.search(r"Credential=([^/]+)/", str(request.get_header("Authorization")))
        if (
            found is None
            or found.group(1) not in self.keys
            or not self.signed(request, found.group(1), self.keys[found.group(1)][0])
        ):
            raise self.refuse(request, 403)
        role = self.keys[found.group(1)][1]
        if request.get_method() == "PUT":
            if key.split("/")[2:3] != [role]:
                raise self.refuse(request, 403)
            if key in self.objects:
                raise self.refuse(request, 412)
            self.objects[key] = bytes(request.data or b"")  # ty: ignore[invalid-argument-type] - always bytes here
            return Answer(200, b"")
        if key:
            if key not in self.objects:
                raise self.refuse(request, 404)
            return Answer(200, self.objects[key])
        query = dict(urllib.parse.parse_qsl(url.query))
        names = sorted(k for k in self.objects if k.startswith(query["prefix"]))
        start = int(query.get("continuation-token", "0"))
        chunk, more = names[start : start + self.page], start + self.page < len(names)
        keys = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in chunk)
        tail = (
            f"<IsTruncated>true</IsTruncated><NextContinuationToken>{start + self.page}</NextContinuationToken>"
            if more
            else "<IsTruncated>false</IsTruncated>"
        )
        return Answer(
            200,
            f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{keys}{tail}</ListBucketResult>'.encode(),
        )

    @staticmethod
    def signed(request: urllib.request.Request, access: str, secret: str) -> bool:
        headers = {k: v for k, v in request.header_items() if k.lower() != "authorization"}
        again = AWSRequest(method=request.get_method(), url=request.full_url, data=request.data or b"", headers=headers)
        again.context["timestamp"] = headers["X-amz-date"]
        signer = S3SigV4Auth(Credentials(access, secret), "s3", "region-1")
        return (
            f"Signature={signer.signature(signer.string_to_sign(again, signer.canonical_request(again)), again)}"
            in str(request.get_header("Authorization"))
        )


def test_both_sites_exchange_through_the_object_store_each_with_its_own_scoped_key(sites: Sites) -> None:
    store = ObjectStore({f"{role}-key": (f"{role}-secret", role) for role in (CONTROLLER, CLEANUP, RELAY)})

    def box(access: tuple[str, str]) -> ObjectStoreMailbox:
        return ObjectStoreMailbox("https://objects.example.com", "region-1", "rhi-trials", access, store)

    run = {
        role: Channel(
            box((f"{role}-key", f"{role}-secret")),
            attempt=ATTEMPT,
            generation=1,
            role=role,
            signer=sites.keys[role],
            peers={r: k.public_key() for r, k in sites.keys.items() if r != role},
            state=sites.root / f"store-{role}",
        )
        for role in (CONTROLLER, CLEANUP, RELAY)
    }
    exchange(run)
    assert certify(run[CONTROLLER]) == Certificate(VM, True, "clean")  # four messages, listed over two pages
    envelope = run[CONTROLLER].sent("arm")[0].to_bytes()
    with pytest.raises(MailboxError):  # the cleanup path's key cannot write as the controller
        box(("cleanup-key", "cleanup-secret")).put(f"{ATTEMPT}/g1/controller/00000002.json", envelope)
    with pytest.raises(MailboxError):  # nor can a request signed with the wrong secret, or no key
        box(("controller-key", "another-secret")).get(f"{ATTEMPT}/g1/controller/00000001.json")
    with pytest.raises(Exists):
        box(("controller-key", "controller-secret")).put(f"{ATTEMPT}/g1/controller/00000001.json", envelope)
    assert box(("relay-key", "relay-secret")).get(f"{ATTEMPT}/g1/relay/00000009.json") is None


def test_what_was_accepted_counts_only_under_the_key_held_now(sites: Sites) -> None:
    sites.scope.create(VM)
    exchange(ends(sites))
    assert certify(sites.channel(CONTROLLER)) is not None  # accepted, and kept in WSL's state
    sites.keys[CLEANUP] = Ed25519PrivateKey.generate()  # the configuration now names another cleanup key
    wsl = sites.channel(CONTROLLER)
    assert wsl.receive(CLEANUP) == () and wsl.gap(CLEANUP) and certify(wsl) is None
