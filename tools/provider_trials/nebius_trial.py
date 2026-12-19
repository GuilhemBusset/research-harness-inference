"""Nebius's trial module (docs/runbooks/provider-trials-nebius.md, "Run one trial";
docs/design/external-coursework-gpus.md, sections 3.3, 5 and 7), dispatched by

    uv run --locked python -m tools.provider_trials run nebius

It connects the controller (`controller.py`) and the independent expiry (`expiry.py`,
`cleanup.py`, `channel.py`) to Nebius AI Cloud for one regular VM of one preset in the isolated
trials project. `hooks(plan)` gives the controller its hooks on the operator's host; on a helper
`hooks(plan, site=...)` gives the reconciler its cleaner and the relay its worker channel.

**Where the settings come from.** The plan names the attempt, the project (`scope`), the region
(`site`), the preset (`shape`) and the two credential files. Everything else of the site is in the
operator's private site file, at a fixed path under the operator's home (`SITE_FILE`, 0600, never
in the checkout): the module's private state folder, the attempt's channel configuration, the
two service accounts, the dedicated subnet and security group, the relay's and the site's
addresses, the helper's own resources (`protected`), the cleanup path, the bundle, the RTX
platform and its image, the non-GPU fixture (`[nebius.fixture]`) and the owner's current scope
approval (`[nebius.approval]`). A helper reads only its own configuration.

**The gate before the one create** (`Probe.probe`, as the controller's preflight; the launcher
sends nothing unless it passed in this process for this plan, within `PREFLIGHT_MAX_AGE`), each
refusal a fixed diagnostic and nothing created:

- the site file is the operator's and complete (`site-config-invalid site`); the channel
  configuration is this attempt's controller end;
- the owner's scope approval names this plan's project and digest and has not expired
  (`scope-unapproved scope`); the launcher reads it again at the moment it sends the create, and
  sends nothing once it has expired or changed;
- for a GPU attempt, the authenticated rehearsal (`rehearsal`): the fixture attempt's mailbox, read
  through its own controller channel with no gap, shows that a non-GPU VM of this project was
  removed by the independent expiry while the controller was gone, recently, through the same
  cleanup key: one `arm` and no `cancel` from this host, the cleanup path's `armed` under the
  configured cleanup account (`account`, as Nebius authenticated the helper's own credential), a
  create it saw succeed and exactly one VM it bound, its published results starting `pending` at
  the deadline and ending `clean` with no flag, and that VM among what it published as `retired`
  (a delete of its own that Nebius took and finished successfully, then a get that found nothing:
  a delete it was refused, followed by someone else's removal, is none), and every delete it
  published (`deleting`), that VM's among them, sent under that same account, as Nebius
  authenticated the connection that sent it: a helper restarted with another credential after it
  armed (the launch editor) removes the fixture just as well, and proves nothing. Every message,
  the cached ones too, is checked again under the cleanup key this attempt's channel names now. A recent `clean` alone is no
  rehearsal: a cancellation, a rejected create, or a VM removed by someone else while a listing
  failed also ends clean (`rehearsal-unproven guard`);
- a fresh read-only preflight with the launch credential: it is the configured service account of
  the project, the project is in the plan's region, the platform lists the preset (for a GPU
  attempt one RTX PRO 6000 of 96 GB on a platform of `nebius.PLATFORMS`; for the fixture no GPU),
  the image is ready, neither unsupported for the platform or the preset nor recommending only
  other platforms, with a stated minimum disk that fits the boot disk, the regular GPU quota has
  room, and the calculator's hourly estimate;
- the network (`network-unsafe network`): the subnet is the project's, ready, with private pools
  only; the interface's groups are the dedicated one and, since Nebius does not say whether it
  still applies beside a named group, the network's default group (allow-all); their rules,
  combined and ordered by `status.effective_priority` as Nebius reads them, admit ingress only from
  the relay to the worker's port and egress only to the relay and the site's addresses: any rule
  that allows more before a deny-all of its direction, a rule naming a group, a rule without an
  effective priority, or a rule that is not `READY` (one coming or going), is refused;
- the effective authorization: the launch account's permits are all on the project; the cleanup
  credential is the configured cleanup account, distinct from the launch one, with at least one
  permit, all on the project, each of a role the owner verified as deletion-only
  (`deletion_roles`, never `editor` or `admin`). The cleaner calls Nebius itself with that
  credential, so no constrained interface stands in front of it: anything else is broad and
  refused (`cleanup-identity-broad account`);
- the inventory: every instance, disk, snapshot, image and allocation of the project is one of the
  helper's (`protected`, a list the site file must hold, empty or not: a missing one is no
  protection, and the site file is refused; none of those carries a trial's label); anything else
  is a foreign resource, and the controller refuses the scope.

**The one create** (`Launcher.create`): `compute.v1.InstanceService.Create`, once, never retried,
by a deterministic name, so that Nebius itself refuses a second instance of the attempt. A regular
VM (on demand, no preemption, reservations forbidden, no recovery) of the plan's preset on the
mode's platform, a managed boot disk of the image, one interface on the dedicated subnet in the
dedicated group with a private address and no public one, no service account, and cloud-init user
data that boots the worker from the bundle with no management credential (`user_data`). Every
resource carries the attempt's label. The user data also carries the attempt's one-time bootstrap
key, drawn for this create, and the instance its public half (`rhi-bootstrap`): the provider-side
bootstrap channel that binds the worker's own key to this VM and generation. The request's digest and time are written to the private
record before it is sent, then the operation's and the VM's identifiers once Nebius answers
(`Records`), so the request, the operation and the VM stay tied together. A refusal by status
(quota or stock, denied, invalid) is `Rejected`; any other failure, or no answer, is a lost
reply. The approval, the preflight's freshness and the create's deadline are read again after
the record is written, immediately before the send, against one clock read taken after the site
file's last read: a write, or that read, suspended past any of them sends nothing (`unsent`). The VM is then read back: a public address, another group, a service account,
a preemptible or another shape stops the run (a lost reply), and cleanup starts. Once it runs, its
interface's status must show the dedicated group, alone, in effect: none shown is no protection.

**The channel.** On the operator's host the worker channel (`MailboxWorker`) is ready once the
create's operation has succeeded, the VM runs as requested (read again: a public address assigned
once it runs stops the run), the cleanup path bound it (`bind-vm`) and the relay said, signed,
that its worker answered ready (`ready`); `check` sends nothing (the controller writes only `arm`
and `cancel`: the relay starts the check), and the result is the run's certificate
(`channel.certify`), for that VM. On the relay's host it is `worker.RemoteWorker` over the test
network (`RelayWorker`): the cleanup path binds a running VM it shows as private
(`Cleaner.describe`, with the cleanup credential) with its private address and bootstrap label,
and the relay pins the worker's key only when the bootstrap key endorsed it, then starts the
check and signs its result. The result stays in the mailbox after the VM is deleted and while WSL
is off.

**Cleanup** (`Cleaner`, the cleanup credential alone, bound to the project): the instances, boot
and standalone disks, snapshots, images and allocations labelled with the attempt, each kind
listed apart from the VM, `PAGE` at a time (Compute refuses a larger page), so that what outlives
the VM is still found. A resource's identity is `<kind>:<Nebius ID>`. A delete is by immutable ID, after a get in the project that still shows the
attempt's label; a helper resource is never deleted, and nothing is while the helper's list cannot
be read (`NotOwned`). The deletion's operation is followed until it is done or `DELETE_POLLS` run
out, and kept in the private record until it is done: a lookup of a resource whose delete is still
running answers nothing, so the attempt is not released on its absence, in this pass or any later
one. Only a later get's NOT_FOUND counts as gone. A delete is written to the record as an intent
(`delete_intents`) before it is sent, and the intent is withdrawn only by an answer that settles
the call: an operation to follow, or a refusal that started nothing (NOT_FOUND, a refused
credential, a status of `REFUSALS`). A delete whose reply was lost, or that named no operation,
may have been taken: its intent stays, and while it does an empty inventory is no answer
(`DeletionPending`), on the operator's host and on a helper, so no pass releases the attempt and a
helper never publishes `clean`. For an instance, a disk or an image the project's operation list
settles it: once the resource is not found and that list, read whole, shows no operation on it
that is not done, the intent is withdrawn. A snapshot or an allocation has no such list, so
nothing here can show that the lost operation ended, not even a later delete that did: the intent
stays for good, and only the operator's word releases the attempt (`reconcile`, the reference
retyped), after the owner has read that resource's operations in the console. On a helper the record is kept in its own
channel state (`nebius-cleaner`), so a restarted reconciler still follows the deletes it sent; a
delete whose operation ended successfully is kept as the cleaner's own (`retired`). A helper's
delete is recorded with the service account its connection authenticated as, read on that
connection just before the delete (`deletions`, which the reconciler publishes as `deleting`:
the resource, the operation and that account). On the operator's host those operations are read
at Nebius too (`_helper_deleting`): while one is not done, its resource is listed as the attempt's
and its lookup answers nothing, so neither a pass nor the operator's word releases the attempt on
an empty inventory; and an empty inventory is no answer while the cleanup path's messages cannot
be read whole. A delete is published once the helper's call returns and the mailbox takes it, so
one still being followed there (`DELETE_POLLS`), or sent while the mailbox took nothing, is not
known here: once the cleanup path may be deleting on its own (this host's `cancel`, or the
authorization's deadline), an empty inventory is an answer only after its signed `clean`, which
it publishes after every delete it sent has ended. Until then a pass does not release the
attempt; the operator's word can, after the owner has read the operations in the console, but
never against what Nebius shows here: a resource that is no longer found is gone only when the
project's operation list (instances, disks and images have one) shows no operation on it that is
not done, whoever sent it (`_unfinished`). `operation` reads the create's operation, from
the reply or, after a lost reply, from the project's operation list for the instance its name
shows: a failed one is a rejected create, whatever it left (still listed and deleted). Without it,
a running instance under the attempt's name is a create that ended, and one only ever seen
creating keeps it pending, found or not. `residual` is whether anything of the attempt is still
listed, the billable inventory. Nebius's bill is still the owner's to read (the runbook).

**The guard** is `expiry.RemoteGuard` over the attempt's channel, on the cleanup path the
preflight demonstrated, and armed only when the helper's `armed` names the configured cleanup
account (`Cleaner.identity`, the helper's own credential as Nebius authenticates it): a helper
holding the launch editor, or any other credential, arms nothing. A helper's cleaner is built only
with its protected resources, network and state (`hooks`), and names no identity without them.
Its `disarm` sends the `cancel` only before the authorization's deadline:
after it the cleanup path is due anyway, and a `cancel` would hide what a rehearsal proves.

Every call goes through `Transport` (`connect`, which a test replaces). Its adapter, `SdkTransport`,
is the pinned SDK with retries off: the token exchange, then only the calls in `CALLS`, the writes
among them only those in `WRITE_CALLS`. Nothing the provider says, no token and no credential is
printed or kept: the terminal gets the controller's fixed vocabulary, and the private record keeps
identifiers, digests and fixed words.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import importlib
import ipaddress
import json
import os
import pwd
import threading
import time
import tomllib
import urllib.parse
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from . import channel as channels
from . import expiry, nebius
from . import plan as plans
from .controller import (
    GENERATION,
    INSTANCE_CHARGE,
    AccessExpired,
    CheckResult,
    CreateRecord,
    CreateRequest,
    ExpiryProof,
    Hooks,
    NotOwned,
    Refused,
    Rejected,
    Resource,
    ScopeChanged,
    SiteReport,
    SystemClock,
)
from .journal import OperationStatus, _write_whole
from .nebius import _cidrs, _count, _get, _items, _usd
from .results import Code, Field, Provider

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .channel import Channel
    from .controller import Clock

LABEL = "rhi-attempt"
GENERATION_LABEL = "rhi-generation"
SITE_FILE = Path(".config") / "rhi-provider-trials" / "nebius-trial.toml"
WRITES = frozenset(
    {
        "arm-expiry",
        "create-server",
        "delete-server",
        "delete-disk",
        "delete-snapshot",
        "delete-image",
        "delete-allocation",
    }
)
WORKER_PORT = 8080
BUNDLE_ROOT = "/opt/rhi-trial/bundle"  # worker.BUNDLE_ROOT, the same on both hosts
REQUEST_TIMEOUT_S = 10.0
PAGE = nebius.SMALL_PAGE  # Compute refuses a larger page of VMs (INVALID_ARGUMENT): every list is read this way
MAX_PAGES = 20
DELETE_POLLS = 20
POLL_S = 2.0
PREFLIGHT_MAX_AGE = timedelta(minutes=5)
REHEARSAL_MAX_AGE = timedelta(days=7)
BROAD_ROLES = frozenset({"editor", "admin"})
CREATING = frozenset({"CREATING", "STARTING", "UPDATING"})
# Statuses that refuse a create conclusively, before anything is allocated: what the private record says.
REFUSALS = {
    "RESOURCE_EXHAUSTED": "quota-or-stock",
    "PERMISSION_DENIED": "denied",
    "UNAUTHENTICATED": "denied",
    "INVALID_ARGUMENT": "invalid",
    "FAILED_PRECONDITION": "invalid",
    "OUT_OF_RANGE": "invalid",
    "UNIMPLEMENTED": "invalid",
}
KINDS = {
    "instance": "compute.v1.InstanceService",
    "disk": "compute.v1.DiskService",
    "snapshot": "compute.v1.DiskSnapshotService",
    "image": "compute.v1.ImageService",
    "allocation": "vpc.v1.AllocationService",
}
CHARGES = frozenset({INSTANCE_CHARGE, "storage", "network", "helper"})

clock: Clock = SystemClock()  # the controller's clock: a test or a rehearsal sets its own


def pause(seconds: float) -> None:
    time.sleep(seconds)


def site_path() -> Path:
    """The operator's site file, from the account database: no variable of the environment moves it."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / SITE_FILE


def vm_name(attempt: str) -> str:
    return f"rhi-trial-{attempt}"


# The seam.

_C, _V, _I, _CM = (f"nebius.api.nebius.{name}" for name in ("compute.v1", "vpc.v1", "iam.v1", "common.v1"))
# operation: (module, client, method, request's module, request)
CALLS: dict[str, tuple[str, str, str, str, str]] = {
    "iam.v1.ProfileService.Get": (_I, "ProfileServiceClient", "get", _I, "GetProfileRequest"),
    "iam.v2.ProjectService.Get": (
        "nebius.api.nebius.iam.v2",
        "ProjectServiceClient",
        "get",
        "nebius.api.nebius.iam.v2",
        "GetProjectRequest",
    ),
    "iam.v1.GroupMembershipService.ListMemberOf": (
        _I,
        "GroupMembershipServiceClient",
        "list_member_of",
        _I,
        "ListMemberOfRequest",
    ),
    "iam.v1.AccessPermitService.List": (_I, "AccessPermitServiceClient", "list", _I, "ListAccessPermitRequest"),
    "compute.v1.PlatformService.List": (_C, "PlatformServiceClient", "list", _C, "ListPlatformsRequest"),
    "compute.v1.InstanceService.GetByName": (_C, "InstanceServiceClient", "get_by_name", _CM, "GetByNameRequest"),
    "compute.v1.InstanceService.Create": (_C, "InstanceServiceClient", "create", _C, "CreateInstanceRequest"),
    "compute.v1.OperationService.Get": (_C, "InstanceServiceClient", "operation_service", _CM, "GetOperationRequest"),
    "vpc.v1.OperationService.Get": (_V, "AllocationServiceClient", "operation_service", _CM, "GetOperationRequest"),
    "vpc.v1.SubnetService.Get": (_V, "SubnetServiceClient", "get", _V, "GetSubnetRequest"),
    "vpc.v1.SecurityGroupService.List": (_V, "SecurityGroupServiceClient", "list", _V, "ListSecurityGroupsRequest"),
    "vpc.v1.SecurityRuleService.List": (_V, "SecurityRuleServiceClient", "list", _V, "ListSecurityRulesRequest"),
    "quotas.v1.QuotaAllowanceService.List": (
        "nebius.api.nebius.quotas.v1",
        "QuotaAllowanceServiceClient",
        "list",
        "nebius.api.nebius.quotas.v1",
        "ListQuotaAllowancesRequest",
    ),
    "billing.v1alpha1.CalculatorService.Estimate": (
        "nebius.api.nebius.billing.v1alpha1",
        "CalculatorServiceClient",
        "estimate",
        "nebius.api.nebius.billing.v1alpha1",
        "EstimateRequest",
    ),
}
_RESOURCES = {
    "compute.v1.InstanceService": ("InstanceServiceClient", "Instance", "Instances"),
    "compute.v1.DiskService": ("DiskServiceClient", "Disk", "Disks"),
    "compute.v1.DiskSnapshotService": ("DiskSnapshotServiceClient", "DiskSnapshot", "DiskSnapshots"),
    "compute.v1.ImageService": ("ImageServiceClient", "Image", "Images"),
    "vpc.v1.AllocationService": ("AllocationServiceClient", "Allocation", "Allocations"),
}
for _service, (_client, _one, _many) in _RESOURCES.items():
    _module = _C if _service.startswith("compute") else _V
    CALLS[f"{_service}.List"] = (_module, _client, "list", _module, f"List{_many}Request")
    CALLS[f"{_service}.Get"] = (_module, _client, "get", _module, f"Get{_one}Request")
    CALLS[f"{_service}.Delete"] = (_module, _client, "delete", _module, f"Delete{_one}Request")
# The kinds whose service lists a project's operations: snapshots and allocations have no such list.
OPERATION_LISTS = {kind: f"{KINDS[kind]}.ListOperationsByParent" for kind in ("instance", "disk", "image")}
for _kind, _listing in OPERATION_LISTS.items():
    _client = _RESOURCES[KINDS[_kind]][0]
    CALLS[_listing] = (_C, _client, "list_operations_by_parent", _C, "ListOperationsByParentRequest")
WRITE_CALLS = frozenset({"compute.v1.InstanceService.Create", *(f"{service}.Delete" for service in KINDS.values())})


class CallFailed(Exception):
    """A call Nebius answered with an error, or that did not finish: its gRPC status's name, and
    what was said (private: never printed, never kept)."""

    def __init__(self, status: str, message: str = "") -> None:
        super().__init__(status)
        self.status, self.message = status, message


class NotAllowed(Exception):
    """A call that is not one of the module's: never sent."""


class Transport(Protocol):
    def exchange(self, credential: Path, timeout: float) -> int | None: ...
    def call(self, operation: str, request: Mapping[str, Any], timeout: float) -> dict[str, Any]: ...
    def close(self) -> None: ...


class SdkTransport(nebius.SdkTransport):
    """The real adapter: the probe's token exchange, then only the calls of `CALLS`. A create or a
    delete answers the operation Nebius started, as submitted."""

    @staticmethod
    def _step(step: Callable[[], Any]) -> Any:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return step()
        except Exception as error:  # noqa: BLE001 - sorted by its status, its text never shown
            raise CallFailed(nebius._status(error) or "UNAVAILABLE", f"{type(error).__name__}: {error}") from None

    def build(self, operation: str, request: Mapping[str, Any]) -> Any:
        """The SDK's message for `operation`: a request it cannot build is never sent."""
        entry = CALLS.get(operation)
        if entry is None:
            raise NotAllowed(operation)
        protojson = self._import("nebius.base.protos.json_format")
        return protojson.parse_dict(dict(request), getattr(self._import(entry[3]), entry[4])())

    def call(self, operation: str, request: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        entry = CALLS.get(operation)
        if entry is None or self._sdk is None:
            raise NotAllowed(operation)
        module_name, client_name, method, _, _ = entry
        write = method in ("create", "delete")
        if write != (operation in WRITE_CALLS) or not (
            write or method == "operation_service" or nebius.READ_METHOD.fullmatch(method)
        ):
            raise NotAllowed(operation)
        try:
            message = self.build(operation, request)
        except Exception:  # noqa: BLE001 - a request the SDK cannot build is never sent
            raise CallFailed("INVALID_ARGUMENT") from None
        client = getattr(self._import(module_name), client_name)(self._sdk)
        send = client.operation_service().get if method == "operation_service" else getattr(client, method)
        answer = self._step(lambda: send(message, **self._bounds(timeout)).wait())
        raw = getattr(answer, "raw", None)
        answer = raw() if callable(raw) else answer  # an operation wrapper: its message as submitted
        protojson = self._import("nebius.base.protos.json_format")
        return self._step(
            lambda: protojson.message_to_dict(
                answer, preserving_proto_field_name=True, always_print_fields_with_no_presence=True
            )
        )


def connect() -> Transport:
    """The module's one way out. A test replaces this function; nothing else opens a connection."""
    return SdkTransport()


_KIND_STATUS = {
    nebius.Kind.UNAUTHENTICATED: "UNAUTHENTICATED",
    nebius.Kind.DENIED: "PERMISSION_DENIED",
    nebius.Kind.NOT_FOUND: "NOT_FOUND",
    nebius.Kind.THROTTLED: "RESOURCE_EXHAUSTED",
    nebius.Kind.UNUSABLE: "INVALID_ARGUMENT",
}


class Session:
    """One credential's connection, opened at its first call. A refused token is dropped, so the
    next call exchanges again; a call is never repeated."""

    def __init__(self, credential: Path) -> None:
        self.credential = credential
        self.transport: Transport | None = None
        self.lock = threading.Lock()
        self.log: list[tuple[str, str]] = []  # (operation, status): private

    def _open(self, timeout: float) -> Transport:
        with self.lock:
            if self.transport is None:
                transport = connect()
                try:
                    transport.exchange(self.credential, timeout)
                except nebius.Unreadable:
                    transport.close()
                    raise CallFailed("UNREADABLE") from None
                except nebius.Failure as failure:
                    transport.close()
                    raise CallFailed(_KIND_STATUS.get(failure.kind, "UNAVAILABLE")) from None
                except Exception:  # noqa: BLE001 - no token, no call
                    transport.close()
                    raise CallFailed("UNAVAILABLE") from None
                self.transport = transport
            return self.transport

    def call(self, operation: str, request: Mapping[str, Any], timeout: float = REQUEST_TIMEOUT_S) -> dict[str, Any]:
        transport = self._open(timeout)
        try:
            answer = transport.call(operation, request, timeout)
        except NotAllowed:
            raise
        except CallFailed as failure:
            self.log.append((operation, failure.status))
            if failure.status == "UNAUTHENTICATED":
                with self.lock:
                    self.transport = None
                transport.close()
            raise CallFailed(failure.status) from None  # what Nebius said stays here
        except Exception:  # noqa: BLE001 - a call that broke off answered nothing
            self.log.append((operation, "UNAVAILABLE"))
            raise CallFailed("UNAVAILABLE") from None
        self.log.append((operation, "OK"))
        if not isinstance(answer, dict):
            raise CallFailed("INVALID_ARGUMENT")
        return answer

    def pages(self, operation: str, request: Mapping[str, Any], field: str = "items") -> list[dict[str, Any]]:
        """Every item of a list, page by page; an incomplete list is no answer."""
        items: list[dict[str, Any]] = []
        token = ""
        for _ in range(MAX_PAGES):
            page = self.call(operation, {**request, "page_size": PAGE, **({"page_token": token} if token else {})})
            items += _items({"items": page.get(field, [])})
            token = str(page.get("next_page_token") or "")
            if not token:
                return items
        raise CallFailed("OUT_OF_RANGE")

    def close(self) -> None:
        with self.lock:
            transport, self.transport = self.transport, None
        if transport is not None:
            transport.close()


def _done(operation: Mapping[str, Any]) -> bool:
    return isinstance(operation.get("status"), dict)


def _failed(operation: Mapping[str, Any]) -> bool:
    return _done(operation) and _get(operation, "status", "code") not in (None, 0, "0", "OK")


def _table(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _labels(item: object) -> dict[str, Any]:
    labels = _get(item, "metadata", "labels")
    return labels if isinstance(labels, dict) else {}


# The site's settings.


@dataclasses.dataclass(frozen=True)
class Mode:
    platform: str
    image: str


@dataclasses.dataclass(frozen=True)
class Fixture(Mode):
    attempt: str
    channel: Path


@dataclasses.dataclass(frozen=True)
class Site:
    state: Path
    channel: Path
    launch_account: str
    cleanup_account: str
    subnet: str
    security_group: str
    relay_cidrs: tuple[ipaddress.IPv4Network, ...]
    egress_cidrs: tuple[ipaddress.IPv4Network, ...]
    protected: frozenset[str]
    deletion_roles: frozenset[str]
    mechanism: expiry.Mechanism
    bundle_sha256: str
    bundle_url: str
    bundle_region: str
    bundle_netrc: Path
    gpu: Mode
    fixture: Fixture
    approval: tuple[str, str, datetime]  # scope, plan digest, until


def _text(table: Mapping[str, Any], key: str) -> str:
    value = table[key]
    if not isinstance(value, str) or not value or value.startswith("<"):
        raise ValueError(key)
    return value


def _networks(values: object) -> tuple[ipaddress.IPv4Network, ...]:
    if not isinstance(values, list) or not values:
        raise ValueError("cidrs")
    found = tuple(ipaddress.IPv4Network(v) for v in values if isinstance(v, str))
    if len(found) != len(values) or not all(n.is_private for n in found):
        raise ValueError("cidrs")
    return found


def load_site(path: Path) -> Site:
    """The operator's site file; `Refused` unless it is the operator's alone and complete."""
    try:
        table = tomllib.loads(channels._private_file(path).decode())["nebius"]
        gpu, fixture, approval = table["gpu"], table["fixture"], table["approval"]
        roles = table["deletion_roles"]
        until = approval["expires_at"]
        if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles) or BROAD_ROLES & set(roles):
            raise ValueError("deletion_roles")
        if not isinstance(until, datetime) or until.tzinfo is None:
            raise ValueError("types")
        protected = table["protected"]  # required: a missing list is no protection, never an empty one
        if not isinstance(protected, list) or not all(
            isinstance(p, str) and p.partition(":")[0] in KINDS for p in protected
        ):
            raise ValueError("protected")
        sha = _text(table, "bundle_sha256")
        url = _text(table, "bundle_url")
        if len(sha) != 64 or set(sha) - set("0123456789abcdef") or urllib.parse.urlsplit(url).scheme != "https":
            raise ValueError("bundle")
        site = Site(
            state=Path(_text(table, "state")),
            channel=Path(_text(table, "channel")),
            launch_account=_text(table, "launch_account"),
            cleanup_account=_text(table, "cleanup_account"),
            subnet=_text(table, "subnet"),
            security_group=_text(table, "security_group"),
            relay_cidrs=_networks(table["relay_cidrs"]),
            egress_cidrs=_networks(table["egress_cidrs"]),
            protected=frozenset(protected),
            deletion_roles=frozenset(roles),
            mechanism=expiry.Mechanism(_text(table, "mechanism")),
            bundle_sha256=sha,
            bundle_url=url.rstrip("/"),
            bundle_region=_text(table, "bundle_region"),
            bundle_netrc=Path(_text(table, "bundle_netrc")),
            gpu=Mode(_text(gpu, "platform"), _text(gpu, "image")),
            fixture=Fixture(
                _text(fixture, "platform"),
                _text(fixture, "image"),
                _text(fixture, "attempt"),
                Path(_text(fixture, "channel")),
            ),
            approval=(_text(approval, "scope"), _text(approval, "plan_digest"), until),
        )
    except (OSError, KeyError, ValueError, TypeError, tomllib.TOMLDecodeError):
        raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE) from None
    if site.launch_account == site.cleanup_account or site.gpu.platform not in nebius.PLATFORMS:
        raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE)
    if site.fixture.platform in nebius.PLATFORMS or site.fixture.platform.startswith("gpu"):
        raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE)  # the fixture is never a GPU
    return site


class Records:
    """The private record of each attempt's create and deletes: identifiers, digests, times and
    fixed words, in the site's state folder, or the helper's (0700, files 0600, written whole)."""

    def __init__(self, folder: Path | None) -> None:
        self.folder = folder
        self.lock = threading.Lock()
        self.memory: dict[str, dict[str, Any]] = {}  # without a folder: for as long as it runs

    def _path(self, attempt: str) -> Path | None:
        return None if self.folder is None else channels.ensure_private(self.folder) / f"{attempt}.json"

    def load(self, attempt: str) -> dict[str, Any]:
        path = self._path(attempt)
        if path is None:
            return dict(self.memory.get(attempt, {}))
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def _save(self, attempt: str, record: dict[str, Any]) -> None:
        path = self._path(attempt)
        if path is None:
            self.memory[attempt] = json.loads(json.dumps(record, default=str))
        else:
            _write_whole(path, json.dumps(record, sort_keys=True, default=str))

    def update(self, attempt: str, **fields: object) -> None:
        with self.lock:
            self._save(attempt, {**self.load(attempt), **fields})

    def append(self, attempt: str, key: str, entry: dict[str, object]) -> None:
        with self.lock:
            record = self.load(attempt)
            self._save(attempt, {**record, key: [*record.get(key, []), entry]})

    def remember(self, attempt: str, key: str, name: str, value: str) -> None:
        with self.lock:
            record = self.load(attempt)
            self._save(attempt, {**record, key: {**record.get(key, {}), name: value}})

    def forget(self, attempt: str, key: str, name: str) -> None:
        with self.lock:
            record = self.load(attempt)
            self._save(attempt, {**record, key: {k: v for k, v in record.get(key, {}).items() if k != name}})


# One process's view of the trial: what the hooks share.


class Trial:
    def __init__(self, plan: plans.Plan, role: str, site: Mapping[str, Any] | None) -> None:
        self.plan, self.role, self.helper_site = plan, role, site
        self.launch = Session(Path(plan.launch_credential_file))
        self.cleanup = Session(Path(plan.cleanup_credential_file))
        self.lock = threading.RLock()
        self._site: Site | None = None
        self._channel: Channel | None = None
        self._records: Records | None = None
        self.path: expiry.CleanupPath | None = None  # the cleanup path the preflight demonstrated
        self.passed: datetime | None = None  # when the gate last passed, for this plan

    def site(self) -> Site:
        if self.role != channels.CONTROLLER:
            raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE)  # a helper never launches
        if self._site is None:
            self._site = load_site(site_path())
        return self._site

    def records(self) -> Records:
        """The operator's state folder; on a helper, a folder in its own channel state, so that a
        restarted reconciler still follows the deletes it sent."""
        if self._records is None:
            folder = None
            if self.role == channels.CONTROLLER:
                with contextlib.suppress(Refused):
                    folder = self.site().state
            else:
                state = _table((self.helper_site or {}).get("channel")).get("state")
                folder = Path(state) / "nebius-cleaner" if isinstance(state, str) and state else None
            self._records = Records(folder)
        return self._records

    def _helper_table(self) -> dict[str, Any]:
        table = (self.helper_site or {}).get("nebius")
        return table if isinstance(table, dict) else {}

    def protected(self) -> frozenset[str] | None:
        """The helper's own resources, never deleted; None when they cannot be established (no
        readable site file, no list in a helper's configuration): then nothing is deleted at all."""
        if self.role != channels.CONTROLLER:
            listed = self._helper_table().get("protected")
            if not isinstance(listed, list) or not all(isinstance(p, str) for p in listed):
                return None
            return frozenset(listed)
        try:
            return self.site().protected
        except Refused:
            return None

    def network(self) -> tuple[str, str] | None:
        """The dedicated subnet and security group, from the site file or a helper's `[nebius]`."""
        if self.role == channels.CONTROLLER:
            try:
                return self.site().subnet, self.site().security_group
            except Refused:
                return None
        table = self._helper_table()
        subnet, group = table.get("subnet"), table.get("security_group")
        return (subnet, group) if isinstance(subnet, str) and subnet and isinstance(group, str) and group else None

    def channel(self) -> Channel:
        """The attempt's controller end, opened once: the site file's `channel`, or, for the
        fixture's attempt once that names a later attempt's, the fixture's own."""
        with self.lock:
            if self._channel is None:
                site = self.site()
                config = channels.load_config(site.channel)
                if config.attempt != self.plan.attempt and self.plan.attempt == site.fixture.attempt:
                    config = channels.load_config(site.fixture.channel)
                if (
                    config.role != channels.CONTROLLER
                    or config.attempt != self.plan.attempt
                    or config.generation != GENERATION
                ):
                    raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE)
                self._channel = config.open()
            return self._channel

    def fixture(self) -> bool:
        return self.plan.attempt == self.site().fixture.attempt

    def mode(self) -> Mode:
        site = self.site()
        return site.fixture if self.fixture() else site.gpu


def _refusal(failure: CallFailed, field: Field) -> Refused:
    """A preflight read that failed, as the probe's fixed words."""
    codes = {
        "UNAUTHENTICATED": (Code.CREDENTIAL_REFUSED, Field.CREDENTIAL_FILE),
        "UNREADABLE": (Code.CREDENTIAL_UNREADABLE, Field.CREDENTIAL_FILE),
        "PERMISSION_DENIED": (Code.ACCESS_DENIED, field),
        "NOT_FOUND": (Code.WRONG_SCOPE, field),
        "RESOURCE_EXHAUSTED": (Code.RATE_LIMITED, field),
        "INVALID_ARGUMENT": (Code.RESPONSE_UNUSABLE, field),
        "OUT_OF_RANGE": (Code.RESPONSE_UNUSABLE, field),
    }
    return Refused(*codes.get(failure.status, (Code.API_UNAVAILABLE, field)))


# The gate.


def rehearsal(site: Site, plan: plans.Plan, now: datetime) -> None:
    """`Refused` unless the fixture's mailbox proves the independent expiry removed it (module docstring)."""
    unproven = Refused(Code.REHEARSAL_UNPROVEN, Field.GUARD)
    try:
        config, current = channels.load_config(site.fixture.channel), channels.load_config(site.channel)
        if (
            config.role != channels.CONTROLLER
            or config.attempt != site.fixture.attempt
            or config.attempt == plan.attempt
        ):
            raise unproven
        key = current.peers.get(channels.CLEANUP)
        if key is None or config.peers.get(channels.CLEANUP) != key:
            raise unproven  # another cleanup path than the one this attempt arms
        wsl = config.open()
        arms, cancels = wsl.sent("arm"), wsl.sent("cancel")
        cleanup = wsl.receive(channels.CLEANUP)
        # Every message counts only under the cleanup key configured now, the cached ones too: a
        # rehearsal signed by a key since replaced proves nothing of the path this attempt arms.
        current_key = channels.load_public(key)
        if not all(e.sender == channels.CLEANUP and channels.authentic(e, current_key) for e in cleanup):
            raise unproven
        deadline = datetime.fromisoformat(str(arms[0].body.get("deadline"))) if len(arms) == 1 else None
    except (OSError, KeyError, ValueError, TypeError, channels.MailboxError):
        raise unproven from None
    if deadline is None or cancels or wsl.gap(channels.CLEANUP) or deadline.tzinfo is None:
        raise unproven
    body = arms[0].body
    if body.get("scope") != plan.scope or not deadline <= now <= deadline + REHEARSAL_MAX_AGE:
        raise unproven
    mine = [e for e in cleanup if e.body.get("nonce") == body.get("nonce")]
    vms = {e.body.get("vm") for e in mine if e.kind == "bind-vm"}
    operations = [e.body.get("status") for e in mine if e.kind == "bind-operation"]
    results = [(e.body.get("result"), e.body.get("flags")) for e in mine if e.kind == "reconciled"]
    retired = {
        r for e in mine if e.kind == "reconciled" and isinstance(e.body.get("retired"), list) for r in e.body["retired"]
    }
    armed = [e for e in mine if e.kind == "armed"]
    if any(e.body.get("account") != site.cleanup_account for e in armed):
        raise unproven  # acknowledged under another identity than the verified cleanup account
    if not armed or len(vms) != 1 or operations[-1:] != [OperationStatus.SUCCEEDED.value]:
        raise unproven
    if not results or results[0][0] != "pending" or results[-1] != ("clean", []):
        raise unproven
    if not vms <= retired:
        raise unproven  # the helper itself deleted the VM it bound, and saw it gone: nothing else counts
    # Each delete the helper sent names the account Nebius authenticated its credential as when it
    # was sent: a helper restarted with another credential (the launch editor) after it armed
    # removes the fixture just as well, and proves nothing of the verified cleanup identity.
    deletes = [e.body for e in mine if e.kind == "deleting"]
    if any(d.get("account") != site.cleanup_account for d in deletes) or not vms <= {d.get("resource") for d in deletes}:
        raise unproven


def restrictive(
    rules: list[dict[str, Any]], relay: tuple[ipaddress.IPv4Network, ...], egress: tuple[ipaddress.IPv4Network, ...]
) -> bool:
    """Whether the combined rules, by effective priority, admit only ingress from the relay to the
    worker's port and egress to the relay and the site's addresses: the first rule that matches a
    packet decides it, and a packet no rule matches is denied."""
    ordered: list[tuple[int, dict[str, Any]]] = []
    for rule in rules:
        priority = _count(_get(rule, "status", "effective_priority"))
        if priority is None or _get(rule, "status", "state") != "READY":
            return False  # an order Nebius did not state is no order, and a rule coming or going no protection
        ordered.append((priority, rule))
    closed: set[str] = set()
    for _, rule in sorted(ordered, key=lambda pair: pair[0]):
        spec = _table(rule.get("spec"))
        direction = (
            "INGRESS"
            if spec.get("ingress")
            else "EGRESS"
            if spec.get("egress")
            else str(_get(rule, "status", "direction"))
        )
        if direction not in ("INGRESS", "EGRESS"):
            return False
        if direction in closed:
            continue
        match = spec.get("ingress" if direction == "INGRESS" else "egress") or {}
        side = "source" if direction == "INGRESS" else "destination"
        cidrs = match.get(f"{side}_cidrs") or []
        group = match.get(f"{side}_security_group_id") or ""
        ports = [_count(p) for p in match.get("destination_ports") or []]
        if spec.get("access") == "DENY":
            if (not cidrs or "0.0.0.0/0" in cidrs) and not group and not ports and spec.get("protocol") == "ANY":
                closed.add(direction)  # everything else of this direction is denied here
            continue
        if spec.get("access") != "ALLOW" or group or not cidrs:
            return False  # an allow of any source, or of a group's members, admits what this cannot check
        try:
            remote = [ipaddress.IPv4Network(c) for c in cidrs]
        except ValueError:
            return False
        allowed = relay if direction == "INGRESS" else (*relay, *egress)
        if not all(any(n.subnet_of(a) for a in allowed) for n in remote):
            return False
        if direction == "INGRESS" and (spec.get("protocol") != "TCP" or not ports or set(ports) - {WORKER_PORT}):
            return False
    return True


class Probe:
    """The gate and the fresh read-only preflight (module docstring)."""

    def __init__(self, trial: Trial) -> None:
        self.trial = trial

    def probe(self) -> SiteReport:
        t, plan = self.trial, self.trial.plan
        t.passed, t.path = None, None
        site = t.site()
        now = clock.now()
        scope, digest, until = site.approval
        if (scope, digest) != (plan.scope, plan.digest) or not now < until:
            raise Refused(Code.SCOPE_UNAPPROVED, Field.SCOPE)
        try:
            t.channel()
        except (OSError, KeyError, ValueError, TypeError, channels.MailboxError):
            raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE) from None
        if not t.fixture():
            rehearsal(site, plan, now)
        try:
            user_data(plan, site)  # the bundle's read key is there and the operator's alone
        except (OSError, ValueError):
            raise Refused(Code.SITE_CONFIG_INVALID, Field.SITE) from None
        report = self._preflight(site)
        t.passed = clock.now()
        return report

    def _read(self, session: Session, operation: str, request: Mapping[str, Any], field: Field) -> dict[str, Any]:
        try:
            return session.call(operation, request)
        except CallFailed as failure:
            raise _refusal(failure, field) from None

    def _pages(
        self, session: Session, operation: str, request: Mapping[str, Any], field: Field
    ) -> list[dict[str, Any]]:
        try:
            return session.pages(operation, request)
        except CallFailed as failure:
            raise _refusal(failure, field) from None

    def _preflight(self, site: Site) -> SiteReport:
        t, plan = self.trial, self.trial.plan
        mode, launch = t.mode(), t.launch
        for session, account in ((launch, site.launch_account), (t.cleanup, site.cleanup_account)):
            caller = _get(
                self._read(session, "iam.v1.ProfileService.Get", {}, Field.ACCOUNT), "service_account_profile", "info"
            )
            if (_get(caller, "metadata", "id"), _get(caller, "metadata", "parent_id")) != (account, plan.scope):
                raise Refused(Code.WRONG_SCOPE, Field.ACCOUNT)  # not the configured account of the project
        project = self._read(launch, "iam.v2.ProjectService.Get", {"id": plan.scope}, Field.SCOPE)
        if _get(project, "metadata", "id") != plan.scope or _get(project, "status", "project_state") != "ACTIVE":
            raise Refused(Code.WRONG_SCOPE, Field.SCOPE)
        if _get(project, "spec", "region") != plan.site:
            raise Refused(Code.WRONG_SCOPE, Field.SITE)
        self._shape(mode)
        self._image(mode)
        self._network(site)
        if not t.fixture():
            self._quota()
        self._authority(site)
        foreign = self._inventory(site)
        price = self._price(mode)
        return SiteReport(
            plan.scope, plan.site, plan.shape, price, plan.billing_increment_seconds, True, foreign, CHARGES
        )

    def _shape(self, mode: Mode) -> None:
        plan = self.trial.plan
        platforms = self._pages(
            self.trial.launch, "compute.v1.PlatformService.List", {"parent_id": plan.scope}, Field.PLATFORM
        )
        found = [
            (p, preset)
            for p in platforms
            if _get(p, "metadata", "name") == mode.platform
            for preset in _get(p, "spec", "presets") or []
            if isinstance(preset, dict) and preset.get("name") == plan.shape
        ]
        if not found:
            raise Refused(Code.SHAPE_UNSUPPORTED, Field.SHAPE)
        platform, preset = found[0]
        gpus = _count(_get(preset, "resources", "gpu_count")) or 0
        if self.trial.fixture():
            if gpus:
                raise Refused(Code.SHAPE_UNSUPPORTED, Field.SHAPE)  # the fixture holds no GPU
        elif gpus != 1 or _count(_get(platform, "spec", "gpu_memory_gigabytes")) != nebius.GPU_MEMORY_GB:
            raise Refused(Code.SHAPE_UNSUPPORTED, Field.SHAPE)

    def _image(self, mode: Mode) -> None:
        """The image as Nebius describes it now: ready, not refused for the platform or the preset,
        recommending this platform if it recommends any, and a stated minimum that fits the boot disk."""
        image = self._read(self.trial.launch, "compute.v1.ImageService.Get", {"id": mode.image}, Field.IMAGE)
        spec = _table(image.get("spec"))
        unsupported = spec.get("unsupported_platforms") or {}
        presets = spec.get("unsupported_presets") or []
        recommended = spec.get("recommended_platforms") or []
        refused = any(
            isinstance(p, dict) and p.get("platform") == mode.platform and p.get("preset") == self.trial.plan.shape
            for p in presets
        )
        if _get(image, "status", "state") != "READY" or refused or (recommended and mode.platform not in recommended):
            raise Refused(Code.OPTION_UNSUPPORTED, Field.IMAGE)
        if isinstance(unsupported, dict | list) and mode.platform in unsupported:
            raise Refused(Code.OPTION_UNSUPPORTED, Field.IMAGE)
        minimum = _count(_get(image, "status", "min_disk_size_bytes")) or None
        if minimum is None:
            raise Refused(Code.RESPONSE_UNUSABLE, Field.IMAGE)
        if minimum > nebius.BOOT_DISK_GIB * nebius.GIB:
            raise Refused(Code.OPTION_UNSUPPORTED, Field.STORAGE)

    def _network(self, site: Site) -> None:
        plan, launch = self.trial.plan, self.trial.launch
        unsafe = Refused(Code.NETWORK_UNSAFE, Field.NETWORK)
        subnet = self._read(launch, "vpc.v1.SubnetService.Get", {"id": site.subnet}, Field.NETWORK)
        network = _get(subnet, "spec", "network_id")
        if _get(subnet, "metadata", "parent_id") != plan.scope or _get(subnet, "status", "state") != "READY":
            raise unsafe
        if not _cidrs(subnet, "private") or _cidrs(subnet, "public"):
            raise unsafe  # a public pool could give the VM a public address
        groups = self._pages(launch, "vpc.v1.SecurityGroupService.List", {"parent_id": plan.scope}, Field.NETWORK)
        named = [g for g in groups if _get(g, "metadata", "id") == site.security_group]
        if (
            len(named) != 1
            or _get(named[0], "spec", "network_id") != network
            or _get(named[0], "status", "default") is True
        ):
            raise unsafe
        defaults = [
            g for g in groups if _get(g, "status", "default") is True and _get(g, "spec", "network_id") == network
        ]
        rules = []
        for group in named + defaults:  # the default group counts until an interface shows it does not apply
            rules += self._pages(
                launch, "vpc.v1.SecurityRuleService.List", {"parent_id": _get(group, "metadata", "id")}, Field.NETWORK
            )
        if not restrictive(rules, site.relay_cidrs, site.egress_cidrs):
            raise unsafe

    def _quota(self) -> None:
        plan = self.trial.plan
        allowances = self._pages(
            self.trial.launch, "quotas.v1.QuotaAllowanceService.List", {"parent_id": plan.scope}, Field.QUOTA
        )
        gpu = [
            a
            for a in allowances
            if _get(a, "metadata", "name") == nebius.GPU_QUOTA and _get(a, "spec", "region") == plan.site
        ]
        limit = _count(_get(gpu[0], "spec", "limit")) if gpu else None
        used = _count(_get(gpu[0], "status", "usage")) if gpu else None
        counted = bool(gpu) and _get(gpu[0], "status", "usage_state") not in nebius.UNCOUNTED_USAGE
        if limit is None or used is None or not counted or _get(gpu[0], "status", "state") != "STATE_ACTIVE":
            raise Refused(Code.QUOTA_UNREPORTED, Field.QUOTA)
        if limit - used < 1:
            raise Refused(Code.QUOTA_EXHAUSTED, Field.QUOTA)

    def _permits(self, account: str) -> list[tuple[object, object]]:
        launch = self.trial.launch
        groups = self._pages(
            launch, "iam.v1.GroupMembershipService.ListMemberOf", {"subject_id": account}, Field.ACCOUNT
        )
        permits = []
        for group in groups:
            ident = _get(group, "metadata", "id")
            for permit in self._pages(launch, "iam.v1.AccessPermitService.List", {"parent_id": ident}, Field.ACCOUNT):
                permits.append((_get(permit, "spec", "resource_id"), _get(permit, "spec", "role")))
        return permits

    def _authority(self, site: Site) -> None:
        """The effective permits of both accounts, read now: project-scoped, and the cleanup
        identity deletion-only, with at least one permit shown."""
        scope = self.trial.plan.scope
        if any(resource != scope for resource, _ in self._permits(site.launch_account)):
            raise Refused(Code.SCOPE_UNSAFE, Field.ACCOUNT)
        permits = self._permits(site.cleanup_account)
        if not permits or any(resource != scope for resource, _ in permits):
            raise Refused(Code.CLEANUP_BROAD, Field.ACCOUNT)  # no proven authority, or beyond the project
        # The cleaner calls Nebius itself with this credential: no constrained service stands in
        # front of it, so only roles the owner verified deletion-only count, and anything else is broad.
        if not all(role in site.deletion_roles and role not in BROAD_ROLES for _, role in permits):
            raise Refused(Code.CLEANUP_BROAD, Field.ACCOUNT)
        path = expiry.CleanupPath(site.mechanism, expiry.IdentityScope.OWNED_ONLY)
        if not path.supported:
            raise Refused(Code.CLEANUP_BROAD, Field.ACCOUNT)
        self.trial.path = path

    def _inventory(self, site: Site) -> int:
        """What the project holds besides the helper's own resources, which never carry a trial's label."""
        foreign = 0
        for kind, service in KINDS.items():
            for item in self._pages(
                self.trial.launch, f"{service}.List", {"parent_id": self.trial.plan.scope}, Field.INVENTORY
            ):
                ident = f"{kind}:{_get(item, 'metadata', 'id')}"
                if ident not in site.protected or LABEL in _labels(item):
                    foreign += 1
        return foreign

    def _price(self, mode: Mode) -> float:
        plan, metadata = self.trial.plan, {"parent_id": self.trial.plan.scope}
        specs = (
            {
                "compute_instance_spec": {
                    "metadata": metadata,
                    "spec": {"resources": {"platform": mode.platform, "preset": plan.shape}},
                }
            },
            {
                "compute_disk_spec": {
                    "metadata": metadata,
                    "spec": {"size_gibibytes": nebius.BOOT_DISK_GIB, "type": nebius.BOOT_DISK_TYPE},
                }
            },
        )
        total = 0.0
        for spec in specs:
            answer = self._read(
                self.trial.launch, "billing.v1alpha1.CalculatorService.Estimate", {"resource_spec": spec}, Field.PRICE
            )
            hourly = _usd(_get(answer, "hourly_cost", "general", "total", "cost"))
            if hourly is None:
                raise Refused(Code.RESPONSE_UNUSABLE, Field.PRICE)
            total += hourly
        # Billed per second: the plan's increment is never shorter. A price above the plan's is reported as it is.
        return max(plan.unit_price_usd_per_hour, total)


# The guard, through the attempt's channel.


class Guard:
    def __init__(self, trial: Trial) -> None:
        self.trial = trial

    def arm(self, attempt: str, generation: int, expires_at: datetime) -> ExpiryProof:
        t = self.trial
        if t.role != channels.CONTROLLER or t.path is None or t.passed is None:
            raise expiry.Refusal(expiry.Code.UNSUPPORTED)  # no demonstrated cleanup path in this process
        with t.lock:
            wsl = t.channel()
            guard = expiry.RemoteGuard(wsl, expiry.Binding.from_plan(t.plan, generation), t.path, clock)
            proof = guard.arm(attempt, generation, expires_at)
            # The helper's own credential, as Nebius authenticated it there, is the cleanup account
            # whose permits the preflight read: an acknowledgement under any other is no guard.
            nonce = wsl.sent("arm")[0].body.get("nonce")
            armed = [e for e in wsl.receive(channels.CLEANUP) if e.kind == "armed" and e.body.get("nonce") == nonce]
            if not armed or any(e.body.get("account") != t.site().cleanup_account for e in armed):
                raise expiry.Refusal(expiry.Code.UNSUPPORTED)  # disarmed by the controller: nothing is created
            return proof

    def disarm(self, attempt: str) -> None:
        """The signed `cancel` of the attempt's one authorization, so that the cleanup path
        reconciles at once; none once its deadline has passed, when it is due anyway. A rehearsal
        is proven by the absence of a cancellation (`rehearsal`): one sent after it proves nothing."""
        if attempt != self.trial.plan.attempt:
            return
        with self.trial.lock:
            wsl = self.trial.channel()
            arms = wsl.sent("arm")
            if arms and clock.now() >= datetime.fromisoformat(str(arms[0].body.get("deadline"))):
                return
            expiry.cancel(wsl)


# The one create.

BOOTSTRAP_LABEL = "rhi-bootstrap"
BOOTSTRAP_FILE = "/etc/rhi-trial/bootstrap.pem"


def bootstrap_label(key: Ed25519PublicKey) -> str:
    """A bootstrap key's public half as a label value: base32, lower case, no padding."""
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b32encode(raw).decode().rstrip("=").lower()


def bootstrap_public(label: object) -> Ed25519PublicKey | None:
    if not isinstance(label, str) or not label:
        return None
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b32decode(label.upper() + "=" * (-len(label) % 8)))
    except ValueError:
        return None


def worker_config(plan: plans.Plan, bundle_sha256: str, *, bootstrap: bool = False) -> str:
    """The worker's configuration (`worker.render_config` of `worker.config_from_plan`), written
    here so that this module needs none of the worker's imports on the operator's host."""
    values: dict[str, object] = {
        "attempt": plan.attempt,
        "generation": GENERATION,
        "image_digest": plan.image_digest,
        "model_revision": plan.model_revision,
        "bundle_sha256": bundle_sha256,
        "bundle": BUNDLE_ROOT,
        "port": WORKER_PORT,
    }
    if bootstrap:
        values["bootstrap"] = BOOTSTRAP_FILE
    lines = [f"{key} = {json.dumps(value)}" for key, value in values.items()]
    return "[worker]\n" + "\n".join(lines) + f"\nexpires_at = {plan.expires_at.isoformat()}\n"


FETCH = """#!/bin/sh
set -eu
umask 077
cd {root}
get() {{ curl --fail --silent --show-error --proto =https --netrc-file /etc/rhi-trial/bundle.netrc --aws-sigv4 "aws:amz:{region}:s3" --create-dirs --output "$2" "{url}/$1"; }}
get bundle.sha256 bundle.sha256
echo "{sha}  bundle.sha256" | sha256sum --check --strict
cut -c67- bundle.sha256 | while read -r name; do get "$name" "$name"; done
sha256sum --check --strict bundle.sha256
tar -xf runtime.tar
chmod -R a-w model
"""
SERVE = """#!/bin/sh
set -eu
address=$(ip -4 -o addr show scope global | awk '{{print $4}}' | cut -d/ -f1 | head -n 1)
cd {root}/repo
PYTHONPATH=src:services/common exec {root}/runtime/venv/bin/python -m tools.provider_trials.worker serve --config /etc/rhi-trial/worker.toml --listen "$address"
"""


def user_data(plan: plans.Plan, site: Site, bootstrap: str = "") -> str:
    """The VM's cloud-init: no SSH, no login, no management credential. The bundle's read key
    (good for the staged bundle alone), the attempt's one-time bootstrap key (`bootstrap`, PEM: it
    endorses the worker's own key, and nothing else), the worker's configuration, the fetch and
    the worker's units (docs/runbooks/provider-trials-worker.md, step 7). JSON is YAML too."""
    netrc = channels._private_file(site.bundle_netrc).decode()
    seconds = plan.max_duration_minutes * 60
    fetch = FETCH.format(root=BUNDLE_ROOT, region=site.bundle_region, url=site.bundle_url, sha=site.bundle_sha256)
    units = {
        "rhi-trial-fetch.service": "[Unit]\nAfter=network-online.target\nWants=network-online.target\n"
        "[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=/etc/rhi-trial/fetch.sh\n",
        "rhi-trial-worker.service": "[Unit]\nRequires=rhi-trial-fetch.service docker.service\n"
        "After=rhi-trial-fetch.service docker.service\n[Service]\nExecStart=/etc/rhi-trial/serve.sh\n"
        f"ExecStopPost=/usr/bin/docker rm --force rhi-trial-engine\nRuntimeMaxSec={seconds}\n"
        "KillMode=control-group\nStandardOutput=journal+console\n",
    }
    files = [
        ("/etc/rhi-trial/worker.toml", "0600", worker_config(plan, site.bundle_sha256, bootstrap=bool(bootstrap))),
        ("/etc/rhi-trial/bundle.netrc", "0600", netrc),
        *([(BOOTSTRAP_FILE, "0600", bootstrap)] if bootstrap else []),
        ("/etc/rhi-trial/fetch.sh", "0700", fetch),
        ("/etc/rhi-trial/serve.sh", "0700", SERVE.format(root=BUNDLE_ROOT)),
        ("/etc/docker/daemon.json", "0644", json.dumps({"features": {"containerd-snapshotter": False}}) + "\n"),
        *((f"/etc/systemd/system/{name}", "0644", text) for name, text in units.items()),
    ]
    document = {
        "ssh_pwauth": False,
        "disable_root": True,
        "users": [],
        "write_files": [
            {"path": path, "permissions": mode, "owner": "root:root", "content": text} for path, mode, text in files
        ],
        "runcmd": [
            ["systemctl", "mask", "--now", "ssh.service", "ssh.socket"],
            ["install", "-d", "-m", "0700", BUNDLE_ROOT],
            ["nvidia-ctk", "runtime", "configure", "--runtime=docker"],
            ["systemctl", "restart", "docker.service"],
            ["systemctl", "daemon-reload"],
            ["systemctl", "start", "--no-block", "rhi-trial-worker.service"],
        ],
    }
    return "#cloud-config\n" + json.dumps(document, indent=1) + "\n"


def create_request(plan: plans.Plan, site: Site, mode: Mode, data: str, bootstrap: str = "") -> dict[str, Any]:
    """The one create's request. `bootstrap` is the bootstrap key's label value: on the instance
    alone, where the cleanup path reads it back with the VM it binds."""
    labels = {LABEL: plan.attempt, GENERATION_LABEL: str(GENERATION)}
    name = vm_name(plan.attempt)
    disk = {"size_gibibytes": nebius.BOOT_DISK_GIB, "type": nebius.BOOT_DISK_TYPE, "source_image_id": mode.image}
    return {
        "metadata": {
            "parent_id": plan.scope,
            "name": name,
            "labels": {**labels, **({BOOTSTRAP_LABEL: bootstrap} if bootstrap else {})},
        },
        "spec": {
            "resources": {"platform": mode.platform, "preset": plan.shape},
            "boot_disk": {
                "attach_mode": "READ_WRITE",
                "managed_disk": {"name": f"{name}-boot", "labels": labels, "spec": disk},
            },
            "network_interfaces": [
                {
                    "name": "eth0",
                    "subnet_id": site.subnet,
                    "ip_address": {},
                    "security_groups": [{"id": site.security_group}],
                }
            ],
            "cloud_init_user_data": data,
            "on_demand": {},
            "reservation_policy": {"policy": "FORBID"},
            "recovery_policy": "FAIL",
        },
    }


def private_interface(instance: Mapping[str, Any], attempt: str, scope: str, subnet: str, group: str) -> bool:
    """The VM as Nebius describes it now is the attempt's, in the project, with no service account,
    not preemptible, and one interface on the dedicated subnet in the dedicated group alone, as
    requested and, where its status names them, as in effect (once it runs, the status must show
    that group, and it alone, in effect: no group shown is no protection), with no public address
    requested or assigned."""
    spec = _table(instance.get("spec"))
    nics = spec.get("network_interfaces") or []
    shown = _get(instance, "status", "network_interfaces") or []
    nic = nics[0] if len(nics) == 1 and isinstance(nics[0], dict) else {}
    groups = [_get(g, "id") for g in nic.get("security_groups") or []]
    return (
        _labels(instance).get(LABEL) == attempt
        and _get(instance, "metadata", "parent_id") == scope
        and not spec.get("service_account_id")
        and not spec.get("preemptible")
        and nic.get("subnet_id") == subnet
        and groups == [group]
        and not nic.get("public_ip_address")
        and isinstance(shown, list)
        and len(shown) <= 1
        and not any(not isinstance(s, dict) or s.get("public_ip_address") for s in shown)
        and all([_get(g, "id") for g in s.get("security_groups") or []] in ([], [group]) for s in shown)
        and (_get(instance, "status", "state") != "RUNNING" or _effective(shown) == [group])
    )


def _effective(shown: list[Any]) -> list[object]:
    """The security groups the running interface shows in effect: its one interface's."""
    if len(shown) != 1 or not isinstance(shown[0], dict):
        return []
    return [_get(g, "id") for g in shown[0].get("security_groups") or []]


def safe_readback(instance: Mapping[str, Any], plan: plans.Plan, site: Site, mode: Mode) -> bool:
    """`private_interface`, and the plan's shape on the mode's platform."""
    spec = _table(instance.get("spec"))
    shaped = _get(spec, "resources", "platform") == mode.platform and _get(spec, "resources", "preset") == plan.shape
    return shaped and private_interface(instance, plan.attempt, plan.scope, site.subnet, site.security_group)


class Launcher:
    def __init__(self, trial: Trial) -> None:
        self.trial = trial

    def _covered(self, request: CreateRequest) -> float:
        """The create's timeout, if this create may be sent now; `ValueError` otherwise: no gate
        passed for this plan in this process within `PREFLIGHT_MAX_AGE`, no time left before the
        create's deadline, or the owner's approval, as the file holds it now, expired, withdrawn
        or changed since the preflight."""
        t, plan = self.trial, self.trial.plan
        # The file is read first: a host suspended while it reads comes back to a clock read after
        # it, once, for the approval, the preflight's freshness and the create's deadline alike.
        try:
            current = load_site(site_path())
        except Refused:
            raise ValueError("the owner's scope approval cannot be read now") from None
        now = clock.now()
        fresh = t.passed is not None and now - t.passed <= PREFLIGHT_MAX_AGE and t.path is not None
        bound = (request.attempt, request.scope, request.site, request.shape) == (
            plan.attempt,
            plan.scope,
            plan.site,
            plan.shape,
        )
        timeout = min(REQUEST_TIMEOUT_S, (request.deadline - now).total_seconds())
        if t.role != channels.CONTROLLER or not fresh or not bound or t.records().folder is None or timeout <= 1:
            raise ValueError("no gate passed for this plan in this process, or no time to hear back")
        scope, digest, until = current.approval
        if current != t.site() or (scope, digest) != (plan.scope, plan.digest) or not now < until:
            raise ValueError("the owner's scope approval does not cover this create now")
        return timeout

    def create(self, request: CreateRequest) -> Resource:
        t, plan = self.trial, self.trial.plan
        now = clock.now()
        records = t.records()
        if records.load(plan.attempt):
            raise RuntimeError("this attempt's create was prepared before: never a second one")
        try:
            self._covered(request)
            site, mode = t.site(), t.mode()
            signer = Ed25519PrivateKey.generate()  # the attempt's one-time bootstrap key: in the user data alone
            pem = signer.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            label = bootstrap_label(signer.public_key())
            body = create_request(plan, site, mode, user_data(plan, site, pem.decode()), label)
        except (OSError, ValueError, Refused):
            records.update(plan.attempt, outcome="unsent", at=now)
            raise Rejected from None  # nothing was sent
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        # Kept before it is sent: the request, by its digest and name (never its user data).
        records.update(
            plan.attempt, name=vm_name(plan.attempt), request_sha256=digest, prepared_at=now, outcome="sending"
        )
        # Again once it is kept: preparing and writing it may have been suspended past the
        # approval, the preflight's freshness or the create's deadline. Nothing waits after this.
        try:
            timeout = self._covered(request)
        except (OSError, ValueError, Refused):
            records.update(plan.attempt, outcome="unsent", at=clock.now())
            raise Rejected from None  # nothing was sent
        try:
            operation = t.launch.call("compute.v1.InstanceService.Create", body, timeout)
        except CallFailed as failure:
            refusal = REFUSALS.get(failure.status)
            records.update(
                plan.attempt, outcome="rejected" if refusal else "lost", refusal=refusal or failure.status.lower()
            )
            if refusal:
                raise Rejected from None
            raise TimeoutError from None
        vm = operation.get("resource_id")
        records.update(plan.attempt, operation=operation.get("id"), vm=vm, outcome="replied", replied_at=clock.now())
        if not isinstance(vm, str) or not vm:
            raise TimeoutError  # no identity: reconciled by the attempt's name and label
        try:
            instance = t.launch.call("compute.v1.InstanceService.Get", {"id": vm})
        except CallFailed:
            instance = {}
        if not safe_readback(instance, plan, site, mode):
            records.update(plan.attempt, outcome="unsafe")
            raise RuntimeError("the VM is not as requested: the run stops and cleanup starts")
        return Resource(f"instance:{vm}", plan.scope, plan.attempt)


# The worker channel: the mailbox on the operator's host, the test network on the relay's.


class MailboxWorker:
    """The operator's end. Ready only when Nebius says the create's operation succeeded, the VM
    is running as requested (`safe_readback`, read again: a public address assigned once it runs
    stops the run), and the relay said the bound worker answered ready under its bootstrapped key."""

    def __init__(self, trial: Trial) -> None:
        self.trial = trial

    def ready(self, resource: Resource) -> bool:
        t, plan = self.trial, self.trial.plan
        record = t.records().load(plan.attempt)
        known = record.get("operation")
        if not isinstance(known, str) or not known or resource.ident != f"instance:{record.get('vm')}":
            return False
        created = t.launch.call("compute.v1.OperationService.Get", {"id": known})
        if not _done(created):
            return False
        if _failed(created):  # whatever it left is cleaned up; nothing on it is certified
            t.records().update(plan.attempt, outcome="failed")
            return False
        instance = t.launch.call("compute.v1.InstanceService.Get", {"id": str(record["vm"])})
        if _get(instance, "status", "state") != "RUNNING" or not safe_readback(instance, plan, t.site(), t.mode()):
            if _get(instance, "status", "state") == "RUNNING":
                t.records().update(plan.attempt, outcome="unsafe")
            return False
        with t.lock:
            wsl = t.channel()
            arms = wsl.sent("arm")
            nonce = arms[0].body.get("nonce") if len(arms) == 1 else None
            bound = [e for e in wsl.receive(channels.CLEANUP) if e.kind == "bind-vm" and e.body.get("nonce") == nonce]
            said = [e for e in wsl.receive(channels.RELAY) if e.kind == "ready" and e.body.get("nonce") == nonce]
        vms = {e.body.get("vm") for e in bound}
        return nonce is not None and vms == {resource.ident} and any(e.body.get("vm") == resource.ident for e in said)

    def check(self, resource: Resource, deadline: datetime) -> None:
        """Nothing to send: the controller writes only `arm` and `cancel`, and the relay starts the check."""
        del resource, deadline

    def result(self, resource: Resource) -> CheckResult | None:
        if self.trial.records().load(self.trial.plan.attempt).get("outcome") in ("failed", "unsafe"):
            return None
        with self.trial.lock:
            wsl = self.trial.channel()
            wsl.flush()
            certificate = channels.certify(wsl)
        if certificate is None or certificate.vm != resource.ident:
            return None
        verdict = "passed" if certificate.passed else "failed"
        step = f" step {certificate.step}" if certificate.step else ""
        return CheckResult(certificate.passed, f"certified check {verdict}{step} cleanup {certificate.reconciled}")


def worker_request(method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    """One request to the worker on the test network (`worker._request`). A test replaces it."""
    module = importlib.import_module(f"{__package__}.worker")
    return module._request(method, url, body, timeout)


class RelayWorker:
    """The relay's worker channel: `worker.RemoteWorker`, at the private address the cleanup path
    bound with the VM, under the worker's key, pinned in `state` only once the attempt's bootstrap
    key endorsed it. The cleanup path read that key's public half from the VM's label at Nebius
    with the VM it bound; its private half reached that VM alone, in its user data. A responder
    without that endorsement is never pinned, and nothing it says counts."""

    def __init__(self, state: Path) -> None:
        self.worker: Any = importlib.import_module(
            f"{__package__}.worker"
        )  # needs the worker's imports: the relay's host has them
        self.file = channels.ensure_private(state) / "worker-keys.json"
        self.bound: dict[str, tuple[str, str]] = {}  # vm -> (address, bootstrap label)
        self.remote = self.worker.RemoteWorker(
            self._locate, generation=GENERATION, state=state, request=lambda *call: worker_request(*call)
        )

    def bind(self, resource: Resource, body: Mapping[str, Any]) -> None:
        address, bootstrap = body.get("address"), body.get("bootstrap")
        if isinstance(address, str) and isinstance(bootstrap, str):
            self.bound[resource.ident] = (address, bootstrap)

    def _keys(self) -> dict[str, str]:
        return json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}

    def _locate(self, resource: Resource) -> Any:
        address, label = self.bound.get(resource.ident, (None, None))
        url = self.worker.worker_url(f"http://{address}:{WORKER_PORT}") if address else None
        public = bootstrap_public(label)
        if url is None or public is None:
            return None
        keys = self._keys()
        if resource.ident not in keys:
            status, data = worker_request("GET", f"{url}/ready", None, REQUEST_TIMEOUT_S)
            try:
                said = json.loads(data) if status == 200 and data else None
                text = str(said.get("key")) if isinstance(said, dict) else ""
                channels.load_public(text)
            except ValueError:
                return None
            if not isinstance(said, dict) or not self.worker.endorsed(
                public, resource.attempt, GENERATION, text, said.get("endorsement")
            ):
                return None  # not the key the attempt's bootstrap key endorsed: never pinned
            keys[resource.ident] = text
            _write_whole(self.file, json.dumps(keys))
        key: Ed25519PublicKey = channels.load_public(keys[resource.ident])
        return self.worker.Binding(url, key)

    def ready(self, resource: Resource) -> bool:
        return self.remote.ready(resource)

    def check(self, resource: Resource, deadline: datetime) -> None:
        self.remote.check(resource, deadline)

    def result(self, resource: Resource) -> CheckResult | None:
        return self.remote.result(resource)


# Cleanup.


class DeletionPending(Exception):
    """A delete Nebius has not finished: the resource is neither there nor gone yet."""


class Cleaner:
    """The attempt's resources, with the cleanup credential alone, in the plan's project."""

    def __init__(self, trial: Trial) -> None:
        self.trial, self.scope = trial, trial.plan.scope
        self.session = trial.cleanup

    def _call(self, operation: str, request: Mapping[str, Any]) -> dict[str, Any] | None:
        """The answer; None for NOT_FOUND. A refused credential is `AccessExpired`."""
        try:
            return self.session.call(operation, request)
        except CallFailed as failure:
            if failure.status == "NOT_FOUND":
                return None
            if failure.status in ("UNAUTHENTICATED", "PERMISSION_DENIED", "UNREADABLE"):
                raise AccessExpired from None
            raise

    @staticmethod
    def _split(ident: str) -> tuple[str, str]:
        kind, _, rid = ident.partition(":")
        if kind not in KINDS or not rid:
            raise ScopeChanged  # not an identity of this module's: never the attempt's
        return kind, rid

    def _resource(self, kind: str, item: Mapping[str, Any]) -> Resource:
        return Resource(
            f"{kind}:{_get(item, 'metadata', 'id')}",
            str(_get(item, "metadata", "parent_id")),
            str(_labels(item).get(LABEL, "")),
        )

    def _operation(self, service: str, ident: str) -> dict[str, Any] | None:
        prefix = "compute" if service.startswith("compute") else "vpc"
        return self._call(f"{prefix}.v1.OperationService.Get", {"id": ident})

    def operation(self, attempt: str) -> CreateRecord:
        """The create's record. Its operation decides once it is done (a failed one is a rejected
        create, whatever it left, which is still listed and deleted); without it, a running
        instance under the attempt's name shows a create that ended, and an instance only ever
        seen creating shows a create still pending, whether or not it can be found now."""
        records = self.trial.records()
        record = records.load(attempt)
        instance = self._call(
            "compute.v1.InstanceService.GetByName", {"parent_id": self.scope, "name": vm_name(attempt)}
        )
        known = record.get("operation")
        shown = (
            _get(instance, "metadata", "id")
            if instance is not None
            else str(record.get("seen") or "").partition(":")[2]
        )
        if not (isinstance(known, str) and known) and shown:
            # A lost reply: the create's own operation, as Nebius lists it for that instance.
            known = self._create_operation(str(shown))
            if known:
                records.update(attempt, operation=known, recovered=True)
        created = self._operation(KINDS["instance"], known) if isinstance(known, str) and known else None
        if created is not None and _done(created):
            if _failed(created):
                return CreateRecord(OperationStatus.REJECTED)
            vm = created.get("resource_id")
            return (
                CreateRecord(OperationStatus.SUCCEEDED, f"instance:{vm}")
                if vm
                else CreateRecord(OperationStatus.UNKNOWN)
            )
        if instance is not None:
            resource = self._resource("instance", instance)
            if (resource.scope, resource.attempt) != (self.scope, attempt):
                raise ScopeChanged  # the attempt's name on something that is not the attempt's
            ended = _get(instance, "status", "state") not in CREATING
            if record.get("seen") != resource.ident or (ended and not record.get("seen_ended")):
                records.update(attempt, seen=resource.ident, seen_ended=bool(ended or record.get("seen_ended")))
            if created is not None or not ended:
                return CreateRecord(OperationStatus.PENDING)
            return CreateRecord(OperationStatus.SUCCEEDED, resource.ident)
        if created is not None:
            return CreateRecord(OperationStatus.PENDING)
        if isinstance(record.get("seen"), str):
            # Shown under the attempt's name and gone since: ended only if it was seen past creating.
            if record.get("seen_ended") is True:
                return CreateRecord(OperationStatus.SUCCEEDED, record["seen"])
            return CreateRecord(OperationStatus.PENDING)
        if record.get("outcome") in ("rejected", "unsent") and not known:
            return CreateRecord(OperationStatus.REJECTED)
        return CreateRecord(OperationStatus.UNKNOWN)

    def _create_operation(self, rid: str) -> str | None:
        """The ID of the one create operation Nebius lists in the project for instance `rid`."""
        try:
            listed = self.session.pages(OPERATION_LISTS["instance"], {"parent_id": self.scope}, "operations")
        except CallFailed as failure:
            if failure.status in ("UNAUTHENTICATED", "PERMISSION_DENIED"):
                raise AccessExpired from None
            raise
        creates = [
            o.get("id")
            for o in listed
            if o.get("resource_id") == rid and str(_get(o, "request", "@type")).endswith(".CreateInstanceRequest")
        ]
        return creates[0] if len(creates) == 1 and isinstance(creates[0], str) and creates[0] else None

    def _listed(self, attempt: str) -> tuple[Resource, ...]:
        """Each kind listed on its own, never through the VM: a disk or an address the VM left is still found."""
        found = []
        for kind, service in KINDS.items():
            try:
                items = self.session.pages(f"{service}.List", {"parent_id": self.scope})
            except CallFailed as failure:
                if failure.status in ("UNAUTHENTICATED", "PERMISSION_DENIED"):
                    raise AccessExpired from None
                raise
            found += [self._resource(kind, item) for item in items if _labels(item).get(LABEL) == attempt]
        return tuple(found)

    def list_owned(self, attempt: str) -> tuple[Resource, ...]:
        """The attempt's inventory (`_listed`). An empty one is no answer (`DeletionPending`) while
        this cleaner's record holds a delete it sent and could not follow to its end (`delete`'s
        intent), on either host. On the operator's host, a resource the cleanup path is still
        deleting (`_helper_deleting`) is listed with it, shown or not, and an empty inventory is no
        answer while that cannot be told."""
        found = self._listed(attempt)
        if attempt != self.trial.plan.attempt:
            return found
        if not found and self.trial.records().load(attempt).get("delete_intents"):
            raise DeletionPending  # a delete Nebius may have taken, never followed to its end (`delete`)
        if self.trial.role != channels.CONTROLLER:
            return found
        try:
            deleting = self._helper_deleting()
        except DeletionPending:
            if found:
                return found  # what is shown is still looked up and deleted: nothing is released on it
            raise
        shown = {r.ident for r in found}
        return (*found, *(Resource(ident, self.scope, attempt) for ident in sorted(deleting - shown)))

    def _helper_deleting(self) -> set[str]:
        """The resources a delete of the cleanup path's may still be removing: those of the
        `deleting` messages it published for this host's authorization whose operation, read at
        Nebius here with this host's cleanup credential, is not done, or is no longer shown. One
        seen done is kept (`followed` in the private record) and not asked again. Empty on a
        helper, which follows its own, and where this host armed nothing. `DeletionPending` when
        it cannot be told: no readable channel, a gap in the cleanup path's messages, or, with no
        delete of its known to be running, a cleanup path that may be deleting on its own (this
        host cancelled, or the authorization's deadline has passed) and has not published `clean`
        since. It publishes a delete only once the mailbox takes it, and `clean` only after every
        delete it sent has ended, in that order: until then a mailbox that reads whole, and names
        no delete, says nothing of the deletes it could not publish."""
        t = self.trial
        if t.role != channels.CONTROLLER:
            return set()
        try:
            with t.lock:
                wsl = t.channel()
                arms = wsl.sent("arm")
                nonces = {e.body.get("nonce") for e in arms}
                cancelled = bool(wsl.sent("cancel"))
                said = wsl.receive(channels.CLEANUP) if nonces else ()
                unread = bool(nonces) and wsl.gap(channels.CLEANUP)
            now = clock.now()
            due = cancelled or any(now >= datetime.fromisoformat(str(e.body.get("deadline"))) for e in arms)
        except (Refused, OSError, KeyError, ValueError, TypeError, channels.MailboxError):
            raise DeletionPending from None
        if unread:
            raise DeletionPending
        records, attempt = t.records(), t.plan.attempt
        ended = records.load(attempt).get("followed", {})
        running: set[str] = set()
        for body in (e.body for e in said if e.kind == "deleting" and e.body.get("nonce") in nonces):
            operation, resource = body.get("operation"), body.get("resource")
            if not isinstance(operation, str) or not isinstance(resource, str):
                raise DeletionPending
            if not operation or operation in ended:
                continue  # none to follow (only a get's NOT_FOUND tells), or seen done before
            try:
                kind, _ = self._split(resource)
            except ScopeChanged:
                raise DeletionPending from None
            answer = self._operation(KINDS[kind], operation)
            if answer is None or not _done(answer):
                running.add(resource)
            else:
                records.remember(attempt, "followed", operation, resource)
        results = [e.body.get("result") for e in said if e.kind == "reconciled" and e.body.get("nonce") in nonces]
        if due and not running and results[-1:] != ["clean"]:
            raise DeletionPending  # it may be deleting, and nothing it published says it has ended
        return running

    def deletions(self, attempt: str) -> tuple[dict[str, str], ...]:
        """Every delete Nebius took from this cleaner, from its private record: the resource, the
        operation Nebius started (empty: none named) and the service account the credential
        authenticated as when it was sent (empty: not read). What a reconciler publishes as
        `deleting`: identifiers only."""
        sent = self.trial.records().load(attempt).get("deletes", [])
        return tuple(
            {key: str(entry.get(key) or "") for key in ("resource", "operation", "account")}
            for entry in sent
            if isinstance(entry, dict)
        )

    def _account(self) -> str:
        """The service account this session authenticates as now, for a delete's record; empty
        when Nebius does not say. A token is exchanged once per connection and never renewed, so
        the next call on the same connection is that account's."""
        try:
            caller = self.session.call("iam.v1.ProfileService.Get", {})
        except CallFailed:
            return ""
        account = _get(caller, "service_account_profile", "info", "metadata", "id")
        return account if isinstance(account, str) else ""

    def _ended(self, attempt: str, ident: str, operation: str, answer: Mapping[str, Any]) -> None:
        """A delete's operation is done: kept as this cleaner's own deletion when it succeeded."""
        records = self.trial.records()
        if not _failed(answer):
            records.remember(attempt, "deleted", ident, operation)
        records.forget(attempt, "pending_deletes", operation)

    def _pending(self, ident: str) -> None:
        """`DeletionPending` while a delete sent for `ident` has not finished at Nebius, as its
        operation says now. The record keeps each until its operation is done, across passes,
        runs, restarts and reconciliations."""
        kind, _ = self._split(ident)
        records, attempt = self.trial.records(), self.trial.plan.attempt
        pending = records.load(attempt).get("pending_deletes", {})
        for operation in sorted(op for op, target in pending.items() if target == ident):
            answer = self._operation(KINDS[kind], operation)
            if answer is None or not _done(answer):
                raise DeletionPending  # one Nebius no longer shows proves no end either
            self._ended(attempt, ident, operation, answer)

    def _unfinished(self, kind: str, rid: str) -> None:
        """`DeletionPending` while Nebius lists, in the project, an operation on this resource
        that is not done, or while that list cannot be read: a delete whose reply was lost, or
        that someone else sent (a helper that could not publish it, the console), is still
        running, so the resource is not gone yet although a get no longer finds it. Asked only
        of a resource that is not found, so it never delays a delete."""
        listing = OPERATION_LISTS.get(kind)
        if listing is None:
            return  # no such list for a snapshot or an allocation: only the get tells
        try:
            listed = self.session.pages(listing, {"parent_id": self.scope}, "operations")
        except CallFailed:
            raise DeletionPending from None
        if any(o.get("resource_id") == rid and not _done(o) for o in listed):
            raise DeletionPending

    def retired(self, ident: str) -> bool:
        """Whether this cleaner's own delete of `ident` ended successfully at Nebius: what the
        reconciler publishes as `retired` once a get no longer finds it."""
        return ident in self.trial.records().load(self.trial.plan.attempt).get("deleted", {})

    def identity(self) -> str:
        """The service account the cleanup credential authenticates as, read from Nebius now, for
        the `armed` the controller checks against the account it verified deletion-only. Refused
        (`RuntimeError`) outside the project, or while the helper's protected resources or network
        are unknown: such a path could delete nothing, so it is never armed."""
        if self.trial.protected() is None or self.trial.network() is None:
            raise RuntimeError("no protected resources or network: nothing could be deleted")
        caller = _get(self._call("iam.v1.ProfileService.Get", {}), "service_account_profile", "info")
        account, parent = _get(caller, "metadata", "id"), _get(caller, "metadata", "parent_id")
        if not isinstance(account, str) or not account or parent != self.scope:
            raise RuntimeError("not a service account of the project")
        return account

    def lookup(self, ident: str) -> Resource | None:
        kind, rid = self._split(ident)
        self._pending(ident)
        try:
            deleting = self._helper_deleting()
        except DeletionPending:
            deleting = set()  # not told: the listing keeps the attempt, and a lookup still answers
        if ident in deleting:
            raise DeletionPending
        item = self._call(f"{KINDS[kind]}.Get", {"id": rid})
        if item is None:
            self._unfinished(kind, rid)  # not found, and no operation on it that Nebius still runs
            records, attempt = self.trial.records(), self.trial.plan.attempt
            if kind in OPERATION_LISTS and ident in records.load(attempt).get("delete_intents", {}):
                # The project's operation list, read whole, accounts for a delete whose reply was lost.
                records.forget(attempt, "delete_intents", ident)
            return None
        return self._resource(kind, item)

    def delete(self, resource: Resource) -> None:
        kind, rid = self._split(resource.ident)
        protected = self.trial.protected()
        if (
            protected is None
            or resource.ident in protected
            or (resource.scope, resource.attempt) != (self.scope, self.trial.plan.attempt)
        ):
            raise NotOwned  # the helper's resources unknown, one of them, or not this attempt's: never deleted
        current = self.lookup(resource.ident)
        if current is None:
            return
        if current != resource:
            raise NotOwned
        service = KINDS[kind]
        # On a helper, who deletes is part of what a rehearsal proves: the account is read on the
        # connection that then sends the delete, and counts only if that connection is still the one.
        account = self._account() if self.trial.role != channels.CONTROLLER else ""
        connection = self.session.transport
        # The intent, in the record before the delete is sent: Nebius may take a delete whose reply
        # never arrives, and nothing then names its operation. It is withdrawn only by an answer
        # that settles this call: an operation to follow, or a refusal that started nothing. One
        # left by an earlier call is never withdrawn here: this call's answer says nothing of that one.
        records = self.trial.records()
        first = resource.ident not in records.load(resource.attempt).get("delete_intents", {})
        if first:
            records.remember(resource.attempt, "delete_intents", resource.ident, clock.now().isoformat())

        def settled() -> None:
            if first:
                records.forget(resource.attempt, "delete_intents", resource.ident)

        try:
            answer = self._call(f"{service}.Delete", {"id": rid})
        except AccessExpired:
            settled()  # the credential was refused: nothing started
            raise
        except CallFailed as failure:
            if failure.status in REFUSALS:
                settled()  # refused by its status: nothing started
            raise  # anything else, or no answer: it may have been taken, and the intent stays
        operation = answer or {}
        if self.session.transport is not connection:
            account = ""
        ident = operation.get("id")
        sent = {"resource": resource.ident, "operation": ident, "at": clock.now(), "account": account}
        records.append(resource.attempt, "deletes", sent)
        if not isinstance(ident, str) or not ident:
            if answer is None:
                settled()  # not found: nothing to delete, and nothing started
            return  # taken with no operation named: none to follow, and the intent stays
        records.remember(resource.attempt, "pending_deletes", ident, resource.ident)
        settled()
        for _ in range(DELETE_POLLS):  # followed to its end: only a later get's NOT_FOUND counts as gone
            if _done(operation):
                break
            pause(POLL_S)
            operation = self._operation(service, ident) or {}
        if not _done(operation):
            return  # still running: kept, and followed again by the next lookup
        self._ended(resource.attempt, resource.ident, ident, operation)
        if _failed(operation):
            raise RuntimeError("the deletion failed: the next lookup still shows it")

    def describe(self, ident: str) -> dict[str, str] | None:
        """What the relay needs of the VM, for the cleanup path's `bind-vm`, read with the cleanup
        credential: its private address and its bootstrap key's label. Only for an instance that
        is running, the attempt's, with the private interface it was created with
        (`private_interface`): one assigned a public address, another group or a service account
        is never bound, so no worker on it is started."""
        kind, rid = self._split(ident)
        network = self.trial.network()
        item = self._call(f"{KINDS[kind]}.Get", {"id": rid}) if kind == "instance" and network else None
        if item is None or network is None or _get(item, "status", "state") != "RUNNING":
            return None
        if not private_interface(item, self.trial.plan.attempt, self.scope, *network):
            return None
        shown = _get(item, "status", "network_interfaces") or []
        text = _get(shown[0], "ip_address", "address") if shown else None
        label = _labels(item).get(BOOTSTRAP_LABEL)
        if not isinstance(text, str) or bootstrap_public(label) is None:
            return None
        with contextlib.suppress(ValueError):
            address = ipaddress.IPv4Interface(text).ip
            if address.is_private and not address.is_loopback:
                return {"address": str(address), "bootstrap": str(label)}
        return None

    def residual(self, attempt: str) -> bool:
        """Whether anything billable of the attempt is still listed. The bill itself is the owner's to read."""
        return bool(self._listed(attempt))


# The module's interface.


def hooks(plan: plans.Plan, site: Mapping[str, Any] | None = None) -> Hooks:
    """The controller's hooks on the operator's host, or, given a helper's configuration, the
    reconciler's cleaner and the relay's worker channel."""
    if plan.provider != Provider.NEBIUS:
        raise ValueError("not a Nebius plan")
    role = channels.CONTROLLER if site is None else str(site["channel"]["role"])
    trial = Trial(plan, role, site)
    if role == channels.CLEANUP and (
        trial.protected() is None or trial.network() is None or trial.records().folder is None
    ):
        raise ValueError(
            "a cleanup path without its protected resources, network or state deletes nothing: never armed"
        )
    worker: MailboxWorker | RelayWorker = MailboxWorker(trial)
    if role == channels.RELAY:
        assert site is not None
        worker = RelayWorker(channels.ensure_private(Path(site["channel"]["state"])) / "nebius-worker")
    return Hooks(Probe(trial), Guard(trial), Launcher(trial), worker, Cleaner(trial), WRITES, 0)
