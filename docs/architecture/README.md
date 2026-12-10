# Architecture

This folder describes the system as it is built and deployed: what runs in the AWS account, how
a request, a login, a session and a change move through it, and where each part lives in the code.
It is the map. For the reasons behind each choice, and the evidence for them, follow its links
into the [system design](../design/system-design.md).

![Architecture at a glance: students, the instructor and GitHub on the left; inside AWS, the edge,
the gateway, the internal load balancer and the fleet on the serving path, the key issuer, the
scaler and DynamoDB beneath them, CloudWatch, Grafana and Prometheus for signals, and the
CodePipeline delivery band at the bottom](overview.png)

## The system in one paragraph

Students point their coding-agent harnesses (Claude Code, Codex CLI, their own SDK scripts) at
one HTTPS endpoint. A gateway checks each request's key and the pool's session, then forwards the
request to one open-weight model served by vLLM on GPU instances, and streams the answer back.
GPU instances exist only while a session the instructor booked is active: no request starts a
machine, and outside a session none runs. Everything else is small and always on. The whole
account is described by a Python CDK app in this repository and is changed only by AWS
CodePipeline, after a pull request merges to `main`.

## The four flows

The numbers match the badges in the picture.

1. **Requests.** A harness sends an Anthropic Messages, OpenAI chat completions or Responses
   request with its API key. The public load balancer terminates TLS behind WAF and sends `/v1`
   to the gateway. The gateway finds the student by the key's hash, picks the pool from the
   request's `model`, checks that the pool has an active session and an instance in service,
   takes a concurrency slot, validates and rewrites the body, and forwards it through the
   internal load balancer, which only knows four POST routes per pool and keeps a student on the
   same instance. Tokens stream back through the gateway, which logs and counts them per student
   but charges nothing. [Request path](request-path.md).
2. **Log in.** `rhi login` starts GitHub's device flow, and the student confirms a short code in
   the browser. The CLI hands the device code to the key issuer at `/auth/login`, which redeems
   it with GitHub, checks the roster, stores only the new key's hash and returns the key once.
   `rhi` keeps the key in the keychain and gives it to the harness when asked (`rhi token`).
   [Access and security](access-and-security.md).
3. **Book a session.** The instructor runs `rhi_admin session start`: a number of instances on a
   pool, until an end time. That writes one session record in DynamoDB. The scaler, a Lambda run
   every minute and after each session command, is the only writer of pool size: it sets the Auto
   Scaling group's desired capacity from the record, and back to zero at the end. Each instance
   boots, streams its pinned weights from S3, passes the engine contract check and enters service.
   [Sessions and the fleet](sessions-and-fleet.md).
4. **Merge to main.** Work arrives as GitHub issues, is built by the implement loop and lands as
   a pull request whose `required` check is green. The merge starts CodePipeline: mirror the
   pinned images, synthesize with cdk-nag, publish assets, copy weights, hold while any session
   is active, deploy the seven stacks in order, then verify against the live endpoint. A reporter
   posts `deploy/<stage>` and `verify/<stage>` back as commit statuses.
   [Design, section 8](../design/system-design.md#8-delivery).

Signals run beside all four: the gateway, the instances and the scaler send metrics to Managed
Prometheus, which Grafana shows; CloudWatch alarms, an AWS budget and cost anomaly detection
alert the instructor through SNS. [Observability and guardrails](observability-and-guardrails.md).

## What runs where

The CDK app (`app.py`) builds one pipeline stack and one stage, `Rhi`, of seven stacks. The
pipeline deploys them in the order below; each later stack may use what an earlier one exports.

| Stack | What it holds | Constructs | Runtime code |
| --- | --- | --- | --- |
| `Rhi-Network` | VPC with public and private subnets, one NAT gateway, an S3 gateway endpoint; the public Application Load Balancer (HTTPS) with its ACM certificate, Route 53 record, WAF web ACL and access logs | [`src/rhi/network/`](../../src/rhi/network/) | none |
| `Rhi-Access` | The key issuer (Lambda behind the public load balancer); the roster, keys and usage tables; the Cognito user pool that guards Grafana | [`src/rhi/access/`](../../src/rhi/access/) | [`services/issuer/`](../../services/issuer/) |
| `Rhi-Observability` | The Managed Prometheus workspace; Grafana OSS on ECS Fargate behind Cognito sign-in | [`src/rhi/observability/`](../../src/rhi/observability/) | [`services/grafana/`](../../services/grafana/), [`dashboards/`](../../dashboards/) |
| `Rhi-Pools` | Per pool: an Auto Scaling group, its launch template, lifecycle hooks, release parameter and bearer secret. Shared: the internal load balancer, the model-store bucket, the scaler (Lambda and its one-minute schedule), the pool-state and heartbeats tables, the engine contract document | [`src/rhi/pools/`](../../src/rhi/pools/) | [`services/scaler/`](../../services/scaler/), [`services/engine/`](../../services/engine/) |
| `Rhi-Gateway` | The gateway on ECS Fargate, with an OpenTelemetry collector beside it | [`src/rhi/gateway/`](../../src/rhi/gateway/) | [`services/gateway/`](../../services/gateway/) |
| `Rhi-Guardrails` | CloudWatch alarms on the fleet, the scaler and the gateway; the SNS alert topic; the AWS budget; cost anomaly detection | [`src/rhi/guardrails/`](../../src/rhi/guardrails/) | none |
| `Rhi-Hosts` | The agent hosts' seats: two security groups of the VPC, each admitting only itself, with nothing in them yet. The last stack the pipeline deploys | [`src/rhi/hosts/`](../../src/rhi/hosts/) | none |
| `RhiPipeline` | CodePipeline, its CodeBuild steps, the ECR mirror of upstream images, the reporter of commit statuses | [`src/rhi/pipeline/`](../../src/rhi/pipeline/) | [`scripts/pipeline/`](../../scripts/pipeline/), [`services/reporter/`](../../services/reporter/) |

Code shared by the services is in [`services/common/`](../../services/common/). The stacks name
no account and no region and look nothing up: real values (the domain, the pools, the limits)
are read from SSM under `/rhi/config/` when the pipeline runs, and secrets live in Secrets
Manager. See [keeping the repository public-safe](../design/system-design.md#10-keeping-the-repository-public-safe).

## The pools

A pool is one model on one kind of instance, with its own Auto Scaling group, routes and release.

| Pool | Instances | Engine | Used for |
| --- | --- | --- | --- |
| `coursework` | `g7e.2xlarge` GPU | vLLM serving Qwen3.8 27B (NVFP4), weights pinned to a revision | The students' sessions |
| `mock` | `t4g.small` | The mock engine in [`services/engine/mock/`](../../services/engine/mock/), same contract | The pipeline's verification and tests, without a GPU |

Both pools sit at zero instances outside sessions. Each has a hard cap on its size in the
configuration.

## The tools people use

| Who | Tool | Code | Guide |
| --- | --- | --- | --- |
| Students | `rhi`: `login`, `token`, `wait`, `revoke`, `status` | [`client/`](../../client/) | [Student guide](../student-guide.md) |
| Instructor | `rhi_admin`: `roster`, `key`, `session`, `pool`, `privacy` | [`admin/`](../../admin/) | [Sessions runbook](../runbooks/sessions.md) |
| Instructor | Grafana dashboards, defined as Python | [`dashboards/`](../../dashboards/) | [Observability and guardrails](observability-and-guardrails.md) |
| Owner | The implement loop, `scripts/check.sh`, the backlog | [`tools/`](../../tools/), [`scripts/`](../../scripts/) | [Operating the factory](../factory/operating.md) |

## Pages in this folder

| Page | Read it to learn |
| --- | --- |
| [Request path](request-path.md) | How a request travels from a harness to the engine and back, and every answer a client can get on the way |
| [Sessions and the fleet](sessions-and-fleet.md) | How a booked session becomes running GPU instances, what an instance does at boot, and how it drains at the end |
| [Access and security](access-and-security.md) | How students, the instructor and each service are authorised, and the network and IAM boundary around the fleet |
| [Observability and guardrails](observability-and-guardrails.md) | What is measured, where it is shown, which alarms fire, and what caps the cost |

## Updating the picture

[`overview.png`](overview.png) is rendered from [`overview.svg`](overview.svg), which is the source
to edit. Keep it high level: a box per component a newcomer must know, and the four flows. Render
it with any headless Chromium at twice its size, from the repository's root:

```sh
chromium --headless --hide-scrollbars --force-device-scale-factor=2 --window-size=1530,970 \
  --screenshot=docs/architecture/overview.png docs/architecture/overview.svg
```

The service icons are the official
[AWS Architecture Icons](https://aws.amazon.com/architecture/icons/), which AWS lets its customers
use in architecture diagrams. They are not covered by this repository's licence. Each icon is a
`<symbol>` in the SVG's `<defs>`, copied from the 48-pixel SVG of AWS's asset package with only
its title and IDs removed; a box places one with `<use href="#lambda" .../>`. To add a service,
copy its icon the same way; never redraw, recolour or crop one.

Both files are public: they name components and instance types, never an account, a region, a
host or a resource ID. `scripts/check.sh hygiene` reads them like any other file.
