# Proposal: a second region for a coursework GPU shortfall

- **Status:** Proposal, **not accepted**. This paper changes nothing in the accepted design. Assumption A4 of the [system design](system-design.md) ("One AWS account, one region") and its non-goal "A second region" stand. Nothing here is deployed, no student data moves, and no failover is built. Section 10 lists what the owner would have to decide before any of it became work.
- **Date:** 2026-12-13
- **Question:** in #969 one of twelve requested GPU hosts served the class, and `GET /status` reads `ready` with one healthy host. How much more capacity could a second region make usable by class time, at what cost, and with which new failure modes?
- **Rehearsal:** [`regional-coursework-scenarios.toml`](regional-coursework-scenarios.toml) holds the synthetic timelines of section 8 and their expected outcomes. `tests/unit/test_regional_coursework_scenarios.py` recomputes the capacity at the deadline, the shortfall and the cost of each scenario from the raw inputs, offline.
- **Regions** are anonymous throughout: **A** is the primary, where the endpoint runs; **B** and **C** are candidates. No account, region name, host or resource of the deployment appears here.
- **How claims are marked.** **[Obs]** is an observation: a measurement taken in the owner's account and reported in scrubbed form, a statement of a repository document, or an AWS page as read. **[Est]** is an estimate made for this paper. The estimates are what the validation plan (section 11) would measure. `[R n]` is a source listed in section 13. `[E n]` is an entry of [`evidence.md`](evidence.md).

## 0. Summary

A second region helps with one problem, and the paper keeps it apart from the other one:

- **A capacity shortfall.** A's gateway, its tables and its scaler work, and A has too few GPUs. A second region helps only if its hosts are **launched, in service on the intended release, allowed by the residency policy and reachable from the students' request path by the deadline**. Offered capacity, a placement score or a reservation does not count. One healthy host in A and eleven eligible in B make the twelve of #969 only when **both fleets serve one class concurrently** (alternative 4). A whole-session switch to B gives eleven (section 8, S1).
- **A region outage.** A's gateway or its control plane is lost. Overflow behind A's gateway then serves **nothing**, because the remote fleet is reached through the gateway that failed (S5a). Only a second deployment, prepared in advance and selected before the session, keeps a class on the endpoint, and only for an outage known before the class is booked in A (alternative 3, S5b). It needs its own gateway, a copy of the keys, its own session record and its own scaler. It is safe only when A's record is known to hold no session for the class. If A is lost with the class booked there, nothing can stop A's scaler from acting on that record when A returns, so B is not booked and the class uses personal subscriptions (S5c).

In both cases the baseline stays the one of [ADR 0003](../adr/0003-sessions-only-and-usage-logged.md): when the endpoint cannot serve, students use their own subscriptions to hosted models.

**Recommendation (section 9):** do not build a second region for this course. Keep alternative 1, a diversified single region, with the personal-subscription fallback. Measure the candidates' multi-host signal at class times. If A keeps falling short while a candidate's signal stays high, relocate the whole deployment between courses (alternative 2), which keeps assumption A4's one region. Alternatives 3 and 4 are worth building only under the conditions of section 9.

## 1. Scope and what stays fixed

- **In scope:** the coursework pool's GPU hosts during a class session, and the four alternatives that the issue names.
- **Fixed:** sessions only, with usage logged and not enforced (ADR 0003). One writer per act (system design, section 5.1). The fleet-size cap of `tests/policy/`. Fixed vocabularies for anything students see (sections 5.3 and 6.2). The trust boundary (section 8.4). The personal-subscription fallback (sections 5.4 and 5.6; [`../runbooks/capacity-failure.md`](../runbooks/capacity-failure.md)).
- **Out of scope:** the agent hosts, which have no GPU, the upgrade and xl pools, a regional outage of AWS's global services, and any implementation.

## 2. Shortfall versus outage: what must work locally

"Locally" means in the region whose resources the class depends on at that moment.

| Function | Capacity shortfall: A healthy, GPUs short | Region outage: A's gateway or control plane lost |
| --- | --- | --- |
| Endpoint name and edge (DNS, public ALB, WAF) | A's, as today | Must be served from outside A. The DNS record is global and can be repointed without A `[R18]`. The edge (load balancer, certificate, WAF) must already exist in the serving region |
| Authentication: keys table, 60-second cache | A's | A copy of the keys in the serving region, readable without A |
| Session record and its single writer | A's pool-state table | The serving region's own record. B is booked only when A's record is known to hold no session for the class (the switch precondition, section 6) |
| Scaler: desired capacity, cap, drain | A's scaler, which also allocates the remote share of the session | The serving region's own scaler. A remote fleet that depended on A must stop by itself (fail closed) |
| Fleet: GPUs behind an internal ALB | A's hosts, plus B's behind B's internal ALB over private routing | The serving region's hosts behind its own internal ALB |
| Per-student concurrency lease, affinity cookie | A's usage table, written by A's gateway | The serving region's usage table |
| Usage log, metrics, alarms | A's, with B's host and engine metrics forwarded | The serving region's own alarms on its spend: instances running with nothing in service, a scaler that does not run |
| Stopping what runs | A's scaler for A, and B's local lease for B | B, locally. A's leftover instances are the owner's to empty by hand once A returns (system design, section 5.1) |

| Alternative | Helps a shortfall | Helps an outage |
| --- | --- | --- |
| 1. Diversified single region | Partly: more sizes, zones and reservations in A | No |
| 2. Relocate the whole deployment between courses | For the next course, if the new region has the capacity | No, within a course |
| 3. Select one of two prepared regional deployments before a session | Yes, as a whole-session switch | Only an outage known before the class is booked in A, with B ready. Not one that begins during a class booked there (S5c) |
| 4. One gateway, overflow to a second region's private GPU fleet | Yes, concurrently | No: the remote fleet needs A's gateway |

## 3. Four capacity words

The design's five-word status (section 5.4: requested, asked of AWS, waiting, starting, in service) says what A asked for and what is in service. With two regions, four more distinctions matter. The rehearsal counts each one separately.

| Word | Meaning here | Counts toward the class? |
| --- | --- | --- |
| **Offered** | Capacity AWS appears to have: an offering in a zone, a placement score, a recovered zone nobody asked. Includes what was launched | No |
| **Reserved** | Slots of an On-Demand Capacity Reservation, charged from creation to cancellation whether or not a host runs in them `[E32]` | No. A slot is hardware held, not a host serving |
| **Launched** | A running instance, billed, in any state | No |
| **Serving** | Launched, in service by the deadline, on the intended release (image digest, model revision and engine flags), in a region the residency policy allows, and reachable through the request path the students use | Yes |

`GET /status` reads `ready` when one host serves (section 5.3), so a class can see `ready` while it is eleven short. The rehearsal's shortfall is the demand less the serving hosts.

## 4. The observations of 2026-12-13

Scrubbed, anonymous regions. A Spot placement score runs from 1 to 10 and is a recommendation for Spot requests that "does not provide any guarantees in terms of available capacity" `[R8]`. AWS documents no such signal for On-Demand `[E32]`. The scores are a **proxy** for spare capacity, never a promise of On-Demand capacity. **[Obs]**

| Request | A | B | C |
| --- | --- | --- | --- |
| `g7e.2xlarge` alone, 1 host | 2 | 3 | 8 |
| `g7e.2xlarge` alone, 3 hosts | 1 | 1 | 2 |
| `g7e.2xlarge` alone, 12 hosts | 1 | 1 | 1 |
| The three single-GPU sizes together, 1 host | 8 | 9 | 8 |
| The three single-GPU sizes together, 3 hosts | 2 | 9 | 2 |
| The three single-GPU sizes together, 12 hosts | 1 | 9 | 1 |
| Zones offering each size | 3 | 3 | 4 |
| On-Demand rate, ratio to A | 1.0 | 1.0 | 1.0 |

What they say, and what they do not:

- **[Obs]** For the pool's one type, no region signals room for twelve hosts. For one host, C signals most room.
- **[Obs]** Only B signals room for twelve, and only when the request accepts all three single-GPU sizes. A's signal for the same request falls from 8 for one host to 1 for twelve.
- **[Est]** A pool in B would need all three sizes listed as fallback types to benefit (system design, section 5.4). The two other sizes' speed is not estimated in section 4.7, and they cost more than `g7e.2xlarge` (section 5.4).
- **[Obs]** One reading, on one day. The earlier record in A (`[E32]`, 2026-11-24) gave 4 for one host and 1 for three, and three other regions gave 2, 6 and 8 for one. The score moves, and so does what it stands for.
- **[Obs]** The rate ratio of 1.0 means a host-hour costs the same in B or C. A second region adds cost through what it keeps idle, what it reserves and what crosses between regions (section 7), not through its GPU rate.
- **[Obs]** #969's one of twelve is taken as the issue states it. It was not re-read for this paper. #960's load test (`[E33]`) is where sessions of 8 to 11 instances were measured.

## 5. The four alternatives

The request path of the accepted design is harness → public ALB → gateway (Fargate) → internal ALB → engine on port 8000 (system design, sections 3 and 6.5; [`../architecture/request-path.md`](../architecture/request-path.md)). Its control path is admin CLI → session record (pool-state table) → scaler → Auto Scaling group, with the gateway reading the record, the scaler's note and target health every 5 seconds (sections 5.1 and 5.6; [`../architecture/sessions-and-fleet.md`](../architecture/sessions-and-fleet.md)).

### 5.1 Alternative 1: a diversified single region

- **What it is:** everything stays in A. The pool lists every zone of A that offers its types and the fallback sizes of the same GPU. Sessions are booked earlier. A capacity reservation is optional, for the minimum a class must not start without.
- **Request path:** unchanged.
- **Control path:** unchanged. The scaler sets one group, and Auto Scaling tries the types in order and keeps asking `[E32]`.
- **What it buys:** **[Obs]** A's score for one host rises from 2 to 8 when the request accepts the three sizes. For three hosts it reaches 2, and for twelve 1. Diversification makes the first hosts likelier. On this signal it does not fill a class of twelve.
- **New failure modes:** none across regions. Mixed sizes in one pool change speed per instance, and the dashboards show it once they serve.
- **Shortfall or outage:** partly helps a shortfall, not an outage.

### 5.2 Alternative 2: relocate the whole deployment between courses

- **What it is:** between two courses, deploy the whole system in the region with the better record, and retire it from the old one. One region at a time, which is assumption A4 as written: the region comes from the deploying credentials, never from the repository.
- **Request path:** unchanged, in the new region. Students log in again, since keys expire at course end (section 6.4).
- **Control path:** unchanged, in the new region.
- **What moves:** nothing of students. The old region's records expire at course end plus 90 days (section 6.6). The new region starts empty. The release is published again in the new region by the pipeline: weights, images and the machine image, if one is baked.
- **What it costs:** **[Est]** a pipeline bootstrap and a GPU quota request in the new region `[E6]`, the owner's setup of section 8.6 again, and the old platform parked until its records expire (section 11.2).
- **New failure modes:** a region chosen on one reading of a proxy may do no better. The privacy notice names one region (`[[AWS region ...]]` in [`../privacy-notice.md`](../privacy-notice.md)), and the move changes it before the first login.
- **Shortfall or outage:** helps a shortfall, but only for the next course. Not an outage within a course.

### 5.3 Alternative 3: select one of two prepared regional deployments before a session

- **What it is:** two full deployments, A and B, each with its own edge, gateway, tables, scaler and pool. One of them serves each session. The operator chooses before the session (or before the deadline, as in S1b) and points the endpoint's name at it. This is a **whole-session switch**: at any moment, one region serves the class.
- **Request path:** harness → endpoint name (repointed) → B's public ALB → B's gateway → B's internal ALB → B's engines. Nothing crosses regions on the request path.
- **Control path:** admin CLI → B's session record → B's scaler → B's group. B is booked only after the switch precondition of section 6 holds: A's record holds no session for the class, and A's group is reconciled. Keys are issued in A and copied to B (section 6).
- **What it buys:** **[Obs]** in the rehearsal, eleven hosts at the deadline against one (S1b), and eleven when A is lost before the class was booked there (S5b). Nothing when A is lost with the class booked (S5c). It does not reach twelve: a switch uses one region's hosts.
- **What it costs:** **[Est]** a second idle platform, about $150 a month at the design's estimate (section 11.2), or parked between sessions. It also needs its own quota, its own certificate and a release published to B on every deployment.
- **New failure modes:** two session records that may both be active (conflicting writers), which the switch precondition rules out at the price of S5c: an outage of A during a booked class is not covered. Keys that cannot be revoked while A is lost. A release in B that lags A's. A DNS change that caches clients on the old address for the record's lifetime **[Est]**.
- **Shortfall or outage:** a shortfall seen while A can still end its session, and an outage known before the class is booked in A, both as a whole-session switch. Not an outage that begins during a class booked in A.

### 5.4 Alternative 4: one gateway, overflow to a second region's private GPU fleet

- **What it is:** A keeps the only edge, gateway, tables and session. B holds a private GPU group behind its own internal ALB, reached from A's gateway over private routing. A's scaler allocates the session's instances between A and B. This is **concurrent use of both fleets**: during one class, students are served in both regions.
- **Request path:** harness → A's public ALB → A's gateway → private routing (peering) → B's internal ALB → B's engines → back the same way. A student is placed in one region at their first request of the session and kept there, like the cookie of section 5.5 (section 6).
- **Control path:** admin CLI → A's session record → A's scaler, which writes A's desired capacity and, through a session lease, B's. B's local scaler applies the lease to B's group and fails closed when the lease is not renewed.
- **What it buys:** **[Obs]** in the rehearsal, twelve at the deadline: the one in A and eleven in B (S1c). It is the only alternative that adds hosts to a class that already runs in A.
- **What it costs:** **[Est]** a small idle footprint in B (section 7.8) and transfer between regions, about $0.90 per session in the rehearsal (section 7.9). It needs a quota in B.
- **New failure modes:** a remote fleet that serves nothing when A's gateway or peering fails, and that keeps running and billing until its lease expires (S5a). Late launches in A above the combined cap when A's outstanding demand is not cancelled, or when B is allotted slots before A's group is reconciled (S4b, section 6). A release in B that differs from A's (S3). The one hop that crosses regions is A's gateway to B's internal ALB. Peering cannot carry security-group references across regions `[R11]`, so B's internal ALB must admit A's gateway by address range rather than by its security group, a change to the invariant "only the gateway reaches the internal ALB" (section 6.5, section 7.1). B's engines keep admitting B's internal ALB's security group alone.
- **Shortfall or outage:** shortfall only.

**Whole-session switch versus concurrent use.** Alternatives 2 and 3 switch: a course or a session runs in one region. They keep every authority in one region at a time, and cannot add one region's hosts to another's. Alternative 4 is concurrent: it can add them, at the price of a cross-region authority for the cap, the session and placement (section 6). The rehearsal's S1 shows the difference on the same hosts: 11 under a switch, 12 concurrent.

## 6. Authority across regions

One writer per act is the design's rule (section 5.1). For each concern, the tables below name the writer in each phase.

- **Overflow:** B serves part of a session.
- **Partition:** A and B cannot reach each other, and both are up.
- **Failback:** A takes back what B served.
- **Drain:** a fleet leaves at the session's end or on a stop.

**Alternative 4, overflow behind A's gateway.**

| Concern | Overflow | Partition | Failback | Drain |
| --- | --- | --- | --- | --- |
| Session (start, end, number) | A's pool-state record, written by the admin CLI. B holds only a lease: the end time and B's allotment, renewed by A's scaler every run | A's record. B keeps its last lease until it expires (15 minutes in the rehearsal), then sets B to zero | A's record | A's record. B's lease carries the end, so B drains at the end even if A cannot be reached |
| Fleet limits and the combined cap | A's scaler alone, in two steps on separate runs. First it **lowers A's desired capacity** to what A has in service or starting, which **cancels A's outstanding requests**. The cancelled slots are then **uncertain**: a launch already under way may still arrive, and what the group does with an instance still starting when desired capacity falls is unsettled (system design, section 5.1, spike S7). Second, it releases slots to B only once A's group is **reconciled**: no launch activity in progress at two consecutive runs, and every A instance counted whatever its state (pending, starting, in service, draining). Each remote region's lease is then at most the session's number less A's counted instances and every other remote region's lease; a lease is raised only once the slots it takes are reconciled where they were (S3: B gets nine while C holds two, and eleven only after C is at zero). An A instance that arrived after the lowering keeps its slot until it is gone. B's group maximum and B's quota are backstops | A's scaler counts B's last allotment as running until B's lease and its drain have passed, so it never re-allots it. B launches nothing new without a fresh lease | A's scaler raises A by n only after B's allotment is lowered by n and B reports those hosts gone. **Drain first, then raise**, so the overlap stays within the one instance of slack the cap allows. The rehearsal recommends no failback during a class (S4a) | A's scaler lowers both. B's scaler terminates B's hosts by the lease's end plus `drain_seconds` and its margin |
| Student keys and revocation | A's issuer writes and A's gateway reads. B sees no key: its engines are reached only from A's gateway | Unchanged. Revocation acts within 60 seconds | Unchanged | Unchanged |
| Per-student concurrency | A's usage table, written by A's gateway, for requests to both regions | Unchanged: requests to B fail, and their leases expire | Unchanged | Unchanged |
| Affinity | A's gateway places a student in a region at their first request and keeps the region on the usage record, beside the per-pool cookie of section 5.5. Within B, B's internal ALB's cookie keeps the instance | A's gateway marks B's pool not ready when B's target health cannot be read (section 5.3), and places students anew in A, or answers `capacity_unavailable`. A stream cut on B ends with `engine_error` | A student moves at most once, at their next request after B's allotment drops. Their transcript is computed once on the new instance | Section 5.1, unchanged |
| Usage | A's gateway logs every request, wherever it was served. B keeps engine and host metrics only | Unchanged | Unchanged | Unchanged |

**Alternative 3, a whole-session switch.**

| Concern | Switch | Partition, or A lost | Failback | Drain |
| --- | --- | --- | --- | --- |
| Session | The serving region's record only, behind the **switch precondition**: B is booked only when A's record is known to hold no session booked or active for the class, either because the operator ended it with a write to A's table that succeeded, or because A's record was read to hold none before A was lost. The selection is one fact, which region the endpoint's name points at, written by the operator alone | B's record, only if the precondition held. If A is lost while its record holds the class's session, **B is not booked**: A's scaler runs every minute on its own and would ask for the session's number as soon as A returns, whatever the endpoint points at, and nothing outside A can end that record. The class uses personal subscriptions (S5c) | Only between sessions, in this order: B's session ends and B's fleet drains; A's record is confirmed empty and A's group at zero; the endpoint is repointed to A; the next session is booked in A | Each region drains its own fleet (section 5.1) |
| Fleet limits | Each region's scaler for its own group. The combined cap holds because B is booked only after A's group is reconciled (no launch in progress, its remaining instances counted), and for at most the session's number less those instances | Each region's own cap. A's lost scaler leaves A's group as it was, so the owner empties it by hand (section 5.1) | As the switch, from B back to A | As the switch |
| Student keys and revocation | Issued in A only. B's gateway reads a replica `[R16]`. One writer by rule: the issuer and the admin CLI of A | B reads its replica. **No key can be issued or revoked until A returns**, unless the owner promotes B's issuer (decision 5) | A again | — |
| Per-student concurrency, affinity | The serving region's usage table. The other region's table is not read | B's | A's | — |
| Usage | Each region logs what it served. Export and erasure (section 6.6) must cover both | B's | Both regions' records until they expire | — |

**Who cancels outstanding primary demand.** In alternative 4, A's scaler cancels it, by lowering A's desired capacity to A's in-service and starting hosts. It writes B's lease on a later run, once A's group is reconciled, for at most the session's number less A's counted instances and any other region's lease: lowering desired capacity does not by itself prove that the launches already under way have stopped. If it never cancels, the requests AWS fills later arrive above the cap (S4b: 23 hosts against a cap of 13, $6.78 more even when the over-cap alarm brings them down at once). If it allots B in the same run as the lowering, a launch already under way in A can arrive beside B's eleven and exceed the cap. In alternative 3 the operator cancels it, by ending A's session, and books B only once the switch precondition holds (S1b). The pool-state record's conditional write (section 5.6) refuses a second active session on the same table, but not across two regions' tables. So the order of the acts and the reconciliation between them are the safeguard, and the tabletop checks them (section 12).

## 7. What a second region would need

### 7.1 Private routing

- **[Obs]** Inter-region VPC peering needs non-overlapping CIDR blocks, is not transitive, and cannot reference a peer's security group across regions: rules name the peer's CIDR `[R11]`.
- **Which hop crosses.** Under alternative 4 the request goes from A's gateway tasks, over the peering, to B's internal ALB. The hop from B's internal ALB to B's engines stays inside B. So the rule that changes is the one on **B's internal ALB**: it must admit A's gateway by address range. B's engines keep the rule of section 6.5 unchanged, port 8000 admitted from B's internal ALB's security group only, a reference within one VPC as an ALB's security groups are meant to be used `[R20]`.
- **[Obs]** In A, the gateway's tasks share the private subnets with the GPU instances, Grafana and the agent hosts' seats (system design, section 6.5; [agent hosts](agent-hosts.md), section 6.5). A rule on B's internal ALB that admitted A's private subnets' range would let a student's seat reach B's internal ALB, which the seat invariant forbids ("no group admits a range that covers the private subnets").
- **[Est]** So alternative 4 would give A's gateway tasks subnets of their own, whose range covers no seat and no instance, and B's internal ALB would admit that range alone. The invariant "only the gateway reaches the internal ALB" becomes, for B, "only addresses of A's gateway subnets reach B's internal ALB", and its test under `tests/policy/` would be restated (a protected path). The four-route allow-list and the pool's bearer secret stay the controls behind it (section 4.1).
- **[Est]** Transit Gateway inter-region peering would allow the same with an attachment charge per hour and per GB processed `[R12]`, without changing the security-group limit. For one pair of VPCs, peering is the simpler.
- Alternative 3 needs no private routing between regions. Alternatives 1 and 2 need none.

### 7.2 Traffic and data residency

- **[Obs]** Prompts and responses are not stored. Usage metadata, source addresses and host records are personal data, retained to course end plus 90 days (section 6.6). The privacy notice names one region ([`../privacy-notice.md`](../privacy-notice.md)).
- Under alternative 4, prompts cross to B in transit and sit in B's GPU memory and prefix cache while served. Usage stays in A, because A's gateway logs it. Under alternative 3, everything the gateway keeps is also kept in B while B serves.
- **The example residency policy** of the rehearsal allows A and B and not C. On the observations, C has the highest single-host score for the pool's own type, and the policy excludes it (S3). Whether the real policy allows a candidate is the owner's decision 2.

### 7.3 Model and image distribution

- **[Obs]** The coursework weights are 31 GB, streamed from S3 at launch (section 5.2). Images are mirrored into the account's registry by the pipeline (section 8.2).
- **[Est]** B needs its own copy of each release before it can serve: weights by S3 replication or a pipeline copy `[R15]`, images by ECR replication `[R14]`, and a machine image by copy if one is baked `[R19]`. About 41 GB per release in the rehearsal (31 GB of weights, 10 GB of image), or $0.82 at the estimated transfer rate.
- **The release check.** A host serves only when its release is the intended one: the same image digest, model revision and engine flags as A's. A lagging copy in B is excluded (S3: three hosts on `r0`), and is billed until it is stopped.

### 7.4 Regional quotas and reservations

- **[Obs]** GPU vCPU quotas are per region, 0 in a new account, and adjustable. How long an increase takes is not documented `[E6]` `[R17]`. B's quota must leave room for one instance more than B's maximum, as A's does (section 5.4).
- **[Obs]** An On-Demand Capacity Reservation is for one zone and one type, is charged at the On-Demand rate from creation to cancellation, and may fail to be created for lack of capacity `[E32]` `[R9]`. A future-dated reservation is requested 5 to 120 days ahead, for at least 32 vCPUs, with a 14-day commitment for the G family `[E32]`. Capacity Blocks exist for no G type `[E32]` `[R10]`.
- **[Est]** A `g7e.2xlarge` has 8 vCPUs `[E5]`, so the smallest future-dated reservation of that type is four instances (32 vCPUs). Over its 14-day commitment it costs 4 × 14 × 24 × $3.36 = **$4,515.84**, whether one class or none uses it. That is about $1,129 per reserved host, but the minimum purchase is the four. It is a cost for a course that must not start short, not for a shortfall seen on the day.
- **[Obs]** An immediate reservation has no commitment, and the 32-vCPU minimum is stated for future-dated requests only `[E32]`. **[Est]** Created on class day, only if the capacity is there, it costs the slot-hours it holds, and a slot no instance uses is billed all the same. An open reservation is used by an instance that matches its zone and type; Auto Scaling picks each launch's zone without regard to it unless the group is told to use reservations first `[E32]`. In S3 the group places one host in the reservation's zone and the others in B's two other zones, so two of the three slots stay idle and are billed.

### 7.5 Deployment and rollback

- **[Obs]** One pipeline deploys `main` to one account and region, holds while a session is active, and reports `deploy/<stage>` and `verify/<stage>` statuses (sections 8.2 and 8.5).
- **[Est]** Alternatives 3 and 4 need a second deployment stage, a bootstrap of the second region, and the region named somewhere other than the deploying credentials. All of that contradicts A4 as written, and it touches the pipeline stack and the bootstrap policies, which are protected paths. The deployment hold must read both regions' sessions. A rollback must land in both regions, or B must be excluded by the release check until it does.
- Alternative 2 needs none of this: the same pipeline, set up again with credentials for the new region.

### 7.6 Monitoring

- **[Obs]** Prometheus, the alarms and the Grafana dashboards are in A. The alarm on instances running with nothing in service, and the alarm on a scaler that has not run, are what catch hidden spend (sections 5.1 and 7.3; [`../architecture/observability-and-guardrails.md`](../architecture/observability-and-guardrails.md)).
- **[Est]** B needs both alarms locally, so that B's spend is seen when A is lost. Under alternative 4, A's scaler also needs an alarm on the instances launched in both regions together above the combined cap, which fires within a run of the scaler (S4b). The fleet dashboard needs the four capacity words of section 3 per region, because the class's `ready` hides a shortfall. AWS Budgets alerts are account-wide and cover both regions.

### 7.7 Latency

- **[Obs]** Each student's 95th percentile time to first token ranged from 3.4 to 13.7 seconds in one class of 8 to 11 instances `[E33]`. A running agent sends a request every 12 to 25 seconds (section 11.1).
- **[Est]** Overflow adds one inter-region round trip to each request's first token and to each stream's end. For regions on one continent that is tens of milliseconds, small beside the figures above. Across continents it can be over a hundred. Not measured: validation step V3 measures it.

### 7.8 Idle cost

- **[Obs]** The platform costs about $150 a month at idle (section 11.2): ALBs, NAT, gateway tasks, Grafana, WAF and the rest.
- **[Est]** Alternative 3 doubles it, to about $300 a month with both platforms up, unless B is parked between sessions. Unparking B then becomes part of every session's preparation.
- **[Est]** Alternative 4 needs in B a VPC with private subnets, a NAT gateway or endpoints for S3 and the registry, an internal ALB, a scaler and alarms: about $60 to $80 a month (NAT $37, internal ALB $18, the rest small). Peering has no hourly charge `[R11]`.
- Alternative 1 adds nothing. Alternative 2 adds the old platform parked until its records expire.

### 7.9 Transfer charges

- **[Est]** Inter-region transfer is billed per GB out of the sending region, about $0.02 per GB for many region pairs and more for others `[R13]`. The rehearsal uses $0.02.
- **[Est]** An agent sends 7 to 15 million input tokens per hour it runs (section 11.1). At about 4 bytes a token and some JSON overhead, that is about 60 to 90 MB per agent-hour. Twenty-two students on B for two hours is about 4 GB, or $0.08. The release copy (41 GB) dominates the session's transfer.
- **From the rehearsal** (computed, on the estimates above): transfer is at most $0.90 a session. It is under 1% of the cost of every scenario in which B serves a class (S1b, S1c, S3, S4, S5b). The GPU host-hours are the cost.

## 8. The rehearsal

The rehearsal uses one synthetic class:

- demand: twelve hosts;
- minute 0: the session asks for its instances;
- minute 60: the deadline, when the class begins;
- minute 180: the session ends, and hosts are gone 11 minutes later;
- combined cap: thirteen launched hosts;
- rate: $3.36 per host-hour in every region;
- transfer: $0.02 per GB;
- residency: the example policy allows A and B.

Every number in this table is recomputed by `tests/unit/test_regional_coursework_scenarios.py` from [`regional-coursework-scenarios.toml`](regional-coursework-scenarios.toml). The test also checks each scenario's grants, the leases and bookings written to B and C: when one is written, the allotments in effect plus the hosts running in every region without one never exceed the session's twelve, and no granted region launches beyond its allotment.

| | Scenario | Alternative, mode | Offered | Reserved | Launched | Serving at 60 | Short | Peak (cap 13) | Cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S1a | Observed shortage, A only | 1, single region | 1 | 0 | 1 | 1 | 11 | 1 | $10.70 |
| S1b | Observed shortage, switch to B | 3, whole session | 12 | 0 | 12 | 11 | 1 | 12 | $107.78 |
| S1c | Observed shortage, overflow to B | 4, concurrent | 12 | 0 | 12 | **12** | 0 | 12 | $116.93 |
| S2 | No secondary capacity | 4, concurrent | 1 | 0 | 1 | 1 | 11 | 1 | $11.52 |
| S3 | Late or incompatible secondary | 4, concurrent | 14 | 3 | 14 | 7 | 5 | 12 | $111.82 |
| S4a | A recovers during streams, its demand cancelled | 4, concurrent | 23 | 0 | 12 | 12 | 0 | 12 | $116.93 |
| S4b | A recovers, its demand left outstanding | 4, concurrent | 23 | 0 | 23 | 12 | 0 | **23, over** | $123.71 |
| S5a | A's gateway and control plane lost at minute 40 | 4, concurrent | 12 | 0 | 12 | **0** | 12 | 12 | $39.85 |
| S5b | A lost before the class was booked there, prepared B selected | 3, whole session | 11 | 0 | 11 | 11 | 1 | 11 | $115.40 |
| S5c | A lost at minute 40 with the class booked there, B not booked | 3, whole session | 1 | 0 | 1 | **0** | 12 | 1 | $11.52 |

**How a host is judged** at the deadline, in this order: outside the residency policy; on another release; unreachable (its path does not start at the gateway students use, or crosses a component that failed by the deadline, or, under a single-region mode, it is in another region); late (not in service by the deadline); stopped before the deadline. Otherwise it serves. **How cost is counted:**

- every launched host is billed from launch to stop, whether or not it serves;
- every reservation slot is billed for its window;
- a host running inside a reservation is billed only for the minutes outside the reservation's window, so a matched host is never billed twice;
- transfer is billed per GB.

**S1a, the observed shortage on A alone.**

- **Operator:** keep the session asking in A. At the deadline, tell the class that one instance serves.
- **Students:** the one instance in service serves every student, more slowly, until the rest arrive. The session keeps asking for them.
- **Return:** none needed. The session ends and drains.

**S1b, switch to a prepared B at minute 20.**

- **Operator:** at minute 18, end A's session (its one host drains by minute 29). At minute 20, with A's group reconciled (no launch in progress, its one host counted), book eleven in B and repoint the endpoint.
- **Students:** eleven instances at the deadline, one host short.
- **Return:** B's session ends and drains. A's record is confirmed empty, the endpoint is repointed to A between sessions, and the next session is booked in A.
- A's host is billed for 29 minutes and serves no one.

**S1c, overflow to B.**

- **Operator:** allot eleven to B. At minute 18 A's scaler lowers A to its one host, cancelling eleven outstanding requests. At minute 20, A's group reconciled, it writes B's lease for eleven: the session's twelve less A's one counted instance.
- **Students:** twelve instances. Students placed on B see one round trip more per request.
- **Return:** no failback during the class. Both fleets drain at the end.
- This is the only case in which one host in A and eleven in B make the twelve. The test shows that the same hosts under a whole-session switch or a single region give at most eleven.

**S2, no secondary capacity.**

- **Operator:** B's request is never filled. At the deadline, withdraw it and keep asking in A.
- **Students:** as S1a.
- **Return:** B's group returns to zero, and nothing ran there.
- What preparing B cost is the release copy.

**S3, a late or incompatible secondary.** At minute 20 A's scaler leases nine to B and two to C: the session's twelve less A's one counted instance. C was left among the overflow regions, and the example policy is applied only by the gateway, at serving time. Of fourteen launched hosts, seven serve:

- three in B run the old release `r0`, because B's copy lagged;
- two in C are outside the example policy;
- two in B, asked once B's lease is raised at minute 47, are in service at minute 75; three more asked then are never filled;
- of the reservation's three slots, one holds a serving host and two are idle: the group placed one host in the reservation's zone and the others in B's two other zones (section 7.4).

- **Operator:** at minute 45, terminate the three `r0` hosts and repoint B's launch template at `r1`; A's scaler lowers C's lease to zero. At minute 47, B and C reconciled (B counts six, C none), A's scaler raises B's lease to eleven. Let the late two join.
- **Students:** seven instances at the deadline and nine from minute 75. The seven in service serve every student, more slowly, until the rest arrive, and students are then moved onto the late two a few at a time (system design, section 5.5).
- **Return:** cancel the reservation at minute 191, once B's hosts have drained. Before the next session, take C out of the overflow regions and find why B's release copy lagged.
- Every one of those hosts and slots is billed.

**S4a, A recovers while streams run on B.**

- **Operator:** at minute 100, AWS offers eleven hosts in A again. Take none of them.
- **Students:** streams on B finish where they run. No one is moved during the class.
- **Return:** both fleets drain at the end. The next session asks in A first.

**S4b, the same with A's demand never cancelled.** This is the defect the rehearsal exists to catch. Eleven late A hosts launch at minute 100, and the fleet reaches 23 against a cap of 13.

- **Operator:** the over-cap alarm (section 7.6) fires at minute 100, and the operator lowers A to its one instance at once.
- **Students:** no change. The eleven never come in service.
- **Return:** the eleven are gone one drain later, by minute 111, billed from launch to then: $6.78 more than S4a. Left until the session's end, they would run to minute 191 and cost $56.06 more. The scaler's cancellation is fixed before the next session.

**S5a, A's gateway and control plane lost at minute 40, with overflow.**

- **Operator:** tell the class to use their own subscriptions. Empty A's group by hand after the class.
- **Students:** no endpoint.
- **Return:** when A returns, end its session before anything else, then check that both groups are at zero.
- B's eleven hosts are running and in service, and unreachable. They bill until B's lease expires and they drain, at minute 66. A's host, with no scaler, runs until the owner empties the group.

**S5b, A lost at minute −30, before the class was booked there, prepared B selected.**

- **Operator:** the switch precondition holds: A's record was read to hold no session for the class before A was lost. Book the session's twelve in B and repoint the endpoint before the class; eleven fill. B's gateway reads keys from its replica.
- **Students:** eleven instances. Keys work, but none can be issued or revoked until A returns.
- **Return:** the endpoint stays on B until B's session ends and its fleet has drained, at minute 191. With A back, confirm that A's record holds no session and A's group is at zero. Then repoint the endpoint to A, between sessions, and book the next session in A.

**S5c, A lost at minute 40 with the class booked there.**

- **Operator:** the switch precondition fails. A's record holds the class's active session, and nothing outside A can end it. A's scaler would ask for twelve as soon as A returns, beside anything B ran. So B is not booked. Tell the class to use their own subscriptions.
- **Students:** no endpoint.
- **Return:** when A returns, end A's session and see A's group at zero before a session is booked in either region.
- A's host, with no scaler, runs until the owner empties the group. The release copy to B is the cost of having prepared B.

**What the rehearsal answers.**

- **How much more capacity is usable by class time:** whatever a second region has launched, in service on the intended release, inside the policy and reachable. With concurrent service that is up to the whole shortfall (S1c); with a switch, that region's hosts alone (S1b). Not what it offers or reserves: S3 shows offered 14, reserved 3, serving 7.
- **At what cost:** at a rate ratio of 1.0, about the same per serving host-hour as A. On top come idle platforms (section 7.8), idle reservations and hosts that serve nobody (S3, S4b, S5a).
- **With which failure modes:**
  - a fleet that serves nothing when A's gateway goes (S5a);
  - late launches over the cap (S4b);
  - a lagging release (S3);
  - two session writers under a switch, ruled out by the switch precondition, which leaves an outage during a booked class uncovered (S5c);
  - frozen revocation while A is lost (S5b).

## 9. Recommendation

**For this course: alternative 1, with the personal-subscription fallback.** Concretely:

- list every zone of A that offers the pool's types and the fallback sizes of the same GPU (section 5.4);
- book sessions earlier;
- read the four capacity words of section 3, not `ready`, before a class;
- tell students early when the class will be short: it runs more slowly on the instances in service, and students use their own subscriptions only when none is in service.

Build no second region now. The reasons:

- The observations are one reading of a proxy. They show B's signal for twelve hosts only when all three sizes are accepted. The cost of being wrong is a short class that runs more slowly on the instances in service. Only when none is in service do students use their own subscriptions, which is the accepted baseline (ADR 0003).
- Alternative 4 is the only one that turns one healthy host into twelve. It adds a cross-region authority for the cap, the session and placement, with a reconciliation step before any slot moves to B. It restates the network invariant of section 6.5 for B's internal ALB, which must admit A's gateway by address range, and it moves A's gateway tasks to subnets of their own. It helps no outage, and it touches the pipeline and the bootstrap policies.
- Alternative 3 survives an outage only when the outage is known before the class is booked in A, and never one that begins during a class booked there (S5c). It doubles the idle platform, freezes revocation while A is lost, and still gives only one region's hosts.

**The next step, if the shortfall persists:** relocate between courses (alternative 2) to the candidate with the better record. It keeps one region and A4 as written. It needs no new authority, and it costs a setup rather than a standing platform.

**Conditions that would change this:**

1. **Toward alternative 2:** over the readings of validation step V1, at class times, a candidate allowed by the residency policy keeps a multi-host score of 7 or more for the request the pool would make, while A stays at 2 or less. Over the same weeks, sessions in A keep ending more than a quarter short at the deadline despite diversification.
2. **Toward alternative 3:** A is repeatedly impaired or short **before** classes are booked, so that the operator, knowing the risk, would select B before booking anything in A, and that is judged worth about $150 a month for a standby. The standby covers only what is known before booking: an outage found before the session is booked in A (S5b), or a shortfall seen while A is healthy enough to end its session (S1b). It **cannot recover an unexpected outage during a session booked in A**: the switch precondition then fails, and that class uses personal subscriptions under every alternative here (S5c). A course that must run on the endpoint through such an outage is not served by any of the four; it would need a way to end A's session from outside A, which this paper does not propose.
3. **Toward alternative 4:** a class needs more hosts than one region reliably gives, the candidate's signal stays high at class times, and the owner accepts the restated network invariant and a protected-path change to the pipeline.
4. **Against any second region:**
   - A's multi-host signal recovers;
   - a reservation in A for the class's minimum proves obtainable on class day;
   - the rate ratio rises above 1.0;
   - or the residency policy excludes every candidate with a better signal.

## 10. Decisions for the owner

All open. Each has a recommendation, which stands until the owner decides otherwise.

1. **Whether to pursue a second region at all.** Recommended: no, for this course (section 9). The tabletop of section 12 is where the owner records it.
2. **The residency policy.** Which regions may process prompts and hold usage records. The rehearsal's example allows A and B, not C. The privacy notice would name every region that serves.
3. **Whether a short session is acceptable**, running more slowly on the instances in service, with students on their own subscriptions only when none is in service (recommended), or whether some classes must not start short. If so, a capacity reservation in A for their minimum, with its cost (section 7.4), comes before any second region.
4. **Relocation between courses:** whether to measure the candidates (validation step V1) during this course, so that the next course's region can be chosen on more than one reading.
5. **Under alternative 3 only:** who may issue and revoke keys while A is lost. Recommended: no one, with revocation frozen, until A returns. The alternative is a promotion of B's issuer by the owner, with the owner's own credentials.
6. **Under alternative 4 only:**
   - whether to admit A's gateway to B's internal ALB by an address range, with the gateway's tasks moved to subnets of their own (section 7.1);
   - whether to forbid failback during a class (recommended, S4a);
   - and the lease length after which B fails closed (15 minutes in the rehearsal).
7. **The budget for the validation plan** (section 11), written to the configuration, never to the repository.

## 11. A bounded validation plan with synthetic clients

Every step uses synthetic clients only: the replayed harness traffic of `tests/replay/` and the canary's stand-in alias. It uses no student key, no student data and no class session. Every step that touches an account is the owner's, with the owner's credentials, and is listed with the capability it needs.

| Step | What it measures | Bounds | Needs |
| --- | --- | --- | --- |
| V0 | This rehearsal: capacity at the deadline, shortfall and cost from the scenarios, offline | None: `uv run --locked pytest tests/unit/test_regional_coursework_scenarios.py` | Done by the agents |
| V1 | The candidates' signal at class times: the Spot placement score for 1, 3 and 12 hosts, for the pool's type alone and for the three sizes together, in A and each candidate the policy allows, 30 minutes before each of the remaining sessions | Read-only. No launch, no cost | `aws:account` (the owner's `get-spot-placement-scores` readings, recorded scrubbed under `docs/measurements/`) |
| V2 | Whether a candidate gives On-Demand hosts when asked: book one `g7e.2xlarge` (with the two other sizes as fallbacks) in the candidate at a class time, wait at most 30 minutes, record the wait, terminate | At most 2 hosts and 1 hour each time, at most 3 times. Stop on the first failure to terminate | `aws:account`, `gpu:capacity` |
| V3 | Only if decision 1 is to pursue alternative 4: the mock pool in B behind A's gateway over peering, driven by replayed clients. Measures the added round trip, B's fail-closed stop when the lease is withheld, and that a cut stream ends with `engine_error` | Mock engine, no GPU. One afternoon. Teardown checked: B's group at zero, the peering deleted, no reservation left | `aws:deployed-environment`, and an implementation issue first |

**Stop conditions for every step:**

- anything left running past the step's end;
- a reservation not cancelled;
- any text from AWS about to be recorded unscrubbed.

Each ends the plan until the owner has looked.

## 12. Tabletop replay for the owner

This replay is the owner's (`needs human:owner-decision`). It walks three cases through their cutover and return steps. Each step names the single writer and the drain deadline, using the rehearsal's minutes. At each step, the owner checks three things:

- **Duplicate requests:** can a request be served twice, or a session be booked twice?
- **Conflicting session writers:** can two components write the same session or the same cap at once?
- **Capacity past its drain:** can anything still run, or stay reserved, after its drain deadline?

### 12.1 Partial capacity (S3, alternative 4)

| Minute | Writer | Step | Check |
| --- | --- | --- | --- |
| 0 | Admin CLI → A's session record | Book twelve in A | One record, one writer |
| 15 | Owner | Create a reservation of three in B | Its cancellation is written down: minute 191, after B's drain |
| 18 | A's scaler | Lower A's desired capacity to its one host, which cancels eleven outstanding requests. The eleven slots are uncertain: nothing goes to another region yet | No lease written in the run that lowers A |
| 19–20 | A's scaler | Reconcile A: no launch activity in progress at two consecutive runs, and every A instance counted, whatever its state. Then write the leases: nine to B and two to C, the session's twelve less A's one counted instance | A's counted instances plus every lease ≤ 12: 1 + 9 + 2. An A instance that arrived after 18 keeps its slot until it is gone |
| 30–35 | B's and C's scalers, A's gateway | The hosts come in service. The release check excludes the three on `r0`; the residency check excludes the two in C | Excluded hosts get no student |
| 45 | Operator; A's scaler | Terminate the three `r0` hosts and repoint B's launch template at `r1`. Lower C's lease to zero; C's scaler terminates its two | Gone by 45. B's lease stays nine: no slot moves while C's are not yet reconciled |
| 46–47 | A's scaler | Reconcile B and C: no launch in progress at two consecutive runs; B counts six, C none. Raise B's lease to eleven, the twelve less A's one and C's zero | 1 + 11 + 0 ≤ 12. B asks five: two fill at 50, three never |
| 60 | Operator | Class starts on seven, which serve every student more slowly | `ready` is not "full": read the four words |
| 75 | A's gateway | The late two join. Students are moved onto them a few at a time (system design, section 5.5) | A student moves at most once |
| 180 | A's scaler | Session end. B's lease ends with it, and B's three unfilled requests are cancelled | No request left outstanding in B or C |
| 191 | B's scaler, owner | Every host gone. Then the owner cancels the reservation | Nothing running or reserved after 191 |

### 12.2 An in-flight stream while A recovers (S4a and S4b, alternative 4)

| Minute | Writer | Step | Check |
| --- | --- | --- | --- |
| 35 | A's scaler | Eleven on B, one on A. A's outstanding demand already cancelled | Without that step, S4b follows |
| 100 | AWS | Capacity returns in A. Nothing asked, so nothing launches | Peak stays at 12 |
| 100–180 | A's gateway | Streams on B continue. No student moved. A request cut by a partition ends with `engine_error`, and the harness retries it once on its own | A retried request is a second request. The first was never completed, and the usage log shows both. No double charge, since nothing is charged (ADR 0003) |
| 180 | A's scaler | Session end: both fleets drain together | No failback during the class, so no make-before-break overlap |
| 191 | Both scalers | Every host gone | Nothing running after 191 |

### 12.3 Loss of the primary (S5a, S5b and S5c)

| Minute | Writer | Step | Check |
| --- | --- | --- | --- |
| 40 (S5a) | — | A's gateway and control plane lost. B's eleven are unreachable | Nothing serves. Tell the class to use their own subscriptions |
| 55 (S5a) | B's scaler | B's lease expired: B sets itself to zero | B's fail-closed step needs nothing from A |
| 66 (S5a) | B's scaler | B's hosts gone | Nothing in B after 66 |
| −30 to 0 (S5b) | Operator | A lost. Its record was read to hold no session for the class: the switch precondition holds. Book twelve in B, repoint the endpoint. Keys read from B's replica, no revocation possible | One session, B's. A's scaler, when A returns, finds no session and asks for nothing |
| 40 (S5c) | Operator | A lost with the class's session active in its record: the precondition fails. B is not booked. The class uses its own subscriptions | Nothing outside A can end A's record, so no second session is started beside it |
| 191 (S5b) | B's scaler | B's session ended at 180. B's hosts gone. The endpoint still points at B | Nothing in B after 191. No request reaches A while B serves |
| On A's return | Owner, then A's admin CLI | S5c: **end A's session first**. Both: empty A's group by hand if its scaler did not run, and see it at zero. S5b only, between sessions: repoint the endpoint to A and book the next session there | A's record and A's group are reconciled before the endpoint points at A. Two session records never both have a scaler and a fleet |

**The record.** The owner fills this in after the replay. The agents leave it blank.

- Duplicate requests found: ______
- Conflicting session writers found: ______
- Capacity left running past its drain: ______
- Decision on a separate implementation (none, alternative 2 for the next course, alternative 3, or alternative 4), with its date: ______

## 13. Sources

Repository sources were read for this paper on 2026-12-13. AWS pages were confirmed reachable on 2026-12-13, and the statements marked **[Obs]** that cite them are from the pages as read. Rates marked **[Est]** were not re-read from AWS's price lists.

- `[R1]` [`system-design.md`](system-design.md): assumptions A2 and A4 and the non-goals (section 1), and sections 5.1 to 5.6, 6.2, 6.5, 6.6, 8.2, 8.4 to 8.6, 11, 13 and 15.
- `[R2]` [`evidence.md`](evidence.md): E5 (GPU instances and prices), E6 (quotas), E7 (Capacity Blocks), E32 (GPU capacity for the coursework pool, reservations, the placement score), E33 (a class of 8 to 11 instances, from #960).
- `[R3]` [`../adr/0003-sessions-only-and-usage-logged.md`](../adr/0003-sessions-only-and-usage-logged.md): sessions only, and personal subscriptions when the endpoint cannot serve.
- `[R4]` [`../architecture/sessions-and-fleet.md`](../architecture/sessions-and-fleet.md), [`../architecture/request-path.md`](../architecture/request-path.md), [`../architecture/access-and-security.md`](../architecture/access-and-security.md), [`../architecture/observability-and-guardrails.md`](../architecture/observability-and-guardrails.md).
- `[R5]` [`../privacy-notice.md`](../privacy-notice.md): the region and the records kept.
- `[R6]` [`../runbooks/capacity-failure.md`](../runbooks/capacity-failure.md): a session short of capacity, and no other endpoint.
- `[R7]` Issues #969 (one of twelve hosts served) and #960 (the load test). Their figures are taken from the issue text and from `[E33]`.
- `[R8]` Spot placement score: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/spot-placement-score.html
- `[R9]` On-Demand Capacity Reservations, billing: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/capacity-reservations-pricing-billing.html
- `[R10]` Capacity Blocks: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-capacity-blocks.html
- `[R11]` VPC peering: https://docs.aws.amazon.com/vpc/latest/peering/vpc-peering-basics.html (no overlapping CIDRs, no transitive peering) and https://docs.aws.amazon.com/vpc/latest/peering/vpc-peering-security-groups.html ("You can't reference the security group of a peer VPC that's in a different Region").
- `[R12]` Transit Gateway pricing: https://aws.amazon.com/transit-gateway/pricing/
- `[R13]` EC2 On-Demand pricing, data transfer between regions: https://aws.amazon.com/ec2/pricing/on-demand/
- `[R14]` ECR replication: https://docs.aws.amazon.com/AmazonECR/latest/userguide/replication.html
- `[R15]` S3 replication: https://docs.aws.amazon.com/AmazonS3/latest/userguide/replication.html
- `[R16]` DynamoDB global tables: https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GlobalTables.html
- `[R17]` EC2 instance quotas: https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-instance-quotas.html
- `[R18]` Route 53 DNS failover: https://docs.aws.amazon.com/Route53/latest/DeveloperGuide/dns-failover.html
- `[R19]` Copying an AMI: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/CopyingAMIs.html
- `[R20]` Security groups of an Application Load Balancer, and the targets' rule that admits the load balancer's group: https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-update-security-groups.html
