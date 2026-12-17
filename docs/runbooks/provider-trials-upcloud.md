# Provider trials: UpCloud access, plan and supply, without launching

This guide gives the owner a first check of UpCloud on a real account. It sets up the access the
check needs, runs the read-only probe, and records a decision. It also says what must be true
before anything is ever written to UpCloud
([design](../design/external-coursework-gpus.md), sections 2, 3.3 and 5).

The probe is `uv run --locked python -m tools.provider_trials probe upcloud`
(`tools/provider_trials/upcloud.py`). It sends only HTTPS `GET` requests to
`https://api.upcloud.com/1.3`, at most ten, each with a 10-second timeout, within one minute, and
it never retries. It creates nothing, so a pass proves **no** allocation: the account may still
fail to get a GPU when a later change asks for one.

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
   profile ([operator host guide](provider-trials.md), Act, step 6).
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
   refuses any plan with another card or more than one.

## Act

### 1. Isolate a workspace

A new account is not needed if the existing one can hold a workspace that is used for trials
only.

| Console | Setting | Success |
| --- | --- | --- |
| The workspace menu, top left of the Control Panel, under the UpCloud logo | Select the workspace for the trials. If you have none, create one. The exact label of the create action is unknown: take it from the menu | The workspace has no servers, storage, networks or members other than the owner and the probe's member (step 2) |
| The workspace's settings, **Members** tab | Only the owner, and later the probe's member | No other member, no pending invitation |

If the existing account cannot hold such a workspace, stop: a new account is an owner decision
outside this guide. Whether a workspace's billing, limits and GPU allowance are separate from the
rest of the organisation's is unknown. Ask support (step 5) before you rely on it.

### 2. Give the probe a Limited access member and a token

The probe authenticates with an API token alone, with no password and no prompt. A token made by
an Owner or Full access member can do everything in the workspace and outlives that person's
access. So the probe's token is made by a dedicated **Limited access** member
([API tokens in Workspaces](https://upcloud.com/docs/getting-started/workspaces/api-tokens/),
[member control](https://upcloud.com/docs/getting-started/workspaces/workspace-member-control/)):

1. In the workspace's settings, **Members** tab, click **Add member**. Enter an address you
   control that no person uses to sign in (a mailbox alias). Set **Workspace access** to
   **Limited access**. Click **Send invitation**.
2. Open the invitation, sign up with that address, and click **Accept**.
3. As the owner, click **Edit access** on the member's row. Under **Custom access**, leave
   **Billing access and billing emails** and **Technical emails** off. Turn on **All servers**
   and the switch for all networks. Its exact label is unknown: it sits beside **All servers**.
   In an empty workspace, these grant reading an empty inventory. The probe needs nothing else:
   plans, prices, templates and availability are not workspace resources.
4. Sign in as the member. In the workspace's settings, **API tokens** tab, click **Add new API
   token**. Name it `rhi-trials-probe`. If the token settings offer an expiry, choose the
   shortest that covers the trial window. If they offer an address allow-list, its use for this
   host is unknown: leave it as the default and say so in the decision.
5. Store the token in the operator's shell, with an editor, never with `echo` or an argument:

   ```sh
   umask 077
   install -m 0600 /dev/null ~/.config/rhi-provider-trials/upcloud.token
   ${EDITOR:-nano} ~/.config/rhi-provider-trials/upcloud.token
   ```

6. Fill in the profile `~/.config/rhi-provider-trials/upcloud.toml` with an editor:
   `credential_file` is the token file's absolute path; `site` and `shape` come from Check,
   steps 3 and 4; `scope` is the account name that `GET /1.3/account` returns for the token
   (below).

**Unknown: whether custom access can be read-only.** UpCloud describes custom access as access
to resources, not as reading them. Until a provider-side test shows otherwise, treat the probe's
token as able to change whatever it is granted. That is why its workspace stays empty and its
member holds no billing access.

To see the account name, and to read any path below by hand, in the operator's shell (the token
stays out of the command line and the history):

```sh
curl -sS --max-time 10 -H @<(printf 'Authorization: Bearer %s\n' "$(< ~/.config/rhi-provider-trials/upcloud.token)") \
  https://api.upcloud.com/1.3/account
```

What it prints is private. Read it in the terminal, and copy only the `username` into the
profile.

### 3. Rotate the token

1. Sign in as the probe's member, create a new token as in step 2.4, and replace the file's
   content with an editor.
2. Run the probe (Verify). It passes its preflight with the new token.
3. On the **API tokens** tab, still as the member, delete the old token. The tab lists a
   Limited member's own tokens only.

Rotate after a token may have been seen, when a person with access to the operator's account
leaves, and before each trial window if the token has no expiry.

### 4. Revoke the token

- **Routine:** as the probe's member, delete the token on the **API tokens** tab.
- **Emergency, from the owner's session:** change the member's access, or remove the member
  (**Remove member from workspace**). A token created with Limited access stops working when its
  creator's access level changes. Whether an owner can delete a Limited member's token directly
  is unknown: the tab shows such tokens to their creator only.
- **Observation:** the probe then prints `error access-denied account`, and the `curl` above
  answers `401`.

### 5. Billing eligibility

From UpCloud's documentation: GPU servers are not part of the free trial, and promotional
credits cannot pay for them. On-demand GPU servers need a payment of at least half the value of
the promotional credits. Each account gets a limited number of GPUs, based on its history
([availability](https://upcloud.com/docs/products/gpu-servers/availability/)).

- In the Control Panel, as the owner, check that the account has a payment method and has paid
  as that rule asks. The billing page's exact labels are unknown. Do not add credit or pay as
  part of this guide. If something is missing, it is a manual prerequisite for the owner's
  decision.
- The API does not say whether the account is eligible. The probe reports what it can read
  (Act, step 6). Eligibility stays unknown until the owner confirms it.

### 6. Quota and inventory: what the probe reads

| Request (`GET`) | Permission it needs | Success | What the probe keeps privately |
| --- | --- | --- | --- |
| `/1.3/account` | The token | `200`, and `username` equals the profile's `scope` | The name, and `resource_limits` |
| `/1.3/account/details/<username>` | Billing access, which the member does not hold | `200` or `403`: a `403` only makes the currency unknown | The `currency` only, nothing personal |
| `/1.3/plan` | The token | The profile's plan is listed: `gpu_model` an RTX PRO 6000, `gpu_amount` 1, no `SPOT` | Cores, memory, card and count |
| `/1.3/storage/template` | The token | The template `01000000-0000-4000-8000-000030700200`, Ubuntu Server 24.04 LTS with NVIDIA drivers and CUDA, is listed | Its title, size and license |
| `/1.3/network/?zone=<site>` | Networks | A utility or private network in the zone, so the VM needs no public interface. Without a private network, the probe prints `notice private-network-missing network` | The count of each kind |
| `/1.3/price` | The token | The zone is listed, with `storage_maxiops`, the boot disk's tier | The plan's rate, the boot disk's rate per GiB, the IPv4 and backup rates |
| `/1.3/server?limit=100&offset=0` | Servers | `200` | The GPUs held by servers of GPU plans, stopped ones included |
| `/1.3/device/availability?zone=<site>&type=gpu` | The token | The plan is listed under `gpu_plans` with an `amount` of 1 or more, observed in the last two minutes | The `amount`, and when and by whose clock it was observed |

The probe keeps four things apart:

- the **allowance**: a GPU limit in `resource_limits`. The API reference documents none. When the
  account reports none, the probe prints `error quota-unreported quota` and the outcome is
  `unknown`, never zero;
- the **usage**: the GPUs the workspace's servers hold;
- the **availability**: what UpCloud reports as deployable now. A fresh list that omits the plan,
  or gives it 0, is `no-stock`. A missing, malformed or stale list is unknown;
- the **allocation**: never attempted, never claimed.

The evidence file under `~/.local/state/rhi-provider-trials/runs/` holds the values. It also
holds what is billed apart from the plan, marked unknown where UpCloud does not say:

- the boot disk, billed apart from the plan and still billed while the server is stopped;
- the image's license;
- a public IPv4 address, not planned;
- backups, not planned;
- traffic;
- the unit of the `price` field;
- whether a started hour is billed in full.

**Asking for more access by hand.** The only way to more GPUs is UpCloud's support (24/7 chat,
or the support page linked from the documentation): "Contact support if you need access to more
GPUs than are currently available to your account." Ask in the owner's session, never from the
probe's member. An increase is an owner decision, outside this guide. The same goes for asking
support whether a workspace's allowance is separate, what it is, and whether a started hour is
billed in full.

### Recover from denied or missing access

The probe prints `error <code> <field>` lines, then the summary. A code never carries a value.

| Line | Meaning | Fix |
| --- | --- | --- |
| `credential-unreadable credential_file` | The token file is empty or holds something other than one token | Store the token again (Act, step 2.5) |
| `access-denied account` | The token is unknown, revoked or expired (`401`) | Rotate (Act, step 3). If the member was removed or changed, recreate it (step 2) |
| `access-denied <plan, image, network, usage, price>` | The member lacks that permission (`403`) | Grant the one switch the table above names (step 2.3), nothing broader. The change applies to the existing token |
| `wrong-scope scope` | The token belongs to another workspace than the profile's `scope` | Use a token made in the trial workspace, or correct `scope`. Never point the probe at another workspace |
| `entitlement-missing plan` | The account does not see the plan | Billing eligibility (step 5), then support. Never pick another plan to get around it |
| `shape-unsupported shape` | The profile's plan is Spot, has another card, or has more than one | Set `shape` to the plan of Check, step 4 |
| `option-unsupported <image, network, storage, site>` | The NVIDIA template, a network the VM could use without a public address, the boot disk's tier, or the zone itself is missing | Choose the other zone. If both lack it, the site is blocked |
| `quota-unreported quota` or `usage` | No GPU limit is reported, or the inventory is incomplete | Ask support for the workspace's GPU allowance in writing, and record it as a manual prerequisite |
| `quota-exhausted quota` | The allowance is used up, or 0 | Blocked. Look for orphans (Act, step 6, servers). Raising the allowance is an owner decision |
| `no-stock availability` | Nothing deployable on the plan in the zone now | Blocked for now. Try again later, or check the other zone |
| `observation-stale availability` | The report is older than two minutes, or its time is unreadable | Run again. If it persists, the host's clock (operator host guide, "Clock") |
| `response-unusable <field>` | The answer is not the documented shape | Inconclusive. Read the path by hand (step 2) and compare it with the API reference |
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
   holds the only token that may create. It is scoped to the trial workspace. Whether custom
   access can allow creating a server while forbidding everything else is **unknown**. Prove it
   with a provider-side test before granting it.
3. **Independent deletion authority.** A third member and token are used only by the cleanup job.
   They can list, stop and delete the trial's servers, storage and backups, and cannot create.
   The cleanup job runs in the trial workspace, independent of AWS and of this host (design,
   section 5, "Loss of AWS or a site"). If custom access cannot express "delete but not create",
   a constrained cleanup service must hold the right and its scope must be proven. Otherwise the
   site is blocked.
4. **Orphan inventory.** Every resource an attempt creates carries its unique creation label.
   Before and after every trial, list by that label, and treat any match without a live attempt
   as an orphan:
   - servers: `GET /1.3/server?label=<key>%3D<attempt>` (the server list filters by label);
   - storage: `GET /1.3/storage/private?label=<key>%3D<attempt>` and `GET /1.3/storage/backup`;
   - networks: `GET /1.3/network/?zone=<site>`.

   Multiple matches freeze the site and raise an incident (design, section 3.3).
5. **Short-window terms.** The owner confirms, from UpCloud's terms or from support:
   - **Billing unit.** Resources are billed by the hour. Whether a started hour is billed in full
     is **unknown**. Budget a full hour for every hour started.
   - **What continues after stopping.** A stopped GPU server is not billed for the server.
     Its storage and any public address are billed until they are deleted or released. The boot
     disk is billed apart from the plan from the moment it exists.
   - **What deletion leaves.** Deleting a server keeps its storage unless the request asks
     otherwise. A trial deletes with `storages=1&backups=delete`, then checks that the labelled
     storage and backups are gone.
   - **The price ceiling.** The plan's hourly rate, plus the boot disk's rate times its size,
     stays under the profile's `max_hourly_usd`. If the account's currency is not USD, the
     conversion is the owner's decision.
   - **The window.** The profile's `deadline_minutes` bounds the trial. Cleanup is armed before the
     create. At the deadline: stop, wait for `stopped`, delete with storage and backups, then
     verify the server answers `404` and no labelled storage or backup remains.

## Verify

1. **Run the probe**, in the operator's shell, after the doctor passes:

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
   - the manual prerequisites still open, named from this list:
     - billing eligibility;
     - GPU allowance confirmed by support;
     - private network;
     - price;
     - started-hour billing;
     - launch authority;
     - deletion authority;
     - private bootstrap.

   Never write the account name, the zone, the plan's rate, the currency, a provider message, the
   evidence file or its path. The evidence file stays in the state folder.
