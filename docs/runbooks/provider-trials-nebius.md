# Provider trials: Nebius access, quota and capacity, then one private GPU trial

This guide gives the owner a first check of Nebius AI Cloud on the existing account. It sets up
an isolated project and the narrow identity the check needs, runs the read-only probe, and
records a decision. It also says what must be verified before anything is ever written to Nebius
([design](../design/external-coursework-gpus.md), sections 2, 3.3 and 5). Then
[Run one trial](#run-one-trial) runs one owner-approved, single-card GPU VM from the WSL host, after
a non-GPU rehearsal of the independent cleanup, and removes everything it set up.

The probe is `uv run --locked python -m tools.provider_trials probe nebius --profile <nebius-profile>`
(`tools/provider_trials/nebius.py`). It talks to Nebius's API through the pinned Python SDK
(`nebius==0.6.54`, in `uv.lock`). It makes one token exchange, then at most twenty-four reads,
each a `get`, `list` or `estimate` call that the SDK adapter allows. Each question is asked once,
except three lists that Nebius answers at most 100 at a time (the region's public images, the
project's VMs and the Capacity Advisor's advice): the probe reads up to five pages of each. Any other method is refused before it is sent. Each call is cut off after 10 seconds, and
the whole run after one minute. The SDK's retries are off, so nothing is retried. The probe creates nothing, so a pass proves **no**
allocation: the project may still fail to get a GPU when a later change asks for one. The Capacity
Advisor is a hint as of its own timestamp, never a promise.

Until [Run one trial](#run-one-trial), nobody following this guide does any of the following:

- create a VM, disk, image, snapshot, filesystem, network, subnet, security group, rule or
  allocation;
- request or change a quota (no **Change quota**), reserve capacity, make a commitment or a
  payment. Billing and any quota application are the owner's, outside this guide;
- give the probe's identity any role but the read-only one below, or add it to a default group.

Everything here is written in the operator's private files or typed in the web console. Never
paste the credential file, a key, a token, a project, tenant or resource ID, the region, a
provider message, the evidence file or a price into an issue, a pull request, a chat or CI.
"Unknown" below means Nebius's public documentation does not say. Find out in the console or from
support, and never guess.

## When

- Once, before the first Nebius trial, after the host is set up with the
  [operator host guide](provider-trials.md).
- Again after an authorized key is rotated or revoked, the probe's group or role changes, or the
  candidate region or preset changes.
- Before a later change asks for any write to Nebius: "Before any write" must hold first.

## Check

1. **The host is ready.** In the operator's shell, the offline doctor passes for the Nebius
   profile ([operator host guide](provider-trials.md), Act, step 6). Placeholders are notices
   there. The probe refuses them, so Act, step 5 fills every one.
2. **The SDK is installed.** `uv sync --locked` installs it with the checkout's other packages.
   This prints nothing and exits 0:

   ```sh
   cd ~/research-harness-inference && uv run --locked --offline python -c 'import nebius.sdk'
   ```

3. **The API is reachable from the operator's shell.** The SDK speaks gRPC over HTTPS on port
   443 to `api.nebius.cloud` and its service hosts (`<service>.api.nebius.cloud`), with no proxy.
   This prints an HTTP status of three digits. `000` means the host cannot reach the API:

   ```sh
   curl -sS -o /dev/null -w '%{http_code}\n' --max-time 10 https://api.nebius.cloud/
   ```

4. **The candidate region.** The RTX PRO 6000 platform is `gpu-rtx6000` in `us-central1`, and
   `gpu-rtx6000-a` in `uk-south2` and `eu-south1`
   ([VM types](https://docs.nebius.com/compute/virtual-machines/types)). Choose one region. It
   becomes the profile's `site`. That table is the public catalogue, and it proves nothing about
   this account. The probe reads the platforms the project itself lists, and refuses one it does
   not list.
5. **The preset.** The one-GPU preset of both platforms is `1gpu-24vcpu-218gb`: one RTX PRO 6000
   Server Edition with 96 GB, 24 vCPUs and 218 GiB of RAM. It becomes the profile's `shape`. The
   trial VM is a **regular** VM: not preemptible, and not from a reservation. The probe refuses the
   eight-GPU preset and any other platform's preset.

## Act

### 1. Isolate a project

Every step here is in the owner's web console session.

1. Expand the list of projects (top of the console) and click **Create project**
   ([Managing projects](https://docs.nebius.com/iam/manage-projects)).
2. Select the tenant and the region of Check, step 4. Neither can change later, and a new project
   is single-region. Enter a name used for nothing else, for example `rhi-trials`. Click
   **Create project**.
3. Next to the new project's name, click **⋯ → Copy project ID**. It becomes the profile's
   `scope`. Paste it only into the profile (step 5).
4. In the new project, check that it holds nothing else: **Compute → Virtual machines** and
   **Compute → Disks** are empty, and **Administration → IAM** lists no service account or group
   but the ones this guide adds. Keep it so: nothing but the trials goes in this project.

The project keeps the trials' resources and its quota allowances apart from everything else. It
does **not** make anyone read-only. The tenant's default groups (`viewers`, `editors`, `admins`,
`auditors`) hold tenant-wide roles, so their members reach this project too: `auditors` members
can see certain resource types in every project of the tenant, this one included
([groups](https://docs.nebius.com/iam/authorization/groups/)). Custom groups created at the
tenant level reach it the same way: a custom tenant group with a permit on the tenant holds that
role in every project of the tenant, this one included
([custom groups](https://docs.nebius.com/iam/authorization/groups/manage)). Before you accept the
project as isolated, review every group that can reach it, on **Administration → IAM → Groups**,
with the tenant selected:

1. **The default groups.** Check the group catalogue first, because a default group may be added
   or retired. Open each default group and note its members privately.
2. **Every custom tenant group.** Open each group that is not a default group and whose scope is
   the tenant. On its tab **Access permits**, read each permit: its resource and its role. A
   permit whose resource is the tenant reaches this project; so does any permit whose resource is
   the trials project. Note privately each such group, its role, and its members (tab
   **Members**), people and service accounts alike. A tenant-wide `editor` or `admin` permit means
   its members can create and delete in the trials project.
3. **The project's own groups.** With the trials project selected, the only group is the one this
   guide adds (section 3 below).

A member of any group from items 1 and 2 reaches the trials through the tenant, whatever this
project's own groups say. Count that inherited access when you check who can see or change the
project. A person or service account that should not reach the trials is the owner's to remove,
from the group or by narrowing the group's permit; the probe does not read these groups, and a
project is isolated only once this review finds no one unexpected.

### 2. Create the probe's service account

The probe needs a dedicated noninteractive identity, a service account of the trials project.
No person signs in as it ([service accounts](https://docs.nebius.com/iam/service-accounts/manage)).

1. **Administration → IAM**, click **Create resource → Service account**.
2. Name it `rhi-trials-probe`, select the trials project, click **Create and continue**.
3. Do **not** click **Add** next to any group in the window that follows. The default groups are
   tenant-wide, and `editors` can create and delete. Close the window.

The probe checks that the identity it gets is a service account whose project is the profile's
`scope`. A user's key, or another project's account, is `error wrong-scope account`.

### 3. Give it the minimum permissions

Check the [role catalogue](https://docs.nebius.com/iam/authorization/roles) first: roles change.
As of this guide:

| Role | Grants | For the probe |
| --- | --- | --- |
| `viewer` | View most resource types and access their data | **Yes**, on the trials project only |
| `auditor` | View some types without data; to be deprecated | No: Nebius recommends `viewer` |
| `compute.instance-power-operator` | View VMs and their metadata, start, stop, view operations. It cannot create, and it **cannot delete** | No: the probe starts and stops nothing |
| `editor` | View and **manage** most types: create, modify, stop, start and delete VMs, disks, images, snapshots, clusters and more. It can do much more than delete | Never |
| `admin` | Everything, quotas included | Never |

The probe reads the project, its platforms, the region's public images, the project's networks,
subnets, VMs and quota allowances, the calculator's estimates, and two things of the **tenant**:
its quota allowances and the Capacity Advisor. `viewer` covers the reads. A group scoped to the
project can hold permits for that project only
([groups](https://docs.nebius.com/iam/authorization/groups/manage)):

1. **Administration → IAM**, click **Create entity → Group**. Name it `rhi-trials-readers`, and
   set its scope to the trials project, not the tenant. Click **Create**.
2. Open the group, tab **Access permits**, click **Manage permits**. Select the trials project as
   the resource, select the role `viewer`, and save. Add nothing else.
3. Tab **Members**, click **Add members**, tab **Service accounts**, click **Add** next to
   `rhi-trials-probe` ([members](https://docs.nebius.com/iam/authorization/groups/members)).
4. Open `rhi-trials-probe` (**Administration → IAM → Service accounts**). Its groups are
   `rhi-trials-readers` and nothing else.

**The tenant's data.** With the project-scoped group alone, the tenant's allowances and the
advisor are out of the probe's reach. It then prints `error access-denied tenant` and
`error access-denied availability`, reports their lines as `unavailable`, and its decision is
**inconclusive**. Reaching them needs `viewer` on the tenant, which sees every project of the
tenant and the data in them. That is an owner decision. Record it in the decision (Verify,
step 3):

- **by hand** (the narrow choice): leave the probe project-scoped. Read the tenant's quotas in
  **Administration → Limits → Quotas** for the region, and the advice in **Administration →
  Capacity dashboard**, and record both as manual prerequisites;
- **for one run**: create a second group scoped to the tenant, with one `viewer` permit on the
  tenant. Add `rhi-trials-probe` to it, run the probe, then remove the account from the group at
  once and delete the group.

### 4. Make the authorized key on the host, and the credential file

The probe authenticates with an **authorized key**: an RSA key pair whose public half Nebius
holds, with an expiry. The private half is made on the operator's host and never leaves it
([authorized keys](https://docs.nebius.com/iam/service-accounts/authorized-keys)). No Nebius CLI
is installed.

1. In the operator's shell, make the key pair beside the profiles:

   ```sh
   umask 077
   openssl genrsa -out ~/.config/rhi-provider-trials/nebius-key.pem 4096
   openssl rsa -in ~/.config/rhi-provider-trials/nebius-key.pem -pubout -out ~/.config/rhi-provider-trials/nebius-key.pub.pem
   ```

2. Hand the **public** half to the browser. It is not secret. In the owner's shell, copy it to a
   Windows folder the browser can open (a folder under `/mnt/c`, typed at the prompt):

   ```sh
   read -r -p 'Windows folder, under /mnt/c: ' folder
   sudo -u rhi-trials cat ~rhi-trials/.config/rhi-provider-trials/nebius-key.pub.pem > "$folder/nebius-key.pub.pem"
   ```

3. In the console, **Administration → IAM → Service accounts**, open `rhi-trials-probe`, click
   **Upload authorized key**, **Attach file**, and select that file. Set an **expiration date**:
   the end of the trial window, never none. Click **Upload key**. Then delete the downloaded copy.
4. On the account's **Authorized keys** tab, the key is listed with its ID (`publickey-…`) and
   its expiry. Copy the key's ID, and the service account's ID from the account's page.
5. In the operator's shell, write the credential file. It is the format the SDK reads, and the
   one `nebius iam auth-public-key generate` writes: the private key, the key's ID, and the
   account as issuer and subject. The two IDs are typed at the prompts, never put on the command
   line or in the history. Then the separate private key file goes:

   ```sh
   cd ~/research-harness-inference
   read -r -p 'Service account ID: ' sa_id && read -r -p 'Authorized key ID: ' key_id
   install -m 0600 /dev/null ~/.config/rhi-provider-trials/nebius-credentials.json
   uv run --locked --offline python -c 'import json, sys; json.dump({"subject-credentials": {"type": "JWT", "alg": "RS256", "private-key": sys.stdin.read(), "kid": sys.argv[2], "iss": sys.argv[1], "sub": sys.argv[1]}}, sys.stdout)' "$sa_id" "$key_id" < ~/.config/rhi-provider-trials/nebius-key.pem > ~/.config/rhi-provider-trials/nebius-credentials.json
   rm ~/.config/rhi-provider-trials/nebius-key.pem ~/.config/rhi-provider-trials/nebius-key.pub.pem
   unset sa_id key_id
   ```

**How the probe uses it.** The SDK reads the file, signs a JWT with the private key (RS256, valid
one minute, the key's ID in its header), and exchanges it with Nebius's token exchange service
for an **access token**. The token lives in the probe's memory and is dropped when the probe ends.
It is never written, printed, or put in the evidence. The evidence records only how many seconds
Nebius said the token lasts (`token_expires_in_s`). The probe never renews it.

**Expiry.** The authorized key works until the expiration date set in step 3, or until it is
deleted. The access token works for the time Nebius gives it, which the evidence records. After
the key expires, the exchange is refused: `error credential-refused credential_file`.

### 5. The profile

Fill in **every** placeholder of `~/.config/rhi-provider-trials/nebius.toml`, with an editor. The
probe refuses any value still in angle brackets:

| Key | Value |
| --- | --- |
| `scope` | The trials project's ID (step 1.3) |
| `site` | The region of Check, step 4, as Nebius writes it (`eu-south1`, ...) |
| `shape` | `1gpu-24vcpu-218gb` |
| `credential_file` | The absolute path of `nebius-credentials.json` (step 4.5), a 0600 file of the operator's |
| `model_revision`, `image_digest` | As in the [UpCloud guide](provider-trials-upcloud.md), Act, step 2.6. The probe records them privately and checks neither against Nebius |
| `deadline_minutes`, `max_hourly_usd`, `max_total_usd` | The trial's bounds. The probe checks the estimated charges against them |

Then run the offline doctor again (Check, step 1). It reports no `notice placeholder`.

### 6. Rotate the authorized key

1. Make a new key pair, upload its public half with a new expiry, and write the credential file
   again, as in step 4. Nebius lists both keys on the **Authorized keys** tab.
2. Run the probe (Verify, step 1). It passes its preflight with the new key.
3. On the **Authorized keys** tab, delete the old key.

Rotate before the key expires, after it may have been seen, when a person with access to the
operator's account leaves, and before each trial window.

### 7. Revoke

- **Routine:** first revoke the key at Nebius, and check that revocation while the credential
  file is still on the host. Then clean up locally:
  1. Delete the key on the account's **Authorized keys** tab.
  2. Run the probe (Verify, step 1) with the credential file still in place. Nebius now refuses
     the exchange, and the probe prints `error credential-refused credential_file` and
     `decision blocked`. If it still passes its preflight, the key is not deleted: check the tab
     again. How long Nebius takes to stop honouring a deleted key is **unknown**, so run it again
     after a few minutes before you conclude.
  3. Delete the credential file: `rm ~/.config/rhi-provider-trials/nebius-credentials.json`. This
     is local cleanup and proves nothing at Nebius. The probe now stops at the doctor's checks,
     before any exchange, with `error missing-path credential_file`, until a new key is written
     (Act, step 4).
- **Emergency, from the owner's session:** remove `rhi-trials-probe` from every group (group,
  **Members** tab), or delete the service account. Deleting a key stops new exchanges, but does
  not end a token already issued. How long such a token keeps working is **unknown**. Removing
  the account from its groups takes its permissions away. The probe then prints
  `error access-denied <field>` for its first read.

### Recover from denied or missing access

The probe prints `error` and `notice` lines, then the report's lines, then `decision <word>`, then
the summary. No line carries a value.

| Line | Meaning | Fix |
| --- | --- | --- |
| `missing-path credential_file` | No file at the profile's `credential_file`: never written, or removed after revocation (Act, step 7). Checked on the host, before any call | Write it (Act, step 4) |
| `credential-unreadable credential_file` | The file is not the credential file of step 4.5 | Write it again (Act, step 4.5) |
| `credential-refused credential_file` | Nebius refused the key: expired, deleted, or of an unknown account | Rotate (Act, step 6) |
| `wrong-scope account` | The key is not of a service account of the profile's project | Use `rhi-trials-probe`'s key. Never a person's |
| `wrong-scope scope` | The project is not found, or not visible to the account | Correct `scope`, or check the group's permit (Act, step 3) |
| `wrong-scope site` | The project is in another region than `site` | Correct `site`. A project's region cannot change |
| `option-unsupported scope` | The project is not active | Ask support. Never use another project |
| `access-denied <account, scope, platform, network, quota, inventory>` | The account may not read that in the project | Check the `viewer` permit on the project (Act, step 3). Grant nothing broader |
| `access-denied <tenant, availability>` | The tenant's allowances or the advisor are out of the project-scoped account's reach | Inconclusive. The owner's choice of Act, step 3, "The tenant's data" |
| `access-denied <image, price>` | The region's public images or the calculator refused the account | Inconclusive. Ask support which permission they need |
| `entitlement-missing platform` | The project lists no RTX PRO 6000 platform | Blocked in this region. Another region, or support. Never pick another card |
| `shape-unsupported <shape, platform>` | The preset is not the RTX PRO 6000's, has more than one GPU, or the platform does not report 96 GB | Set `shape` to `1gpu-24vcpu-218gb` |
| `option-unsupported <image, storage, network>` | No ready `ubuntu24.04-cuda13.0` image recommended for the platform and preset; its minimum disk exceeds the 150 GiB boot disk; or no ready private subnet in the project | Blocked. For the network, a subnet is a write outside this guide |
| `quota-exhausted <quota, instances, storage>` | The GPU, VM or disk headroom (a `headroom … insufficient` line names the level) is below one VM's need | Blocked. Look for stopped VMs and residual disks ("Before any write", steps 4 and 5). A quota increase is the owner's application |
| `quota-unreported <quota, instances, storage, tenant>` | An allowance is not listed in the region, not active, of an unknown unit, or its usage is not counted (Nebius reports its usage state unknown or not applicable, and the SDK then shows 0) | Inconclusive. Read **Administration → Limits** in the owner's session |
| `notice stopped-inventory inventory` | Stopped VMs are in the project. They still hold quota | Delete what is not a live trial, after "Before any write", step 4 |
| `no-stock availability` | Fresh advice gives no regular VM of the preset, and no fresh preemptible offer | Blocked for now. Try later, or another region |
| `preemptible-only availability` | Fresh advice, each by its own timestamp: no regular VM, but preemptible ones could launch | Blocked: the trial needs a regular VM |
| `observation-stale availability` | The advice is older than 30 minutes, or Nebius marks it stale | Run again later |
| `observation-missing availability` | No advice for the region, platform and preset, no timestamp, or the advisor says it cannot tell (availability level unknown) | Inconclusive. Read the Capacity dashboard by hand |
| `budget-exceeded <max_hourly_usd, max_total_usd>` | The estimated compute and disk charge exceeds a profile bound | Blocked, unless the owner raises the bound |
| `response-unusable <field>` | The answer is not the documented shape, or lacks what a need is computed from (for `image`: the image reports no minimum disk size) | Inconclusive. Compare with the API reference |
| `rate-limited <field>` | Nebius throttled the call | Wait a few minutes. The probe never retries |
| `api-unavailable <field>` | A timeout, an unreachable host, or the probe's own deadline | Check, step 3, then Nebius's status page |

## Before any write

No later change creates anything on Nebius until each line below is verified, written down
privately by the owner, and proven by a provider-side test where it says so. Each is a read in
the console, and none needs a write. If Nebius cannot express a line, the line is **blocked** and
the site stays disabled (design, section 5).

1. **The effective network rules.** A security group applies to a VM through its **network
   interface**, never through the network or the subnet. When an interface is in several groups,
   their rules are combined into one list, ordered by each rule's effective priority. Never
   assume the default group isolates anything: each network's default security group **allows
   all ingress and all egress**, cannot be changed, and every VM of the network is in it
   implicitly by default
   ([security groups](https://docs.nebius.com/vpc/security-groups/overview)). For the trial VM's
   one interface, in **Networking → Virtual Networks → Security groups**:
   1. List the groups the interface will be in. Those the launch names, and the network's
      default group whenever the launch names none. Whether the default also applies beside named
      groups is **unknown**. Until the first VM's interface shows its groups, count it in.
   2. For each group, read every rule: ingress or egress, allow or deny, protocol, CIDRs, ports,
      source or destination group, stateful or stateless, priority, and its effective priority
      (`status.effective_priority`).
   3. Put the rules of all those groups in one list, ordered by `status.effective_priority`,
      lowest number first. Nebius computes it from each rule's priority (1 to 1000, default 500;
      at the same priority a deny goes before an allow): read it, never compute it. The first rule
      that matches a packet decides it, and a packet that matches none is denied. Traffic to and
      from `169.254.0.0/16` is never evaluated.
   4. Decide each flow, and write the result down:

      | Flow | Expected |
      | --- | --- |
      | Ingress from the AWS relay subnets to the worker ports | Allowed |
      | Ingress from anywhere else, on any port (internet, other projects, other subnets) | Denied |
      | Egress to the relay | Allowed |
      | Egress to the site's artifacts | Allowed only on the route they need |
      | Egress to anywhere else | Denied |
      | Replies | Allowed only by a stateful rule, or a stateless rule written for them |

   If the default group's allow-all applies to the interface and no rule ahead of it denies the
   rest, the line is **blocked**. The interface also gets no public address.
2. **The service identity on the VM.** A VM can carry a service account (`service_account_id`),
   whose credentials reach anything on the VM. The trial VM carries none, or a dedicated account
   of the trials project that is in no group, so holds no permission. Check that account's page:
   no group, no access key, no authorized key. The probe's account is never used. No AWS
   identity, cloud management credential or shared pool bearer is ever on the VM (design,
   section 5).
3. **Scoped launch, and deletion apart.** Launch and cleanup are two more service accounts of the
   trials project, each in its own group scoped to the project, distinct from the probe's and
   from each other. Read each group's **Access permits** tab: one permit, on the trials project,
   none on the tenant. The catalogue has no role that launches one VM of one preset, and no role
   that only deletes. `compute.instance-power-operator` starts and stops but **cannot delete**,
   so it cannot clean up. `editor` deletes, but also creates and modifies most resource types, so
   it is far more than deletion. So both need a constrained launcher and a constrained cleanup
   service in the isolated project, each holding its own identity and proven by a provider-side
   test (design, section 5, "Loss of AWS or a site"). Otherwise the line is **blocked**.
4. **A stopped VM still uses quota.** A VM and its resources count toward the quotas from its
   creation to its deletion, whether running or stopped. Quotas are released only by deleting it
   ([Compute quotas](https://docs.nebius.com/compute/resources/quotas-limits),
   [lifecycle](https://docs.nebius.com/compute/virtual-machines/lifecycle)). In **Administration →
   Limits → Quotas**, the usage of `compute.instance.count` and `compute.instance.gpu.rtx6000` in
   the region matches **Compute → Virtual machines**, stopped VMs included. The probe prints
   `inventory stopped <n>`. Expected before any write: no stopped VM. Cleanup deletes and never
   only stops.
5. **The residual storage.** Disks, images and snapshots are billed for their size while they
   exist, attached or not ([pricing](https://docs.nebius.com/compute/resources/pricing)). In the
   trials project, **Compute → Disks** shows no unattached disk, and **Compute → Images** and the
   snapshots list show none of the trials'. In **Administration → Limits**, the usage of
   `compute.disk.count`, `compute.disk.size.network-ssd`, `compute.image.count` and
   `compute.disk.snapshot.count` matches what is listed. Whether deleting a VM deletes its boot
   disk depends on how the launch attaches it: a trial verifies after each deletion that no disk
   of its own remains.

## Verify

1. **Run the probe**, in the operator's shell, after the doctor passes with no placeholder:

   ```sh
   cd ~/research-harness-inference && uv run --locked python -m tools.provider_trials probe nebius --profile ~/.config/rhi-provider-trials/nebius.toml
   ```

   It prints any `error` and `notice` lines. Then the report:

   - `headroom <gpu, vm, disk> <project, tenant> <sufficient, insufficient, unavailable>`. The
     regular GPU, the VM count and the disks, each at both levels that limit it in the region;
   - `inventory vms <n>` and `inventory stopped <n>`, or `unavailable`;
   - `advice <available, no-stock, preemptible-only, stale, missing>`, with the advice's age
     (`age <n>s`) when it has a timestamp. The timestamp itself stays in the evidence;
   - `charge compute` and `charge disk`, each `estimated` or `unavailable`, and `budget hourly`
     and `budget total`, each `within`, `over` or `unavailable`. The amounts stay in the evidence.

   Then `decision <word>`, and one summary line: JSON with the provider, each stage (`preflight`,
   `quota`) and its outcome, relative times, and `created` and `deleted`, both 0. It exits 0 only
   when the decision is `proceed`.
2. **Decide**, from the decision line:

   | Decision | Summary outcome | Meaning |
   | --- | --- | --- |
   | `proceed` | `passed` | On to "Before any write", never straight to a launch |
   | `blocked` | `denied`, `unsupported`, `no_capacity` | Fix what the line names (Recover), or leave the site disabled |
   | `inconclusive` | `unknown`, `failed` | The probe could not tell. Run again, or settle the unknown by hand |

3. **Record the decision**, scrubbed, as a comment on the tracking issue. Write only:
   - the `decision` line, and the summary line exactly as printed;
   - the `error`, `notice`, `headroom`, `inventory`, `advice`, `charge` and `budget` lines;
   - each manual prerequisite, named from this list, as **open**, **met** or **blocked**:
     - billing: the owner's, outside this guide;
     - regular GPU quota: the owner's application, if the headroom is insufficient;
     - tenant data: by hand or for one run (Act, step 3);
     - authorized key expiry set, and its rotation date;
     - the currency of the estimates: the calculator does not report it. Nebius prices in USD for
       every customer but companies from Israel;
     - the effective network rules;
     - the VM's service identity;
     - launch identity;
     - deletion identity;
     - no stopped VM;
     - no residual storage;
     - private bootstrap.

   Never write an ID, the region, the preset's platform, a charge, a provider message, the
   evidence file or its path. The evidence file stays in the state folder,
   `~/.local/state/rhi-provider-trials/runs/`.

## Run one trial

`tools/provider_trials/nebius_trial.py` runs one regular VM with one RTX PRO 6000 in the trials
project, for one owner-approved attempt at a time: no reservation, no preemptible VM, no
coursework pool, no student traffic, no AWS change and no fallback to another provider. The
controller on WSL drives it (`uv run --locked python -m tools.provider_trials run nebius`). A
reconciler and a relay on a helper VM in the same project watch it without WSL
([expiry guide](provider-trials-expiry.md)). The worker on the GPU VM runs the one synthetic check
([worker guide](provider-trials-worker.md)). UpCloud's trial is separate: its outcome neither
blocks nor unblocks this one.

What the module checks itself, before its one create, every time (`nebius_trial.py`, its
docstring): the site file, the owner's scope approval for this plan, for a GPU attempt the
rehearsal's proof in the mailbox, the launch and cleanup accounts and their effective permits,
the subnet and the combined security rules, the platform, preset, image and GPU quota, the
project's inventory and the calculator's price. Any of them missing is an `error` line, and
nothing is created. What it cannot check is yours: that the permits mean what the catalogue says,
that the default group does or does not apply beside a named group, that nobody else can reach the
project, and the bill. Fake responses in the tests prove the module's logic, never the account's
real permissions. If a step below cannot be done or shown, **record the gap and stop**: the site
stays disabled, and you still retire what you set up (step 11).

Placeholders are in angle brackets. Every value you type goes into a private file of the
operator's or the console, never into an issue, a pull request, a chat or CI.

### 1. Authorize the setup costs first (owner)

Before anything is created, the owner writes down privately, and approves, the cost and the
lifetime of each piece the trial needs besides the GPU:

| Piece | What it is | Bound to record |
| --- | --- | --- |
| helper | the smallest CPU VM in the trials project, with its boot disk and its private address | hourly price × hours from step 4 to step 11, rounded up |
| storage | two Object Storage buckets: the mailbox and the bundle | the minimum monthly charge, plus the bundle's size for its days |
| network | the trials network's dedicated subnet and security group | Nebius's price for them, if any (read it in the console) |
| fixture | one non-GPU VM of a CPU preset for at most 60 minutes, its boot disk | hourly price × 1 hour |

The fixture's 60 minutes are its plan's 30 (step 6), the 15 minutes the controller always adds
to the helper's deadline for cleanup, and the few minutes the helper takes to delete it once that
deadline has passed: with WSL off, the helper deletes it about 45 minutes after it is created.
Each gets a start date and an end date, no later than the trial window's end. The GPU plan's
`[trial.charges]` table bounds `helper`, `storage` and `network` for the GPU attempt, and the
fixture's own plan bounds the fixture. Without this approval, nothing in this section starts.

### 2. The private network (owner, in the console)

In the trials project, **Networking → Virtual Networks**:

1. **The subnet.** A subnet of the project's network used for the trials alone, with a private
   CIDR (for example `10.20.0.0/24`) and **no public pool**. Copy its ID (`vpcsubnet-…`) for the
   site file. The module refuses a subnet with any public pool (`network-unsafe network`).
2. **The security group.** A group of that network named `rhi-trial-worker`, not the default
   one. Copy its ID (`vpcsecuritygroup-…`). Give it exactly these rules:

   | Direction | Access | Protocol | Remote | Ports | Priority |
   | --- | --- | --- | --- | --- | --- |
   | ingress | allow | TCP | the relay's private address, `/32` | 8080 | 100 |
   | egress | allow | any | the relay's private address, `/32` | any | 110 |
   | egress | allow | TCP | the Object Storage addresses the bundle is fetched from | 443 | 120 |
   | ingress | deny | any | `0.0.0.0/0` (or none) | any | 900 |
   | egress | deny | any | `0.0.0.0/0` (or none) | any | 900 |

   The two deny rules must come before the default group's allow-all. Nebius orders the combined
   rules of every group of an interface by `status.effective_priority`, lowest first, and the first
   match decides. Open each rule and read its effective priority: the deny rules' must be lower
   than the default group's rules'. The module reads the rules of this group and of the network's
   default group, which it counts in, and refuses any allow that reaches beyond the relay and the
   storage addresses before a deny-all, any allow of a source group, any rule without an
   effective priority, and any rule that is not `READY` (one being created or deleted protects
   nothing yet, or any more): `network-unsafe network`. Wait for every rule to show `READY`.
3. **The relay's address.** The helper's private address on this subnet (step 4) is the relay's.
   Put it in `relay_cidrs` as `/32`, and the storage addresses in `egress_cidrs`.

The VM's interface gets a private address only and no public address; the module reads the VM
back after the create, and again once it runs, and stops the run if it shows a public address,
another group or a service account. The helper reads it again too before it binds the VM for the
relay (its `helper.toml` names the same subnet and group, step 4): a VM it finds unsafe is never
bound, so no worker on it is started, and it is deleted.

### 3. Access: the launch and cleanup identities (owner, in the console)

As in Act, steps 2 to 4, with two more service accounts of the trials project, each in its own
group **scoped to the project**:

1. `rhi-trials-launch`, in group `rhi-trials-launchers`: one permit, on the trials project. It
   creates the one VM and reads the preflight. The module also reads, with it, the groups and
   permits of both accounts (`ListMemberOf`, `AccessPermitService.List`). Whether `viewer` covers
   those reads is **unknown**: `error access-denied account` means it does not.
2. `rhi-trials-cleanup`, in group `rhi-trials-cleaners`: at least one permit, all on the trials
   project, each with a role that can only read and delete. The catalogue offers none (Before any
   write, step 3). A role you have verified to be deletion-only goes into the site file's
   `deletion_roles` (never `editor` or `admin`: the module refuses the file). The module's cleaner
   calls Nebius itself with this credential, on WSL and on the helper: no constrained service
   stands in front of it, so the module accepts no such claim. A cleanup account with no permit,
   a permit beyond the project, or any role outside `deletion_roles` refuses the run with
   `error cleanup-identity-broad account`. That is the expected result while no deletion-only
   role exists. Record it as the gap, and stop: a constrained cleanup service would be a change of
   this module, not a setting.
3. Neither account is in a tenant group, and neither is the probe's. The GPU VM carries no
   service account.
4. Make an authorized key and a credential file for each (Act, step 4), at
   `/etc/rhi-trial-cleanup/nebius-launch.json` and `/etc/rhi-trial-cleanup/nebius-cleanup.json`
   on WSL. These paths are the plan's `launch_credential_file` and `cleanup_credential_file`. They
   are outside the operator's home because the helper's units cannot read any home folder
   (`ProtectHome = yes`) and its cleanup credential must sit at the path the plan names (expiry
   guide, Act, step 5). On WSL, create the folder as the operator's own first:
   `sudo install -d -o rhi-trials -g rhi-trials -m 0700 /etc/rhi-trial-cleanup`, then write
   both files there 0600. Copy only `nebius-cleanup.json` to the helper, to
   `/etc/rhi-trial-cleanup/nebius-cleanup.json`, owned by `rhi-trial-cleanup`, 0600. The launch
   credential never leaves WSL.

### 4. The helper, the mailbox and the bundle (owner and operator)

1. **The helper VM.** Follow the [expiry guide](provider-trials-expiry.md), Act, steps 1 to 6,
   on the smallest CPU preset in the trials project, on the trial subnet, with no public address
   and a group that admits nothing inbound. On Nebius, `mechanism = "management-host"`. Copy the
   IDs of the helper's VM, its boot disk and its private address allocation: they go into the
   site file's `protected` list as `instance:<id>`, `disk:<id>` and `allocation:<id>`. The module
   never deletes them, refuses a project that holds anything else unlabelled, and deletes nothing
   at all while it cannot read that list (no site file on WSL, no `protected` in `helper.toml`).
   The list is required in both files, even if it is empty: a site file without it is
   `error site-config-invalid site`, and nothing is deleted from WSL until it is restored.
   The helper's `/etc/rhi-trial-cleanup/helper.toml` gets, after its `[cleanup]` table (expiry
   guide, step 5):

   ```toml
   [nebius]
   protected = ["instance:<helper VM>", "disk:<helper disk>", "allocation:<helper address>"]
   subnet = "<the trial subnet's ID>"
   security_group = "<rhi-trial-worker's ID>"
   ```

   With `subnet` and `security_group` the helper binds the GPU VM for the relay only once Nebius
   shows it running on that subnet, with that group alone in effect on its interface (no group
   shown in effect binds nothing), with no public address and no service account. All three
   entries are required: a helper without any of them fails to start
   (`error trial-unavailable trial`), and arms nothing. Before it answers `armed`, the helper asks
   Nebius who its own credential is, and names that account in its `armed`; WSL sends no create
   unless that is the `cleanup_account` of the site file, the account whose permits it read. A
   helper holding any other credential, the launch editor included, ends the run
   `error guard-evidence-stale guard`. The helper keeps the deletes it sent, and their operations, in
   `nebius-cleaner/` under its channel state, so a restarted helper still waits for them.
2. **The relay needs the worker's code.** Its unit and the guide's `helper` shell function both
   set `PYTHONPATH=src:services/common` (expiry guide, steps 3 and 6). Without it, the relay
   prints `error trial-unavailable trial`.
3. **The mailbox.** The expiry guide's step 2, as a bucket of Nebius Object Storage in the trials
   project, endpoint `https://storage.<region>.nebius.cloud`, with one access key per role.
4. **The bundle.** The worker guide, steps 1 to 6, in its own bucket. Write the `bundle-read`
   key as a netrc file, `~/.config/rhi-provider-trials/nebius-bundle.netrc`, 0600:
   `machine <storage host> login <key id> password <secret>`. The module copies it into the VM's
   user data, and nothing else of yours: the VM gets no credential but that read key.

### 5. The site file (operator)

`~/.config/rhi-provider-trials/nebius-trial.toml`, 0600, the operator's. The module reads it from
that path only:

```toml
[nebius]
state = "<the operator's home>/.local/state/rhi-provider-trials/nebius"
channel = "<the operator's home>/.config/rhi-provider-trials/channel-<attempt>.toml"
launch_account = "<rhi-trials-launch's ID>"
cleanup_account = "<rhi-trials-cleanup's ID>"
subnet = "<the trial subnet's ID>"
security_group = "<rhi-trial-worker's ID>"
relay_cidrs = ["<the relay's address>/32"]
egress_cidrs = ["<the storage addresses' CIDR>"]
protected = ["instance:<helper VM>", "disk:<helper disk>", "allocation:<helper address>"]
deletion_roles = ["<a role you verified deletion-only>"]  # empty: the run refuses (step 3.2)
mechanism = "management-host"
bundle_sha256 = "<the index's SHA-256>"
bundle_url = "https://storage.<region>.nebius.cloud/<bundle bucket>/<attempt>"
bundle_region = "<region>"
bundle_netrc = "<the operator's home>/.config/rhi-provider-trials/nebius-bundle.netrc"

[nebius.gpu]
platform = "gpu-rtx6000"                  # or gpu-rtx6000-a, per region (Check, step 4)
image = "<the probe's image_id, from its evidence>"

[nebius.fixture]
attempt = "<the fixture plan's attempt>"
platform = "<a CPU platform>"
image = "<a ready CPU image>"
channel = "<the operator's home>/.config/rhi-provider-trials/channel-<fixture attempt>.toml"

[nebius.approval]
scope = "<the trials project's ID>"
plan_digest = "sha256:<the digest plan printed>"
expires_at = 2027-01-01T18:00:00Z         # the end of this approval, with its offset
```

`channel` is the attempt's controller channel file (expiry guide, step 5), one per attempt, and
the fixture's stays in place after its run: the GPU attempt's gate reads it, and so does a later
`reconcile` of the fixture's attempt, once `channel` names the GPU attempt's. `[nebius.approval]`
is the owner's current approval of this project for this one plan: rewrite it for each plan. The
module reads it at the preflight and again at the moment it sends the create: an approval that
has expired, or was changed, by then sends nothing (`reason create-rejected`, private record
`outcome unsent`). It is read once more after the request is written to the private record,
with the preflight's age and the create's deadline, all against the clock as it reads after the
file is read: a host suspended during that write, or that read, sends nothing either. Give it an end well after the run's start. A missing or malformed file is
`error site-config-invalid site`.

### 6. Rehearse the independent cleanup on the fixture, WSL off (owner and operator)

The non-GPU fixture proves, before any GPU is paid for, that the helper deletes the attempt's VM
by itself when WSL is gone.

1. Write the fixture's plan: `provider = "nebius"`, a CPU preset as `shape`, its own attempt,
   `max_duration_minutes = 30`, and `approved_writes` holding every write the module declares:
   `arm-expiry`, `create-server`, `delete-server`, `delete-disk`, `delete-snapshot`,
   `delete-image`, `delete-allocation`. Review it and approve it
   ([trials guide](provider-trials.md), "Run one trial", steps 1 to 3). Put its digest in
   `[nebius.approval]` and its channel file in `channel`.
2. Configure the helper for the fixture's attempt and check its health (expiry guide, steps 5 and
   6).
3. Start the run under the supervisor (trials guide, step 5, with `nebius`). When `status` shows
   `created`, stop WSL from PowerShell: `wsl --shutdown`.
4. Wait for the deadline plus five minutes. The deadline is the helper's `status` line's
   `deadline`: the arming time plus the plan's 30 minutes plus the controller's 15-minute cleanup
   window, within the 60 minutes of step 1. On the helper, `status` shows `result clean`, and the
   console shows nothing labelled `rhi-attempt=<fixture attempt>`; the helper's resources are
   still there.
5. Start WSL. `uv run --locked --offline python -m tools.provider_trials.channel retrieve --config <the fixture's channel file>`
   prints `certified check <passed|failed> step <code> cleanup clean`. A CPU worker may fail the check; that
   is a successful rehearsal. `uncertified` is not.
6. Settle the fixture's attempt: `status "$ref"`, then `reconcile "$ref"`. It shows `unresolved`
   when WSL never saw the VM listed: once the console shows nothing of the attempt and its
   operation finished, retype the reference to record the resolution (trials guide, "Resolve an
   unresolved attempt").

The GPU attempt's gate reads this proof from the mailbox: one `arm` and no `cancel` from WSL, the
helper's `armed` naming the site file's `cleanup_account`, a create it saw succeed, one VM it
bound, its results starting `pending` at the deadline and ending `clean`, and that VM among what
the helper itself deleted and then saw gone (`retired`: a delete Nebius accepted from the helper
and finished successfully, then a get that found nothing), every delete the helper sent
(`deleting`) made under `cleanup_account`, as Nebius authenticated the helper's connection when it
sent it, every message checked again against the cleanup key the GPU attempt's channel file
names now, for this project, within 7 days. A clean result after a `cancel`, after a rejected
create, with nothing left to delete at the deadline, or for a VM that disappeared without the
helper's delete (also when Nebius refused that delete and you then removed the VM yourself), or
deleted by a helper restarted with another credential than the cleanup account's (the launch
editor's, say), is no rehearsal: `error rehearsal-unproven guard`. Keep the helper's credential
file unchanged from arming to `result clean`. Rehearse again if more than 7
days pass, or after the helper or its key changes: messages signed by a replaced key no longer
count.

### 7. Record the observations, then authorize (owner)

Write in the tracking issue, scrubbed, as **met**, **open** or **blocked**, with no ID, address
or message:

- **independent expiry rehearsal**: the `retrieve` line and the helper's `status` line;
- **least privilege**: each of the three accounts' groups, and for each group its permits as
  `project` or `tenant` and the role's name; and whether every role of the cleanup
  account's is one you verified deletion-only (`deletion_roles`);
- **private channel**: no public pool on the subnet, the security group's rules in effective order
  as the table of step 2 shows them, the default group's place in that order, no public address
  on the fixture's VM, and that the helper accepts no inbound connection.

Then either authorize one bounded GPU attempt (step 8), or write the exact prerequisite that is
missing and stop.

### 8. One authorized GPU run (operator)

1. Write the GPU plan (one-GPU preset, `max_duration_minutes` and `spend_ceiling_usd` as
   approved, `[trial.charges]` from step 1), review and approve it. Rewrite
   `[nebius.approval]` and `channel` for it. Configure the helper for its attempt (expiry guide,
   step 5), restart its units, and check its health.
2. Keep WSL running and start the run under the supervisor (trials guide, steps 4 and 5):
   `uv run --locked --offline python -m tools.provider_trials run nebius`. Without the
   supervisor, from the operator's shell, `uv run --locked python -m tools.provider_trials run nebius`.
3. Record, from the printed lines and `status` only:

   | Stage | Where it shows | Words |
   | --- | --- | --- |
   | supply | the summary's `preflight` and `create` stages; `reason` | `passed`; `create-rejected` with stage `denied` for a quota, stock or access refusal |
   | actual device | the worker's step code: `retrieve` on the attempt's channel file prints `certified check <passed\|failed> step <code> cleanup <result>`, and the private evidence's `engine` stage keeps the same words | matched: `step passed`, or a code only the steps after the device check end with (`container-unavailable`, `container-gpu`, `cleanup-failed`, `engine-unready`, `model-mount`, `engine-exposed`, `contract-failed`, `engine-unused`, `image-changed`, `model-changed`, `fingerprint-changed`). Not matched: `device-mismatch`. **Unmeasured**: every other code, or no certified result. That includes the codes the worker also ends with before the device check runs (`image-mismatch`, `driver-incompatible`, `fingerprint-mismatch`, `target-refused`, `timeout`, `cancelled`, `worker-error`): the code alone does not show that the device check ran, so never record a device match from them |
   | launch | the summary's `create` and `boot` stages | `passed`, `unknown` (a lost reply), `failed` (`readiness-timeout`: no worker the bootstrap key endorsed answered, or the VM was unsafe or its create failed) |
   | contract | the summary's `engine` stage, and `retrieve` | `certified check passed` or `failed` |

   The relay passes on the worker's step code and nothing else it said: no transcript leaves the
   VM. `boot` passes only once the relay has said, signed, that the bound worker answered ready
   under the key the attempt's bootstrap key endorsed (the module puts that one-time key in the
   VM's user data and its public half in the VM's `rhi-bootstrap` label, which the helper reads
   back from Nebius with the VM).

   A stage the run never reached is **unmeasured**: write it so. A refusal before any create
   prints its `error` line: record that line as the blocked preflight.

### 9. Cancel, status and reconcile (operator)

- `uv run --locked --offline python -m tools.provider_trials cancel "$ref"` stops the run at its
  next poll; the controller then deletes the VM and sends the helper its `cancel`.
- `status "$ref"` shows the phase, the reason, `unconfirmed <n>` while a resource is not yet
  confirmed gone, and the summary.
- `reconcile "$ref"` lists and deletes what is still labelled with the attempt, with the cleanup
  credential alone, after the launch authority has expired too. A disk, a snapshot or an address
  left after the VM keeps the attempt `cleanup-pending` or `unresolved` until it is gone, and so
  does a delete whose operation Nebius has not finished: the module keeps each one
  (`pending_deletes` in the private record) and reads it again at every later pass and
  `reconcile`. The same holds for a delete the helper sent: the helper publishes each one to the
  mailbox with its operation, and `reconcile` reads that operation at Nebius itself: until it is
  done the attempt stays outstanding, and retyping the reference does not resolve it. While the
  helper's messages cannot be read whole (the mailbox does not answer, or the site file no longer
  names the attempt's channel file), `reconcile` does not release the attempt by itself on an
  empty inventory: read the operations in the console before you retype the reference. So
  `reconcile` before step 11 removes the mailbox. The helper publishes a delete once it has
  followed it for up to 40 seconds, and only once the mailbox takes it: a helper that deleted
  while the mailbox did not answer has published none of its deletes, and a mailbox that reads
  whole does not show that. So once the helper may be deleting on its own (after its deadline, or
  after the controller's `cancel`), `reconcile` releases the attempt by itself on an empty
  inventory only after the helper's signed `clean` is in the mailbox, which the helper publishes
  after every delete it sent has ended. Until then the attempt stays `unresolved`: wait for the
  helper's `status` to show `result clean`, then `reconcile` again. If the helper is gone for
  good, read the **Operations** tab of the attempt's VM, disks, snapshots, images and
  allocations in the console, and retype the reference only when each is done.
- A resource that is no longer found counts as gone only when the project's operation list shows
  no unfinished operation on it, whoever sent it (a delete whose reply was lost, the helper's,
  one from the console): the module reads the operation lists of VMs, disks and images with the
  cleanup credential, on WSL and on the helper, and while one is unfinished, or the list cannot
  be read, the attempt stays outstanding and retyping the reference does not resolve it. The
  cleanup account's role must therefore be able to list the project's operations: without that,
  neither the helper nor `reconcile` ever ends clean. Snapshots and allocations have no such
  list: their operations are the owner's to read in the console.
- Every delete is written to the private record before it is sent (`delete_intents`) and stays
  there when its reply is lost: Nebius may have taken it, and nothing then names its operation.
  For a VM, a disk or an image the project's operation list settles it at the next pass. For a
  snapshot or an allocation nothing the module can read does: the attempt stays `unresolved`
  with an empty inventory, on WSL when its own delete lost its reply, and the helper's `status`
  never shows `result clean` when the helper's did. Open that snapshot or allocation's
  **Operations** tab in the console (its ID is in `delete_intents`, on WSL in the private record
  below, on the helper in `nebius-cleaner/<attempt>.json` under its channel state), and retype
  the reference at `reconcile "$ref"` only once every operation there is done. A helper left in
  that state never shows `result clean`: once you have read its operation as done, steps 10 and
  11 go on without it.
- A lost create reply is never sent again: the module finds the VM by its name,
  `rhi-trial-<attempt>`, and its create operation in the project's operation list; a VM that was
  only ever seen creating keeps the create pending until that operation says how it ended.
- The private record of the create (its request's digest, operation and VM IDs, and every delete)
  is `~/.local/state/rhi-provider-trials/nebius/<attempt>.json`, beside the evidence.

### 10. The private charge check (owner)

After the attempt is `deleted` or resolved and the helper shows `result clean`: in the console,
**Administration → Billing**, read the charges of the trials project for the trial window, by
service. Check that compute stopped with the VM's deletion, that no disk, snapshot or address of
the attempt is still charged, and that the total stays within the plan's ceiling. Write privately
what you read; in the issue, write only **within**, **over** or **unresolved**. An unexplained
charge keeps the attempt open.

### 11. Remove the setup resources, whatever the outcome (owner)

Also when the preflight was blocked and nothing was created:

1. The expiry guide's step 9: stop the helper's units, revoke the mailbox keys, keep what you
   need of the helper's state, delete the mailbox bucket, delete the helper VM, its disk and its
   address.
2. Delete the bundle bucket and its `bundle-read` key (worker guide, step 9), and
   `nebius-bundle.netrc` on WSL.
3. Delete the trial subnet and the `rhi-trial-worker` security group.
4. Delete the authorized keys of `rhi-trials-launch` and `rhi-trials-cleanup`, remove both from
   their groups, and delete the credential files on WSL and on the helper.
5. In the console, the trials project lists no VM, disk, snapshot, image, allocation or bucket of
   the trials, and **Administration → Limits** shows the usage back where it was. Record the
   disposition; anything still there keeps the cleanup open.

### Emergency: WSL cannot reconnect

The helper deletes the attempt's VM at its deadline without WSL. If it does not (`attention`, or
the helper is unreachable too), from a trusted device, in the owner's console session:

1. **Stop new launches.** Remove `rhi-trials-launch` from `rhi-trials-launchers`.
2. **Find the attempt's resources.** **Compute → Virtual machines**, **Disks**, **Snapshots**,
   **Images**, and **Networking → Allocations**: every resource whose label is
   `rhi-attempt=<attempt>`, or whose name starts with `rhi-trial-<attempt>`.
3. **Delete them**, VM first, then each disk, snapshot, image and allocation still listed, and
   watch each operation in the resource's **Operations** tab until it is done. Stopping a VM is
   not enough: it keeps its quota and its disks keep billing.
4. **On the helper**, if it answers: `helper rhi-trial-cleanup tools.provider_trials.cleanup once --config /etc/rhi-trial-cleanup/helper.toml`
   runs one pass at once; `status` must end at `result clean`.
5. Once WSL is back, `reconcile "$ref"` and resolve as in step 6.6, then steps 10 and 11. Past
   the helper's deadline `reconcile` releases the attempt by itself only if the helper published
   `result clean` (step 9): after a deletion by hand it is your word, once every operation of
   step 3 is done.

### Recover

| Line | Meaning | Fix |
| --- | --- | --- |
| `site-config-invalid site` | The site file is missing, not the operator's 0600 file, incomplete, names `editor` or `admin` as a deletion role, the same account twice, a GPU platform for the fixture, or a channel file of another attempt | Step 5 |
| `scope-unapproved scope` | `[nebius.approval]` names another project or plan, or has expired | The owner renews it for this plan |
| `rehearsal-unproven guard` | No complete, recent, independent rehearsal for this project and cleanup key | Step 6 |
| `cleanup-identity-broad account` | The cleanup account has no permit, a permit beyond the project, or a role not in `deletion_roles` | Step 3.2, or record the gap and stop |
| `scope-unsafe account` | The launch account has a permit beyond the project | Narrow its group's permit |
| `wrong-scope account` | A credential is not the configured account of the project | Step 3.4 |
| `network-unsafe network` | A public pool on the subnet, another network's group, rules that admit more than the relay, or a rule not `READY` | Step 2 |
| `option-unsupported image` or `storage` | The image is not ready, Nebius marks it unsupported for the platform or the preset, recommends other platforms, or needs a larger boot disk than 150 GiB | Pick the image again (Check, step 4) |
| `scope-unsafe scope` | The project holds a resource that is neither the helper's nor the attempt's, or a helper resource labelled as a trial's | Find it in the console. Never delete what is not the trials' |
| `create-rejected` | Nebius refused the create (quota, stock, access), or the approval had expired at the moment of sending: nothing was allocated | The private record's `refusal` or `outcome unsent`; try later or record the block |
| `create-uncertain` | No reply, or the VM read back unsafe | Wait for cleanup; never run again until `deleted` |

