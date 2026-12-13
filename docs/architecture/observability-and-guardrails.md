# Observability and guardrails

Every part of the endpoint pushes its own metrics to Amazon Managed Service for Prometheus and its
own logs to CloudWatch Logs. Grafana, behind the public load balancer's sign-in, draws the
dashboards from both. What must work when Grafana is down is a set of CloudWatch alarms that
e-mail the admin through one SNS topic. Cost is bounded by hard caps and by the end of every
session and every agent host: the alarms, AWS Budgets and Cost Anomaly Detection alert, and nothing stops a class on
its own because of cost.

```mermaid
flowchart LR
  subgraph inst["Instance of a pool"]
    ENG["Engine /metrics"]
    LCA["Lifecycle agent"]
    DCGM["DCGM exporter<br/>(GPU pools)"]
    JRN["systemd journal"]
    NC["Node collector"]
  end
  subgraph gwt["Gateway task on Fargate"]
    GW["Gateway"]
    GC["Collector sidecar"]
  end
  SCL["Scaler (Lambda)"]
  HFN["Hosts API, sweeper,<br/>host issuer (Lambda)"]
  AWSM["Load balancers,<br/>Auto Scaling, billing"]
  AMP[("Managed Prometheus")]
  LOGS[("CloudWatch Logs")]
  CWM[("CloudWatch metrics")]
  GRAF["Grafana on Fargate"]
  ALM["CloudWatch alarms"]
  COST["AWS Budgets,<br/>Cost Anomaly Detection"]
  SNS["SNS alerts topic"]
  ADM["Admin e-mail"]

  ENG --> NC
  LCA --> NC
  DCGM --> NC
  JRN --> NC
  NC -->|"remote write, SigV4"| AMP
  NC -->|"journal lines"| LOGS
  GW -->|"scraped on loopback"| GC
  GC -->|"remote write, SigV4"| AMP
  GW -->|"one record per request"| LOGS
  SCL -->|"remote write, SigV4"| AMP
  SCL -->|"rhi/scaler data points"| CWM
  HFN -->|"remote write, SigV4"| AMP
  HFN -->|"rhi/hosts data points"| CWM
  LOGS -->|"metric filter OwnFaults"| CWM
  AWSM --> CWM
  AMP --> GRAF
  CWM --> GRAF
  LOGS --> GRAF
  CWM --> ALM
  ALM --> SNS
  COST --> SNS
  SNS --> ADM
```

## Components

| Component | AWS resource | Code | Role |
| --- | --- | --- | --- |
| Metrics workspace | Managed Prometheus workspace, stack `Rhi-Observability` | [`src/rhi/observability/prometheus.py`](../../src/rhi/observability/prometheus.py) | Holds every series for 90 days, retained on deletion. Two managed policies: remote write, and queries |
| Grafana | ECS Fargate service, one arm64 task, behind the public load balancer's Cognito sign-in | [`src/rhi/observability/grafana.py`](../../src/rhi/observability/grafana.py), [`services/grafana/`](../../services/grafana/) | Serves the dashboards under `/grafana/`, from two data sources, Prometheus and CloudWatch |
| Dashboards | JSON files built into the Grafana image | [`dashboards/rhi_dashboards/`](../../dashboards/rhi_dashboards/) | Python, with the Grafana Foundation SDK, built at synthesis from the configuration's pools |
| Node collector | systemd unit `rhi-collector` on every instance, stack `Rhi-Pools` | [`services/engine/collector/config.yaml`](../../services/engine/collector/config.yaml) | Scrapes the engine, the lifecycle agent, the DCGM exporter and the host; ships the units' journal to the pool's log group |
| DCGM exporter | systemd unit `rhi-dcgm`, on GPU instances only | [`services/engine/dcgm/`](../../services/engine/dcgm/) | The GPU's counters, by the names of exporter 4.9 |
| Gateway collector | Container `Collector` of the gateway task, not essential, stack `Rhi-Gateway` | [`services/gateway/collector/config.yaml`](../../services/gateway/collector/config.yaml) | Scrapes the gateway's metrics and pushes them to the workspace |
| Scaler's metrics | The scaler function, stack `Rhi-Pools` | [`metrics.py`](../../services/scaler/rhi_scaler/metrics.py), [`cloudwatch.py`](../../services/scaler/rhi_scaler/cloudwatch.py) | Fleet series to Prometheus on every run; four data points to CloudWatch for the alarms |
| Hosts' metrics | The hosts API, the sweeper and the host issuer, stack `Rhi-Hosts` | [`host_metrics.py`](../../services/common/rhi_common/host_metrics.py), [`cloudwatch.py`](../../services/hosts/rhi_hosts/cloudwatch.py) | The hosts' series to Prometheus; three data points of the sweeper to CloudWatch for the alarms |
| Logs | CloudWatch Logs groups `/rhi/gateway`, `/rhi/scaler`, `/rhi/issuer`, `/rhi/pools/<pool>`, `/rhi/grafana`, `/rhi/hosts/api`, `/rhi/hosts/sweeper`, `/rhi/hosts/issuer`, `/rhi/hosts/image` | [`src/rhi/retention.py`](../../src/rhi/retention.py) | Every log group of the stage keeps 90 days |
| Alerts topic | SNS topic encrypted with a KMS key of its stack, one e-mail subscription, stack `Rhi-Guardrails` | [`src/rhi/guardrails/alerts.py`](../../src/rhi/guardrails/alerts.py) | Where every alarm, budget alert and cost anomaly goes |
| Fleet alarms | CloudWatch alarms, construct `AlarmsFleet` | [`src/rhi/guardrails/alarms_fleet.py`](../../src/rhi/guardrails/alarms_fleet.py) | The scaler's alarm, and four alarms per pool |
| Gateway alarm | Metric filter and CloudWatch alarm, construct `AlarmsGateway` | [`src/rhi/guardrails/alarms_gateway.py`](../../src/rhi/guardrails/alarms_gateway.py) | The share of requests that failed for the gateway's own fault |
| Hosts alarms | CloudWatch alarms, stack `Rhi-Hosts` | [`src/rhi/hosts/alarms.py`](../../src/rhi/hosts/alarms.py) | The sweeper's alarm, the oldest host, the vCPUs in use over a day, the hosts API's failures |
| Budget | AWS Budgets monthly cost budget | [`src/rhi/guardrails/budget.py`](../../src/rhi/guardrails/budget.py) | Alerts at percentages of a monthly amount from configuration |
| Cost anomalies | Cost Anomaly Detection monitor and subscription | [`src/rhi/guardrails/anomaly.py`](../../src/rhi/guardrails/anomaly.py) | Sends each anomaly to the alerts topic at once |

## Alarms

Every alarm acts on the alerts topic when it fires, and sends nothing when it clears. A pool's
alarms carry the pool's name in their construct id. Their metrics carry a group's or a pool's name
and nothing that identifies a student. The agent hosts' four alarms
([`src/rhi/hosts/alarms.py`](../../src/rhi/hosts/alarms.py)) read what the sweeper publishes in
the namespace `rhi/hosts`, with no dimension, and Lambda's errors of the hosts API's function, by
its name.

| Alarm | Fires when | Runbook |
| --- | --- | --- |
| `ScalerRunCompleted` | The scaler has published no `RunCompleted` data point for 5 whole minutes. Missing data breaches | [A scaler that does not run](../runbooks/scaler-not-running.md) |
| `SweeperRunCompleted` | The sweeper has published no `RunCompleted` data point for `sweeper_alarm_minutes` (5) whole minutes. Missing data breaches | [A sweeper that does not run](../runbooks/sweeper-not-running.md) |
| `OldestInstanceAge` | In one whole minute, the oldest instance tagged `rhi-host` that is not terminated is older than 29,700 seconds, 8 hours and 15 minutes (`OldestInstanceAgeSeconds`, its maximum). Missing data does not breach | [An emergency drain](../runbooks/hosts-emergency-drain.md) |
| `VcpusInUse` | The hosts' vCPUs in use (`VcpusInUse`), averaged over one period of 24 hours, are above half of `max_vcpus` (48 at the default 96). Missing data does not breach | [Close and drain every host](../runbooks/hosts-close-and-drain.md) |
| `ApiErrors` | The hosts API's function has failed an invocation: Lambda's `Errors` for it, summed over 5 minutes, above 0. A refusal with a cause is an answer, not an error. Missing data does not breach | [A bad deployment](../runbooks/bad-deployment.md) |
| `Running-<pool>` | The pool's group counts instances (`GroupTotalInstances` above 0) with none in service, in each of 20 minutes. It reads Auto Scaling's own metrics, not the scaler's | None of its own: empty the group by hand ([A scaler that does not run](../runbooks/scaler-not-running.md#act), step 2), or [A pool whose launches are suspended](../runbooks/suspended-launches.md) when launches fail |
| `LaunchesSuspended-<pool>` | The scaler has suspended the pool's launches after three abandoned launches | [A pool whose launches are suspended](../runbooks/suspended-launches.md) |
| `OutsideSessions-<pool>` | The pool has been in service longer than `outside_sessions_alarm_hours` while its session is not active (`MinutesInServiceOutsideSessions`) | None of its own: [A session booked, changed and stopped](../runbooks/sessions.md#verify), step 3, then empty the group by hand ([A scaler that does not run](../runbooks/scaler-not-running.md#act), step 2) |
| `Short-<pool>` | The session has had fewer instances in service than it asks for (`InstancesMissing` above 0) in every minute of `capacity_alarm_minutes` | [A session short of capacity](../runbooks/capacity-failure.md) |
| `ErrorRate` | Over `gateway_error_alarm_minutes`, more than `gateway_error_alarm_percent` of requests failed for the gateway's own fault: its own 5xx answers plus the load balancer's 5xx, over the requests | [A bad deployment](../runbooks/bad-deployment.md), when it follows a deployment |
| Budget alert | The month's actual cost passes one of `budget_alert_percentages` of `monthly_budget_usd` | [Park and unpark](../runbooks/park-and-unpark.md), the largest lever |
| Cost anomaly | Cost Anomaly Detection finds an anomaly whose impact is at least `cost_anomaly_threshold_usd` | [Park and unpark](../runbooks/park-and-unpark.md) |

The last two are not CloudWatch alarms: AWS Budgets and Cost Anomaly Detection publish to the same
topic. A pipeline failure does not reach this topic: the pipeline's reporter tells the owner on a
topic of the pipeline stack (see the design's [pipeline](../design/system-design.md#82-pipeline)).

## How it works

### 1. Each part pushes its own metrics

Nothing discovers targets. An instance that exists reports, and one that is gone stops
([design, section 7.1](../design/system-design.md#71-pipeline)).

- **On an instance**, the node collector (OpenTelemetry Collector, contrib distribution) scrapes
  the engine, the lifecycle agent, the DCGM exporter and the host every 15 seconds, and pushes by
  Prometheus remote write, signed with SigV4. It adds the labels the engine lacks: `pool`,
  `instance` (the instance's ID), `instance_type`, `zone`, and `machine`, the SHA-256 digest of the
  instance's ID, which a view shown to students uses instead of the ID.
- **On the gateway**, the sidecar collector scrapes the gateway's metrics on the task's loopback
  address and pushes them the same way. It labels every series with the task's ID, so that the
  counters of two tasks never merge.
- **The scaler** writes its fleet series (`rhi_scaler_*`, by pool) to the workspace itself on every
  run, and publishes four data points to the CloudWatch namespace `rhi/scaler` for the alarms.
- **The agent hosts' three functions** write their series (`rhi_hosts_*`) to the workspace
  themselves, signed with their own credentials: the sweeper on every run, the host issuer after each
  enrolment attempt, the hosts API after an invocation that counted a launch, a refusal or a
  connection. A push that fails is logged and changes nothing else. At the
  end of each completed run the sweeper also publishes three data points to the CloudWatch
  namespace `rhi/hosts` for the alarms: `RunCompleted`, `OldestInstanceAgeSeconds` and
  `VcpusInUse`.
- **AWS's own metrics** stay in CloudWatch: the load balancers', Auto Scaling's group metrics,
  which the pools' groups turn on, and the account's month-to-date charge.

### 2. What the series say

| Source | Series | Labelled by |
| --- | --- | --- |
| Engine | vLLM's names, read through the per-engine table ([`engine_metrics.py`](../../services/common/rhi_common/engine_metrics.py)) | Pool and instance |
| DCGM exporter | `DCGM_FI_DEV_*`, the fields of [`counters.csv`](../../services/engine/dcgm/counters.csv) | Pool, instance and GPU |
| Lifecycle agent | `rhi_lifecycle_*`: seconds per launch stage, the release an instance holds, the KV cache's capacity in tokens | Pool and instance |
| Gateway, per student | `rhi_gateway_student_*`: requests, tokens in, cached and out, errors by cause, generations in flight | Roster alias and pool, in Prometheus only |
| Gateway, experience | `rhi_gateway_time_to_first_token_seconds`, `rhi_gateway_stream_output_tokens_per_second` and others | Pool and wire format, never a student |
| Scaler | Instances requested, asked of AWS, waiting, starting, in service; the session's window; decisions by reason | Pool |
| Agent hosts | `rhi_hosts_*` ([`host_metrics.py`](../../services/common/rhi_common/host_metrics.py)): hosts by size and state, vCPUs in use against the cap, seats, launches, refusals by cause, connections, launch to ready, enrolment, the sweeper's runs | Size, state, cause, outcome or count; `process` on the hosts API's and the host issuer's, one per process; the roster alias on `rhi_hosts_student_hosts` alone, in Prometheus only |

The per-student series exist only in the workspace, which keeps 90 days. CloudWatch metrics cannot
be deleted for 15 months, so nothing that names a student goes there
([design, section 6.6](../design/system-design.md#66-privacy)).

### 3. Logs

The gateway writes one JSON record per request, metadata only (alias, pool, route, tokens, timings,
status, cause), to `/rhi/gateway`. The node collector ships the journal of the instance's own units
to `/rhi/pools/<pool>`, one stream per instance. The scaler, the issuer and Grafana log to their
own groups; so do the hosts' three functions, to `/rhi/hosts/api`, `/rhi/hosts/sweeper` and
`/rhi/hosts/issuer`, and the image's build and test instances, to `/rhi/hosts/image`. The
pipeline's state changes go to `/rhi/pipeline/events` for the deployments
dashboard. An aspect of the stage gives every log group a retention of 90 days, and
`tests/policy/test_retention.py` holds every template to it.

### 4. Grafana

The image is the pinned upstream Grafana OSS with its settings, two data sources and the built
dashboards. It has no login form and no default admin: the load balancer authenticates the one
admin user against Cognito and Grafana trusts the identity header it sets
([access and security](access-and-security.md)). Both data sources sign their requests with the
task's role, which may query the one workspace and read the log groups of the gateway, the scaler,
the issuer, each pool and the pipeline's events, and neither the hosts' groups nor any build log. Grafana keeps no state outside
the task: a new task is the same Grafana.

### 5. Dashboards as code

`rhi_dashboards.build` writes every dashboard at synthesis from the configuration being deployed,
one row per pool, and the pipeline builds them into Grafana's image. `rhi_dashboards.check` holds
each built dashboard to the rules of `rhi_dashboards.rules` (rates per instance, a pool with no
instance shows its state, a percentile with its count, estimates labelled as such).

| Dashboard | Module | For |
| --- | --- | --- |
| Fleet and scaling | [`fleet.py`](../../dashboards/rhi_dashboards/fleet.py) | The four objectives; per pool, what the session requested against what AWS delivered, the wait and its cause, the scaler's decisions; one line per instance with its GPU and engine telemetry |
| GPU health | [`gpu.py`](../../dashboards/rhi_dashboards/gpu.py) | Per GPU pool: memory bandwidth and compute use, memory, temperature, power, energy, Xid errors |
| Inference performance | [`inference.py`](../../dashboards/rhi_dashboards/inference.py) | Per pool, the engine's and the gateway's measures: speed per stream, throughput, time to first token, cache use, beside the values the configuration predicts |
| Students | [`students.py`](../../dashboards/rhi_dashboards/students.py) | Per roster alias: requests, tokens, errors by cause |
| Cost, and Cost per session | [`cost.py`](../../dashboards/rhi_dashboards/cost.py) | GPU-hours and estimated dollars per pool, cost per million output tokens, the month's estimate beside the account's bill |
| Deployments and releases | [`deployments.py`](../../dashboards/rhi_dashboards/deployments.py) | The pipeline's runs and their results; the image digest and model revision each instance serves |
| Hosts | [`hosts.py`](../../dashboards/rhi_dashboards/hosts.py) | The agent hosts: hosts by size and state, vCPUs against the cap, seats, launches and refusals, launch to ready, the sweeper's runs, the oldest instance, a table of each student's hosts by alias, and the NAT gateway's bytes as an upper bound on the hosts' traffic |
| Class live | [`class_live.py`](../../dashboards/rhi_dashboards/class_live.py), with [`class_students.py`](../../dashboards/rhi_dashboards/class_students.py) and [`class_machines.py`](../../dashboards/rhi_dashboards/class_machines.py) | The view the instructor projects during a session: Prometheus only, students by alias and in alphabetical order, machines by their `machine` digest, no student tied to a machine |

### 6. Objectives

[`objectives.py`](../../dashboards/rhi_dashboards/objectives.py) defines them once; the fleet
dashboard shows each against its target. Each is measured only while the pool's session is active.

| Objective | Target | From |
| --- | --- | --- |
| Gateway answers | 99.5% of requests are not a 5xx of the gateway's own fault | Fixed by the design |
| Time to first token | 95th percentile under the target, first and later turns apart | `target_ttft_p95_seconds` |
| Output speed per stream | On the coursework pool, the median and the slowest tenth at their floors or above | `target_stream_median_tokens_per_second`, `target_stream_p10_tokens_per_second` |
| Cached share of input | Above the flag | `cached_share_flag_percent` |

### 7. The cost guardrails

The GPU time a course costs follows from the sessions the instructor books
([design, section 11.3](../design/system-design.md#113-guardrails)). The system keeps to them:

1. **Hard caps.** Each pool's group has a minimum of 0, a maximum equal to the pool's
   `max_instances`, no desired capacity in the template, and no scaling policy or scheduled
   action. [`tests/policy/test_fleet_cap.py`](../../tests/policy/test_fleet_cap.py) holds every
   template to this. `allowed_instance_types` refuses a pool of another type, and the account's
   GPU quota bounds the rest.
2. **Every session ends.** The scaler, the only writer of a group's size, sets a pool with no
   active session to 0. A session ends at its end, or `session_max_hours` after its start or last
   change, whichever comes first, so a forgotten one ends by itself
   ([sessions and the fleet](sessions-and-fleet.md)).
3. **Alarms on spend that serves nobody.** `OutsideSessions-<pool>`, `Running-<pool>` and
   `ScalerRunCompleted`, in the table above.
4. **Agent hosts are bounded apart** ([agent hosts](agent-hosts.md#sizes-and-limits)). They run
   outside sessions, on CPU, and every host's end is at most 8 hours after its launch. The sweeper
   terminates it then; failing the sweeper, the host powers itself off 8 hours and 5 minutes
   after its launch, and powering off terminates it. A student's hosts stay
   within the maximums of each size and the class's within `max_vcpus`, both under ceilings that
   `test_fleet_cap.py` writes (96 vCPUs; 3, 2, 1 and 1 hosts); the account's quota holds whatever
   the functions do. `SweeperRunCompleted`, `OldestInstanceAge` and `VcpusInUse` watch them, and
   `rhi_admin host close --now` ends every host launched before it. Data through the NAT gateway has no ceiling: the
   hosts' egress is open. The Hosts dashboard shows the NAT gateway's bytes, an upper bound on the
   hosts' share, and the budget alert is the only alert on it.
5. **Account-level alerts.** A monthly AWS Budgets budget on actual cost, whose data AWS updates
   about once a day. Cost Anomaly Detection on the account's services, behind
   `cost_anomaly_detection`, because an account holds only one such monitor.
6. **The cost dashboard** shows estimated dollars beside the bill, so the two can be reconciled.

The largest lever is the owner's: `parked` removes everything that costs money at idle
([design, section 11.2](../design/system-design.md#112-what-does-not-scale-to-zero)). A parked
stage keeps the alerts topic, the budget and Cost Anomaly Detection, and holds no fleet, gateway or
hosts alarm, since there is nothing to watch.

## When things go wrong

| What fails | What shows it | What the system does |
| --- | --- | --- |
| Grafana | The dashboards do not load | Nothing else depends on it: the alarms read CloudWatch and metrics keep arriving in the workspace. A deployment whose task cannot start is ended by the circuit breaker, which keeps the running task |
| The gateway's collector | A gap in the gateway's series | It is not essential: the gateway keeps serving and ECS restarts it. `ErrorRate` reads the logs and the load balancer, not Prometheus |
| A node collector | The instance's series and log lines stop | The scaler reads heartbeats and Auto Scaling, never metrics, so the instance keeps serving. The collector refuses to start without the instance's metadata, and resumes the journal where it stopped |
| The scaler's remote write | A gap in the fleet series | The decision is already applied; the run logs a warning |
| A hosts function's remote write | A gap in the hosts' series | The launch, the enrolment or the run is already done; the push logs a fixed sentence |
| The sweeper stops running | `SweeperRunCompleted`; with no completed run there is no age to publish, and `OldestInstanceAge` does not breach on missing data | No other role terminates a host. Each host powers itself off 8 hours and 5 minutes after its launch, and powering off terminates it. Runbook [a sweeper that does not run](../runbooks/sweeper-not-running.md) |
| The sweeper runs and cannot end a host | `OldestInstanceAge`, once an instance tagged `rhi-host` is older than 8 hours and 15 minutes | Runbook [an emergency drain](../runbooks/hosts-emergency-drain.md) |
| The scaler itself, or its CloudWatch publish | `ScalerRunCompleted` | The three alarms on the scaler's data points keep their state; `Running-<pool>` still reads Auto Scaling |
| The gateway, with no task answering | The load balancer's own 5xx | They count in `ErrorRate`'s share, which reaches 100% when no request reaches a target |
| The metrics path after a deployment | The pipeline's verification | It checks that the gateway's and the pool's series reach the workspace ([`tests/smoke/deployed/test_metrics.py`](../../tests/smoke/deployed/test_metrics.py)) |
| The hosts' path after a deployment | The pipeline's verification | Its `host-lifecycle` test, in the run on the mock pool, launches a small host, waits for it to be ready, connects with `rhi host ssh`, calls the mock pool from it with the host's key, and removes it; launches closed, the class at its cap or no capacity skip it with that reason, and a skip with no reason fails the run ([`tests/smoke/deployed/test_hosts.py`](../../tests/smoke/deployed/test_hosts.py)) |
| The alert e-mail | No alert arrives | The subscription works only once the owner confirms it from the e-mail it sends ([owner setup, step 5](../runbooks/owner-setup.md#5-turn-on-billing-alerts)) |

## Where to go next

- [Design, section 7: observability](../design/system-design.md#7-observability), for what is
  collected and why, and [section 11.3](../design/system-design.md#113-guardrails) for the
  guardrails.
- [Runbooks](../runbooks/), for what to do when an alarm fires.
- Agent hosts design: [section 7, observability](../design/agent-hosts.md#7-observability), and
  [section 11.3](../design/agent-hosts.md#113-guardrails) for their guardrails.
- [Request path](request-path.md), [sessions and the fleet](sessions-and-fleet.md),
  [agent hosts](agent-hosts.md) and [access and security](access-and-security.md).
- The code: [`src/rhi/observability/`](../../src/rhi/observability/),
  [`src/rhi/guardrails/`](../../src/rhi/guardrails/),
  [`dashboards/rhi_dashboards/`](../../dashboards/rhi_dashboards/),
  [`services/grafana/`](../../services/grafana/).
