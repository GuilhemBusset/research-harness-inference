# Repository setup

What a machine needs to work in this repository, and the one-time scripts that switch its gates
on. Run every command from the repository root.

**The owner runs these scripts, at the steps of [`docs/factory/green-light.md`](../docs/factory/green-light.md)
that call them.** No agent runs them.

## Prerequisites

| For | Needed | Notes |
| --- | --- | --- |
| Any change | `git`, `bash`, Python 3.12 or newer as `python3` | The hygiene scanner and the hooks are standard-library Python and Bash |
| `scripts/check.sh fast` and `all` | [uv](https://docs.astral.sh/uv/) | CI pins uv 0.11.28 (`.github/workflows/ci.yml`). uv fetches the Python in `.python-version`, and Python 3.12 for the engine tests |
| `scripts/check.sh all` | `ssh-keygen`, of OpenSSH's client | `tests/unit/hosts/test_image_test_script.py` makes the SSH host keys of a stand-in instance with it, as the image's test reads them with it; CI's runners have it |
| The implement loop | The GitHub CLI (`gh`) logged in, the Claude Code and Codex CLIs both logged in, bubblewrap (`bwrap`) | See [`docs/factory/operating.md`](../docs/factory/operating.md); `scripts/implement.sh doctor` checks all of it |
| `setup/apply-ruleset.sh` | `gh` logged in as a repository admin, `jq` | Once per repository |
| `cdk synth` and the synthesis tests | Node.js 24 with npm, as `node` on the `PATH` | The version [`.node-version`](../.node-version) names; Node 22 works too, and the CDK supports no other. See [Node and the CDK CLI](#node-and-the-cdk-cli) |
| `scripts/check.sh container-tests` | A container runtime that answers `docker info` | Only for the tests under `tests/container/`, which CI runs. `fast` and `all` do not need it |
| The evaluation's trial image | The same container runtime, and `uv` | Only on the host an operator runs trials from. See [The evaluation's trial image](#the-evaluations-trial-image) |
| The provider trials' doctor (`python -m tools.provider_trials`) | Ubuntu under WSL2 with systemd running and the clock synchronised, `git`, and uv 0.11.28, all for a dedicated operator user | Only on the owner's host that runs provider trials. No container runtime, GPU, provider CLI or administrator login. See [The provider trials' host](#the-provider-trials-host) |
| `setup/owner-setup.sh` | The AWS CLI with the owner's credentials, `gh` logged in as a repository admin, `uv`, and the CDK CLI for its bootstrap step | The owner's one-time steps. Its `--dry-run` needs `uv` alone |
| Spikes S12 to S16, which the owner runs by hand | AWS's Session Manager plugin, `session-manager-plugin`, at 1.2.764.0 or later; an OpenSSH client, `ssh` and `ssh-keygen`, at 8.5 or later for spike S14; the owner's own AWS credentials and a region, which the SDK takes from the environment; `uv` | On the owner's machine, or the host that runs the spikes, against the fixture the pipeline deployed. On Linux x86-64, `setup/install-session-manager-plugin.sh` installs the plugin for the current user, without sudo. 1.2.764.0 is the oldest plugin AWS supports (`docs/design/evidence.md`, E37). [`spikes/hosts_fixture.py`](../spikes/hosts_fixture.py) refuses to start without the two programs, and run alone, `uv run --locked python spikes/hosts_fixture.py`, it checks the machine and the fixture: it launches one small host, enrols it, connects to it once with `ssh` through the plugin, and terminates it. The key pairs and the known-hosts files it makes are in one temporary folder of the system's, readable by the owner alone, which it removes when it ends. Spike S14 alone needs OpenSSH 8.5 or later, the first whose `ssh` takes the keys it knows from a command (`KnownHostsCommand`): its logins give a host's SSH public host key to `ssh` so, and write it to no file, and it launches nothing with an `ssh` that does not know that option. S13's script, [`spikes/s13_hand_off.py`](../spikes/s13_hand_off.py), whose run `linux` also copies files with `scp`, of the same OpenSSH client, and writes 1 GiB to that temporary folder for one of them, also checks once, when a run starts and before its first session, that the plugin has no logging configuration, a `seelog.xml` beside the `seelog.xml.template` of its install folder, `/usr/local/sessionmanagerplugin`: with one, the plugin's log could hold the address of each session, and the script starts no session and asks the owner to move the file aside. An install of AWS's makes no such file. The script does not look again during the run: the machine is the owner's. S12's script, [`spikes/s12_launch_to_prompt.py`](../spikes/s12_launch_to_prompt.py), makes the same one look, with S13's check, before its first launch, and with such a file it launches nothing and says the same. S13's client run is the one thing here that runs on macOS and on Windows, with the same four programs under the names each system gives them ([`docs/measurements/s13.md`](../docs/measurements/s13.md)); on Windows the plugin's logging configuration is looked for in `Amazon\SessionManagerPlugin` under `%ProgramFiles%` and beside the plugin, and the record writer, [`spikes/hosts_record.py`](../spikes/hosts_record.py), which cannot lock a folder there, makes and leaves one empty file in the system's temporary folder, named `rhi-records-` and a digest of the path of the records' folder, with the suffix `.lock`, and holds a lock on it while it writes |

No AWS credentials are needed for anything else in this repository, and none should be reachable
from the shell an agent runs in. Deployment is CodePipeline's. No agent runs the spikes that need
the owner's credentials.

## Python environment

```sh
uv sync --locked
```

Creates `.venv/` (ignored by git) with the packages locked in [`uv.lock`](../uv.lock), at the exact
versions in [`pyproject.toml`](../pyproject.toml): the CDK libraries the app runs on (aws-cdk-lib,
constructs and cdk-nag), boto3 (the AWS SDK, with which the app reads its configuration from SSM and
writes it there), the Grafana Foundation SDK (with which the dashboards are written), the tools
(pytest, pytest-xdist, PyYAML, Ruff, ty, moto and cfn-lint), the libraries the services import and
the ones the spikes import (the HiGHS solver among them). `scripts/check.sh` does this itself.
Remove it with `rm -rf .venv`.

The services' libraries are in dependency groups, one per service and named after it, listed in
the [installation inventory](#installation-inventory); the group `spikes` holds what the validation
spikes under `spikes/` import. The dev group, which `uv sync` installs, includes every one of
them, so the tests and ty see every library. A library a service imports goes into that service's
group, at one exact version, the same in every group that names it.

A deployed service never gets the dev group. [`src/rhi/packaging.py`](../src/rhi/packaging.py)
gives it its own group and nothing more, at the versions in `uv.lock`:

- a Lambda function's bundle holds `rhi_common`, the service's package and the group's libraries,
  which uv installs as wheels for the Lambda runtime's Python and architecture. This happens at
  `cdk synth`, on the machine that synthesizes, with no container: uv downloads the wheels from
  the package index into its cache, as `uv sync` does, and installs them into the bundle under
  `cdk.out/` (ignored by git). The synthesis tests skip it and download nothing;
- a container image's build context holds `rhi_common`, the service's package, its Dockerfile and
  a requirements file, exported from `uv.lock` for the group with every hash, which the Dockerfile
  installs when the pipeline builds the image.

## Node and the CDK CLI

```sh
npm ci --ignore-scripts
```

Creates `node_modules/` (ignored by git) with the CDK CLI, the only dependency of
[`package.json`](../package.json), at the exact version in
[`package-lock.json`](../package-lock.json). `scripts/check.sh synth` does this itself, and runs
the CLI as `node_modules/.bin/cdk`. Never install or run a global `cdk`. Remove it with
`rm -rf node_modules`.

Two things run on Node: the CDK CLI, and the synthesis tests, because aws-cdk-lib works through
jsii, which starts the `node` it finds on the `PATH`. The CDK supports Node 22 and 24. The
repository says which Node it expects in two places and enforces neither:

- [`.node-version`](../.node-version) names Node 24, for version managers;
- `package.json` declares the engines Node 22 or 24. npm prints a warning when another Node runs
  it, and still installs.

Nothing here installs Node. Get Node 24 from a version manager, which then selects it in this
repository from `.node-version`:

| Version manager | How it picks up `.node-version` |
| --- | --- |
| [mise](https://mise.jdx.dev/) | Only once idiomatic version files are on for Node: `mise settings add idiomatic_version_file_enable_tools node`. Then `mise install` installs the newest Node 24 |
| [fnm](https://github.com/Schniz/fnm) | `fnm install`, then `fnm use`, both with no argument; or on every `cd` when the shell is set up with `fnm env --use-on-cd` |
| [nodenv](https://github.com/nodenv/nodenv) | Reads the file, and looks for an installed version of exactly that name: `24` resolves once an alias of that name exists, which the nodenv-aliases plugin creates |
| `actions/setup-node` | Its `node-version-file` input, given `.node-version` |

A version manager changes the `node` of a shell it is active in. The implement loop's sandbox finds
`node` on the `PATH` of the host that runs it, so making Node 24 the default there is the owner's
step.

## The evaluation's trial image

A trial of the evaluation ([`docs/design/agent-session-evaluation.md`](../docs/design/agent-session-evaluation.md),
"Course quality and the grader") runs a student harness in a container of one image, which holds
the five harnesses and the solver at the repository's pins. Its recipe is the committed files of
[`tools/evaluate/image/`](../tools/evaluate/image/__init__.py). On a host with a container
runtime, prepare and verify it with:

```sh
uv run --locked python tools/evaluate/image
```

The command needs nothing prepared beforehand, and each container test calls the same function
(`evaluate.image.prepare`). It:

1. checks `inventory.json` against the recipe's files and against the pins of
   `spikes/harnesses.py` and of the group `spikes`, and stops on any difference;
2. reuses the local image that carries the recipe's digest as a label, or else runs `docker build`
   on the folder. The build fetches the two base images by their digests, the npm packages of
   `package-lock.json` by their integrity hashes and the wheels of `requirements.txt` by theirs,
   and resolves no version;
3. verifies that image in containers with no network: `claude`, `codex`, `opencode`, `pi` and
   `node` print their pinned versions, the two SDKs and highspy are the locked ones, and HiGHS
   solves a small model to its known optimum;
4. writes the local inventory, `tools/evaluate/image/inventory.local.json` (ignored by git;
   `--record` names another file): the committed inventory plus `image`, the reference the image
   is tagged with and the ID the container runtime reports for it.

It prints `built` or `reused` with the image's reference, its ID and the versions, and exits 0
only when every step passed. The recipe's digest says what the image was asked to be, and finds
it again; the image's identity is the runtime's ID, which differs between two builds of one
recipe, so that ID is what a run records. `--name` builds under another name.

Where things are installed:

| What | Where |
| --- | --- |
| The image | The local store of the container runtime, as `rhi-evaluate-trial:<the first 16 digits of the recipe's digest>`. Remove it with `docker image rm`. Nothing is installed on the host, in the working tree or in the home directory; the one file written is the local inventory |
| Claude Code, Codex, OpenCode and Pi, with every package they bring | In the image, under `/opt/harnesses/node_modules`, installed by `npm ci` from `package-lock.json`. Their commands are in `/opt/harnesses/node_modules/.bin`, which is on the image's `PATH` |
| Node | In the image, `/usr/local/bin/node`, copied from the official Node image at the version `spikes/harnesses.py` pins. npm is not in the image |
| The OpenAI and Anthropic SDKs (the SDK tool loop), highspy and what they need | In the image's Python, under `/usr/local/lib/python3.13/site-packages`, installed by pip from `requirements.txt` with every hash checked |
| The trial's user | `65534:65534`, with `HOME=/trial/home` and the working folder `/trial/work`, the two folders it can write |

A bump is one change of the pins, the locks and the inventory. After changing a pin in
`spikes/harnesses.py` (and `package.json` with it), in the group `spikes` (with `uv lock`), or a
base image in the `Dockerfile`:

```sh
(cd tools/evaluate/image && npm install --package-lock-only --ignore-scripts --no-audit --no-fund)
uv run --locked python tools/evaluate/image --refresh
uv run --locked pytest tools/evaluate/tests/test_image.py
```

The first command rewrites `package-lock.json` from the npm registry and installs nothing. A package
whose install script must run is named in `allowScripts` of `tools/evaluate/image/package.json`, at
its version, and npm runs no other: the scripts that put the native binary of Claude Code and of
OpenCode in place. After a bump of one of the two, change its entry there too. The second rewrites
`requirements.txt` from `uv.lock`, with no network, and `inventory.json` from the recipe. The test
then checks the recipe, the locks and the inventory against the pins.
`tests/container/test_evaluate_image.py` builds the image and runs it; CI's job `container-tests`
runs that test.

## The provider trials' host

The provider trials ([`docs/design/external-coursework-gpus.md`](../docs/design/external-coursework-gpus.md),
sections 5 to 7) run from the owner's Ubuntu host under WSL2. They run as one dedicated operator,
never as an agent. [`docs/runbooks/provider-trials.md`](../docs/runbooks/provider-trials.md) walks
through each step. This section lists what that host installs, and where.

**Prerequisites, locked.** WSL 2 with a distribution of Ubuntu, systemd on (`[boot] systemd = true`
in `/etc/wsl.conf`), the clock synchronised, `git`, `ca-certificates`, `curl`, and uv at the
version CI pins (0.11.28). The project's Python and packages come from `uv sync --locked`, at the
versions and hashes in `uv.lock`. The doctor uses only the standard library. The Nebius probe
uses Nebius's Python SDK, `nebius` 0.6.54 in the dev group, with what it brings (gRPC,
`cryptography`, `aiohttp`, `portalocker` and others, all in the lock), installed by the same
`uv sync --locked` into the checkout's `.venv/`: Nebius's API is gRPC only. No provider's CLI is
installed, globally or otherwise, and no step needs a general administrator login. The owner's
`sudo` creates the operator, once. The checkout's tools need no container runtime and no GPU.

**Isolation.** File modes keep apart different users, not two processes of one user. So the
isolation is a separate Linux user:

- The operator is its own user (`rhi-trials`): no password, no `sudo`, and a home that is 0700.
  The owner reaches it only with `sudo -iu rhi-trials` from the owner's own account, and `sudo`
  asks for the password.
- Agents run as another user. That user has no password-free `sudo`, and is given no shell,
  terminal or socket of the operator's process.
- The operator's checkout is its own clone of a reviewed commit, detached, and writable by
  nobody else (`chmod -R go-w`). Agents work in clones of their own. The doctor refuses a
  checkout that another user owns or may write, or that has local changes.
- Profiles, state and credentials are 0600 files in 0700 folders under the operator's home, on
  the distribution's Linux file system. None is in the checkout, another git work tree or a
  Windows mount (`/mnt`); the doctor refuses each of these.
- Windows interoperability is off in the distribution (`[interop] enabled = false`). With it on,
  any process could start `wsl.exe -u root`. The Windows account that runs WSL is trusted: only
  the owner signs in to it.

**Installation.** As the owner: `sudo apt-get install git ca-certificates curl`, the two
`/etc/wsl.conf` settings, then `sudo useradd --create-home --user-group rhi-trials`. As the
operator: uv's installer for 0.11.28, into `~/.local/bin`; the clone into
`~/research-harness-inference`; `uv sync --locked`, which installs into that checkout's `.venv/`
and uv's cache in `~/.cache/uv`. The setup fetches from the network: Ubuntu's mirrors,
`astral.sh`, GitHub, and PyPI. The doctor itself runs offline.

| What | Where |
| --- | --- |
| uv | `~/.local/bin/uv` of the operator, from Astral's installer for 0.11.28 |
| The checkout and its environment | `~/research-harness-inference` of the operator, and its `.venv/` |
| The profiles, one per provider | `~/.config/rhi-provider-trials/<provider>.toml` of the operator, 0600, from `tools/provider_trials/example.toml` |
| A credential file a profile references | Beside the profiles, 0600. Its path is in the profile; its content is never in a profile, an argument or a command's output |
| The state: private run evidence and cleanup records | `~/.local/state/rhi-provider-trials/` of the operator (`XDG_STATE_HOME`), 0700 |

**Removal.** Remove the state folder only after every trial's cleanup is confirmed at its
provider: the folder is the trial's own record of what it created. Its runbook says how to
confirm it. In order, as the operator, remove the checkout (with its `.venv/`), uv's cache
(`uv cache clean`) and uv (`~/.local/bin/uv` and `~/.local/bin/uvx`). Then remove the profiles and
credential files, after revoking each credential at its provider. Then the owner removes the user
with `sudo userdel --remove rhi-trials`, which deletes its home and anything left in it. The two
`/etc/wsl.conf` settings may stay.

## `git-hooks.sh`: activate the git hooks (every clone, after the green light)

```sh
bash setup/git-hooks.sh
```

Sets the clone's `core.hooksPath` to `.githooks/`. From then on:

- `pre-commit` refuses a commit on `main` or `master` (the first commit of a new repository
  excepted) and scans the staged change with [`tools/hygiene/scan.py`](../tools/hygiene/README.md);
- `pre-push` refuses a push to `main` or `master` and scans the tree at the tip of every pushed
  branch.

It is safe to repeat, changes nothing but this clone's `.git/config`, and is undone with
`git config --unset core.hooksPath`. Run it yourself, once per clone; agents do not activate it.
The hooks then run for everyone who commits in the clone, including the implement loop, which is
why `.githooks/` is a protected path.

What the hooks are not: a guarantee. `core.hooksPath` is relative, so each work tree runs the
hooks, the scanner and the `hygiene.toml` of its own checkout, as they are on disk: a work tree
checked out at a commit without `.githooks/` runs none, and an uncommitted edit to the scanner
applies at once. `git commit --no-verify` skips them, and so do `git merge`, `git cherry-pick`
and `git am`, which never run `pre-commit`. `pre-push` reads the tip of a branch, not the commits
below it. CI runs the committed scanner on a clean machine, over the tree (job `hygiene`) and
over the history (job `history`), both part of `required`: that is the check that counts.

## `apply-ruleset.sh`: apply the GitHub ruleset (once per repository, after the green light)

```sh
bash setup/apply-ruleset.sh
```

Creates or updates, matched by name, the ruleset defined in
[`pr-only-main.json`](pr-only-main.json) on the repository `gh` resolves from the `origin`
remote:

- every change to the default branch goes through a pull request;
- the `required` status check, reported by GitHub Actions (`.github/workflows/ci.yml`), must be
  green on the head that is merged;
- a pull request's branch must hold the default branch's head before it merges, so `required` ran
  on the tree that lands; `scripts/ship.sh` brings a branch up to date;
- no approving review by a person is required: the examiner, the invariants of `tests/policy/`
  and `required` guard the protected paths (ADR 0001, amendment 17);
- no force-push, no deletion;
- an empty bypass list: the rule binds the owner and the factory alike.

A ruleset is server state of one repository. A clone, a fork or a copy does not carry it, which
is why the definition is checked in and why `.github/workflows/pr-only.yml` audits `main` after
the fact. Re-running the script updates the ruleset in place; it fails if the ruleset cannot be
applied. On a personal account without a paid plan, GitHub enforces rulesets on public
repositories only: the green-light checklist says how to check that the rule really binds.

## `owner-setup.sh`: the owner's one-time steps in the AWS account

```sh
setup/owner-setup.sh --dry-run
```

Walks through what only the owner can do, once (system design, section 8.6): the GPU quotas, the
domain, the GitHub Apps, the configuration in SSM, billing alerts, the bootstrap, the GitHub
connection, the repository's settings and the roster.
[`docs/runbooks/owner-setup.md`](../docs/runbooks/owner-setup.md) describes each step and how to
check it. The owner runs it, with their own credentials, from a shell no agent runs in.

It asks before each command it runs, and `--dry-run` prints every step and every command and
calls neither AWS nor GitHub. One step runs on its own with `--step <name>`: the configuration
step, `--step configuration --config <file>`, is also how the configuration is changed later.
The Apps step, `--step apps --reporter-key <file>`, reads each GitHub App back with `gh` and
stores the status reporter's credentials in the Secrets Manager secret the reporter reads.
The values step, `--step values --config <file>`, adds the configuration's private values to the
hygiene scanner's list of local values (`tools/hygiene/README.md`, "Values only the owner knows").

It installs nothing and writes nothing to the working tree. Python keeps no bytecode, and uv's
project environment and the CDK's output go to a temporary folder, under `TMPDIR`, that is removed
when the script ends: it needs no `uv sync` first, and leaves no `.venv` and no `cdk.out`.

## Installation inventory

| Component | Source and destination |
| --- | --- |
| `git`, `bash`, `python3`, `uv`, `gh`, `jq`, the agent CLIs, bubblewrap | Installed by the contributor; nothing in this repository installs or changes a global tool |
| Python tools (pytest, pytest-xdist, Ruff, ty, moto with its DynamoDB extra, and cfn-lint, which lints the synthesized templates and the templates under `setup/` in `tests/synth/test_cfn_lint.py`) and PyYAML, the parser of the test that reads CI's workflow | The dev group. Exact versions and hashes in `uv.lock`; installed by `uv sync --locked` into `.venv/` |
| CDK libraries (aws-cdk-lib, constructs, cdk-nag) | Exact versions and hashes in `uv.lock`; installed by `uv sync --locked` into `.venv/`, the project environment |
| boto3, the AWS SDK, for the app itself | In the project's dependencies for the ssm source and the writer of `src/rhi/config.py` (and the owner's walkthrough, `setup/owner-setup.sh`) only, at the version the service groups carry. With its `crt` extra, which brings botocore's `crt` extra and through it awscrt, the AWS Common Runtime: a compiled wheel the SDK needs to use a profile signed in with `aws login`. The service groups carry boto3 without the extra, so no bundle or image installs awscrt. Exact versions and hashes in `uv.lock`; installed by `uv sync --locked` into `.venv/` |
| The Grafana Foundation SDK for Python (`grafana-foundation-sdk`) | In the project's dependencies: the dashboards under `dashboards/rhi_dashboards/` are written with it, and built into JSON files by `dashboards/rhi_dashboards/build.py`. A public preview at version 0.0.x, pure Python with no dependency of its own. Exact version and hashes in `uv.lock`; installed by `uv sync --locked` into `.venv/`. No service's group names it, so no bundle and no image installs it |
| Service libraries: the groups below | One dependency group per service in `pyproject.toml`, exact versions and hashes in `uv.lock`. `uv sync --locked` installs them all into `.venv/`, because the dev group includes every group. A function's bundle and an image install their service's group from the lock, and nothing else: uv installs the wheels into the bundle under `cdk.out/` at `cdk synth`, and an image's Dockerfile installs the requirements file exported from the lock with its hashes (`src/rhi/packaging.py`) |
| Group `gateway` | Starlette, httpx, uvicorn (without its native extras), prometheus-client and boto3, the AWS SDK |
| Group `mock-engine` | Starlette, uvicorn and prometheus-client |
| Group `scaler` | boto3, protobuf and cramjam |
| Group `reporter` | boto3, PyJWT and cryptography |
| Group `issuer` | boto3 |
| Group `lifecycle` | boto3 and prometheus-client |
| Group `admin` | boto3 |
| Group `cli` | keyring |
| Group `spikes` | The OpenAI and Anthropic Python SDKs, with which the SDK scripts of the validation spikes under `spikes/` call the endpoint, and boto3, for `spikes/common.py` and, on the owner's machine, for `spikes/hosts_fixture.py`, which launches, enrols, connects to and ends the hosts of spikes S12 to S16 with its EC2, Systems Manager and EC2 Instance Connect clients. No service imports the two SDKs, so no function's bundle and no service's image installs them. Both are built on httpx2, an HTTP client apart from the httpx the gateway's group pins, and on pydantic with its compiled core; the lock holds them, and what they need, for the spikes alone. highspy is HiGHS, an open-source linear and mixed-integer solver under the MIT licence, as a compiled wheel with no system library: the solver of the task spike S3 gives each harness (`spikes/s3_task/`), installed so that `tests/unit/spikes/test_s3_task.py` can run that task's check. It brings NumPy, also a compiled wheel. httpx, at the version of the gateway's group, is the client the load generator (`spikes/loadgen.py`) replays agent sessions through the gateway with; it installs nothing the gateway's group does not |
| The harnesses the spikes run: Claude Code (`@anthropic-ai/claude-code`), Codex (`@openai/codex`), OpenCode (`opencode-ai`) and Pi (`@earendil-works/pi-coding-agent`) | Exact versions in `spikes/harnesses.py`; installed only by a spike job that runs them (spike S3, `spikes/s3_harness_task.py` and `spikes/s3_second_session.py`), with `npm install --no-save` into a temporary folder of the job, which goes with it. That install runs the packages' install scripts: Claude Code's copies its native binary over the placeholder its command is until then. Nothing installs them on a contributor's machine |
| The evaluation's trial image: the same four harnesses, Node, the two SDKs and highspy | The recipe in `tools/evaluate/image/`: base images by digest in its `Dockerfile`, the harnesses' packages in its `package-lock.json`, the Python libraries in its `requirements.txt` (exported from `uv.lock`), and all of it in its `inventory.json`. Installed only into the image, which `uv run --locked python tools/evaluate/image` builds into the container runtime's local store; see [The evaluation's trial image](#the-evaluations-trial-image) |
| `session-manager-plugin` at 1.2.764.0 or later, and an OpenSSH client (`ssh`, `ssh-keygen`), at 8.5 or later for spike S14, for spikes S12 to S16 | On Linux x86-64, the plugin by [`install-session-manager-plugin.sh`](install-session-manager-plugin.sh), without sudo: AWS's Ubuntu package at the version and SHA-256 it pins, unpacked into `session-manager-plugin/<version>` under the user's data folder (`XDG_DATA_HOME`, by default `.local/share` in the home directory) and linked from `.local/bin`; elsewhere, AWS's installer. OpenSSH from the system's packages. Nothing in this repository configures either. The spikes find both on the `PATH` (`spikes/hosts_fixture.py`), and the tests use stand-ins. The pipeline's verification step runs the same script in its install phase, on the build's Linux x86-64, and puts `.local/bin` of the build's home first on the `PATH` of its commands, for the hosts smoke test's connection through `rhi host ssh`; it uses the build image's OpenSSH client as it is (`src/rhi/pipeline/verify.py`) |
| CDK CLI (`aws-cdk`) | Exact version and integrity hash in `package-lock.json`; installed by `npm ci --ignore-scripts` into `node_modules/`, never globally |
| Node.js 24, the version `.node-version` names | Installed by the contributor, usually with a version manager that reads `.node-version` (mise with idiomatic version files on, fnm, nodenv, `actions/setup-node` through `node-version-file`). The CDK CLI and the synthesis tests run on it; nothing in this repository installs or enforces it |
| pytest for the engine tests | `uv run --no-project --with pytest==8.3.5 --with pytest-xdist==3.8.0` fetches them, and Python 3.12 if needed, into uv's per-user cache |
| Git hooks | Checked in under `.githooks/`; `git-hooks.sh` points this clone's `.git/config` at them |
| GitHub ruleset | `pr-only-main.json`; applied to the `origin` repository only when an admin runs `apply-ruleset.sh` |
| The owner's walkthrough | `owner-setup.sh` installs nothing. While it runs, uv installs the project's own dependencies, at the versions in `uv.lock`, into a temporary folder outside the working tree, which the script removes. Its values step writes one file, for the owner alone: the scanner's list of local values, which is the file `HYGIENE_LOCAL_VALUES` names or else `research-harness-inference/hygiene-values` under the owner's configuration folder (`XDG_CONFIG_HOME`, by default `.config` in the home directory). It refuses a list inside the working tree |
| The provider trials' host | Nothing in this repository installs anything on it. The operator user, uv, the checkout, the profiles and the state are set up by the owner as [The provider trials' host](#the-provider-trials-host) lists, outside every agent's reach, and removed in the order it gives |
| Spike S12's state | `spikes/s12_launch_to_prompt.py` installs nothing. On the owner's machine it writes one file, after each launch of its day-long run, so that the run survives an interruption: `research-harness-inference/s12.json` under the owner's state folder (`XDG_STATE_HOME`, by default `.local/state` in the home directory). The file holds numbers and the commit, and no launch ID, instance ID, address or key. The script refuses a state path inside the working tree. Beside the state file it makes one empty file, `s12.lock`, which it leaves, and holds an exclusive lock on it for its whole run: a second start from the same state folder launches nothing. The lock covers no other state folder or machine: one run of S12 at a time is the owner's to keep. The owner removes the state file to start a run over ([`docs/measurements/s12.md`](../docs/measurements/s12.md)) |
| Hygiene scanner | Checked in under `tools/hygiene/` (standard-library Python); installs nothing |
| Implement loop | Checked in under `tools/implementation-loop/` (standard-library Python); where its run state and worktrees live is described in `docs/factory/operating.md` |
| Skills | Checked in under `.claude/skills/` and `.agents/skills/`; no global skill installation, no MCP server |
| crane, of go-containerregistry, for the pipeline's step `Mirror` | Version v0.22.1, the release archive `go-containerregistry_Linux_x86_64.tar.gz` checked against its pinned SHA-256 (`src/rhi/pipeline/mirror.py`); downloaded and unpacked by the step's install phase into `/tmp/rhi-crane/` on its CodeBuild host only, which goes with the build. Nothing installs it on a contributor's machine, and the tests use a stand-in |
| CI tools | `astral-sh/setup-uv` installs the pinned uv on the runner; gitleaks and actionlint are downloaded at a pinned version and verified against a pinned SHA-256 (`.github/workflows/ci.yml`) |

When adding a repository-wide tool, put its installer and manifest here or at the root, pin it,
add it to this inventory, and verify the setup on a clean machine.
