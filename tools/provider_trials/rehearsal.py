"""An offline rehearsal of a trial (docs/runbooks/provider-trials.md, "Rehearse a disconnect and a
restart"), run from the checkout's root in the operator's shell or under the supervisor:

    uv run --locked --offline python -m tools.provider_trials.rehearsal approve
    uv run --locked --offline python -m tools.provider_trials.rehearsal run
    uv run --locked --offline python -m tools.provider_trials.rehearsal {status,cancel,reconcile} <ref>

The same controller, journal and commands as a real trial (`__main__.trial_command`), on the
system clock, with one difference: the provider is `controller.FakeCloud`, whose inventory is kept
in a file, so a server it "created" outlives the process as a real one would. Nothing opens a
connection and nothing is billed. Its server takes `READY_AFTER` to become ready, which leaves
time to close the terminal or stop WSL during readiness, then to restart and pick the attempt up.

The rehearsal keeps its own journal, evidence and inventory in `rehearsal/` inside the operator's
state folder, apart from the real journal, so that a rehearsal attempt never holds a real one up.
`approve` records a pending approval of a fixed plan of placeholders only while the rehearsal has
no other attempt pending or outstanding.
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import sys
import types
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from . import controller
from . import plan as plans
from .__main__ import REF, Command, Host, ask_operator, show, trial_command
from .journal import Journal, JournalError, Phase, _write_whole
from .results import Code, Diagnostic, Field, Provider

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

FOLDER = "rehearsal"
INVENTORY = "fake-cloud.json"
READY_AFTER = timedelta(minutes=10)
CHECK_SECONDS = 30
USAGE = "usage: python -m tools.provider_trials.rehearsal {approve | run | {status | cancel | reconcile} REF}"
# What marks a rehearsal's evidence, which comes from the same controller as a real trial's and so
# has the same origin: its attempt's prefix, its scope and its placeholder release (`compare`).
ATTEMPT_PREFIX = "rehearsal-"
SCOPE = "rehearsal-project"
RELEASE = {"image_digest": "sha256:" + "0" * 64, "model_revision": "0" * 40}


def parse(words: Sequence[str]) -> Command | None:
    """The rehearsal's command, or None for words it refuses."""
    words = list(words)
    if words == ["run"]:
        return Command("run", Provider.UPCLOUD)
    if words == ["approve"]:
        return Command("approve")
    if len(words) == 2 and words[0] in ("status", "cancel", "reconcile") and REF.fullmatch(words[1]):
        return Command(words[0], ref=words[1])
    return None


def rehearsal_plan(now: datetime) -> plans.Plan:
    """A plan of placeholders that the fake provider answers, valid for a day from `now`."""
    plan, found = plans.parse_table(
        {
            "attempt": f"{ATTEMPT_PREFIX}{secrets.token_hex(4)}",
            "provider": Provider.UPCLOUD.value,
            "scope": SCOPE,
            "site": "site-1",
            "shape": "gpu-1",
            **RELEASE,
            "launch_credential_file": "/nonexistent/rehearsal-launch",
            "cleanup_credential_file": "/nonexistent/rehearsal-cleanup",
            "unit_price_usd_per_hour": 2.0,
            "billing_increment_seconds": 3600,
            "max_duration_minutes": 60,
            "expires_at": now + timedelta(days=1),
            "spend_ceiling_usd": 10.0,
            "cleanup_allowance_usd": 1.0,
            "approved_writes": ["arm-expiry", "create-server", "delete-server"],
            "charges": {"storage": 0.5, "network": 0.5, "helper": 0.0, "other": 0.0},
        }
    )
    assert plan is not None, found
    return plan


class DurableCloud(controller.FakeCloud):
    """The fake provider, its inventory loaded from `store` before each hook and saved after it."""

    def __init__(self, store: Path, clock: controller.Clock) -> None:
        super().__init__(clock, scope="rehearsal-project", ready_after=READY_AFTER.total_seconds(), check_seconds=CHECK_SECONDS)
        self.store = store

    def load(self) -> None:
        saved: dict[str, Any] = json.loads(self.store.read_text(encoding="utf-8")) if self.store.exists() else {}
        self.creates = saved.get("creates", 0)
        self.live = {ident: controller.Resource(ident, scope, attempt) for ident, (scope, attempt) in saved.get("live", {}).items()}
        self.created_at = {ident: datetime.fromisoformat(at) for ident, at in saved.get("created_at", {}).items()}
        self.operations = {attempt: controller.OperationStatus(status) for attempt, status in saved.get("operations", {}).items()}
        self.made = dict(saved.get("made", {}))
        self.armed = set(saved.get("armed", []))

    def save(self) -> None:
        saved = {
            "creates": self.creates,
            "live": {r.ident: [r.scope, r.attempt] for r in self.live.values()},
            "created_at": {ident: at.isoformat() for ident, at in self.created_at.items()},
            "operations": {attempt: status.value for attempt, status in self.operations.items()},
            "made": self.made,
            "armed": sorted(self.armed),
        }
        _write_whole(self.store, json.dumps(saved, indent=1, sort_keys=True) + "\n")


def _durably(name: str) -> Callable[..., Any]:
    def hook(self: DurableCloud, *args: Any) -> Any:
        self.load()
        try:
            return getattr(controller.FakeCloud, name)(self, *args)
        finally:
            self.save()

    return hook


for _name in ("probe", "arm", "disarm", "create", "ready", "check", "result", "operation", "list_owned", "lookup", "delete"):
    setattr(DurableCloud, _name, _durably(_name))


def rehearsal_state(state: Path) -> Path:
    """The rehearsal's own private folder inside the operator's state folder."""
    folder = state / FOLDER
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o700)
    return folder


def main(
    argv: Sequence[str] | None = None,
    host: Host | None = None,
    clock: controller.Clock | None = None,
    ask: Callable[[str], str | None] = ask_operator,
) -> int:
    command = parse(sys.argv[1:] if argv is None else argv)
    if command is None:
        print(Diagnostic(Code.USAGE).render())
        print(USAGE)
        return 2
    host = host or Host.current()
    clock = clock or controller.SystemClock()
    try:
        state = rehearsal_state(host.state)
    except OSError:
        print(Diagnostic(Code.STATE_UNSAFE, Field.STATE).render())
        return 1
    cloud = DurableCloud(state / INVENTORY, clock)
    rehearsal = types.SimpleNamespace(hooks=cloud.hooks)  # the fixed table's module, answered by the fake

    def importer(name: str) -> Any:
        return rehearsal

    if command.name == "approve":
        journal = Journal(state, host.uid)
        try:
            if any(t.outstanding or t.phase == Phase.PENDING for t in journal.trials()):
                raise JournalError(Code.ATTEMPT_OUTSTANDING)
            plan = rehearsal_plan(clock.now())
            show(journal.approve(plan.provider, plan.attempt, json.dumps(plan.canonical(), sort_keys=True), plan.digest, clock.now()))
        except JournalError as error:
            print(Diagnostic(error.code, Field.JOURNAL).render())
            print("approve: failed")
            return 1
        return 0
    return trial_command(command, dataclasses.replace(host, state=state), importer, clock, ask)


if __name__ == "__main__":
    sys.exit(main())
