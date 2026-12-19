# Provider trials: UpCloud access, plan and supply, and one private GPU trial

This guide gives the owner a first check of UpCloud on a real account. It sets up the access the
check needs, runs the read-only probe, and records a decision. It also says what must be true
before anything is ever written to UpCloud
([design](../design/external-coursework-gpus.md), sections 2, 3.3 and 5). Once that holds, "Run
one private GPU trial" sets up the trial's private network, members, helper, mailbox and bundle.
It rehearses the independent cleanup on a non-GPU fixture, runs one authorized single-card
attempt from this host, and removes every setup resource afterwards. The trial module is
`tools/provider_trials/upcloud_trial.py`.

The probe is `uv run --locked python -m tools.provider_trials probe upcloud --profile <upcloud-profile>`
(`tools/provider_trials/upcloud.py`). It sends only HTTPS `GET` requests to
`https://api.upcloud.com/1.3`, at most ten. Each exchange, the reply's body included, is cut off
after 10 seconds, and the whole run after one minute. It never retries. It creates nothing, so a
pass proves **no** allocation: the account may still fail to get a GPU when a later change asks
for one.

What the probe's part of this guide never does, and nobody does while following it (the trial's
writes are listed in "Run one private GPU trial", and nothing else is written):

- create a server, a storage device, a network, a router, an IP address or a backup;
- change a quota or ask for one to be raised, add credit or make a payment, reserve capacity;
- copy the GPU quickstart's network settings. The quickstart gives the server a public IPv4
  address and connects over SSH to it. A trial VM has no public interface (see "Before any
  write").

Everything here is written in the operator's private files or typed in the Control Panel. Never
paste a token, the account's name, a provider message, the evidence file or a price into an
issue, a pull request, a chat or CI. "Unknown" below means UpCloud's public documentation does
not say: find out in the Control Panel or from support, and never guess.

## When

- Once, before the first UpCloud trial, after the host is set up with the
  [operator host guide](provider-trials.md).
- Again after a token is rotated or revoked, the access of the probe's member changes, or the
  candidate zone or plan changes.
- Before a later change asks for any write to UpCloud: "Before any write" must hold first.
- For one GPU trial, once the owner has authorized its setup ("Run one private GPU trial").

## Check

1. **The host is ready.** In the operator's shell, the offline doctor passes for the UpCloud
   profile ([operator host guide](provider-trials.md), Act, step 6). Placeholders are notices
   there; the probe refuses them, so Act, step 2 fills every one.
2. **The API is reachable from the operator's shell.** The probe needs outbound HTTPS to
   `api.upcloud.com` on port 443 and uses no proxy. This prints an HTTP status (`401`, as no
   token is sent):

   ```sh
   curl -sS -o /dev/null -w '%{http_code}\n' --max-time 10 https://api.upcloud.com/1.3/account
   ```

3. **The candidate site.** GPU servers run in `fi-hel2` (Helsinki) and `se-pit1` (Piteå). Both
   list the RTX PRO 6000
   ([availability](https://upcloud.com/docs/products/gpu-servers/availability/)). Choose one. It
   becomes the profile's `site`.
4. **The plan.** The full, non-Spot plan with one RTX PRO 6000 (96 GB) is
   `GPU-16xCPU-80GB-1xRTXPRO6000`
   ([configurations](https://upcloud.com/docs/products/gpu-servers/configurations/)). It becomes
   the profile's `shape`. A Spot plan has `SPOT` in its name. The probe refuses it, and it
   refuses any plan with another card, more than one, or one UpCloud no longer offers.

## Act

### 1. Isolate a workspace

A new account is not needed if the existing one can hold a workspace that is used for trials
only. UpCloud says each workspace keeps its own resources (servers, storage, networks), its own
billing details, payment methods and credits, its own resource quotas, and its own SSH keys,
initialization scripts and API tokens. So "works much like a separate UpCloud account"
([Workspaces](https://upcloud.com/docs/getting-started/workspaces/), "What each workspace keeps
to itself" and "Billing and credits"). UpCloud marks Workspaces as beta, outside its standard SLAs.

**Create the workspace**, as an organization owner or admin
([Manage workspaces](https://upcloud.com/docs/getting-started/workspaces/workspace-management/)):

1. Click the workspace menu, top left of the Control Panel, under the UpCloud logo.
2. Click **Create workspace**. Select the **Organisation** and enter a **Workspace name**, for
   example `trials`. Click **Create**. The **Workspaces** page opens with the new workspace in
   the list, and you are still in your current workspace.
3. Switch to it: click the workspace menu, then the new workspace under **Workspaces**.

During the free trial, an organization can have one workspace. To create a second one, UpCloud
asks for a first payment in the workspace. This guide makes no payment. If the menu refuses to
create a workspace for that reason, record **billing eligibility** as an **open** manual
prerequisite (Verify, step 3) and stop. If a workspace already holds nothing but trials, select
it instead of creating one.

**Check it**, in the trial workspace's settings (profile menu, top right, **Settings**; or hover
over the workspace in the workspace menu and click its **Settings** icon):

| Tab | Setting | Success |
| --- | --- | --- |
| **Overview** | **Quotas**: the workspace's resource limits and its usage of them | The limits are listed. The usage is 0: no servers, storage or networks yet |
| **Billing** | The workspace's balance, automated and one-time payments, saved cards and payment history | Read only, for step 5. Change nothing |
| **Members** | Only the owner, and later the probe's member (step 2) | No other member, no pending invitation |
| **API tokens** | No token made by an Owner or Full access member | Such a token reaches everything in the workspace and outlives its creator: delete any you find |

The workspace keeps the trials' resources, bill and quotas apart from everything else. It does
**not** make the probe read-only (step 2). If the existing account cannot hold such a workspace,
stop: a new account is an owner decision outside this guide.

### 2. Give the probe a Limited access member, a token and a profile

The probe authenticates with an API token alone, with no password and no prompt. A token made by
an Owner or Full access member can do everything in the workspace and keeps working after its
creator's access is lowered. So the probe's token is made by a dedicated **Limited access**
member, the way UpCloud documents for a script
([API tokens in Workspaces](https://upcloud.com/docs/getting-started/workspaces/api-tokens/),
"Give a script limited access").

**What that member can still do.** UpCloud has no read-only workspace role. A Limited access
member can create new resources in the workspace: the
[roles table](https://upcloud.com/docs/getting-started/workspaces/roles-and-access/) grants every
Limited access member "Create new resources", and custom access only adds what existing
resources and billing it may work with. So the probe's token holds create authority that no
console setting removes, and an empty workspace does not change that. What keeps the probe from
writing is its own code: `GET` to a fixed list of paths, which its tests prove. That is not a
provider-side restriction. Until UpCloud confirms one in writing (support, step 6), record the
manual prerequisite **read-only authorization** as **blocked** in the decision (Verify, step 3).
Keep everything else as narrow as UpCloud allows:

1. In the workspace's settings, **Members** tab, click **Add member**. Enter an address you
   control that no person uses to sign in (a mailbox alias). Set **Workspace access** to
   **Limited access**. Click **Send invitation**. Do not invite it to the organisation.
2. Open the invitation, sign up with that address, and click **Accept**.
3. As the owner, leave the member's **Custom access** empty: no **Billing access and billing
   emails**, no **Technical emails**, no servers, storages, networks or other resources. The
   probe's reads (account, usage, plans, prices, templates, networks, availability) are tried
   with that. If one is refused, the probe names it (Recover), and the owner decides whether to
   grant that one type. Custom access applies to the member's existing token.
4. Sign in as the member. In the workspace's settings, **API tokens** tab, click **Add new API
   token** ([managing API tokens](https://upcloud.com/docs/guides/managing-api-tokens/)):
   - **Name**: `rhi-trials-probe`;
   - **Expiration**: the shortest that covers the trial window, never the 365-day maximum;
   - **Allow token to create tokens**: **off**. A token that may create tokens could mint one
     that outlives this one's revocation;
   - **Allowed IP ranges**: leave "Allow access from all IP addresses" unchecked and enter the
     operator host's public egress address, if it is fixed. If it is not, allowing all addresses
     is the owner's decision: say so in the decision.

   Click **Create API token** and copy the value: it is shown only once.
5. Store the token in the operator's shell, with an editor, never with `echo` or an argument:

   ```sh
   umask 077
   install -m 0600 /dev/null ~/.config/rhi-provider-trials/upcloud.token
   ${EDITOR:-nano} ~/.config/rhi-provider-trials/upcloud.token
   ```

6. Fill in **every** placeholder of the profile `~/.config/rhi-provider-trials/upcloud.toml`, with
   an editor. The probe refuses any value still in angle brackets:

   | Key | Value | Format the probe accepts |
   | --- | --- | --- |
   | `scope` | The account name that `GET /1.3/account` returns for the token (below) | That name, as printed |
   | `site` | Check, step 3 | `fi-hel2` or `se-pit1` |
   | `shape` | Check, step 4 | `GPU-16xCPU-80GB-1xRTXPRO6000` |
   | `credential_file` | The token file of step 5 | Its absolute path, a 0600 file the operator owns |
   | `model_revision` | The coursework pool's pinned model revision: `revision` under `[pools.coursework]` in `config.example.toml`, the same as `models/manifests/qwen--qwen3.8-27b-fp8.json`. The command below prints it | 40 lowercase hex digits |
   | `image_digest` | The digest of the engine image the pipeline last published for the coursework pool. In the owner's own AWS session, read the SSM parameter `/rhi/pools/coursework/release` (`src/rhi/pools/release.py`, "The parameter") and take its `engine_image` after the `@`. Copy only the `sha256:` part: the repository before the `@` carries the account | `sha256:` and 64 lowercase hex digits |

   The read-only probe checks neither release value against UpCloud. It records both privately,
   so the evidence says which release a later launch on this site would carry. To print the model
   revision, in the checkout:

   ```sh
   sed -n '/^\[pools.coursework\]/,/^\[/s/^revision = "\([0-9a-f]\{40\}\)"/\1/p' config.example.toml
   ```

To see the account name, and to read any path below by hand, in the operator's shell (the token
stays out of the command line and the history):

```sh
curl -sS --max-time 10 -H @<(printf 'Authorization: Bearer %s\n' "$(< ~/.config/rhi-provider-trials/upcloud.token)") \
  https://api.upcloud.com/1.3/account
```

What it prints is private. Read it in the terminal, and copy only the `username` into the
profile. Then run the offline doctor again (Check, step 1): it reports no `notice placeholder`.

### 3. Rotate the token

1. Sign in as the probe's member, create a new token as in step 2.4, and replace the file's
   content with an editor.
2. Run the probe (Verify). It passes its preflight with the new token.
3. On the **API tokens** tab, still as the member, delete the old token. The tab lists a
   Limited access member's own tokens only.

Rotate before the token expires, after it may have been seen, when a person with access to the
operator's account leaves, and before each trial window.

### 4. Revoke the token

- **Routine:** as the probe's member, delete the token on the **API tokens** tab. UpCloud says a
  deletion can take up to a minute to take effect.
- **Emergency, from the owner's session:** change the member's access level, or remove the member
  from the workspace (**Members** tab). A token created with Limited access stops working when
  its creator's access level changes. The owner's **API tokens** tab does not list a Limited
  access member's tokens, so this is the owner's way to end one.
- **Observation:** after a minute, the probe prints `error access-denied account`, and the `curl`
  above answers `401`.

### 5. Billing eligibility

From UpCloud's documentation: GPU servers are not part of the free trial, and promotional
credits cannot pay for them. On-demand GPU servers need a payment of at least half the value of
the promotional credits. Each account gets a limited number of GPUs, based on its history
([availability](https://upcloud.com/docs/products/gpu-servers/availability/)).

Billing is per workspace. Each workspace needs its own payment information, and credits belong to
one workspace: they cannot be used or moved in another. A new workspace starts with a balance of
zero, whatever another workspace holds
([Workspaces](https://upcloud.com/docs/getting-started/workspaces/), "Billing and credits"). So
eligibility is checked in the trial workspace itself, never in the organization's other ones:

1. As the owner, switch to the trial workspace (step 1) and open its settings, **Billing** tab.
2. Read the balance, the saved cards, the automated payments and the payment history. Success: a
   payment method is saved in this workspace, and its payment history shows the payment the rule
   above asks for.
3. On the **Overview** tab, **Billing details** holds the invoicing name, address and VAT or GST
   number. Read it; change nothing.

Do not add credit, add a card, set up automated payments or pay as part of this guide. If a
payment method or the payment is missing, record **billing eligibility** as an **open** manual
prerequisite (Verify, step 3). Making it is the owner's decision, outside this guide. Whether
the rule's "half the value of the promotional credits" counts per workspace or per organization
is unknown: ask support (step 6).

The API does not report eligibility. The probe reports only what it can read (step 6), so
eligibility stays as the owner records it.

### 6. Quota and inventory: what the probe reads

| Request (`GET`) | Success | What the probe keeps privately |
| --- | --- | --- |
| `/1.3/account` | `200`, and `username` equals the profile's `scope` | The name, and `resource_limits` |
| `/1.3/plan` | The profile's plan is listed: `family` `gpu`, `gpu_model` an RTX PRO 6000, `gpu_amount` 1, no `SPOT`, `current_offering` `yes` | Cores, memory, card, count, offering |
| `/1.3/storage/01000000-0000-4000-8000-000030700200` | The template's own details ("Get storage details", one answer, no list to page through): Ubuntu Server 24.04 LTS with NVIDIA drivers and CUDA, `type` `template`, `state` `online`, with its `size` in GiB. A `404` means the template does not exist: `option-unsupported image`. No `size` means the boot disk's minimum is unknown: `response-unusable image`, and the outcome is `unknown` | Its title, state, size and license |
| `/1.3/network/?zone=<site>` | A utility or private network in the zone, so the VM needs no public interface. Without a private network, the probe prints `notice private-network-missing network` | The count of each kind |
| `/1.3/price` | The zone is listed, with `storage_maxiops`, the boot disk's tier | The price list's `currency`, the plan's rate, the boot disk's rate per GiB, the IPv4 and backup rates |
| `/1.3/account/resource-usage` | `200`, with a count for each limit below | The account's usage of each |
| `/1.3/server?limit=100&offset=0` | `200`, or `403`: the inventory is then unknown, and only recorded | The servers this token sees and the GPUs their plans hold |
| `/1.3/device/availability?zone=<site>&type=gpu` | The zone's `gpu_plans` gives the plan an `amount` of 1 or more, observed in the last two minutes | The `amount`, and when and by whose clock it was observed |

The probe keeps these apart, and never reads an unknown as zero:

- the **allowance**: `resource_limits.gpus`, and the limits a server of the plan also consumes:
  `cores` and `memory` (against the plan's), `storage_maxiops` and `storage_total` (against the
  boot disk's minimum, 20 GiB or the template's size if larger). A limit below what one VM needs
  is `quota-exhausted`. A limit the account does not report is `quota-unreported`, and the outcome
  is `unknown`. A need the probe cannot establish (the template reports no size, the plan no cores
  or memory) is `response-unusable` on the resource that omits it, and the outcome is `unknown`;
- the **usage**: the account's own count of each, from `/1.3/account/resource-usage`. A limit
  minus its usage below what one VM needs is `quota-exhausted`. Usage that is refused, or lacks a
  count, is `quota-unreported usage`;
- the **inventory**: the servers this token sees, recorded beside the usage and never taken for
  it. A Limited access member without server access sees none of the workspace's servers;
- the **availability**: what UpCloud reports as deployable now. A fresh report that gives the
  plan 0, or omits it while naming only plans the account knows, is `no-stock`. A report that is
  missing, keyed by names the probe cannot match, malformed or stale is unknown;
- the **allocation**: never attempted, never claimed.

The evidence file under `~/.local/state/rhi-provider-trials/runs/` holds the values, and what is
billed apart from the plan:

- the billing rule, UpCloud's published one: by the hour, every started hour billed in full
  ([GPU servers](https://upcloud.com/global/products/gpu-servers/); design, section 6);
- the boot disk, billed apart from the plan and still billed while the server is stopped;
- the image's license;
- a public IPv4 address, not planned;
- backups, not planned;
- traffic, unknown;
- the unit of the `price` field, unknown: the API reference does not state it.

**Asking for more access by hand.** The only way to more GPUs is UpCloud's support (24/7 chat,
or the support page linked from the documentation): "Contact support if you need access to more
GPUs than are currently available to your account." Ask in the owner's session, never from the
probe's member. The workspace's **Overview** tab, **Quotas**, says the same for every limit: "To
raise a limit, contact support." An increase is an owner decision, outside this guide. Ask
support the same way whether a Limited access member can be kept from creating resources,
whether the GPU payment rule counts per workspace, and whether the account's terms differ from
the published billing rule.

### Recover from denied or missing access

The probe prints `error <code> <field>` lines, then the summary. A code never carries a value.

| Line | Meaning | Fix |
| --- | --- | --- |
| `credential-unreadable credential_file` | The token file is empty or holds something other than one token | Store the token again (Act, step 2.5) |
| `placeholder-refused <key>` | A profile value is still in angle brackets | Fill it in (Act, step 2.6) |
| `access-denied account` | The token is unknown, revoked or expired, or the host is outside its allowed IP ranges (`401`) | Rotate (Act, step 3). If the member was removed or changed, recreate it (step 2) |
| `access-denied <plan, image, network, price, availability>` | The member is refused that read (`403`) | The owner decides whether to grant the one resource type it names, nothing broader (step 2.3). The change applies to the existing token |
| `wrong-scope scope` | The token belongs to another workspace than the profile's `scope` | Use a token made in the trial workspace, or correct `scope`. Never point the probe at another workspace |
| `entitlement-missing plan` | The account does not see the plan | Billing eligibility (step 5), then support. Never pick another plan to get around it |
| `shape-unsupported shape` | The profile's plan is Spot, has another card, or has more than one | Set `shape` to the plan of Check, step 4 |
| `option-unsupported plan` | UpCloud no longer offers the plan (`current_offering` is not `yes`) | Blocked. Check the configurations page for its successor; a new plan is a design change |
| `option-unsupported <image, network, storage, site>` | The NVIDIA template is missing or not `online`, or a network the VM could use without a public address, the boot disk's tier, or the zone itself is missing | Choose the other zone. If both lack it, the site is blocked |
| `quota-unreported <quota, cores, memory, storage>` | The account reports no such limit | Ask support for it in writing, and record it as a manual prerequisite |
| `quota-unreported usage` | The account's usage is refused or incomplete | Read the usage in the owner's session, or ask support. Never count the visible servers instead |
| `quota-exhausted <quota, cores, memory, storage>` | The allowance is below one VM's need, or used up | Blocked. Look for orphans ("Before any write", step 4). Raising the allowance is an owner decision |
| `no-stock availability` | Nothing deployable on the plan in the zone now | Blocked for now. Try again later, or check the other zone |
| `observation-stale availability` | The report is older than two minutes, or its time is unreadable | Run again. If it persists, the host's clock (operator host guide, "Clock") |
| `response-unusable <field>` | The answer is not the documented shape, or it lacks what one VM's need is computed from (the template's `size`, the plan's cores or memory) | Inconclusive. Read the path by hand (step 2) and compare it with the API reference. Never assume the 20 GiB minimum is enough |
| `rate-limited <field>` | UpCloud answered `429` | Wait a few minutes. The probe never retries |
| `api-unavailable <field>` | A timeout, a `5xx`, a redirect, a refused connection, or the probe's own deadline | Check, step 2, then UpCloud's status page |
| `notice private-network-missing network` | The zone has no private SDN network in the workspace | A manual prerequisite of "Before any write". Do not create one under this guide |
| `notice price-unreported price` | The price list lacks the plan's rate | Read the rate on UpCloud's pricing page. A manual prerequisite |

## Before any write

Each line below is a control the trial (`tools/provider_trials/upcloud_trial.py`) relies on. The
module enforces what code can, and refuses the run with a fixed code when a check fails. What only
the real account can show, the owner demonstrates once, in "Run one private GPU trial", and
records privately. If UpCloud cannot express a line, or the owner cannot demonstrate it, that line
is **blocked**: record the exact gap and stop. Setup resources are still retired ("Run one
private GPU trial", step 13).

1. **Private-only bootstrap.** The VM has only the utility network and the trial's private SDN
   network, at a static address the site file names. It has no public interface and no password
   (`"password_delivery": "none"`, and `"create_password": "no"` on a native template). A
   cloud-init template (the template's `template_type`, read in every preflight) requires an SSH
   key: the module gives it the public half of an Ed25519 key it generates for that one create
   and discards at once, so no private half exists anywhere and the key opens nothing. The
   startup script also masks SSH, and with no public interface there is nothing to reach it on.
   The VM does not depend on an interactive login. Metadata is on. Its startup script holds no
   credential. It reads the VM's identity from the metadata service and fetches the bundle from
   the helper over the private network. It checks the index's digest and runs the worker on the
   private address. The worker attests its ephemeral key for that VM with the attempt's bootstrap
   secret. Only the VM and the relay hold that secret, and the relay trusts no other key
   (`worker.attestation`). A create body that is not private and credential-free is never sent
   (`public-exposure-refused worker`).
2. **Narrow launch authority.** A separate Limited access member holds the launch token. It is
   scoped to the trial workspace, with **Allow token to create tokens** off. UpCloud cannot limit
   it to one server of one plan. So the module is the constrained launcher: one exclusive record
   per attempt, then one `POST /server` of the checked plan, never repeated, sent with the very
   token the preflight read and checked (a token file replaced afterwards changes nothing). The
   owner shows the member's access in the Control Panel ("Run one private GPU trial", step 8).
3. **Independent deletion authority.** A third member's token is used only for cleanup: by the
   controller's own cleanup, and by the reconciler on the management host, which runs without
   WSL. That member reaches every server of the workspace and can also create, since custom
   access cannot express "delete but not create": a broad identity (`identity = "broad"`). The
   constrained interface in front of it is the module's `Cleaner`, and the site file says so with
   `constrained_interface = true`. That claim is demonstrated, not trusted: `upcloud_trial
   cleaner --plan <plan>` ("Run one private GPU trial", step 7), and every preflight again, show
   with the cleanup token and no write that the cleaner sees each helper server and refuses to
   delete it, sees no protected server, and finds nothing under the attempt's label. A failure,
   or `constrained_interface = false`, prints `cleaner-unproven guard` and the site stays
   unsupported. The rehearsal (step 8) then demonstrates the cleaner's deletion on a non-GPU
   fixture.
4. **Ownership without the label.** The label `rhi-trial-attempt=<attempt>` only selects
   candidates, and neither a title nor a timestamp proves anything (UpCloud reports `created` for
   backups only). Before the create can be sent, each host records the identifiers of every
   server and storage the cleanup token sees: WSL in the preflight, the helper when it first
   enumerates for the authorization, before it says `armed`. UpCloud never reuses an identifier,
   so what is not in that baseline was made after it. A server is the attempt's under the
   identifier the create's reply returned. After a lost reply, or on the helper, it is the
   attempt's only as the one labelled server that is not in the baseline and has the attempt's
   zone, plan, title and hostname, and exactly one disk, attached to it alone, titled after the
   attempt and of the size asked for. A title and a size can be given to any disk, so that disk
   must also be the only storage made since the baseline, besides its own backups. Any other
   storage or backup that is not in the baseline, whatever it is called now and attached or not,
   leaves which disk the create made unknown: nothing is deleted, the helper's result is
   `attention` with `ownership-uncertain`, and the owner decides ("Emergency: WSL cannot
   reconnect", item 2). Each host keeps what it saw: a storage seen once since the baseline
   counts for good, so if the other disk later disappears, the one left attached is still not
   deleted, and the decision stays the owner's. A look that UpCloud answers only in part (the
   disks listed, the backups not) still keeps what it did see. The trial
   workspace must therefore stay quiet from the preflight to the end of the attempt: create
   nothing else in it. The first server and disk established are kept, in the
   module's private record beside the site file, across restarts. A later look-alike is not the
   attempt's: cleanup stops (`cleanup-blocked`), an incident (design, section 3.3). Before the
   cascading delete, the server is stopped and waited for. Its one storage must be the
   established disk, attached to nothing else. Every backup of it must have it as its origin. No
   public or floating address may be attached. A reply that lacks one of these blocks (backups,
   addresses, interfaces) is an unknown inventory, and nothing is deleted on it.
5. **Short-window terms.** Unchanged, and the owner still confirms them against the account's
   own terms:
   - **Billing unit.** UpCloud publishes hourly billing, with every started hour billed in full.
     Budget each attempt as `ceil(minutes / 60)` hours of the plan's rate. The plan's
     `billing_increment_seconds` is `3600`.
   - **What continues after stopping.** A stopped GPU server is not billed for the server. Its
     disk is billed until it is deleted.
   - **What deletion leaves.** The trial deletes with `storages=1&backups=delete`. The attempt's
     disk, if it is ever left detached, and every backup of it stay the attempt's resources: the
     controller and the reconciler list them, the attempt stays `unresolved` and the helper's
     result is not `clean` while one exists, and `inventory` counts them. The module never
     deletes a storage on its own. Step 12 removes it.
   - **The price ceiling.** The plan's rate, plus the boot disk, the helper, the network and the
     mailbox, stays under the plan's ceiling. If the price list's currency is not USD, the
     conversion is the owner's decision. The price list's rate is recorded in the site file
     (`price_list_rate`). A run whose live rate differs is refused as `plan-changed price`,
     whatever the plan's dollar figure says.

## Run one private GPU trial

One on-demand, single-card VM per owner-approved attempt, in the isolated trial workspace. No
coursework pool is booked. No production service, no student traffic and no AWS change is
involved, and there is no reservation and no automatic fallback to the other provider. A Nebius
probe or trial can succeed or fail without blocking this one.

In this section `trials` stands for the operator's command, from the checkout, as the
[operator host guide](provider-trials.md) runs it:
`uv run --locked --offline python -m tools.provider_trials`, and `trial` for
`uv run --locked --offline python -m tools.provider_trials.upcloud_trial`. Both run from a plain
shell: nothing else goes on `PYTHONPATH`. `helper <user> <module> <arguments>` is the management
host's function of the [expiry guide](provider-trials-expiry.md), Act, step 3.

### 1. Authorize the setup, before anything is created

The setup resources are billed from the moment they exist. They are the management host and its
disk, the private network, the bundle and mailbox buckets, and the non-GPU fixture of the
rehearsal. The owner authorizes their cost and lifetime first, separately from any GPU attempt.
Write the approval file, a 0600 file at `~/.config/rhi-provider-trials/upcloud-approval.toml`
in the operator's account:

```toml
[setup]
authorized_at = 2027-01-01T09:00:00Z  # from when the setup may exist
retire_by = 2027-01-08T09:00:00Z      # every setup resource removed by then (step 13)
ceiling_usd = 30.0                    # helper, disk, network, buckets, bundle and fixture together
```

Every run checks it. `setup-unauthorized approval` means the file is missing, it is not the
operator's 0600 file, or it is past `retire_by`. It also means a plan outlives `retire_by`, or
the fixture's plan exceeds `ceiling_usd`. Nothing is created without it. The GPU attempt's own
approval comes later (step 9).

### 2. The private network

As the owner, in the trial workspace: **Network**, **Private networks**, **Create private
network**. Choose the plan's zone, an unused prefix such as `10.255.0.0/24`, DHCP on, **no**
router and no gateway: nothing on it reaches the internet. Read its UUID on its page. It becomes
the site file's `network`. Choose two addresses in the prefix: the helper's (`helper_address`,
for example `10.255.0.10`) and the VM's (`worker_address`, for example `10.255.0.20`), outside
the DHCP range. The module refuses a public, loopback or wildcard address
(`public-exposure-refused site`).

### 3. The members and their tokens

Three Limited access members, each created as in Act, step 2: the probe's, the **launch**
member's and the **cleanup** member's. Each has its own token, with the shortest expiry that
covers the setup's lifetime and **Allow token to create tokens** off. **Allowed IP ranges** is the
operator host's egress address for the launch token. For the cleanup token it is that address and
the management host's public address. Store each token with an editor, never `echo`:

- the launch token, on WSL only, at `~/.config/rhi-provider-trials/upcloud-launch.token` (0600);
- the cleanup token at `/etc/rhi-trial-cleanup/upcloud.token` on **both** hosts (the plan names
  one path for both). On WSL that folder is the operator's, 0700, and the file 0600. On the
  helper both belong to `rhi-trial-cleanup`.

Read each member's user name with its own token, from WSL:

```sh
curl -sS --max-time 10 -H @<(printf 'Authorization: Bearer %s\n' "$(cat ~/.config/rhi-provider-trials/upcloud-launch.token)") https://api.upcloud.com/1.3/account
curl -sS --max-time 10 -H @<(printf 'Authorization: Bearer %s\n' "$(cat /etc/rhi-trial-cleanup/upcloud.token)") https://api.upcloud.com/1.3/account
```

The launch member's `username` becomes the plan's `scope`; the cleanup member's, the site file's
`cleanup_account`. They must differ. What these print is private.

### 4. The management host and the bundle server

Create one small CPU server in the trial workspace as the management host, from a native
template, with an SSH key of the owner's for its own administration. Give it a public interface
whose firewall admits nothing inbound, so it can reach UpCloud's API and the object storage, and
a private interface on the network of step 2, at `helper_address`. Prepare it as the
[expiry guide](provider-trials-expiry.md), Act, steps 3 to 6, describes, with the cleanup token of
step 3, through the UpCloud console (**Servers**, the helper, **Console**) since nothing is
admitted inbound. Its server UUID goes in the site file's `helpers`. Then add the bundle server, a
third user that serves files on the private address only:

```sh
useradd --system --create-home --home-dir /var/lib/rhi-trial-bundle --shell /usr/sbin/nologin rhi-trial-bundle
install -d -m 0755 -o rhi-trial-bundle -g rhi-trial-bundle /srv/rhi-trial-bundle
systemd-run --unit=rhi-trial-bundle --uid=rhi-trial-bundle \
  python3 -m http.server --bind <helper_address> --directory /srv/rhi-trial-bundle <bundle_port>
```

In `/etc/nftables.d/rhi-trial.nft`, on the private interface, admit to `<bundle_port>` only
`worker_address`, and let `rhi-trial-relay` reach `worker_address` on `worker_port` and nothing
else on that network. Nothing else is admitted inbound on either interface.

### 5. The mailbox

Create the mailbox bucket and its three role keys in UpCloud's Managed Object Storage, in the
trial workspace, as the [expiry guide](provider-trials-expiry.md), Act, step 2, describes: the
`controller` key on WSL, the `cleanup` and `relay` keys on the helper, each in its own user's
0600 file. Check there that the controller's key cannot write under `cleanup/` or `relay/`, that
the cleanup key cannot write under `controller/` or `relay/`, and that an unsigned or anonymous
write is refused. Those refusals are the private channel's observation (step 8).

### 6. The bundle and the bootstrap secret

Build and verify the bundle on WSL as the [worker guide](provider-trials-worker.md), steps 1 to
4, describes, for the GPU plan of step 9. On UpCloud the VM holds no object storage key: the
bundle reaches the helper through a separate bundle bucket, and the VM fetches it from the bundle
server over the private network.

1. **Stage it for the helper**: the worker guide's step 5, with its `bundle-upload` and
   `bundle-read` keys, in the trial workspace's object storage. Upload `worker.toml` (step 4's)
   beside the index. Delete `bundle-upload` at once afterwards. The `bundle-read` key goes to the
   helper only, in `rhi-trial-bundle`'s 0600 `rclone.conf`, never to WSL's channel files or the VM.
2. **Copy it to the bundle server**, as root on the management host. The attempt's folder is
   `rhi-trial-bundle`'s alone (0750), and the bootstrap secret is written under `umask 077`, so it
   is 0600 from its first byte. Only the bundle server (which serves it to `worker_address` alone,
   step 4) and the relay (its own 0600 copy) can read it:

   ```sh
   install -d -m 0750 -o rhi-trial-bundle -g rhi-trial-bundle /srv/rhi-trial-bundle/<attempt>
   sudo -u rhi-trial-bundle rclone --config /var/lib/rhi-trial-bundle/rclone.conf copy "bundle-read:<bucket>/<attempt>/" /srv/rhi-trial-bundle/<attempt>
   (umask 077 && python3 -c 'import secrets; print(secrets.token_hex(32))' > /srv/rhi-trial-bundle/<attempt>/bootstrap.key)
   install -m 0600 -o rhi-trial-relay -g rhi-trial-relay /srv/rhi-trial-bundle/<attempt>/bootstrap.key /etc/rhi-trial-relay/bootstrap.key
   chown -R rhi-trial-bundle:rhi-trial-bundle /srv/rhi-trial-bundle/<attempt>
   chmod 0600 /srv/rhi-trial-bundle/<attempt>/bootstrap.key
   ```

3. **Read it back as the VM will, over HTTP**, as root on the management host. This is the
   verification that counts, before any GPU is paid for: it fetches what the startup script
   fetches, from the same address, and checks it with the same index. The checks run in a
   subshell that stops at the first command that fails, so no marker is printed after it. Every
   download is a command of its own, written to a file and then checked, as in the startup
   script: a transfer that ends early stops the subshell whatever it had already delivered.

   ```sh
   cd /var/tmp && served=$(mktemp -d rhi-served.XXXXXX) && cd "$served" && (
     set -eu
     base="http://<helper_address>:<bundle_port>/<attempt>"
     curl -fsS --max-time 60 -o bundle.sha256 "$base/bundle.sha256"
     echo "<bundle_sha256>  bundle.sha256" | sha256sum --check --strict
     cut -c67- bundle.sha256 | while read -r name; do mkdir -p "$(dirname "$name")"; curl -fsS --max-time 900 -o "$name" "$base/$name"; done
     sha256sum --check --strict --quiet bundle.sha256
     echo served-bundle-ok
     curl -fsS --max-time 60 -o worker.toml "$base/worker.toml"
     grep -qx 'bundle_sha256 = "<bundle_sha256>"' worker.toml
     echo served-config-ok
   ); cd /var/tmp && rm -rf "$served"
   ```

   Only `served-bundle-ok` and `served-config-ok`, both of them, let the trial go on. Anything
   else, `bundle.sha256: FAILED` or a `curl` error included, and nothing has been launched: copy
   it again (item 2).

`<bundle_sha256>` is the index's digest, the worker guide's step 4 `$digest`. It becomes the site
file's `bundle_sha256`. The startup script refuses another index, and a `worker.toml` with
another digest. The bootstrap secret never leaves the management host and the VM. It is not in
the create's request, the journal, the evidence or the mailbox.

### 7. The site files, the attempts' channels, and the cleaner's demonstration

On WSL, copy `tools/provider_trials/example-upcloud-site.toml` to
`~/.local/state/rhi-provider-trials/upcloud-site.toml` (0600) and fill every key. Keep the
example's cleanup path (`mechanism = "management-host"`, `identity = "broad"`,
`constrained_interface = true`): the demonstration below and every preflight hold it to that.
`protected` lists the UUIDs of servers outside the trial workspace that must stay untouched. The
run checks, with a read and never a write, that neither token can see them (`scope-unsafe
scope`). On the helper, each of `rhi-trial-cleanup` and `rhi-trial-relay` has the same file in its
own `~/.local/state/rhi-provider-trials/`, with `role = "helper"` and the same values as WSL's for
everything its cleaner applies to an attempt: `network`, `worker_address`, `cleanup_account`,
`protected`, `helpers`, the cleanup path, `rehearsal_attempt` and `boot_disk_gib`. The helper's
`armed` carries a digest of them, and WSL sends no create unless it matches its own (`guard-evidence-stale
guard`, and the authorization is cancelled at once). The role matters as much as the values: only
under `role = "helper"` does the cleaner record its own baseline (Before any write, item 4) when
it first holds the authorization, and it says `armed` only once that baseline is kept. A copy of
WSL's file on the helper (`role = "controller"`) never says `armed`, so the run ends with the
same `guard-evidence-stale guard` and nothing is created. The helper keeps that digest with its
baseline, and from then on serves the attempt under no other: do not change these values, or the
cleanup token, on the helper while an attempt is open. A helper restarted with another cleanup
member, or with other values, deletes nothing of the attempt: its result is `attention` with
`ownership-uncertain`, and the attempt is settled from WSL (`trials reconcile <ref>`) or by the
emergency steps. Before each listing, and before a delete's first write, the cleaner also reads
from UpCloud that its token is `cleanup_account`'s. The
relay's file also has the `[helper]` table (`relay_state`, `bootstrap_key`). Print the WSL file's
digest for the approval (step 9):

```sh
trial digest
```

For each attempt, the rehearsal's and the GPU's, write the controller's channel configuration at
`<channels>/<attempt>.toml`, and the helper's two, as the expiry guide's Act, step 5, describes.
In `helper.toml`'s `[cleanup]` table, write the same cleanup path as the site files
(`mechanism = "management-host"`, `identity = "broad"`, `constrained_interface = true`): the
reconciler reads it there, and refuses to act on a broad identity without it. Then run the doctor and the read-only probe (Verify, step 1) with the probe's own profile.

**Demonstrate the constrained cleaner** on both hosts, before the fixture exists, with the
fixture's plan (step 8):

```sh
trial cleaner --plan <fixture plan>                                                   # WSL
helper rhi-trial-cleanup tools.provider_trials.upcloud_trial cleaner --plan <fixture plan>  # the helper
```

Each prints `cleaner refused helpers <n> protected <m> writes 0`: with the cleanup token, the
cleaner saw each of the `n` helper servers and refused to delete it at the point of deletion,
could not see any of the `m` protected servers, and found nothing under the attempt's label. It
sends `GET` requests only. `error cleaner-unproven guard` means the demonstration failed: a
helper it cannot see, a protected server it can, or a refusal that did not happen. The site stays
unsupported until it passes. Record the line privately (step 8, item 6).

### 8. Rehearse the independent cleanup without a GPU

The fixture's attempt is the site file's `rehearsal_attempt`. Its plan uses a CPU plan (for
example `1xCPU-2GB`) as `shape`, a 15-minute `max_duration_minutes`, a spend ceiling within the
setup's `ceiling_usd`, and the same credential files. Its `approved_writes` holds
`arm-expiry`, `create-server`, `delete-server` and `stop-server`.

1. `trials plan --plan <fixture plan>`, then `trials approve --plan <fixture plan>`. Configure
   the helper's units for the fixture's attempt and check their health (expiry guide, step 6).
2. Start the run as the operator host guide's "Run one trial", step 5 does, with `run upcloud`.
   In another terminal, `trials status <ref>` until it shows `created`.
3. **Take WSL offline.** In PowerShell, `wsl --shutdown`. Wait until the deadline (the run's
   start plus `max_duration_minutes` plus 15 minutes) has passed, plus five minutes. On the
   helper, `helper rhi-trial-cleanup tools.provider_trials.cleanup status --config
   /etc/rhi-trial-cleanup/helper.toml` shows `result clean`. In the Control Panel, nothing
   labelled with the fixture's attempt remains, no storage titled `rhi-trial-<fixture attempt>-boot`
   is left, and the helper is still there.
4. Start WSL. `trials reconcile <ref>` finds nothing. It shows `unresolved`, since WSL never saw
   the fixture deleted. Retype the reference when asked, after checking the Control Panel, and
   the attempt becomes `resolved-by-operator`.
5. Prove it:

   ```sh
   trial rehearsal --plan <GPU plan>
   ```

   `rehearsal proven` requires everything below. The mailbox holds the cleanup role's signed
   `armed`, and a create it saw succeed. It bound exactly one fixture. Its `clean` result names
   that fixture among the deletes UpCloud accepted from it, and became due at the deadline, not
   by a cancellation. That was within the last seven days, in the GPU plan's scope. UpCloud
   answers `404` for the fixture now. Its signer is the cleanup key the approval names (step 9).
   Its `armed` carries the digest of what the helper's cleaner applied during the rehearsal, and
   that must be what WSL's site file says now: the same `cleanup_account`, `network`,
   `worker_address`, `protected`, `helpers`, cleanup path, `rehearsal_attempt` and
   `boot_disk_gib`. The reconciler's `clean` result carries the same digest, kept with each
   delete as its cleaner sent it: an `armed` from one cleanup member and a deletion by another
   proves nothing.
   Before that approval exists the line is `rehearsal proven cleanup_key <key>`: that key, and
   no other, goes into the approval's `cleanup_key`. A fixture the controller deleted (WSL stayed
   on), one cancelled early, one whose delete UpCloud refused, or one that vanished some other
   way prints `error rehearsal-unproven rehearsal`. Repeat the rehearsal with a new attempt in
   those cases. A new cleanup key needs its own rehearsal: every message is checked again under
   the key the channel configuration names now, so messages signed by the old key prove nothing,
   even when an earlier check read them. So does a replaced cleanup member, or any other change
   to the values listed above: what one member's token was shown to do says nothing of
   another's, so write a new `rehearsal_attempt` in both site files and rehearse again with it.
   The GPU run checks the same proof again.
6. **Record privately, for A3**, as **met** or **blocked**:
   - the independent expiry: the reconciler's `clean`, while WSL was off, and `rehearsal proven`;
   - least privilege: each member's **Workspace access** and **Custom access**, each token's
     expiry, IP ranges and **Allow token to create tokens** off; the `cleaner refused ...` lines
     of step 7. The probe's and launch members cannot read a protected server (the run checks
     it);
   - the private channel: the mailbox policy refusals of step 5, the served bundle's read-back of
     step 6, and no public interface on the fixture (its page in the Control Panel).

   If any line is blocked, stop here, write down the exact missing prerequisite, and go to
   step 13.

### 9. Approve the scope and the GPU attempt

Add the scope approval to the approval file of step 1:

```toml
[scope]
scope = "<the plan's scope>"
site = "<the plan's zone>"
site_digest = "sha256:<what trial digest printed>"
cleanup_key = "<the cleanup role's public key: the one the rehearsal proved>"
relay_key = "<the relay role's public key>"
approved_at = 2027-01-02T09:00:00Z
expires_at = 2027-01-03T09:00:00Z
```

It covers this site file, these helper keys, and that window only. A changed site file, another
key or scope, or a lapsed window prints `scope-unapproved approval`. The approval is read
again once the module's record of the create is written, as the last act before the create. One
that has lapsed by then, or lapses before the create's deadline, sends nothing, and the attempt
is `cancelled-before-dispatch`. Then write the GPU plan with the `shape`
`GPU-16xCPU-80GB-1xRTXPRO6000`, `billing_increment_seconds = 3600`, the four writes of step 8 in
`approved_writes` (the module's stop is a write of its own: without it, `write-unapproved
trial`), and the credential files of step 3. Approve it (`plan`, then `approve`), and configure
the helper for its attempt (step 6's bundle, expiry guide step 5).

### 10. One authorized run

Start it as the operator host guide's "Run one trial", step 5 does: `run upcloud`. Before the
create it refuses, with nothing armed and nothing created, on any of these:

| Line | Meaning |
| --- | --- |
| `error setup-unauthorized approval`, `error scope-unapproved approval` | Step 1 or 9 |
| `error site-config-invalid site`, `error public-exposure-refused site` | The site file (step 7) |
| `error cleaner-unproven guard` | The constrained cleaner's demonstration (step 7) failed, or the site file has `constrained_interface = false` |
| `error attempt-reused trial` | This attempt was already sent once, or something is already labelled or named after it |
| `error no-stock availability`, `error quota-exhausted <field>`, `error access-denied account`, `error wrong-scope scope` | The fresh preflight and quota, for the boot disk requested (`boot_disk_gib`) (Act, "Quota and inventory", and Recover) |
| `error option-unsupported storage` | `boot_disk_gib` is smaller than the template |
| `error option-unsupported image` | The template is not an online template of a known type |
| `error scope-unsafe scope` | A protected server is visible, or the cleanup token is the launch member's |
| `error option-unsupported network` | The site's private network is not in the zone |
| `error rehearsal-unproven rehearsal` | Step 8, or a cleanup key, cleanup member or cleaner configuration other than the one rehearsed |
| `error plan-changed price` | The price list no longer reports the recorded rate |
| `error api-unavailable scope` | A read of the scope or the baseline did not answer: run again |

Then the one create, the readiness wait (the helper's binding of the VM, and the relay's `ready`
once the attested worker answered and took the check), the synthetic check run by the relay, and
the cleanup by the controller itself. The phases and the end states are the operator host
guide's. The summary's `boot` stage passes only on the relay's `ready`.

**Record privately, for A4**, from the summary line, `status`, `retrieve` (step 12) and the
relay's private record, read on the helper as root:

```sh
cat /var/lib/rhi-trial-relay/<attempt>/relay-detail.txt   # the relay's channel state folder (expiry guide, step 5)
```

It holds one line in the worker's own fixed words: `step <code> test_inference <outcome>
test_health <outcome> test_metrics <outcome> test_bearer_secret <outcome> seconds <stage> <n> ...`
(worker guide, step 8, for the codes). Record:

- supply: the preflight's availability and quota, or the `error` line that refused them;
- the launch: the summary's `create` stage (`passed`, `denied`, which is a refusal by UpCloud, or
  `unknown`, which is a lost reply) and its `boot` stage;
- the actual device: `step passed` (the worker's device check found the full card, its driver
  and the container's view of it as the worker guide's step 8 requires), or the device step that
  failed (`device-mismatch`, `driver-incompatible`, `container-gpu`); `retrieve` prints the same
  step code from the mailbox, should the helper be gone;
- the contract: the four tests' outcomes from the same line, and `retrieve`'s `certified check
  passed` or `failed`;
- each stage that did not run, named as **unmeasured** (no `relay-detail.txt` means the check was
  never reported: device and contract unmeasured).

A blocked preflight is recorded the same way: its `error` line, and every later stage as
unmeasured.

### 11. Cancel

`trials cancel <ref>` asks the running controller to stop and clean up (operator host guide,
"Run one trial", step 6).

### 12. Reconcile, retrieve, and check the charges

After any end, and after any WSL restart:

```sh
trials status <ref>
trials reconcile <ref>
uv run --locked --offline python -m tools.provider_trials.channel retrieve --config <channels>/<attempt>.toml
trial inventory --plan <GPU plan>
```

`retrieve` prints `certified check <passed|failed> step <code> cleanup <pending|clean|attention>`
(the worker's step code, as the relay signed it), from the mailbox alone. `inventory` first checks that the cleanup token is the site file's
`cleanup_account` and sees the helper servers, and prints `error scope-unsafe <account,
inventory>` otherwise: an empty count under another member proves nothing. Then it prints
`inventory servers <n> disks <n> backups <n>`. It counts every trial's labelled servers, every
disk titled as a trial's, and every backup of one, or of a disk that is gone. A new title hides
nothing: it also counts what this host's private records name (each attempt's server and disk,
and every storage seen since its baseline), wherever it is attached now, a helper included. And
it counts whatever else was made since the baseline of any recorded attempt, besides the helpers,
the fixture's template and the disks attached to the helpers that no record names. So
run it on WSL, where the records of the attempts are, and keep them
(`~/.local/state/rhi-provider-trials/upcloud-trial/`) until this step is done: a record it cannot
read prints `error api-unavailable inventory`, never an empty count. It exits 0 only when
all three are 0. A disk or a backup left behind keeps the attempt `unresolved`
(`cleanup-unresolved`) and the helper's result from `clean`. Remove it as the owner, after
checking it is the trial's (title `rhi-trial-<attempt>-boot`, or the `disk` identifier in the
attempt's record, or a backup whose `origin` is that disk): in the Control Panel, **Storage**,
the disk or the backup, **Delete**; or with the cleanup token, as in the emergency steps below.
Then `trials reconcile <ref>` and `inventory` again.

**The private charge check**, as the owner: in the trial workspace's settings, **Billing**, read
the usage and invoices for the window. The GPU plan's started hours, the disk, the helper and the
network must be all there is. Compare them with the plan's estimate. Record them privately, never
in an issue.

**Record privately, for A5**: the final operations (the journal's phase, `retrieve`'s line), the
`inventory` line, the setup resources still outstanding, and the charges. Then record the
disposition: **settled**, or **cleanup open** with what remains. An `unresolved` attempt stays
open until "Resolve an unresolved attempt" in the operator host guide settles it.

### 13. Remove the setup resources, after every outcome

Do this after a pass, a failure, an abort, or a blocked preflight or rehearsal, once `inventory`
prints zeros and the helper's result is `clean`, or the owner has resolved it:

1. Stop the helper's units and the bundle server (`systemctl disable --now rhi-trial-cleanup
   rhi-trial-relay`, `systemctl stop rhi-trial-bundle`). Delete `/srv/rhi-trial-bundle` and
   `/etc/rhi-trial-relay/bootstrap.key`.
2. Delete the bundle bucket's objects, the bucket and the `bundle-read` key (worker guide,
   step 9). Delete the mailbox's objects, its bucket and its three keys. Keep what you need
   first, in the operator's private state (expiry guide, step 9).
3. Delete the management host with its disks (**Delete storages** selected), then the private
   network.
4. Delete the launch and cleanup tokens, and remove the launch and cleanup members (**Members**
   tab). Delete `/etc/rhi-trial-cleanup/upcloud.token` and the launch token file on WSL.
5. In the Control Panel, check that the workspace holds no server, storage, backup, network or
   object storage of the trials, and that nothing is still billed. Record it (A5).

Never remove the helper while its result is `pending` or `attention`. It is the only thing still
watching the attempt.

### Emergency: WSL cannot reconnect

The reconciler on the helper deletes the attempt at its deadline without WSL. To act sooner, or
if the reconciler itself is down:

1. **The helper, once:**
   `helper rhi-trial-cleanup tools.provider_trials.cleanup once --config /etc/rhi-trial-cleanup/helper.toml`.
   It deletes nothing before the deadline unless the controller's `cancel` is in the mailbox.
2. **By hand, with the cleanup token, on the helper as root.** List what carries the label, and
   check each server's title, hostname, plan, zone and its one disk against the attempt before
   touching it:

   ```sh
   auth=$(mktemp)   # the header, in a file of root's alone (0600): never on a command line
   printf 'Authorization: Bearer %s\n' "$(cat /etc/rhi-trial-cleanup/upcloud.token)" > "$auth"
   api=https://api.upcloud.com/1.3
   curl -sS --max-time 10 -H @"$auth" "$api/server?label=rhi-trial-attempt%3D<attempt>"
   curl -sS --max-time 10 -H @"$auth" "$api/server/<uuid>"
   curl -sS --max-time 10 -H @"$auth" "$api/storage/<disk-uuid>"   # its one disk: title, "servers" (this server alone), "backups"
   curl -sS --max-time 10 -H @"$auth" "$api/storage/<backup-uuid>" # each backup it names: "origin" must be the disk
   curl -sS --max-time 10 -H @"$auth" -H 'Content-Type: application/json' -X POST \
     -d '{"stop_server": {"stop_type": "hard", "timeout": "60"}}' "$api/server/<uuid>/stop"
   # once GET /server/<uuid> shows "state": "stopped", and its only disk is the attempt's, attached to it alone:
   curl -sS --max-time 10 -H @"$auth" -X DELETE "$api/server/<uuid>?storages=1&backups=delete"
   # what may remain billed: the attempt's disk, and every backup whose origin is it
   curl -sS --max-time 10 -H @"$auth" "$api/storage/private"   # look for title rhi-trial-<attempt>-boot
   curl -sS --max-time 10 -H @"$auth" "$api/storage/backup"    # look for "origin": "<disk-uuid>"
   # only for a detached disk of the attempt, or a backup whose origin is its disk:
   curl -sS --max-time 10 -H @"$auth" -X DELETE "$api/storage/<disk-uuid>?backups=delete"
   curl -sS --max-time 10 -H @"$auth" -X DELETE "$api/storage/<backup-uuid>"
   rm -f "$auth"
   ```

   What these print is private. If the helper's result is `attention` with
   `ownership-uncertain`, a disk may have been detached, renamed or replaced. The two listings
   above show every storage and backup of the workspace, whatever its title: each one that is
   not the helper's is the attempt's or unexplained, and the owner decides for each before
   deleting anything.
3. **The Control Panel**, as the owner: **Servers**, the attempt's server, **Shut down**
   (**Hard stop**), then **Delete**, with **Delete storages** and backups selected. Then
   **Storage**: no disk titled `rhi-trial-<attempt>-boot`, and no backup of it, remains.
4. **Revoke the launch authority**: lower or remove the launch member (Act, step 4,
   "Emergency"), so nothing more can be created with its token.
5. When WSL is back, `trials reconcile <ref>`, then step 12.

## Verify

1. **Run the probe**, in the operator's shell, after the doctor passes with no placeholder:

   ```sh
   cd ~/research-harness-inference && uv run --locked python -m tools.provider_trials probe upcloud --profile ~/.config/rhi-provider-trials/upcloud.toml
   ```

   It prints any `error` or `notice` lines, then one summary line: JSON with the provider, each
   stage (`preflight`, `quota`) and its outcome, relative times, and `created` and `deleted`,
   both 0. It exits 0 only when the outcome is `passed`.
2. **Decide**, from the summary's `outcome`:

   | Outcome | Decision |
   | --- | --- |
   | `passed` | **proceed**: to "Before any write", never straight to a launch |
   | `denied`, `unsupported`, `no_capacity` | **blocked**: fix what the line names (Recover), or leave the site disabled |
   | `unknown`, `failed` | **inconclusive**: the probe could not tell. Run again, or settle the unknown by hand |

3. **Record the decision**, scrubbed, as a comment on the tracking issue. Write only:
   - the summary line exactly as printed;
   - the `error` and `notice` lines;
   - the decision word;
   - each manual prerequisite, named from this list, as **open**, **met** or **blocked**:
     - read-only authorization: **blocked** until UpCloud confirms a way to keep the probe's
       member from creating (Act, step 2);
     - token settings: expiry, no token creation, allowed IP ranges;
     - billing eligibility;
     - GPU allowance confirmed by support;
     - account usage readable;
     - private network;
     - price;
     - account-specific billing exceptions;
     - launch authority;
     - deletion authority;
     - private bootstrap.

   Never write the account name, the zone, the plan's rate, the currency, a provider message, the
   evidence file or its path. The evidence file stays in the state folder.
