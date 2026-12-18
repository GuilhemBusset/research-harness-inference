# Provider trials: UpCloud access, plan and supply, without launching

This guide gives the owner a first check of UpCloud on a real account. It sets up the access the
check needs, runs the read-only probe, and records a decision. It also says what must be true
before anything is ever written to UpCloud
([design](../design/external-coursework-gpus.md), sections 2, 3.3 and 5).

The probe is `uv run --locked python -m tools.provider_trials probe upcloud`
(`tools/provider_trials/upcloud.py`). It sends only HTTPS `GET` requests to
`https://api.upcloud.com/1.3`, at most ten. Each exchange, the reply's body included, is cut off
after 10 seconds, and the whole run after one minute. It never retries. It creates nothing, so a
pass proves **no** allocation: the account may still fail to get a GPU when a later change asks
for one.

What this guide never does, and nobody does while following it:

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

No later change creates anything on UpCloud until each line below is established, written down
privately by the owner, and proven by a provider-side test where it says so. If UpCloud cannot
express a line, the line is **blocked** and the site stays disabled (design, section 5).

1. **Private-only bootstrap.** The VM has no public interface: only the utility network and a
   private SDN network routed over an encrypted link to the AWS relay subnets. There is no public
   engine, metrics or control listener. The quickstart's public IPv4 interface and SSH login are
   not used. The bootstrap channel must bind the worker's ephemeral key to the one created VM and
   generation. It runs through UpCloud's metadata service, which the NVIDIA image needs
   (`"metadata": "yes"`). Whether that binding can be proven is **unknown**. How the VM reaches
   its site's artifacts without a public address is **unknown**: a private route, or a NAT
   gateway, which is a write.
2. **Narrow launch authority.** A separate Limited access member, distinct from the probe's,
   holds the only token that may create. It is scoped to the trial workspace, with **Allow token
   to create tokens** off. Every Limited access member can create resources of any type, so
   custom access cannot limit it to one server of one plan: that is **blocked** on UpCloud's
   side. The limit must come from a constrained launcher that holds the token and creates only
   the trial's server, and from the workspace's resource limits if support can set them. Prove
   both with a provider-side test before granting it.
3. **Independent deletion authority.** A third member and token are used only by the cleanup job.
   They can list, stop and delete the trial's servers, storage and backups. On UpCloud, that
   member can also create (step 2): custom access cannot express "delete but not create". So a
   constrained cleanup service holds the token, runs in the trial workspace independent of AWS
   and of this host (design, section 5, "Loss of AWS or a site"), and its scope is proven by a
   provider-side test. Otherwise the site is blocked.
4. **Orphan inventory.** Every resource an attempt creates carries its unique creation label.
   Before and after every trial, list by that label, and treat any match without a live attempt
   as an orphan:
   - servers: `GET /1.3/server?label=<key>%3D<attempt>` (the server list filters by label);
   - storage: `GET /1.3/storage/private?label=<key>%3D<attempt>` and `GET /1.3/storage/backup`;
   - networks: `GET /1.3/network/?zone=<site>`;
   - the account's usage, `GET /1.3/account/resource-usage`, which also counts what the
     cleanup token cannot see.

   Multiple matches freeze the site and raise an incident (design, section 3.3).
5. **Short-window terms.** The owner confirms these against the account's own terms:
   - **Billing unit.** UpCloud publishes hourly billing with every started hour billed in full.
     A five-minute trial costs a full hour of the plan. A trial of 61 minutes costs two. Budget
     each trial as `ceil(minutes / 60)` hours of the plan's rate, and keep `deadline_minutes`
     just under a whole number of hours. Whether the account's terms make an exception is for the
     owner to confirm with support.
   - **What continues after stopping.** A stopped GPU server is not billed for the server.
     Its storage and any public address are billed until they are deleted or released. The boot
     disk is billed apart from the plan, by the hour, from the moment it exists.
   - **What deletion leaves.** Deleting a server keeps its storage unless the request asks
     otherwise. A trial deletes with `storages=1&backups=delete`, then checks that the labelled
     storage and backups are gone.
   - **The price ceiling.** The plan's hourly rate, plus the boot disk's rate times its size,
     stays under the profile's `max_hourly_usd`, and the started hours of the window under
     `max_total_usd`. If the price list's currency is not USD, the conversion is the owner's
     decision.
   - **The window.** The profile's `deadline_minutes` bounds the trial. Cleanup is armed before the
     create. At the deadline: stop, wait for `stopped`, delete with storage and backups, then
     verify the server answers `404` and no labelled storage or backup remains.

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
