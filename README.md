# research-harness-inference

An inference endpoint on AWS for the students of the
[coding-agent cursus](https://github.com/GuilhemBusset/coding-agent-cursus), which the instructor
provisions by session. Students point their harnesses (Claude Code, Codex CLI, their own SDK
scripts) at one HTTPS endpoint; behind it, GPU machines run only during a session. The instructor
books each session ahead of its class, a number of instances with a start and an end, and stops
it when the class is over: no request starts a machine, and outside a session none runs. The
infrastructure is Python CDK, with uv and ty, deployed only by AWS CodePipeline, in a repository
that is safe to make public.

The repository is built and maintained by a software factory: a backlog of issues goes in,
verified and merged changes come out, and nobody is in the loop during a run.

## Status

**Live.** The endpoint is deployed only by AWS CodePipeline, from `main`, and the instructor books
its sessions.

- The system design is accepted ([ADR 0002](docs/adr/0002-accept-the-system-design.md)) and
  amended by [ADR 0003](docs/adr/0003-sessions-only-and-usage-logged.md).
- The repository is public. `main` takes changes only through pull requests whose `required`
  check is green, and the backlog is published as GitHub issues: one epic per phase of the
  design's rollout, each with its issues as sub-issues. The implement loop runs when the owner
  launches it ([`docs/factory/operating.md`](docs/factory/operating.md)).

## Where to read

| Document | What it is |
| --- | --- |
| [`docs/design/`](docs/design/README.md) | The system design: AWS services, request flow, scaling, access, observability, delivery, cost, risks, and the evidence behind each claim |
| [`docs/adr/0001-software-factory.md`](docs/adr/0001-software-factory.md) | The decision on how the factory works, and what it does not protect against |
| [`docs/factory/`](docs/factory/) | Running the factory: the [green-light checklist](docs/factory/green-light.md) that turns it on, and how to [operate the implement loop](docs/factory/operating.md) |
| [`AGENTS.md`](AGENTS.md) | The working conventions, for people and for every coding agent |
| [`setup/README.md`](setup/README.md) | What a machine needs, and the one-time setup scripts |
| [`backlog/`](backlog/README.md) | How new work is drafted and published as GitHub issues, which are the backlog |

## Layout

```
app.py                      the CDK app: environment-agnostic; loads configuration through one loader
src/rhi/                    constructs: network, pools, gateway, access, observability, pipeline, guardrails
services/                   the services and their images: common, gateway, issuer, scaler, reporter, engine, Grafana
dashboards/                 dashboards as Python
client/                     the rhi CLI: login, token, wait, revoke
admin/                      the admin CLI: roster, keys, sessions, export and erase
models/                     SHA-256 manifests of the model files
spikes/                     spike jobs and their measurement records
tests/                      unit, synth assertions, policy invariants, contract tests, replayed captures, container tests
tools/                      the factory's own tools: implement loop, hygiene scanner, backlog
docs/                       design, ADRs, runbooks, factory, measurements, student guide
backlog/                    the issue format, and drafts waiting to be published as GitHub issues
scripts/                    check.sh (the one gate script), implement.sh, ship.sh, backlog.sh; pipeline/, the scripts the pipeline's steps run
setup/                      one-time setup: git hooks, the GitHub ruleset, the bootstrap
.githooks/                  the local gates: no commit or push to main, a hygiene scan
.github/                    the server-side gates: CI and its required check
```

The whole tree, down to each service and construct, is in the "Repository layout" section (8.1)
of the [system design](docs/design/system-design.md).

## Checking a change

```sh
scripts/check.sh fast   # hygiene scan, syntax, lockfile, ruff, ty
scripts/check.sh all    # the above, every test, the backlog lint, and `cdk synth`
```

It needs `git`, `bash`, Python 3.12 or newer and [uv](https://docs.astral.sh/uv/); see
[`setup/README.md`](setup/README.md). CI runs the same script and no deployment: pull requests
never hold AWS credentials.

## Contributing and security

See [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md). Never put an AWS
account ID, an ARN, a credential, a real domain or a personal e-mail address in a file, an issue
or a pull request: the rules are in [`AGENTS.md`](AGENTS.md#public-repository-hygiene).

## License

[MIT](LICENSE).
