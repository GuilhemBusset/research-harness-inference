"""UpCloud's trial module: the controller's provider interface (`controller.py`) on UpCloud's API
1.3, for one private, on-demand, single-card VM per approved attempt
(docs/design/external-coursework-gpus.md, sections 3.3, 5 and 7; docs/runbooks/provider-trials-upcloud.md).

    uv run --locked python -m tools.provider_trials run upcloud
    uv run --locked python -m tools.provider_trials.upcloud_trial {digest | cleaner --plan PLAN | rehearsal --plan PLAN | inventory --plan PLAN}

**Where its configuration comes from.** `hooks(plan)` builds nothing yet: every hook reads, on
first use, the host's private site file, `upcloud-site.toml` in the operator's state folder
(`example-upcloud-site.toml` beside this file, placeholders only). On WSL its role is
`controller`: it names the folder of the attempts' channel configurations (`<attempt>.toml`,
`channel.py`), the owner's approval file and the private network. On the management host its
role is `helper`: the reconciler (`cleanup.py`) and the relay (`channel.py`) load this module
through the same fixed table and use its cleaner and its worker channel alone. The plan supplies
the attempt, the scope, the zone, the plan name and the two credential files: the launch token
for the probe and the create, the cleanup token for everything else. Nothing here needs the
repository's other source roots: `worker.py` imports the engine's code only where the VM's check
runs.

**The cleanup path.** UpCloud's members reach every server of the workspace, so the cleanup token
is a broad identity (`identity = "broad"`), and the constrained interface in front of it is this
module's `Cleaner`: it deletes only a server it proved the attempt's, by its immutable identifier,
and nothing that cascades unless every attached storage, backup and address is shown to be that
server's alone. `constrained_interface = true` says the site relies on it, and it is demonstrated
live, never taken on trust: `cleaner --plan` on each host before the rehearsal, and again in every
preflight (`demonstrate`). With the cleanup token, the cleaner must see each helper server (the
identity is the workspace's) and refuse it, at the point of deletion, with nothing written; must
not see any protected server; and must find nothing under the attempt's label. A site file with
any other declaration (`constrained_interface = false`, or an `owned-only` identity that UpCloud
cannot give) is refused (`cleaner-unproven guard`): no declaration stands in for the
demonstration. The helper's reconciler sends, with its `armed`, the digest of what its cleaner
applies to the attempt (`coverage`: the network, the members, the protected and helper servers,
the path, the fixture's attempt, the boot disk's size). The guard on WSL returns no proof unless
it is WSL's own, and nothing is created on a helper that would refuse, or misjudge, the delete.
The helper's cleaner says it only under a `helper` site file and once it keeps its own baseline
for the authorization it holds (below): a copy of WSL's file on the helper, under which it would
keep none and so prove nothing the attempt's, never says `armed` (`Cleaner.coverage`). The helper
keeps that coverage with its baseline, and its cleaner serves the attempt under no other: a helper
restarted with another cleanup member, network, protected set or path proves, binds and deletes
nothing of it (`ScopeChanged`, the owner's). Every listing, and every delete before its first
write, first reads from UpCloud that the token in hand is the site file's cleanup member's. The
reconciler keeps, with each delete UpCloud accepted, the coverage its cleaner applied as it was
sent, and its result carries it.

**Before the one create** (`SiteCheck.probe`, a read; any failure is a `Refused` with a fixed
code, and nothing is armed):

- the owner's setup authorization is current and covers the plan (the helper, storage, network,
  mailbox and fixture: their cost and lifetime), and, for a GPU attempt, the owner's approval of
  the scope is current, names the plan's scope and zone, and is bound to this site file's digest
  and to the helper's two public keys (`scope-unapproved`);
- the attempt is single-use: this module has no record of it, and UpCloud holds nothing labelled
  with it or named after it (`attempt-reused`);
- a fresh read-only preflight and quota (`upcloud.Probe`, the probe's own checks), with the launch
  token this module then sends the create with, read once: the token's account is the plan's
  scope, the plan is the full, non-Spot plan with one RTX PRO 6000, the template is online, and
  the allowance and the zone's stock admit one VM with the boot disk actually requested
  (`boot_disk_gib`, both storage allowances) now (`no-stock`, `quota-exhausted`, ...). The price
  list must still report the very rate the owner recorded in the site file (`plan-changed
  price`), whatever the plan's conversion to dollars says;
- the configured scope: the private network exists in the zone, the cleanup token is a separate
  member, neither token can see a protected resource (a read that must answer 403 or 404, never a
  write to it), and every server either token sees besides the helpers counts as foreign. The
  cleanup token's inventory of servers and storages, as it stands now, before anything is created, is the
  attempt's baseline (below);
- the cleanup path is supported, and the constrained cleaner demonstrated (above);
- for a GPU attempt, the independent expiry rehearsal is proven from the mailbox (`rehearsal`),
  signed by the very cleanup key the owner approved for this attempt: one authorization of the
  rehearsal attempt in this scope, issued within `REHEARSAL_MAX_AGE` and past its deadline; the
  cleanup path's `armed`, with the coverage of this site file as it is now (the same cleanup
  member, network, protected and helper servers and path: another member since has rehearsed
  nothing), a create it saw succeed, exactly one fixture it bound, and its `clean`
  result due by the deadline (not by a cancellation) that names the fixture among the deletes
  UpCloud accepted from it (`retired`), and that carries that same coverage: the member that deleted is the
  member that armed, and the one configured now; and UpCloud answers 404 for that fixture now. A
  fixture that vanished some other way, or whose delete UpCloud refused, proves nothing.

The rehearsal itself is a plan whose attempt is the site file's `rehearsal_attempt`: the same
sequence on a CPU plan (the fixture), with no GPU checks, no worker and no rehearsal proof.

**The create** (`Launcher.create`) writes this module's private operation record of the attempt
(with its baseline), exclusively and durably, before sending: a second create of the attempt is
refused whatever process asks. Only then, as the last acts before the send, it reads the clock
and the owner's approval again: an approval that lapsed, a create's deadline reached, or a guard
proof older than the controller's `PROOF_MAX_AGE` (`controller.proof_checks`), while the record
was written, sends nothing (`Unsent`: the marker is withdrawn, and the record says
`unsent`). It sends exactly one `POST /server` (no retry, no redirect, bounded by the create's
deadline), with the launch token the preflight checked: a private server on the selected plan,
titled and named after the attempt, labelled `rhi-trial-attempt=<attempt>`, with a boot disk
cloned from the template and titled after the attempt, only the utility network and the site's
private network with its static address, no password, metadata on, no backup rule, and a startup
script that holds no credential (`startup_script`): it masks SSH, reads the VM's identity from the
metadata service, fetches the bundle from the helper over the private network, checks the
index's digest, and runs `worker serve` on the private address with the attempt's bootstrap
secret, which binds the worker's key to that VM (`worker.attestation`). A cloud-init template
(`template_type`) requires an SSH key: the module gives it the public half of a key generated for
this create and discarded at once, so the key opens nothing, and there is no public interface to
reach it on anyway. A 4xx is UpCloud's refusal (`Rejected`). Anything else, a timeout included,
is a lost reply, never repeated.

**The worker channel.** On WSL the mailbox is the channel: `ready` is the cleanup role's binding
of exactly this VM and the relay's word that the bound worker answered with its attested key and
took the check, `check` starts nothing (the relay does), and `result` is the run's certificate
(`channel.certify`), which stays in the mailbox after WSL disconnects. On the helper it is
`worker.RemoteWorker` at the static private address, which trusts a worker's key only with the
VM's identity and that key's attestation under the bootstrap secret.

**Ownership** never rests on the mutable label, which only selects candidates, nor on a title, nor
on a timestamp that UpCloud reports for backups alone. Each host keeps, in this module's private
record of the attempt, the baseline: the identifiers of every server, storage and backup the cleanup
token saw before the create could be sent (on WSL, in the preflight; on the helper, when it first
enumerates for the authorization it holds, before it says `armed`). UpCloud never gives an
identifier again, so what is not in the baseline was made after it. A server is the attempt's
under the identifier the create's reply returned, or, when the reply was lost or on the helper
(which never reads WSL's files), as the only labelled server in the plan's zone and plan, titled
and named after the attempt, not in the baseline, not a protected or helper resource, with
exactly one disk, titled after the attempt, of the size the create asked for, attached to it
alone, and the only storage ever seen since the baseline besides its own backups. A title and a
size can be given to any disk, so it is the baseline that names the create's disk: any other
storage or backup made since, whatever it is called now and attached or not (the create's disk
detached and renamed, and a copy attached in its place), leaves which one the create made unknown,
and nothing is adopted or deleted. Until the identity is established, every look keeps, in the
record, each storage seen that is not in the baseline: one seen once counts for good, so the
original's later disappearance does not make its replacement the attempt's.
The first identity established (server and disk) is kept in the record, and never replaced: a
later look-alike is not the attempt's, and blocks cleanup as an incident. `delete` re-reads the
server at the point of deletion, stops it hard and waits for `stopped`, re-reads it, then checks,
on evidence each reply must actually carry (a missing block is an unknown inventory, never an
empty one), that its one storage is the attempt's established disk attached to it alone, that
every backup of it has that disk as its origin, and that no public or floating address or foreign
interface is attached. Only then does it send `DELETE /server/<uuid>?storages=1&backups=delete`,
and it returns only once UpCloud accepted that delete. Otherwise it raises `NotOwned` (or no
answer) and sends nothing that cascades. The attempt's disk, once detached, and every backup
whose origin it is are the attempt's resources too: `list_owned` names them while they exist, so
neither the controller nor the reconciler concludes while one is billed, and this module never
deletes them on its own (the runbook's removal does). `residual` reports one still present, and
raises when it cannot tell. `inventory` counts what is left of every trial by these recorded
identifiers and baselines as well as by label and title, so a renamed disk is still counted, and
one a record names is counted even attached to a helper.

Nothing here prints or keeps a provider's message or a token: replies are parsed, never stored.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import hmac
import http.client
import json
import os
import pwd
import re
import sys
import time
import tomllib
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import channel as channels
from . import config as profiles
from . import controller, expiry, upcloud
from . import plan as plans
from . import worker as workers
from .controller import (
    GENERATION,
    INSTANCE_CHARGE,
    AccessExpired,
    CheckResult,
    CreateRecord,
    Hooks,
    NotOwned,
    Refused,
    Rejected,
    Resource,
    ScopeChanged,
    SiteReport,
    Unsent,
)
from .journal import OperationStatus, _write_whole
from .results import Code, Diagnostic, Field, Outcome, Provider, Severity

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from .controller import Clock, CreateRequest

LABEL_KEY = "rhi-trial-attempt"
STATE_FOLDER = "rhi-provider-trials"
SITE_FILE = "upcloud-site.toml"
RECORDS = "upcloud-trial"
WRITES = plans.REQUIRED_WRITES | {"stop-server"}
REQUEST_TIMEOUT_S = 10.0
CREATE_TIMEOUT_S = 60.0
STOP_WAIT_S = 30  # within one cleaner call's bound: a server still stopping is asked again next pass
STOP_POLL_S = 5
REHEARSAL_MAX_AGE = timedelta(days=7)
BILLING_INCREMENT_S = 3600  # every started hour is billed in full
UNVERIFIED = "unverified"  # the scope of a labelled resource whose ownership is not proven
SERVER_PAGE = 100
ACCEPTED = frozenset({200, 202, 204})  # UpCloud took the delete
TEMPLATE_TYPES = frozenset({"native", "cloud-init"})
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
METADATA = "http://169.254.169.254/metadata/v1/instance_id"
WORKER_ROOT = "/opt/rhi-trial"
SITE_KEYS = frozenset(
    {
        "role",
        "network",
        "worker_address",
        "helper_address",
        "worker_port",
        "bundle_port",
        "bundle_sha256",
        "boot_disk_gib",
        "price_list_rate",
        "cleanup_account",
        "protected",
        "helpers",
        "mechanism",
        "identity",
        "constrained_interface",
        "rehearsal_attempt",
        "fixture_template",
    }
)

CLOCK: Clock = controller.SystemClock()  # the one clock of the guard, the gates and the stop wait


def worker_request(method: str, url: str, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    """The relay's one way to the worker (`worker._request`); a test replaces it."""
    return workers._request(method, url, body, timeout)


def site_path() -> Path:
    """This host's site file: in the running user's state folder, from the account database (as
    `__main__.operator_state`), whatever the environment says."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "state" / STATE_FOLDER / SITE_FILE


def names(attempt: str) -> tuple[str, str]:
    """The attempt's server name (its title and hostname) and its boot disk's title."""
    return f"rhi-trial-{attempt}", f"rhi-trial-{attempt}-boot"


def _refuse(code: Code, field: Field | None = None) -> Refused:
    return Refused(code, field)


# The site file and the owner's approval.


@dataclasses.dataclass(frozen=True)
class Site:
    role: str  # controller (WSL) or helper (the management host)
    network: str  # the private SDN network's UUID
    worker_address: str
    helper_address: str
    worker_port: int
    bundle_port: int
    bundle_sha256: str
    boot_disk_gib: int
    price_list_rate: float  # the plan's hourly rate as the price list reported it to the owner
    cleanup_account: str
    protected: frozenset[str]  # never touched: outside the scope, which a read must show
    helpers: frozenset[str]  # what the scope holds that is not a trial's
    path: expiry.CleanupPath
    rehearsal_attempt: str
    fixture_template: str
    state: Path  # this module's private records, beside the site file
    digest: str
    channels: Path | None = None  # controller: the attempts' channel configurations
    approval: Path | None = None  # controller: the owner's approval file
    relay_state: Path | None = None  # helper: the relay's worker challenges
    bootstrap_key: Path | None = None  # helper: the attempt's bootstrap secret, for the relay


def _uuid(value: object) -> str:
    if not isinstance(value, str) or not UUID.fullmatch(value):
        raise ValueError("not a UUID")
    return value


def _port(value: object) -> int:
    if type(value) is not int or not 0 < value < 65536:
        raise ValueError("not a port")
    return value


def load_site(path: Path) -> Site:
    """The site file, refused (`site-config-invalid`, or `public-exposure-refused` for an address
    that is not private) unless it is this user's 0600 file of exactly the known keys."""
    try:
        data = channels._private_file(path)
        document = tomllib.loads(data.decode())
        table = document["site"]
        role = table["role"]
        if (
            set(table) != SITE_KEYS
            or set(document) - {"site", "controller", "helper"}
            or role not in ("controller", "helper")
        ):
            raise ValueError("unknown keys")
        constrained = table["constrained_interface"]
        if type(constrained) is not bool:
            raise TypeError("constrained_interface is true or false")
        rate, disk = table["price_list_rate"], table["boot_disk_gib"]
        if isinstance(rate, bool) or not isinstance(rate, int | float) or not rate > 0:
            raise ValueError("a rate")
        if type(disk) is not int or not upcloud.BOOT_MIN_GIB <= disk <= 2048:
            raise ValueError("a disk size")
        if not workers.HEX.fullmatch(str(table["bundle_sha256"])) or not TEXT.fullmatch(str(table["cleanup_account"])):
            raise ValueError("a digest or an account")
        if not plans.ATTEMPT.fullmatch(str(table["rehearsal_attempt"])):
            raise ValueError("an attempt")
        protected, helpers = table["protected"], table["helpers"]
        if not isinstance(protected, list) or not isinstance(helpers, list):
            raise TypeError("lists of UUIDs")
        extra = document.get(role, {})
        site = Site(
            role=role,
            network=_uuid(table["network"]),
            worker_address=str(table["worker_address"]),
            helper_address=str(table["helper_address"]),
            worker_port=_port(table["worker_port"]),
            bundle_port=_port(table["bundle_port"]),
            bundle_sha256=table["bundle_sha256"],
            boot_disk_gib=disk,
            price_list_rate=float(rate),
            cleanup_account=table["cleanup_account"],
            protected=frozenset(_uuid(u) for u in protected),
            helpers=frozenset(_uuid(u) for u in helpers),
            path=expiry.CleanupPath(
                expiry.Mechanism(table["mechanism"]), expiry.IdentityScope(table["identity"]), constrained
            ),
            rehearsal_attempt=table["rehearsal_attempt"],
            fixture_template=_uuid(table["fixture_template"]),
            state=path.parent,
            digest="sha256:" + hashlib.sha256(data).hexdigest(),
            channels=Path(extra["channels"]) if role == "controller" else None,
            approval=Path(extra["approval"]) if role == "controller" else None,
            relay_state=Path(extra["relay_state"]) if "relay_state" in extra else None,
            bootstrap_key=Path(extra["bootstrap_key"]) if "bootstrap_key" in extra else None,
        )
    except (OSError, KeyError, ValueError, TypeError, AttributeError, tomllib.TOMLDecodeError):
        raise _refuse(Code.SITE_CONFIG_INVALID, Field.SITE) from None
    try:
        addresses = {workers.listen_address(site.worker_address), workers.listen_address(site.helper_address)}
    except ValueError:
        raise _refuse(Code.PUBLIC_EXPOSURE, Field.SITE) from None
    if len(addresses) != 2 or site.protected & site.helpers:
        raise _refuse(Code.SITE_CONFIG_INVALID, Field.SITE)
    return site


def coverage(site: Site) -> str:
    """What a host's cleaner applies to an attempt, as a digest: the private network, the cleanup
    member, the protected and helper servers, the cleanup path, the fixture's attempt and the boot
    disk's size. The helper's reconciler sends it with `armed`; WSL creates nothing unless it is
    its own."""
    covered = {
        "network": site.network,
        "worker_address": site.worker_address,
        "cleanup_account": site.cleanup_account,
        "protected": sorted(site.protected),
        "helpers": sorted(site.helpers),
        "path": [site.path.mechanism.value, site.path.identity.value, site.path.constrained_interface],
        "rehearsal_attempt": site.rehearsal_attempt,
        "boot_disk_gib": site.boot_disk_gib,
    }
    return "sha256:" + hashlib.sha256(json.dumps(covered, sort_keys=True).encode()).hexdigest()


def _moment(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("a date-time with an offset")
    return value


@dataclasses.dataclass(frozen=True)
class Approval:
    """The owner's private approval file: `[setup]`, the cost and lifetime of the setup
    resources, authorized before any of them is created; `[scope]`, once the rehearsal is
    proven, the GPU attempt's scope."""

    setup_from: datetime
    retire_by: datetime
    setup_ceiling_usd: float
    scope: dict[str, Any] | None

    @classmethod
    def load(cls, path: Path) -> Approval:
        try:
            document = tomllib.loads(channels._private_file(path).decode())
            setup = document["setup"]
            if set(setup) != {"authorized_at", "retire_by", "ceiling_usd"} or set(document) - {"setup", "scope"}:
                raise ValueError("unknown keys")
            ceiling = setup["ceiling_usd"]
            if isinstance(ceiling, bool) or not isinstance(ceiling, int | float) or not ceiling > 0:
                raise ValueError("a ceiling")
            scope = document.get("scope")
            keys = {"scope", "site", "site_digest", "cleanup_key", "relay_key", "approved_at", "expires_at"}
            if scope is not None and (
                set(scope) != keys or not all(isinstance(scope[k], str) for k in keys - {"approved_at", "expires_at"})
            ):
                raise ValueError("unknown keys")
            if scope is not None:
                _moment(scope["approved_at"]), _moment(scope["expires_at"])
            return cls(_moment(setup["authorized_at"]), _moment(setup["retire_by"]), float(ceiling), scope)
        except (OSError, KeyError, ValueError, TypeError, AttributeError, tomllib.TOMLDecodeError):
            raise _refuse(Code.SETUP_UNAUTHORIZED, Field.APPROVAL) from None

    def setup_covers(self, plan: plans.Plan, now: datetime, until: datetime) -> bool:
        """The setup resources are authorized now, and until `until`, and outlive the plan."""
        return self.setup_from <= now and until < self.retire_by and plan.expires_at <= self.retire_by

    def scope_covers(self, plan: plans.Plan, site: Site, peers: dict[str, str], now: datetime, until: datetime) -> bool:
        """The GPU scope is approved now, and until `until`, for this plan's scope and zone, this
        site file, and the helper's keys the attempt's channel names."""
        s = self.scope
        if s is None:
            return False
        bound = (s["scope"], s["site"], s["site_digest"]) == (plan.scope, plan.site, site.digest)
        keys = (s["cleanup_key"], s["relay_key"]) == (peers.get(channels.CLEANUP), peers.get(channels.RELAY))
        return bound and keys and s["approved_at"] <= now and until < s["expires_at"]


# This module's private record of each attempt: the baseline, the create, the identity it proved.


class Records:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _file(self, attempt: str) -> Path:
        if not plans.ATTEMPT.fullmatch(attempt):
            raise ValueError("not an attempt")
        return self.folder / f"{attempt}.json"

    def read(self, attempt: str) -> dict[str, Any] | None:
        path = self._file(attempt)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def _exclusive(self, attempt: str, record: dict[str, Any]) -> bool:
        """Write `record` only if the attempt has none, durably: False if it has one."""
        channels.ensure_private(self.folder)
        try:
            fd = os.open(self._file(attempt), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(json.dumps(record, sort_keys=True))
            file.flush()
            os.fsync(file.fileno())
        return True

    def begin(self, attempt: str, now: datetime, baseline: dict[str, list[str]]) -> bool:
        """On WSL: record that the create is about to be sent, exclusively: False if any record exists."""
        label = f"{LABEL_KEY}={attempt}"
        record = {
            "attempt": attempt,
            "label": label,
            "sent_at": now.isoformat(),
            "status": "sent",
            "uuid": None,
            "disk": None,
            "baseline": baseline,
        }
        return self._exclusive(attempt, record)

    def establish(
        self, attempt: str, issued_at: datetime, baseline: dict[str, list[str]], covered: str
    ) -> dict[str, Any] | None:
        """On the helper: the attempt's record, written with `baseline` and what the cleaner
        applied to the attempt then (`covered`, a `coverage`) if it had none."""
        record = {
            "attempt": attempt,
            "issued_at": issued_at.isoformat(),
            "status": None,
            "uuid": None,
            "disk": None,
            "baseline": baseline,
            "coverage": covered,
        }
        self._exclusive(attempt, record)
        return self.read(attempt)

    def update(self, attempt: str, **fields: Any) -> None:
        record = self.read(attempt)
        if record is not None:
            _write_whole(self._file(attempt), json.dumps({**record, **fields}, sort_keys=True))

    def every(self) -> list[dict[str, Any]]:
        """Every attempt's record on this host; raises (`OSError`, `ValueError`) on one it cannot read."""
        if not self.folder.is_dir():
            return []
        records = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(self.folder.glob("*.json"))]
        if not all(isinstance(record, dict) for record in records):
            raise ValueError("not a record")
        return records


# The API: fixed paths, one HTTPS exchange each, through `upcloud._send` alone.


class Unanswered(Exception):
    """No usable answer: proves nothing."""


class NotDeleted(Exception):
    """UpCloud did not accept a delete from this call: not yet stopped, already gone, refused, or
    a storage, which this module never deletes on its own. The next lookup tells."""


_PATHS = {
    "GET": re.compile(
        r"/account|/plan|/server|/server/(?P<s>[0-9a-f-]{36})|/storage/(?:private|backup|(?P<t>[0-9a-f-]{36}))|/network/(?P<n>[0-9a-f-]{36})"
    ),
    "POST": re.compile(r"/server|/server/(?P<s>[0-9a-f-]{36})/stop"),
    "DELETE": re.compile(r"/server/(?P<s>[0-9a-f-]{36})"),
}


class Api:
    """One member's token, read from its file once, when first needed, sent to UpCloud's API only.
    The same object, and so the same token, serves every later call: a file replaced afterwards
    changes nothing."""

    def __init__(self, credential_file: str, *, dry: bool = False) -> None:
        self.credential_file = credential_file
        self.dry = dry  # a demonstration: any write is refused here, before it is sent
        self._token: str | None = None
        self.writes = 0  # writes asked for while dry

    def token(self) -> str:
        if self._token is None:
            try:
                text = Path(self.credential_file).read_bytes()[:4097].decode("ascii").strip()
            except (OSError, ValueError):
                text = ""
            if not upcloud.TOKEN.fullmatch(text):
                raise _refuse(Code.CREDENTIAL_UNREADABLE, Field.CREDENTIAL_FILE)
            self._token = text
        return self._token

    def call(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str | int] | None = None,
        body: object = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> tuple[int, Any]:
        """The status and the parsed JSON (None when there is none or it is not JSON)."""
        if not _PATHS[method].fullmatch(path):
            raise ValueError("not a path this module uses")  # a programming error
        if self.dry and method != "GET":
            self.writes += 1
            raise Unanswered
        url = upcloud.API + urllib.parse.quote(path) + (f"?{urllib.parse.urlencode(query)}" if query else "")
        headers = {
            "Authorization": f"Bearer {self.token()}",
            "Accept": "application/json",
            "User-Agent": "rhi-provider-trials",
        }
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            reply = upcloud._within(request, max(timeout, 0.1))
        except (OSError, http.client.HTTPException, ValueError):
            raise Unanswered from None
        try:
            parsed = json.loads(reply.body) if reply.body and len(reply.body) <= upcloud.MAX_BODY_BYTES else None
        except ValueError:
            parsed = None
        return reply.status, parsed


def _list(data: object, outer: str, inner: str) -> list[dict[str, Any]]:
    try:
        return upcloud._items(data if isinstance(data, dict) else {}, outer, inner)
    except upcloud.Unusable:
        raise Unanswered from None


def _labels(server: dict[str, Any]) -> set[tuple[str, str]]:
    labels = server.get("labels", {})
    items = labels.get("label", []) if isinstance(labels, dict) else []
    return {(str(i.get("key")), str(i.get("value"))) for i in items if isinstance(i, dict)}


def _nested(data: dict[str, Any], outer: str, inner: str) -> list[Any]:
    """For a request this module builds itself: `data[outer][inner]`, or nothing."""
    value = data.get(outer)
    items = value.get(inner, []) if isinstance(value, dict) else []
    return items if isinstance(items, list) else []


def _strict(data: object, outer: str, inner: str) -> list[Any]:
    """For what UpCloud says: `data[outer][inner]`, a list, or `Unanswered`. A block that is
    missing or null is an unknown inventory, never an empty one."""
    value = data.get(outer) if isinstance(data, dict) else None
    items = value.get(inner) if isinstance(value, dict) else None
    if not isinstance(items, list):
        raise Unanswered
    return items


def _interfaces(server: dict[str, Any]) -> list[dict[str, Any]]:
    interfaces = _strict(server.get("networking"), "interfaces", "interface")
    if not all(isinstance(i, dict) for i in interfaces):
        raise Unanswered
    return interfaces


# The create's body: private, credential-free.


def startup_script(plan: plans.Plan, site: Site) -> str:
    """The VM's first-boot script: no credential, no public address, no interactive login. The
    bundle comes from the helper over the private network, and its index must have the site's
    digest; the worker's key is bound to the VM by the attempt's bootstrap secret."""
    base = f"http://{site.helper_address}:{site.bundle_port}/{plan.attempt}"
    seconds = plan.max_duration_minutes * 60
    return f"""#!/bin/sh
# rhi provider trial {plan.attempt}: the disposable worker's bootstrap (docs/runbooks/provider-trials-upcloud.md)
set -eu
umask 077
systemctl mask --now ssh.service ssh.socket || true
vm=$(curl -fsS --max-time 10 {METADATA})
root={WORKER_ROOT}
mkdir -p "$root/bundle" /etc/rhi-trial
cd "$root/bundle"
curl -fsS --max-time 60 -o bundle.sha256 "{base}/bundle.sha256"
echo "{site.bundle_sha256}  bundle.sha256" | sha256sum --check --strict --quiet
cut -c67- bundle.sha256 | while read -r name; do mkdir -p "$(dirname "$name")"; curl -fsS --max-time 900 -o "$name" "{base}/$name"; done
sha256sum --check --strict --quiet bundle.sha256
tar -xf runtime.tar repo runtime
chmod -R a-w model
curl -fsS --max-time 60 -o /etc/rhi-trial/worker.toml "{base}/worker.toml"
grep -qx 'bundle_sha256 = "{site.bundle_sha256}"' /etc/rhi-trial/worker.toml
curl -fsS --max-time 60 -o /etc/rhi-trial/bootstrap.key "{base}/bootstrap.key"
printf 'vm = "%s"\\nattestation_key = "/etc/rhi-trial/bootstrap.key"\\n' "$vm" >> /etc/rhi-trial/worker.toml
printf '{{"features": {{"containerd-snapshotter": false}}}}\\n' > /etc/docker/daemon.json
nvidia-ctk runtime configure --runtime=docker
systemctl restart docker
systemd-run --unit=rhi-trial-worker --property=RuntimeMaxSec={seconds} --property=KillMode=control-group \\
  --working-directory="$root/bundle/repo" --setenv=PYTHONPATH=src:services/common \\
  "$root/bundle/runtime/venv/bin/python" -m tools.provider_trials.worker serve --config /etc/rhi-trial/worker.toml --listen {site.worker_address}
"""


def discarded_login_key() -> str:
    """The public half of a key made for one create and never kept: what a cloud-init template
    requires (`ssh_keys`), opening nothing, since the private half is gone when this returns."""
    public = Ed25519PrivateKey.generate().public_key()
    return (
        public.public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()
        + " rhi-trial-discarded"
    )


def _login(cloud_init: bool, login_key: str | None) -> dict[str, Any]:
    if cloud_init:
        if not login_key:
            raise ValueError("a cloud-init template needs the discarded key")
        return {"ssh_keys": {"ssh_key": [login_key]}}
    return {"create_password": "no"}


def create_body(
    plan: plans.Plan, site: Site, *, fixture: bool, cloud_init: bool = False, login_key: str | None = None
) -> dict[str, Any]:
    title, disk = names(plan.attempt)
    template, size = (site.fixture_template, upcloud.BOOT_MIN_GIB) if fixture else (upcloud.GPU_TEMPLATE, site.boot_disk_gib)
    server: dict[str, Any] = {
        "zone": plan.site,
        "title": title,
        "hostname": title,
        "plan": plan.shape,
        "metadata": "yes",
        "labels": {"label": [{"key": LABEL_KEY, "value": plan.attempt}]},
        "storage_devices": {
            "storage_device": [
                {"action": "clone", "storage": template, "title": disk, "size": size, "tier": upcloud.BOOT_TIER}
            ]
        },
        "networking": {
            "interfaces": {
                "interface": [
                    {"index": 1, "type": "utility", "ip_addresses": {"ip_address": [{"family": "IPv4"}]}},
                    {
                        "index": 2,
                        "type": "private",
                        "network": site.network,
                        "ip_addresses": {"ip_address": [{"family": "IPv4", "address": site.worker_address}]},
                        "source_ip_filtering": "yes",
                    },
                ]
            }
        },
        "login_user": _login(cloud_init, login_key),
        "password_delivery": "none",
    }
    if not fixture:
        server["user_data"] = startup_script(plan, site)
    return {"server": server}


def private_body(body: dict[str, Any], site: Site, secrets: Sequence[str] = (), login_key: str | None = None) -> bool:
    """Whether a create's body is private and credential-free: only the utility network and the
    site's private network at its static, private address; no public or floating address, no
    password, no SSH key but `login_key` (the discarded one, for a cloud-init template), no backup
    rule, metadata on, and none of `secrets` anywhere in it."""
    server = body.get("server") if set(body) == {"server"} else None
    if not isinstance(server, dict):
        return False
    networking = server.get("networking")
    interfaces = _nested(networking, "interfaces", "interface") if isinstance(networking, dict) else []
    types = sorted(str(i.get("type")) for i in interfaces if isinstance(i, dict))
    private = [i for i in interfaces if isinstance(i, dict) and i.get("type") == "private"]
    addresses = [a for i in interfaces if isinstance(i, dict) for a in _nested(i, "ip_addresses", "ip_address")]
    statics = [
        a.get("address") for i in private for a in _nested(i, "ip_addresses", "ip_address") if isinstance(a, dict)
    ]
    login = server.get("login_user")
    logins = [{"create_password": "no"}] + ([{"ssh_keys": {"ssh_key": [login_key]}}] if login_key else [])
    allowed = {
        "zone",
        "title",
        "hostname",
        "plan",
        "metadata",
        "labels",
        "storage_devices",
        "networking",
        "login_user",
        "password_delivery",
        "user_data",
    }
    text = json.dumps(body)
    return (
        set(server) <= allowed
        and types == ["private", "utility"]
        and all(i.get("network") == site.network for i in private)
        and statics == [site.worker_address]
        and not any(isinstance(a, dict) and (a.get("floating") not in (None, "no")) for a in addresses)
        and login in logins
        and server.get("password_delivery") == "none"
        and server.get("metadata") == "yes"
        and not any(s and s in text for s in secrets)
    )


# The rehearsal: proven from the mailbox, signed by the approved cleanup key.


def _fail() -> Refused:
    return _refuse(Code.REHEARSAL_UNPROVEN, Field.REHEARSAL)


def prove_rehearsal(plan: plans.Plan, site: Site, now: datetime, api: Api, cleanup_key: str | None) -> str:
    """Refuse (`rehearsal-unproven`) unless the cleanup role's signed messages show the
    rehearsal's fixture existed and its independent expiry deleted it, recently and in this
    scope, and UpCloud no longer has it. The cleanup role is the rehearsal channel's, which must
    be `cleanup_key` when one is given: the cleanup authority approved for the attempt that relies
    on it. The rehearsal's cleanup key, once proven."""
    try:
        assert site.channels is not None
        config = channels.load_config(site.channels / f"{site.rehearsal_attempt}.toml")
        if (config.role, config.attempt, config.generation) != (
            channels.CONTROLLER,
            site.rehearsal_attempt,
            GENERATION,
        ):
            raise _fail()
        signer = config.peers.get(channels.CLEANUP)
        if not isinstance(signer, str) or (cleanup_key is not None and signer != cleanup_key):
            raise _fail()  # another cleanup authority: its own rehearsal, or none
        wsl = config.open()
        arms = wsl.sent("arm")
        if len(arms) != 1:
            raise _fail()
        auth = expiry.Authorization.from_envelope(arms[0])
        if auth.scope != plan.scope or not now - REHEARSAL_MAX_AGE <= auth.issued_at or auth.deadline > now:
            raise _fail()
        found = [e for e in wsl.receive(channels.CLEANUP) if e.body.get("nonce") == auth.nonce]
        # The helper rehearsed with what its cleaner applied then (`coverage`: the cleanup member
        # among it). Another member, network, protected set or path since has rehearsed nothing.
        if wsl.gap(channels.CLEANUP) or {e.body.get("coverage") for e in found if e.kind == "armed"} != {coverage(site)}:
            raise _fail()
        operations = [e.body.get("status") for e in found if e.kind == "bind-operation"]
        vms = {e.body.get("vm") for e in found if e.kind == "bind-vm"}
        results = [e.body for e in found if e.kind == "reconciled"]
        if not operations or operations[-1] != OperationStatus.SUCCEEDED or len(vms) != 1 or not results:
            raise _fail()
        (vm,), last = tuple(vms), results[-1]
        # The result carries what the cleaner applied as it sent the deletes (the member among
        # it): an `armed` under one member and a deletion under another is no rehearsal of either.
        expired = (last.get("result"), last.get("cause"), last.get("coverage")) == ("clean", "deadline", coverage(site))
        if not isinstance(vm, str) or not UUID.fullmatch(vm) or not expired or vm not in (last.get("retired") or []):
            raise _fail()
        status, _ = api.call("GET", f"/server/{vm}")
        if status != 404:
            raise _fail()
        return signer
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        AssertionError,
        expiry.Refusal,
        channels.MailboxError,
        Unanswered,
    ):
        raise _fail() from None


# The hooks.


class Trial:
    """What every hook shares: the plan, the site file once read, the attempt's channel, and what
    the preflight established for the create: the launch token it checked, the baseline, the
    selected plan and the template's type."""

    def __init__(self, plan: plans.Plan, site: Site | None = None) -> None:
        self.plan = plan
        self._site = site  # read from `site_path()` when first needed, unless given
        self._channel: channels.Channel | None = None
        self.plan_details: dict[str, Any] | None = None  # the selected plan, as the probe read it
        self.launch: Api | None = None  # the launch token the preflight verified
        self.baseline: dict[str, list[str]] | None = None
        self.cloud_init: bool | None = None
        self.proof: controller.ExpiryProof | None = None  # the guard's, once the helper's coverage matched

    @property
    def disk_gib(self) -> int:
        """The boot disk's size the create asks for."""
        return upcloud.BOOT_MIN_GIB if self.fixture else self.site.boot_disk_gib

    @property
    def site(self) -> Site:
        if self._site is None:
            self._site = load_site(site_path())
        return self._site

    @property
    def fixture(self) -> bool:
        return self.plan.attempt == self.site.rehearsal_attempt

    @property
    def records(self) -> Records:
        return Records(self.site.state / RECORDS)

    def channel_config(self) -> channels.SiteConfig:
        site = self.site
        if site.role != "controller" or site.channels is None:
            raise _refuse(Code.TRIAL_UNAVAILABLE, Field.SITE)
        config = channels.load_config(site.channels / f"{self.plan.attempt}.toml")
        if (config.role, config.attempt, config.generation) != (channels.CONTROLLER, self.plan.attempt, GENERATION):
            raise _refuse(Code.SITE_CONFIG_INVALID, Field.SITE)
        return config

    def channel(self) -> channels.Channel:
        if self._channel is None:
            self._channel = self.channel_config().open()
        return self._channel

    def approval(self) -> Approval:
        assert self.site.approval is not None
        return Approval.load(self.site.approval)

    def approved(self, now: datetime, until: datetime) -> Diagnostic | None:
        """Why the owner's authorization does not cover the attempt from `now` to `until`, if it does not."""
        approval = self.approval()
        if not approval.setup_covers(self.plan, now, until) or (
            self.fixture and plans.exceeds(self.plan, approval.setup_ceiling_usd)
        ):
            return Diagnostic(Code.SETUP_UNAUTHORIZED, Field.APPROVAL)
        if not self.fixture and not approval.scope_covers(
            self.plan, self.site, self.channel_config().peers, now, until
        ):
            return Diagnostic(Code.SCOPE_UNAPPROVED, Field.APPROVAL)
        return None


def baseline(api: Api) -> dict[str, list[str]]:
    """Every server, storage and backup `api`'s member sees now, by identifier: the whole of it,
    or `Unanswered`."""
    status, data = api.call("GET", "/server", query={"limit": SERVER_PAGE, "offset": 0})
    if status != 200:
        raise Unanswered
    servers = _list(data, "servers", "server")
    storages = []
    for path in ("/storage/private", "/storage/backup"):
        status, data = api.call("GET", path)
        if status != 200:
            raise Unanswered
        storages += _list(data, "storages", "storage")
    if len(servers) >= SERVER_PAGE:
        raise Unanswered  # more than one page: not a whole inventory
    found = [s.get("uuid") for s in (*servers, *storages)]
    if not all(isinstance(u, str) and UUID.fullmatch(u) for u in found):
        raise Unanswered
    return {"servers": sorted(str(s["uuid"]) for s in servers), "storages": sorted({str(s["uuid"]) for s in storages})}


def demonstrate(trial: Trial, api: Api) -> tuple[int, int]:
    """The constrained cleaner's scope, shown live and without a write (`api` is made dry): it
    sees each helper server and refuses it at the point of deletion, it cannot see any protected
    server, and it finds nothing under the attempt's label. The helpers and protected servers it
    refused; `cleaner-unproven guard` otherwise."""
    plan, site = trial.plan, trial.site
    dry = Api(api.credential_file, dry=True)
    dry._token = api._token
    cleaner = Cleaner(trial, api=dry, record={"baseline": None, "uuid": None, "disk": None})
    try:
        if cleaner.list_owned(plan.attempt) != () or not site.helpers:
            raise NotOwned
        for uuid in sorted(site.helpers):
            found = cleaner.lookup(uuid)
            if found is None or found.scope != UNVERIFIED:
                raise NotOwned  # a helper it cannot see shows nothing of the identity's reach
            try:
                cleaner.delete(Resource(uuid, plan.scope, plan.attempt))
            except NotOwned:
                continue
            raise NotOwned  # it did not refuse
        for uuid in sorted(site.protected):
            try:
                if cleaner.lookup(uuid) is not None:
                    raise NotOwned
            except AccessExpired:
                continue
    except (NotOwned, NotDeleted, ScopeChanged, AccessExpired, Unanswered):
        raise _refuse(Code.CLEANER_UNPROVEN, Field.GUARD) from None
    if dry.writes:
        raise _refuse(Code.CLEANER_UNPROVEN, Field.GUARD)
    return len(site.helpers), len(site.protected)


class SiteCheck:
    def __init__(self, trial: Trial) -> None:
        self.t = trial

    def probe(self) -> SiteReport:
        t, plan = self.t, self.t.plan
        site = t.site
        if site.role != "controller" or plan.launch_credential_file == plan.cleanup_credential_file:
            raise _refuse(Code.TRIAL_UNAVAILABLE, Field.SITE)
        # UpCloud's members reach the whole workspace: the cleanup path is the constrained cleaner in
        # front of a broad identity, demonstrated live below. No declaration stands in for it.
        if (site.path.identity, site.path.constrained_interface) != (expiry.IdentityScope.BROAD, True) or (
            not site.path.supported
        ):
            raise _refuse(Code.CLEANER_UNPROVEN, Field.GUARD)
        now = CLOCK.now()
        refused = t.approved(now, now)
        if refused is not None:
            raise Refused(refused.code, refused.field)
        if t.records.read(plan.attempt) is not None:
            raise _refuse(Code.ATTEMPT_REUSED, Field.TRIAL)
        launch, cleanup = Api(plan.launch_credential_file), Api(plan.cleanup_credential_file)
        launch.token()  # read once: the create goes out with this one
        if t.fixture:
            self._fixture_preflight(launch)
        else:
            self._preflight(launch)
        try:
            t.cloud_init = self._template(launch, site.fixture_template if t.fixture else upcloud.GPU_TEMPLATE)
            seen = self._scope(launch, cleanup)
            t.baseline = baseline(cleanup)
        except Unanswered:
            raise _refuse(Code.API_UNAVAILABLE, Field.SCOPE) from None
        # Whatever either member sees besides the helpers is foreign: the scope is the union.
        foreign = len((seen | set(t.baseline["servers"])) - site.helpers)
        demonstrate(t, cleanup)
        if not t.fixture:
            prove_rehearsal(plan, site, now, cleanup, t.channel_config().peers.get(channels.CLEANUP))
        t.launch = launch
        price = plan.unit_price_usd_per_hour
        return SiteReport(
            plan.scope,
            plan.site,
            plan.shape,
            price,
            BILLING_INCREMENT_S,
            True,
            foreign,
            frozenset({INSTANCE_CHARGE, "storage", "network"}),
        )

    def _preflight(self, launch: Api) -> None:
        """The read-only probe's preflight and quota, fresh, with the launch token, for the boot
        disk actually requested; and the price the owner recorded, unchanged."""
        plan, site = self.t.plan, self.t.site
        profile = profiles.Profile(
            Provider.UPCLOUD,
            plan.scope,
            plan.site,
            plan.shape,
            plan.image_digest,
            plan.model_revision,
            plan.launch_credential_file,
            plan.max_duration_minutes,
            plan.unit_price_usd_per_hour,
            plan.spend_ceiling_usd,
        )
        session = upcloud.Session(launch.token(), time.monotonic() + upcloud.DEADLINE_S)
        probe = upcloud.Probe(profile, session)
        try:
            outcomes = [probe.preflight()]
            minimum = probe.needs.get(f"storage_{upcloud.BOOT_TIER}", (None, Field.STORAGE, Field.IMAGE))[0]
            if minimum is None or site.boot_disk_gib < minimum:
                raise _refuse(Code.OPTION_UNSUPPORTED, Field.STORAGE)  # smaller than the template
            for key in (f"storage_{upcloud.BOOT_TIER}", "storage_total"):
                probe.needs[key] = (site.boot_disk_gib, *probe.needs[key][1:])
            outcomes.append(probe.quota())
        except upcloud.Stop as stop:
            raise Refused(stop.diagnostic.code, stop.diagnostic.field) from None
        except (KeyError, TypeError, AttributeError):
            raise _refuse(Code.RESPONSE_UNUSABLE, Field.PROBE) from None
        errors = [d for d in probe.diagnostics if d.severity == Severity.ERROR]
        if any(o != Outcome.PASSED for o in outcomes) or errors:
            first = errors[0] if errors else Diagnostic(Code.SITE_UNVERIFIED, Field.SITE)
            raise Refused(first.code, first.field)
        rate = probe.costs.get("plan_hourly_rate")
        if rate is None:
            raise _refuse(Code.PRICE_UNREPORTED, Field.PRICE)
        if rate != site.price_list_rate:
            raise _refuse(Code.PLAN_CHANGED, Field.PRICE)  # not the rate the owner approved
        self.t.plan_details = probe.plans.get(plan.shape)

    def _fixture_preflight(self, launch: Api) -> None:
        """The rehearsal's: the launch token's account is the scope and the plan is a CPU plan."""
        plan = self.t.plan
        try:
            status, data = launch.call("GET", "/account")
            if status in (401, 403):
                raise _refuse(Code.ACCESS_DENIED, Field.ACCOUNT)
            if status != 200 or not isinstance(data, dict) or data.get("account", {}).get("username") != plan.scope:
                raise _refuse(Code.WRONG_SCOPE, Field.SCOPE)
            status, data = launch.call("GET", "/plan")
            offered = {p.get("name"): p for p in _list(data, "plans", "plan")} if status == 200 else {}
        except Unanswered:
            raise _refuse(Code.API_UNAVAILABLE, Field.PLAN) from None
        details = offered.get(plan.shape)
        if (
            details is None
            or upcloud._count(details.get("gpu_amount", 0)) not in (0, None)
            or details.get("family") == "gpu"
        ):
            raise _refuse(Code.SHAPE_UNSUPPORTED, Field.SHAPE)
        self.t.plan_details = details

    def _template(self, launch: Api, uuid: str) -> bool:
        """Whether the template is a cloud-init one: an online template of a type this module
        knows how to start without a login, or `option-unsupported image`."""
        status, data = launch.call("GET", f"/storage/{uuid}")
        storage = data.get("storage") if status == 200 and isinstance(data, dict) else None
        if not isinstance(storage, dict) or (storage.get("uuid"), storage.get("type"), storage.get("state")) != (
            uuid,
            "template",
            "online",
        ):
            raise _refuse(Code.OPTION_UNSUPPORTED, Field.IMAGE)
        if storage.get("template_type") not in TEMPLATE_TYPES:
            raise _refuse(Code.OPTION_UNSUPPORTED, Field.IMAGE)
        return storage["template_type"] == "cloud-init"

    def _scope(self, launch: Api, cleanup: Api) -> set[str]:
        """The configured scope, read only: the private network, a separate cleanup member, no
        protected resource visible to either token, and nothing of the attempt already there.
        The servers the launch member sees."""
        plan, site = self.t.plan, self.t.site
        title, _ = names(plan.attempt)
        status, data = launch.call("GET", f"/network/{site.network}")
        network = data.get("network") if status == 200 and isinstance(data, dict) else None
        if not isinstance(network, dict) or (network.get("type"), network.get("zone")) != ("private", plan.site):
            raise _refuse(Code.OPTION_UNSUPPORTED, Field.NETWORK)
        status, data = cleanup.call("GET", "/account")
        account = data.get("account", {}).get("username") if status == 200 and isinstance(data, dict) else None
        if status in (401, 403):
            raise _refuse(Code.ACCESS_DENIED, Field.ACCOUNT)
        if account != site.cleanup_account or account == plan.scope:
            raise _refuse(Code.SCOPE_UNSAFE, Field.SCOPE)
        for uuid in sorted(site.protected):
            for api in (launch, cleanup):
                status, _ = api.call("GET", f"/server/{uuid}")
                if status not in (403, 404):
                    raise _refuse(Code.SCOPE_UNSAFE, Field.SCOPE)
        status, data = launch.call("GET", "/server", query={"limit": SERVER_PAGE, "offset": 0})
        if status != 200:
            raise Unanswered
        servers = _list(data, "servers", "server")
        if len(servers) >= SERVER_PAGE:
            raise _refuse(Code.SCOPE_UNSAFE, Field.INVENTORY)  # more than one page: the scope is no isolated one
        if any(
            (LABEL_KEY, plan.attempt) in _labels(s) or title in (s.get("hostname"), s.get("title")) for s in servers
        ):
            raise _refuse(Code.ATTEMPT_REUSED, Field.TRIAL)
        return {str(s.get("uuid")) for s in servers}


class Launcher:
    def __init__(self, trial: Trial) -> None:
        self.t = trial

    def create(self, request: CreateRequest) -> Resource:
        t, plan = self.t, self.t.plan
        site = t.site
        if (request.attempt, request.scope, request.site, request.shape) != (
            plan.attempt,
            plan.scope,
            plan.site,
            plan.shape,
        ):
            raise Unsent([Diagnostic(Code.PLAN_CHANGED, Field.PLAN)])
        details = t.plan_details
        selected = details is not None and (
            details.get("family") != "gpu" and not details.get("gpu_amount")
            if t.fixture
            else upcloud._full_single_card(details)
        )
        launch, base = t.launch, t.baseline
        if not selected or launch is None or base is None or t.cloud_init is None:
            raise Unsent(
                [
                    Diagnostic(
                        Code.SHAPE_UNSUPPORTED if not selected else Code.SITE_UNVERIFIED,
                        Field.SHAPE if not selected else Field.SITE,
                    )
                ]
            )
        login_key = discarded_login_key() if t.cloud_init else None
        body = create_body(plan, site, fixture=t.fixture, cloud_init=t.cloud_init, login_key=login_key)
        try:
            if not private_body(body, site, (launch.token(), Api(plan.cleanup_credential_file).token()), login_key):
                raise _refuse(Code.PUBLIC_EXPOSURE, Field.WORKER)
            refused = t.approved(CLOCK.now(), request.deadline)
        except Refused as refusal:
            raise Unsent([refusal.diagnostic]) from None
        if refused is not None:
            raise Unsent([refused])
        if not t.records.begin(plan.attempt, CLOCK.now(), base):
            raise Unsent([Diagnostic(Code.ATTEMPT_REUSED, Field.TRIAL)])
        # The record is durable, exclusively: no process ever sends a second create of the attempt.
        # Writing it may have been suspended, so the last acts before the send are the clock and
        # the owner's authorization as they stand now. Whatever fails here sent nothing.
        now = CLOCK.now()
        try:
            refused = t.approved(now, request.deadline)
        except Refused as refusal:
            refused = refusal.diagnostic
        if refused is None and now >= request.deadline:
            refused = Diagnostic(Code.DEADLINE_REACHED, Field.PLAN)
        if refused is None:  # the guard's evidence, as fresh as the controller requires at dispatch
            stale = controller.proof_checks(plan, t.proof, now, request.deadline) if t.proof else None
            if stale is None or stale:
                refused = stale[0] if stale else Diagnostic(Code.GUARD_STALE, Field.GUARD)
        if refused is not None:
            t.records.update(plan.attempt, status="unsent")
            raise Unsent([refused])
        timeout = min(CREATE_TIMEOUT_S, (request.deadline - now).total_seconds())
        try:
            status, data = launch.call("POST", "/server", body=body, timeout=timeout)
        except Unanswered:
            raise TimeoutError from None  # a lost reply: the record says it was sent
        server = data.get("server") if isinstance(data, dict) else None
        uuid = server.get("uuid") if isinstance(server, dict) else None
        if status in (200, 201, 202) and isinstance(uuid, str) and UUID.fullmatch(uuid):
            assert isinstance(server, dict)
            devices = _nested(server, "storage_devices", "storage_device")
            disks = [d.get("storage") for d in devices if isinstance(d, dict)]
            disk = (
                disks[0]
                if len(devices) == len(disks) == 1
                and isinstance(disks[0], str)
                and UUID.fullmatch(disks[0])
                and disks[0] not in base["storages"]
                else None
            )
            t.records.update(plan.attempt, uuid=uuid, disk=disk, status="succeeded")
            return Resource(uuid, plan.scope, plan.attempt)
        if 400 <= status < 500 and status != 408:  # UpCloud refused it: nothing was made
            t.records.update(plan.attempt, status="rejected")
            raise Rejected
        raise TimeoutError  # an answer that does not say what happened is a lost reply


class Cleaner:
    """The provider-side list, lookup and conditional delete, with the cleanup token alone: the
    constrained interface in front of that broad identity."""

    def __init__(self, trial: Trial, *, api: Api | None = None, record: dict[str, Any] | None = None) -> None:
        self.t = trial
        self.anchor: datetime | None = None  # the held authorization's issue time, on the helper
        self._api = api
        self._fixed = record  # a demonstration's record, never written

    @property
    def api(self) -> Api:
        if self._api is None:
            self._api = Api(self.t.plan.cleanup_credential_file)
        return self._api

    def authorize(self, issued_at: datetime) -> None:
        self.anchor = issued_at

    def coverage(self) -> str:
        """What this cleaner applies to the attempt (`coverage`), for the reconciler's `armed`:
        said only by a helper's cleaner that holds the authorization and its own baseline for the
        attempt. Without that baseline it could prove nothing the attempt's, and so delete
        nothing: any other site file (WSL's own, copied to the helper) is refused
        (`cleaner-unproven guard`), no `armed` is sent, and nothing is created."""
        site, anchor = self.t.site, self.anchor
        if site.role != "helper" or anchor is None:
            raise _refuse(Code.CLEANER_UNPROVEN, Field.GUARD)
        try:
            record = self._record() or {}
        except ScopeChanged:  # this host's record of the attempt was made under another coverage
            raise _refuse(Code.CLEANER_UNPROVEN, Field.GUARD) from None
        if not isinstance(record.get("baseline"), dict) or record.get("issued_at") != anchor.isoformat():
            raise _refuse(Code.CLEANER_UNPROVEN, Field.GUARD)
        return coverage(site)

    # The attempt's record: the baseline and the identity established, on this host.

    def _record(self) -> dict[str, Any] | None:
        if self._fixed is not None:
            return self._fixed
        site, attempt = self.t.site, self.t.plan.attempt
        record = self.t.records.read(attempt)
        if site.role != "helper":
            return record
        if record is None and self.anchor is not None:
            # The first enumeration for the authorization held, before `armed`: the baseline, kept
            # with what this cleaner applies to the attempt.
            record = self.t.records.establish(attempt, self.anchor, baseline(self.api), coverage(site))
        if record is not None and record.get("coverage") != coverage(site):
            # The site file changed under the attempt (another cleanup member, network, protected
            # set or path, after a restart): this cleaner is not the one that said `armed`, and it
            # proves, binds and deletes nothing of the attempt.
            raise ScopeChanged
        return record

    def _keep(self, **fields: Any) -> None:
        if self._fixed is None:
            self.t.records.update(self.t.plan.attempt, **fields)

    def _get(self, path: str, query: dict[str, str | int] | None = None) -> tuple[int, Any]:
        try:
            status, data = self.api.call("GET", path, query=query)
        except Refused:
            raise AccessExpired from None
        if status in (401, 403):
            raise AccessExpired
        if status not in (200, 404):
            raise Unanswered
        return status, data

    def _send(self, method: str, path: str, body: object = None, query: dict[str, str | int] | None = None) -> int:
        try:
            status, _ = self.api.call(method, path, body=body, query=query)
        except Refused:
            raise AccessExpired from None
        if status in (401, 403):
            raise AccessExpired
        return status

    def _details(self, uuid: str) -> dict[str, Any] | None:
        status, data = self._get(f"/server/{uuid}")
        if status == 404:
            return None
        server = data.get("server") if isinstance(data, dict) else None
        if not isinstance(server, dict) or server.get("uuid") != uuid:
            raise Unanswered
        return server

    def _storage(self, uuid: str) -> dict[str, Any] | None:
        """A storage as UpCloud describes it now; None when it has none of that identifier."""
        status, data = self._get(f"/storage/{uuid}")
        if status == 404:
            return None
        storage = data.get("storage") if isinstance(data, dict) else None
        if not isinstance(storage, dict) or storage.get("uuid") != uuid:
            raise Unanswered
        return storage

    def _made(self, record: dict[str, Any]) -> dict[str, str]:
        """Every storage and backup this host ever saw that is not in the baseline, by identifier,
        with the origin of a backup (empty for a disk): what the record held, and what UpCloud
        lists now, kept before it is used. One seen once stays, whatever becomes of it: a disk
        that disappears explains nothing of the one that took its place. A look that fails part
        way (one listing answered, the next did not) still keeps what it saw before it raises:
        the answer that did come is evidence the next look may no longer find."""
        base = record["baseline"]["storages"]
        made = {str(k): str(v) for k, v in (record.get("made") or {}).items()}
        try:
            for path in ("/storage/private", "/storage/backup"):
                status, data = self._get(path)
                if status != 200:
                    raise Unanswered
                for storage in _list(data, "storages", "storage"):
                    uuid, origin = storage.get("uuid"), storage.get("origin")
                    if not isinstance(uuid, str) or not UUID.fullmatch(uuid):
                        raise Unanswered
                    if uuid not in base and uuid not in made:
                        made[uuid] = origin if storage.get("type") == "backup" and isinstance(origin, str) else ""
        finally:
            if made != record.get("made"):
                self._keep(made=made)
        return made

    def _proof(self, server: dict[str, Any], record: dict[str, Any], made: dict[str, str]) -> str | None:
        """The independent proof for a server no reply named, or of the disk of one a reply
        named: the attempt's zone, plan and names; made after the baseline; not a protected or
        helper resource; private interfaces only; and one disk, attached to it alone, titled
        after the attempt and of the size asked for, that is the only storage ever seen since the
        baseline (`made`) besides its own backups. That disk's identifier, or None."""
        plan, site = self.t.plan, self.t.site
        title, disk_title = names(plan.attempt)
        base = record.get("baseline")
        uuid = server.get("uuid")
        if not isinstance(base, dict) or not isinstance(uuid, str):
            return None
        fields = (server.get("zone"), server.get("plan"), server.get("hostname"), server.get("title"))
        if fields != (plan.site, plan.shape, title, title) or uuid in {
            *site.protected,
            *site.helpers,
            *base["servers"],
        }:
            return None
        try:
            if any(i.get("type") not in ("utility", "private") for i in _interfaces(server)):
                return None
            devices = _strict(server, "storage_devices", "storage_device")
            if len(devices) != 1 or not isinstance(devices[0], dict) or not isinstance(devices[0].get("storage"), str):
                return None
            disk = devices[0]["storage"]
            if not UUID.fullmatch(disk) or disk in base["storages"]:
                return None
            storage = self._storage(disk)
            if (
                storage is None
                or (storage.get("title"), storage.get("size")) != (disk_title, self.t.disk_gib)
                or _strict(storage, "servers", "server") != [uuid]
            ):
                return None
        except Unanswered:
            return None
        # The create made one disk, and nothing else makes a storage in the scope after the
        # baseline. A title and a size can be given to any disk, so they prove nothing alone: any
        # other storage seen since the baseline, whatever it is called now, attached or not, and
        # still there or not, leaves which one the create made unknown, and so the attached one
        # unproven, for good. Only a backup of this very disk is explained.
        if disk not in made or any(uuid != disk and origin != disk for uuid, origin in made.items()):
            return None
        return disk

    def _identity(self) -> tuple[str | None, str | None]:
        """The attempt's server and disk: as established before, kept for good, or proven now
        from the labelled servers and kept. Two servers that each pass the proof are an incident
        (`ScopeChanged`)."""
        return self._established()[:2]

    def _established(self) -> tuple[str | None, str | None, list[dict[str, Any]] | None]:
        """`_identity`, and the labelled servers when this look read them. Until the identity is
        established, every look reads the storages first (`_made`), before the member and the
        servers: whichever later read fails, what was seen of the storages is already kept."""
        record = self._record()
        if record is None:
            return None, None, None
        named, disk = record.get("uuid"), record.get("disk")
        if (named is not None and disk is not None) or record.get("baseline") is None:
            return named, disk, None
        made = self._made(record)
        listed = self._candidates()
        proven = [
            (s["uuid"], d)
            for s in listed
            if (named is None or s.get("uuid") == named) and (d := self._proof(s, record, made))
        ]
        if len(proven) > 1:
            raise ScopeChanged
        if proven:
            named, disk = proven[0]
            self._keep(uuid=named, disk=disk, **({"status": "succeeded"} if record.get("status") == "sent" else {}))
        return named, disk, listed

    def _member(self) -> None:
        """The token this cleaner sends with is the site file's cleanup member's, as UpCloud says
        now; `ScopeChanged` for any other member, whatever it could do."""
        status, data = self._get("/account")
        account = data.get("account") if status == 200 and isinstance(data, dict) else None
        if not isinstance(account, dict):
            raise Unanswered
        if account.get("username") != self.t.site.cleanup_account:
            raise ScopeChanged

    def _candidates(self) -> list[dict[str, Any]]:
        plan = self.t.plan
        self._member()
        status, data = self._get("/server", {"label": f"{LABEL_KEY}={plan.attempt}"})
        if status != 200:
            raise Unanswered
        found = []
        for listed in _list(data, "servers", "server"):
            details = self._details(str(listed.get("uuid")))
            if details is not None:
                found.append(details)
        return found

    def operation(self, attempt: str) -> CreateRecord:
        record = self._record()
        if record is not None and record.get("status") == "rejected":
            return CreateRecord(OperationStatus.REJECTED)
        named, _ = self._identity()
        return CreateRecord(OperationStatus.SUCCEEDED, named) if named else CreateRecord(OperationStatus.UNKNOWN)

    def _storages(self, server: str | None, disk: str | None) -> list[str]:
        """What of the attempt's storage is billed on its own: its disk, once detached from its
        server, and every backup whose origin is that disk."""
        if disk is None:
            return []
        found = []
        storage = self._storage(disk)
        if storage is not None and _strict(storage, "servers", "server") != [server]:
            found.append(disk)
        status, data = self._get("/storage/backup")
        if status != 200:
            raise Unanswered
        found += [
            str(b["uuid"])
            for b in _list(data, "storages", "storage")
            if b.get("origin") == disk and isinstance(b.get("uuid"), str)
        ]
        return found

    def list_owned(self, attempt: str) -> tuple[Resource, ...]:
        plan = self.t.plan
        named, disk, candidates = self._established()
        if candidates is None:
            candidates = self._candidates()
        servers = [
            Resource(s["uuid"], plan.scope if s["uuid"] == named else UNVERIFIED, plan.attempt) for s in candidates
        ]
        return (*servers, *(Resource(u, plan.scope, plan.attempt) for u in self._storages(named, disk)))

    def _storage_resource(self, ident: str, disk: str | None) -> Resource | None:
        storage = self._storage(ident)
        if storage is None:
            return None
        mine = ident == disk or (storage.get("type"), storage.get("origin")) == ("backup", disk)
        return Resource(ident, self.t.plan.scope if mine and disk else UNVERIFIED, self.t.plan.attempt)

    def lookup(self, ident: str) -> Resource | None:
        if not UUID.fullmatch(ident):
            return None
        named, disk = self._identity()
        server = self._details(ident)
        if server is not None:
            return Resource(ident, self.t.plan.scope if ident == named else UNVERIFIED, self.t.plan.attempt)
        return self._storage_resource(ident, disk) if disk is not None else None

    def delete(self, resource: Resource) -> None:
        """Returns only once UpCloud accepted the cascading delete of the attempt's server."""
        ident = resource.ident
        named, disk = self._identity()
        server = self._details(ident)
        if server is None:
            raise NotDeleted  # not there: nothing for this call to delete
        if resource.scope != self.t.plan.scope or ident != named:
            raise NotOwned
        self._member()  # before any write: the stop and the delete go out with this very token
        if server.get("state") != "stopped":
            if server.get("state") == "started":
                self._send("POST", f"/server/{ident}/stop", {"stop_server": {"stop_type": "hard", "timeout": "60"}})
                server = self._details(ident)
            waited = 0
            while server is not None and server.get("state") != "stopped" and waited < STOP_WAIT_S:
                CLOCK.sleep(STOP_POLL_S)
                waited += STOP_POLL_S
                server = self._details(ident)
            if server is None or server.get("state") != "stopped":
                raise NotDeleted  # not stopped yet: the next pass asks again, and nothing is deleted
        if disk is None or self._identity()[0] != ident or not self._exclusive(ident, server, disk):
            raise NotOwned
        status = self._send("DELETE", f"/server/{ident}", query={"storages": 1, "backups": "delete"})
        if status not in ACCEPTED:
            raise NotDeleted

    def _exclusive(self, ident: str, server: dict[str, Any], disk: str) -> bool:
        """On what the reply actually carries: its one storage is the attempt's disk, attached to
        this server alone; every backup of it has it as its origin; no public or floating address
        or foreign interface. A block the reply lacks raises `Unanswered`."""
        interfaces = _interfaces(server)
        for interface in interfaces:
            if interface.get("type") not in ("utility", "private"):
                return False
            if interface.get("type") == "private" and interface.get("network") != self.t.site.network:
                return False
        addresses = [
            *_strict(server, "ip_addresses", "ip_address"),
            *(a for i in interfaces for a in _strict(i, "ip_addresses", "ip_address")),
        ]
        if any(
            not isinstance(a, dict) or a.get("access") == "public" or a.get("floating") not in (None, "no")
            for a in addresses
        ):
            return False
        devices = _strict(server, "storage_devices", "storage_device")
        if len(devices) != 1 or not isinstance(devices[0], dict) or devices[0].get("storage") != disk:
            return False  # one disk, the attempt's: anything else attached is unexplained
        storage = self._storage(disk)
        if storage is None or _strict(storage, "servers", "server") != [ident]:
            return False
        for backup in _strict(storage, "backups", "backup"):
            copy = self._storage(backup) if isinstance(backup, str) and UUID.fullmatch(backup) else None
            if copy is None or (copy.get("type"), copy.get("origin")) != ("backup", disk):
                return False
        return True

    def residual(self, attempt: str) -> bool:
        """Whether a disk of the attempt, or a backup of one, is still there; raises if unknown."""
        record = self._record()
        if record is not None and record.get("status") == "rejected":
            return False
        named, disk = self._identity()
        if disk is None:
            raise Unanswered  # the attempt's disk is not known: neither are its backups
        if self._storages(named, disk):
            return True
        _, title = names(self.t.plan.attempt)
        status, data = self._get("/storage/private")
        if status != 200:
            raise Unanswered
        return any(s.get("uuid") == disk or s.get("title") == title for s in _list(data, "storages", "storage"))


class Guard:
    """The independent expiry, through the attempt's channel (`expiry.RemoteGuard`)."""

    def __init__(self, trial: Trial) -> None:
        self.t = trial
        self._guard: expiry.RemoteGuard | None = None

    def _remote(self) -> expiry.RemoteGuard:
        if self._guard is None:
            binding = expiry.Binding.from_plan(self.t.plan, GENERATION)
            self._guard = expiry.RemoteGuard(self.t.channel(), binding, self.t.site.path, CLOCK)
        return self._guard

    def arm(self, attempt: str, generation: int, expires_at: datetime) -> controller.ExpiryProof:
        """The proof, once the cleanup path said `armed` for this authorization with the coverage
        of this host's site file: a helper whose cleaner would apply another network, member,
        protected set or path to the attempt is no guard of it (`expiry.Refusal`)."""
        self.t.proof = None
        proof = self._remote().arm(attempt, generation, expires_at)
        wsl = self.t.channel()
        nonce = wsl.sent("arm")[0].body.get("nonce")
        covered = {
            e.body.get("coverage") for e in wsl.receive(channels.CLEANUP) if e.kind == "armed" and e.body.get("nonce") == nonce
        }
        if covered != {coverage(self.t.site)}:
            raise expiry.Refusal(expiry.Code.UNSUPPORTED)
        self.t.proof = proof
        return proof

    def disarm(self, attempt: str) -> None:
        self._remote().disarm(attempt)


class Worker:
    """The worker channel: the mailbox on WSL, the worker on the private network on the helper."""

    def __init__(self, trial: Trial) -> None:
        self.t = trial
        self._remote: workers.RemoteWorker | None = None

    def _helper(self) -> workers.RemoteWorker:
        site = self.t.site
        if site.relay_state is None or site.bootstrap_key is None:
            raise _refuse(Code.SITE_CONFIG_INVALID, Field.SITE)
        if self._remote is None:
            state = site.relay_state / self.t.plan.attempt
            self._remote = workers.RemoteWorker(
                self._locate, generation=GENERATION, state=state, request=lambda *a: worker_request(*a)
            )
        return self._remote

    def _locate(self, resource: Resource) -> workers.Binding | None:
        """The worker at the static private address, with the key it attests for this VM."""
        site = self.t.site
        assert site.bootstrap_key is not None
        url = f"http://{site.worker_address}:{site.worker_port}"
        status, body = worker_request("GET", f"{url}/ready", None, workers.REQUEST_SECONDS)
        try:
            said = json.loads(body) if status == 200 else None
            if not isinstance(said, dict) or said.get("vm") != resource.ident or not isinstance(said.get("key"), str):
                return None
            secret = workers.read_secret(site.bootstrap_key)
            expected = workers.attestation(
                secret, attempt=self.t.plan.attempt, generation=GENERATION, vm=resource.ident, key=said["key"]
            )
            if not hmac.compare_digest(str(said.get("attestation")), expected):
                return None
            return workers.Binding(url, channels.load_public(said["key"]))
        except (OSError, ValueError, TypeError):
            return None

    def _bound(self, resource: Resource) -> bool:
        """The cleanup role bound exactly this VM, and the relay says its attested worker answered
        ready and took the check: the VM's inventory alone proves an allocation, not a worker."""
        wsl = self.t.channel()
        arms = wsl.sent("arm")
        if len(arms) != 1:
            return False
        nonce = arms[0].body.get("nonce")
        site, relay = wsl.receive(channels.CLEANUP), wsl.receive(channels.RELAY)
        vms = {e.body.get("vm") for e in site if e.kind == "bind-vm" and e.body.get("nonce") == nonce}
        ready = {e.body.get("vm") for e in relay if e.kind == "ready" and e.body.get("nonce") == nonce}
        return not wsl.gap(channels.CLEANUP) and not wsl.gap(channels.RELAY) and vms == {resource.ident} == ready

    def ready(self, resource: Resource) -> bool:
        if self.t.site.role == "helper":
            return self._helper().ready(resource)
        return self._bound(resource)

    def check(self, resource: Resource, deadline: datetime) -> None:
        if self.t.site.role == "helper":
            self._helper().check(resource, deadline)
        # On WSL nothing is sent: the relay starts the check once the cleanup role bound the VM.

    def result(self, resource: Resource) -> CheckResult | None:
        if self.t.site.role == "helper":
            return self._helper().result(resource)
        certificate = channels.certify(self.t.channel())
        if certificate is None or certificate.vm != resource.ident:
            return None
        said = "passed" if certificate.passed else "failed"
        step = f" step {certificate.step}" if certificate.step else ""  # the worker's fixed step code
        return CheckResult(certificate.passed, f"certified check {said}{step} cleanup {certificate.reconciled}")


def hooks(plan: plans.Plan, site: object = None) -> Hooks:
    """The plan's hooks. Nothing is read yet: each reads the site file when first used. A helper
    (the reconciler, the relay) also passes its channel configuration (`site`), which this module
    does not need: the host's own site file says which role it has."""
    del site
    trial = Trial(plan)
    return Hooks(SiteCheck(trial), Guard(trial), Launcher(trial), Worker(trial), Cleaner(trial), WRITES, 0)


# The owner's commands.

USAGE = "usage: python -m tools.provider_trials.upcloud_trial {digest | cleaner --plan PLAN | rehearsal --plan PLAN | inventory --plan PLAN}"


def inventory(api: Api, site: Site) -> tuple[int, int, int]:
    """What the cleanup member sees of every trial, as counts of servers, disks and backups. A
    trial's is what is labelled or titled as one; what this host's records name, whatever it is
    called now and whatever it is attached to, a helper included (an attempt's server and disk,
    and every storage seen since its baseline); and what was made since the baseline of any
    recorded attempt, besides the helpers, the fixture's template and the disks attached to the
    helpers that no record names: the scope holds nothing else. A backup is a trial's with its
    origin, or when its origin is gone. Only once the token is shown to be the configured cleanup
    member, in the trial workspace (it sees each helper server); `scope-unsafe` otherwise. Records it cannot
    read are an unknown inventory (`Unanswered`), never an empty one."""
    status, data = api.call("GET", "/account")
    account = data.get("account", {}).get("username") if status == 200 and isinstance(data, dict) else None
    if status != 200 or account != site.cleanup_account:
        raise _refuse(Code.SCOPE_UNSAFE, Field.ACCOUNT)
    status, data = api.call("GET", "/server", query={"limit": SERVER_PAGE, "offset": 0})
    servers = _list(data, "servers", "server") if status == 200 else None
    status, data = api.call("GET", "/storage/private")
    storages = _list(data, "storages", "storage") if status == 200 else None
    status, data = api.call("GET", "/storage/backup")
    backups = _list(data, "storages", "storage") if status == 200 else None
    if servers is None or storages is None or backups is None or len(servers) >= SERVER_PAGE:
        raise Unanswered
    if not site.helpers <= {s.get("uuid") for s in servers}:
        raise _refuse(Code.SCOPE_UNSAFE, Field.INVENTORY)  # not the workspace the site file names
    kept: set[object] = {site.fixture_template}  # the helpers' own disks, and the fixture's template
    for helper in sorted(site.helpers):
        status, data = api.call("GET", f"/server/{helper}")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("server"), dict):
            raise Unanswered
        devices = _nested(data["server"], "storage_devices", "storage_device")
        kept |= {d.get("storage") for d in devices if isinstance(d, dict)}
    try:
        records = Records(site.state / RECORDS).every()
        bases = [r["baseline"] for r in records if r.get("baseline") is not None]
        before = {kind: [set(base[kind]) for base in bases] for kind in ("servers", "storages")}
        named = {r.get("uuid") for r in records} | {r.get("disk") for r in records}
        named |= {uuid for r in records for uuid in (r.get("made") or {})}
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        raise Unanswered from None

    def since(kind: str, uuid: object) -> bool:
        """It was made since a recorded attempt's baseline: an inference, not a record."""
        return any(uuid not in base for base in before[kind])

    labelled = sum(
        s.get("uuid") not in site.helpers
        and (any(k == LABEL_KEY for k, _ in _labels(s)) or s.get("uuid") in named or since("servers", s.get("uuid")))
        for s in servers
    )
    # `kept` only bounds the inference: a helper's own disk, made after some attempt's baseline,
    # is not a trial's. What a record names is a trial's wherever it is attached now.
    disks = {
        s.get("uuid")
        for s in storages
        if s.get("type") != "backup"
        and (
            str(s.get("title", "")).startswith("rhi-trial-")
            or s.get("uuid") in named
            or (s.get("uuid") not in kept and since("storages", s.get("uuid")))
        )
    }
    present = {s.get("uuid") for s in storages}
    # A backup of a trial's disk, or of a disk that is gone, or one the records name: in the
    # isolated scope, each is left over.
    left = sum(
        b.get("origin") in disks
        or b.get("origin") not in present
        or b.get("uuid") in named
        or (b.get("origin") not in kept and since("storages", b.get("uuid")))
        for b in backups
    )
    return labelled, len(disks), left


def _approved_key(site: Site) -> str | None:
    """The cleanup key the owner approved for the GPU attempt, if the approval has a scope yet."""
    if site.approval is None:
        return None
    scope = Approval.load(site.approval).scope
    return None if scope is None else scope["cleanup_key"]


def main(argv: Sequence[str], path: Callable[[], Path] | None = None) -> int:
    where = (path or site_path)()
    match list(argv):
        case ["digest"]:
            try:
                print(f"site {load_site(where).digest}")
            except Refused as refusal:
                print(refusal.diagnostic.render())
                return 1
            return 0
        case [("cleaner" | "rehearsal" | "inventory") as command, "--plan", file]:
            plan, _ = plans.load(Path(file))
            if plan is None:
                print(Diagnostic(Code.PLAN_INVALID, Field.PLAN).render())
                return 2
            api = Api(plan.cleanup_credential_file)
            try:
                site = load_site(where)
                if command == "cleaner":
                    helpers, protected = demonstrate(Trial(plan, site), api)
                    print(f"cleaner refused helpers {helpers} protected {protected} writes 0")
                    return 0
                if command == "rehearsal":
                    approved = _approved_key(site)
                    signer = prove_rehearsal(plan, site, CLOCK.now(), api, approved)
                    print("rehearsal proven" if approved else f"rehearsal proven cleanup_key {signer}")
                    return 0
                servers, disks, backups = inventory(api, site)
            except Refused as refusal:
                print(refusal.diagnostic.render())
                print(f"{command}: failed")
                return 1
            except Unanswered:
                print(Diagnostic(Code.API_UNAVAILABLE, Field.INVENTORY).render())
                return 1
            print(f"inventory servers {servers} disks {disks} backups {backups}")
            return 0 if (servers, disks, backups) == (0, 0, 0) else 1
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        raise SystemExit(main(sys.argv[1:]))
