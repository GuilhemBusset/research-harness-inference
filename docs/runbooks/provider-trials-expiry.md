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
| reconciler | the *helper*: an isolated CPU management VM in the trial's project, or a provider-native scheduled job | the `cleanup` signing key, a mailbox key that writes `cleanup/`, the plan's cleanup credential | list, look up and delete the attempt's own resources; sign `armed`, `bind-operation`, `bind-vm`, `deleting`, `reconciled` |
| relay | the helper, as a separate Linux user | the `relay` signing key, a mailbox key that writes `relay/`, a route to the worker on the test network, no provider credential | run the bound worker's one synthetic check and sign its `result` |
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
- **Before each trial:** configure the three sites for the new attempt, restart the helper's
  units and check their health (steps 5 and 6).
- **After each trial:** retrieve the result, even after a WSL restart (step 8), and settle the
  attempt in the controller's journal. Remove the helper only once the result is `clean` (step 9).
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
   from it, as the controller does, and the relay its worker channel. Until it exists, both
   helper commands fail closed with `error trial-unavailable trial` and nothing in this guide can
   run against a provider. The module's guard on WSL arms through this guide's channel
   (`expiry.RemoteGuard` over `channel.toml`), its worker channel must work on the relay's host
   without any provider credential, and its cleaner should answer `residual(attempt)` from the
   provider's billing. Without that answer the reconciler can never show `clean`: it stays
   `pending`, then `attention`, with `residual-charges`, and the owner checks the bill by hand
   (Recover).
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

On the management host, as root. `$repository` and `$commit` are the same as in the trials
guide's Act, step 4: the reviewed commit the operator host runs.

1. **Two service users, each with a private home.** Neither has a login shell or `sudo`. Each
   user's home holds its uv cache, its Python and its locked environment, outside the checkout:

   ```sh
   useradd --system --create-home --home-dir /var/lib/rhi-trial-cleanup --shell /usr/sbin/nologin rhi-trial-cleanup
   useradd --system --create-home --home-dir /var/lib/rhi-trial-relay --shell /usr/sbin/nologin rhi-trial-relay
   chmod 0700 /var/lib/rhi-trial-cleanup /var/lib/rhi-trial-relay
   install -d -m 0700 -o rhi-trial-cleanup -g rhi-trial-cleanup /etc/rhi-trial-cleanup
   install -d -m 0700 -o rhi-trial-relay -g rhi-trial-relay /etc/rhi-trial-relay
   ```

2. **uv and a read-only checkout.** Install uv at the version CI pins, for everyone and writable
   by root alone, then clone the reviewed commit, detached, readable by both users and writable by
   neither:

   ```sh
   install -d -m 0755 /opt/rhi-trial-helper
   curl -LsSf https://astral.sh/uv/0.11.28/install.sh | env UV_INSTALL_DIR=/opt/rhi-trial-helper/bin UV_NO_MODIFY_PATH=1 sh
   git clone "https://github.com/$repository.git" /opt/rhi-trial-helper/research-harness-inference
   cd /opt/rhi-trial-helper/research-harness-inference && git checkout --detach "$commit" && chmod -R go-w,a+rX .
   ```

3. **Each user's locked environment, while the host can still reach the package index.**
   `UV_PROJECT_ENVIRONMENT` puts the environment in the user's home, since the checkout is not
   theirs to write. `uv sync --locked` fetches the Python of `.python-version` and every locked
   package, by hash, as on the operator host. Then the same command, offline, must print the
   reconciler's usage line and exit 2: the environment is complete and needs no network:

   ```sh
   cd /opt/rhi-trial-helper/research-harness-inference
   for user in rhi-trial-cleanup rhi-trial-relay; do sudo -u "$user" -H env UV_PROJECT_ENVIRONMENT="/var/lib/$user/venv" /opt/rhi-trial-helper/bin/uv sync --locked; done
   sudo -u rhi-trial-cleanup -H env UV_PROJECT_ENVIRONMENT=/var/lib/rhi-trial-cleanup/venv /opt/rhi-trial-helper/bin/uv run --locked --offline python -m tools.provider_trials.cleanup
   ```

   Every helper command below runs this way, as one of the two users, from the checkout. In this
   guide, `helper <user> <module> <arguments>` stands for that, so define it once in root's
   bash shell. It sets the same import path as the relay's unit (step 6), relative to the
   checkout: a provider's relay worker channel (Nebius's) imports the worker's code from there.

   ```sh
   function helper { user=$1; shift; sudo -u "$user" -H env UV_PROJECT_ENVIRONMENT="/var/lib/$user/venv" PYTHONPATH=src:services/common /opt/rhi-trial-helper/bin/uv --directory /opt/rhi-trial-helper/research-harness-inference run --locked --offline python -m "$@"; }
   ```

   To move to another reviewed commit, `git fetch` and `git checkout --detach` the new hash as
   root, then repeat the `uv sync --locked` loop.

4. **Close the network to what each user needs.** Only `rhi-trial-cleanup` reaches the
   provider's API, and only `rhi-trial-relay` reaches the worker's test network. Both reach the
   object storage. Write `/etc/nftables.d/rhi-trial.nft` with the addresses the provider
   documents for its API and its object storage, and the test network's prefix:

   ```text
   table inet rhi_trial {
     set cleanup_to { type ipv4_addr; flags interval; elements = { <API addresses>, <object storage addresses> } }
     set relay_to { type ipv4_addr; flags interval; elements = { <object storage addresses>, <test network prefix> } }
     chain out {
       type filter hook output priority 0; policy accept;
       meta skuid { "rhi-trial-cleanup", "rhi-trial-relay" } udp dport 53 accept
       meta skuid "rhi-trial-cleanup" ip daddr @cleanup_to tcp dport 443 accept
       meta skuid "rhi-trial-relay" ip daddr @relay_to accept
       meta skuid { "rhi-trial-cleanup", "rhi-trial-relay" } drop
     }
   }
   ```

   Load it with `nft -f /etc/nftables.d/rhi-trial.nft`, and include it from
   `/etc/nftables.conf` so that it survives a reboot. The provider's own firewall for the
   management VM allows no inbound connection at all.

5. **Credentials.** Only `/etc/rhi-trial-cleanup` holds the plan's cleanup credential file, at
   the path the plan names for it. Neither folder holds the launch credential.

For a provider-native job, build the same environment into the job's image from the same commit
with `uv sync --locked`, and store the files of steps 4 and 5 in the provider's secret store,
readable by that job's identity alone.

### 4. Create the signing keys

Each party creates its own key where it runs, and prints only the public half. In the operator's
shell:

```sh
uv run --locked --offline python -m tools.provider_trials.channel keygen ~/.config/rhi-provider-trials/controller.pem
```

On the helper, as root, with `helper` from step 3:

```sh
helper rhi-trial-cleanup tools.provider_trials.channel keygen /etc/rhi-trial-cleanup/cleanup.pem
helper rhi-trial-relay tools.provider_trials.channel keygen /etc/rhi-trial-relay/relay.pem
```

Each prints `public <base64>`. Copy the public keys by hand into the other sites' configuration
files. They are not secret, but they belong in private files all the same. Three distinct keys
are required: a channel whose own key is also one of its peers' refuses to open (`ValueError`),
so a key held on WSL can never sign the cleanup path's proof. A new attempt may keep the keys.
Replace them whenever a host is rebuilt.

### 5. Configure the three sites for the attempt

All three use the same configuration format. On WSL, in the operator's private folder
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
identity = "owned-only"                    # or "broad", with constrained_interface = true
constrained_interface = false              # a TOML boolean: a text such as "true" is refused
```

`/etc/rhi-trial-relay/relay.toml` (0600, owned by `rhi-trial-relay`) has `role = "relay"`, the
relay's key files, the controller's and cleanup's public keys as peers, the state folder
`/var/lib/rhi-trial-relay/<attempt>`, and:

```toml
[relay]
plan = "/etc/rhi-trial-relay/plan.toml"    # the same approved plan file
plan_digest = "sha256:<the digest that plan printed>"
```

Each plan copy must have the approved digest: the helper refuses another one
(`error helper-config-invalid ValueError`). Check both files before you start the units:
`helper rhi-trial-cleanup tools.provider_trials.cleanup status --config /etc/rhi-trial-cleanup/helper.toml`
prints `result pending flags - deadline - last-enumeration -`, and
`helper rhi-trial-relay tools.provider_trials.channel relay once --config /etc/rhi-trial-relay/relay.toml`
prints `relayed nothing`. `error trial-unavailable trial` means the provider's trial module is
missing (Check, step 2), or the command ran without the helper function's `PYTHONPATH`.

### 6. Supervise the reconciler and the relay, and check their health

On the management host, as root, install one unit per user:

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
Environment = UV_PROJECT_ENVIRONMENT=/var/lib/rhi-trial-cleanup/venv
WorkingDirectory = /opt/rhi-trial-helper/research-harness-inference
ExecStart = /opt/rhi-trial-helper/bin/uv run --locked --offline python -m tools.provider_trials.cleanup watch --config /etc/rhi-trial-cleanup/helper.toml
Restart = always
RestartSec = 10
NoNewPrivileges = yes
ProtectSystem = strict
ProtectHome = yes

[Install]
WantedBy = multi-user.target
```

```ini
# /etc/systemd/system/rhi-trial-relay.service
[Unit]
Description = Disposable trial relay
Wants = network-online.target
After = network-online.target

[Service]
User = rhi-trial-relay
UMask = 0077
StateDirectory = rhi-trial-relay
StateDirectoryMode = 0700
Environment = UV_PROJECT_ENVIRONMENT=/var/lib/rhi-trial-relay/venv
Environment = PYTHONPATH=src:services/common
WorkingDirectory = /opt/rhi-trial-helper/research-harness-inference
ExecStart = /opt/rhi-trial-helper/bin/uv run --locked --offline python -m tools.provider_trials.channel relay watch --config /etc/rhi-trial-relay/relay.toml
Restart = on-failure
RestartSec = 10
NoNewPrivileges = yes
ProtectSystem = strict
ProtectHome = yes

[Install]
WantedBy = multi-user.target
```

Run `systemctl daemon-reload` and `systemctl enable --now rhi-trial-cleanup rhi-trial-relay`.
For each new attempt, after step 5, run `systemctl restart rhi-trial-cleanup rhi-trial-relay`.

- The reconciler ticks every 15 seconds and logs only `reconciled <result> <flags>` lines. It
  never stops by itself.
- The reconciler binds a VM only once the provider has shown it, under the identity the create's
  record names, as this attempt's in the plan's project. A VM the record names and the provider
  shows as another attempt's is never bound: the result is `attention` with `ownership-uncertain`
  at once, no check runs on it and the run stays `uncertified`.
- The relay waits until the reconciler has said `armed` and bound exactly one VM for the
  authorization, and acts only on an authorization whose plan digest and scope are those of its
  own copy of the approved plan: a relay configured for another project starts nothing. It then
  waits for that worker to be ready on the test network, starts the one synthetic check through
  the provider's worker channel, and signs the outcome, passed or failed. It logs
  `relayed result` and exits 0 once the mailbox has taken it. It records the start before it
  sends it, so it never starts a second check, even after a restart or a start whose answer did
  not come back. It starts nothing once the controller has sent `cancel`, nor while the mailbox
  holds a message of the controller that the relay could not read yet (it may be a `cancel`), nor
  at or past the deadline: all three are read again after the worker said it was ready and the
  start was recorded, and the clock once more as the last act before the start is sent, however
  late that happens. A start that was recorded and not sent is withdrawn, and the relay looks
  again at its next tick.

**Health**, on the helper as root:

```sh
helper rhi-trial-cleanup tools.provider_trials.cleanup status --config /etc/rhi-trial-cleanup/helper.toml
```

It prints `result <pending|clean|attention> flags <flags or -> deadline <time or -> last-enumeration <time or ->`.
Before the controller arms, `deadline -` is expected. Once armed, `deadline` is the fixed absolute
deadline, and `last-enumeration` is no older than a minute or so.

The only proof of health that counts for a trial is the `armed` message. The reconciler sends it
after an enumeration of the scope that succeeded and showed nothing that is not the attempt's,
signed with its own key, echoing the authorization's nonce and deadline. The controller's `arm`
waits for it and creates nothing without it, nor when it is read only after the deadline. A
`systemctl status rhi-trial-cleanup` that is not `active (running)`, or a `last-enumeration` that
stops moving after the deadline, is a missing cleanup run. Go to Recover. If the mailbox does not
answer, the reconciler goes on deleting at the deadline all the same: what it sends is kept in its
state folder and delivered, in order, once the mailbox answers.

### 7. Rehearse without a GPU (separately authorized)

Before the first GPU trial at a provider, rehearse the whole mechanism on a CPU-only shape. Each
rehearsal is its own plan, with its own attempt identity, a CPU shape, a short deadline (30
minutes) and its own spend ceiling. The owner approves each on its own (`plan`, then `approve`, in
[the trials guide](provider-trials.md)). An approval of a GPU plan never covers it. Run them one
after the other: the controller refuses a new `run` while an earlier attempt is outstanding in its
journal, so each rehearsal ends with that attempt settled on WSL.

**The first rehearsal: WSL off at the deadline.**

1. Configure the three sites for the rehearsal's attempt (step 5), restart the units, and check
   the helper's health (step 6).
2. Run the rehearsal plan as a trial ([Run one trial](provider-trials.md)). Once the controller
   shows the attempt `created`, stop WSL from PowerShell with `wsl --shutdown`, before the deadline.
3. Wait for the deadline to pass, plus five minutes, with WSL off. On the helper, `status` shows
   `result clean`, the relay's unit has logged `relayed result`, and the provider's own listing
   shows nothing labelled with the attempt. The unrelated resources in the project, such as the
   helper itself and the bucket, are still there.
4. Start WSL and retrieve the result (step 8). A CPU worker may fail the synthetic check:
   `certified check failed cleanup clean` is a successful rehearsal, `uncertified` is not.
5. Settle the attempt on WSL. The controller's journal still holds it, as `created`, since the
   controller stopped with WSL. In the operator's shell, run `status "$ref"`, then
   `reconcile "$ref"`, as the trials guide describes ("Rehearse a disconnect and a restart"). It
   finds nothing of the attempt, and the phase becomes `deleted`. If it shows `unresolved`, follow
   "Resolve an unresolved attempt" there before going on.

**The second rehearsal: the provider's API fails at the deadline.**

6. Write and approve a second rehearsal plan, with a new attempt identity. Configure the three
   sites for it (step 5): new state folders, so the first attempt's state is kept as it is.
   Restart the units and check the helper's health.
7. Run it as in step 2, and stop WSL once it is `created`.
8. Before its deadline, block the reconciler's route to the provider's API on the helper: remove
   the API's addresses from the `cleanup_to` set (`nft delete element inet rhi_trial cleanup_to { <API addresses> }`).
   From the deadline, `status` shows `result pending` with `enumeration-failed`, then
   `result attention` with `enumeration-failed` from 15 minutes after the deadline. Nothing was
   deleted.
9. Add the addresses back (`nft add element`, the same set). The next passes delete the VM, and
   `status` shows `result clean`.
10. Start WSL, retrieve the result (step 8), and settle the attempt as in step 5.

### 8. Exchange messages and retrieve the result

During a trial, the messages go one way at a time and stay in the mailbox:

1. The controller writes `arm`. The reconciler verifies it, enumerates the scope and writes
   `armed`.
2. The reconciler writes `bind-operation` as the create's record changes, and `bind-vm` once the
   provider shows the VM that record names as this attempt's own.
3. The relay reaches the bound worker on the test network and writes the worker's `result`,
   signed with its own key, for the bound VM and the authorization's nonce.
4. From the deadline or a `cancel`, the reconciler writes `reconciled` each time its result
   changes, and `deleting` for each delete the provider took from it, where the trial module
   records them (Nebius: the resource, the operation and the account that sent it).

In a normal run, WSL stays on: the controller deletes the VM itself, confirms it gone, and its
guard sends `cancel`. The reconciler looked the VM up while it was there, as soon as the create's
record named it, so it confirms the deletion from the VM's absence and reaches `clean` from the
cancellation, without waiting for the deadline. A VM it never saw stays unproven however absent:
then the result is `attention` with `operation-unsettled` (Recover). An absence found while the
create was still pending proves nothing once the create ends: the reconciler then looks every
known resource up again, and deletes what a late success delivered. A `cancel` the mailbox did
not take is kept in WSL's channel state; each later `retrieve` writes it again, the same message,
until the mailbox takes it. If it never does, the reconciler acts at the deadline anyway.

A message the mailbox does not take is kept by its sender and written later, in order. After the
worker is deleted, and after any WSL restart, retrieve in the operator's shell:

```sh
uv run --locked --offline python -m tools.provider_trials.channel retrieve --config ~/.config/rhi-provider-trials/channel.toml
```

It prints `certified check <passed|failed> cleanup <pending|clean|attention>`, or `uncertified`
and exits 1. `uncertified` means the run proves nothing. It covers: a missing or lost message (a
gap in a sender's sequence), a message listed in the mailbox that could not be read, a result for
another VM than the one bound, a VM that was never bound because the provider did not show it as
this attempt's, a replayed message from another attempt or generation, a signature
that is not the sender's, and no result at all. A lost message that arrives later is read on the
next `retrieve`. `cleanup pending` means the reconciler has not verified the inventory yet:
`retrieve` again later. If WSL's channel state is lost, `retrieve` reads back what this end sent
from the mailbox; when the mailbox does not answer during that, it keeps nothing and prints
`uncertified`, and the next `retrieve` reads it all back again.

### 9. Shut down and remove the helper

Only after `retrieve` shows `cleanup clean`, `status` on the helper agrees, and the controller's
attempt is settled on WSL (step 7, step 5). After a normal run that is minutes after the
controller's own cleanup (step 8); after a run WSL did not finish, it is after the deadline. The
reconciler publishes `clean` even if it stopped between saving the result and sending it: a
restarted unit sends it on its first tick.

1. Stop both units: `systemctl disable --now rhi-trial-cleanup rhi-trial-relay`.
2. Revoke the three mailbox keys and the cleanup credential at the provider.
3. Copy what you keep of the helper's state folders and the bucket's objects into the operator's
   private state on WSL. Then delete the objects and the bucket.
4. Delete the management VM and its disks, and check the provider's listing: nothing of the
   helper remains, and nothing is still billed for it.

Never remove the helper while a result is `pending` or `attention`: it is the only thing still
watching the attempt. The one exception is an `attention` the owner has resolved by hand (Recover,
"When the provider's API fails", step 4): keep the provider's inventory and operation history
that showed the attempt gone with the helper's state folder (step 3 below), then remove it.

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
  attempt's. Nothing was deleted on it. It is reported as soon as it is seen, also before the
  deadline (the health check at `arm`, or the VM that the create's record names), and it stays
  until the owner has resolved the attempt, whatever the provider shows later.
- `deletion-unapplied`: a delete was sent, and the provider still shows the resource.
- `operation-unsettled`: the create's record never said how it ended, or it named a VM the
  reconciler never saw while it was there (the helper was down for the whole run). Check the
  provider's operation history and inventory for the attempt by hand, then resolve as below.
- `residual-charges`: the attempt still accrues charges, or nothing could show that it does not.
  With no charge reader in the trial module, check the provider's bill for the attempt by hand
  after the inventory is empty, then resolve as below.
- `cleanup-unsupported`: the helper was started with a cleanup path that is not supported (a
  broad identity without `constrained_interface = true`, or a local mechanism). It makes no
  provider call through it. Restore the supported configuration and restart the unit: the passes
  resume.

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
helper (Act, steps 3, 5 and 6) with the same keys if they survived, and a new reconciler on the same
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
