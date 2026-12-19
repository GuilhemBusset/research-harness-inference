# Provider trials: the expiry that outlives the operator host

A disposable trial may create a GPU only after a cleanup mechanism that runs without the
operator's WSL host has been armed in the provider's project and has shown that it works
([design](../design/external-coursework-gpus.md), sections 3.3 and 5, "Loss of AWS or a site").
Powering off WSL ends its timers. A `finally` clause, a timer on this host, or a guest that shuts
itself down is not enough. This guide sets up that mechanism for one attempt, supervises it,
checks its health, shuts it down and removes it. It also covers a separately authorized non-GPU
rehearsal, and manual recovery when the provider's API fails. It complements
[the trials guide](provider-trials.md), whose controller runs the trial itself.

**The pieces.** Each has its own identity, and none holds another's secret:

| Piece | Where | Holds | May |
| --- | --- | --- | --- |
| controller | the operator's WSL host | the `controller` signing key, a mailbox key that writes `controller/` | sign the one authorization (`arm`) and a `cancel` |
| reconciler | the *helper*: an isolated CPU management VM in the trial's project, or a provider-native scheduled job | the `cleanup` signing key, a mailbox key that writes `cleanup/`, the plan's cleanup credential | list, look up and delete the attempt's own resources; sign `armed`, `bind-operation`, `bind-vm`, `reconciled` |
| relay | the helper, as a separate Linux user | the `relay` signing key, a mailbox key that writes `relay/`, a route to the worker on the test network | sign the worker's `result` |
| worker | the trial's GPU VM | nothing of the above | nothing that counts |
| mailbox | a private bucket of the provider's S3-compatible object storage, in the trial's project | the messages | be read and written only through outbound authenticated requests |

Every party reaches the mailbox by outbound HTTPS. No listener on WSL, no public control service
and no AWS link is needed. The messages are signed with Ed25519 (`tools/provider_trials/channel.py`):
WSL holds only the reconciler's and the relay's *public* keys, so nothing on this host can produce
the proof that the remote path is armed. The authorization is bound to the approved plan's digest,
the scope, the attempt, its generation, a random nonce and one fixed absolute deadline
(`tools/provider_trials/expiry.py`). There is no renewal and no extension. The reconciler
(`tools/provider_trials/cleanup.py`) never reads the controller's journal. From the deadline, or
from an authenticated cancellation, it deletes only what the provider shows to be the attempt's.
It keeps looking for a late create until the create's record is final and the inventory is
empty. No result of it grants or extends permission to create.

**Fail closed.** The site stays unsupported, and no trial is approved for it, if any of these
holds:

- the cleanup path would be local to WSL;
- the provider's smallest role for the cleanup credential reaches beyond the attempt's resources,
  and no constrained cleanup interface with a demonstrated scope stands in front of it;
- the object storage cannot limit each mailbox key's writes to its own role's prefix;
- the helper cannot reach the provider's API and the mailbox without a public listener.

`arm` refuses an unsupported path as `cleanup-unsupported` and an unproven one as
`cleanup-not-armed`. Then the controller creates nothing.

**How the steps are written.** As in [the trials guide](provider-trials.md): the block before
each command says who runs it, and commands in the operator's shell run from the checkout's root.
`$attempt` is the plan's attempt identity. Every value in angle brackets is yours to fill in, in
private files only. Never paste a key, a public key, a bucket name, an endpoint or a provider
message into an issue, a pull request, a chat or CI.

## When

- **Before the first trial at a provider:** set up the mailbox and the helper, then run the
  non-GPU rehearsal (Act, steps 1 to 7).
- **Before each trial:** configure the helper for the new attempt and check its health (steps 4
  to 6).
- **After each trial:** retrieve the result, even after a WSL restart (step 8). Remove the helper
  only once the result is `clean` (step 9).
- **When the reconciler reports `attention`, or the provider's API fails:** Recover.

## Check

1. **The offline tests pass, in the operator's shell.** They cover forged, stale, wrong-scope,
   wrong-generation, extended and replayed authorizations; a local-only watchdog; loss of the
   controller; a late create; a restart; an API failure; a delayed disk deletion; and replayed,
   lost and missing messages:

   ```sh
   uv run --locked --offline pytest -p no:cacheprovider tools/provider_trials/tests/test_expiry.py tools/provider_trials/tests/test_cleanup.py tools/provider_trials/tests/test_channel.py
   ```

2. **The provider's trial module exists.** The reconciler gets the provider's cleanup hooks
   from it, as the controller does. Until it exists, the helper's command fails closed with
   `error trial-unavailable trial` and nothing in this guide can run against a provider.
3. **The helper reconciled the last attempt.** Its `status` shows `result clean` (step 6). An
   attempt that is still `pending` or `attention` holds the site, as an outstanding attempt holds
   the controller.

## Act

### 1. Decide the cleanup path

Record privately which of the two the provider offers, and why:

- **provider-native** (`mechanism = "provider-native"`): a scheduled job of the provider's own
  that can run the reconciler with only the cleanup credential;
- **management host** (`mechanism = "management-host"`): the smallest CPU VM the provider offers,
  in the trial's isolated project, with no public inbound port, and outbound access only to the
  provider's API, the object storage and the test network.

Then give the cleanup credential the narrowest role that can list, look up and delete resources
labelled with the attempt, and nothing else (`identity = "owned-only"`). If the provider's
smallest role is broader (`identity = "broad"`), you need a constrained cleanup interface in the
isolated project and a demonstration of its scope: it refuses a resource of another label and
another project. Record the demonstration privately and set `constrained_interface = true`. Until
then the site is unsupported.

### 2. Create the mailbox

In the trial's isolated project, create one private bucket of the provider's S3-compatible object
storage: no public access, no website, versioning off, and no lifecycle rule that deletes objects
before the attempt is reconciled. Create three access keys, each for a separate service identity:
`controller`, `cleanup` and `relay`. Give each a policy that:

- lists the bucket and reads every object;
- writes objects only under `*/g*/<its role>/`, as new objects;
- deletes nothing.

Check the policy before you rely on it. The `controller` key's write to a `cleanup/` name must be
refused, and a write without a key must be refused. The worker gets no key.

Put each key on its own host, in a 0600 file of two lines (the key's ID, then its secret): the
controller's at `~/.config/rhi-provider-trials/mailbox-controller` in the operator's account, and
the other two in the helper's configuration folder (step 3).

### 3. Prepare the helper

On the management host, as root: create two system users, `rhi-trial-cleanup` and
`rhi-trial-relay`, with no login shell and no `sudo`. Install `uv` for each, and a clean checkout
of the same reviewed commit as the operator host, at `/opt/rhi-trial-helper/research-harness-inference`,
owned by root and readable by both users. Give each user a private configuration folder
(`/etc/rhi-trial-cleanup`, `/etc/rhi-trial-relay`, mode 0700, owned by that user). Only
`rhi-trial-cleanup`'s folder holds the plan's cleanup credential file. Neither folder holds the
launch credential. Only the relay user may reach the worker's test network: a host firewall rule
by owner (`nftables` `meta skuid`) keeps the cleanup user to the provider's API and the object
storage.

For a provider-native job, store the same files in the provider's secret store, readable by that
job's identity alone.

### 4. Create the signing keys

Each party creates its own key where it runs, and prints only the public half. In the operator's
shell:

```sh
uv run --locked --offline python -m tools.provider_trials.channel keygen ~/.config/rhi-provider-trials/controller.pem
```

On the helper, as each user, in the checkout:

```sh
uv run --locked --offline python -m tools.provider_trials.channel keygen /etc/rhi-trial-cleanup/cleanup.pem
uv run --locked --offline python -m tools.provider_trials.channel keygen /etc/rhi-trial-relay/relay.pem
```

Each prints `public <base64>`. Copy the public keys by hand into the other sites' configuration
files. They are not secret, but they belong in private files all the same. A new attempt may keep
the keys. Replace them whenever a host is rebuilt.

### 5. Configure both sites for the attempt

Both sites use the same configuration format. On WSL, in the operator's private folder
(`~/.config/rhi-provider-trials/channel.toml`, 0600):

```toml
[channel]
role = "controller"
attempt = "<attempt>"
generation = 1
state = "<the operator's state folder>/expiry/<attempt>"
signing_key = "<the operator's config folder>/controller.pem"

[channel.peers]
cleanup = "<the cleanup public key>"
relay = "<the relay public key>"

[mailbox]
endpoint = "https://objects.example.com"
region = "<region>"
bucket = "<mailbox bucket>"
access_key_file = "<the operator's config folder>/mailbox-controller"
```

On the helper, `/etc/rhi-trial-cleanup/helper.toml` (0600, owned by `rhi-trial-cleanup`) has the
same `[channel]` and `[mailbox]` tables, with `role = "cleanup"`, its own key files, the
controller's and relay's public keys as peers, a state folder of its own
(`/var/lib/rhi-trial-cleanup/<attempt>`), and:

```toml
[cleanup]
plan = "/etc/rhi-trial-cleanup/plan.toml"  # a copy of the approved plan file
plan_digest = "sha256:<the digest that plan printed>"
mechanism = "management-host"              # or provider-native
identity = "owned-only"                    # or broad, with constrained_interface = true
constrained_interface = false
```

The plan's copy must have the approved digest: the helper refuses another one
(`error helper-config-invalid ValueError`). The relay's file has `role = "relay"` and the
controller's and cleanup's public keys.

### 6. Supervise the reconciler and check its health

On the management host, as root, install a unit that restarts the reconciler whenever it stops:

```ini
# /etc/systemd/system/rhi-trial-cleanup.service
[Unit]
Description = Disposable trial reconciler
Wants = network-online.target
After = network-online.target

[Service]
User = rhi-trial-cleanup
UMask = 0077
StateDirectory = rhi-trial-cleanup
StateDirectoryMode = 0700
WorkingDirectory = /opt/rhi-trial-helper/research-harness-inference
ExecStart = /opt/rhi-trial-helper/uv run --locked --offline python -m tools.provider_trials.cleanup watch --config /etc/rhi-trial-cleanup/helper.toml
Restart = always
RestartSec = 10
NoNewPrivileges = yes
ProtectSystem = strict
ProtectHome = yes

[Install]
WantedBy = multi-user.target
```

Run `systemctl daemon-reload` and `systemctl enable --now rhi-trial-cleanup`. The reconciler
ticks every 15 seconds and logs only `reconciled <result> <flags>` lines.

**Health**, on the helper as `rhi-trial-cleanup`:

```sh
uv run --locked --offline python -m tools.provider_trials.cleanup status --config /etc/rhi-trial-cleanup/helper.toml
```

It prints `result <pending|clean|attention> flags <flags or -> deadline <time or -> last-enumeration <time or ->`.
Before the controller arms, `deadline -` is expected. Once armed, `deadline` is the fixed absolute
deadline, and `last-enumeration` is no older than a minute or so.

The only proof of health that counts for a trial is the `armed` message: the reconciler sends it
after a successful enumeration of the scope, signed with its own key, echoing the authorization's
nonce and deadline. The controller's `arm` waits for it, and creates nothing without it. A
`systemctl status rhi-trial-cleanup` that is not `active (running)`, or a `last-enumeration` that
stops moving after the deadline, is a missing cleanup run. Go to Recover.

### 7. Rehearse without a GPU (separately authorized)

Before the first GPU trial at a provider, rehearse the whole mechanism on a CPU-only shape. The
rehearsal is its own plan, with its own attempt identity, a CPU shape, a short deadline (30
minutes) and its own spend ceiling. The owner approves it on its own (`plan`, then `approve`, in
[the trials guide](provider-trials.md)). An approval of a GPU plan never covers it.

1. Configure both sites for the rehearsal's attempt (step 5), and check the helper's health
   (step 6).
2. Run the rehearsal plan as a trial ([Run one trial](provider-trials.md)). Once the controller
   shows the attempt `created`, stop WSL from PowerShell with `wsl --shutdown`, before the deadline.
3. Wait for the deadline to pass, plus five minutes, with WSL off. On the helper, `status` shows
   `result clean`, and the provider's own listing shows nothing labelled with the attempt.
   The unrelated resources in the project, such as the helper itself and the bucket, are still
   there.
4. Rehearse an API failure. Run a second rehearsal attempt, approved the same way. Before its
   deadline, block the reconciler's route to the provider's API on the helper (an `nftables` drop
   rule for `rhi-trial-cleanup`'s traffic to the API). `status` shows `result pending` with
   `enumeration-failed`, then `result attention` with `enumeration-failed` from 15 minutes after
   the deadline. Remove the rule: the next passes delete the VM and `status` shows `result clean`.
5. Start WSL and retrieve both results (step 8).

### 8. Exchange messages and retrieve the result

During a trial, the messages go one way at a time and stay in the mailbox:

1. The controller writes `arm`. The reconciler verifies it, enumerates the scope and writes
   `armed`.
2. The reconciler writes `bind-operation` and `bind-vm` as the create's record names them.
3. The relay reaches the worker on the test network and writes the worker's `result`, signed with
   its own key, for the bound VM and the authorization's nonce.
4. From the deadline or a `cancel`, the reconciler writes `reconciled` each time its result
   changes.

After the worker is deleted, and after any WSL restart, retrieve in the operator's shell:

```sh
uv run --locked --offline python -m tools.provider_trials.channel retrieve --config ~/.config/rhi-provider-trials/channel.toml
```

It prints `certified check <passed|failed> cleanup <pending|clean|attention>`, or `uncertified`
and exits 1. `uncertified` means the run proves nothing. It covers: a missing or lost message (a
gap in a sender's sequence), a result for another VM than the one bound, a replayed message from
another attempt or generation, a signature that is not the sender's, and no result at all. A lost
message that arrives later is read on the next `retrieve`.

### 9. Shut down and remove the helper

Only after `retrieve` shows `cleanup clean`, and `status` on the helper agrees:

1. Stop the reconciler: `systemctl disable --now rhi-trial-cleanup`.
2. Revoke the three mailbox keys and the cleanup credential at the provider.
3. Copy what you keep of the helper's state folder and the bucket's objects into the operator's
   private state on WSL. Then delete the objects and the bucket.
4. Delete the management VM and its disks, and check the provider's listing: nothing of the
   helper remains, and nothing is still billed for it.

Never remove the helper while a result is `pending` or `attention`: it is the only thing still
watching the attempt.

### Cost

The helper and the mailbox are billed by the provider for as long as they exist. Give them an
explicit bound in the plan's `[trial.charges]` table as `helper`: the management VM's hourly price
times the hours from step 3 to step 9, rounded up to whole billing increments, plus the object
storage's minimum monthly charge. Messages are a few kilobytes each. Create the helper just
before the trial window and remove it once reconciled. A helper left running is a cost without an
end.

## Recover

**The reconciler reports `attention`.** The flags say why:

- `enumeration-failed`: the provider's API or the cleanup credential did not answer, through the
  window. The reconciler keeps trying.
- `ownership-uncertain`: a listing or a lookup showed something that is not proven to be the
  attempt's. Nothing was deleted on it.
- `deletion-unapplied`: a delete was sent, and the provider still shows the resource.
- `operation-unsettled`: the create's record never said how it ended.
- `residual-charges`: the attempt still accrues charges, or nothing could show that it does not.

**When the provider's API fails** (no timer proves a deletion then):

1. **Disable launches first.** Approve no new plan for this provider. If a run is active, `cancel`
   it ([the trials guide](provider-trials.md)). Leave the reconciler running: it resumes on its
   own when the API answers.
2. **Take the provider-local inventory.** Use the provider's own CLI or web interface from a
   trusted device, with the owner's account. List everything labelled with the attempt, the
   operation history for the attempt's create, and every disk, snapshot, backup and IP address
   in the project.
3. **Emergency stop.** If the API accepts no delete, stop the attempt's VM from the provider's
   web interface, then delete it and its disks there. Where even that fails, open a ticket with
   the provider's support and quote only the resource's identity from the provider's own console.
4. **Resolve.** Record a resolution only when the operation history shows the create final,
   including a delayed one that completed after the deadline, and the inventory shows nothing of
   the attempt, running or stopped. Then resolve the controller's attempt as
   [the trials guide](provider-trials.md) describes ("Resolve an unresolved attempt"). The
   reconciler's `attention` never releases anything by itself.

**The helper was lost or rebuilt.** Its state folder holds what it saw. Restore the folder if you
can, then start the unit again: it resumes from the same facts. Without the folder, rebuild the
helper (Act, steps 3 to 6) with the same keys if they survived, and a new reconciler on the same
configuration reads the same authorization from the mailbox. An authorization that is already
expired is held for reconciliation only: the reconciler deletes what is the attempt's, never
answers `armed` again, and keeps the original deadline. With the cleanup key lost too, the
reconciler cannot sign: go through the manual steps above.

**WSL was off during the trial.** Nothing to do on WSL. Start it, and `retrieve` (Act, step 8).

## Verify

- `retrieve` prints `certified check passed cleanup clean` for the attempt.
- The helper's `status` prints `result clean`, with the same `deadline` that the controller armed.
- The provider's listing shows nothing labelled with the attempt.
- After Act, step 9, nothing of the helper or the mailbox is left at the provider, and the
  provider's bill for the trial window stays within the plan's ceiling.
