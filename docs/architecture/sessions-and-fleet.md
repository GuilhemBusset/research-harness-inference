# Sessions and the GPU fleet

A GPU machine exists only while an instructor has booked a session of its pool. The booking is one
record in the pool-state table; the scaler, a Lambda that runs every minute, reads it and sets the
pool's Auto Scaling group to the number of instances it asks for, and to zero otherwise. Each
instance boots on the pool's current release, streams its model weights from S3, and enters service
only once its engine has answered a real request. When the session ends, the instances drain and
leave.

## The picture

From a booking to an instance in service:

```mermaid
sequenceDiagram
    actor I as Instructor
    participant C as Admin CLI
    participant T as PoolState table
    participant S as Scaler
    participant G as Auto Scaling group
    participant N as Instance
    participant H as Heartbeats table
    I->>C: session start, a number of instances and an end
    C->>T: write the record session, only if unchanged since read
    C->>S: ask for a run now
    S->>T: read the session and the scaler's memory
    S->>H: read the fresh heartbeats
    S->>G: set desired capacity to the session's number
    G->>N: launch when AWS has capacity, held by the hook rhi-launch
    N->>N: boot unit fetches the release and checks its digest
    N->>N: agent pulls the image, starts the engine, sends a warm-up request
    N->>G: complete rhi-launch with CONTINUE
    G->>N: in service, registered with the pool's target group
    loop every 5 seconds
        N->>H: heartbeat with running, waiting and the release served
    end
    S->>T: note with requested, asked of AWS, waiting, starting, in service
```

The life of one instance:

```mermaid
stateDiagram-v2
    state "Asked of AWS" as Asked
    state "Launching, hook rhi-launch" as Launching
    state "In service" as InService
    state "Draining, hook rhi-termination" as Draining
    [*] --> Asked: the scaler raises desired capacity
    Asked --> Asked: no capacity, Auto Scaling asks again
    Asked --> Launching: AWS has capacity
    Launching --> InService: the agent completes the hook with CONTINUE
    Launching --> Asked: ABANDON or hook timeout, the group launches another
    InService --> Draining: the scaler lifts its protection and lowers capacity
    Draining --> [*]: engine idle, or drain_seconds plus 60 seconds
```

## Components

| Component | AWS resource | Code | Role |
| --- | --- | --- | --- |
| Session commands | Items of the `PoolState` table (record `session`) | [`admin/rhi_admin/session.py`](../../admin/rhi_admin/session.py), [`rhi_common/sessions.py`](../../services/common/rhi_common/sessions.py) | Book, change, stop and read a pool's session, under the bounds every reader and writer shares |
| Scaler | Lambda, reserved concurrency 1, on an EventBridge schedule of one minute | [`services/scaler/`](../../services/scaler/), [`src/rhi/pools/scaler.py`](../../src/rhi/pools/scaler.py) | The one writer of every group's desired capacity; a pure reconciler |
| Pool state | DynamoDB `PoolState` (key `pool`, `record`) | [`rhi_common/records.py`](../../services/common/rhi_common/records.py), [`src/rhi/pools/tables.py`](../../src/rhi/pools/tables.py) | Per pool: the `session`, the scaler's `note` (what was asked and what waits) and its `memory` |
| Heartbeats | DynamoDB `Heartbeats` (key `pool`, `source`) | [`rhi_lifecycle/serving.py`](../../services/engine/lifecycle/rhi_lifecycle/serving.py) | One row per instance, rewritten every 5 seconds: the engine's load and the release it serves |
| Pool group | Auto Scaling group `rhi-pool-<pool>` and its launch template | [`src/rhi/pools/group.py`](../../src/rhi/pools/group.py) | Launches the pool's instance types in the pool's zones; minimum zero, no scaling policy, no scheduled action |
| Lifecycle hooks | `rhi-launch` and `rhi-termination` on each group | [`src/rhi/pools/hooks.py`](../../src/rhi/pools/hooks.py) | Hold an instance out of service until its engine answers, and in service while it drains |
| Release | SSM parameter `/rhi/pools/<pool>/release`, the engine image in ECR, the release archive in S3 | [`src/rhi/pools/release.py`](../../src/rhi/pools/release.py), [`src/rhi/pools/vllm_command.py`](../../src/rhi/pools/vllm_command.py) | What an instance runs: image digest, model revision, engine flags, the archive and its SHA-256, the settings |
| Machine image | SSM parameter `/rhi/images/<pool>` for a GPU pool | [`src/rhi/pools/image.py`](../../src/rhi/pools/image.py), [`scripts/pipeline/promote_image.py`](../../scripts/pipeline/promote_image.py) | The GPU driver's image, changed only by the promotion job after a canary start |
| Boot unit | Launch template user data | [`services/engine/boot/`](../../services/engine/boot/) | Fetches and checks the release at every boot, then starts its units |
| Lifecycle agent | systemd unit `rhi-lifecycle` | [`services/engine/lifecycle/`](../../services/engine/lifecycle/) | Launch, heartbeat, liveness and drain; completes both hooks |
| Engine | systemd unit `rhi-engine` | [`services/engine/vllm/`](../../services/engine/vllm/), [`services/engine/mock/`](../../services/engine/mock/), [`services/engine/units/`](../../services/engine/units/) | vLLM on a GPU pool, the mock engine on the mock pool, on port 8000 |
| Node metrics | systemd units `rhi-collector` and `rhi-dcgm` | [`services/engine/collector/`](../../services/engine/collector/), [`services/engine/dcgm/`](../../services/engine/dcgm/) | Scrape the engine, the GPU and the host on localhost, push to Managed Prometheus |
| Model store | S3 bucket, read through the VPC's S3 gateway endpoint only | [`src/rhi/pools/model_store.py`](../../src/rhi/pools/model_store.py), [`scripts/pipeline/copy_weights.py`](../../scripts/pipeline/copy_weights.py), [`models/manifests/`](../../models/manifests/) | The pinned weights of each GPU pool, under `<pool>/<revision>/` |
| Pool secret | Secrets Manager `/rhi/pools/<pool>/bearer` | [`src/rhi/pools/secret.py`](../../src/rhi/pools/secret.py) | The engine's bearer secret, read at the engine's start, never in user data |
| Contract check | SSM Command document `rhi-engine-contract` | [`src/rhi/pools/contract_check.py`](../../src/rhi/pools/contract_check.py), [`services/engine/contract/`](../../services/engine/contract/), [`spikes/engine_contract.py`](../../spikes/engine_contract.py) | Runs the engine contract suite on an instance against its own engine |

All of it is in the stack `Rhi-Pools` ([`src/rhi/pools/stack.py`](../../src/rhi/pools/stack.py)).

## The two pools

A pool is one model on one family of instance types, declared in the configuration
([design, section 4.2](../design/system-design.md#42-the-model-and-the-pools-that-serve-it)).

| Pool | Engine | Instance | What it is for |
| --- | --- | --- | --- |
| `coursework` | vLLM, the coursework model at a pinned revision, weights streamed from S3 | `g7e.2xlarge`, one GPU | The class. The default pool: the session commands act on it unless given `--pool` |
| `mock` | The mock engine: the engine contract's routes, with canned streams | `t4g.small`, no GPU, no weights | The control loop for cents: the pipeline's verification and the spike jobs book it |

Both pools run the same scaler, group, hooks, boot unit and lifecycle agent. What differs is the
engine, the instance type, the machine image, the volume's size and the role's read of the model
bucket.

## How it works

1. **The instructor books a session.** `rhi_admin session start <instances> --until <time>` (or
   `--for 6h`, and `--from <time>` to start later) books the default pool, or the one given with
   `--pool`. `session set` changes what it is given and keeps the rest, `session stop` ends the
   session now (`--all` for every pool), and `session status` prints each pool's session beside the
   scaler's note. The rules are those of `rhi_common.sessions`: from 1 to the pool's
   `max_instances`, one session per pool, and an end at most `session_max_hours` (12 by default)
   after the later of the start and the command. The command writes only if the record still reads
   what it read, records who wrote it, and then asks the scaler for a run. The `rhi_admin` alias is
   defined in the [sessions runbook](../runbooks/sessions.md).
2. **The scaler reconciles.** It runs every minute and after each session command, one invocation
   at a time, and never reads its event. It reads each group, its target health and its recent
   launch activities, the fresh heartbeats (20 seconds at most), and the pool's `session` and
   `memory` records. `decide` ([`decide.py`](../../services/scaler/rhi_scaler/decide.py)) is a pure
   function of those inputs: while a session is active the pool's size is the session's number,
   capped at `max_instances`, all asked for at once; otherwise it is zero. It never reads the
   students' demand. The run then makes only the Auto Scaling calls that change something (scale-in
   protection, desired capacity, the `Launch` process), writes the pool's `note` and `memory`,
   pushes the fleet's metrics, and publishes what the alarms read under the namespace `rhi/scaler`.
   Its role is the only one in the stage that may set a group's capacity
   ([`test_single_writer.py`](../../tests/policy/test_single_writer.py)).
3. **The group launches.** Its minimum is zero and its maximum is the pool's `max_instances`, a
   hard cap that [`test_fleet_cap.py`](../../tests/policy/test_fleet_cap.py) holds every template
   to. It spans the
   private subnets of the pool's zones and tries the pool's instance types in the order listed,
   On-Demand only. Every new instance is protected from scale-in, and zone rebalancing is suspended
   for good, so only the scaler chooses which instance leaves. The launch template gives the pool's
   instance role, no public address and no key pair, requires IMDSv2, and tags the instance with
   `rhi-pool` and `rhi-release-parameter`.
4. **The instance boots.** User data installs one thing: the boot unit. At every boot its program
   reads the tag `rhi-release-parameter`, reads the release parameter, fetches the release archive,
   and refuses to go on unless the archive's SHA-256 is the one the parameter names. It unpacks the
   unit files, the collector's configuration, the DCGM fields, the lifecycle agent and the contract
   suite, installs the GPU units only on a host with an NVIDIA device, writes the settings and the
   engine flags under `/run/rhi/`, and starts `rhi-collector` and `rhi-lifecycle`. An instance
   therefore runs the release deployed when it starts, whatever its launch template was written
   with.
5. **The agent runs the launch.** It pulls the engine image by its digest, checks that the release
   on disk is the pool's current one, starts `rhi-engine`, waits for `/health`, sends one real
   warm-up request, and completes `rhi-launch` with `CONTINUE`. A step that fails completes it with
   `ABANDON`. The engine's unit reads the pool's secret from Secrets Manager and hands it to the
   container on its standard input, so it is in no argument and no file.
6. **The weights stream from S3.** A pipeline step copies each GPU pool's model, at its pinned
   revision, from Hugging Face into the model bucket under `<pool>/<revision>/`, checking every file
   against the manifest committed under `models/manifests/`. On the instance, vLLM's Run:ai
   streamer (`--load-format runai_streamer`) reads that prefix straight into GPU memory, through the
   VPC's S3 gateway endpoint: the bucket refuses a read from anywhere else, and each GPU pool's role
   reads only its own prefix. A pool may set `loader = "download"`, which copies the weights to disk
   first ([design, section 4.4](../design/system-design.md#44-model-weights)).
7. **The instance serves.** Once the hook completes, the instance registers with the pool's target
   group on the internal load balancer, which checks `/health` every 5 seconds
   ([request path](request-path.md)). Every 5 seconds the agent rewrites its heartbeat: the
   engine's running and waiting requests, the image digest and the model revision. Every minute it
   sends a one-token completion, and restarts the engine only if it fails while the engine has
   counted no token for a minute, so a busy engine is never mistaken for a hung one. The collector
   pushes the engine's, the GPU's and the host's metrics
   ([observability and guardrails](observability-and-guardrails.md)).
8. **The session ends.** At its end, at a stop, or when `session set` lowers the number, the
   scaler asks for fewer. Capacity that has not arrived is simply no longer asked for. Of the
   instances in service it releases those that report nothing running and nothing waiting, then
   those with the fewest requests: it lifts their protection and lowers desired capacity. The load
   balancer stops sending them requests and drains them for the pool's `drain_seconds`. The hook
   `rhi-termination` holds each one until its engine reports nothing running and nothing waiting;
   the agent then completes the hook and stops the engine, and the instance terminates.
9. **A deployment reaches the next session.** The release parameter and the launch template change
   only with a deployment, and the pipeline holds every deployment while a session is active on any
   pool ([design, section 8](../design/system-design.md#82-pipeline)); a deployment that parks also
   waits until the hosts table holds no host row. An instance keeps the release it started with until it leaves,
   and its heartbeat says which one it serves; there is no instance refresh. After a deployment the
   pipeline's verification books the mock pool, and the coursework pool too when the deployment
   changed what it serves, runs its tests on the instance that arrives, and stops the session. The
   run on the mock pool also launches a small agent host, calls the mock pool from it and removes
   it, or records why it could not launch one ([agent hosts](agent-hosts.md#7-delivery-and-the-switches)).

**The engine contract check.** The document `rhi-engine-contract` runs one script of the
instance's own release, which runs the contract suite of [`tests/contract/`](../../tests/contract/)
against the engine at `http://127.0.0.1:8000` and prints only a fixed vocabulary
(`rhi-contract <test> <outcome>`). It takes no parameter, so whoever may send it can run that check
and no other command. The spike job `engine_contract` sends it during a session the owner booked
on the pool ([design, section 4.1](../design/system-design.md#41-engine-contract)).

**Parked.** The configuration's `parked` switches the whole endpoint off with a deployment. Parked,
`Rhi-Pools` holds no internal load balancer, group, hook, release, scaler or contract document; it
keeps the tables, the model bucket, the instance roles, the secrets and the log groups. With no
scaler deployed, the session commands refuse to book. `Rhi-Hosts` parks with it: it keeps the
hosts table, the seats and the log groups, and holds no function, role or image. Unparking is
another deployment
([park and unpark](../runbooks/park-and-unpark.md);
[design, section 11.2](../design/system-design.md#112-what-does-not-scale-to-zero)).

## When things go wrong

| What fails | What the system does |
| --- | --- |
| AWS has no capacity for the pool's types in its zones | Nothing gives up. Desired capacity stays at the session's number and Auto Scaling asks again by itself until the instance arrives. The scaler's note says since when the pool waits and why (`insufficient-capacity`); the gateway answers `capacity_unavailable`; the alarm `Short` fires once the session has been short for 30 minutes by default ([capacity failure](../runbooks/capacity-failure.md)) |
| The vCPU quota refuses a launch | Waited for like a capacity gap, under the cause `quota`. The quota must leave room for one instance more than `max_instances`, since a draining and a launching instance can overlap |
| An instance never becomes healthy | The agent keeps no deadline of its own: the launch hook times out (15 minutes, or twice a measured start), the instance is abandoned and the group launches another |
| Every launch fails (a bad image, a wrong prefix, a release whose digest does not match) | After three abandoned launches in a row the scaler suspends the group's `Launch` process, sets `launch_suspended` in the pool's memory, and the alarm `LaunchesSuspended` fires. Once the cause is fixed, `rhi_admin pool clear-suspension <pool>` lets the next run resume launches ([suspended launches](../runbooks/suspended-launches.md)) |
| An engine hangs with `/health` still answering | The agent's one-token check restarts it once the engine has counted no token for a minute |
| The scaler stops running | Every pool stays as it is, so a session's instances outlive its end. The alarm `ScalerRunCompleted` fires after 5 minutes without a completed run; the runbook empties a group by hand ([scaler not running](../runbooks/scaler-not-running.md)) |
| The scaler cannot read a pool's records | The run fails rather than take an unread record for no session; the next run, a minute later, reads everything again |
| Instances run with none in service | The alarm `Running` fires after 20 minutes |
| A pool is in service outside its session | The alarm `OutsideSessions` fires after an hour by default |
| A session is forgotten | It ends by itself, at most `session_max_hours` after its start or its last change |
| Two people change one session at once | The second write is refused because the record changed; the command reads it again and decides again |
| A request is still running when its instance leaves | It has `drain_seconds` to finish. The termination hook's timeout, `drain_seconds` plus 60 seconds, bounds the wait even when the agent is gone |

## Where to go next

- The reasons: [design, section 4](../design/system-design.md#4-the-inference-fleet) (the fleet),
  [5.1](../design/system-design.md#51-one-writer-the-scaler) (the scaler),
  [5.2](../design/system-design.md#52-the-cold-start-budget) (the cold start),
  [5.4](../design/system-design.md#54-when-capacity-is-not-there) (capacity),
  [5.6](../design/system-design.md#56-sessions-when-the-endpoint-serves) (sessions) and
  [11](../design/system-design.md#11-cost) (cost).
- Operating it: the [sessions](../runbooks/sessions.md),
  [capacity failure](../runbooks/capacity-failure.md),
  [suspended launches](../runbooks/suspended-launches.md),
  [scaler not running](../runbooks/scaler-not-running.md),
  [park and unpark](../runbooks/park-and-unpark.md) and
  [image and engine upgrade](../runbooks/image-and-engine-upgrade.md) runbooks.
- The rest of this folder: [request path](request-path.md) (how a request reaches an engine, and
  what the gateway answers while a pool waits), [access and security](access-and-security.md),
  [agent hosts](agent-hosts.md) (the CPU machines students launch, which no session books) and
  [observability and guardrails](observability-and-guardrails.md).
