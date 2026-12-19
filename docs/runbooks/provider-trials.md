# Provider trials: the operator host, the offline doctor and one trial

A provider trial qualifies an external GPU site, UpCloud or Nebius, before any student uses it
([design](../design/external-coursework-gpus.md), sections 5 to 7). The trials are run by the
operator from the owner's existing Ubuntu host under WSL2, outside CI/CD. Nothing in the pipeline
starts one.

This guide sets that host up once, and recovers it after a terminal loss, a Windows sleep, a
`wsl --shutdown` or a reboot. Its first command is the **offline doctor**,
`uv run --locked python -m tools.provider_trials doctor --profile <profile>`. It checks the host and one profile, and
it reads no secret and opens no connection. The probes, `probe upcloud` and `probe nebius`, are
dispatched to their modules: each is its provider's read-only preflight, set up and run with
its own guide, [UpCloud's](provider-trials-upcloud.md) and [Nebius's](provider-trials-nebius.md).
A probe whose module is missing fails closed with `error probe-unavailable probe`.

It then runs **one trial** from an owner-approved plan, under a supervisor that outlives the
terminal (Act, "Run one trial"), and rehearses a disconnect and a restart offline first. A trial
is dispatched to its provider's module, `upcloud_trial` ([UpCloud's guide](provider-trials-upcloud.md),
"Run one private GPU trial") or `nebius_trial` ([Nebius's guide](provider-trials-nebius.md),
"Run one trial"). A module that is missing fails closed with `error trial-unavailable trial` and
consumes nothing.

**The boundary.** The trials run as one dedicated Linux user, the *operator* (here `rhi-trials`).
That user owns:

- a clean checkout of a reviewed commit, which agents cannot modify;
- the private profiles;
- the private state;
- the credentials the probes will read.

All of this lives on the distribution's Linux file system, outside the checkout and outside every
Windows mount (`/mnt/...`). A file mode cannot keep apart two processes of the same user, so no
agent ever runs as the operator. No agent is given a shell, `sudo`, a terminal or a socket of the
operator's process. The operator's tools stay out of agents' reach in the same way
([evaluation](agent-session-evaluation.md) draws the same line for its driver).

The Windows account that runs WSL is trusted. Whoever signs in to it can become any Linux user of
the distribution (`wsl -u root`) and can read its virtual disk. Only the owner signs in to it, and
no agent runs a Windows program under it.

The host controls a trial, and it may stop at any time. It is never what bounds a disposable
GPU: each trial's deadline and the provider-side cleanup do that (design, section 5, "Loss of AWS
or a site"). Stopping this host leaves cleanup to run, and removing state here never replaces it.
[The expiry guide](provider-trials-expiry.md) sets up that cleanup, its private mailbox and its
site-local helper, and retrieves a trial's result after this host restarts.
[The worker guide](provider-trials-worker.md) prepares, stages and verifies the bundle the GPU VM
runs its one engine check from, and removes it after the trial. Once both trials have ended,
Act, "Compare the two trials and record the decision", compares their evidence offline and walks
the owner through one scrubbed decision per provider.

**How the steps are written.** The block before each command says which account runs it: the
owner's own Linux account, which has `sudo`, or the operator's shell, which you open from it with
`sudo -iu rhi-trials`. Commands in the operator's shell run from the checkout's root,
`~/research-harness-inference`, unless they `cd` there first. The commands use shell variables of
your own:

- `$commit`: the reviewed commit of `main` that you trial, a full 40-hex hash;
- `$agent_user`: the Linux user your coding agents run as;
- `$repository`: the repository's `owner/name` on GitHub.

Never type a credential into a command, an argument or the shell's history. Never paste a
profile, the state folder or a provider's message into an issue, a pull request, a chat or CI.

## When

- **Once, before the first trial on this host**, and again after the distribution is reinstalled
  or restored.
- **Before every probe**: the doctor is the first step of each trial session.
- **After a terminal loss, a Windows sleep, a `wsl --shutdown` or a reboot**: see Act, "Recover".
- **When the doctor reports a finding**: the table in Act, step 6, says what to fix.
- **After both providers' trials have ended, however each ended**: Act, "Compare the two trials
  and record the decision".

## Check

1. **The Windows side, from the owner's Windows account.** WSL2 runs a distribution of Ubuntu
   whose Linux file system holds the home folders. The owner alone signs in to this Windows
   account. Under it, no agent runs a Windows program, and no other person holds a session. In
   PowerShell, `wsl --version` shows WSL 2.0 or later, and `wsl --list --verbose` shows the
   distribution at version 2.
2. **systemd runs in the distribution**
   ([Microsoft](https://devblogs.microsoft.com/commandline/systemd-support-is-now-available-in-wsl/)).
   In the owner's Linux shell, this prints `systemd`:

   ```sh
   ps -p 1 -o comm=
   ```

3. **The clock is synchronised.** This prints `yes`:

   ```sh
   timedatectl show --property=NTPSynchronized --value
   ```

   A Windows sleep can leave the WSL clock behind. A wrong clock breaks TLS during setup, and it
   breaks the relative times a trial records.
4. **Storage.** The operator's home is on the distribution's own file system, never under `/mnt`.
   It has room for the checkout, its environment and uv's cache: about 3 GiB. The doctor also
   requires 512 MiB free in the state folder.

   ```sh
   df -h --output=source,fstype,avail ~
   ```

   The type shows `ext4`, not `9p` or `drvfs`.
5. **Network, for setup only.** Each setup step below fetches what it installs, over outbound HTTPS:

   | Step | What it fetches, and from where |
   | --- | --- |
   | Act, step 1 | Ubuntu's packages (`git`, `ca-certificates`, `curl`) from the distribution's mirrors |
   | Act, step 3 | uv's pinned release, from `astral.sh` and GitHub's release downloads |
   | Act, step 4 | The repository, from `github.com` |
   | Act, step 4 | `uv sync --locked`: the Python of `.python-version` from GitHub's release downloads, and every locked package, by hash, from `pypi.org` and `files.pythonhosted.org` |

   Behind a proxy, set `HTTPS_PROXY` in the shell for these steps only. Name resolution is WSL's,
   in `/etc/resolv.conf`. Check that both sites answer before you start:

   ```sh
   curl -sSfI https://pypi.org/simple/ > /dev/null && curl -sSfI https://github.com/ > /dev/null && echo reachable
   ```

   **The doctor itself needs no network.** It reads local files and local system state only. The
   doctor runs with `--offline` below, so uv stops rather than downloading anything that is
   missing. A probe needs its provider's API: [UpCloud's guide](provider-trials-upcloud.md) and
   [Nebius's](provider-trials-nebius.md) name it. Nothing in this guide does.

## Act

### Set up the host (once)

1. **Prepare the distribution, in the owner's Linux shell.** Install the packages:

   ```sh
   sudo apt-get update && sudo apt-get install --yes git ca-certificates curl
   ```

   Then turn on systemd and turn off Windows interoperability. With interoperability on, any
   process of the distribution, an agent's included, could start `wsl.exe -u root` and become any
   user. Edit `/etc/wsl.conf` with `sudoedit` so that it holds:

   ```ini
   [boot]
   systemd = true

   [interop]
   enabled = false
   appendWindowsPath = false
   ```

   Then restart the distribution from PowerShell with `wsl --shutdown`, and open it again. If your
   agents need Windows programs, run them in another distribution. Never turn interoperability
   back on in this one.
2. **Create the operator, in the owner's Linux shell.** The operator has no password and no
   `sudo`, and is in no group of yours. Its home is closed to everyone else:

   ```sh
   sudo useradd --create-home --shell /bin/bash --user-group rhi-trials
   sudo chmod 0700 ~rhi-trials
   ```

   The agents' user must not reach the operator. Neither the `sudo` group nor a rule in
   `/etc/sudoers.d/` may let `$agent_user` run anything without a password. List the user's rules:

   ```sh
   sudo -l -U "$agent_user"
   ```

   The output says that the user may not run `sudo`, or lists rules with no `NOPASSWD`. If agents
   run as your own account, your `sudo` asks for your password every time, and you never type it
   in an agent's terminal. Open the operator's shell only from the owner's account, with
   `sudo -iu rhi-trials`.
3. **Install uv for the operator, in the operator's shell.** Install the version CI pins
   (`.github/workflows/ci.yml`), in the operator's `~/.local/bin`. This needs no administrator and
   installs nothing system-wide:

   ```sh
   curl -LsSf https://astral.sh/uv/0.11.28/install.sh | sh
   . "$HOME/.local/bin/env"
   uv --version
   ```

   The installer writes `~/.local/bin/env`, which puts `~/.local/bin` on the `PATH`. Sourcing it
   makes `uv` available in this shell at once. A new login shell of the operator finds it without
   that step.

   No provider's CLI is installed, globally or otherwise. A probe is Python code of the checkout,
   with the provider SDKs that `uv.lock` pins (Nebius's, for its gRPC API).
4. **Clone the pinned checkout, in the operator's shell.** Check out the reviewed commit, detached,
   and close the checkout to everyone else:

   ```sh
   git clone "https://github.com/$repository.git" ~/research-harness-inference
   cd ~/research-harness-inference && git checkout --detach "$commit" && chmod -R go-w . && uv sync --locked
   ```

   The checkout is the operator's and nobody else can write to it. Agents work in their own
   clones. To move to another reviewed commit, run `git fetch` and then `git checkout --detach`
   with the new hash, never an edit in place. The doctor refuses a checkout with local changes.
5. **Write a placeholder profile per provider, in the operator's shell.** Each profile is one
   provider's table of `tools/provider_trials/example.toml`. It goes in a 0600 file under a 0700
   folder of the operator's. The state folder is made the same way. Ubuntu's default umask lets
   the operator's group write in new folders, and the doctor refuses a profile or state folder
   whose parent others may change. So the block first sets a private umask, then removes group
   and other write access from the parents, which `install -d` or the uv installer may already
   have created:

   ```sh
   umask 077
   install -d -m 0700 ~/.config/rhi-provider-trials ~/.local/state/rhi-provider-trials
   chmod go-w ~/.config ~/.local ~/.local/state
   install -m 0600 /dev/null ~/.config/rhi-provider-trials/upcloud.toml
   install -m 0600 /dev/null ~/.config/rhi-provider-trials/nebius.toml
   sed -n '/^\[upcloud\]/,/^$/p' tools/provider_trials/example.toml > ~/.config/rhi-provider-trials/upcloud.toml
   sed -n '/^\[nebius\]/,$p' tools/provider_trials/example.toml > ~/.config/rhi-provider-trials/nebius.toml
   ```

   Leave the values in angle brackets as they are until the provider's guide fills them in
   ([UpCloud](provider-trials-upcloud.md), Act, step 2). The doctor reports each
   one as a `notice placeholder`, and a probe refuses them. When a value is filled in, the
   operator edits the file with an editor, and never by `echo` or an argument.
   `credential_file` is the absolute path of a 0600 file in the same private folder. It is only
   a reference: the doctor looks at the file's owner and mode, never its content. Keep the
   deadline and the cost limits at or under the caps that `tools/provider_trials/config.py`
   holds: 240 minutes, $20 an hour and $100 a trial.
6. **Run the offline doctor, in the operator's shell, once per profile:**

   ```sh
   cd ~/research-harness-inference && uv run --locked --offline python -m tools.provider_trials doctor --profile ~/.config/rhi-provider-trials/upcloud.toml
   cd ~/research-harness-inference && uv run --locked --offline python -m tools.provider_trials doctor --profile ~/.config/rhi-provider-trials/nebius.toml
   ```

   It prints one line per finding, `error <code> <field>` or `notice <code> <field>`, then
   `doctor: passed` (exit 0) or `doctor: failed` (exit 1). A line never holds a value, a path or
   a message. A refused command line prints `usage-refused`, `url-argument-refused` or
   `credential-argument-refused` and exits 2.

   | Finding | Fix |
   | --- | --- |
   | `unsafe-permissions profile`, `credential_file` or `state` | `chmod 0600` the file, `chmod 0700` its folder or the state folder. If the state folder is already 0700, its parent is the cause: `chmod go-w ~/.local/state`. Both change modes only, never content |
   | `unsafe-permissions checkout` | `chmod -R go-w ~/research-harness-inference` |
   | `operator-access-missing <field>` | The operator cannot read the file or write in the folder: `chmod 0600` the file, `chmod 0700` the folder |
   | `wrong-kind <field>` | A file where a folder belongs, or the reverse. The state folder, and its `runs` folder, must be real folders, not links: see "Recover" before you move anything |
   | `path-unusable <field>` | The path cannot be looked up, for example a name too long: give the profile a short path under `~/.config` |
   | `wrong-owner <field>` | The file is not the operator's: recreate it as the operator, as in step 5. Never `chown` a file someone else wrote |
   | `tracked-path <field>` | The path is in the checkout or in another git work tree: move it under `~/.config` or `~/.local/state` |
   | `shared-path <field>` | The path is on a Windows or network mount: move it to the Linux file system |
   | `missing-path <field>` | Create it as in step 5. For the state folder, see "Recover" first |
   | `storage-low state` | Free space on the distribution's disk. Never by removing the state folder |
   | `checkout-modified checkout` | A change, an untracked file, or an ignored file under `tools/provider_trials/` other than `__pycache__`: see them with `git status --untracked-files=all --ignored`, then return to `$commit` as in step 4. A probe runs only the pinned commit's code |
   | `missing-prerequisite uv`, `git`, `systemd` or `clock` | Steps 1 and 3, or "Clock" below |
   | `bound-invalid <field>`, `invalid-value <field>`, `missing-field <field>`, `unknown-field profile` | Fix the profile against `tools/provider_trials/example.toml` |
   | `url-value-refused <field>`, `credential-inline-refused credential_file` | A profile names no URL and holds no credential: put the credential in its own file and its path in the profile |

### Run one trial

A trial runs exactly one attempt that the owner approved: one scope, one site, one single-GPU
shape, the approved image and model, a price and billing increment, a maximum duration, an
absolute expiry and a spend ceiling that includes a cleanup allowance. The controller
(`tools/provider_trials/controller.py`) then runs without anyone: preflight, arming the
provider-side expiry, one create, readiness, the synthetic check, result collection, shutdown and
inventory reconciliation. Its journal, in `~/.local/state/rhi-provider-trials/trials/`, allows one
outstanding attempt at a time across both providers. Each approval is used once.

**The ceiling is no billing cap.** Preflight refuses a plan whose worst case, which rounds the
maximum duration up to whole billing increments and adds every other charge's bound and the
cleanup allowance, exceeds the ceiling. While the trial runs, it shuts down early before the next
increment would pass the ceiling. Nothing here can stop a provider's billing: an outage at the
provider, or a delete that the provider does not carry out, can still incur charges. The
provider-side expiry and its own billing alerts are the backstops.

1. **Write the plan, in the operator's shell.** Copy the example to a private file, then fill it
   in with an editor:

   ```sh
   umask 077
   install -m 0600 tools/provider_trials/example-plan.toml ~/.config/rhi-provider-trials/plan.toml
   ```

   Each `attempt` is new: an attempt identity is approved once, ever. The two credential files are
   0600 files in the same private folder. The cleanup credential may only list and delete, and
   needs no launch authority. Give every charge in `[trial.charges]` an explicit bound. A charge
   without one is an uncertain cost, and the plan is refused.
2. **Review the exact plan, in the operator's shell:**

   ```sh
   uv run --locked --offline python -m tools.provider_trials plan --plan ~/.config/rhi-provider-trials/plan.toml
   ```

   It prints `digest sha256:...`, then `estimate_usd <worst case> ceiling_usd <ceiling>`, then
   `plan: passed`. Read the plan file itself, and compare the estimate with what the owner agreed
   to. A finding such as `plan-expired plan`, `estimate-exceeds-bounds plan` or
   `cost-uncertain plan` means that the file must be fixed, never approved as it is.
3. **Authorize it, in the operator's shell, at a terminal:**

   ```sh
   uv run --locked --offline python -m tools.provider_trials approve --plan ~/.config/rhi-provider-trials/plan.toml
   ```

   Retype the digest that `plan` printed. Approval records a frozen copy of the plan and prints
   `trial <ref> <provider> pending`. Keep `<ref>`, a 16-hex private reference, in the operator's
   own notes, never in an issue, a pull request or a chat. Edits to the file after this change
   nothing: a run uses the frozen copy, and refuses it as `plan-changed` if its digest no longer
   matches. For another plan, `cancel <ref>` withdraws this approval, and a new attempt is
   approved. Without a terminal, or with another digest, the approval fails with
   `operator-confirmation-missing plan`.
4. **Keep WSL running, from the owner's Windows account.** WSL stops the distribution, and every
   process in it, a while after its last terminal closes. A hidden WSL process keeps it running
   for the trial. In PowerShell:

   ```powershell
   $keepalive = Start-Process wsl.exe -ArgumentList '--distribution', '<distribution>', '--exec', 'sleep', 'infinity' -WindowStyle Hidden -PassThru
   ```

   Also set Windows to never sleep while on power, for the length of the trial. When the trial
   ends, run `Stop-Process -Id $keepalive.Id` and restore the sleep setting.
5. **Start the supervisor, from the owner's Linux shell.** The trial runs as the operator in a
   transient systemd unit. Closing the terminal does not stop it, and it is never restarted by
   itself:

   ```sh
   operator_home=$(getent passwd rhi-trials | cut -d: -f6)
   sudo systemd-run --unit=rhi-trial --uid=rhi-trials --gid=rhi-trials --collect --property=UMask=0077 \
     --working-directory="$operator_home/research-harness-inference" \
     "$operator_home/.local/bin/uv" run --locked --offline python -m tools.provider_trials run upcloud
   ```

   Use `nebius` for the other provider. `run` takes the provider and nothing else. It consumes the
   one pending approval for that provider, and refuses with `approval-missing journal` or
   `approval-ambiguous journal` when there is not exactly one, or with
   `attempt-outstanding journal` while another attempt, for either provider, is not settled. uv's
   `--offline` only stops uv from downloading packages: the trial module reaches its provider's
   API. Follow it with `sudo systemctl status rhi-trial` and `sudo journalctl -u rhi-trial`. The
   unit prints only codes, phases and the reference. In the operator's shell, `status` shows the
   journal:

   ```sh
   uv run --locked --offline python -m tools.provider_trials status "$ref"
   ```

   The phases, in order, are `consumed`, `submitting`, `created`, `ready` and `cleanup-pending`.
   A run ends in one of these phases:

   | Phase | Meaning |
   | --- | --- |
   | `deleted` | Created, its operation ended, each resource confirmed gone by the provider's lookup by identity, and a later listing shows nothing of the attempt. With `"outcome": "passed"` in its summary, the trial passed |
   | `cancelled-before-dispatch` | Nothing was submitted. `reason` names the refusal or the cancellation |
   | `rejected` | The provider refused the create without allocating anything |
   | `unresolved` | Something of the attempt may still exist, and it may still be billed: see "Resolve an unresolved attempt" |

6. **Cancel, in the operator's shell:**

   ```sh
   uv run --locked --offline python -m tools.provider_trials cancel "$ref"
   ```

   A pending approval is withdrawn (`withdrawn`) and never runs. A running attempt shows
   `cancel-requested`. The controller stops at its next poll, during readiness or the synthetic
   check, and never starts the check once cancelled. Then it cleans up. Look again with `status`
   until the phase is `deleted` or `unresolved`.
7. **Retrieve the private result, in the operator's shell.** `status` prints
   `evidence runs/<file>` and the summary. The evidence, in
   `~/.local/state/rhi-provider-trials/runs/<file>`, holds the scope, the times, the costs and the
   check's transcript. Read it there, with `less`, and never copy it out of the operator's
   account. Only the summary's allow-listed fields (the provider, each stage's outcome, relative
   times and counts) may be shared, and only by the owner. If the run printed
   `state-unsafe state`, the evidence could not be written: there is no summary, the run failed
   whatever the phase says, and the phase still tells whether cleanup finished. Fix the state
   folder (run the doctor) before the next trial.

### Rehearse a disconnect and a restart (offline)

Rehearse before the first trial on this host, and after the host's setup changes. The rehearsal
uses the same controller, journal and commands, against a fake provider whose inventory is kept on
disk (`tools/provider_trials/rehearsal.py`). It opens no connection and bills nothing. Its journal,
evidence and inventory are kept in `~/.local/state/rhi-provider-trials/rehearsal/`, apart from the
real journal. Its fake server takes ten minutes to become ready, which leaves time to disconnect.
Below, `rehearsal` before a command's words stands for
`uv run --locked --offline python -m tools.provider_trials.rehearsal`.

1. **Run the controller's tests, in the operator's shell.** These include the restart,
   cancellation and lost-reply cases, all on fake time:

   ```sh
   uv run --locked --offline pytest -p no:cacheprovider tools/provider_trials
   ```

2. **Approve a rehearsal attempt, in the operator's shell.** This prints
   `trial <ref> upcloud pending`. Set `ref` to that reference:

   ```sh
   uv run --locked --offline python -m tools.provider_trials.rehearsal approve
   ```

3. **Start it under the supervisor, from the owner's Linux shell,** with the keep-alive of step 4
   above running:

   ```sh
   operator_home=$(getent passwd rhi-trials | cut -d: -f6)
   sudo systemd-run --unit=rhi-trial-rehearsal --uid=rhi-trials --gid=rhi-trials --collect --property=UMask=0077 \
     --working-directory="$operator_home/research-harness-inference" \
     "$operator_home/.local/bin/uv" run --locked --offline python -m tools.provider_trials.rehearsal run
   ```

4. **Close every WSL terminal, then open a new one.** `sudo systemctl status rhi-trial-rehearsal`
   still shows the unit active, and in the operator's shell this prints
   `trial <ref> upcloud created`:

   ```sh
   uv run --locked --offline python -m tools.provider_trials.rehearsal status "$ref"
   ```

5. **Stop WSL within the ten minutes,** in PowerShell with `wsl --shutdown`, then open the
   distribution and the operator's shell again. The unit is gone and nothing restarted it.
   `rehearsal status "$ref"` still prints `trial <ref> upcloud created`: the journal kept the
   attempt, and the fake's inventory kept its server.
6. **Pick it up, in the operator's shell.** `rehearsal reconcile "$ref"` lists the fake server by
   the attempt's identity, deletes it and prints `trial <ref> upcloud deleted`. A second
   `rehearsal reconcile "$ref"` changes nothing.
7. **Rehearse a cancellation.** Repeat steps 2 and 3, then run `rehearsal cancel "$ref"` while the
   phase is `created`. Within a minute, `rehearsal status "$ref"` prints `deleted` and
   `reason cancelled`.

A real trial interrupted in the same way is picked up the same way, with the real commands:
`status "$ref"`, then `reconcile "$ref"`. Neither needs launch authority or an unexpired plan:
both use the cleanup credential alone. While the attempt is outstanding, every new `run`, for
either provider, is refused.

### Resolve an unresolved attempt

A trial is `unresolved` when nothing proves that what it may have created is gone. It is never
released by a timeout or by an empty list alone. `reason` says why:

- `create-uncertain`: the create's reply was lost, and its record shows no conclusive answer;
- `cleanup-unresolved`: when the cleanup deadline came, a resource was still listed, the
  provider's lookup still found one or did not answer for it, the create was still pending, or
  nothing showed that the create had ended and which resource it made (a success whose record
  names no resource, after a lost reply, is never released on listings alone, and neither is a
  create whose record could not be read, even when its reply named the server and that server
  is deleted);
- `cleanup-blocked`: the scope changed, the cleanup credential no longer works, the listing for
  the attempt also showed something that is not the attempt's, or a resource identity the attempt
  knew now names something that is not the attempt's, at its lookup or at the moment of its
  deletion. Cleanup never goes to another scope, and never deletes what is not the attempt's.
  What such a listing showed of the attempt is kept in the journal, and the next `reconcile`
  looks each of those resources up by its own identity.

1. Run `reconcile "$ref"` in the operator's shell. It reads the original create's record, lists
   the plan's scope for the attempt's identity, deletes what it finds and polls for up to 15
   minutes. A late success is deleted, never created again. For `cleanup-blocked`, first restore a
   working cleanup credential at the same path, for the same scope. Never point the plan or the
   credential at another scope.

   `status` and `reconcile` print `observed operation <status> listed <count>`: the cleaner's last
   answers, and `unconfirmed <count>` for the attempt's resources that the provider's last lookup
   still found or did not answer for. Every resource a listing showed once is kept in the journal
   and counted until its own lookup confirms it gone, even when later listings omit it. A delete
   sent is not a deletion, and deleting one resource (a volume) proves nothing about the create
   of another (the server). While the create is `pending`, or either count is above zero, the
   provider itself shows the attempt alive. `reconcile` keeps it outstanding and does not ask for
   a resolution: run it again later, until the operation has ended and its resources are deleted.

   Once the provider has shown the create `pending`, the journal keeps `pending` until the
   provider's record says how the create ended, succeeded or rejected. A record that later cannot
   be read, or is no longer found, changes nothing, and neither does a restart or an empty
   inventory: a create that is still running can make its resource after everything looked gone.
   No command overrides this. If the record cannot be read, restore access to it (step 1) and
   run `reconcile` again once the provider's operation history (step 2) shows the create ended.
   If the provider never serves that record again, the attempt stays `unresolved` and no other
   trial is admitted. That is the safe outcome, and what follows is the owner's decision.

   A create whose record was never read (`observed operation unknown`, or `-`) is not released by
   `reconcile` on its own either, whatever the create's reply named and however empty the
   inventory: the provider may answer with a server's identity while the create is still running.
   `reconcile` deletes what it finds, keeps the attempt outstanding and the expiry guard armed, and
   releases it once the record says the create succeeded or was rejected. Until then, only the
   resolution of step 3 releases it, after the provider's operation history shows the create ended.
2. If it stays `unresolved`, check the provider's own records, in its console as the owner, for
   the plan's scope: the operation or audit history for a create carrying the attempt's identity,
   the inventory (servers, volumes, addresses, images) for anything labelled with it, and the
   billing for the trial's hours. Delete there anything left of the attempt, in that scope only.
3. When the provider's records show nothing of the attempt left, run `reconcile "$ref"` again at a
   terminal and retype the reference when asked. The phase becomes `resolved-by-operator`, and the
   next approval may run. It only asks when its own answers show neither a pending create, nor a
   listed resource, nor an unconfirmed one. A delayed create can still land after the console
   looked empty, so check that its operation has ended, not just that the inventory is empty.

**A lost journal.** If `status` or `run` prints `journal-damaged journal`, the journal was
initialized and is now missing, unreadable, or inconsistent with itself (a record whose phase
its history does not lead to, or whose provider is not its plan's). The `trials.initialized`
marker beside `trials/` also shows when the whole folder is gone. Every create is refused until it
is reconciled. Never delete or edit anything under `trials/`, nor the marker. Check the
provider's records, as in step 2, for every attempt in the operator's notes, then run
`reconcile "$ref"` at a terminal with the last reference and retype it. The damaged file is kept
beside the new journal as `journal.json.damaged-<suffix>`.

### Compare the two trials and record the decision

The two trials are run apart, and each ends with its own private evidence. A site can be blocked
at any step, for example by access, quota, stock or a refused create. That is an outcome to record,
never a reason to stop the other site's trial. The comparison reads both evidence files offline
and prints fixed words only. It never ranks the providers. The owner then decides, per provider,
and records that decision, scrubbed, on the tracking issue.

1. **Walk through both sites, in this order.** Each site follows its own guide's order, and none
   of its steps is skipped because the other site passed or failed. Nothing billable is set up
   for a site before its owner authorization, its guide's first step of the trial:
   1. This guide, Act, "Set up the host" (the doctor passes for each profile), then "Rehearse a
      disconnect and a restart". Both are offline and create nothing at a provider.
   2. [UpCloud's guide](provider-trials-upcloud.md): its Check and its Act, which give the probe
      read-only access, then its Verify, step 1, the read-only probe, and step 2, its decision.
      Only on **proceed**: "Before any write", then "Run one private GPU trial", from step 1,
      "Authorize the setup, before anything is created", to step 13. That guide sends you to
      [the expiry guide](provider-trials-expiry.md) and [the worker guide](provider-trials-worker.md)
      at its steps 4 to 9, after that authorization, for the helper, the mailbox and the bundle of
      its own attempts: follow them there, and only for those steps.
   3. [Nebius's guide](provider-trials-nebius.md), in the same way: its Check and Act, its Verify,
      steps 1 and 2, then, only on **proceed**, "Before any write" and "Run one trial", from step
      1, "Authorize the setup costs first", to step 11. Its step 4 sends you to the expiry and
      worker guides, and its steps 6 and 8 to the expiry guide again, each after that
      authorization; its step 7 authorizes the GPU attempt.

   Then pick, for each site, the one evidence file that shows how far it got. Both are in
   `~/.local/state/rhi-provider-trials/runs/`, and in the operator's shell you set
   `upcloud_evidence` and `nebius_evidence` to them:
   - **After a GPU attempt**, whatever its end, the trial's: `status "$ref"` prints
     `evidence runs/<file>`.
   - **When the site has no trial evidence** (its probe's decision was **blocked** or
     **inconclusive**, its plan was never approved, or `status` prints no `evidence` line because
     the attempt was refused before it ran), its last read-only probe's. A probe writes one file and prints no name: right after
     the probe, `ls -t ~/.local/state/rhi-provider-trials/runs/ | head -n 1` names it. The
     comparison shows it as `evidence <provider> read-only-probe`: what the provider said, a
     shortage as `no-supply`, a refusal as `denied`, with the GPU stages `unmeasured`.
   - **When the site was never probed**, no file: leave its option out.
2. **Compare, in the operator's shell:**

   ```sh
   uv run --locked --offline python -m tools.provider_trials.compare --upcloud "$upcloud_evidence" --nebius "$nebius_evidence"
   ```

   It reads the two files and nothing else. It prints, per provider:
   - `site <provider> present`, `missing` or `unreadable`, and `evidence <provider> trial`,
     `read-only-probe`, `synthetic` or `none`;
   - `stage <provider> <stage> <category>`, in order: for a trial, `preflight`, `create`, `boot`,
     `engine` and `cleanup`; for a probe, `preflight` and `quota`, then the trial's stages after
     the preflight; and any other stage the file records, such as `release`. The category is
     `observed`, `denied`, `unsupported`, `no-supply`, `failed` or `unmeasured`. A stage that
     never ran is `unmeasured`, never `failed`. A stage recorded twice shows its record that did
     not pass;
   - `hardware <provider> <gpu> <count>`, or `hardware <provider> unmeasured`;
   - `cleanup <provider> settled`, `unresolved`, `unmeasured` or `nothing-created` (a probe's),
     and `charges <provider> bounded-estimate`, `unknown` or `nothing-created`.

   Then each finding, the `unproven` lines, `ranking none` and the verdict. `verdict comparable`
   (exit 0) means only this: both sites have complete, real trial evidence of one release, one setting
   and one GPU, with cleanup settled and the worst case within the ceiling. Any finding gives
   `verdict not-comparable` (exit 1). A refused command line exits 2.

   | Finding | Meaning |
   | --- | --- |
   | `report-missing`, `report-unreadable` | No evidence for that site, or a file that is not one evidence record of that provider |
   | `synthetic-evidence` | The rehearsal's evidence (its attempt, its scope, its placeholder release or its `rehearsal` folder) or a fixture's, from neither the controller nor a probe. It illustrates the format and qualifies nothing |
   | `incomplete-evidence` | A stage is not `observed`. A probe's evidence always is: it never reaches a GPU |
   | `release-unrecorded`, `settings-unrecorded`, `hardware-unmeasured` | The evidence does not show the release, the shared settings or the GPU. The GPU is read from the shape only once that site's preflight was observed |
   | `release-mismatch`, `settings-mismatch`, `hardware-mismatch` | Both sites show one, and they differ: another image or model, another maximum duration, or another GPU or count |
   | `cleanup-unresolved` | The attempt is not `deleted`, `rejected` or `cancelled-before-dispatch`, fewer resources were deleted than made, or a stage says cleanup is pending or the teardown did not pass. A stopped resource still bills |
   | `charges-unknown` | No numeric worst case within the ceiling, or something may still bill |

   A finding is a result, and it is recorded as one. Settle what can be settled first ("Resolve
   an unresolved attempt", each site's reconcile and inventory steps), then compare again. Never
   edit an evidence file, and never compare a rehearsal's evidence in place of a trial's.
3. **Reconcile the costs privately, as the owner.** The evidence holds the plan's worst case,
   never a charge. For each provider, read the invoice and the usage for the trial window in the
   provider's own billing pages: UpCloud's guide, step 12, "The private charge check", and Nebius's
   guide, step 10. Compare them with the `estimate_usd` and `ceiling_usd` that `plan` printed.
   Include every setup resource: the helper, its disks, the network, the buckets, the bundle and
   the fixture. Keep the figures in the operator's private notes. The tracking issue gets one
   word per provider: **within**, **over** or **unresolved**. While anything of an attempt may
   still be billed, the word is **unresolved**.
4. **Record the decision**, per provider, with the template below.

### What a trial measures, and what it does not

A trial measures, for one VM at one site:

- **readiness**: the `boot` stage, the relay's `ready` once the attested worker answered;
- **the device**: the worker's device check of the whole card ([worker guide](provider-trials-worker.md),
  step 8), inside the `engine` stage;
- **the private transport**: no public interface on the VM, the mailbox's refusals and the served
  bundle's read-back (each site guide's private record of the channel);
- **expiry**: the provider-side cleanup, which deletes the attempt with this host off, as proven
  by each site's rehearsal without a GPU;
- **the contract**: `test_inference`, `test_health`, `test_metrics` and `test_bearer_secret`, and
  `retrieve`'s `certified check passed`;
- **teardown**: the `cleanup` stage, the phase `deleted`, each site's inventory at zero and its
  setup resources removed.

The comparison reads only the evidence file: readiness, the device and the contract (the `boot`
and `engine` stages), and teardown. The private transport and expiry come from each site guide's
private record. No trial proves any of the following, and no comparison can
([design](../design/external-coursework-gpus.md), sections 6 and 7):

- **the AWS relay**: no trial routes a request through the gateway, or sends heartbeats and
  metrics to AWS;
- **full-class capacity**: one VM is not twelve replicas, which only the combined rehearsal shows;
- **data approvals**: a trial sends synthetic requests only, and no approval to process students'
  data at either provider exists;
- **cost parity**: one attempt's charges are not the class's total cost, compared with AWS
  invoice by invoice, every extra included.

A passed trial is therefore never an approval to enable a site.

### The decision template

One comment on the tracking issue per provider, written by the owner after reading both private
reports. Copy the compare output's fixed lines exactly. Write only the words the template offers.
Never write an ID, a name, an address, the region or zone, the shape, a price, a currency, a
reference, an evidence file or its path, or a provider's message:

```text
Provider trial decision: <upcloud or nebius>
Commit trialled: <the 40-hex commit of main>
Compare verdict: <the verdict line, exactly as printed>
Evidence: <the evidence line of this provider, exactly as printed>
Stages: <the stage lines of this provider, exactly as printed>
Findings: <each finding line, exactly as printed, or none>
Readiness: <met, blocked or unmeasured>
Device: <met, blocked or unmeasured>
Private transport: <met, blocked or unmeasured>
Expiry without this host: <met, blocked or unmeasured>
Contract: <met, blocked or unmeasured>
Teardown: <settled, or open with what remains, by kind only>
Charges: <within, over or unresolved>
Blockers: <each, named from the site guide's prerequisites, or none>
Follow-up measurements: <each, or none>
Not proven by any trial: AWS relay, full-class capacity, data approvals, cost parity
Next phase: <scope it, do not scope it, or wait>, because <one sentence, no identifier>
```

Teardown is **settled** only when the comparison prints `cleanup <provider> settled` and the site
guide's inventory and setup removal are done. A probe's `cleanup <provider> nothing-created` speaks
for the probe alone: whatever that site's guide set up after its authorization stays open until
its removal step is done. An open teardown stays open in the decision,
whatever else passed. An attempt the operator resolved by hand (`resolved-by-operator`) still
prints `cleanup <provider> unresolved`. Write it as open, with what the provider's records showed,
by kind only. Scoping the next phase is a decision about planning work. It enables no site, and
nobody writes **scope it** while any cleanup is open.

### Recover

Recovery never deletes live state. The state folder, `~/.local/state/rhi-provider-trials`, and
every file in it stay as they are, whatever the doctor says. A trial's evidence and its cleanup
record are there, and no later change can rebuild them from anywhere else. Fix the cause, then run
the doctor again (step 6).

- **Terminal loss.** A closed window or a lost SSH session stops the doctor, which keeps nothing
  and changes nothing. Open the operator's shell again and rerun it. The UpCloud and Nebius
  probes only read, so one cut short leaves nothing behind: rerun it. A later probe that creates
  has its own deadline and its provider-side cleanup, and both run without this host. A trial
  under its supervisor keeps running: look at it with `status "$ref"`.
- **Windows sleep.** The WSL virtual machine is frozen with Windows and resumes with it. When it
  resumes, check the clock (below) before anything else. If no WSL terminal stays open, WSL also
  stops the virtual machine after its idle timeout, and every process of the distribution stops
  with it. Keep the keep-alive of Act, "Run one trial", step 4, running, and keep Windows from
  sleeping, for the length of a trial.
- **`wsl --shutdown` and reboot.** Every Linux process stops, and the distribution's file system
  keeps the checkout, the profiles and the state. Nothing restarts by itself: no unit or timer is
  installed. Open the distribution, then the operator's shell, and run the doctor. If a trial was
  running, its supervisor is gone and the attempt is still in the journal: run `status "$ref"`,
  then `reconcile "$ref"`, as the rehearsal does (Act, "Rehearse a disconnect and a restart").
- **Clock.** If `timedatectl show --property=NTPSynchronized --value` prints `no`, restart the
  time service from the owner's shell, wait a minute and look again:

  ```sh
  sudo systemctl restart systemd-timesyncd
  timedatectl status
  ```

  If it stays unsynchronised after a resume, `sudo hwclock --hctosys` sets the system time from
  the virtual machine's clock. Never change the time zone or set the clock by hand.
- **Permissions.** Apply the table's fixes to the one file or folder named. Never `chmod -R` the
  home folder, and never loosen a mode to make a check pass.
- **Storage.** Free space elsewhere: uv's cache (`uv cache prune`, as the operator) or your own
  files. The state folder is never what you remove. If the distribution's disk is full, grow its
  virtual disk from Windows (`wsl --manage <distribution> --resize <size>`).
- **Network.** Only setup and `uv sync --locked` need it (Check, step 5). If they fail, fix the
  proxy or the name resolution and run them again. Both are safe to repeat, and neither touches
  the profiles or the state.

## Verify

1. In the operator's shell, each profile's doctor ends with `doctor: passed`. A placeholder
   profile also lists a `notice placeholder` line for each value still in angle brackets.
2. The checkout is the reviewed commit, unchanged. This prints `$commit`'s hash and nothing else:

   ```sh
   cd ~/research-harness-inference && git rev-parse HEAD && git status --porcelain
   ```

3. The private folders are the operator's alone. Each line shows `drwx------` or `-rw-------`
   and `rhi-trials`:

   ```sh
   ls -ld ~ ~/.config/rhi-provider-trials ~/.local/state/rhi-provider-trials
   ls -l ~/.config/rhi-provider-trials
   ```

4. The agents' user can reach none of it. In the owner's shell, this prints `closed`:

   ```sh
   sudo -u "$agent_user" test -r ~rhi-trials/.config/rhi-provider-trials/upcloud.toml || echo closed
   ```

5. A probe never starts on an incomplete profile. While the profile still holds placeholders,
   this prints the doctor's `placeholder-refused` lines, then `probe: failed`, and exits 1. The
   probe's module is never imported, and nothing reaches the network:

   ```sh
   cd ~/research-harness-inference && uv run --locked --offline python -m tools.provider_trials probe nebius --profile ~/.config/rhi-provider-trials/nebius.toml
   ```

   Each probe is verified with its own guide, Verify: [UpCloud's](provider-trials-upcloud.md) and
   [Nebius's](provider-trials-nebius.md).
6. The comparison works offline and never shows a private value. With no evidence at all, it
   prints both sites `missing`, every stage `unmeasured`, `ranking none` and
   `verdict not-comparable`, and exits 1:

   ```sh
   cd ~/research-harness-inference && uv run --locked --offline python -m tools.provider_trials.compare
   ```

   Each decision comment on the tracking issue follows the template of Act, "The decision
   template", and names no identifier, place, price or path.
