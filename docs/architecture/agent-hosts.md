# Agent hosts

A student can launch a **host**: a machine without a GPU in the course's AWS account, on which
their coding agents run. `rhi host up` asks the hosts API, behind the public load balancer, for
one. It is a plain EC2 instance from one launch template and one baked image, in a private subnet
with no public address, and the student reaches it with SSH through Session Manager. A host
belongs to the student who launched it: it reaches that student's other hosts and no one else's,
and it calls the inference endpoint with a key of its own. Its end is one hour after its
launch unless the student moves it, and eight hours after the launch at most; the sweeper then
terminates it within about two minutes, and its disk goes with it.
Three small functions do the work, with one writer for each act: the hosts API is the only role
that may launch a host, the sweeper the only one that may terminate one, and the host issuer the
only one that issues a host's key. The reasons are in the
[agent hosts design](../design/agent-hosts.md).

```mermaid
flowchart LR
  subgraph laptop["Student's machine"]
    CLI["rhi host<br/>up, ls, set, rm"]
    SSH["ssh rhi-name<br/>through rhi host proxy<br/>and AWS's plugin"]
  end
  ADM["rhi_admin host<br/>ls, rm, close, open, check"]
  subgraph net["Rhi-Network"]
    ALB["Public ALB and WAF"]
    NAT["NAT gateway"]
  end
  subgraph hst["Rhi-Hosts"]
    API["Hosts API<br/>Lambda, the only launcher"]
    SW["Sweeper<br/>Lambda, every minute,<br/>the only terminator"]
    ISS["Host issuer<br/>Lambda, no route"]
    HT[("hosts table")]
    IMG["Image Builder<br/>one image"]
    subgraph seat["One student's seat"]
      H1["Host<br/>EC2 m7i-flex"]
      H2["Host"]
    end
  end
  KT[("keys table<br/>Rhi-Access")]
  EIC["EC2 Instance Connect"]
  SSM["Systems Manager<br/>Session Manager, Run Command"]
  GW["Gateway"]
  CLI -->|"/hosts, the student's key"| ALB
  ALB --> API
  API --> HT
  API -->|"RunInstances"| H1
  API -->|"enrol"| ISS
  API -->|"a key for 60 s"| EIC
  EIC --> H1
  API -->|"StartSession, signed"| SSM
  SSH -->|"the session, handed over"| SSM
  SSM -->|"the agent's outbound channel"| H1
  ISS -->|"rhi-host-enrol"| SSM
  ISS -->|"the key's hash"| KT
  ISS -->|"ready"| HT
  SW --> HT
  SW -->|"revoke"| ISS
  SW -->|"TerminateInstances"| H1
  ADM -->|"rows, class record"| HT
  ADM -->|"a run now"| SW
  IMG -.->|"the image"| H1
  H1 ---|"every port"| H2
  H1 -->|"inference, its own key"| NAT
  NAT --> ALB
  ALB -->|"/v1"| GW
```

## Components

All of it is in the stack `Rhi-Hosts` ([`src/rhi/hosts/stack.py`](../../src/rhi/hosts/stack.py)),
which the pipeline deploys last, except the CLIs and the keys table.

| Component | AWS resource | Code | Role |
| --- | --- | --- | --- |
| `rhi host`, `rhi harness` | None: the student's machine | [`host.py`](../../client/rhi_cli/host.py), [`host_ssh.py`](../../client/rhi_cli/host_ssh.py), [`proxy.py`](../../client/rhi_cli/proxy.py), [`plugin.py`](../../client/rhi_cli/plugin.py), [`ssh_files.py`](../../client/rhi_cli/ssh_files.py), [`harness_switch.py`](../../client/rhi_cli/harness_switch.py) | Launch, list, move and end hosts; connect with the system's `ssh`; keep the student's SSH key pair and the hosts' known-hosts file; take a harness's course entries out, and write them back |
| Hosts API | Lambda on arm64, reserved concurrency 10, behind the public load balancer's rule for `/hosts` and `/hosts/*` | [`services/hosts/rhi_hosts/`](../../services/hosts/rhi_hosts/) (`api`, `launch`, `ec2`, `connect`), [`src/rhi/hosts/api.py`](../../src/rhi/hosts/api.py) | Authenticates the key, launches within the maximums, reads, moves and ends a student's hosts, hands over one SSH session; the only role that may launch a host |
| Sweeper | Lambda, reserved concurrency 1, on an EventBridge schedule of one minute | [`sweeper.py`](../../services/hosts/rhi_hosts/sweeper.py), [`decide.py`](../../services/hosts/rhi_hosts/decide.py), [`images.py`](../../services/hosts/rhi_hosts/images.py), [`src/rhi/hosts/sweeper.py`](../../src/rhi/hosts/sweeper.py) | Brings the rows and EC2's instances into agreement: ends each host at its end, terminates, frees seats, removes the images no launch uses; the only role that may terminate a host |
| Host issuer | Lambda, invoked by the hosts API and the sweeper only, behind no route | [`services/issuer/rhi_issuer/host_handler.py`](../../services/issuer/rhi_issuer/host_handler.py) and the other `host_*` modules, [`src/rhi/hosts/issuer.py`](../../src/rhi/hosts/issuer.py) | Enrols a host through Run Command and records its key's hash; revokes that key at the host's end. Built from the key issuer's package, and reviewed as it is |
| Hosts table | DynamoDB `hosts` (key `partition`, `entry`), on demand | [`rhi_common/host_records.py`](../../services/common/rhi_common/host_records.py), [`src/rhi/hosts/table.py`](../../src/rhi/hosts/table.py) | A row per running host, a record and a seat per student who has launched one, and one class record; nothing of a host that has ended |
| Seats | 48 security groups of the VPC, each tagged `rhi-seat` | [`src/rhi/hosts/seats.py`](../../src/rhi/hosts/seats.py) | One per student, kept for the course: one inbound rule, from the group itself, and open egress |
| Launch template | `rhi-host` | [`src/rhi/hosts/launch_template.py`](../../src/rhi/hosts/launch_template.py) | The image, IMDSv2 with a hop limit of 1, no public address, the hosts' instance profile, a 30 GiB encrypted root volume deleted on termination, a shutdown that terminates; no user data |
| Instance role | A role tagged `rhi-instance-role` = `hosts`, with its instance profile | [`src/rhi/hosts/role.py`](../../src/rhi/hosts/role.py) | The Systems Manager agent's five actions, and nothing else |
| Image | EC2 Image Builder: two components, a recipe, an infrastructure configuration and one image | [`src/rhi/hosts/image.py`](../../src/rhi/hosts/image.py), [`image_roles.py`](../../src/rhi/hosts/image_roles.py), [`services/hosts/image/`](../../services/hosts/image/) | Ubuntu 24.04 for x86-64 with the four harnesses, the `rhi` CLI, git, the GitHub CLI, `tmux`, Docker, Node.js, Python, uv and a compiler, each at the version [`versions.toml`](../../services/hosts/image/versions.toml) pins; built and tested in the deployment that changes it |
| Enrolment document | SSM Command document `rhi-host-enrol` | [`src/rhi/hosts/enrolment.py`](../../src/rhi/hosts/enrolment.py), [`rhi_host_enrol.py`](../../services/hosts/image/rhi_host_enrol.py) | Runs the image's `rhi-host-enrol` with the endpoint's address; takes no parameter |
| SSH document | SSM Session document `rhi-host-ssh` | [`src/rhi/hosts/connect.py`](../../src/rhi/hosts/connect.py) | A port session to port 22, with no parameter: the only document the hosts API may start a session with |
| Connect role | An IAM role under `/rhi/hosts-connect/` | [`src/rhi/hosts/connect.py`](../../src/rhi/hosts/connect.py) | The fallback access path, for the day Session Manager refuses the hand-off: measured by spike S13, given to no student |
| On the host | systemd unit `rhi-host-expiry`; login script `/etc/profile.d/rhi-host-login.sh` | [`rhi_host_expiry.py`](../../services/hosts/image/rhi_host_expiry.py), [`rhi-host-login.sh`](../../services/hosts/image/rhi-host-login.sh) | Warns before the end and powers the host off 8 hours and 5 minutes after its launch; points the harnesses at the endpoint at a login |
| Alarms | Four CloudWatch alarms on the stage's alerts topic | [`src/rhi/hosts/alarms.py`](../../src/rhi/hosts/alarms.py) | A sweeper that does not run or cannot end, the vCPUs in use, the hosts API's errors ([observability and guardrails](observability-and-guardrails.md#alarms)) |

## Sizes and limits

One instance family, `m7i-flex` (Intel, 4 GiB of memory per vCPU), in four sizes. The numbers are
the defaults of the configuration's `[hosts]` table
([`config.example.toml`](../../config.example.toml),
[`rhi_common/host_settings.py`](../../services/common/rhi_common/host_settings.py)).

| Size | Instance type | vCPU | Memory | Most per student |
| --- | --- | --- | --- | --- |
| `small` (the default) | `m7i-flex.large` | 2 | 8 GiB | 3 |
| `medium` | `m7i-flex.xlarge` | 4 | 16 GiB | 2 |
| `large` | `m7i-flex.2xlarge` | 8 | 32 GiB | 1 |
| `xlarge` | `m7i-flex.4xlarge` | 16 | 64 GiB | 0: not offered |

| Limit | Default | Held by |
| --- | --- | --- |
| A host's lifetime | 1 hour unless the launch asks another; 10 minutes at least; 8 hours after the launch at most | The hosts API, the sweeper, the host's own power-off |
| The class cap, `max_vcpus` | 96 vCPUs of hosts at once | The launch's transaction; [`test_fleet_cap.py`](../../tests/policy/test_fleet_cap.py) holds it under a ceiling |
| Seats | 48 | The stack; a first launch that finds none free is `class_limit` |
| Launches per student | 6 a minute | The hosts API, answered `busy` |
| Ready in time | 10 minutes, `ready_timeout_minutes` | The sweeper ends a host not ready by then |
| The account | Its vCPU quota for standard On-Demand instances | AWS, whatever the functions do |

## How it works

### 1. A student launches a host

1. `rhi host up [--size small] [--name web] [--for 1h] [--count <n>]` makes a launch ID for each
   host and sends `POST /hosts` with the student's API key. A request sent again after `busy` or
   no answer carries the same launch ID, so a launch is repeated, never doubled
   ([`host.py`](../../client/rhi_cli/host.py)).
2. The public load balancer's rule at priority 40 forwards `/hosts` to the hosts API. The API
   refuses a malformed key before any read, reads the key's hash consistently, and refuses a host's
   own key on every route but `GET /hosts/self`. A launch that names no host is given the first
   free of `h1`, `h2` and so on.
3. One DynamoDB transaction writes the row as `launching`, on the condition that the name is free;
   raises the student's count for the size, below its maximum; raises the class's vCPUs, within
   `max_vcpus`, while launches are open to this student; and at a student's first launch takes a
   free seat, which they keep for the course. A condition that fails is a refusal with its cause
   ([`launch.py`](../../services/hosts/rhi_hosts/launch.py)).
4. `RunInstances` from the launch template, with the size's type, the seat's security group, a
   private subnet, the tags `rhi-host` (the launch ID) and `rhi-seat`, and a client token made from
   the launch ID ([`ec2.py`](../../services/hosts/rhi_hosts/ec2.py)). With no capacity in a zone
   the API tries the next; with none in any zone, or the account's quota reached, it takes the
   launch back and answers `capacity_unavailable`. A call whose result it cannot read leaves the
   row as it is: the sweeper finds the instance, or takes the row back.
5. The CLI reads `GET /hosts/<name>` every 3 seconds until the host is `ready`, and prints how long
   the launch and the wait took. Spike S12 measured, on its fixture, a median of about 30 seconds
   from EC2's launch call to an authenticated SSH prompt, and under 51 seconds at the 95th
   percentile, for each of the three sizes offered; the hosts API's own work comes on top
   ([`docs/measurements/s12.md`](../measurements/s12.md)).

### 2. The host enrols, and gets a key of its own

Nothing is installed at a host's boot and its user data is empty: no secret is sent to it. While a
host is `launching`, each read of it asks the host issuer for an enrolment attempt, at most once in
5 seconds, and the sweeper asks at each of its runs.

1. The host issuer believes nothing its caller says but which row to look at. It reads the row,
   then EC2: the instance must carry the row's launch ID in its tag `rhi-host`, be running, and be
   younger than eight hours.
2. It sends the instance the document `rhi-host-enrol` through Run Command. On the host,
   `rhi-host-enrol` makes an inference key for the host if it has none, keeps it in a file only
   `ubuntu` can read, configures Claude Code, OpenCode and Pi for the endpoint, and prints two lines:
   the key's SHA-256 and the host's SSH public host key.
3. The host issuer accepts exactly those two lines. One transaction checks that the student is
   still on the roster and that their revocation generation has not moved since the launch,
   records the key in the keys table under the student, of kind `host`, expiring at the earliest
   of the host's latest end, eight hours after the launch time EC2 reports, and the course's key
   expiry, and moves the row to `ready` with the hash and the host key
   ([`host_enrol.py`](../../services/issuer/rhi_issuer/host_enrol.py)).

The key is made on the host, and only its hash and the host's public SSH key come back from the
enrolment; the host sends the key only as the bearer of its own requests to the endpoint. It
opens inference, the gateway's status and model list, and
`GET /hosts/self`, nothing else; the gateway reads it as any key, logs its usage under the
student, and counts its requests in the student's concurrency limit, beside the laptop's. A host
that is `ready` is never enrolled again.

### 3. The student connects

`rhi host ssh web` runs the system's `ssh` to the alias `rhi-web`; so does `ssh rhi-web` once
`rhi host ssh-config` has written a stanza for `rhi-*` and the student has added its one `Include`
line to their SSH configuration ([`host_ssh.py`](../../client/rhi_cli/host_ssh.py)). The stanza
names the user `ubuntu`, the student's key pair alone, the CLI's own known-hosts file with strict
checking, a keepalive of 60 seconds, and `rhi host proxy` as the proxy command.

```mermaid
sequenceDiagram
  participant S as ssh
  participant P as rhi host proxy
  participant A as Hosts API
  participant E as EC2 Instance Connect
  participant M as Session Manager
  participant H as Host's sshd
  S->>P: proxy command for rhi-web
  P->>P: check the plugin and the student's key pair
  P->>A: POST /hosts/web/connect, the key pair's public half
  A->>E: push that key for the user ubuntu, 60 s
  A->>M: StartSession with the document rhi-host-ssh
  A-->>P: the session's ID, signed address and token, the host's SSH key and launch ID
  P->>P: pin the host's key in the CLI's known-hosts file
  P->>M: session-manager-plugin, the session in its environment alone
  M->>H: port 22, over the agent's outbound channel
  S->>H: SSH: the host's key checked strictly, the pushed key admitted
```

1. The proxy first checks AWS's Session Manager plugin (on the `PATH`, at 1.2.896.0 or later, with
   no logging configuration, which would write the signed address to its log) and makes the
   student's SSH key pair at its first use ([`plugin.py`](../../client/rhi_cli/plugin.py),
   [`ssh_files.py`](../../client/rhi_cli/ssh_files.py)).
2. The hosts API answers only the host's own student, for a host that is `ready` and not past its
   end. It pushes the student's public key with EC2 Instance Connect, starts a session with the
   stack's document, which fixes port 22, and signs the session's address with the same
   credentials ([`connect.py`](../../services/hosts/rhi_hosts/connect.py)).
3. The proxy writes the host's key, which the host reported at its enrolment, under the alias and
   the launch ID before it relays a byte, so `ssh` checks it strictly and never asks the student
   to trust a fingerprint. It starts the plugin with the session in the plugin's environment,
   without any `AWS_` variable of the student's, and relays from SSH's first line on: the line that
   names the session and the plugin's error stream are dropped
   ([`proxy.py`](../../client/rhi_cli/proxy.py)).
4. The host's `sshd` admits the key just pushed. The connection outlives the 60 seconds; the next
   connection pushes again. A connection that drops is a new session. Session Manager ends a quiet
   session at the account's idle limit; agents left in `tmux` go on.

A student has no AWS identity: the session's token is the credential of one connection, and what a
leaked one gives is bounded by SSH's authentication and the pinned host key
([design, section 6.2](../design/agent-hosts.md#62-the-hand-off-of-one-session-and-its-credential)).
`scp`, port forwarding and editors that work over SSH use the same stanza.

### 4. On the host

- **What it holds.** The image's software, the user `ubuntu` with `sudo`, and the host's own key,
  which `rhi token` prints there. The login script exports `RHI_API_KEY` from `rhi token` for
  OpenCode, and writes Codex's profile at the first login that finds none
  ([`rhi-host-login.sh`](../../services/hosts/image/rhi-host-login.sh)). A harness started on a
  new host talks to the course's model with nothing to set up. Before signing a harness in to a
  subscription of their own, the student runs `rhi harness off <harness>`; `rhi harness on <harness>`
  writes the course's entries back.
- **What it reaches.** Every port of the student's other hosts, which share its seat, and nothing
  of another seat. Any address of the internet, through the NAT gateway: egress is open and
  unfiltered. The endpoint, by its public name, through the NAT gateway and the public load
  balancer, like any client: so the web ACL limits the NAT gateway's address with a rule of its
  own ([request path](request-path.md#the-edge)).
- **What its role can do.** Let the Systems Manager agent register and open its channels: one
  `ssm` and four `ssmmessages` actions. No S3, no table, no parameter, no log, no metric. A host
  sends no metrics and no logs: what the platform knows of it is what the three functions did.
- **Its end, as the host sees it.** `rhi-host-expiry` asks `GET /hosts/self` for the host's end
  every five minutes, with the host's key, and writes a warning to every terminal ten and two
  minutes before it. Eight hours and five minutes after the launch it powers the host off,
  whatever the API said; the launch template makes that a termination
  ([`rhi_host_expiry.py`](../../services/hosts/image/rhi_host_expiry.py)). It guards against a
  broken sweeper, not against a student, who can disable it.

### 5. The host ends

1. `rhi host set <name> --for <length>` or `--max` moves the end, never past eight hours after the
   launch; `rhi host rm <name>` puts it at the present moment. Each names the launch ID, so a
   command meant for a host that has gone cannot change a new host of the same name. Neither
   terminates anything: the hosts API writes the row and asks the sweeper for a run.
2. The sweeper runs every minute and after each command, one invocation at a time. It reads the
   hosts table and EC2's instances tagged `rhi-host` completely, and `decide`, a pure function of
   what it read, marks `ending` each host whose end, or latest end, has passed; that was created
   before the instructor's cutoff; that was not ready within `ready_timeout_minutes`; whose student's
   revocation generation moved, or whose key is missing, revoked or expired; or whose instance is
   stopping or gone.
3. For an `ending` row it asks the host issuer to revoke the host's key and terminates the
   instance. Once the key is revoked, or was never issued, and EC2 shows the instance shutting
   down or gone, one transaction deletes the row and gives back the student's count and the
   class's vCPUs.
4. Apart from the rows it terminates any instance tagged `rhi-host` that no row names after the
   2-minute launch grace, and any launched more than eight hours ago, whatever its row says. It
   frees a draining seat once two complete reads, 10 minutes apart, show it empty. A read that did
   not return every page changes nothing that rests on an absence.

The end is the end: the instance and its disk are gone, and what an agent had not pushed is lost.
The sweeper's decision is unit-tested case by case, without AWS
([`tests/unit/hosts/test_decide.py`](../../tests/unit/hosts/test_decide.py)).

### 6. The image

The image is a resource of the hosts stack, so a deployment that changes a file of
[`services/hosts/image/`](../../services/hosts/image/) or the CLI builds a new one. Image Builder
starts a build instance that runs `install.sh`, then a test instance from the new image that runs
`test.sh`: the agent, Instance Connect, the `sshd` settings, no SSH host key and no inference key
baked in, and each harness starting. The launch template moves to the new image only once it has
passed, and a running host keeps the image it started from. A build that fails fails the
execution after the endpoint's stacks have changed, so a pull request that changes the image
changes nothing else, and such a deployment takes an estimated 20 to 60 minutes longer. At each
run the sweeper also cleans images: once the stack has settled, and only when its own reads of the
template, the images and the stack were whole, it deregisters the AMIs of the hosts' recipe that
the launch template's latest version does not name, pending ones aside, and deletes their
snapshots. An image whose deregistration failed is found again at the next run; a snapshot whose
deletion failed is only logged. A pin in `versions.toml`
moved by a pull request is how a host is patched.

### 7. Delivery and the switches

- **Deployed last.** `Rhi-Hosts` reads the network, access, observability and guardrails stacks
  through their outputs, never their exports, and nothing reads it. A deployment replaces no host.
- **Launches open in three steps.** The class record says whether launches are `closed`, open to
  the `canary` only (the pipeline's verification and the spikes' students), or `open`. An absent
  record reads as `closed`, no deployment writes it, and the instructor opens launches with
  `rhi_admin host open`.
- **The hold.** On a deployment that parks, the pipeline's hold also waits while the hosts table
  holds a host row; it reads the table, not EC2, and closes nothing, so the runbook closes
  launches before parking ([`deploy_hold.py`](../../scripts/pipeline/deploy_hold.py)).
- **Parked.** The stack keeps the hosts table, the seats and the log groups, and nothing that
  acts: no function, schedule, alarm, listener rule, document, launch template, role or image.
  Unparking builds the image again.
- **Verification.** The verification's run on the mock pool launches one small host with the
  canary's key, for the minimum lifetime, sees it ready, connects through `rhi host ssh` as a
  student does, calls the mock pool from the host with the host's key, removes it and sees it gone
  ([`tests/smoke/deployed/test_hosts.py`](../../tests/smoke/deployed/test_hosts.py)). A run that
  could not launch says why, `hosts-closed`, `class-limit` or `no-capacity`, and is never taken for
  a pass. A parked stage runs no test at all.

### 8. The instructor

`rhi_admin host` runs with the instructor's own AWS credentials, as the session commands do
([`admin/rhi_admin/hosts.py`](../../admin/rhi_admin/hosts.py)). None of it calls EC2 to end
anything: it writes the hosts table and asks the sweeper for a run.

| Command | What it does |
| --- | --- |
| `host ls` | Every host by alias, name, size, state and time left; the vCPUs in use against the cap; the seats held and draining; the setting of launches |
| `host rm <alias> [<name>]`, or `--all` | Ends a student's hosts, one of them, or every host |
| `host close [--now]` | Refuses new launches; with `--now`, also ends every host created before that moment, by a cutoff that reopening does not undo |
| `host open [--canary]` | Accepts launches again, from the class or from the canary only |
| `host check` | Compares the rows, the counts, the seats, the hosts' keys and EC2's instances, prints each difference, and changes nothing ([`host_check.py`](../../admin/rhi_admin/host_check.py)) |

`roster remove` and `privacy erase` end a student's hosts through their revocation generation and
drain their seat; `privacy export` also reads the log groups of the three functions
([access and security](access-and-security.md#privacy)).

## What a client sees when it fails

The hosts API answers an error with one cause of a fixed list and one fixed sentence, as the
gateway does: no error carries text from AWS
([`host_causes.py`](../../services/common/rhi_common/host_causes.py)). The student guide says what
to do with each ([section 12](../student-guide.md#12-agent-hosts)).

| Cause | Status | `Retry-After` (default) | When |
| --- | --- | --- | --- |
| `invalid_key` | 401 | | The key is missing or not valid, or a host's key on a route it does not open |
| `not_found` | 404 | | No such route, or the student has no host of that name, or of that launch |
| `request_refused` | 400 | | A malformed body, name, size, length or launch ID |
| `lifetime_limit` | 400 | | The end asked for is past eight hours after the launch, or the length under the minimum |
| `name_taken` | 409 | | The student has a host of that name, from another launch |
| `not_ready` | 409 | 5 s | The host is not ready yet, or is ending |
| `host_limit` | 429 | | The student is at the maximum for that size |
| `class_limit` | 503 | | The class is at its cap, or no seat is free |
| `hosts_closed` | 503 | | Launches are closed |
| `capacity_unavailable` | 503 | 60 s | AWS has no instance of that size in any zone, or the account's quota is reached |
| `busy` | 503 | 10 s | A throttled or unanswered call, a seat still draining, or too many launches in a minute. `rhi host up` repeats a launch with the same launch ID; once it gives up, a new `rhi host up` is a new launch, so the student checks `rhi host ls` first. The other commands can be repeated |

The proxy maps every failure of the plugin to one of the CLI's own sentences, and relays none of
the plugin's diagnostics.

## When things go wrong

| What fails | What the system does |
| --- | --- |
| The sweeper stops running | Hosts outlive their end. The alarm `SweeperRunCompleted` fires after 5 minutes without a completed run; each host still powers itself off 8 hours and 5 minutes after its launch. Runbook [a sweeper that does not run](../runbooks/sweeper-not-running.md) |
| The sweeper runs and cannot end | The alarm `OldestInstanceAge` fires once an instance tagged `rhi-host` is older than 8 hours and 15 minutes. Runbook [an emergency drain](../runbooks/hosts-emergency-drain.md), with the owner's own credentials |
| A host never becomes ready | The sweeper ends it after `ready_timeout_minutes`, and counts a failed start when that is the reason it ends (an end or a cutoff already passed comes first); `rhi host up` stops waiting and says so. Runbook [hosts that will not start](../runbooks/hosts-will-not-start.md) |
| AWS has no capacity for the size | The launch tries the next zone, then is taken back: `capacity_unavailable`. A launch never waits in a queue |
| The class fills up | `class_limit` at the cap or with no seat free. The alarm `VcpusInUse` fires when the vCPUs in use, averaged over 24 hours, pass half the cap |
| A launch's answer is lost | The CLI sends it again with the same launch ID. An instance that appears with no row is terminated after the launch grace |
| A student's API key leaks | Whoever holds it can command that student's hosts. `rhi revoke --all`, `key revoke` or a removal from the roster ends them within about two minutes; then the student revokes upstream what was signed in on them. Runbook [a leaked key](../runbooks/leaked-key.md) |
| A host misbehaves on the internet | Every host leaves from the NAT gateway's address; the hosts' records say who had hosts at that time. Runbook [an abuse report](../runbooks/hosts-abuse-report.md) |
| Hosts must stop now | `rhi_admin host close --now` ends every host created before that moment, within about two minutes; `host ls` and `host check` confirm it. Runbook [close and drain every host](../runbooks/hosts-close-and-drain.md) |
| A deployment parks while hosts run | The hold waits while a host row remains, and fails at its own limit if one still does: the stage stays unparked. Runbook [park and unpark](../runbooks/park-and-unpark.md) |
| An image build fails | The execution fails after the endpoint's stacks changed, and its verification does not run; the launch template keeps the previous image, and the sweeper's image cleanup deregisters the failed build's AMI once the stack has settled |
| The counts drift from the rows | The sweeper reports the difference as `rhi_hosts_count_difference`; `rhi_admin host check` prints it |
| Session Manager refuses the hand-off one day | A verification that launches its host connects through the proxy, and fails. The connect role, built and measured, is the fallback, taken by a decision of its own |

## Where to go next

- The reasons, in the agent hosts design: [the architecture](../design/agent-hosts.md#2-architecture),
  [the image](../design/agent-hosts.md#42-one-image-baked),
  [one launcher, one terminator, one issuer](../design/agent-hosts.md#51-one-launcher-one-terminator-one-issuer),
  [capacity](../design/agent-hosts.md#54-when-capacity-is-not-there),
  [SSH](../design/agent-hosts.md#61-ssh-opened-by-the-platform),
  [the host's key](../design/agent-hosts.md#63-the-hosts-inference-key),
  [the network](../design/agent-hosts.md#65-network),
  [the trust boundary](../design/agent-hosts.md#84-the-trust-boundary) and
  [cost](../design/agent-hosts.md#11-cost). [ADR 0004](../adr/0004-agent-hosts.md) accepts it.
- The measurements of spikes S12 to S18, under [`docs/measurements/`](../measurements/README.md).
- For students: the student guide's [section 12](../student-guide.md#12-agent-hosts) and the
  [privacy notice](../privacy-notice.md).
- The other pages: [request path](request-path.md) (the edge, and what a host's harness calls),
  [access and security](access-and-security.md) (the seats, the roles, the invariants) and
  [observability and guardrails](observability-and-guardrails.md) (the metrics, the Hosts
  dashboard, the alarms).
- The tests: [`tests/unit/hosts/`](../../tests/unit/hosts/), the `test_hosts_*` files of
  [`tests/synth/`](../../tests/synth/), and the invariants in [`tests/policy/`](../../tests/policy/).
