# research-harness-inference

A private inference endpoint on AWS for the students of the
[coding-agent cursus](https://github.com/GuilhemBusset/coding-agent-cursus). Students point their
coding-agent harnesses (Claude Code, Codex CLI, OpenCode, Pi, their own SDK scripts) at one HTTPS
address and get an open-weight model, served by vLLM on GPU machines that the course runs itself.
The GPUs run only during class sessions the instructor books ahead: no request starts a machine,
and outside a session none runs. A student can also launch an agent host: a CPU machine on AWS,
reached with SSH, with the harnesses installed and pointed at the endpoint, whose end is at most
eight hours after its launch.

The repository holds all of it as code: the AWS infrastructure (Python CDK, with uv and ty), the
services that run on it, the students' and the instructor's command-line tools, the dashboards,
and the factory that builds and changes it. It is public, and it is deployed only by AWS
CodePipeline, from `main`.

![Architecture at a glance](docs/architecture/overview.png)

## How it works

1. **A student logs in once.** `rhi login` signs in with GitHub (device flow). If the student is
   on the course roster, the endpoint's key issuer returns an API key, which `rhi` keeps in the
   keychain and wires into the harness.
2. **The instructor books a session.** `rhi_admin session start` asks for a number of GPU
   instances until an end time. A scaler that runs every minute turns that booking into running
   instances, and sets the pool back to zero when the session ends.
3. **Requests flow through a gateway.** Each request (Anthropic Messages, OpenAI chat completions
   or Responses) passes WAF and the public load balancer to a gateway, which checks the key and
   the session, validates the request, routes it to an instance over a private load balancer, and
   streams the tokens back while counting them.
4. **A student launches an agent host.** `rhi host up` asks the hosts API for a host of one of
   four sizes, within the student's maximums and the class's cap. It boots from a baked image into
   the student's own seat, with no public address, receives an inference key of its own, and is at
   a prompt in about half a minute. `rhi host ssh` connects through Session Manager; a sweeper
   that runs every minute ends each host at its end, one hour after launch by default and eight at
   most.
5. **Changes arrive through the pipeline.** A change is a pull request with a green `required`
   check. Its merge to `main` starts CodePipeline, which builds, waits until no session is active,
   deploys, verifies the live endpoint, and posts the result back as commit statuses.

Metrics go to Managed Prometheus and Grafana; CloudWatch alarms, a budget and cost anomaly
detection alert the instructor. The [architecture folder](docs/architecture/README.md) explains
each flow, the stacks, the pools and where everything lives in the code.

## How it is built

The repository is built and maintained by a software factory: a backlog of GitHub issues goes in,
verified and merged changes come out, and nobody is in the loop during a run. An implement loop
plans and builds each issue in a sandbox that holds no AWS credentials, a second model examines
and certifies the exact commit, and an issue closes only with evidence
([ADR 0001](docs/adr/0001-software-factory.md), [operating the loop](docs/factory/operating.md)).

Every change, from the factory or from a person, reaches `main` through a pull request whose
`required` check is green, enforced by a GitHub ruleset. The rules every contributor and agent
follows are in [`AGENTS.md`](AGENTS.md).

## Status

**Live.** The endpoint is deployed by CodePipeline from `main`, and the instructor books its
sessions. The system design is accepted
([ADR 0002](docs/adr/0002-accept-the-system-design.md)) and amended by
[ADR 0003](docs/adr/0003-sessions-only-and-usage-logged.md) and by
[ADR 0004](docs/adr/0004-agent-hosts.md), which accepts the design of one more subsystem, the
agent hosts: machines a student launches to run coding agents. The hosts are built and deployed
by the same pipeline, and a deployment's verification launches one whenever the stage is
not parked, launches are open to the canary and capacity allows, and records the reason when
not; the instructor
opens launches to students with `rhi_admin host open`, and the first class with hosts is the
design's phase H3. The backlog is published as GitHub issues: one epic per phase, each with its issues as sub-issues.

## Where to read

| Document | What it is |
| --- | --- |
| [`docs/architecture/`](docs/architecture/README.md) | The architecture as built and deployed: the picture, the five flows, the stacks, and one page per subsystem |
| [`docs/design/`](docs/design/README.md) | The system design: the reasons behind each choice, scaling, access, observability, delivery, cost, risks, and the evidence behind each claim |
| [`docs/student-guide.md`](docs/student-guide.md) | For students: install `rhi`, log in, point a harness at the endpoint, launch an agent host, read an error |
| [`docs/runbooks/`](docs/runbooks/) | For the instructor and the owner: sessions, agent hosts, capacity failures, leaked keys, bad deployments, the course's end |
| [`docs/adr/`](docs/adr/) | The decisions: the software factory, the accepted design, sessions only, the agent hosts ([ADR 0004](docs/adr/0004-agent-hosts.md)) |
| [`docs/factory/`](docs/factory/) | Running the factory: the [green-light checklist](docs/factory/green-light.md) and how to [operate the implement loop](docs/factory/operating.md) |
| [`AGENTS.md`](AGENTS.md) | The working conventions, for people and for every coding agent |
| [`setup/README.md`](setup/README.md) | What a machine needs, and the one-time setup scripts |
| [`backlog/`](backlog/README.md) | How new work is drafted and published as GitHub issues, which are the backlog |

## Checking a change

```sh
scripts/check.sh fast              # hygiene scan, shell and JSON syntax, the lock, ruff, ty
scripts/check.sh all               # fast, then every test, the engine tests, the skill pairs,
                                   # the backlog lint, the ship test and `cdk synth`
scripts/check.sh <step>            # one step: lint, types, tests, synth, ...
scripts/check.sh container-tests   # the tests that start a container; CI runs them
```

`fast` needs `git`, `bash`, Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). `all` also
needs Node 22 or 24 with npm, for `cdk synth` and the synthesis tests; the first run installs the
pinned CDK CLI into `node_modules/`. See [`setup/README.md`](setup/README.md). CI runs the same
script and no deployment: pull requests never hold AWS credentials.

## Contributing and security

See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md). Never put an AWS
account ID, an ARN, a credential, a real domain or a personal e-mail address in a file, an issue
or a pull request: the rules are in [`AGENTS.md`](AGENTS.md#public-repository-hygiene).

## License

[MIT](LICENSE). The AWS service icons in the architecture picture are
[AWS Architecture Icons](https://aws.amazon.com/architecture/icons/), used as AWS permits for
architecture diagrams, and are not covered by this licence.
