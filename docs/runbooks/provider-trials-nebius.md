# Provider trials: Nebius access, regular GPU quota and launchable capacity, without launching

This guide gives the owner a first check of Nebius AI Cloud on the existing account. It sets up
an isolated project and the narrow identity the check needs, runs the read-only probe, and
records a decision. It also says what must be verified before anything is ever written to Nebius
([design](../design/external-coursework-gpus.md), sections 2, 3.3 and 5).

The probe is `uv run --locked python -m tools.provider_trials probe nebius`
(`tools/provider_trials/nebius.py`). It talks to Nebius's API through the pinned Python SDK
(`nebius==0.6.54`, in `uv.lock`). It makes one token exchange, then at most twenty-four reads,
each a `get`, `list` or `estimate` call that the SDK adapter allows. Each question is asked once,
except three lists that Nebius answers at most 100 at a time (the region's public images, the
project's VMs and the Capacity Advisor's advice): the probe reads up to five pages of each. Any other method is refused before it is sent. Each call is cut off after 10 seconds, and
the whole run after one minute. The SDK's retries are off, so nothing is retried. The probe creates nothing, so a pass proves **no**
allocation: the project may still fail to get a GPU when a later change asks for one. The Capacity
Advisor is a hint as of its own timestamp, never a promise.

What this guide never does, and nobody does while following it:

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
