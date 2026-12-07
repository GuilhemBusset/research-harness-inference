# Design: agent hosts, machines a student launches to run coding agents

- **Status:** Draft, not accepted. Accepting it is a new ADR, which also records the amendments to the system design that section 10.5 lists. Section 15 lists the decisions that are the owner's, settled and open.
- **Date:** 2026-12-07
- **Evidence:** a claim marked `[E n]` is traced in [`evidence.md`](evidence.md), entries E35 to E42, with its source and how far it was verified. A claim marked `[S n]` is an assumption that a named validation spike must confirm (section 12); the spikes continue the system design's numbering, from S12.
- **Relation to the system design:** this document adds one subsystem to [`system-design.md`](system-design.md), called "the system design" below. It keeps that document's section numbers, so that section n here reads beside section n there, and it repeats nothing that document settles.

## 0. Summary

A student of the coding-agent cursus launches a machine in the course's AWS account with one command, `rhi host up`, and connects to it with SSH less than a minute later, by the estimate of section 5.3. The machine, a **host**, starts with the course's harnesses (Claude Code, Codex CLI, OpenCode, Pi), git, Docker and the usual toolchains installed, and with the harnesses pointed at the course's inference endpoint. The student signs in to GitHub and to their own model subscription on it as on a laptop, leaves agents running in `tmux`, and disconnects. A host belongs to the student who launched it, and no other student can reach it. A student can run several at once, in four sizes, up to a maximum per size, and those hosts reach one another over a private network. A host ends one hour after its launch unless the student moves that end, to eight hours after the launch at most. When it ends, the instance and its disk are gone.

A small **hosts API**, a Lambda behind the endpoint's load balancer, authenticates the student's existing API key and is the only thing that launches a host: a plain EC2 instance from one launch template and one machine image, in the private subnets, with outbound access through the NAT gateway and no inbound rule from anywhere but its student's other hosts. One **sweeper** function, built like the scaler, is the only thing that terminates one: every minute it ends each host whose time has passed. A student has no AWS identity, so the API opens each SSH connection itself: it pushes the student's public key to the host for sixty seconds through EC2 Instance Connect, opens a Session Manager session to the host's SSH port, and hands that session to the student's `ssh`. One DynamoDB table holds a row per running host. Nothing else is kept: no stopped instance, no volume, no instance in reserve.

Five findings shape the rest:

1. **A host is ready in well under a minute only if nothing is installed at boot.** AWS publishes no figure for the time from a launch to a usable machine. Published measurements put a stock Ubuntu at about twenty seconds from the API call to SSH, and a baked image at a median of 27 to 28 seconds where the same machine took 63 to 68 with its installs at boot `[E35]`. So everything a host needs is baked into one image, which EC2 Image Builder builds and tests as part of a deployment (section 5). The estimate, 30 to 45 seconds from the command to a prompt, is `[S12]`'s to replace.
2. **Nothing persists, so the lifecycle is one rule.** The first proposal kept a stopped instance per student. The owner asked for no reserve and no storage that is not needed, so a host is never stopped: it ends, with its disk, at a time that is known from its launch. What must outlive it is pushed to GitHub, as from any machine an agent works on. This removes the stopped state, the kept volume and the question of what to do with them at course end. It costs the student a fresh sign-in on each new host (section 6.4).
3. **A student has no AWS identity, and AWS is tightening the path that works without one.** Session Manager's plugin can be started with a session that another party opened, which is how the hand-off works. Since November 2025 the plugin signs the opening of its data channel with AWS credentials when it finds some, and AWS says earlier plugins will stop being supported; with no credentials the plugin still connects unsigned, and AWS gives no date at which the service refuses that `[E37]`. The design keeps this path, because it needs no public address, no inbound rule and no standing key. It names two forms of the hand-off that do not rest on an unsigned connection, and a fallback that leaves Session Manager out. `[S13]` settles which one before any issue is written (section 6.2).
4. **A host holds one credential of the course, a key of its own.** The student's API key never goes to a host. At first boot each host receives an inference key minted for it: the same student, the same limits, valid for the host's life and revoked at its end (section 6.3). The student's GitHub token and model subscription on a host are the student's own, as on a laptop: the platform neither holds nor brokers them.
5. **With no allowance, cost is bounded by time and by number.** Every host has an end at most eight hours after its launch; a student has a maximum per size; the class has a cap in vCPUs that a policy test holds, under the account's vCPU quota. Nothing meters what a student used over a week. At the defaults a student's worst hour costs $1.07, and the class cap, 96 vCPUs, at most $4.76 an hour: about $3,420 if a class kept it full around the clock for thirty days, which an alert on vCPU-hours shows long before (section 11). With no host running, the subsystem costs about a dollar a month.

### Decisions at a glance

| Area | Decision | Main reason |
| --- | --- | --- |
| Compute | One plain EC2 instance per host, launched by the hosts API from one launch template; no Auto Scaling group, no warm pool, no stopped instance | A host is named and owned, and a group holds interchangeable instances; the owner wants nothing in reserve |
| Sizes | One family, `m7i-flex`, at 2, 4, 8 and 16 vCPU with 4 GiB of memory per vCPU | One instance class without a GPU, one image, one quota |
| Lifetime | A host ends one hour after its launch by default, eight at most; ending terminates the instance and deletes its disk | Owner's decision; nothing to keep and nothing to forget |
| Maximums | Per student and per size, and a class-wide cap in vCPUs, checked in one DynamoDB transaction | IAM cannot count; there is no allowance to track |
| Lifecycle | One launcher, the hosts API, and one terminator, the sweeper, which runs every minute and after each command | The scaler's pattern: one writer for each act, pure decision logic |
| Image | Ubuntu 24.04 with everything installed, built and tested by EC2 Image Builder as a resource of the stack | Fast boot needs a baked image; the image is what the repository says it is |
| Access | SSH; the platform pushes a 60-second key and opens the connection through Session Manager | No public address, no inbound rule, no standing key, no AWS identity for students |
| Credentials | One inference key per host; nothing else from the course; the student's own logins stay the student's | Owner's decision; a lost host loses one short-lived key |
| Network | Private subnets, open egress through the existing NAT gateway; one security group per student that admits only itself | A student's hosts talk to each other and to no other student's |
| State | One DynamoDB table: a row per running host, a record per student with a host, one record for the class | Atomic maximums; nothing to run; empty of hosts when none runs |
| Commands | `rhi host up`, `ls`, `set`, `rm` and `ssh` for students; `rhi_admin host ls`, `rm`, `close` and `open` for the instructor | Owner requirement: list the machines, manage their lifetime |
| Delivery | A hosts stack, deployed last by the same pipeline; `parked` removes the launch path and ends every host | A failed image build leaves the endpoint as it was |

## 1. Context, goals, non-goals

### Requirements (from the owner)

| ID | Requirement | Where | Delivered |
| --- | --- | --- | --- |
| H1 | Students launch machines on AWS that host remote runs of coding agents | 2, 3 | Phase H1 |
| H2 | A host starts with chosen software | 5 | Phase H1 |
| H3 | A host is usable with the student's own GitHub and model credentials | 6.4 | Phase H2 |
| H4 | A host uses the course's inference endpoint | 6.3 | Phase H2 |
| H5 | Only the student a host is locked to can access it | 6.1, 6.3, 7 | Phase H2 |
| H6 | A host pulls dependencies from the internet as it wants | 7 | Phase H1 |
| H7 | Hosts communicate with each other | 7 | Phase H1 |
| H8 | Single hosts, or fleets whose hosts have dedicated purposes | 4.4, 8 | Phase H1 |
| H9 | A defined maximum of instances per student, in different sizes of one instance class without a GPU | 4.3, 4.4 | Phase H1 |
| H10 | Fast boot | 5 | Phase H1, measured by `[S12]` |
| H11 | A lifecycle policy: a default expiry of one hour, which can be raised to eight | 4.2 | Phase H1 |
| H12 | No weekly allowance, and no hosts in reserve | 4, 11 | By construction |
| H13 | In the CLI, a student lists the machines in use and manages their lifetime | 8 | Phase H1 |
| H14 | Students connect with SSH | 6.1 | Phase H2 |
| H15 | Idiomatic AWS tooling and services; no persistent storage or compute that is not needed | 2, 11.2 | By construction |

### Assumptions

- HA1. The class, the account, the region and the roster are the system design's (its assumptions A1 and A4): 10 to 40 students, one account, one region.
- HA2. "Raised to eight" is read as: a host ends at most eight hours after its launch. The other reading, eight hours after the latest command, which is how sessions count, is decision 11.
- HA3. Ending a host terminates it and deletes its disk. The first proposal stopped a host and kept it; "no storage that is not needed" is read as not keeping it. Decision 12.
- HA4. A host can be launched whenever the endpoint is deployed and not parked, also outside sessions. Its inference key works only during sessions, as every key does. Decision 13.
- HA5. A student has an SSH client and can install one program from AWS, the Session Manager plugin, on macOS, Linux or Windows `[E37]`.
- HA6. What must outlive a host is in a git remote. The platform backs nothing up.
- HA7. "Manage their lifecycle policy" is read as: a student sets a host's end at its launch, moves it sooner or later while the host runs, and ends the host at once. There is no policy beyond the end: no idle rule, no schedule, no default kept per student.

### Non-goals

- A development-environment product: no web IDE, no synchronized dotfiles, no workspace prebuilt per repository.
- Persistent home directories, snapshots, or stopping and resuming a host.
- Hosts with a GPU, or a second instance family.
- Holding or brokering a student's GitHub or model credentials.
- Filtering what a host may reach on the internet.
- Access from the internet to anything a host serves: a student reaches a port of a host through SSH forwarding.
- Detecting idleness: a host ends at its time, busy or not.

## 2. Architecture

```mermaid
flowchart LR
  subgraph student[Student machine]
    C[rhi host<br/>up, ls, set, rm]
    S[ssh<br/>through rhi host proxy]
  end
  ADM[Instructor<br/>admin CLI]
  subgraph edge[Public subnets, existing]
    ALB[Public ALB]
    NAT[NAT gateway]
  end
  subgraph ctrl[On request, or every minute]
    API[Hosts API<br/>Lambda, the only launcher]
    SW[Sweeper<br/>Lambda, the only terminator]
    DDB[(DynamoDB<br/>hosts table, keys table)]
  end
  subgraph hosts[Private subnets: hosts, while they last]
    H1[Host<br/>seat group of one student]
    H2[Host<br/>same seat]
  end
  SSM[Session Manager]
  EIC[EC2 Instance Connect]
  IMG[Image Builder<br/>one image]
  GW[Gateway<br/>existing]
  NET((Internet))

  C -- HTTPS + API key --> ALB
  ALB --> API
  API --> DDB
  API -- RunInstances --> H1
  API -- a key for 60 s --> EIC
  EIC --> H1
  API -- StartSession --> SSM
  S -- the session, handed over --> SSM
  SSM -- the agent's outbound channel --> H1
  SW -- read --> DDB
  SW -- TerminateInstances --> H1
  ADM -- close, open, remove --> DDB
  IMG -- image --> H1
  H1 -- every port, both ways --- H2
  H1 -- claim, then inference with the host key --> NAT
  NAT --> NET
  NAT --> ALB
  ALB --> GW
```

| Component | AWS service | Runs when | Why this service |
| --- | --- | --- | --- |
| Hosts API | Lambda behind the public ALB, under `/hosts` | on request | The key issuer's shape: separate privileges from the data path, nothing running at rest |
| Sweeper | Lambda, reserved concurrency 1, run every minute and after each command | always, cents | One terminator; pure decision logic, as the scaler's |
| Hosts | EC2 instances from one launch template | while a student has one | Docker, `sudo`, SSH and a known price; section 16 says what each managed alternative lacks |
| Image | EC2 Image Builder | during a deployment that changes the recipe | Builds, tests and replaces the image declaratively `[E39]` |
| State | DynamoDB on demand: the hosts table | always, cents | Transactions and conditional writes for the maximums; nothing to run |
| Key push | EC2 Instance Connect | at each connection | A key usable for 60 seconds; no key is kept on the host `[E36]` |
| Connection | Systems Manager Session Manager | while a student is connected | Reaches a private instance over the agent's outbound channel `[E37]` |
| Seat groups | Security groups, one per student seat | always, free | Isolation between students is in the template, where a policy test reads it |
| Egress | The existing NAT gateway | always, existing | One address out, and no public address on a host |

Neither function runs in the VPC, so the sweeper works while `parked` has removed the NAT gateway. The subsystem adds no load balancer, no container, no schedule per host, no queue, no bucket and no parameter per host.

## 3. Life of a host

```mermaid
sequenceDiagram
  participant C as rhi host (student)
  participant A as Hosts API
  participant T as Hosts table
  participant E as EC2
  participant H as Host
  participant S as Sweeper
  C->>A: POST /hosts: medium, named web, for one hour
  A->>T: one transaction: the row, the student's count, the class's vCPUs
  A->>E: RunInstances from the launch template, the launch ID as client token
  A-->>C: launching
  E->>H: boot from the baked image
  H->>A: POST /hosts/claim: the one-time token, the SSH host key
  A->>T: claimed, and a host key in the keys table
  A-->>H: the host key
  C->>A: GET /hosts, every three seconds
  A-->>C: ready
  C->>A: POST /hosts/web/connect: the student's public key
  A->>H: push the key for 60 s, open a session to port 22
  A-->>C: the session
  C->>H: SSH, carried by Session Manager
  Note over C,H: the student works, starts agents in tmux, disconnects
  S->>T: read, every minute and after each command
  S->>E: TerminateInstances once the end has passed
  S->>T: revoke the host key, give the counts back, delete the row
```

A host is in one of three states, and a host that has ended has no row:

| State | Meaning | Leaves it when |
| --- | --- | --- |
| `launching` | The row is written and the instance is asked for | The host has claimed its key and its Session Manager agent is online: `ready`. Or `ready_timeout` passes: the sweeper ends it |
| `ready` | The student can connect, and the host's key works | Its end passes, the student removes it, or its key is revoked |
| `ending` | The sweeper has asked EC2 to terminate the instance | EC2 reports it terminated: the row is deleted |

A request that cannot be served is answered at once with one cause of a fixed list (section 8). Nothing waits in a queue: a launch either has its instance asked for within the request or is refused with its cause.

## 4. Lifecycle, sizes and maximums

### 4.1 One launcher, one terminator

If a student's command, a schedule per host, an alarm and the host itself could each end a host, or if more than one function could start one, they would race, and no test could say what the fleet's size will be. So, as with the scaler (system design, section 5.1), each act has one writer. The **hosts API** is the only principal that starts a host. The **sweeper** is the only one that terminates one. A student's `rm` and the instructor's `close` do not terminate anything: they write the row or the class record and ask the sweeper for a run, as a session command asks the scaler for one.

**A launch** is five steps, and each can be repeated safely:

1. The API authenticates the key and refuses a host's own key. It checks that launches are open, that the name is free and well formed, and that the lifetime is within bounds.
2. One DynamoDB transaction writes the host's row in state `launching` with a new launch ID, raises the student's count for that size on the condition that it is below its maximum, raises the class's vCPUs on the condition that the sum stays within `max_vcpus`, and gives the student a seat (section 7) if they hold none. A condition that fails is a refusal with its cause: `host_limit`, `class_limit` or `name_taken`.
3. The API calls `RunInstances` with the launch template, the size's instance type, the seat's security group, one private subnet, the tag `rhi-host` set to the launch ID at creation, the launch ID as the call's client token, and user data that holds the endpoint's address and a one-time claim token (section 6.3). A call repeated under the same token starts no second instance in the same zone `[E41]`.
4. If the zone has no capacity, the API tries the next; a student's hosts are placed in the zone of their first one when it has capacity, so that traffic between them stays in one zone. If every zone refuses, or the account's quota does, a second transaction takes the row and the counts back and the answer is `capacity_unavailable`. A throttled call is retried for up to 20 seconds, then answered `busy` `[E40]`.
5. The API answers `launching`, and the CLI polls until the host is `ready` or has failed. The API marks a host `ready` at the first poll that finds it claimed and its Session Manager agent online; the sweeper does the same at its next run, for a student who stopped waiting.

**The sweeper** runs one invocation at a time: every minute, and once more when a command has asked for it. It reconciles: each run reads the same inputs and brings the instances to what the rows say.

| Input | Source |
| --- | --- |
| The rows, the students' counts and the class record | The hosts table |
| The instances that carry the tag `rhi-host`, and their state | EC2. Its answer lags a launch by seconds, hence the two-minute grace in the rules below |
| Whether each host's key is revoked | The keys table |
| The ready timeout, the lifetime bounds, whether the deployment is parked | Configuration |
| The time | Its own clock |

The decision is a pure function of those inputs, so it is unit-tested exhaustively without AWS: a host whose end has passed, one that never became ready, a row without an instance, an instance without a row, two instances for one launch, a revoked key, a parked deployment.

| Case | Rule |
| --- | --- |
| A host whose end has passed | End it: terminate the instance, revoke its key, mark the row `ending` |
| A `launching` host that is not `ready` within `ready_timeout`, 10 minutes | End it, and count a failed start |
| A host whose key is revoked | End it. `rhi revoke --all` and an admin's revocation therefore end a student's hosts within a minute, with no path of their own to EC2 |
| An `ending` row whose instance EC2 reports terminated, or no longer knows | In one transaction, delete the row and give back its counts, and the student's seat when it was their last host |
| An instance tagged `rhi-host` with no row, or a second instance for one launch ID, older than two minutes | Terminate it. This is a launch whose row was taken back, or a call repeated into another zone `[E41]`. Of two instances for one launch, the one the row names stays, or the older when the row names none |
| A `launching` row with no instance after two minutes | Delete it and give back its counts |
| The deployment is parked, or launches were closed with `--now` | Every host's end has passed |

Each launch and each end is one transaction that writes the row and moves the two counts together, so the counts cannot drift from the rows. The sweeper still compares them at every run and reports a difference as a metric.

**What stays outside the sweeper,** so that a broken sweeper cannot cost money unseen: an alarm when it has not completed a run for five minutes; an alarm when the oldest host is older than the eight hours and a margin, which catches a sweeper that runs and fails to end; a timer on each host that powers it off eight hours and five minutes after its boot, which terminates it because the launch template sets the instance's shutdown behaviour to `terminate` `[E41]`; the class cap in the transaction; the account's vCPU quota; and a runbook that terminates every instance carrying the tag. The on-host timer guards against a sweeper that is broken, not against a student: a student has `sudo` and can disable it.

### 4.2 Expiry

- **Every host has an end, set at its launch.** The default lifetime is one hour. `rhi host up --for <length>` sets another, from 10 minutes to 8 hours.
- **The student moves it.** `rhi host set <name> --for <length>` puts the end that length from now, sooner or later than it was. `--max` puts it at the latest moment allowed. The change is a conditional write: it is refused with `not_ready` once the sweeper has begun to end the host, so an end that has passed is never taken back.
- **The latest moment is eight hours after the launch.** No command moves an end past it, and the API refuses one that tries with `lifetime_limit`. The bound is counted from the launch, not from the command, for three reasons: it is the plainest reading of the requirement, it makes eight hours of the largest allowed fleet the most a student can spend in one stretch, and the host can enforce it on itself with no network (section 4.1). A longer task is a second host. Decision 11 is the other reading.
- **The end is the end.** The sweeper terminates the instance within a minute of it. Nothing drains and nothing is saved: the root volume is deleted with the instance `[E41]`. What an agent had not pushed is lost.
- **The host warns.** Ten minutes and two minutes before its end, a host writes a message to every terminal on it; it learns its end by asking the API every five minutes with its own key. `rhi host ls` shows the time left, and `rhi host ssh` prints it at each connection.
- **There is no idle rule.** An agent that waits ten minutes for a model looks idle. The end is a time the student chose.

### 4.3 Sizes

One family, so one image, one architecture and one quota. The family is `m7i-flex`: Intel x86-64, 4 GiB of memory per vCPU, the cheapest current general-purpose Intel family `[E40]`.

| Size | Instance type | vCPU | Memory | Price an hour | Default maximum per student |
| --- | --- | --- | --- | --- | --- |
| `small` (the default) | `m7i-flex.large` | 2 | 8 GiB | $0.0958 | 3 |
| `medium` | `m7i-flex.xlarge` | 4 | 16 GiB | $0.1915 | 2 |
| `large` | `m7i-flex.2xlarge` | 8 | 32 GiB | $0.3830 | 1 |
| `xlarge` | `m7i-flex.4xlarge` | 16 | 64 GiB | $0.7661 | 0: not offered until the owner raises it |

Every size has the same disk: a 30 GiB encrypted gp3 root volume, about a third of a cent an hour.

A flex instance has a CPU baseline of 40% and can run at full speed 95% of the time over 24 hours `[E40]`. A host that mostly waits for a model and for tests fits that; AWS points work with high sustained CPU to the plain family, and `m7i` is the lever, 5% dearer at the same sizes. Graviton would be about 15% cheaper and is decision 17: the image, the harnesses' builds and whatever the students compile would all have to be for ARM.

### 4.4 Maximums and fleets

- **A maximum per student and per size:** by default 3 small, 2 medium, 1 large. A student at all three runs six hosts and 22 vCPUs, for $1.07 an hour with their disks.
- **A cap for the class:** `max_vcpus`, 96 by default, which is 48 small hosts or 24 medium ones. A student also needs a seat (section 7), and a launch that finds none free is refused as the cap is, with `class_limit`. The hosts API reads it and the maximums per student from its function's environment, which is in the synthesized template: an invariant in `tests/policy/` holds them there under a ceiling of its own, as it holds each pool's maximum under the fleet cap, so that raising one is a reviewed change.
- **The account's quota above both.** New accounts may run 5 vCPUs of standard On-Demand instances `[E40]`. The owner asks for the class cap plus what the mock pool and an image build use (section 10.6).
- **The checks are atomic** (section 4.1). IAM cannot count instances, and a count read from EC2 lags, so two launches at once would both pass `[E41]`. `[S17]` races twenty launches against a maximum of three.
- **A fleet is hosts with names.** `rhi host up --name runner --count 3` launches `runner-1` to `runner-3`, each its own row and its own call, all or as many as the maximums allow. The name is the purpose: `web`, `db`, `runner-2`. Hosts launched without one are `h1`, `h2` and so on. The platform has no notion of a group beyond the student's seat: every host of a student reaches every other (section 7).
- **No exception per student** in the first version. A student who needs more is given it by a change of the defaults for all, which is one reviewed number.

## 5. Image and boot

### 5.1 One image, baked

The image is Ubuntu 24.04 LTS for x86-64 with everything installed:

- the harnesses the course uses, each at a pinned version: Claude Code, Codex CLI, OpenCode, Pi;
- the `rhi` CLI of the same commit;
- git, the GitHub CLI, `tmux`, Docker Engine with Compose, Node.js, Python and uv, and a compiler toolchain;
- the Session Manager agent at a pinned version, and EC2 Instance Connect, both of which Ubuntu's image already carries `[E36][E37]`;
- two small units of this project (section 5.2), and an `sshd` configuration that accepts keys only.

**EC2 Image Builder builds it, as a resource of the hosts stack** `[E39]`. The recipe's components are files in the repository. A change to them replaces the image resource: the deployment starts a build instance, runs the components, snapshots it, starts a second instance from the new image, and runs a test component on it that checks the agent, Instance Connect, the `sshd` settings and that each harness starts. The launch template reads the new image's ID from that resource, so it changes only once the image exists and has passed. This is a different mechanism from the GPU image's parameter and promotion job (system design, section 4.3), for a different problem: that job guards a driver published by AWS, this image is built from this repository.

- **A failed build fails the deployment, and the previous image stays.** That the stack waits for the build and its tests, and fails with them, is seen in the resource provider's source and in one AWS guide, and is not stated in the resource's documentation `[E39]`. `[S15]` confirms it under the bounded deployment role before anything depends on it.
- **The hosts stack deploys last.** A deployment that changes the recipe takes an estimated 20 to 60 minutes longer, and one that fails does so after the endpoint's own stacks are in place.
- **One image exists at a time.** The image resource's deletion settings remove the replaced image and its snapshot `[E39]`. No lifecycle policy, no pipeline of images, no parameter.
- **No service-linked role is needed.** Image Builder creates one at an account's first image unless the image names an execution role; the stack gives it one, which the permissions boundary allows, where creating a service-linked role is denied to the deployment `[E39]`. `[S15]` confirms.
- **The base is pinned.** The recipe names Ubuntu's image by version, never "latest", so a rebuild changes only what a pull request changed. Raising the base, the agent or a harness is a pull request that moves a pin.
- **A deployment replaces no host.** A running host keeps the image it started from, for the hours it has left. Hosts therefore need no deployment hold of their own, and the pipeline's existing wait during sessions (system design, section 5.6) is untouched.

**Nothing is installed at boot.** Installing at boot is what turns 28 seconds into 63 to 68 `[E35]`, and it makes every launch depend on five package registries being up. A student installs what a project needs after connecting, as on any machine.

### 5.2 What happens on a host

The launch template requires IMDSv2 with a hop limit of 1, which keeps the role's credentials from a container on the host's bridge network `[E38]`, gives no public address, attaches the hosts' instance profile, encrypts the root volume and deletes it on termination, and sets the shutdown behaviour to `terminate`. Tags are set at creation only: `rhi-host`, the launch ID, and the seat. No tag carries the student's alias or handle, and no role may change a tag on a running host. Two units run:

1. `rhi-host-claim`, once, at the first boot. It reads the endpoint's address and the claim token from user data, sends the token and the host's SSH host key to `POST /hosts/claim`, receives the host key, stores it where the CLI stores a key on a machine with no keychain, a file that only `ubuntu` can read, and configures each harness for the endpoint as `rhi login` does on a laptop (system design, section 6.4). The host's SSH keys are generated at this boot, so no two hosts share one.
2. `rhi-host-expiry`. Every five minutes it asks the API for the host's end and writes the warnings of section 4.2; eight hours and five minutes after boot it powers the host off, whatever the API says.

**The instance role can do one thing:** let the Session Manager agent register and open its channels, which is one `ssm` action and four `ssmmessages` actions `[E37]`. It is written out, not AWS's managed policy, for the reason the system design gives for the GPU instances: the managed policy would let a host read the project's parameters. A student has `sudo` and can therefore use the role's credentials; they open nothing else. A host has no access to S3, to ECR, to logs, to metrics or to any table.

A host pushes no metrics and no logs. What the platform knows of a host is what the API and the sweeper did with it (section 9).

### 5.3 The launch-to-ready budget

| Stage | Estimate | Source |
| --- | --- | --- |
| The API: the key, the transaction, `RunInstances` returns | 2 s | The call alone was about 1.5 s in a published benchmark `[E35]` |
| EC2: pending to running | 5 to 7 s | The same benchmark `[E35]` |
| The host: kernel, first boot, `sshd`, the claim | 15 to 25 s | 12 s on a stock Ubuntu in that benchmark; a larger image reads more of its disk from the snapshot on first use `[E35]` |
| The Session Manager agent registers | not documented | `[S12]` measures it. A host is `ready` when it has claimed and its agent is online, whichever comes last |
| The CLI's poll sees `ready` | up to 3 s | The poll interval |
| **Total** | **30 to 45 s** | An estimate; `[S12]` replaces it and passes at 60 s at the 95th percentile |

A new volume reads each block from its snapshot the first time it is used, and that, not the boot itself, is what the published measurements blame for slow starts `[E35]`. Two levers exist and neither is turned on before `[S12]` asks for it: a smaller image, and a provisioned initialization rate on the volume, priced per gigabyte at launch `[E35]`. A reserve of stopped or running instances would be faster still and is what the owner ruled out.

## 6. Access and credentials

### 6.1 SSH, opened by the platform

A student types `rhi host ssh web`, or `ssh rhi-web` after `rhi host ssh-config` has written a stanza for their editor and tools. Both run the system's own `ssh`:

1. `ssh` connects as the user `ubuntu`, with a key pair the CLI created on this installation at its first use, a known-hosts file the CLI keeps, a keepalive, and `rhi host proxy web` as its proxy command.
2. The proxy sends `POST /hosts/web/connect` with the student's API key and the public half of that key pair.
3. The API checks that the key's student owns the host and that the host is `ready`. It pushes the public key to the host through EC2 Instance Connect, for the user `ubuntu`: the host accepts it for new logins for 60 seconds `[E36]`. It opens a Session Manager session to the host's port 22 with AWS's own SSH document `[E37]`. It returns the session and the host's SSH host key, which the host reported when it claimed.
4. The proxy records the host key in the CLI's known-hosts file and hands its input and output to AWS's `session-manager-plugin`, started with the session. From then on the bytes of SSH pass between `ssh` and the host's `sshd` through Session Manager, which sees only what SSH encrypts.
5. The host's `sshd` asks Instance Connect for the keys of `ubuntu`, finds the one just pushed, and admits the login. The connection outlives the 60 seconds; the next connection pushes again.

What this gives:

- **No way in from the network.** A host has no public address and no inbound rule from outside its seat. The Session Manager agent holds an outbound connection, and the session rides it.
- **No standing key.** Nothing in the image and nothing left on a host admits anyone. A key pushed and not used is gone in a minute.
- **Only the host's student.** The API pushes a key and opens a session only for the student in the host's row. A second laptop of the same student works at once, with its own key pair.
- **A host is known before the first connection.** A name can be reused by a new host with new keys. The CLI's known-hosts file, written from what the API returns, replaces the entry, so the student is never asked to trust a fingerprint and never taught to ignore a warning.
- **Ordinary SSH.** `scp`, port forwarding, an SSH agent and editors that work over SSH use the same stanza. `[S13]` tries each.

What it costs:

- **One more program for students.** The plugin is AWS's, Apache-2.0, with installers for Windows, macOS and Linux; it is not a Python package, so the CLI cannot bring it. `rhi host ssh` checks for it and its version and says how to install it `[E37]`.
- **An idle limit.** Session Manager ends a session with no activity after a time set for the whole account, 20 minutes by default and 60 at most. Whether SSH's keepalives count as activity is not documented `[E37]`; `[S13]` measures it. An agent in `tmux` is not affected by a terminal that closes.
- **No record of a session,** by AWS's design for SSH sessions `[E37]`, and by this design's wish (section 9).
- **The owner can connect to any host,** with their own AWS credentials, as to any instance of the account. "Only the student" is among students; the privacy notice says so.

### 6.2 The signing change, and what replaces the hand-off

The hand-off rests on one behaviour: the plugin connects to a session it did not start, on a machine with no AWS credentials. AWS documents the plugin's command form and its inputs; it does not document that split `[E37]`.

In version 1.2.764.0, of November 2025, the plugin began to sign the opening of the data channel with the machine's AWS credentials, and AWS's documentation says earlier versions will stop being supported. Read from the plugin's source: it signs unless the session's address is already signed or signing is switched off by an environment variable, and with no credentials it logs an error and connects unsigned. AWS's sample policies now allow a principal to open the data channel only of sessions it started. No AWS source gives the date at which an unsigned opening is refused; one third-party report gives 28 May 2027 and says the signer must be the principal that started the session `[E37]`.

A student may hold AWS credentials of their own, for something else. The plugin would find them and sign with them, as a principal of another account that started nothing. So the proxy starts the plugin with its credential lookup switched off, by that variable, and every student's machine behaves like one that has none; `[S13]` tries a machine that holds unrelated credentials.

So the unsigned hand-off works today, on the evidence of the source, and should be expected to stop. Three forms of it are tried by `[S13]`, in this order, and the first that passes without resting on an unsigned opening is built:

1. **A signed address.** The API, which started the session, signs the session's address with its own role, and the plugin connects to an address that is already signed. Nothing changes for the student and no AWS credential leaves the platform.
2. **Credentials for one session.** The API assumes a connect role under a session policy narrowed to this host, starts the session with those credentials, and returns them with the session. The proxy passes them to the plugin in its environment, where they come before any credentials of the student's own, and the plugin then signs as the principal that started the session. The student's machine holds, for fifteen minutes, AWS credentials that can open a session to that one host and nothing else. This gives students a narrow AWS identity, which the system design has so far avoided.
3. **No Session Manager.** Hosts sit in the public subnets with a public address each, and at each connection the API admits port 22 on the student's seat group from the address the student connects from, for the minutes the login takes; the key is still pushed by Instance Connect. Plain `ssh`, no plugin. It changes the invariant "no ingress from the internet to instances" into "none but SSH from one address, written by the API", which a template can no longer prove. It is the owner's decision (decision 14), and not taken here.

EC2 Instance Connect Endpoint is not a fourth form: it needs IAM credentials too, and limits a connection to one hour and an endpoint to 20 connections `[E36]`.

### 6.3 The host key

A host needs the endpoint, and must not hold the student's own key: a host is where agents run code from the internet, the student's key outlives the host, and it commands the student's other hosts. So each host gets a key of its own.

- **The claim.** The API puts a random one-time token in the instance's user data and stores its hash in the row. At first boot the host presents it to `POST /hosts/claim`. The API accepts a token once, within ten minutes of the launch, mints the host key and returns it. AWS advises against long-lived secrets in user data, which stays readable on the instance `[E38]`; a token that is spent seconds after boot is not one. Whether AWS's audit trail keeps user data readable is not documented, which is one more reason the token is single-use (section 10.6).
- **What the key is.** A row in the keys table like any student key: the same student, the same alias, the same concurrency limit, an expiry at the host's eight-hour mark, and the host's launch ID where a laptop's key has its installation. The gateway reads it as it reads any key and changes in nothing. Usage from a host is logged under the student, and a host's requests share the student's four concurrent requests with the laptop's, because the gateway counts slots per student.
- **What it opens.** Inference during sessions, and one route of the hosts API, `GET /hosts`, so that a host can list its siblings and learn its own end. It cannot launch, change, remove or connect to a host.
- **Its end.** The sweeper revokes it when the host ends. The gateway's lookup cache keeps a revoked key alive for up to 60 seconds, as for any key.
- **Who writes it.** The hosts API becomes the second writer of the keys table, beside the issuer. DynamoDB's permissions cannot limit it to rows of a certain kind, so the API can do what the issuer can: mint a key for any student. It is reviewed as the issuer is. The issuer's rule of two installations per student counts only keys that carry an installation, a change to it that the first issue names.

### 6.4 The student's own credentials

The platform gives a host its inference key and nothing else. On a host the student signs in to GitHub and, if they wish, to their own model subscription, with the tools' own device flows, as on a new laptop. The guide recommends a fine-grained GitHub token limited to the repositories of the task and with an expiry, because a forwarded SSH agent stops working when the student disconnects and the agents keep running.

A new host is a new machine: the sign-ins are done again. At a default life of one hour this is the friction a class will feel first, and it is the price of keeping nothing (decision 12).

**What remains:**

- **The student's API key now opens their hosts.** Whoever holds it can launch hosts in the student's name and open a shell on those that run. `rhi revoke --all` ends them all within a minute (section 4.1). Decision 18 asks whether a command on hosts should need more than the key.
- **A host runs whatever its student and their agents run, with open egress,** from an address of the owner's account (section 13).
- **A student can read everything on their host:** the host key, which is theirs anyway, and the instance role's credentials, which open nothing.
- **Hosts of one student trust the network between them.** A host that is taken over reaches every port of its siblings. It gets no shell on them: the platform sets up no login from one host to another (section 7).

## 7. Network

- **Placement.** A host has one network interface in a private subnet of the existing VPC, no public address, and one security group: its student's seat. The private subnets hold about four thousand addresses each.
- **Egress is open.** A host reaches any address on any port through the existing NAT gateway. Nothing filters it and nothing inspects it. NAT data is billed by the gigabyte (section 11.1).
- **A seat is a security group that admits only itself.** The stack creates `seats` of them, 48 by default: each has one inbound rule, every port from the group itself, and open egress. A student takes a free seat at their first launch and gives it back when their last host ends. Seats are created by the stack, not at launch, so that every inbound rule there will ever be is in the synthesized template, where the policy test reads it; a function that could create groups could also write a rule that admits the internet. The quotas allow far more `[E38]`.
- **Host to host.** Hosts of one student reach each other on every port and protocol over their private addresses, across zones. Hosts of different students cannot reach each other at all. `rhi host ls` prints each host's private address, on the laptop and on a host. There are no DNS names in the first version.
- **No login between siblings by default.** A host's `sshd` admits only a key pushed for its student, so a host that browses the web holds nothing that opens the host with the GitHub token. A student who wants `ssh` from one host to another adds a key themselves; the guide has the three lines.
- **Nothing else in the VPC admits a host.** Every existing group but the edge's names the group it admits, never an address range: this is read from the network stack, and the system design states only its consequence (section 6.5). A policy test asserts both halves: no group outside the seats admits a seat, and no group admits the VPC's range. The private subnets route S3 through the VPC's gateway endpoint, so a host's own S3 traffic pays no NAT data; the model bucket's policy refuses whatever does not come through that endpoint and grants nothing, and a host's role has no S3 permission, so a host cannot read the weights. `[S16]` tries the paths from a host: a sibling seat, the internal load balancer, a pool instance, a task.
- **A host reaches the endpoint like any client,** by its public name, through the NAT gateway and the public load balancer, with its key.
- **One address for the whole class.** Every host leaves through the NAT gateway's address, which has two consequences:
  - The endpoint's WAF limits requests per address, 2,000 in five minutes, sized for a campus. The NAT gateway's address is known to the stack, so the general rule excludes it and a second rule gives it a limit of its own `[E41]`.
  - Services that ration by address ration the class as one client. Docker Hub gives an unauthenticated address 100 pulls in six hours `[E41]`: a class that pulls images will meet it. The guide says to `docker login`, which counts per account, and to prefer AWS's public gallery for base images.
- **The variant that removes both, and the NAT charge:** hosts in the public subnets, each with its own public address and still no inbound rule from outside the seat. Each host then has its own address towards the world, at half a cent an hour, and pays no NAT data. It gives a host a public address, which the first proposal promised not to; it is decision 20, and the recommendation is to start private.

## 8. Commands

**For students,** authenticated by the API key that `rhi login` stored:

| Command | What it does |
| --- | --- |
| `rhi host up [--size small] [--name <name>] [--for 1h] [--count <n>]` | Launches a host, or `n` of them, waits until each is ready and prints its name, its end and how to connect; or names the cause |
| `rhi host ls` | Lists the student's hosts: name, size, state, private address, time left. On a host, it lists the same with the host's key |
| `rhi host set <name> --for <length>` or `--max` | Moves the host's end: that length from now, or to the eight-hour mark; `--all` for every host |
| `rhi host rm <name>…` or `--all` | Ends hosts now |
| `rhi host ssh <name> [-- <command>]` | Connects, or runs one command |
| `rhi host ssh-config` | Writes a stanza for `rhi-*` into a file of the CLI's, and says which line includes it from the student's SSH configuration |
| `rhi host proxy <name>` | What `ssh` runs to open the connection; not typed by hand |

**For the instructor,** in the admin CLI, with the instructor's own AWS credentials as for sessions:

| Command | What it does |
| --- | --- |
| `rhi_admin host ls` | Every host: alias, name, size, state, age, time left; the vCPUs in use against the cap |
| `rhi_admin host rm <alias> [<name>]`, or `--all` | Ends a student's hosts, one of them, or every host |
| `rhi_admin host close [--now]` | Refuses new launches; with `--now`, also ends every host |
| `rhi_admin host open` | Accepts launches again |

`close` and `open` write the class record; `rm` writes rows; each asks the sweeper for a run. None calls EC2.

**Causes.** The hosts API answers an error with one cause and one fixed sentence, as the gateway does and for the same reason: students paste errors into public issues, so no error carries text from AWS (system design, section 5.3). Four causes are the gateway's own.

| Cause | Status | Meaning |
| --- | --- | --- |
| `invalid_key` | 401 | The key is missing, not valid, or a host's key on a route it does not open |
| `not_found` | 404 | No such route, or the student has no host of that name |
| `request_refused` | 400 | A malformed body, name, size or length |
| `lifetime_limit` | 400 | The end asked for is past the eight-hour mark, or the length is under the minimum |
| `name_taken` | 409 | The student already has a host of that name |
| `not_ready` | 409 | The host is not ready yet, or is ending; `Retry-After` |
| `host_limit` | 429 | The student is at the maximum for that size |
| `class_limit` | 503 | The class is at its cap |
| `hosts_closed` | 503 | Launches are closed |
| `capacity_unavailable` | 503 | AWS has no instance of that size in any zone, or the account's quota is reached; `Retry-After` |
| `busy` | 503 | The launch was throttled; `Retry-After` |

The API rejects a malformed key before any read, has reserved concurrency, and limits launches per student per minute, as the issuer limits issuances.

## 9. Observability and privacy

**Metrics** go to Managed Prometheus, pushed by the API and the sweeper as the scaler pushes its own: hosts by size and state; vCPUs in use and the cap; launches and refusals by cause; the time from launch to ready; failed starts; connections opened; the sweeper's last completed run; the age of the oldest host; the difference between the counts and the rows. One series is per student, hosts running by alias and size, and it exists only in Prometheus (system design, section 6.6). A **Hosts** dashboard shows them, with the NAT gateway's bytes beside them.

**Alarms** are in CloudWatch, so that they work when Grafana is down: the sweeper has not completed a run for five minutes; the oldest host is past eight hours and a quarter; the vCPU-hours of the last 24 hours are over a threshold; the API's errors. The sweeper publishes three numbers to CloudWatch for them at each run, none of them per student: that it completed, the age of the oldest host, the vCPUs in use.

**Records.** Each launch, change of end, connection and end is one structured line in the API's or the sweeper's log group: the alias, the host's name, the size, the instance's ID and private address, the time. This is what attributes an abuse report to a student after the host is gone. It is usage metadata about a student and is kept as the rest is, to the course end plus 90 days.

**What is not kept.** Nothing typed or shown in a session: Session Manager does not log SSH sessions, and the design adds no logging of its own. No file of a host: the disk is encrypted and deleted with the instance. No record of what a host connected to: VPC flow logs stay off (decision 21). A host sends no metrics, so the platform does not know what runs on it.

**What changes for the student, and goes in the privacy notice:** that launches and connections are logged under their alias; that the owner of the account can connect to a host and read its disk while it runs; that a host's traffic leaves from the course's address. The Class live dashboard, which is projected, shows nothing about hosts.

The admin CLI's export and erase cover the hosts' records.

## 10. Delivery

### 10.1 Repository layout

```
src/rhi/hosts/               the hosts stack: table, seats, image, launch template, API, sweeper, alarms
services/hosts/              the hosts API, the sweeper and its decision function
services/hosts/image/        the image recipe's components and its test component; the two on-host units
services/common/             the host causes, the host row and the host key, beside the existing records
client/                      rhi host: up, ls, set, rm, ssh, ssh-config, proxy
admin/                       rhi_admin host: ls, rm, close, open
dashboards/                  the Hosts dashboard
tests/unit/hosts/            the API's rules and the sweeper's decision
tests/synth/, tests/policy/  assertions and invariants over the hosts stack
spikes/                      S12 to S17
docs/                        the student guide's chapter, the privacy notice, two runbooks
```

### 10.2 IAM, and the protected tests that change

Beside the hosts' own instance role (section 5.2), four roles do the work, and each is written out with no wildcard on a resource it can name:

| Role | May |
| --- | --- |
| Hosts API | Run instances, only from the hosts' launch template, only of the four instance types, only into the private subnets and the seat groups, only with the tag `rhi-host` at creation; pass the hosts' instance role and no other; push a key to an instance that carries the tag, for the user `ubuntu`; start a session with the SSH document on an instance that carries the tag; read and write the hosts table; read the keys table and write host keys to it; read the agent's state; ask the sweeper for a run |
| Sweeper | Terminate instances that carry the tag `rhi-host`; describe instances; read and write the hosts table; revoke in the keys table |
| Image execution role | What Image Builder needs to run one build in the hosts' subnets: start and end its build and test instances, create the image and delete the one it replaces |
| Build instance role | What a build or test instance needs: the agent's channels, reading the recipe's components and Image Builder's own tooling, writing the build's log. It is written out, because the invariant admits no AWS managed policy on an instance role, where AWS's guide attaches two `[E39]`; `[S15]` confirms a build runs under it |

No role can stop, start or modify a host, change a tag or a security group, or create a launch template. The conditions these policies rest on are documented `[E36][E37][E41]`. The instructor's commands run with the instructor's own credentials, as the session commands do: they write the hosts table and ask the sweeper for a run.

These invariants bind today and must change, each named by the issue that changes it and approved as a protected change:

| Test | Today | With hosts |
| --- | --- | --- |
| `tests/policy/test_pipeline.py` | No role but the promotion job's may start an instance | Also the hosts API, only under the conditions above, and the image's execution role, only for a build |
| `tests/policy/test_single_writer.py` | One writer of a pool's size | Also: one role starts hosts, one role terminates them |
| `tests/policy/test_fleet_cap.py` | The GPU fleet's cap | Also `max_vcpus` and the per-student maximums |
| `tests/policy/test_no_public_ingress.py` | No group but the edge admits every address | Also: a seat admits only itself; no group outside the seats admits a seat; no group admits the VPC's range |
| `tests/policy/test_instance_role.py` | The pools' instance role | Also the hosts' role, with its five actions, and the build instance's |
| `tests/policy/test_stateful_resources.py`, `stateful_logical_ids.json` | The stateful resources and their logical IDs | Also the hosts table |
| `tests/policy/test_iam_wildcards.py`, the acknowledged findings | No wildcard IAM | Whatever EC2, Systems Manager and Image Builder force to `*`, such as describing instances and reading the agent's state, each acknowledged with its reason |

Two invariants bind the hosts stack as they are, with no change: `tests/policy/test_retention.py`, which wants a retention on every log group and no alarm or metric with a dimension per student, and `tests/policy/test_trust.py`.

The bootstrap policies do not change: the permissions boundary allows what these roles are given and denies creating a service-linked role, which is why the image has an execution role (section 5.1).

### 10.3 Verification

After a deployment, the pipeline's verify step does with hosts what it does with the endpoint (system design, section 8.2), with the canary's key and through the public API: it launches one small host, waits for `ready`, connects with SSH and runs one command, calls the mock pool from the host with the host's key during the session the step already books, removes the host and sees it gone. The step's build has AWS credentials of its own, which a student's machine has not: it connects through the same proxy, which keeps the plugin from using them (section 6.2), so that what is verified is the student's path. It costs under a cent and adds about two minutes. Its statuses use the fixed vocabulary; nothing AWS said is published.

### 10.4 `parked`, and deployments

`parked` removes what costs money at idle, and for hosts it removes the way to launch: the API goes with the load balancer, and the image and the launch template are removed, since a build needs the NAT gateway that `parked` also removes. The table, the seats and the sweeper stay; the sweeper, which runs outside the VPC, treats every host's end as passed and terminates what is left. Unparking builds the image again, which makes it an estimated 20 to 60 minutes longer. Keeping the image while parked would cost under a dollar a month and need a rule that no deployment builds one while parked; decision 23.

### 10.5 Amendments to the system design

Accepting this design changes these statements of the system design, which the ADR records:

| Section | Today | Becomes |
| --- | --- | --- |
| 4.3 | "Instances have no public IP and no SSH"; "User data holds no settings" | True of pool instances. A host accepts SSH through Session Manager from its student, and its user data holds an address and a one-time token |
| 5.1, 8.4 | Only the promotion job starts an instance | The hosts API starts hosts; the sweeper terminates them |
| 6.4 | One key per installation, the issuer the only writer; the key gives inference "and nothing else" | Also one key per host, written by the hosts API; the student's key also commands their hosts |
| 6.5 | One per-address WAF rule | A separate limit for the NAT gateway's address |
| 6.6 | What is kept | Also the hosts' records; what the owner can reach |
| 8.1, 8.2 | The layout; what verification does | Section 10.1 and 10.3 here |
| 11.2, 11.3 | What `parked` removes; the guardrails | Section 10.4 and 11.3 here |
| 17 | The defaults | Section 17 here |

### 10.6 What the owner does once

1. Ask for the quota "Running On-Demand Standard instances" to be raised to 112 vCPUs at the defaults: the class cap of 96, and a margin of 16 for what else runs under the same quota, which is the mock pool's instances and an image's build and test instances `[E40]`. The margin is a round number, to be set from what the account shows in use. Capability: the account's Service Quotas. It is done when `aws service-quotas list-service-quotas --service-code ec2` shows the new value for that quota.
2. Read the AWS Health notice on Session Manager's signed data channel in the account, and record the date it gives in decision 14. Capability: the account's Health dashboard.
3. Open one `RunInstances` event of a host in CloudTrail and read `requestParameters.userData`: whether it is redacted is not documented `[E38]`. Capability: read access to CloudTrail. The claim token is single-use either way; the observation goes into the evidence.
4. Start the spike jobs S12 to S17 from the pipeline, as the earlier spikes were, and connect once by hand from macOS and from Windows for `[S13]`.
5. Decide the open decisions of section 15 that a phase waits for; the rollout table names them.

## 11. Cost

Prices are US East list prices `[E40]`. Every figure that rests on how students will use hosts is an estimate.

### 11.1 Host time

| Size | An hour | The default hour, with its disk | Eight hours, with its disk |
| --- | --- | --- | --- |
| `small` | $0.0958 | $0.10 | $0.79 |
| `medium` | $0.1915 | $0.19 | $1.56 |
| `large` | $0.3830 | $0.39 | $3.09 |
| `xlarge` | $0.7661 | $0.77 | $6.16 |

- **A plausible course.** Twenty students who each run one medium host for two hours in each of the five sessions use 200 host-hours: about $39.
- **A student's worst case.** Every size at its maximum for eight hours: $8.59 with the disks, and then the hosts are gone.
- **The class's worst case.** The cap of 96 vCPUs held full: $4.60 an hour of instances, and at most $4.76 with their disks, when all of it is small hosts. That is $114 a day and about $3,420 over thirty days. Only a class that relaunched everything every eight hours, day and night, reaches it.
- **Data through the NAT gateway** is $0.045 a gigabyte `[E40]`. A host that pulls 10 GB of images and packages pays $0.45, more than four hours of a small host. The dashboard shows the NAT gateway's bytes for that reason.
- **A stopped host would cost** its volume: $2.40 a month for 30 GiB, per host kept `[E35]`. This design keeps none.

### 11.2 What does not scale to zero

| Item | A month | Note |
| --- | --- | --- |
| The image's snapshot | $0.50 to $1.50 | An estimate from the image's size; zero while parked |
| The sweeper | cents | 43,800 short runs; it also runs while parked |
| The hosts table, logs, four alarms | under $1 | On demand |
| Seats, launch template, the API at rest | $0 | |

About a dollar a month, against the endpoint's $150 (system design, section 11.2). An image build is two small instances, one to build and one to test, for under an hour between them: under twenty cents, an estimate. The verification's host is under a cent per deployment.

### 11.3 Guardrails

As for the endpoint, nothing here stops a class on its own because of cost: the owner decides, and the system makes sure they see.

- **Time:** every host ends, at most eight hours after its launch, by the sweeper and, failing it, by the host itself.
- **Number:** the maximums per student; the class cap, held by a policy test; the account's quota.
- **Sight:** an alert when the vCPU-hours of the last 24 hours pass a threshold; the Hosts dashboard; AWS Budgets alerts, which exist already.
- **Switches:** `rhi_admin host close --now`, and `parked`.

## 12. Why this will work

| Mechanism | Evidence | Still assumed |
| --- | --- | --- |
| A baked image is at a prompt in tens of seconds | Third-party measurements of comparable launches `[E35]` | The figure for this image and this family, and how long the agent takes to register: `[S12]` |
| SSH to a private instance through Session Manager | Documented, with AWS's SSH document `[E37]` | Idle behaviour, transfer speed, editors: `[S13]` |
| A plugin with no credentials uses a session the platform opened | The command form is documented; the unsigned connection is read from the plugin's source `[E37]` | That it works on the three systems, and which signed form replaces it: `[S13]` |
| A key pushed by Instance Connect is good for 60 seconds | Documented; preinstalled on Ubuntu `[E36]` | That the baked `sshd` settings keep it working: `[S14]` |
| The stack builds the image and fails with it | The resource and its test stage are documented; the waiting and the failing are read from the provider's source `[E39]` | `[S15]`, under the bounded role |
| No service-linked role with an execution role | Documented since June 2026 `[E39]` | `[S15]` |
| Maximums by a DynamoDB transaction | The mechanism the system design uses for its counters | Under a race: `[S17]` |
| A repeated launch starts no second instance | Documented for one zone; another zone can start one `[E41]` | That the sweeper ends the duplicate: `[S17]` |
| A group that admits only itself isolates a seat | Documented behaviour of security groups `[E38]` | Every path from a host: `[S16]` |
| A host that powers off is terminated | Documented `[E41]` | — |
| The roles' conditions | Documented `[E41]` | That EC2 accepts the launch under them, tried by the first deployment's verification |

### Validation spikes

Each runs as a pipeline job the owner starts, on the smallest size, and records what it measured under `docs/measurements/`. S12, S13 and S15 can change the design and run first.

| ID | Question | Pass | If it fails |
| --- | --- | --- | --- |
| S12 | How long from `rhi host up` to a prompt, per stage, on each size; when is the agent online | 95th percentile under 60 s over 30 launches spread over a day | A provisioned initialization rate on the volume, then a smaller image `[E35]`; if still slow, the guide states the measured figure. Not a reserve: the owner ruled it out |
| S13 | Does the hand-off work with no AWS credentials on the student's machine, and on one that holds unrelated credentials: unsigned, with a signed address, with credentials for one session; on macOS, Linux and Windows; does a keepalive hold a quiet connection; do `scp`, forwarding and an editor over SSH work; how fast is a 1 GB copy | One form that does not rest on an unsigned opening works on the three systems with the current plugin; a quiet connection stays up an hour | The next form of section 6.2; if none, the public-address path, which is the owner's decision |
| S14 | Does the baked `sshd` admit a key pushed for `ubuntu`, and refuse it after 60 seconds; does each host have its own host key | Both | Fix the image's settings. Fallback: the claim returns the student's public keys and the host installs them |
| S15 | Under the bounded deployment role: does the stack wait for the image and fail when its test fails; is a service-linked role created; does the build work with the written-out build role; how long is a build | The stack fails, the previous image stays, no service-linked role appears, the time is recorded | An Image Builder pipeline started by the deployment's last step, writing the image's ID to a parameter that the launch template resolves `[E38]`; the owner creates the role once |
| S16 | Do two hosts of one student reach each other on any port; can a host reach another seat, the internal load balancer, a pool instance or a task | Yes; and no for each | A missing or extra rule is a defect of the stack: fix and run again |
| S17 | Twenty launches at once against a student's maximum and against the class cap; a launch repeated after a timeout | Never more hosts than the maximum; a duplicate is ended within two minutes | Fix the transaction; the case is first reproduced against a local DynamoDB |

## 13. Risks

| Risk | Likelihood | Effect | Response |
| --- | --- | --- | --- |
| AWS refuses unsigned data channels before the hand-off has a signed form | Certain in time; the date is not published | No student can connect | `[S13]` before any issue; the forms of section 6.2; the owner reads the Health notice (section 10.6) |
| A student or an agent misuses open egress: scanning, mining, spam | Low to medium | An abuse report against the account that also runs the class's GPUs; AWS can restrict an account | The records attribute a host to a student; `host rm`, `host close --now`; the maximums; decision 19 weighs a separate account |
| A student's API key is stolen | Low | A shell on that student's running hosts, and whatever tokens are on them | `rhi revoke --all` ends the hosts; fine-grained tokens with an expiry; decision 18 |
| Work is lost at the end of the hour | Likely in the first class | Uncommitted work and the sign-ins are gone | The warnings; `--for` at launch; the time left at each connection; the guide; decisions 11 and 12 |
| Docker Hub's anonymous limit, shared by the class | Likely on a day that pulls images | Pulls refused for up to six hours | `docker login`; AWS's public gallery; the public-address variant (decision 20) |
| The vCPU quota is not raised in time | Medium: the default is 5 | Launches answer `capacity_unavailable` | The owner asks before phase H1; an alarm on refusals |
| The sweeper does not run, or runs and cannot end | Low | Hosts outlive their end | Two alarms; the host's own power-off at eight hours; the cap; a runbook |
| An image build fails or takes an hour | Medium at first | That deployment fails late or runs long; hosts keep the previous image | The hosts stack is last; the test component; `[S15]` |
| No capacity for the family in any zone | Low | `capacity_unavailable` | Zones in turn; `m7i` as a second type is one setting |
| Sustained CPU on a flex instance | Low | Slower builds past the baseline | `m7i`, 5% dearer |
| Cost, with no allowance | Medium | Up to $114 a day at the cap | The alert on vCPU-hours; `host close`; the cap is one reviewed number |
| The idle limit closes quiet terminals | Medium | A terminal closes; agents in `tmux` go on | The keepalive; `[S13]`; the account's limit raised to 60 minutes, which is the owner's setting |
| The harnesses in the image go stale | Certain over weeks | Students update them on each new host | A pull request that moves the pins rebuilds the image |
| The hosts API can mint keys | Low | A defect there is a defect in authentication | Reviewed as the issuer; its role is in the policy tests; its routes are few and closed |

## 14. Rollout

| Phase | Delivers | Exit criteria |
| --- | --- | --- |
| H0 | Spikes S12 to S15; the quota; the ADR that accepts this design and amends the system design | The measurements are recorded; the form of the hand-off is chosen; decisions 11 to 14 are given |
| H1 | The hosts stack without access: the table, the seats, the image, the launch template, the API's `up`, `ls`, `set` and `rm`, the sweeper, the maximums, the admin commands, metrics and alarms, the amended policy tests | `scripts/check.sh all`; the verification launches a host and sees it end; S16 and S17 pass |
| H2 | Access and the host key: `connect`, `claim`, `rhi host ssh` and `ssh-config`, the harnesses configured on the host; the student guide and the privacy notice | The verification connects and reaches the mock pool with a host's key; the owner connects from macOS and from Windows |
| H3 | The first class with hosts: the Hosts dashboard, the runbooks, the WAF rule for the NAT gateway's address | A session in which students launch hosts; launch-to-ready and refusals read from the dashboard |

## 15. Decisions for the owner

**Settled** (by the owner, on 2026-12-07):

| # | Decision | Settled as | Where |
| --- | --- | --- | --- |
| 1 | Hosting | Personal EC2 hosts, the first option of the proposal | 2 |
| 2 | Allowance | None: no weekly allowance | 4.4, 11 |
| 3 | Reserve | None: no hosts in reserve | 4, 5 |
| 4 | Credentials | A host gets its inference access and nothing else; no brokering of GitHub or model credentials | 6.3, 6.4 |
| 5 | Egress | A host pulls from the internet as it wants | 7 |
| 6 | Host to host | Hosts communicate with each other | 7 |
| 7 | Expiry | One hour by default, up to eight | 4.2 |
| 8 | Access | SSH | 6.1 |
| 9 | Commands | The CLI lists a student's machines and manages their lifetime | 8 |
| 10 | Services | Idiomatic AWS services; no storage or compute kept that is not needed | 2, 11.2 |

**Open.** Each has a recommendation, which stands until the owner decides otherwise.

- **11. What the eight hours count from.** From the launch (recommended, section 4.2), or from the latest command, as sessions count. The second lets a student keep one host for days by a deliberate act every eight hours; it removes the host's own power-off as an absolute limit and makes the worst case of one student unbounded in time.
- **12. What ending means.** Terminate and delete (recommended), or stop and keep the disk, as first proposed. Keeping saves the sign-ins and the installed dependencies, costs $2.40 a month per kept host, and brings back a stopped state, a limit on kept hosts and a clean-up at course end.
- **13. Hosts outside sessions.** Allowed whenever the endpoint is not parked (recommended), with `host close` as the switch, or allowed only while a session is active. Outside a session a host is useful with the student's own subscription, and it is where homework agents would run.
- **14. The access path,** once `[S13]` has run: the order of the three forms of section 6.2, and whether the third, a public address with SSH admitted from one address, is acceptable at all. Recommended: the first form that passes, and the third only if neither does.
- **15. Isolation between students.** One seat per student (recommended), or one network for the class, or seats per team. A class network lets students' agents work together and lets any student's host reach any port of another's.
- **16. The numbers.** The maximums per size (3, 2, 1, 0), the class cap (96 vCPUs), the seats (48) and the quota request (112). They follow the class's size, which is the system design's own open decision.
- **17. Intel or Graviton.** Intel (recommended): the students' tools and containers are x86 by default. Graviton is about 15% cheaper `[E40]`.
- **18. Whether a command on hosts needs more than the API key.** The key alone (recommended for the first class), or a fresh GitHub confirmation for `connect`, as `rhi revoke --all` asks for. The second closes the stolen-key path at the price of a browser step at each connection or each day.
- **19. The same account or a separate one.** The same (recommended for the first class, with low maximums): the API, the keys and the endpoint are here. A separate account for hosts keeps an abuse report away from the GPU fleet and needs the API to launch across accounts.
- **20. The network variant.** Private subnets behind the NAT gateway (recommended to start), or a public address per host with no inbound rule (section 7).
- **21. Flow logs.** Off (recommended): they record every address each student's host contacted. On, they are what attributes an abuse report made against the shared address to one host; without them, the records say who had hosts at that time and no more.
- **22. The privacy notice's wording** on hosts (section 9), before the first student launches one.
- **23. The image while parked.** Removed and rebuilt at unparking (recommended), or kept.

## 16. Alternatives considered

| Area | Alternative | Why not |
| --- | --- | --- |
| Compute | ECS on Fargate | No privileged containers, so no Docker daemon in a task; a shell needs an IAM identity `[E42]` |
| Compute | ECS Managed Instances | Bottlerocket only, no custom image, no SSH `[E42]` |
| Compute | Bedrock AgentCore Runtime, Lambda microVMs | Built for an agent's tool calls, not for a machine a person logs in to; sessions of eight hours of compute, no SSH `[E42]` |
| Compute | Firecracker on nested virtualization, run by this project | A control plane to write and patch; three advisories in 2026 `[E42]` |
| Compute | A workspace product: Coder, Ona, Daytona, E2B | A control plane with its own database to run; the features needed are paid, or the project is archived or enterprise-only `[E42]` |
| Compute | Cloud9, CodeCatalyst | Closed to new customers `[E42]` |
| Compute | Hosted environments outside AWS: Codespaces, the vendors' cloud agents | They exist and students may use them; they are not in the course's account and are billed to the student's own plan `[E42]` |
| Compute | An Auto Scaling group with a warm pool | It holds interchangeable instances, and a host is named and owned; it is the reserve the owner ruled out `[E35]` |
| Compute | Spot instances | Half the price `[E40]`, and an interruption ends an agent's run with two minutes' notice |
| Lifecycle | Stop and keep each host | Decision 12; hibernation is not offered for Ubuntu 24.04 `[E35]` |
| Lifecycle | A schedule per host that terminates it (EventBridge Scheduler) | A schedule to create, move and delete with each host, and a second thing that terminates; it repairs nothing that went wrong `[E35]` |
| Lifecycle | An alarm on idle CPU that stops the host | Idle is the wrong signal for an agent that waits; the owner asked for a time |
| Lifecycle | DynamoDB's expiry to end a host | It deletes within days, not minutes `[E41]` |
| Maximums | IAM conditions, or the quota alone | IAM cannot count; the quota is the account's, not a student's `[E40][E41]` |
| Image | Install at boot | Twice the time to ready, and every launch depends on the registries `[E35]` |
| Image | An Image Builder pipeline, the image's ID in a parameter | Works `[E38]`, and separates a build from a deployment at the price of a promotion step; it is S15's fallback |
| Image | Packer | A tool and credentials outside CloudFormation, where Image Builder is a resource |
| Image | Fast Snapshot Restore | $540 a month for one zone `[E35]` |
| Access | EC2 Instance Connect Endpoint | IAM credentials; one hour a connection; 20 connections `[E36]` |
| Access | A jump host | A machine that always runs and that every connection crosses |
| Access | Tailscale, or an editor's tunnel | A third-party account per student, and plan limits `[E42]` |
| Access | AWS credentials for every student from the start | Works, and is the second form of section 6.2; a student with no AWS identity is the simpler rule while it holds |
| Credentials | The student's own key on the host | It outlives the host and commands the student's hosts |
| Credentials | A claim by the instance's signed identity document | No token in user data, but a signature to verify against a certificate per region; from memory, not verified |
| Credentials | A secret per host in Secrets Manager | An object to create and delete with each host, for what a one-time token does |
| Network | One group for the class | Decision 15 |
| Network | Groups created at launch | The function that creates them could write any rule (section 7) |
| Network | IPv6 only, to save the NAT gateway | GitHub publishes no IPv6 address `[E41]` |
| Sizes | Burstable instances | Surplus CPU is billed, and at full use a T instance costs half again what an M does `[E40]` |

## 17. Configuration defaults

| Setting | Default |
| --- | --- |
| Sizes | `small` `m7i-flex.large`, `medium` `m7i-flex.xlarge`, `large` `m7i-flex.2xlarge`, `xlarge` `m7i-flex.4xlarge` |
| Maximum per student | 3 small, 2 medium, 1 large, 0 xlarge |
| Class cap, `max_vcpus` | 96 |
| `seats` | 48 |
| Lifetime | 1 hour by default; 10 minutes at least; 8 hours after the launch at most |
| `ready_timeout` | 10 minutes |
| Sweeper | every minute; alarm after 5 minutes without a completed run |
| A host's own power-off | 8 hours and 5 minutes after boot |
| Warnings on the host | 10 and 2 minutes before the end |
| Root volume | 30 GiB gp3, encrypted, deleted on termination |
| Claim token | single use, 10 minutes |
| Host key | until the host ends; expires at the eight-hour mark |
| Hosts API | reserved concurrency 10; 6 launches a minute per student |
| A throttled launch | retried for 20 s, then `busy` |
| `Retry-After` | 60 s `capacity_unavailable`, 10 s `busy`, 5 s `not_ready` |
| The CLI's poll while a host starts | 3 s |
| SSH keepalive | 60 s |
| WAF, the NAT gateway's address | 6,000 requests per 5 minutes |
| Alert on vCPU-hours | 24 hours of half the cap: 1,152 |
| Launches | open |
