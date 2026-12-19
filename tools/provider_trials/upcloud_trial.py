"""UpCloud's trial module: the controller's provider interface (`controller.py`) on UpCloud's API
1.3, for one private, on-demand, single-card VM per approved attempt
(docs/design/external-coursework-gpus.md, sections 3.3, 5 and 7; docs/runbooks/provider-trials-upcloud.md).

    uv run --locked python -m tools.provider_trials run upcloud
    uv run --locked python -m tools.provider_trials.upcloud_trial {digest | rehearsal --plan PLAN | inventory --plan PLAN}

**Where its configuration comes from.** `hooks(plan)` builds nothing yet: every hook reads, on
first use, the host's private site file, `upcloud-site.toml` in the operator's state folder
(`example-upcloud-site.toml` beside this file, placeholders only). On WSL its role is
`controller`: it names the folder of the attempts' channel configurations (`<attempt>.toml`,
`channel.py`), the owner's approval file and the private network. On the management host its
role is `helper`: the reconciler (`cleanup.py`) and the relay (`channel.py`) load this module
through the same fixed table and use its cleaner and its worker channel alone. The plan supplies
the attempt, the scope, the zone, the plan name and the two credential files: the launch token
for the probe and the create, the cleanup token for everything else.

**Before the one create** (`SiteProbe.probe`, a read; any failure is a `Refused` with a fixed
code, and nothing is armed):

- the owner's setup authorization is current and covers the plan (the helper, storage, network,
  mailbox and fixture: their cost and lifetime), and, for a GPU attempt, the owner's approval of
  the scope is current, names the plan's scope and zone, and is bound to this site file's digest
  and to the helper's two public keys (`scope-approval-missing`);
- the attempt is single-use: this module has no record of it, and UpCloud holds nothing labelled
  with it or named after it (`attempt-reused`);
- a fresh read-only preflight and quota (`upcloud.Probe`, the probe's own checks): the launch
  token's account is the plan's scope, the plan is the full, non-Spot plan with one RTX PRO 6000,
  the template is online, the allowance and the zone's stock admit one VM now (`no-stock`,
  `quota-exhausted`, ...). The plan's price is the plan's only while the price list still
  reports the rate the owner recorded;
- the configured scope: the private network exists in the zone, the cleanup token is a separate
  member, neither token can see a protected resource (a read that must answer 403 or 404, never a
  write to it), and everything the scope holds besides the helper counts as foreign;
- for a GPU attempt, the independent expiry rehearsal is proven from the mailbox, signed by the
  cleanup role (`rehearsal`): one authorization of the rehearsal attempt in this scope, issued
  within `REHEARSAL_MAX_AGE` and past its deadline; the cleanup path's `armed`, a create it saw
  succeed, exactly one fixture it bound, and its `clean` result due by the deadline (not by a
  cancellation) that names the fixture among what it deleted itself; and UpCloud answers 404 for
  that fixture now. A fixture that vanished some other way, or a create that never made one,
  proves nothing.

The rehearsal itself is a plan whose attempt is the site file's `rehearsal_attempt`: the same
sequence on a CPU plan (the fixture), with no GPU checks, no worker and no rehearsal proof.

**The create** (`Launcher.create`) re-reads the approval as the last act before sending: one
that lapsed while the guard was armed, or lapses before the create's deadline, sends nothing
(`Unsent`: the marker is withdrawn). It then writes this module's private operation record of
the attempt, exclusively, before sending: a second create of the attempt is refused whatever
process asks. It sends exactly one `POST /server` (no retry, no redirect, bounded by the
create's deadline): a private server on the selected plan, titled and named after the attempt,
labelled `rhi-trial-attempt=<attempt>`, with a boot disk cloned from the template and titled
after the attempt, only the utility network and the site's private network with its static
address, no SSH key, no password, metadata on, no backup rule, and a startup script that holds
no credential (`startup_script`): it reads the VM's identity from the metadata service, fetches
the bundle from the helper over the private network, checks the index's digest, and runs
`worker serve` on the private address with the attempt's bootstrap secret, which binds the
worker's key to that VM (`worker.attestation`). A 4xx is UpCloud's refusal (`Rejected`).
Anything else, a timeout included, is a lost reply, never repeated.

**The worker channel.** On WSL the mailbox is the channel: `ready` is the cleanup role's binding
of exactly this VM, `check` starts nothing (the relay does), and `result` is the run's
certificate (`channel.certify`), which stays in the mailbox after WSL disconnects. On the helper
it is `worker.RemoteWorker` at the static private address, which trusts a worker's key only with
the VM's identity and that key's attestation under the bootstrap secret.

**Ownership** never rests on the mutable label, which only selects candidates. A server is the
attempt's when its identifier is the one the create's reply returned (this module's record), or,
when the reply was lost or on the helper (which never reads WSL's files), when it is the only
labelled server in the plan's zone and plan, titled and named after the attempt, not a protected
or helper resource, with exactly one disk, titled after the attempt, attached to it alone and
created after the authorization (the record's send time on WSL; the held authorization's issue
time on the helper, `authorize`). Two such servers block cleanup. `delete` re-reads the server
at the point of deletion, stops it hard and waits for `stopped`, re-reads it, then checks that
every attached storage is the attempt's disk attached to it alone, that every backup of it has
that disk as its origin, and that no public or floating address or foreign interface is
attached. Only then does it send `DELETE /server/<uuid>?storages=1&backups=delete`; otherwise
it raises `NotOwned` and sends nothing that cascades. `residual` reports a disk or backup of the
attempt still present, and raises when it cannot tell.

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

from . import channel as channels
from . import config as profiles
from . import controller, expiry, upcloud
from . import plan as plans
from . import worker as workers
from .controller import (
    CLOCK_SKEW,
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
    """The site file, refused (`site-file-invalid`, or `public-exposure-refused` for an address
    that is not private) unless it is this user's 0600 file of exactly the known keys."""
    try:
        data = channels._private_file(path)
        document = tomllib.loads(data.decode())
        table = document["site"]
        role = table["role"]
        if set(table) != SITE_KEYS or set(document) - {"site", "controller", "helper"} or role not in ("controller", "helper"):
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
            path=expiry.CleanupPath(expiry.Mechanism(table["mechanism"]), expiry.IdentityScope(table["identity"]), constrained),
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
        raise _refuse(Code.SITE_INVALID, Field.SITE) from None
    try:
        addresses = {workers.listen_address(site.worker_address), workers.listen_address(site.helper_address)}
    except ValueError:
        raise _refuse(Code.PUBLIC_EXPOSURE, Field.SITE) from None
    if len(addresses) != 2 or site.protected & site.helpers:
        raise _refuse(Code.SITE_INVALID, Field.SITE)
    return site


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
            if scope is not None and (set(scope) != keys or not all(isinstance(scope[k], str) for k in keys - {"approved_at", "expires_at"})):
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


# This module's private record of each attempt's create, written before it is sent.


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

    def begin(self, attempt: str, now: datetime) -> bool:
        """Record that the create is about to be sent, exclusively: False if any record exists."""
        channels.ensure_private(self.folder)
        record = {"attempt": attempt, "label": f"{LABEL_KEY}={attempt}", "sent_at": now.isoformat(), "status": "sent", "uuid": None}
        try:
            fd = os.open(self._file(attempt), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(json.dumps(record, sort_keys=True))
            file.flush()
            os.fsync(file.fileno())
        return True

    def update(self, attempt: str, **fields: Any) -> None:
        record = self.read(attempt)
        if record is not None:
            _write_whole(self._file(attempt), json.dumps({**record, **fields}, sort_keys=True))


# The API: fixed paths, one HTTPS exchange each, through `upcloud._send` alone.


class Unanswered(Exception):
    """No usable answer: proves nothing."""


_PATHS = {
    "GET": re.compile(
        r"/account|/plan|/server|/server/(?P<s>[0-9a-f-]{36})|/storage/(?:private|backup|(?P<t>[0-9a-f-]{36}))|/network/(?P<n>[0-9a-f-]{36})"
    ),
    "POST": re.compile(r"/server|/server/(?P<s>[0-9a-f-]{36})/stop"),
    "DELETE": re.compile(r"/server/(?P<s>[0-9a-f-]{36})"),
}


class Api:
    """One member's token, read from its file when first needed, sent to UpCloud's API only."""

    def __init__(self, credential_file: str) -> None:
        self.credential_file = credential_file
        self._token: str | None = None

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
        self, method: str, path: str, *, query: dict[str, str | int] | None = None, body: object = None, timeout: float = REQUEST_TIMEOUT_S
    ) -> tuple[int, Any]:
        """The status and the parsed JSON (None when there is none or it is not JSON)."""
        if not _PATHS[method].fullmatch(path):
            raise ValueError("not a path this module uses")  # a programming error
        url = upcloud.API + urllib.parse.quote(path) + (f"?{urllib.parse.urlencode(query)}" if query else "")
        headers = {"Authorization": f"Bearer {self.token()}", "Accept": "application/json", "User-Agent": "rhi-provider-trials"}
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
    value = data.get(outer)
    items = value.get(inner, []) if isinstance(value, dict) else []
    return items if isinstance(items, list) else []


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


def create_body(plan: plans.Plan, site: Site, *, fixture: bool) -> dict[str, Any]:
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
            "storage_device": [{"action": "clone", "storage": template, "title": disk, "size": size, "tier": upcloud.BOOT_TIER}]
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
        "login_user": {"create_password": "no"},
        "password_delivery": "none",
    }
    if not fixture:
        server["user_data"] = startup_script(plan, site)
    return {"server": server}


def private_body(body: dict[str, Any], site: Site, secrets: Sequence[str] = ()) -> bool:
    """Whether a create's body is private and credential-free: only the utility network and the
    site's private network at its static, private address; no public or floating address, no
    SSH key, no password, no backup rule, metadata on, and none of `secrets` anywhere in it."""
    server = body.get("server") if set(body) == {"server"} else None
    if not isinstance(server, dict):
        return False
    networking = server.get("networking")
    interfaces = _nested(networking, "interfaces", "interface") if isinstance(networking, dict) else []
    types = sorted(str(i.get("type")) for i in interfaces if isinstance(i, dict))
    private = [i for i in interfaces if isinstance(i, dict) and i.get("type") == "private"]
    addresses = [a for i in interfaces if isinstance(i, dict) for a in _nested(i, "ip_addresses", "ip_address")]
    statics = [a.get("address") for i in private for a in _nested(i, "ip_addresses", "ip_address") if isinstance(a, dict)]
    login = server.get("login_user")
    allowed = {"zone", "title", "hostname", "plan", "metadata", "labels", "storage_devices", "networking", "login_user", "password_delivery", "user_data"}
    text = json.dumps(body)
    return (
        set(server) <= allowed
        and types == ["private", "utility"]
        and all(i.get("network") == site.network for i in private)
        and statics == [site.worker_address]
        and not any(isinstance(a, dict) and (a.get("floating") not in (None, "no")) for a in addresses)
        and login == {"create_password": "no"}
        and server.get("password_delivery") == "none"
        and server.get("metadata") == "yes"
        and not any(s and s in text for s in secrets)
    )


# The rehearsal: proven from the mailbox, signed by the cleanup role.


def _fail() -> Refused:
    return _refuse(Code.REHEARSAL_UNPROVEN, Field.REHEARSAL)


def prove_rehearsal(plan: plans.Plan, site: Site, now: datetime, api: Api) -> None:
    """Refuse (`rehearsal-unproven`) unless the cleanup role's signed messages show the
    rehearsal's fixture existed and its independent expiry deleted it, recently and in this
    scope, and UpCloud no longer has it."""
    try:
        assert site.channels is not None
        config = channels.load_config(site.channels / f"{site.rehearsal_attempt}.toml")
        if (config.role, config.attempt, config.generation) != (channels.CONTROLLER, site.rehearsal_attempt, GENERATION):
            raise _fail()
        wsl = config.open()
        arms = wsl.sent("arm")
        if len(arms) != 1:
            raise _fail()
        auth = expiry.Authorization.from_envelope(arms[0])
        if auth.scope != plan.scope or not now - REHEARSAL_MAX_AGE <= auth.issued_at or auth.deadline > now:
            raise _fail()
        found = [e for e in wsl.receive(channels.CLEANUP) if e.body.get("nonce") == auth.nonce]
        if wsl.gap(channels.CLEANUP) or not any(e.kind == "armed" for e in found):
            raise _fail()
        operations = [e.body.get("status") for e in found if e.kind == "bind-operation"]
        vms = {e.body.get("vm") for e in found if e.kind == "bind-vm"}
        results = [e.body for e in found if e.kind == "reconciled"]
        if not operations or operations[-1] != OperationStatus.SUCCEEDED or len(vms) != 1 or not results:
            raise _fail()
        (vm,), last = tuple(vms), results[-1]
        expired = (last.get("result"), last.get("cause")) == ("clean", "deadline")
        if not isinstance(vm, str) or not UUID.fullmatch(vm) or not expired or vm not in (last.get("deleted") or []):
            raise _fail()
        status, _ = api.call("GET", f"/server/{vm}")
        if status != 404:
            raise _fail()
    except (OSError, KeyError, ValueError, TypeError, AssertionError, expiry.Refusal, channels.MailboxError, Unanswered):
        raise _fail() from None


# The hooks.


class Trial:
    """What every hook shares: the plan, the site file once read, and the attempt's channel."""

    def __init__(self, plan: plans.Plan, site: Site | None = None) -> None:
        self.plan = plan
        self._site = site  # read from `site_path()` when first needed, unless given
        self._channel: channels.Channel | None = None
        self.plan_details: dict[str, Any] | None = None  # the selected plan, as the probe read it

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
            raise _refuse(Code.SITE_INVALID, Field.SITE)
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
        if not approval.setup_covers(self.plan, now, until) or (self.fixture and plans.exceeds(self.plan, approval.setup_ceiling_usd)):
            return Diagnostic(Code.SETUP_UNAUTHORIZED, Field.APPROVAL)
        if not self.fixture and not approval.scope_covers(self.plan, self.site, self.channel_config().peers, now, until):
            return Diagnostic(Code.SCOPE_APPROVAL_MISSING, Field.APPROVAL)
        return None


class SiteCheck:
    def __init__(self, trial: Trial) -> None:
        self.t = trial

    def probe(self) -> SiteReport:
        t, plan = self.t, self.t.plan
        site = t.site
        if site.role != "controller" or plan.launch_credential_file == plan.cleanup_credential_file:
            raise _refuse(Code.TRIAL_UNAVAILABLE, Field.SITE)
        now = CLOCK.now()
        refused = t.approved(now, now)
        if refused is not None:
            raise Refused(refused.code, refused.field)
        if t.records.read(plan.attempt) is not None:
            raise _refuse(Code.ATTEMPT_REUSED, Field.TRIAL)
        launch, cleanup = Api(plan.launch_credential_file), Api(plan.cleanup_credential_file)
        rate = self._fixture_preflight(launch) if t.fixture else self._preflight()
        try:
            foreign = self._scope(launch, cleanup)
        except Unanswered:
            raise _refuse(Code.API_UNAVAILABLE, Field.SCOPE) from None
        if not t.fixture:
            prove_rehearsal(plan, site, now, cleanup)
        price = plan.unit_price_usd_per_hour if t.fixture or rate == site.price_list_rate else (rate if rate is not None else -1.0)
        return SiteReport(plan.scope, plan.site, plan.shape, price, BILLING_INCREMENT_S, True, foreign, frozenset({INSTANCE_CHARGE, "storage", "network"}))

    def _preflight(self) -> float | None:
        """The read-only probe's preflight and quota, fresh, with the launch token."""
        plan = self.t.plan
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
        session = upcloud.Session("", time.monotonic() + upcloud.DEADLINE_S)
        probe = upcloud.Probe(profile, session)
        try:
            session.token = upcloud._token(profile)
            outcomes = (probe.preflight(), probe.quota())
        except upcloud.Stop as stop:
            raise Refused(stop.diagnostic.code, stop.diagnostic.field) from None
        except (KeyError, TypeError, AttributeError):
            raise _refuse(Code.RESPONSE_UNUSABLE, Field.PROBE) from None
        errors = [d for d in probe.diagnostics if d.severity == Severity.ERROR]
        if any(o != Outcome.PASSED for o in outcomes) or errors:
            first = errors[0] if errors else Diagnostic(Code.SITE_UNVERIFIED, Field.SITE)
            raise Refused(first.code, first.field)
        self.t.plan_details = probe.plans.get(plan.shape)
        return probe.costs.get("plan_hourly_rate")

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
        if details is None or upcloud._count(details.get("gpu_amount", 0)) not in (0, None) or details.get("family") == "gpu":
            raise _refuse(Code.SHAPE_UNSUPPORTED, Field.SHAPE)
        self.t.plan_details = details

    def _scope(self, launch: Api, cleanup: Api) -> int:
        """The configured scope, read only: the private network, a separate cleanup member, no
        protected resource visible to either token, and nothing of the attempt already there.
        What the scope holds besides the helper is foreign."""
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
        if any((LABEL_KEY, plan.attempt) in _labels(s) or title in (s.get("hostname"), s.get("title")) for s in servers):
            raise _refuse(Code.ATTEMPT_REUSED, Field.TRIAL)
        return sum(s.get("uuid") not in site.helpers for s in servers)


class Launcher:
    def __init__(self, trial: Trial) -> None:
        self.t = trial

    def create(self, request: CreateRequest) -> Resource:
        t, plan = self.t, self.t.plan
        site = t.site
        if (request.attempt, request.scope, request.site, request.shape) != (plan.attempt, plan.scope, plan.site, plan.shape):
            raise Unsent([Diagnostic(Code.PLAN_CHANGED, Field.PLAN)])
        details = t.plan_details
        selected = details is not None and (
            details.get("family") != "gpu" and not details.get("gpu_amount") if t.fixture else upcloud._full_single_card(details)
        )
        if not selected:
            raise Unsent([Diagnostic(Code.SHAPE_UNSUPPORTED, Field.SHAPE)])
        launch = Api(plan.launch_credential_file)
        body = create_body(plan, site, fixture=t.fixture)
        # The last acts before the send: the body checked, the owner's authorization as it stands
        # now, the clock, and the record, exclusively, so that no process ever sends a second
        # create of the attempt. Whatever fails here sent nothing.
        try:
            if not private_body(body, site, (launch.token(), Api(plan.cleanup_credential_file).token())):
                raise _refuse(Code.PUBLIC_EXPOSURE, Field.WORKER)
            now = CLOCK.now()
            refused = t.approved(now, request.deadline)
        except Refused as refusal:
            raise Unsent([refusal.diagnostic]) from None
        if refused is not None:
            raise Unsent([refused])
        if now >= request.deadline:
            raise Unsent([Diagnostic(Code.DEADLINE_REACHED, Field.PLAN)])
        if not t.records.begin(plan.attempt, now):
            raise Unsent([Diagnostic(Code.ATTEMPT_REUSED, Field.TRIAL)])
        timeout = min(CREATE_TIMEOUT_S, (request.deadline - now).total_seconds())
        try:
            status, data = launch.call("POST", "/server", body=body, timeout=timeout)
        except Unanswered:
            raise TimeoutError from None  # a lost reply: the record says it was sent
        server = data.get("server") if isinstance(data, dict) else None
        uuid = server.get("uuid") if isinstance(server, dict) else None
        if status in (200, 201, 202) and isinstance(uuid, str) and UUID.fullmatch(uuid):
            t.records.update(plan.attempt, uuid=uuid, status="succeeded")
            return Resource(uuid, plan.scope, plan.attempt)
        if 400 <= status < 500 and status != 408:  # UpCloud refused it: nothing was made
            t.records.update(plan.attempt, status="rejected")
            raise Rejected
        raise TimeoutError  # an answer that does not say what happened is a lost reply


class Cleaner:
    """The provider-side list, lookup and conditional delete, with the cleanup token alone."""

    def __init__(self, trial: Trial) -> None:
        self.t = trial
        self.anchor: datetime | None = None  # the held authorization's issue time, on the helper
        self.derived: str | None = None  # the server proven the attempt's after a lost reply
        self.disks: set[str] = set()  # the attempt's disks seen, for the residual check
        self._api: Api | None = None

    @property
    def api(self) -> Api:
        if self._api is None:
            self._api = Api(self.t.plan.cleanup_credential_file)
        return self._api

    def authorize(self, issued_at: datetime) -> None:
        self.anchor = issued_at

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

    def _record(self) -> dict[str, Any] | None:
        site = self.t.site
        return self.t.records.read(self.t.plan.attempt) if site.role == "controller" else None

    def _details(self, uuid: str) -> dict[str, Any] | None:
        status, data = self._get(f"/server/{uuid}")
        if status == 404:
            return None
        server = data.get("server") if isinstance(data, dict) else None
        if not isinstance(server, dict) or server.get("uuid") != uuid:
            raise Unanswered
        return server

    def _storage(self, uuid: str) -> dict[str, Any] | None:
        status, data = self._get(f"/storage/{uuid}")
        storage = data.get("storage") if status == 200 and isinstance(data, dict) else None
        return storage if isinstance(storage, dict) else None

    def _proven(self, server: dict[str, Any], anchor: datetime) -> bool:
        """The independent proof for a server no reply named: the attempt's zone, plan and names,
        not a protected or helper resource, no public interface, and one disk, the attempt's,
        attached to it alone and created after `anchor`."""
        plan, site = self.t.plan, self.t.site
        title, disk = names(plan.attempt)
        uuid = server.get("uuid")
        fields = (server.get("zone"), server.get("plan"), server.get("hostname"), server.get("title"))
        if fields != (plan.site, plan.shape, title, title) or uuid in site.protected | site.helpers:
            return False
        interfaces = _nested(server.get("networking", {}) if isinstance(server.get("networking"), dict) else {}, "interfaces", "interface")
        if any(isinstance(i, dict) and i.get("type") not in ("utility", "private") for i in interfaces):
            return False
        devices = _nested(server, "storage_devices", "storage_device")
        if len(devices) != 1 or not isinstance(devices[0], dict):
            return False
        storage = self._storage(str(devices[0].get("storage")))
        if storage is None:
            return False
        try:
            created = datetime.fromisoformat(str(storage.get("created")))
        except ValueError:
            return False
        attached = _nested(storage, "servers", "server")
        mine = storage.get("title") == disk and attached == [uuid] and created.tzinfo is not None and created >= anchor - CLOCK_SKEW
        if mine:
            self.disks.add(str(storage.get("uuid")))
        return mine

    def _anchor(self) -> datetime | None:
        record = self._record()
        if record is not None:
            return datetime.fromisoformat(record["sent_at"])
        return self.anchor

    def _owned(self, uuid: str, server: dict[str, Any]) -> bool:
        record = self._record()
        named = record.get("uuid") if record else None
        if named is not None or self.derived is not None:
            return uuid in (named, self.derived)  # the immutable identity, from the reply or the proof
        anchor = self._anchor()
        return anchor is not None and self._proven(server, anchor)

    def _candidates(self) -> list[dict[str, Any]]:
        plan, site = self.t.plan, self.t.site
        status, data = self._get("/account")
        if status != 200 or not isinstance(data, dict):
            raise Unanswered
        if data.get("account", {}).get("username") != site.cleanup_account:
            raise ScopeChanged
        status, data = self._get("/server", {"label": f"{LABEL_KEY}={plan.attempt}"})
        if status != 200:
            raise Unanswered
        found = []
        for listed in _list(data, "servers", "server"):
            details = self._details(str(listed.get("uuid")))
            if details is not None:
                found.append(details)
        return found

    def _derive(self) -> str | None:
        """After a lost reply, or on the helper: the one labelled server the independent proof
        names; None if none; `ScopeChanged` if more than one (an incident)."""
        anchor = self._anchor()
        if anchor is None:
            return None
        proven = [s["uuid"] for s in self._candidates() if self._proven(s, anchor)]
        if len(proven) > 1:
            raise ScopeChanged
        if proven:
            self.derived = proven[0]
            if self._record() is not None:
                self.t.records.update(self.t.plan.attempt, uuid=proven[0], status="succeeded")
        return self.derived

    def operation(self, attempt: str) -> CreateRecord:
        record = self._record()
        if record is not None and record.get("status") == "rejected":
            return CreateRecord(OperationStatus.REJECTED)
        named = (record or {}).get("uuid") or self.derived or self._derive()
        return CreateRecord(OperationStatus.SUCCEEDED, named) if named else CreateRecord(OperationStatus.UNKNOWN)

    def _resource(self, uuid: str, server: dict[str, Any]) -> Resource:
        plan = self.t.plan
        return Resource(uuid, plan.scope if self._owned(uuid, server) else UNVERIFIED, plan.attempt)

    def list_owned(self, attempt: str) -> tuple[Resource, ...]:
        candidates = self._candidates()
        if not (self._record() or {}).get("uuid"):
            self._derive()
        return tuple(self._resource(s["uuid"], s) for s in candidates)

    def lookup(self, ident: str) -> Resource | None:
        if not UUID.fullmatch(ident):
            return None
        server = self._details(ident)
        return None if server is None else self._resource(ident, server)

    def delete(self, resource: Resource) -> None:
        ident = resource.ident
        server = self._details(ident)
        if server is None:
            return
        if resource.scope != self.t.plan.scope or not self._owned(ident, server):
            raise NotOwned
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
                return  # not stopped yet: the next pass asks again, and nothing is deleted
        if not self._owned(ident, server) or not self._exclusive(ident, server):
            raise NotOwned
        self._send("DELETE", f"/server/{ident}", query={"storages": 1, "backups": "delete"})  # the next lookup tells

    def _exclusive(self, ident: str, server: dict[str, Any]) -> bool:
        """Every attached storage is the attempt's disk, attached to this server alone; every
        backup of it has it as its origin; no public or floating address or foreign interface."""
        _, disk = names(self.t.plan.attempt)
        networking = server.get("networking") if isinstance(server.get("networking"), dict) else {}
        interfaces = _nested(networking or {}, "interfaces", "interface")
        for interface in interfaces:
            if not isinstance(interface, dict) or interface.get("type") not in ("utility", "private"):
                return False
            if interface.get("type") == "private" and interface.get("network") != self.t.site.network:
                return False
        addresses = [*_nested(server, "ip_addresses", "ip_address"), *(a for i in interfaces for a in _nested(i, "ip_addresses", "ip_address"))]
        if any(not isinstance(a, dict) or a.get("access") == "public" or a.get("floating") not in (None, "no") for a in addresses):
            return False
        devices = _nested(server, "storage_devices", "storage_device")
        if not devices:
            return False
        for device in devices:
            uuid = device.get("storage") if isinstance(device, dict) else None
            if not isinstance(uuid, str) or not UUID.fullmatch(uuid):
                return False
            storage = self._storage(uuid)
            if storage is None or storage.get("title") != disk or _nested(storage, "servers", "server") != [ident]:
                return False
            self.disks.add(uuid)
            for backup in _nested(storage, "backups", "backup"):
                copy = self._storage(str(backup)) if isinstance(backup, str) and UUID.fullmatch(backup) else None
                if copy is None or (copy.get("type"), copy.get("origin")) != ("backup", uuid):
                    return False
        return True

    def residual(self, attempt: str) -> bool:
        """Whether a disk of the attempt, or a backup of one, is still there; raises if unknown."""
        _, disk = names(self.t.plan.attempt)
        status, data = self._get("/storage/private")
        if status != 200:
            raise Unanswered
        disks = {s.get("uuid") for s in _list(data, "storages", "storage") if s.get("title") == disk}
        status, data = self._get("/storage/backup")
        if status != 200:
            raise Unanswered
        backups = [s for s in _list(data, "storages", "storage") if s.get("origin") in disks | self.disks]
        return bool(disks or backups)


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
        return self._remote().arm(attempt, generation, expires_at)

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
            raise _refuse(Code.SITE_INVALID, Field.SITE)
        if self._remote is None:
            state = site.relay_state / self.t.plan.attempt
            self._remote = workers.RemoteWorker(self._locate, generation=GENERATION, state=state, request=lambda *a: worker_request(*a))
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
            expected = workers.attestation(secret, attempt=self.t.plan.attempt, generation=GENERATION, vm=resource.ident, key=said["key"])
            if not hmac.compare_digest(str(said.get("attestation")), expected):
                return None
            return workers.Binding(url, channels.load_public(said["key"]))
        except (OSError, ValueError, TypeError):
            return None

    def _bound(self, resource: Resource) -> bool:
        wsl = self.t.channel()
        arms = wsl.sent("arm")
        if len(arms) != 1:
            return False
        nonce = arms[0].body.get("nonce")
        found = wsl.receive(channels.CLEANUP)
        vms = {e.body.get("vm") for e in found if e.kind == "bind-vm" and e.body.get("nonce") == nonce}
        return not wsl.gap(channels.CLEANUP) and vms == {resource.ident}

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
        return CheckResult(certificate.passed, f"certified check {said} cleanup {certificate.reconciled}")


def hooks(plan: plans.Plan) -> Hooks:
    """The plan's hooks. Nothing is read yet: each reads the site file when first used."""
    trial = Trial(plan)
    return Hooks(SiteCheck(trial), Guard(trial), Launcher(trial), Worker(trial), Cleaner(trial), WRITES, 0)


# The owner's commands.

USAGE = "usage: python -m tools.provider_trials.upcloud_trial {digest | rehearsal --plan PLAN | inventory --plan PLAN}"


def inventory(api: Api) -> tuple[int, int, int]:
    """What the cleanup token sees of every trial: servers labelled as a trial's, disks titled as
    a trial's, and backups of those disks or of disks that no longer exist. Counts only."""
    status, data = api.call("GET", "/server", query={"limit": SERVER_PAGE, "offset": 0})
    servers = _list(data, "servers", "server") if status == 200 else None
    status, data = api.call("GET", "/storage/private")
    storages = _list(data, "storages", "storage") if status == 200 else None
    status, data = api.call("GET", "/storage/backup")
    backups = _list(data, "storages", "storage") if status == 200 else None
    if servers is None or storages is None or backups is None:
        raise Unanswered
    disks = {s.get("uuid") for s in storages if str(s.get("title", "")).startswith("rhi-trial-")}
    present = {s.get("uuid") for s in storages}
    labelled = sum(any(k == LABEL_KEY for k, _ in _labels(s)) for s in servers)
    # A backup of a trial's disk, or of a disk that is gone: in the isolated scope, either is left over.
    return labelled, len(disks), sum(b.get("origin") in disks or b.get("origin") not in present for b in backups)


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
        case [("rehearsal" | "inventory") as command, "--plan", file]:
            plan, _ = plans.load(Path(file))
            if plan is None:
                print(Diagnostic(Code.PLAN_INVALID, Field.PLAN).render())
                return 2
            api = Api(plan.cleanup_credential_file)
            try:
                if command == "rehearsal":
                    prove_rehearsal(plan, load_site(where), CLOCK.now(), api)
                    print("rehearsal proven")
                    return 0
                servers, disks, backups = inventory(api)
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
