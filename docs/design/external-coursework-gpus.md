# System design extension — one coursework fleet across clouds

**Design decision** [ADR 0005](../adr/0005-multicloud-coursework.md) · 17 December 2026.
This describes intended behaviour. The [deployed fleet](../architecture/sessions-and-fleet.md)
still uses EC2 Auto Scaling. UpCloud and Nebius are the first two providers we will trial
alongside AWS. Neither has passed qualification or been granted student traffic.

## 1. One booking, at most twelve GPUs

In [the class incident](https://github.com/GuilhemBusset/research-harness-inference/issues/969#issuecomment-7486718146)
one of twelve AWS machines served despite sufficient quota. A second never arrived in over
eleven hours. A useful fallback keeps that one and finds up to eleven elsewhere.

Keep one `coursework` model, release, student endpoint, session, scaler, internal load
balancer and set of dashboards. One machine serves one replica on one full 96 GB RTX PRO
6000 Blackwell Server Edition. Use non-interruptible VMs. The maximum **across all providers**
is `C = min(12, max_instances)`. A smaller configured maximum still wins. The limit covers
starts, uncertain launches and drains, including those from previous bookings.

| Instructor's intention | Booking | Result if AWS supplies one, Nebius seven and UpCloud four |
| --- | --- | --- |
| Fill twelve in order | `rhi_admin session start 12 --for 4h` | Keep one AWS, add seven Nebius, add four UpCloud |
| Require a particular split | `rhi_admin session start 12 --for 4h --mix aws=4,upcloud=4,nebius=4` | One plus four plus four serve. Keep trying the missing three on AWS only |
| Use one dedicated provider | `rhi_admin session start 6 --for 4h --mix nebius=6` | Six Nebius. No call to launch on another provider |

The examples assume approved sites and sufficient configured limits. They specify the
**future** CLI. A dedicated mix controls placement. It buys no reservation.

This extends the [system design](system-design.md) only for coursework enrolled in the
extension. The rules here amend its sections 4.2–4.5 and 5.1–5.6. Other
pools, student agent hosts, the one AWS region for the endpoint and
[ADR 0003](../adr/0003-sessions-only-and-usage-logged.md) remain in force. A regional outage
still takes down the endpoint. There is no second gateway or model API fallback.

## 2. Placement belongs to the session

The private pool configuration lists eligible providers in order, initially **AWS, Nebius,
UpCloud**. AWS preserves the existing first choice. Nebius has the lower published rate
of the two trials. Order is configurable between sessions. Each entry names approved
sites, single-GPU shapes in order, a simultaneous limit, a price and billing unit per shape,
a tested machine image, private connectivity and references to its scoped credentials.
Credentials and deployment identifiers stay outside git. Until a site qualifies it is
excluded from ordinary bookings. Omitting the extension entirely preserves the existing
AWS group. The [UpCloud GPU guide](https://upcloud.com/docs/guides/get-started-gpu-servers/)
and [Nebius VM catalogue](https://docs.nebius.com/compute/virtual-machines/types) identify
candidate shapes. Neither establishes supply for a class.

- **Progressive fallback is the default.** Each new place starts at the head of the order.
  Only the unfilled part advances. If all providers run short, serve what arrived and
  keep trying until the session ends. No migration back when an earlier provider recovers.
- **An explicit mix is strict.** A provider appears once, with a positive integer no
  larger than its limit. Omitted providers get zero. Counts must sum to the requested
  number `N` with `1 ≤ N ≤ C`. Reject unknown, disabled, unapproved or duplicate entries,
  impossible totals and a mix on other pools before writing. A low live quota is a
  shortfall. Never silently substitute for a pinned share.
- **One record.** Extend the existing conditional [session write](../../services/common/rhi_common/sessions.py)
  with a unique booking ID, a revision incremented on every edit and the placement policy.
  Snapshot the effective order or exact counts and the approved configuration and release
  versions. A new booking gets a new ID even within the same second. All readers validate
  the same bounds and policy. Missing or corrupt placement on a converted pool blocks
  admission, alerts and initiates reconciliation. Never reinterpret it as permission to
  spill. Migrate only while there are no bookings.
- **Resize.** A default `session set --instances 8` retains the order. A strict resize
  requires `session set --instances 8 --mix aws=2,nebius=6` in one write. A time-only edit
  retains placement. A replacement mix can change counts at the same total. Keep every
  still eligible assignment up to each new share. Adopt retained attempts under the new
  revision without changing their generations or reissuing creates. Mark surplus retiring
  before filling deficits. Retirement is irreversible.
  Switching between progressive and strict requires a new booking. The existing time limits,
  scheduled start, stop and stop-all apply. A student request never changes placement.

## 3. What changes in the scaler

Keep [one scaler](../../services/scaler/rhi_scaler/decide.py), its minute tick, the extra
run on a command and the pure decision function. It alone chooses the grants, where each
grant is permission for **one** provider to supply **one** GPU. Provider adapters report
inventory and outcomes and execute decisions. They cannot choose another site on their own.

### 3.1 A common limit independent of the planner

For enrolled coursework, replace the group's autonomous retries with explicit one-VM calls
on all three providers, even for an AWS-only mix. Keep the approved EC2 launch template,
private subnets and boot checks. Strip the enrolled instance role of hook, heartbeat,
Prometheus write and pool-secret permissions. Remove reliance on group discovery,
lifecycle hooks and replacement. No coursework group may launch in this mode. Leaving its
desired size at twelve and filling eleven gaps remotely would let late AWS capacity take
the fleet to 23. Even a reduction in desired size cannot prove a pending launch has ended.

Use one small AWS Lambda for execution, behind the scaler. It is the only holder of create
permissions and the only writer of allocation records. It never sets demand. It validates
the plan against the authoritative session and limits independently of the scaler. Provider
adapters are modules of this function. No per-provider scheduler, separate session table,
workflow engine or autoscaling service.

In the existing protected pool-state table, keep one bounded allocation item for coursework
under its own reserved partition key. A different sort key under `coursework` is insufficient.
Restrict all write paths, including transactions, by partition key. Narrow today's
[scaler grants](../../src/rhi/pools/scaler.py). Admin and pipeline booking roles can write
sessions but cannot modify allocations. Keep the deployment fence under another reserved
key writable only by deployment automation. Initialise the ledger explicitly at verified
zero. Missing, unreadable or corrupt state closes new admission and alarms. Reconstruct
from authoritative inventory and operation records under a fence, never assume zero.

The allocation item contains at most twelve numbered slots and a version. Each occupied slot holds the booking
ID, attempt generation, provider, site, shape, frozen request identity, operation and machine
references when known, release, phase, deadlines and target binding. Persist retry position
and next eligible time for unmet demand. Retain the last generation across reuse. Store no
credentials, prompts or raw provider errors. Archive only the accounting facts needed for
section 6. Never expire ownership by DynamoDB TTL.

| Slot phase | Counts against C | What the executor knows |
| --- | --- | --- |
| Free | No | No outstanding create, machine or target for the last use |
| Claimed | Yes | Request identity committed before submission. Includes a lost reply or unconfirmed cancellation |
| Starting | Yes | VM identified, booting, warming or awaiting target health |
| Serving | Yes | Correct release, live heartbeat and healthy admitted target |
| Unavailable | Yes | Previously serving, now suspect. Keep the grant during bounded recovery |
| Retiring | Yes | Admission closed. Waiting for outstanding operations, drain or confirmed removal |

A conditional transaction checks the session ID and revision, the allocation version,
the deployment fence and trusted deployed limits, then records each grant before any create.
Only one caller can conditionally advance a claim from planned to dispatching for that
generation. Only the winner submits. A crash after that write leaves the outcome uncertain
even if no request reached the provider. Serialize concurrent updates against the same
version and replan on conflict. Never trust a limit supplied by the caller.
Recheck active time, cancellation and ownership immediately before each external action.
Reserve capacity for every old or retiring slot. For each provider grant at most the
smallest of remaining demand, free slots, provider headroom and any strict deficit.
Recompute after every grant.

- Occupied across **all** bookings never exceeds C. A provider's occupied count includes
  its retiring and unresolved attempts.
- Retained claims, starts, unavailable and serving replicas together never exceed N after
  reconciliation, and obey each strict share. A reduction can leave more than N machines
  physically present while the excess retires. Spare slots can fill a deficit meanwhile,
  even if an old unresolved launch remains, provided all limits above hold.
- Compare generations on all completions. A stop racing an external call cannot recall
  that call. Its result stays owned until cleaned up and cannot join a later booking.
  A stale plan cannot overwrite a later edit or clear a newer occupant. Cleanup checks
  the retiring slot's own generation and resource identity even after a new booking.

### 3.2 A bounded round of attempts

1. Read the current session, ledger, fresh heartbeats, target health and per-site inventory.
   Reconcile prior attempts first. Close expired, excess or invalid grants and progress
   cleanup before issuing creates. A failed list is unknown inventory. Keep its slots,
   skip new launches there and let other providers fill places known to be free.
2. Keep healthy and legitimately starting machines. For each missing place try the next
   eligible provider with headroom. In a strict mix the list contains only its owner.
   Spread AWS attempts across approved zones and types. Make bounded parallel single-VM
   calls within a provider. Persist progress between ticks. Stop submitting before the
   [50-second scaler timeout](../../src/rhi/pools/scaler.py), reserve time for other pools
   and cleanup, and poll long operations on later runs. No sleeps waiting for a GPU.
3. On a **definitive** supply rejection, advance the refused place to the next provider
   within the run if time permits, otherwise on the next tick. A quota refusal skips
   that quota domain for the rest of the round. Rotate site/type on the next visit.
   A known limit of four leaves the other eight immediately eligible elsewhere. A full
   failed pass retries from the head with delays of 1, 2, 4 then 5 minutes, capped at 5.
   Track delays per deficit so one failing provider cannot monopolise the tick.
4. An accepted launch owns its slot through boot. Start the 15-minute deadline at
   dispatch. If the operation is still pending then, request cancellation and alarm.
   Retire the claim and continue polling until its outcome is conclusive. Require a real
   warm-up, release check and healthy target within that same deadline. On failure or
   expiry retire the attempt. Its slot cannot be reassigned until free.
   Three consecutive abandoned boots suspend that provider until admin clearance. Quota
   and stock misses do not count. A shared release mismatch or revoked approval closes
   affected admission immediately and alarms. Never bypass a trust check by falling back.
5. On shrink, cancel unsubmitted work first, then pending, starting and unavailable machines, then
   idle and least busy serving machines using fresh heartbeats as in system design §5.1.
   In a strict mix apply this within the surplus providers. Use a stable slot order for
   ties. Demand stays independent of queue depth. Do not reshuffle a healthy fleet
   merely to improve price or restore preference.

### 3.3 Ambiguous results and release

A timeout, process crash after claiming, stale inventory or missing heartbeat cannot free
a slot. Query by the original operation or immutable attempt identity. Retry a create
only with proven provider idempotency, identical parameters and within its validity.
Otherwise disable automatic retries, including SDK retries. A matching VM can be adopted
only for the still-wanted attempt. Multiple matches freeze that provider and raise an
incident. A negative list or elapsed time alone never proves that a request cannot finish.

There are only three ways to reuse a slot. The claim was cancelled before dispatch,
the provider conclusively rejected or cancelled it without allocation, or the operation is
final and its VM and target are confirmed gone. An unresolvable claim stays blocked, even
across a new session. The owner reconciles against authoritative provider operation history
and inventory before recording a resolution. Surface the lost capacity immediately.

| Adapter | Create and recover | Release |
| --- | --- | --- |
| AWS | One instance from a pinned template version with a unique client token. [Subnet selection makes idempotency zonal](https://docs.aws.amazon.com/ec2/latest/devguide/ec2-api-idempotency.html). Never retry in another subnet on an uncertain reply. | Terminate only the owned instance and confirm terminal state and disk cleanup. |
| Nebius | [Capacity Advisor](https://docs.nebius.com/compute/virtual-machines/capacity-advisor) is a hint. Bind a regular VM to the approved project and preset. Track the operation and VM through [the lifecycle](https://docs.nebius.com/compute/virtual-machines/lifecycle). | Delete, verify completion and account for disks. A stopped VM can still consume [quota](https://docs.nebius.com/compute/resources/quotas-limits). |
| UpCloud | Use the [server API](https://developers.upcloud.com/1.3/8-servers/) with a unique creation label and approved plan. Resolve the server identity before retrying. [Account limits](https://upcloud.com/docs/products/gpu-servers/availability/) are separate from physical stock. | Stop, wait for stopped, delete and verify removal of attached private storage and backups owned by the attempt. |

## 4. One request path

```mermaid
flowchart LR
  H[Harness] --> E[Public ALB and WAF] --> G[Gateway]
  G --> L[Internal ALB]
  L --> T[One coursework target group]
  T --> R[One private relay per replica in AWS]
  R --> A[AWS engine]
  R --> U[UpCloud engine]
  R --> N[Nebius engine]
  S[Session] --> P[Scaler] --> X[Bounded executor]
  X --> A
  X --> U
  X --> N
  R --> M[Managed Prometheus]
  M --> D[Grafana]
```

The relay box represents up to twelve independent targets. Each speaks to exactly one
engine for its lifetime. There is no second load-balancing decision. Preserve the existing
[request path](../architecture/request-path.md), all four POST routes, profile, concurrency
leases, usage accounting and fixed student errors. The gateway still sees one pool and one
target group. No provider selector or failover in the client.

- Replace the coursework instance target group at an empty deployment with one private
  **IP** target group for all its relay tasks. An [ASG requires instance targets](https://docs.aws.amazon.com/autoscaling/ec2/userguide/getting-started-elastic-load-balancing.html).
  Preserve cross-zone routing, least outstanding requests, health checks, deregistration
  delay and the existing per-student ALB cookie. Update both listener and gateway health
  configuration together. No weighted provider groups. A new target can join as soon as
  it qualifies. Existing students keep their affinity and the §5.5 rebalance rule.
- The executor starts a small private Fargate task per identified VM. Only the internal
  ALB can reach its serving port. On POST the relay authenticates the existing pool
  bearer, removes it, cookies and forwarding headers and rebuilds only the required
  headers. The ALB health probe needs no bearer. The relay forwards over mutually
  authenticated TLS to the bound worker. Keep the pool secret in AWS. A worker-side
  listener validates the relay and forwards to local vLLM with a per-worker credential.
  The relay streams both ways without body logs, buffering responses or replaying a
  failed POST. Propagate disconnects and retain the existing request and idle limits.
- A relay becomes a target only after a real warm-up on the pinned release. Check the
  session, grant, worker identity, heartbeat and expiry on **both health and every new
  request**. Read the session and slot consistently in AWS and deny on uncertainty.
  Set an explicit admission flag after validation and before registration. With that
  flag, health and POST use identical eligibility even before the next scaler tick.
  Count service only once the target is also healthy.
  Reject stale owners and retiring slots even if the [ALB fails open](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/target-group-health-checks.html).
  [ALB target TLS does not authenticate a peer](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-target-groups.html).
  Pin each relay to a unique worker certificate and attempt. Never retarget it on an
  address change. Discard delayed heartbeats and responses from old attempts.
- On loss of the private path, reject new traffic there and keep accounting for its VMs.
  Health checks and the gateway take time to converge. Some new requests can fail during
  that interval. Do not replay them. A heartbeat older than 20 seconds, failed probe
  or disconnected worker removes the replica from the serving count. Mark an affected
  serving slot temporarily unavailable, still occupied and counted under waiting.
  Revalidate the generation and release before recovery. After two minutes unavailable,
  retire and replace it. A relay failure follows the same rule. Staff see the shortfall
  even if one healthy target keeps `GET /status` at `ready`.

## 5. Release, isolation and shutdown

**Release once.** CodePipeline publishes the same engine image by digest, weights at the
pinned revision and file hashes, release archive, profile and engine settings. Use the
existing download loader for *every* participating VM. The
[launch fingerprint](../../services/common/rhi_common/launch_settings.py) includes the
loader. Have the publication job verify the allow-listed model files against the same
manifest for each approved site and stage them locally. Retain the
[S3 endpoint-only policy](../../src/rhi/pools/model_store.py). A VM reads only its
site's immutable artifacts. AWS can keep its [S3 fetch](../../services/engine/vllm/fetch_model.py).
Elsewhere bootstrap fetches and verifies the files outside the container, mounts them
read-only at [`MODEL_FOLDER`](../../src/rhi/pools/vllm_command.py) and omits the AWS-only
`--rhi-fetch-model` option, which is outside the fingerprint. No model repository code or
runtime download from the public hub. Validate the actual running image, model hashes
and launch fingerprint before and after warm-up and on every restart.
Missing evidence fails admission. Qualify driver images and every release per site.

**Private path.** Put each site in an isolated project with an encrypted, routed private
link to dedicated AWS relay subnets. No public engine, metrics or control listener. Check
non-overlapping routes, both directions, MTU, stream limits and site isolation before
approval. Restrict routes and firewalls to the relay and worker ports. Exclude student
seats, gateway, other pools and administrative networks. An approved provider-side
bootstrap channel binds the worker's ephemeral public key to the particular created VM
and generation. Issue short-lived credentials for that pair after verifying ownership
against inventory. Fail qualification if the binding or private route cannot be proved.
No AWS identity, cloud management credential or shared pool bearer on an external VM.

**Trust and privacy.** The extra processors see code, prompts, tool results, images,
responses and a cache salt. Keep login, keys, usage records and student labels in AWS.
Before enabling student access obtain owner approval of each processor, location, support
access, subprocessors, retention and deletion. Update the [notice](../privacy-notice.md).
Require no content storage or training, including logs, crash dumps, backups and swap.
Keep secrets in managed stores, with separate bounded identities for publication,
execution, cleanup and monitoring. Validate actual permissions with provider-side tests.
Keep the fixed public vocabularies of §§5.3 and 8.4 for every provider.

**Stop and drain.** The end of a booking or a stop closes new admission independently of
the scaler. On retirement withdraw the target and stop renewing its permission to serve.
Let existing requests finish for at most `drain_seconds` (300 by default), then close
outstanding streams as today, terminate the VM, remove the relay and verify cleanup.
The gateway and relay never retry a partial stream. Poll until the provider confirms
terminal state and the target has left. Track residual disks, snapshots and relay tasks
until removed. A failed cleanup raises an alarm and remains visible after session end.

**Loss of AWS or a site.** Before creating anything, arm independent cleanup in that
provider's project. A small scheduled job operates even when the AWS link is down.
Use a timer on an isolated CPU management VM if necessary. In AWS it runs separately
from the scaler. Give it only the ability to enumerate and retire owned resources.
Where native permissions fall short, require a constrained cleanup service in the
isolated project and prove its scope. Otherwise the site stays disabled.
It cannot grant, extend, start or clear a slot. The executor renews a
signed, generation-bound expiry each minute, initially five minutes ahead, capped by
the session end. Store it where cleanup runs. Accept only increasing sequence numbers
bound to the same attempt, with a checked issue time and bounded clock skew.
An extension of the booking must reach the site before local expiry. An expired
attempt cannot be revived.

At expiry, close admission locally, allow at most the drain interval and delete. The job
continues to check for late creates with expired or missing grants. Test independent
shutdown and an unreachable provider API. No timer proves deletion when the API fails.
Retain ownership, alert on missing cleanup runs or overdue resources, and give the owner
a provider-local inventory and emergency stop procedure. Disable launches before manual
cleanup. An owner resolution must account for delayed operations as well as running VMs.

## 6. Status, Grafana and cost

Keep [the same Grafana installation](../architecture/observability-and-guardrails.md),
Managed Prometheus workspace, dashboard identities, queries by pool, instructor login
and projected Class live view. Adapt their inputs at the fleet boundary.

- **One status.** Extend the scaler note and `session status` with the policy, aggregate
  counts, shortfall, oldest wait, last fixed cause and per-provider assignments. Show
  exact desired shares only for a mix. In progressive mode show what was actually
  allocated. Never report twelve requested on each cloud. Keep a single set of existing
  pool gauges, with `capacity_asked` the total sought across providers. Change the
  “asked of AWS” caption. Use separate metric names for provider breakdowns so old sums
  cannot double count. No provider names or new states in student responses.
- **Counting.** At a reconciled snapshot, `requested = starting + in_service + waiting`.
  Only retained current-booking VMs count in the first two terms. Claims without a
  confirmed VM, including uncertain creates, and unavailable retained replicas are part
  of waiting. Shortfall equals requested minus in service. Show unresolved claims,
  retiring slots and total occupied separately.
  Never zero the wait clock on a provider change. Keep the 30-minute shortfall alarm
  and the five-minute missed scaler alarm. Emit per-site failures even when fallback
  succeeds. A stale snapshot is unknown to the operator.
- **One source per series.** The relay collects the authenticated worker's five-second
  heartbeat and fifteen-second engine, lifecycle, host and DCGM samples. It writes the
  existing heartbeat schema and signed Prometheus remote writes from AWS. Limit metric
  names, labels and cardinality. Assign the pool, provider, shape, zone alias, opaque
  instance identity unique per attempt and its 64-hex machine digest from trusted
  inventory. No remote label can select another machine or name a student. Keep counter
  rates per instance before aggregation. Alarm separately for a missing series on a
  serving VM even when the rest of the pool reports. Missing samples never imply zero load.
- **Guard spending independently.** Use independent inventory counts for CloudWatch
  alarms replacing the coursework group's running count, including running for 20
  minutes with nothing serving and resources past expiry. Alarm on lost inventory,
  orphan VMs, tunnel loss and stalled cleanup even if the scaler or Grafana fails.
  AWS Budgets covers AWS. Configure alerts at each provider too. No token budget or
  price-based interruption.
- **Replace the group cost input.** For coursework only, use recorded billable intervals
  by attempt and actual shape in the Cost, Cost per session and Inference panels.
  Count startup, idle and drain, apply the provider's rounding once per billable interval,
  allocate charges to time windows without duplication, and mark unresolved ends as
  estimated. Compare with each invoice separately. Keep the AWS account bill labelled
  AWS. Include disks, links, relay tasks, cleanup hosts, egress and commitments when comparing
  total cost. The denominator remains the gateway's settled output tokens.

**Illustrative costs.** At the 16 December [AWS reference](system-design.md#111-gpu-time),
[Nebius rate](https://docs.nebius.com/compute/resources/pricing) and
[UpCloud USD rate](https://upcloud.com/global/products/gpu-servers/), 251 paid minutes
per replica (including drain) for the first example cost
`(1 × $3.36 + 7 × $1.80) × 251/60 + 4 × $2.49 × 5 = $116.57`.
UpCloud bills started hours. Twelve AWS machines would cost $168.67. About $52 remains
for all extras to stay at parity. Availability, quota approval and prices are independent.
Measure bytes in full replays, since cached transcripts still cross the link.

## 7. Deployment and acceptance

**Deployment fence.** Implement through reviewed CDK and CodePipeline changes only.
Before changing ownership, release, network, placement configuration or parking, first wait
for bookings to end. Acquire the fence conditional on no pending or active booking. Every
booking transaction checks the fence. Let only cleanup proceed until there are no tasks or targets,
no unresolved claims and confirmed empty inventories of owned ephemeral fleet resources.
Remove any cleanup hosts and links last when parking. Keep cleanup, routes, state and
credentials until then. Serialize the transition with all writers, including
[automation](../../scripts/pipeline/booking.py). A stuck cleanup must still be repairable
with launches fenced. Switch an empty pool as a unit. Remove group launch authority before
granting the executor permission. Roll back in reverse order through the pipeline at zero.
Release the fence only after the new configuration and inventory readers agree. Keep the
existing AWS-only configuration available for rollback.

**Trial authority.** Use an exclusive, bounded test booking with a distinct purpose and
an owner-approved list of candidate sites and release fingerprints. Use the same
transaction, executor, placement policies, cap, expiry and cleanup. Require a matching
authorization under a separate partition key writable only by the test role, so a
session edit alone cannot enable a candidate. A synthetic trial is routable only in the isolated
window below. Image promotion never registers a target. Keep unqualified site and
release pairs out of ordinary placement. Requalify on a change to the release, image,
shape, site, private path or processing approval.

**Automated work.** Adapt group discovery, deployment hold, verification, image promotion,
weekly canary, SSM-based contract checks, evaluation and spike readers to the new inventory.
Ordinary automated GPU bookings pin one AWS machine. Use one explicit provider for paired
comparisons. The promotion job's exceptional test launch must be exclusive, time-bounded,
unrouted and charged against the same slots through the executor. Remove its direct launch
permission for enrolled coursework. Never borrow or end somebody else's booking. A
launched machine that fails before its first heartbeat is a verification failure. Only
confirmed lack of supply can qualify for the existing capacity outcome.

**Proof before enabling.** The following checks are implementation obligations. No trial
in this document has run.

| Stage | Pass condition |
| --- | --- |
| Offline, no accounts | Pure decision tests with a simulated clock and three fake providers reproduce the table below. Replay every tick twice, with a crash before and after each effect. Check the cap and ownership after every step. Test malformed records, simultaneous CLI edits and fail-closed reads. |
| Policy and integration | Extend protected policy tests for one grant writer, independently bounded executor and provider quotas, no second coursework launch path, private ingress and IAM scope. Test stale generation, lost creates, delayed inventory, no management credentials on workers, a lost link, forced cleanup, rollback and park. Keep the mock group tests. |
| AWS control | Qualify the explicit EC2 path alone on the same release. Compare with the existing group. Check end-to-end startup, target replacement, affinity, streaming cancellation, alarms, invoice reconciliation and zero inventory. |
| Each external trial | Trial **UpCloud** and **Nebius** separately with synthetic requests. Verify actual site quota, one VM then two, private routing, image and model checks, all four engine routes, contract, replay and teardown. Prove expiry without AWS. Record any unmet capability. |
| Combined rehearsal | Run twelve synthetic replicas twice with staggered starts. Exercise progressive fallback, a strict split and a short pool. Check status, aggregate and per-instance panels, cache reuse, alarms and actual spend. Cut one link, measure detection time, verify surviving streams continue and new turns reach healthy replicas after convergence. |

| Simulated sequence | Required observation |
| --- | --- |
| Request 12, grants of 1, 7 and 4 | Twelve occupied. A late AWS offer moves nobody. A thirteenth grant is refused. |
| Strict 4/4/4, one provider has two | Ten serving, two waiting on that provider, zero substitution. |
| One AWS create loses its reply, eleven elsewhere succeed | Eleven serve, one unresolved, twelve occupied. Its late VM fills the twelfth place only if still wanted. |
| Twelve fall to eight then rise to twelve before four drains finish | Eight retained, four retiring. Replace only as confirmed frees arrive. |
| Change a full 6/6 split to 4/8 | Retain ten. Retire two on the first provider. Fill two on the second only as slots free. |
| Two deliveries for one create, then an unreadable ledger | One dispatch wins. No new create or admission while state is unreadable. |
| Stop, immediately rebook and receive old completions | Old attempts never join. Old cleanup counts against capacity, never against new service. |
| All sites empty, then one recovers | Bounded retries continue. The first healthy target makes the pool ready, with eleven still missing. |

Before privacy approval, isolate the synthetic window by excluding every real student and
host key, draining caches and preventing new enrolment, including on automatic verification.
Never rely on students staying away. For a full rehearsal require all twelve through the
student path by a cutoff agreed before the run. Apply [S5](../measurements/s5.md) and
[§7.3](system-design.md#73-dashboards-alerts-and-objectives) at the intended density.
Check later-turn p95 under five seconds for one agent and ten for several, median output
at least 15 tokens/s, p10 at least 10, cached share above 85%, no preemptions and at
most 0.5% failures. A shortfall is a supply result, never a successful full-fleet test.

Enable only sites that pass and have owner approval. If no eligible GPU serves, use
the existing [personal-subscription fallback](../runbooks/capacity-failure.md). A partial
class can work immediately and additional healthy targets join as they arrive.
