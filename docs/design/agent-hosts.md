# Design: agent hosts, machines a student launches to run coding agents

- **Status:** Accepted ([ADR 0004](../adr/0004-agent-hosts.md)), which also records the amendments to the system design that section 8.7 lists. Section 15 lists the decisions that are the owner's, settled and open.
- **Date:** 2026-12-08
- **Evidence:** a claim marked `[E n]` is traced in [`evidence.md`](evidence.md), with its source and how far it was verified; entries E35 to E43 were written for this design. A claim marked `[S n]` is an assumption that a named validation spike must confirm (section 12); the spikes continue the system design's numbering, from S12.
- **Relation to the system design:** this document adds one subsystem to [`system-design.md`](system-design.md), called "the system design" below. It keeps that document's section numbers, so that section n here reads beside section n there, and it repeats nothing that document settles.
- **Four keys, named apart throughout:** the **student's API key**, which `rhi login` stores on a laptop; a **host's inference key**, a key of the same form that exists on one host only; a host's **SSH public host key**, which its `sshd` presents; and the student's **SSH key pair**, which the CLI makes on the laptop.

## 0. Summary

A student of the coding-agent cursus launches a machine in the course's AWS account with one command, `rhi host up`, and connects to it with SSH less than a minute later, by the estimate of section 5.2. The machine, a **host**, starts with the course's harnesses (Claude Code, Codex CLI, OpenCode, Pi), git, Docker and the usual toolchains installed, and with the harnesses pointed at the course's inference endpoint. The student signs in to GitHub and to their own model subscription on it as on a laptop, leaves agents running in `tmux`, and disconnects. A host belongs to the student who launched it, and the platform opens it to no one else. A student can run several at once, in four sizes, up to a maximum per size, and those hosts reach one another over a private network. A host ends one hour after its launch unless the student moves that end, to eight hours after the launch at most. When it ends, the instance and its disk are gone.

Three small functions do the work, and each act has one writer. The **hosts API**, a Lambda behind the endpoint's load balancer, authenticates the student's existing API key and is the only thing that launches a host: a plain EC2 instance from one launch template and one machine image, in the private subnets, with outbound access through the NAT gateway and no inbound rule from anywhere but its student's other hosts. The **sweeper**, built like the scaler, is the only thing that terminates one: every minute it ends each host whose time has passed. The **host issuer** is the only thing that issues a host's inference key: it enrols a new host through Systems Manager's Run Command and records the hash of a key that the host made for itself and that never leaves it. A student has no AWS identity, so the API opens each SSH connection itself: it pushes the student's SSH public key to the host for sixty seconds through EC2 Instance Connect, opens a Session Manager session to the host's SSH port, and hands that session to the student's `ssh`. One DynamoDB table holds a row per running host. Nothing else is kept: no stopped instance, no volume, no instance in reserve.

Six findings shape the rest:

1. **A host is ready in well under a minute only if nothing is installed at boot.** AWS publishes no figure for the time from a launch to a usable machine. Published measurements put a stock Ubuntu at about twenty seconds from the API call to SSH, and a baked image at a median of 27 to 28 seconds where the same machine took 63 to 68 with its installs at boot `[E35]`. So everything a host needs is baked into one image, which EC2 Image Builder builds and tests as part of a deployment (section 4.2). The estimate, 30 to 50 seconds from the command to a ready host, is `[S12]`'s to replace.
2. **Nothing persists, so the lifecycle is one rule.** The first proposal kept a stopped instance per student. The owner asked for no reserve and no storage that is not needed, so a host is never stopped: it ends, with its disk, at a time that is known from its launch. What must outlive it is pushed to GitHub, as from any machine an agent works on. This removes the stopped state, the kept volume and the question of what to do with them at course end. It costs the student a fresh sign-in on each new host (section 6.4).
3. **A student has no AWS identity, so a connection is one session handed over, and the session's token is its credential.** Session Manager's plugin can be started with a session that another party opened. The hosts API starts the session, signs its address, and hands the session's ID, the signed address and the token to the student's machine. In the openings that `[S13]` tried, neither the address's signature nor IAM stopped an opening `[E37]`; whether a token opens only its own live session, whether it can be used twice and how long it lasts are not yet measured, and S13's rows measure them. AWS gives no date for a signed opening becoming required; third parties quoting AWS's notice give 28 May 2027. The signature costs nothing and is what AWS is likeliest to require, and a fallback, credentials of a connect role for one host, valid fifteen minutes, is built and measured for the day the service refuses the hand-off (section 6.2). What bounds a leaked token is SSH, not AWS. Its holder can cut or stall the connection, reach that host's `sshd` before authentication, and see what SSH sends in clear: the sizes and the timing of packets, and the start of its exchange. SSH's authentication of the host and of the student, and its encryption, keep a login and a reading of what is typed out of reach.
4. **A host holds one credential of the course, a key that the platform never sees.** The student's API key never goes to a host. Each host makes an inference key for itself; the platform reads that key's hash from the host through Run Command and records it under the student: the same limits, valid for the host's life, revoked at its end (section 6.3). No secret is put in user data and none crosses the network. The student's GitHub token and model subscription on a host are the student's own, as on a laptop: the platform neither holds nor brokers them.
5. **With no allowance, cost is bounded by time and by number, and data is not bounded.** Every host has an end at most eight hours after its launch; a student has a maximum per size; the class has a cap in vCPUs under the account's vCPU quota. Nothing meters what a student used over a week. At the defaults a student's worst hour costs $1.07, and the class cap, 96 vCPUs, at most $4.76 an hour of instances and disks: about $3,420 if a class kept it full around the clock for thirty days, which an alert shows long before (section 11). Data through the NAT gateway is billed on top, and with open egress it has no ceiling. With no host running, the subsystem costs three to four dollars a month, an estimate.
6. **"Only the student" is a statement about what the platform grants, and it rests on the hosts API.** Between students, the isolation is a security group per student, assigned once and kept for the course, and an API that opens a connection only for a host's owner. A student with `sudo` can open their own host to others, the owner of the account can reach every host, and so could whoever took over the hosts API. Section 8.4 says what each component could do in the wrong hands and which bounds would still hold.

### Decisions at a glance

| Area | Decision | Main reason |
| --- | --- | --- |
| Compute | One plain EC2 instance per host, launched by the hosts API from one launch template; no Auto Scaling group, no warm pool, no stopped instance | A host is named and owned, and a group holds interchangeable instances; the owner wants nothing in reserve |
| Sizes | One family, `m7i-flex`, at 2, 4, 8 and 16 vCPU with 4 GiB of memory per vCPU | One instance class without a GPU, one image, one quota |
| Lifetime | A host ends one hour after its launch by default, eight at most; ending terminates the instance and deletes its disk | Owner's decision; nothing to keep and nothing to forget |
| Maximums | Per student and per size, and a class-wide cap in vCPUs, checked in one DynamoDB transaction; the account's quota above both | IAM cannot count; there is no allowance to track |
| Lifecycle | One launcher, the hosts API; one terminator, the sweeper, which runs every minute and after each command; one issuer of hosts' inference keys, the host issuer | The scaler's pattern: one writer for each act, pure decision logic |
| Image | Ubuntu 24.04 with everything installed, built and tested by EC2 Image Builder as a resource of the stack | Fast boot needs a baked image; the image is what the repository says it is |
| Access | SSH; the platform pushes a 60-second key, starts a Session Manager session to port 22 and hands it to the student's `ssh`: the session's token is the credential, and its address is signed for the day AWS checks it | No public address, no inbound rule, no key left by the platform, no AWS identity for students; SSH's authentication and the pinned host key bound what a leaked token gives |
| Credentials | One inference key per host, made on the host and enrolled through Run Command; nothing else from the course; the student's own logins stay the student's | Owner's decision; no secret in user data; a lost host loses one short-lived key |
| Network | Private subnets, open egress through the existing NAT gateway; one security group per student, kept for the course, that admits only itself | A student's hosts talk to each other and to no other student's |
| State | One DynamoDB table: a row per running host, a record and a seat per student who has launched one, one record for the class | Atomic maximums; nothing to run |
| Commands | `rhi host up`, `ls`, `set`, `rm` and `ssh` for students; `rhi_admin host ls`, `rm`, `close`, `open` and `check` for the instructor | Owner requirement: list the machines, manage their lifetime |
| Delivery | A hosts stack, deployed last by the same pipeline; `parked` keeps the table and the seats only, and waits until no host runs | Nothing of the endpoint depends on the hosts stack |

## 1. Context, goals, non-goals

### Requirements (from the owner)

| ID | Requirement | Where | Delivered |
| --- | --- | --- | --- |
| H1 | Students launch machines on AWS that host remote runs of coding agents | 2, 3 | Phase H1 |
| H2 | A host starts with chosen software | 4.2 | Phase H1 |
| H3 | A host is usable with the student's own GitHub and model credentials | 6.4 | Phase H2 |
| H4 | A host uses the course's inference endpoint | 6.3 | Phase H1; every harness in phase H2 |
| H5 | Only the student a host is locked to can access it | 6.1, 6.3, 6.5, 8.4 | Phase H1 |
| H6 | A host pulls dependencies from the internet as it wants | 6.5 | Phase H1 |
| H7 | Hosts communicate with each other | 6.5 | Phase H1 |
| H8 | Single hosts, or fleets whose hosts have dedicated purposes | 5.5 | Phase H1 |
| H9 | A defined maximum of instances per student, in different sizes of one instance class without a GPU | 4.1, 5.5 | Phase H1 |
| H10 | Fast boot | 4.2, 5.2 | Phase H1, measured by `[S12]` |
| H11 | A lifecycle policy: a default expiry of one hour, which can be raised to eight | 5.6 | Phase H1 |
| H12 | No weekly allowance, and no hosts in reserve | 5, 11 | By construction |
| H13 | In the CLI, a student lists the machines in use and manages their lifetime | 5.3 | Phase H1 |
| H14 | Students connect with SSH | 6.1 | Phase H1 |
| H15 | Idiomatic AWS tooling and services; no persistent storage or compute that is not needed | 2, 11.2 | By construction |

**What the owner did not ask for.** The fifteen rows are the owner's. Five things in this document are proposals, which the owner can drop or change without touching the rest: four sizes, where the requirement is "different sizes"; six hosts at once for one student at the defaults; the `--count` shortcut; the list of software in the image; and a start in under a minute as the reading of "fast boot". Decision 16 lists them.

### Assumptions

- HA1. The class, the account, the region and the roster are the system design's (its assumptions A1 and A4): 10 to 40 students, one account, one region.
- HA2. "Raised to eight" is read as: a host ends at most eight hours after its launch. The other reading, eight hours after the latest command, which is how sessions count, is decision 11.
- HA3. Ending a host terminates it and deletes its disk. The first proposal stopped a host and kept it; "no storage that is not needed" is read as not keeping it. Decision 12.
- HA4. A host can be launched whenever the endpoint is deployed and not parked, also outside sessions. Its inference key works only during sessions, as every key does. Decision 13.
- HA5. A student works on macOS or Linux, has an SSH client and can install one program from AWS, the Session Manager plugin `[E37]`. A student on Windows works in WSL, the Windows Subsystem for Linux, with an Ubuntu distribution, and runs the CLI, `ssh` and the plugin's Linux package there, never in Windows itself. The reason is the CLI: it is POSIX-only, since `client/rhi_cli/harness.py` and `ssh_files.py` lock files with `fcntl` and `store.py` checks a file's owner with `os.getuid`, and native Windows has neither. In WSL the CLI runs as on Linux, and `ssh` and the plugin are Linux's, the programs with which `[S13]`'s run `linux` passed.
- HA6. What must outlive a host is in a git remote. The platform backs nothing up.
- HA7. "Manage their lifecycle policy" is read as: a student sets a host's end at its launch, moves it sooner or later while the host runs, and ends the host at once. There is no policy beyond the end: no idle rule, no schedule, no default kept per student.
- HA8. "Host to host" is read as: the hosts of one student reach each other. Hosts of different students do not. A network shared by a team or by the class would expose every service a student's agent starts to the others, and is decision 15.

### Non-goals

- A development-environment product: no web IDE, no synchronized dotfiles, no workspace prebuilt per repository.
- Persistent home directories, snapshots, or stopping and resuming a host.
- Hosts with a GPU, or a second instance family.
- Holding or brokering a student's GitHub or model credentials.
- Filtering what a host may reach on the internet.
- Access from the internet to anything a host serves: a student reaches a port of a host through SSH forwarding.
- Detecting idleness: a host ends at its time, busy or not.
- Names in DNS for hosts, or a list of sibling hosts read from a host: `rhi host ls` on the laptop gives the addresses.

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
    ISS[Host issuer<br/>Lambda, issues each host's inference key]
    HT[(Hosts table)]
    KT[(Keys table<br/>existing)]
  end
  subgraph hosts[Private subnets: hosts, while they last]
    H1[Host<br/>seat of one student]
    H2[Host<br/>same seat]
  end
  SSM[Systems Manager<br/>Session Manager, Run Command]
  EIC[EC2 Instance Connect]
  IMG[Image Builder<br/>one image]
  GW[Gateway<br/>existing]
  NET((Internet))

  C -- HTTPS + API key --> ALB
  ALB --> API
  API --> HT
  API -- RunInstances --> H1
  API -- a key for 60 s --> EIC
  EIC --> H1
  API -- StartSession --> SSM
  S -- the session, handed over --> SSM
  SSM -- the agent's outbound channel --> H1
  API -- enrol this host --> ISS
  SW -- enrol, revoke --> ISS
  ISS -- one fixed command --> SSM
  ISS -- the key's hash --> KT
  ISS -- ready --> HT
  SW -- read, end --> HT
  SW -- TerminateInstances --> H1
  ADM -- close, open, remove --> HT
  IMG -- image --> H1
  H1 -- every port, both ways --- H2
  H1 -- inference with the host's own key --> NAT
  NAT --> NET
  NAT --> ALB
  ALB --> GW
```

| Component | AWS service | Runs when | Why this service |
| --- | --- | --- | --- |
| Hosts API | Lambda behind the public ALB, under `/hosts` | on request | The key issuer's shape: separate privileges from the data path, nothing running at rest |
| Sweeper | Lambda, reserved concurrency 1, run every minute and after each command | always, cents | One terminator; pure decision logic, as the scaler's |
| Host issuer | Lambda, invoked by the two others only, not behind the load balancer | while a host starts or ends | What issues a host's inference key sits behind no public route |
| Hosts | EC2 instances from one launch template | while a student has one | Docker, `sudo`, SSH and a known price; section 16 says what each managed alternative lacks |
| Image | EC2 Image Builder | during a deployment that changes the recipe | Builds, tests and replaces the image declaratively `[E39]` |
| State | DynamoDB on demand: the hosts table | always, cents | Transactions and conditional writes for the maximums; nothing to run |
| Enrolment | Systems Manager Run Command, one fixed document | once per host | Reaches a private instance by its identity, with no route, token or secret; the pools' contract check uses it already `[E43]` |
| Key push | EC2 Instance Connect | at each connection | A key usable for 60 seconds; the platform leaves no key on the host `[E36]` |
| Connection | Systems Manager Session Manager | while a student is connected | Reaches a private instance over the agent's outbound channel `[E37]` |
| Seats | Security groups, one per student seat | always, free | Isolation between students is in the template, where a policy test reads it |
| Egress | The existing NAT gateway | always, existing | One address out, and no public address on a host |

None of the three functions runs in the VPC. The subsystem adds no load balancer, no container, no schedule per host, no queue, no bucket, no secret and no parameter per host.

## 3. Life of a host

```mermaid
sequenceDiagram
  participant C as rhi host (student)
  participant A as Hosts API
  participant T as Hosts table
  participant E as EC2
  participant H as Host
  participant I as Host issuer
  participant S as Sweeper
  C->>A: POST /hosts: medium, named web, for one hour, a launch ID
  A->>T: one transaction: the row, the student's count, the class's vCPUs
  A->>E: RunInstances from the launch template, a client token from the launch ID
  A->>T: the instance's ID, on the row
  A-->>C: launching
  E->>H: boot from the baked image
  C->>A: GET /hosts/web, every three seconds
  A->>I: enrol web
  I->>H: the enrolment command, through Run Command
  H-->>I: the hash of the key it made, and its SSH public host key
  I->>T: ready, in one transaction with the key's record in the keys table
  A-->>C: ready
  C->>A: POST /hosts/web/connect: the student's SSH public key
  A->>H: push the key for 60 s, open a session to port 22
  A-->>C: the session, and the SSH public host key
  C->>H: SSH, carried by Session Manager
  Note over C,H: the student works, starts agents in tmux, disconnects
  S->>T: read, every minute and after each command
  S->>T: ending, once the end has passed
  S->>I: revoke the host's inference key
  S->>E: TerminateInstances
  S->>T: the counts given back and the row deleted, once EC2 shows the instance leaving
```

A host is in one of three states, and a host that has ended has no row:

| State | Meaning | Leaves it when |
| --- | --- | --- |
| `launching` | The row is written and the instance is asked for | The host issuer has enrolled it: `ready`. Or `ready_timeout` passes, or its instance is seen leaving: `ending` |
| `ready` | The student can connect, and the host's inference key works | Its end passes, the student removes it, its key stops being valid, or its instance is seen leaving: `ending` |
| `ending` | The sweeper has decided to end the host, and nothing can take that back | EC2 reports the instance shutting down or terminated: the row is deleted |

A request that cannot be served is answered at once with one cause of a fixed list (section 5.3). Nothing waits in a queue: a launch either has its instance asked for within the request or is refused with its cause.

## 4. The hosts

### 4.1 Sizes

One family, so one image, one architecture and one quota. The family is `m7i-flex`: Intel x86-64, 4 GiB of memory per vCPU, priced 5% under the plain `m7i` at every size `[E40]`. A burstable `t3` has a lower list price still, and is rejected for how it bills CPU (section 16).

| Size | Instance type | vCPU | Memory | Price an hour | Default maximum per student |
| --- | --- | --- | --- | --- | --- |
| `small` (the default) | `m7i-flex.large` | 2 | 8 GiB | $0.0958 | 3 |
| `medium` | `m7i-flex.xlarge` | 4 | 16 GiB | $0.1915 | 2 |
| `large` | `m7i-flex.2xlarge` | 8 | 32 GiB | $0.3830 | 1 |
| `xlarge` | `m7i-flex.4xlarge` | 16 | 64 GiB | $0.7661 | 0: not offered until the owner raises it |

Every size has the same disk: a 30 GiB encrypted gp3 root volume, about a third of a cent an hour `[E35]`.

A flex instance has a CPU baseline of 40% and can run at full speed 95% of the time over 24 hours `[E40]`. A host that mostly waits for a model and for tests fits that; AWS points work with high sustained CPU to the plain family, and `m7i` is the lever, 5% dearer at the same sizes. Graviton would be about 15% cheaper and is decision 17: the image, the harnesses' builds and whatever the students compile would all have to be for ARM.

### 4.2 One image, baked

The image is Ubuntu 24.04 LTS for x86-64 with everything installed:

- the harnesses the course uses, each at a pinned version: Claude Code, Codex CLI, OpenCode, Pi;
- the `rhi` CLI of the same commit;
- git, the GitHub CLI, `tmux`, Docker Engine with Compose, Node.js, Python and uv, and a compiler toolchain;
- the Systems Manager agent at a pinned version, and EC2 Instance Connect, both of which Ubuntu's image already carries `[E36][E37]`;
- one unit, one script and one login script of this project (section 4.3), and an `sshd` configuration that accepts keys only.

**EC2 Image Builder builds it, as a resource of the hosts stack** `[E39]`. The recipe's components are files in the repository. A change to them replaces the image resource: the deployment starts a build instance, runs the components, snapshots it, starts a second instance from the new image, and runs a test component on it that checks the agent, Instance Connect, the `sshd` settings, that the image holds no SSH host key and no inference key, and that each harness starts. The launch template reads the new image's ID from that resource, so it changes only once the image exists and has passed. This is a different mechanism from the GPU image's parameter and promotion job (system design, section 4.3), for a different problem: that job guards a driver published by AWS, this image is built from this repository.

- **The image's identity follows its files.** A component or a recipe is replaced, never updated, when its content changes, and two cannot share a name and a version; so the stack derives each one's name from a hash of the files it is built from `[E39]`. A pull request that changes one of those files builds a new image; any other pull request leaves the image alone.
- **The base is pinned, with no lookup.** The recipe names its base as one version of the Ubuntu 24.04 image that Image Builder publishes, by a name built from the deploying region, never "latest" and never a lookup at synthesis `[E39]`. Every package the recipe installs is installed at a version the recipe names. A rebuild therefore changes only what a pull request changed, and raising the base, the agent or a harness is a pull request that moves a pin.
- **A failed build fails the execution after the endpoint's stacks have changed.** The hosts stack deploys last, so nothing of the endpoint waits for an image; but a build that fails, fails the pipeline's execution, and the stage's verification does not run for that execution. The endpoint's stacks are then deployed and unverified until the next execution passes. That the stack waits for the build and its tests, and fails with them, is seen in the resource provider's source and in one AWS guide, and is not stated in the resource's documentation `[E39]`; `[S15]` confirms it under the bounded deployment role. Two rules keep the exposure small: a pull request that changes the image changes nothing else, as a ty bump is its own pull request, and a deployment that changes the recipe takes an estimated 20 to 60 minutes longer. Decision 24 is the alternative, an image built beside the deployment.
- **One image exists, and two while a deployment builds one.** The image resource's deletion settings are meant to remove the replaced image and its snapshot once the new one is in place `[E39]`; in S15's runs they did not. A build that fails its test leaves its AMI and its snapshot: the stack rolls back and the launch template keeps the previous image `[S15]`. The sweeper removes them, and any image the deletion settings left: once the hosts stack is not being deployed, it deregisters each AMI of the hosts' recipe that the launch template's latest version does not name, with its snapshots (section 5.1). No lifecycle policy, no pipeline of images, no parameter.
- **No service-linked role is needed.** Image Builder creates one at an account's first image unless the image names an execution role; the stack gives it one, which the permissions boundary allows, where creating a service-linked role is denied to the deployment `[E39]`. An account that already holds the role proves nothing, so `[S15]` records whether it was there before the first build.
- **A deployment replaces no host.** A running host keeps the image it started from, for the hours it has left. Hosts therefore need no deployment hold of their own while the stage stays live (section 8.5 is the exception, a deployment that parks).

**Nothing is installed at boot.** Installing at boot is what turns 28 seconds into 63 to 68 `[E35]`, and it makes every launch depend on five package registries being up. A student installs what a project needs after connecting, as on any machine.

### 4.3 What happens on a host

The launch template requires IMDSv2 with a hop limit of 1, gives no public address, attaches the hosts' instance profile, encrypts the root volume and deletes it on termination, and sets the shutdown behaviour to `terminate`. Tags are set at creation only: `rhi-host`, which is the launch ID, and `rhi-seat`. No tag carries the student's alias or handle, and no role may change a tag on a running host.

**User data is empty.** The system design's rule that user data holds no settings (its section 4.3) holds for hosts too. A host learns the one thing it must be told, the endpoint's address, from the enrolment command, and is told no secret at all.

One script, one unit and one login script of this project are in the image:

1. `rhi-host-enrol`, a script that the enrolment command runs (section 5.1). If the host has no inference key, it makes one as the CLI's library makes any key, and stores it where the CLI stores a key on a machine with no keychain, a file that only `ubuntu` can read. It configures Claude Code, OpenCode and Pi for the endpoint (section 6.3). It prints two lines and nothing else: the SHA-256 of the key, and the host's SSH public host key. Run again, it changes nothing and prints the same two lines. The host's SSH host keys are generated at its first boot, so no two hosts share one.
2. `rhi-host-expiry`, a unit. At the first boot it computes the host's own power-off time, eight hours and five minutes after the launch time that the instance's identity document gives `[E43]`, and writes it to a file, so that a reboot reads the same time and does not start the count again. Every five minutes it asks the API for the host's end, with the host's inference key, and writes the warnings of section 5.6. At the stored time it powers the host off, whatever the API says.
3. `rhi-host-login.sh`, a login script in `/etc/profile.d/`, which the login shells of `sh` and of `bash` source; the image also appends to `/etc/bash.bashrc` one line that sources it, so that an interactive `bash` that is not a login shell, an editor's terminal over SSH among them, sources it too. It is POSIX `sh`, and acts only in an interactive shell, once per shell: a shell variable it does not export marks the first time, so the second time in a login `bash`, whose `/etc/profile` reads `/etc/bash.bashrc` first, does nothing, and a shell started from that one runs it again. It exports `RHI_API_KEY` with what `rhi token` prints, the host's key, and leaves the variable as it was when that fails. When nothing is at the path of Codex's profile `rhi`, as the CLI finds it, with `CODEX_HOME` only when exported, it runs `rhi harness on codex`; a profile that exists, even an empty one, it leaves alone, as the student's. Each command reads nothing, prints nothing and is sent SIGINT after five seconds, so a login is never held up, and a failure is tried again at the next login for as long as nothing is at the profile's path. The switch makes its call before it opens the profile, so a run cut short almost always writes nothing, and one cut while it writes is put back by the CLI; a run cut between the profile's creation and its first write may leave an empty profile, which no login touches again, and the student then runs `rhi harness on codex` once, as on their own machine. A shell that is not interactive, as the image test's harness checks and the enrolment command run, is left as it was. The file is written for the shells the image starts, with no variable read-only, no option set before it and tracing off: a trace the student turns on shows its commands, as it shows every startup file's, and the key it shows is the host's own (section 6.3).

**The instance role can do one thing:** let the Systems Manager agent register and open its channels, which is one `ssm` action and four `ssmmessages` actions `[E37]`. Run Command reaches the agent over the same channels, so enrolment adds nothing to the role `[E43]`. It is written out, not AWS's managed policy, for the reason the system design gives for the GPU instances: the managed policy would let a host read the project's parameters. A student has `sudo` and can therefore read the role's credentials. The hop limit keeps them from a container on the host's bridge network in the usual case, and is not a boundary against root `[E38]`. The credentials let their holder act as that host's agent towards Systems Manager, which the student's own host already does. The service binds a control channel to the instance that asks for it, and `[S16]` checks that they open no control channel of another host. The registration of a session's data channel is not bound so: IAM gives that action no resource and no condition key, so no policy can tie it to the caller's own host, and whoever holds a host's role credentials and the ID of another host's live session can register the agent's end of that session, which `[S16]` saw `[E37]`. Whether they can then open that end, and so stand in the host's place, is not tried: S16's row `opens_agent_end_of_other_session` measures it. If they can, they face the student's `ssh`, whose pinned host key refuses them at SSH's authentication; what such an end could do before that check is in sections 6.2 and 13. A host has no access to S3, to ECR, to logs, to metrics, to any table or to any parameter.

A host pushes no metrics and no logs. What the platform knows of a host is what the three functions did with it (section 7).

## 5. Lifecycle

### 5.1 One launcher, one terminator, one issuer

If a student's command, a schedule per host, an alarm and the host itself could each end a host, or if more than one function could start one, they would race, and no test could say what the fleet's size will be. So, as with the scaler (system design, section 5.1), each act has one writer, and here that is a statement about IAM that a policy test reads (section 8.3). The **hosts API** is the only role that may launch a host. The **sweeper** is the only role that may terminate one. The **host issuer** is the only role that issues a host's inference key. A student's `rm` and the instructor's `close` terminate nothing: they write the row or the class record and ask the sweeper for a run, as a session command asks the scaler for one. Two paths end an instance without the sweeper, and neither is a role of this system: a shutdown from inside the host, which terminates it (section 4.3), and the owner with their own credentials, in the emergency runbook (section 9).

**What the hosts table holds.** Four kinds of item, and nothing about a host that has ended:

| Item | One per | Holds |
| --- | --- | --- |
| Host row | running host, keyed by its student and its name | The launch ID, the size, the state and a version; when it was created, its end, and its latest end, eight hours after its creation; the seat; the launch attempt last made; the instance's ID, private address and zone; the student's revocation generation at the launch; the enrolment command last sent; once enrolled, the hash of the host's inference key and its SSH public host key |
| Student record | student who has launched a host | The count of hosts per size, and the student's seat |
| Seat | security group of the stack (section 6.5) | Free, held by one student, or draining |
| Class record | deployment | The vCPUs in use; whether launches are `closed`, open to the `canary` only, or `open`; a cutoff time |

**A launch** is five steps, and each can be repeated safely:

1. The CLI makes a launch ID for each host it asks for, and a request that it sends again carries the same one. The API authenticates the key and refuses a host's inference key. It checks that the name and the lifetime are well formed and within bounds; a launch that names no host is given the first free of `h1`, `h2` and so on. If the student already has a row with that launch ID, the request is a repeat: the API goes on from what the row records, and charges nothing twice. Another launch ID under a name in use is `name_taken`.
2. One DynamoDB transaction, over at most four items `[E43]`, writes the host's row in state `launching`, on the condition that the name is free; raises the student's count for that size, on the condition that it is below its maximum; raises the class's vCPUs, on the conditions that the sum stays within `max_vcpus` and that launches are open to this student; and takes a free seat at a student's first launch, on the conditions that the student holds none and that the seat is free, or checks at a later one that the student's seat is not draining. A condition that fails is a refusal with its cause: `name_taken`, `host_limit`, `class_limit`, `hosts_closed` or, for a seat that drains, `busy`. Two first launches of one student at once cannot each take a seat: the second fails on the student's record and is tried again with the seat that now exists. The row also records the student's revocation generation (section 6.3) and the first launch attempt, which is an ordinal and a subnet.
3. The API calls `RunInstances` with the launch template, the size's instance type, the seat's security group, the attempt's subnet, the tags `rhi-host` and `rhi-seat` set at creation, and a client token made of the launch ID and the attempt's ordinal. A call repeated under one token with the same parameters starts no second instance, and a token holds for one zone only `[E41]`. So an attempt is written to the row before the call it describes, and a repeat is the identical call.
4. What EC2 answers decides the rest (section 5.4). On success the API writes the instance's ID, private address and zone to the row, on the condition that the row is still that launch, still `launching`, and names no instance yet.
5. The API answers `launching`, and the CLI asks for the host every three seconds until it is `ready` or has ended.

**The enrolment** is how a host becomes `ready`, and how it gets its inference key with no secret sent to it. Each time the CLI asks for a `launching` host that has an instance, the API asks the host issuer for one attempt, without waiting for it and at most once in five seconds for a host; the sweeper asks at each run, for a student who stopped waiting. The host issuer believes nothing its caller says except which row to look at:

1. It reads the row, consistently. The host must be `launching`, name an instance, and not be past its latest end.
2. It reads EC2. That instance must carry the tag `rhi-host` with the row's launch ID, be running, and have been launched less than eight hours ago.
3. It sends the instance one command through Run Command: a document of the stack that takes no parameter and runs `rhi-host-enrol` (section 4.3), as the pools' contract check sends its own `[E43]`. It writes the command's ID to the row and waits a few seconds for the result. A later attempt reads the result of the command the row names before it sends anything, and sends again only if that command failed or timed out. A host whose agent has not registered yet cannot take a command, and the attempt ends there; that Run Command refuses it cleanly is from memory, and `[S14]` checks it.
4. It accepts the output only if it is exactly two lines of the expected shapes: 64 hexadecimal characters, and one `ssh-ed25519` public key. Run Command returns the first 24,000 characters of a command's output, and its results are eventually consistent `[E43]`: an output that is absent, late or malformed is an attempt that failed, and a metric.
5. One transaction, over four items in three tables `[E43]`: it checks that the roster still holds the student; it checks that the student's revocation generation is still the row's; it writes the key's record in the keys table, on the condition that no key has that hash; and it moves the row from `launching` to `ready`, with the key's hash and the SSH public host key, on the condition that the row is still that launch, that instance and `launching`.

Why the answer can be trusted:

- **It is bound to the instance.** Run Command sends a command to an instance ID and returns that instance's output `[E43]`. The ID is the one EC2 gave the API for this launch, checked again against the tag.
- **Only the image's code has run.** Nobody can connect to a host before it is `ready` (section 6.1), and user data is empty. What answers the command is the script that the image's test checked.
- **It happens once.** A host that is `ready` is never enrolled again, so a student with `sudo` cannot put another key's hash in place of the first.
- **A false answer would gain little.** The most it could obtain is a key in the name of the host's own student, valid for that host's life: what that student holds on the host anyway.
- **The secret does not move.** It is not in user data, not in a request, and not in the command's recorded output, which holds a hash and a public key.
- **A lost answer costs nothing.** The script prints the same two lines again, and the transaction's conditions make a second success impossible.

**Every change is conditional.** No write to a row is blind: each names the launch ID, the state it expects and the row's version, and fails if another writer got there first.

- `rhi host set` also requires that the old end has not passed and that the new one is not after the latest end. An end that has passed is therefore never taken back, whether or not the sweeper has seen it yet.
- `rhi host rm` puts the end at the present moment. The CLI resolves the name to a launch ID first and sends that, so a command meant for a host that has gone cannot end a new host of the same name.
- `rhi_admin host close --now` writes a cutoff time in the class record: every host created before it has ended. `open` leaves the cutoff where it is, so reopening brings no host back.

**The sweeper** runs one invocation at a time: every minute, and once more when a command has asked for it. It reconciles: each run reads the same inputs and brings the instances and the rows to agreement.

| Input | Source |
| --- | --- |
| The rows, the students' records, the seats and the class record | The hosts table: every page, with consistent reads |
| The instances that carry the tag `rhi-host`, with their state and launch time; the network interfaces in the group of a draining seat | EC2. Its answer lags a launch by seconds `[E41]`, hence the grace periods in the rules below |
| For each `ready` host, the record of its key; for each student with a host, the revocation generation | The keys table, which the sweeper reads and never writes |
| The ready timeout, the lifetime bounds, the grace periods | Configuration |
| The time | Its own clock |

It does not read Systems Manager: whether a host is ready is in the row, written by the host issuer. The decision is a pure function of those inputs, so it is unit-tested exhaustively without AWS, one test for each row of this table and for each pair that can meet:

| Case | Rule |
| --- | --- |
| A host whose end or latest end has passed, or that was created before the cutoff | End it: mark the row `ending`, on the conditions above |
| A `launching` host that is not `ready` within `ready_timeout`, 10 minutes | End it, and count a failed start |
| A host whose generation is not its student's current one, or a `ready` host whose key is missing, revoked or expired | End it. `rhi revoke --all`, a removal from the roster and an erase therefore end a student's hosts within about two minutes, those still `launching` included, with no path of their own to EC2 |
| A host whose instance EC2 reports stopping, stopped, shutting down or terminated | End it: the host powered itself off, or the owner ended it |
| A `launching` host with an instance | Ask the host issuer for an enrolment attempt |
| A `launching` row with no instance, older than the launch grace, 2 minutes | If EC2 lists an instance that carries its launch ID, write it to the row. If two complete reads list none, take the row and its counts back |
| An `ending` row | Ask the host issuer to revoke its key, and call `TerminateInstances` on its instance; both can be repeated `[E41]`, and each is tried again at the next run if it failed. Once the key is revoked or was never issued, and EC2 reports the instance shutting down or terminated, delete the row and give back its counts in one transaction |
| An instance tagged `rhi-host` that no row names, older than the launch grace | Terminate it. This is a launch whose row was taken back before EC2's answer arrived |
| An instance tagged `rhi-host` that was launched more than eight hours ago | Terminate it, whatever its row says |
| A draining seat | Free it, and delete its student's record, once no row names it and EC2 lists no network interface in its group, in two complete reads at least 10 minutes apart |
| A read that failed, or that did not return every page | Change nothing that rests on an absence: give back no count, free no seat, delete no row, terminate no instance for lack of a row. Report the run as incomplete |

**The image's cleanup** is one more step of each run, after the acts of its decision, and apart from the rules above: it brings the AMIs the account holds into agreement with the image hosts launch from (section 4.2). It reads the latest version (`$Latest`) of the launch template `rhi-host` and the AMI it names, since every launch names the latest version and a deployment that builds an image writes a new version and leaves the default one where it was; it reads every AMI the account owns whose tag `Ec2ImageBuilderArn` names an image of the hosts' recipe, the recipe's name (`rhi-hosts-image`, a hyphen and its SHA-256) after `image/` in the tag's value, leaving out an AMI that EC2 lists as deregistered; and, only when one of those AMIs is not the template's, it reads the hosts stack's status and, once it is seen settled, the template's latest version again: a rollback that settled between the two reads may have taken the template back, so a template that changed between them removes nothing. It then removes each of those AMIs that the template does not name, with one `DeregisterImage` call that deletes its snapshots. It removes nothing unless every read returned every page and no error, the template named the same AMI at both of its reads, the template's AMI is among the AMIs read, which shows the tag read as the images carry it, and the stack's status is `CREATE_COMPLETE`, `UPDATE_COMPLETE` or `UPDATE_ROLLBACK_COMPLETE`; an AMI that EC2 lists as `pending` is never removed. No age is read: the image is built only as a resource of the hosts stack (decision 24), so an AMI that a build in progress made, or one a rollback would return to, exists beside the template's only while the stack is being deployed, and a run follows a status that ends an operation within a minute. The cleanup's rule, like the decision, is a pure function of what was read, unit-tested without AWS. It logs, in the sweeper's private log group, one line per AMI removed, with its ID and each snapshot's result; a read or a call that fails is logged by its error's class and tried again at the next run, stops no other act, and does not change whether the run completed: the alarm on completed runs stays about hosts. Image Builder takes no part, so no service-linked role can be asked for.

EC2 answering that it does not know an instance, just after a call to terminate it, proves nothing `[E41]`. A terminated instance stays listed for about an hour and the sweeper runs every minute, so it normally sees the state itself. Only for a row that has been `ending` for more than two hours does an absence, in two complete reads, count as the end.

Each launch and each end is one transaction that writes the row and moves the two counts together, so the counts cannot drift from the rows. The sweeper still compares them at every run and reports a difference as a metric, and `rhi_admin host check` prints the comparison (section 9).

**What stays outside the sweeper,** so that a broken sweeper cannot cost money unseen: an alarm when it has not completed a run for five minutes; an alarm when the oldest instance is older than eight hours and a quarter, which catches a sweeper that runs and fails to end; the host's own power-off, eight hours and five minutes after its launch (section 4.3), which terminates it because the launch template sets the shutdown behaviour to `terminate` `[E41]`; the class cap in the transaction; the account's vCPU quota; and the emergency runbook, which terminates every instance that carries the tag. The power-off guards against a sweeper that is broken, not against a student: a student has `sudo` and can disable it.

### 5.2 The launch-to-ready budget

| Stage | Estimate | Source |
| --- | --- | --- |
| The API: the key, the transaction, `RunInstances` returns | 2 s | The call alone was about 1.5 s in a published benchmark `[E35]` |
| EC2: pending to running | 5 to 7 s | The same benchmark `[E35]` |
| The host: kernel, first boot, `sshd` | 15 to 25 s | 12 s on a stock Ubuntu in that benchmark; a larger image reads more of its disk from the snapshot on first use `[E35]` |
| The Systems Manager agent registers | not documented | It starts during the boot; `[S12]` measures when it can take a command |
| The enrolment: a poll asks for an attempt, the command runs, the result is read | 3 to 8 s | An estimate with no measurement behind it; `[S12]` and `[S14]` |
| The CLI's poll sees `ready` | up to 3 s | The poll interval |
| **Total, to `ready`** | **30 to 50 s** | An estimate; `[S12]` replaces it |
| The first connection: the key, the session, the plugin, the SSH exchange | 2 to 4 s | An estimate; `[S12]` measures to an authenticated prompt, and passes at 60 s at the 95th percentile |

A new volume reads each block from its snapshot the first time it is used, and that, not the boot itself, is what the published measurements blame for slow starts `[E35]`. Two levers exist and neither is turned on before `[S12]` asks for it: a smaller image, and a provisioned initialization rate on the volume, priced per gigabyte at launch `[E35]`. A reserve of stopped or running instances would be faster still and is what the owner ruled out.

### 5.3 Commands, and what the client sees

**For students,** authenticated by the API key that `rhi login` stored:

| Command | What it does |
| --- | --- |
| `rhi host up [--size small] [--name <name>] [--for 1h] [--count <n>]` | Launches a host, or `n` of them, waits until each is ready and prints its name, its end and how to connect; or names the cause |
| `rhi host ls` | Lists the student's hosts: name, size, state, private address, time left |
| `rhi host set <name> --for <length>` or `--max` | Moves the host's end: that length from now, or to the eight-hour mark; `--all` for every host |
| `rhi host rm <name>…` or `--all` | Ends hosts now |
| `rhi host ssh <name> [-- <command>]` | Connects, or runs one command |
| `rhi host ssh-config` | Writes a stanza for `rhi-*` into a file of the CLI's, and says which line includes it from the student's SSH configuration |
| `rhi host proxy <name>` | What `ssh` runs to open the connection; not typed by hand |

These are the student's commands on a laptop. On a host they are refused: a host's inference key opens one route of the hosts API, `GET /hosts/self`, which gives that host's own end (section 6.3). The instructor's commands are in section 9.

**While a host starts,** `rhi host up` prints one line when the launch is accepted and one when the host is ready, with the time each took. It stops waiting after `ready_timeout` and says so; the host is then ended by the sweeper, and nothing is left to clean up.

**Causes.** The hosts API answers an error with one cause and one fixed sentence, as the gateway does and for the same reason: students paste errors into public issues, so no error carries text from AWS (system design, section 5.3). Four causes are the gateway's own.

| Cause | Status | Meaning |
| --- | --- | --- |
| `invalid_key` | 401 | The key is missing, not valid, or a host's inference key on a route it does not open |
| `not_found` | 404 | No such route, or the student has no host of that name |
| `request_refused` | 400 | A malformed body, name, size, length or launch ID |
| `lifetime_limit` | 400 | The end asked for is past the eight-hour mark, or the length is under the minimum |
| `name_taken` | 409 | The student already has a host of that name, from another launch |
| `not_ready` | 409 | The host is not ready yet, or is ending; `Retry-After` |
| `host_limit` | 429 | The student is at the maximum for that size |
| `class_limit` | 503 | The class is at its cap, or no seat is free |
| `hosts_closed` | 503 | Launches are closed |
| `capacity_unavailable` | 503 | AWS has no instance of that size in any zone, or the account's quota is reached; `Retry-After` |
| `busy` | 503 | The platform could not complete the request now: a throttled or unanswered call, or a seat still draining. The same command can be repeated; `Retry-After` |

The API rejects a malformed key before any read, has reserved concurrency, and limits launches per student per minute, as the issuer limits issuances.

### 5.4 When capacity is not there

A launch never waits in a queue. What EC2 answers to `RunInstances` is one of five things:

| EC2's answer | What the API does | What the student sees |
| --- | --- | --- |
| An instance | Writes it to the row (section 5.1, step 4) | `launching`, then `ready` |
| No capacity for that type in that zone | Writes the next attempt to the row, with the next zone and the next ordinal, and calls again | Nothing: the launch goes on |
| No capacity in any zone, or the account's quota reached | Takes the launch back: one transaction deletes the row and gives back the counts. The seat stays the student's | `capacity_unavailable` |
| Throttled | Repeats the same call for up to 20 seconds `[E40]`, then takes the launch back | `busy` |
| Nothing it can read: a timeout, an error of the service, a function that stopped | Leaves the row and the counts as they are | `busy`; the same command, repeated, carries the same launch ID and repeats the recorded attempt |

- **A new zone is tried only after a definite refusal.** A call whose result is unknown may have started an instance. Trying another zone would start a second one, since a token holds for one zone `[E41]`.
- **An unknown result stays charged** until it is known. The sweeper writes to the row the instance that carries the launch ID, or takes the row back once two complete reads past the launch grace show none (section 5.1). An instance that appears after that has no row, and is terminated.
- **A late instance is never in someone else's network.** It was launched into its own student's seat, and a seat is not passed on while anything can still be in it (section 6.5).
- **A student's hosts share a zone when it has capacity:** the first attempt names the zone of the student's running hosts, so that traffic between them stays in one zone.
- **The quota can refuse below its figure.** Instances that have just been terminated count against it for a while `[E40]`, so a class that launches and removes hosts quickly can meet `capacity_unavailable` under the cap. The owner asks for headroom (section 8.6).

Whether the family has capacity in the region's zones on a class day is not known, and the pools' experience with a GPU family says nothing about a general-purpose one. It is one of the owner's observations before the first class (section 8.6).

### 5.5 Maximums and fleets

- **A maximum per student and per size:** by default 3 small, 2 medium, 1 large. A student at all three runs six hosts and 22 vCPUs, for $1.07 an hour with their disks.
- **A cap for the class:** `max_vcpus`, 96 by default, which is 48 small hosts or 24 medium ones. A student also needs a seat (section 6.5), and a first launch that finds none free is refused as the cap is, with `class_limit`. The hosts API reads the cap and the maximums per student from its function's environment, which is in the synthesized template: an invariant in `tests/policy/` holds them there under a ceiling of its own, as it holds each pool's maximum under the fleet cap, so that raising one is a reviewed change. That test bounds a configured value. What bounds the number of instances whatever the function does is the next line.
- **The account's quota above both.** New accounts may run 5 vCPUs of standard On-Demand instances `[E40]`. The owner asks for the class cap plus what the mock pool and an image build use, and no more (section 8.6): the quota is the one bound on number that holds if the hosts API is taken over (section 8.4).
- **The checks are atomic** (section 5.1). IAM cannot count instances, and a count read from EC2 lags, so two launches at once would both pass `[E41]`. `[S17]` races launches against a maximum.
- **A fleet is hosts with names.** The name is the purpose: `web`, `db`, `runner-2`. The platform has no notion of a group beyond the student's seat: every host of a student reaches every other (section 6.5).
- **`--count` is a convenience of the CLI,** and a proposal (section 1). `rhi host up --name runner --count 3` sends three requests, for `runner-1` to `runner-3`, each with its own launch ID, and reports each on its own line: ready, or its cause. It is not all or nothing.
- **No exception per student** in the first version. A student who needs more is given it by a change of the defaults for all, which is one reviewed number.

### 5.6 Expiry

- **Every host has an end, set at its launch.** The default lifetime is one hour. `rhi host up --for <length>` sets another, from 10 minutes to 8 hours.
- **The student moves it.** `rhi host set <name> --for <length>` puts the end that length from now, sooner or later than it was. `--max` puts it at the latest moment allowed. The change is refused with `not_ready` once the end has passed (section 5.1).
- **The latest end is eight hours after the launch.** No command moves an end past it, and the API refuses one that tries with `lifetime_limit`. The bound is counted from the launch, not from the command, for three reasons: it is the plainest reading of the requirement, it makes eight hours of the largest allowed fleet the most a student can spend in one stretch, and the host can enforce it on itself with no network (section 4.3). A longer task is a second host. Decision 11 is the other reading.
- **Eight hours bounds what is authorized; the instance goes a little after.** Past a host's latest end no command moves its end, no connection to it is opened, no enrolment is accepted, and its inference key has expired. The instance itself is terminated at the sweeper's next run: within about two minutes in the normal case, by the host's own power-off five minutes after the mark if the sweeper is broken, and with an alarm at eight hours and a quarter (section 5.1).
- **The end is the end.** Nothing drains and nothing is saved: the root volume is deleted with the instance `[E41]`. What an agent had not pushed is lost.
- **The host warns.** Ten minutes and two minutes before its end, a host writes a message to every terminal on it; it learns its end by asking the API every five minutes with its own key. `rhi host ls` shows the time left, and `rhi host ssh` prints it at each connection.
- **There is no idle rule.** An agent that waits ten minutes for a model looks idle. The end is a time the student chose.

## 6. Access and credentials

### 6.1 SSH, opened by the platform

A student types `rhi host ssh web`, or `ssh rhi-web` after `rhi host ssh-config` has written a stanza for their editor and tools. Both run the system's own `ssh`:

1. `ssh` connects as the user `ubuntu`, with the student's SSH key pair, which the CLI created on this installation at its first use and whose private half never leaves it. The stanza names a known-hosts file that the CLI keeps, an alias for the host's key (`rhi-web`), strict checking of that key, a keepalive, no sharing of one connection by several commands, and `rhi host proxy web` as the proxy command.
2. The proxy sends `POST /hosts/web/connect` with the student's API key and the public half of the key pair.
3. The API checks that the key's student owns the host and that the host is `ready` and not past its end. It pushes the public key to the host through EC2 Instance Connect, for the user `ubuntu`: the host accepts it for new logins for 60 seconds `[E36]`. It starts a Session Manager session to the host with the stack's document `rhi-host-ssh`, which opens port 22 and takes no parameter, and signs the session's stream address with its own credentials (section 6.2). It returns the session's ID, the signed address and the token, the host's launch ID and the host's SSH public host key, which the row holds since the enrolment.
4. The proxy writes that key into the known-hosts file, under the alias and with the launch ID beside it, before it relays a byte, and so before `ssh` reads the host's key. It replaces the entry of an earlier launch, and refuses to connect if the entry of the same launch differs. The write is a new file renamed over the old, so several connections opened at once, as an editor does, cannot damage it. Then it hands its input and output to AWS's `session-manager-plugin`, started with the session in the environment variable `AWS_SSM_START_SESSION_RESPONSE`, in the plugin's environment alone, which the plugin reads and then removes `[E37]`; never on a command line, which any user of the machine can read. The proxy gives `ssh` nothing of what the plugin writes before SSH's first line, which names the session, and nothing of the plugin's error stream; and it starts no plugin that has a logging configuration, with which the plugin would write the signed address to its log file (section 6.2). From then on the bytes of SSH pass between `ssh` and the host's `sshd` through Session Manager, which sees only what SSH encrypts.
5. The host's `sshd` asks Instance Connect for the keys of `ubuntu`, finds the one just pushed, and admits the login. The connection outlives the 60 seconds; the next connection pushes again.

What this gives:

- **No way in from the network.** A host has no public address and no inbound rule from outside its seat. The Systems Manager agent holds an outbound connection, and the session rides it.
- **No standing key from the platform.** Nothing in the image and nothing the platform leaves on a host admits anyone. A key pushed and not used is gone in a minute. A student can add a key of their own to a host; that is their act on their machine.
- **The platform opens a host to its student only.** The API pushes a key and opens a session only for the student in the host's row. A second laptop of the same student works at once, with its own key pair.
- **A host is known before the first connection.** A name can be reused by a new host with new keys. The known-hosts entry comes from what the host itself reported at its enrolment, tied to its launch, so the student is never asked to trust a fingerprint and never taught to ignore a warning. That `ssh` reads the file after the proxy wrote it is how OpenSSH orders a proxied connection; `[S13]` confirms it on macOS and on Linux.
- **Ordinary SSH.** `scp`, port forwarding, an SSH agent and editors that work over SSH use the same stanza. `[S13]` tries each.

What it costs:

- **One more program for students.** The plugin is AWS's, Apache-2.0, with installers for Windows, macOS and Linux; a student on Windows installs its Linux package, in WSL (HA5). It is not a Python package, so the CLI cannot bring it. `rhi host ssh` checks for it and its version and says how to install it `[E37]`.
- **An idle limit.** Session Manager ends a session with no activity after a time set for the whole account, 20 minutes by default and 60 at most. Whether SSH's keepalives count as activity is not documented `[E37]`; `[S13]` measures it. An agent in `tmux` is not affected by a terminal that closes.
- **No record of a session,** by AWS's design for SSH sessions `[E37]`, and by this design's wish (section 6.6).
- **The owner can connect to any host,** with their own AWS credentials, as to any instance of the account. "Only the student" is among students; the privacy notice says so.

### 6.2 The hand-off of one session, and its credential

The hand-off rests on one behaviour: the plugin connects to a session it did not start, on a machine with no AWS credentials. AWS documents the plugin's command form and its inputs; it does not document that split `[E37]`.

**What was measured.** `StartSession` returns a session's ID, its stream address and a token, which AWS describes as what authenticates the connection `[E37]`. Since version 1.2.764.0 the plugin signs the opening of the data channel with the machine's AWS credentials unless the address is already signed, and it sends the token in its first message on the channel. In `[S13]`'s run on Linux, no check of a signature or of IAM stopped the three openings it tried: one with no signature; one whose address carried another session's ID, so that its signature could not verify, with that other session's token; and one signed by credentials that IAM would refuse on that session `[E37]`. That is all the run shows. Whether a token opens only its own live session, whether it opens a session twice, and how long an unopened token works are not measured: S13's rows of section 12 measure them. AWS's plugin page names 1.2.764.0, the release that signs the opening, the minimum supported version, and gives no date by which a signed opening is required. Third parties quoting AWS's Health notice give 28 May 2027, with the opening signed by the credentials that called `StartSession` and allowed by IAM `[E37]`.

**The form: the hand-off of one session.** The hosts API starts the session with the stack's document and presigns the session's stream address, with the same credentials, and returns the session's ID, the signed address and the token; the proxy passes them to the plugin in its environment (section 6.1). The design names the token as the credential of a connection, because in what was measured nothing else stopped an opening. The signature costs nothing, and is what AWS is likeliest to require: an opening signed by the principal that started the session. So the hosts API's role may open the data channel of the sessions it started: sessions of the deployment's own account and region whose tag `aws:ssmmessages:session-id` equals the caller's `${aws:userid}`, as AWS's sample policies write it (section 8.4). Today's hand-off cannot show that this grant is needed, nor that it is enough: only a service that checks signatures can. Nor is it documented whether such a service accepts the address from another machine: that is the first risk of section 13, and the fallback below answers it.

**What a token gives, and what bounds it.** What follows assumes what S13's deciding rows must show: a token opens its own session and no other, and nothing from 120 s after that session's end.

- **Who holds a session's material.** The hosts API, in memory, which logs neither the ID nor the token (section 6.6). The student's proxy and plugin: the session is in the plugin's environment, which the plugin clears once it has read it; but the environment a process was started with stays readable, through the system's process information, to processes of the same user and to root for as long as the plugin runs `[E37]`. That user already holds the student's SSH key pair and API key, and the session gives one connection to one host. The plugin's first line of output names the session, and the proxy drops it. The plugin's log is off unless a logging configuration exists, and would then hold the signed address, never the token `[E37]`: the proxy starts no plugin that has one. The account's CloudTrail records each session's ID and address, and hides its token `[E37]`. A host's agent knows the ID of each session to that host, and so can its student, who has root there. Another student has a session's material only if it leaks: a pasted output, a shared machine, a laptop taken over. Students cannot list sessions.
- **The holder of a token and its address** could open that session before the student does, so that the student's connection fails and the retry starts a new session. Whether they can also open it while the student uses it, and how long an unopened token works, S13 records. What they get is a stream of bytes to port 22 of that one host. They cannot log in: `sshd` admits only the key the API pushed for the student, for sixty seconds. They cannot read what is typed: SSH encrypts everything after its key exchange, and the student's keys never touch the stream. They do reach that host's `sshd` before authentication, across seats, which seats otherwise prevent: what is exposed is `sshd`'s code before a login, not a login.
- **Ending a session does not revoke its token at once, only within a bound.** `[S13]` saw a session's token open that session's channel after the session had been terminated. The design accepts that window and bounds it: an ended session's token stops opening within 120 s of the end, which a deciding row of S13 holds, and S13 records the seconds it takes (section 12). The bound is of the order of what already limits a token: one left unopened no longer opens after two minutes, and a host's end closes a connection in about one `[S13]`. A token tried 120 s after its session's end is at least that old, so the row bounds the window whether the end or the token's age refuses it. What the window exposes is what a live session's token gives, for that one session and a little longer. Only the holder of that session's own token can use it: a token opens no other session. What it opens is a transport to port 22 of one host, not a shell: SSH's authentication of the student, and the pinned host key, still guard the host. And the system never relies on `TerminateSession` to cut access: nothing in it ends a student's access by ending a session, and the student's machine holds no AWS credentials to call it. A host's end terminates its instance, which closes its connections, and the account's idle limit ends a session left quiet (section 6.1).
- **The holder of a session's ID and of any host's role credentials** can register the agent's end of that session, which `[S16]` saw (section 4.3). Whether they can then open it, and so face the student's `ssh` in the host's place, is not tried. If they can, the pinned host key refuses them at SSH's authentication: the proxy writes the key that the host reported at its enrolment, and `ssh` checks it strictly (section 6.1). The pin is what holds. A student who connects without the stanza, or accepts a changed key, would give such a holder a false shell, and what they typed into it could be read. Before SSH's check, such an end acts on the plugin itself: read from the plugin's source and not tried, an end that answered first could make the plugin open a local listener on the student's machine, which relays to it whatever connects there `[E37]`.
- **What SSH leaves to either holder.** Cutting or stalling that one connection: the plugin ends a session on a message that the channel is closed, without checking who sent it `[E37]`, and agents in `tmux` go on. What SSH does not encrypt: the sizes and the timing of packets, and the start of its exchange, with the version strings and the lists of algorithms. A change to the bytes after the key exchange fails SSH's integrity check and ends the connection.

So a leaked token, or a leaked ID with a host's role credentials, costs one connection and exposes one host's `sshd` before authentication and what SSH sends in clear; while the plugin trusts the first end that answers, it may also open a listener on the student's machine. It gives neither a login nor a reading of what is typed. The design accepts the token as the credential of a connection on those terms (section 8.4), once S13 has shown each token tied to its own session and refused within 120 s of that session's end.

**The form, its fallback, and what is not on offer:**

| | What the student's machine holds | What it rests on | What `[S13]` shows |
| --- | --- | --- | --- |
| The hand-off of one session: the design's form | A session's ID, its signed address and its token, good for one connection | The token, as far as measured, with SSH's authentication and the pinned host key bounding a leak; the signature, for the day the service checks it | Its deciding rows (section 12), each read from the channel beside a control that opens: it connects; a token opens no other session, and its own no longer 120 s after that session's end; a wrong host key is refused; a quiet connection holds an hour. Recorded: the seconds until an ended session's token is refused, tried at several delays after the end; whether a token opens a session in use, and one left unopened for minutes, its address signed afresh; whether an address with a broken signature still opens while a freshly signed one does, the canary |
| The connect role: the fallback | Credentials of a connect role for one host, valid fifteen minutes, under a session policy that names that host and the stack's document | IAM, as documented: `ssm:StartSession` limited to an instance and a document, and the data channel limited to the caller's own sessions `[E37]` | Recorded rows, which decide nothing, under the role as this section gives it: a session with the stack's document starts and connects; a request that names no document is refused; it is refused on another host, with another document, on another port, on a session it did not start, and for every other action tried |
| Public SSH | Nothing of AWS | Hosts with public addresses, and port 22 opened from the internet under some rule | It is not tried |

- **The fallback is built, measured by `[S13]`, and given to no student.** The connect role is in the fixture of phase H0, for the day the service refuses the hand-off. Its statement on hosts has no condition on `ssm:SessionDocumentAccessCheck`, as AWS's current SSH page writes it. Under `Bool` every session was refused `[S13]`, which suggests that the request carries no such key; `BoolIfExists` holds wherever the key is absent, and would add nothing. Without the condition, a session that names no document is refused only while the policy in effect does not name the default shell's document, `SSM-SessionManagerRunShell`, which AWS's current page on the default session document asks for before it allows such a session `[E37]`; neither the role nor its session policy names it. The refusals of S13's run `linux` were taken under a `Bool` condition and show nothing of the role without it, so S13 records, under the role without it, a session with the stack's document that starts and a request that names no document that is refused. While the service does not check IAM on the opening, the role's credentials also open a session they did not start, so that row is a canary too. Giving the role to students would give their machines a narrow AWS identity of the account, fifteen minutes at a time, which the system design avoids: it is taken only if the service refuses the hand-off, by a decision of its own (section 15).
- **What the fallback reaches.** For their fifteen minutes the credentials can start several sessions to the one host their session policy names, each to port 22. They reach only the host that the student already controls as root, and admit no login: `sshd` still wants a key that only the API can push. The fixture's role also allows AWS's SSH document, `AWS-StartSSHSession`, which takes the port as a parameter, so that S13 can compare the two; the session policy names the stack's document only. The fallback as phase H1 would build it does not keep AWS's document: its role names the stack's document alone, so that port 22 does not rest on each session policy.
- **One document, port 22.** The hosts API starts sessions with the stack's document `rhi-host-ssh` and no other, which IAM can hold. AWS's SSH document takes the port as a parameter, and no IAM condition that this design knows of fixes a parameter's value `[E37]`; the stack's document fixes port 22 and takes no parameter, and `[S13]` showed that it works with the plugin. So a hosts API in the wrong hands opens sessions to port 22 only (section 8.4).
- **A lost connection is a new session.** The plugin retries a first opening that fails with the same address and token. Once a connection is established and drops, its way back for a presigned address fails before it opens anything `[E37]`: the connection ends, and `ssh`'s next connection asks the API for a new session. Agents in `tmux` go on.
- **Public SSH is not a variant.** A rule that admits port 22 on a seat's group opens every host of that seat; security group rules have no expiry, so a rule "for the minutes the login takes" is a rule until something removes it; and a function that writes rules is what section 6.5 avoids. It would change the invariant "no ingress from the internet to instances" and the meaning of a seat. If the hand-off and the fallback both fail, the answer is a new design round, not public SSH added here.
- **Session material stays out of sight.** The proxy never prints or logs a session's ID, address or token, or a credential. It drops the plugin's line that names the session and the plugin's error stream, starts no plugin that has a logging configuration, and maps a failure of the plugin to one of its own fixed sentences. No spike writes any of it to its public record (section 10).
- **A student's own AWS credentials are kept away from the plugin.** A student may hold some, for something else; the plugin would find them and sign with them, as a principal of another account that started nothing. A presigned address switches the plugin's credential lookup off `[E37]`, and `[S13]` connects on a machine that holds unrelated credentials to show it. In the fallback, the session's credentials are in the plugin's environment, where they come first.
- **EC2 Instance Connect Endpoint, weighed again.** The API could presign an endpoint's tunnel as it signs a session's address, so a student would hold no AWS identity there either `[E36]`. But a VPC holds one endpoint, an endpoint carries 20 connections at once, and a connection is cut at one hour, none of it adjustable `[E36]`: an editor opens several connections, and a class has up to forty students. Every seat would also have to admit the endpoint on port 22. It stays rejected.

### 6.3 The host's inference key

A host needs the endpoint, and must not hold the student's API key: a host is where agents run code from the internet, the student's key outlives the host, and it commands the student's other hosts. So each host has a key of its own, and that key is made on the host.

- **How it comes to exist.** The host generates it and the host issuer records its hash (section 5.1). Nothing mints a key and sends it: no route hands one out, so there is no token to steal, to spend early or to lose in a retry.
- **What it is.** An item in the keys table like a student's key: the same student, the same alias, the same concurrency limit, with two differences. It carries a kind, `host`, and its launch ID; an item with no kind reads as `student`, so no existing key changes. Its expiry is the earliest of three times: the host's latest end, eight hours after the launch time EC2 reports, and the course-end expiry of every key. The gateway reads it as it reads any key and changes in nothing. Usage from a host is logged under the student, and a host's requests share the student's four concurrent requests with the laptop's, because the gateway counts slots per student.
- **What it opens.** Inference during sessions, with the two read routes that any key opens, the status and the model list; and one route of the hosts API, `GET /hosts/self`, for the host's own end. The hosts API refuses it everywhere else, so it cannot launch, list, change, remove or connect to a host. The issuer refuses it on its revocation route: a host ends by `rhi host rm`, not by a key that revokes itself.
- **What the issuer's limits count.** Two installations per student, and a number of issuances a day, count keys of kind `student`. A student's hosts use up neither.
- **Its end.** The host issuer revokes it when the sweeper ends the host, on the condition that it is a host's key of that launch. It would expire at the latest end regardless. The gateway's lookup cache keeps a revoked key alive for up to 60 seconds, as for any key.
- **Revoking everything really revokes everything.** `rhi revoke --all`, a removal from the roster and an erase all go through one function, which today revokes the keys it finds. A host that is still `launching` has no key yet, and would get one a moment later. So that function first raises a counter kept per student in the keys table, the **revocation generation**. A launch records the generation it saw; the enrolment's transaction checks that it has not moved; the sweeper ends every host whose generation is not current. A host launched before a revocation therefore never obtains a key after it, and ends within about two minutes.
- **Who writes the keys table.** Today the issuer and the admin CLI. The host issuer becomes the third. The table is keyed by a key's hash alone, so IAM cannot limit a writer to keys of one kind: the host issuer can do what the issuer can, write a key for any student. It is built from the issuer's package, reviewed as the issuer is, reachable from no network, and invocable by the hosts API and the sweeper only. Neither of those two writes the keys table (section 8.4).

**The harnesses on a host.** The enrolment configures Claude Code as `rhi login` does on a laptop, and OpenCode and Pi with the entries the student guide gives; on a host, `rhi token` prints the host's inference key, so these configurations are the laptop's. The enrolment cannot configure Codex: its profile names the default pool's model, which only the gateway's model list gives, and the host's key is not recorded yet when the enrolment runs. A student connects only to a `ready` host, whose key is recorded, so the login script (section 4.3) runs `rhi harness on codex` at the first login that finds no profile, and sets OpenCode's variable `RHI_API_KEY` from `rhi token` in every interactive shell. The student guide tells a laptop's user never to keep that variable in a startup file, because the student's key outlives the shell and commands their hosts. A host's key is the host's own: it opens inference, the two read routes and `GET /hosts/self`, it is revoked when the host ends, and its file is already readable by every process of `ubuntu`, the agents' included; a variable that holds it exposes nothing the host does not. A student who starts a harness on a new host is talking to the course's models with nothing to set up. Section 6.4 says how to turn that off; a Codex profile switched off keeps its emptied file, which no login writes again.

### 6.4 The student's own credentials

The platform gives a host its inference key and nothing else. On a host the student signs in to GitHub and, if they wish, to their own model subscription, with the tools' own device flows, as on a new laptop. The guide recommends a fine-grained GitHub token limited to the repositories of the task and with an expiry, because a forwarded SSH agent stops working when the student disconnects and the agents keep running.

A new host is a new machine: the sign-ins are done again. At a default life of one hour this is the friction a class will feel first, and it is the price of keeping nothing (decision 12).

**A harness on a personal subscription.** A harness configured for the course sends what it is given to the course's endpoint. Before signing a harness in to a personal subscription, the student takes the course's entries out of it: `rhi harness off <harness>` removes them and `rhi harness on <harness>` writes them back. The client has neither command today, and no `logout`; both are part of phase H2, with a test that a harness switched off sends nothing to the course's endpoint.

**What remains:**

- **The student's API key now commands their hosts.** Whoever holds it can launch hosts in the student's name, open a shell on those that run, move their ends and remove them. `rhi revoke --all` ends them all within about two minutes (section 6.3). What was signed in on those hosts, a GitHub token or a subscription, was within reach of whoever held the key: the leaked-key runbook gains the step of revoking those too (section 9). Decision 18 asks whether a command on hosts should need more than the key.
- **A host runs whatever its student and their agents run, with open egress,** from an address of the owner's account (section 13).
- **A student can read everything on their host:** its inference key, which is theirs anyway, and the instance role's credentials, which open no control channel of another host and give no login on one (sections 4.3 and 6.2).
- **A student can open their own host.** With `sudo`, a student can add keys, start a tunnel or publish a port through a service on the internet. What the platform promises is whom it admits, not what a student does with a machine they control.
- **Hosts of one student trust the network between them.** A host that is taken over reaches every port of its siblings. It gets no shell on them: the platform sets up no login from one host to another (section 6.5).

### 6.5 Network

- **Placement.** A host has one network interface in a private subnet of the existing VPC, no public address, and one security group: its student's seat. The private subnets hold about four thousand addresses each.
- **Egress is open.** A host reaches any address on any port. Traffic to the internet leaves through the existing NAT gateway; traffic inside the VPC takes the local route; traffic to the region's S3 takes the VPC's gateway endpoint. Nothing filters it and nothing inspects it. NAT data is billed by the gigabyte (section 11.1).
- **A seat is a security group that admits only itself.** The stack creates `seats` of them, 48 by default: each has one inbound rule, every protocol from the group itself, and open egress. Seats are created by the stack, not at launch, so that every inbound rule there will ever be is in the synthesized template, where the policy test reads it; a function that could create groups could also write a rule that admits the internet. The quotas allow far more `[E38]`.
- **A student keeps one seat for the course.** A student takes a free seat at their first launch and holds it from then on, with or without a host. Forty-eight seats cover the largest class, the canary and the spikes' students. A seat that changed hands when a student's last host ended would rest on EC2 saying that nothing is left in it, and EC2's answers lag `[E41]`: an instance from an unanswered launch, appearing late, would join the next student's network. With a seat kept, a late instance is always among its own student's hosts.
- **A seat is freed only after it is seen empty.** When a student leaves the roster or is erased, the admin CLI marks the seat draining. The sweeper frees it, and deletes the student's record with it, once no row names it and EC2 lists no network interface in its group, twice, ten minutes apart (section 5.1). A student who is enrolled again while their old seat drains is answered `busy` until it is free.
- **Host to host.** Hosts of one student reach each other on every port and protocol over their private addresses, across zones. Hosts of different students cannot reach each other at all. `rhi host ls` prints each host's private address. There are no DNS names in the first version.
- **No login between siblings by default.** A host's `sshd` admits only a key pushed for its student, so a host that browses the web holds nothing that opens the host with the GitHub token. A student who wants `ssh` from one host to another adds a key themselves; the guide has the three lines.
- **Nothing else in the VPC admits a host.** Every existing group but the edge's names the group it admits, never an address range: this is read from the network stack, and the system design states only its consequence (its section 6.5). The existing policy test would pass a rule that admits a narrow address range, so the invariant is restated for hosts and asserted whole (section 8.3): a seat's only ingress is itself; no other group names a seat or admits a range that covers the private subnets; and nothing but the hosts' launch path can put an interface in a seat. A host's role has no S3 permission, and the model bucket's policy refuses whatever does not come through the endpoint and grants nothing, so a host cannot read the weights. `[S16]` samples the paths from a host, on the TCP ports it lists: another student's seat, the internal load balancer, a pool instance, a task. It shows those paths closed; that no other port is open rests on the rules, which the policy test reads.
- **A host reaches the endpoint like any client,** by its public name, through the NAT gateway and the public load balancer, with its key.
- **One address for the whole class.** Every host leaves through the NAT gateway's address, which has two consequences:
  - The endpoint's WAF keeps its four rules and its redaction of key headers as they are. Its general limit, 2,000 requests in five minutes per address, is sized for a campus, and the NAT gateway's address is known to the stack: the general rule excludes it and a fifth rule gives it a limit of its own, 6,000 in five minutes `[E41]`. That limit is shared by every host. One host that floods the endpoint exhausts it for its classmates' hosts, though not for their laptops; the gateway's own limit of four concurrent requests per student is what keeps honest use far under it.
  - Services that ration by address ration the class as one client. Docker Hub gives an unauthenticated address 100 pulls in six hours `[E41]`: a class that pulls images will meet it. The guide says to `docker login`, which counts per account, and to prefer AWS's public gallery for base images.
- **A variant in which each host has a public address** would remove both consequences and the NAT charge: hosts in the public subnets, each with its own address, at half a cent an hour, and still no inbound rule from outside the seat. It gives a host a public address, which the first proposal promised not to; it is decision 20, and the recommendation is to start private.

### 6.6 Privacy

**Records.** Each launch, enrolment, change of end, connection and end is one structured line in the log group of the function that did it: the alias, the host's name, the size, the instance's ID and private address, the time. It is usage metadata about a student, and is kept as the rest is, to the course end plus 90 days (system design, section 6.6).

**What the records can attribute.** They say which students had hosts running at a given time, from which launch to which end. Every host leaves from one address, and flow logs are off, so an abuse report that gives a time and that address narrows to the hosts running then, not to one. Decision 21, flow logs, is what would narrow it to a host.

**What is not kept.** Nothing typed or shown in a session: Session Manager does not log SSH sessions `[E37]`, and the design adds no logging of its own. No file of a host: the disk is encrypted and deleted with the instance. No record of what a host connected to. A host sends no metrics, so the platform does not know what runs on it. The enrolment's output, a hash and a public key, stays in Systems Manager's command history for the time that service keeps it.

**What changes for the student, and goes in the privacy notice** before the first student launches a host: that launches and connections are logged under their alias; that the owner of the account can connect to a host and read its disk while it runs; that a host's traffic leaves from the course's address. The Class live dashboard, which is projected, shows nothing about hosts.

**Export and erase.** The admin CLI's export reads the three functions' log groups for the student's lines. Its erase first raises the student's revocation generation, so that their hosts end (section 6.3), and waits until no row of theirs is left; it then marks their seat draining, and the sweeper removes their record when it frees the seat (section 6.5). The counter itself is deleted last. Log lines and metric series under their alias are not deleted one by one: they age out with the 90-day retention, as the system design's do, and nothing new is written under an alias once the student has no row.

## 7. Observability

**Metrics** go to Managed Prometheus, pushed by the three functions as the scaler pushes its own: hosts by size and state; vCPUs in use and the cap; seats held and draining; launches and refusals by cause; the time from launch to ready, and its enrolment part; failed starts and failed enrolment attempts; connections opened; the sweeper's last completed run and its incomplete runs; the age of the oldest instance; the difference between the counts and the rows. One series is per student, hosts running by alias and size, and it exists only in Prometheus (system design, section 6.6).

**A Hosts dashboard** shows them. It also shows the NAT gateway's bytes, with their limit as a reading: the gateway carries the pools' image pulls, the tasks' traffic and every other workload of the VPC, so the figure is an upper bound on what hosts sent and received, not a measure of it.

**Alarms** are in CloudWatch, so that they work when Grafana is down: the sweeper has not completed a run for five minutes; the oldest instance that carries the tag is past eight hours and a quarter; the vCPUs in use, averaged over 24 hours, are over half the cap; the API's errors. The sweeper publishes three numbers to CloudWatch for them at each run, none of them per student: that it completed, the age of the oldest instance, the vCPUs in use. The third alarm reads an average, not a sum, so that it does not depend on how many times the sweeper ran.

**What a host reports:** nothing (section 4.3). Records and what they can attribute are in section 6.6.

## 8. Delivery

### 8.1 Repository layout

```
src/rhi/hosts/               the hosts stack: table, seats, image, launch template, enrolment document,
                             SSH document, the three functions, alarms
services/hosts/              the hosts API, the sweeper and its decision function
services/issuer/             the host issuer, beside the issuer whose package it shares
services/hosts/image/        the image recipe's components and its test component; the script, the unit and
                             the login script
services/common/             the host causes, the host row, the key's kind and the revocation generation
client/                      rhi host: up, ls, set, rm, ssh, ssh-config, proxy; rhi harness: on, off
admin/                       rhi_admin host: ls, rm, close, open, check
dashboards/                  the Hosts dashboard
tests/unit/hosts/            the API's rules, the sweeper's decision, the enrolment's checks
tests/synth/, tests/policy/  assertions and invariants over the hosts stack
spikes/                      S12 to S18
docs/                        the student guide's chapter, the privacy notice, the runbooks of section 9
```

### 8.2 Pipeline

The hosts stack is one more stack of the stage that the pipeline deploys (system design, section 8.2). Four things change in the pipeline, and the last two touch protected paths, which the issues that make them name.

- **Order.** The hosts stack reads from the network stack (the VPC, the listener), the access stack (the keys and roster tables) and the observability stack, and nothing reads from it. It deploys last. Parked, it builds nothing that reads an export that parking deletes, and deploys before the stacks it read from: one more entry in the stage's parked order, under the rule and the test that hold that order today. The pipeline's reporter gains its grant to read the stack's events, acknowledged as each stack's is.
- **The image build is inside the deployment** (section 4.2). A build that fails, fails the execution at its last stack, after the endpoint's stacks have changed and before the stage's verification runs. Decision 24 weighs building it beside the deployment.
- **The hold.** The pipeline's hold step waits today while a session is active (system design, section 8.2). On a deployment that parks, it also waits while the hosts table holds a host row (section 8.5). On any other deployment it does not wait for hosts, because a deployment replaces none (section 4.2).
- **Verification.** After a deployment, the verify step does with hosts what it does with the endpoint, with the canary's key and through the public API: it launches one small host for the minimum lifetime, waits for `ready`, connects with SSH and runs one command, calls the mock pool from the host with the host's inference key during the session the step already books, removes the host and sees it gone. The step's build holds AWS credentials of its own, which a student's machine does not: it connects through the same proxy, which keeps the plugin from using them (section 6.2), so that what is verified is the student's path. The plugin is installed in the build at a pinned version.

A verification that was not run is never taken for one that passed: the step has that contract today, with a reason from a fixed list for each case. Hosts add reasons to the list, each distinct: launches are closed; the class is at its cap; EC2 had no capacity; the stage is parked, which exists. The step never opens launches that the instructor closed, and never changes the cap. A run that fails half-way removes its host in a final step, and the host has the minimum lifetime in any case. It costs under a cent and adds about two minutes, both estimates.

### 8.3 Checks on a pull request, and the protected tests that change

`scripts/check.sh` runs for hosts what it runs for the rest: unit tests of the API's rules, of the sweeper's decision and of the enrolment's checks, with no AWS; assertions over the synthesized hosts stack; the invariants.

These invariants bind today and must change, each named by the issue that changes it and approved as a protected change:

| Test | Today | With hosts |
| --- | --- | --- |
| `tests/policy/test_pipeline.py` | No role but the promotion job's may start an instance; what the hold may do | Also the hosts API, only under the conditions of section 8.4, and the image's execution role, only for a build. The hold may also read the hosts table |
| `tests/policy/test_single_writer.py` | One writer of a pool's size | Also: one role launches hosts, one role terminates them, and of the three functions only the host issuer may write the keys table |
| `tests/policy/test_fleet_cap.py` | The GPU fleet's cap | Also `max_vcpus` and the maximums per student, each under a ceiling |
| `tests/policy/test_no_public_ingress.py` | No group but the edge admits every address. A narrower literal range would pass | Also, asserted exactly and over every form a rule can take in a template, inline, standalone or across stacks: a seat's only ingress is itself; no other group names a seat; no group admits a range that covers the private subnets; no launch template, service, task or build configuration but the hosts' launch path names a seat |
| `tests/policy/test_instance_role.py` | The pools' instance role | Also the hosts' role, with exactly its five actions, and the build instance's |
| `tests/policy/test_stateful_resources.py`, `stateful_logical_ids.json` | The stateful resources and their logical IDs | Also the hosts table |
| `tests/policy/test_iam_wildcards.py`, the acknowledged findings | No wildcard IAM | Whatever EC2, Systems Manager and Image Builder force to `*`, such as describing instances and reading a command's result, each acknowledged with its reason |

Two invariants bind the hosts stack as they are, with no change: `tests/policy/test_retention.py`, which wants a retention on every log group and no alarm or metric with a dimension per student, and `tests/policy/test_trust.py`. The test of the parked synthesis, `tests/synth/test_parked.py`, binds it too, by its list of types: the table, the seats and the roles may stay, and the functions, the schedule, the alarms, the launch template, the two documents and the image may not.

A template can show what a role is granted. It cannot show that EC2 enforces a condition as written, so the conditions of section 8.4 are also tried against the deployed roles, allowed and denied case by case (`[S18]`).

### 8.4 The trust boundary

**The hosts API launches machines, and opens shells on them, for whoever presents a student's key.** The system design's boundary is the merge to `main` (its section 8.4), and it stands. This section adds what each part of the subsystem could do in the wrong hands, through a defect or through its role's credentials, and what would still hold.

| Taken over | Could | Could not | What would still hold |
| --- | --- | --- | --- |
| The hosts API | Launch instances of the four types from the hosts' template into any seat, with no row; write any row, count or seat; push a key and open a session to port 22 of any host, and so reach every student's host; make up a row and have it enrolled, and so obtain an inference key in the name of any student on the roster; pass user data to an instance it launches, which IAM cannot forbid | Terminate anything; launch another type, image, role or subnet; write the keys table; touch a pool instance; open a session with another document, and so to another port or to a shell | The account's vCPU quota, on the number; the sweeper's rule that ends any tagged instance after eight hours, on the time, and with it the key's expiry; the alarms |
| The sweeper | Terminate any instance that carries the tag; delete rows, give back counts and free seats that are in use; ask for an enrolment, or for the revocation of a host's inference key; deregister any AMI of the hosts' image, the one hosts launch from included, with its snapshots, so that no host starts until an image pull request builds a new one | Launch; open a session; write a key; touch an instance without the tag; remove an image of another recipe, or a snapshot without Image Builder's tag | The quota. A seat freed while in use would put two students in one network, though in no shell. A running host keeps running on an image that is gone |
| The host issuer | Write any item of the keys table: issue or revoke a key for any student. Run the enrolment document, and no other, on any tagged host | Launch, terminate, open a session, run another command | Nothing more than holds for the issuer, whose authority this is: review, and no route from any network |
| A host, by its student or by code an agent ran | Use open egress; reach its student's other hosts on every port; read its own inference key and its role's credentials; register the agent's end of a session whose live ID it holds, which IAM cannot refuse, and perhaps open it, which is untried (section 4.3) | Reach another seat, a pool, a task or the internal load balancer; call an AWS API beyond its agent's channels; command any host; pass the pinned host key of another host, and so read a connection or log in | The seat; the role's five actions; the pinned host key; the end |
| A student's API key | Everything that student can: launch up to the maximums, connect, move ends, remove hosts, and inference in their name | Anything of another student | The maximums per student; `rhi revoke --all` |
| A host's inference key | Inference in the student's name during sessions, and reading that host's own end, for the host's life at most | Anything else of hosts | Its expiry; the student's four concurrent requests |
| The material of one session: its ID, signed address and token (section 6.2) | Carry bytes to port 22 of one host; open that session before its student, or within 120 s of its end, or cut or stall its connection; reach that host's `sshd` before authentication; see what SSH sends in clear | Log in; read what is typed; open another session, or its own 120 s after its end, once `[S13]` has shown both | The pushed key's sixty seconds; SSH's authentication and encryption, and the pinned host key |

Four statements follow, and accepting the design accepts them:

1. **Isolation between students rests on the hosts API.** It chooses the seat and it opens the sessions. Nothing below it would keep one student from another if it were taken over. This is the same kind of trust the system design places in the issuer for authentication.
2. **The quota is the independent bound on number.** The policy test on `max_vcpus` bounds a value that the function reads; the function's role could launch without the transaction. What it cannot do is launch past the account's quota, which is why the owner sets the quota just above the cap (section 8.6).
3. **Eight hours is the independent bound on time.** The sweeper ends every tagged instance launched more than eight hours ago without consulting a row, and the host powers itself off five minutes later.
4. **A session's token is the credential of a connection.** In what was measured, nothing else stopped an opening. Once `[S13]` has shown each token tied to its own session and refused within 120 s of that session's end, whoever holds a token can cut that one connection and reach that host's `sshd` before authentication, until 120 s after the session's end at most; SSH's authentication and the pinned host key keep a login, and a reading of what is typed, out of reach (section 6.2).

**The IAM that carries this.** Beside the hosts' own instance role (section 4.3), five roles do the work, each written out with no wildcard on a resource it can name:

| Role | May | May not |
| --- | --- | --- |
| Hosts API | Run instances: from the hosts' launch template with its image and settings not overridden, of the four instance types, into the private subnets, with security groups that carry a seat's tag, with the tags `rhi-host` and `rhi-seat` in the request and no other tag key; create those tags in a launch only; pass the hosts' instance role to EC2 and no other role. Push a key to an instance that carries the tag, for the user `ubuntu`. Start a session on an instance that carries the tag, with the stack's document `rhi-host-ssh` and no other. Open the data channel of the sessions it started: sessions of the deployment's own account and region whose tag `aws:ssmmessages:session-id` equals `${aws:userid}`, as AWS's sample policies write it `[E37]`, so that the address it presigns, with the credentials that started the session, is one IAM allows. That the grant is needed, or enough, only a service that checks signatures can show (section 6.2). Read and write the hosts table. Read the keys table. Invoke the host issuer and the sweeper | Terminate, stop, start or modify an instance; change a tag or a security group; write the keys table; send a command; start a session with another document |
| Sweeper | Terminate instances that carry the tag `rhi-host`. Describe instances and network interfaces. Read and write the hosts table. Read the keys table. Invoke the host issuer. Write its log, its metrics to Prometheus and its three numbers to CloudWatch, under one namespace. For the image's cleanup: describe the hosts stack alone, by its own ID; describe launch template versions and images, which EC2 grants only on every resource, for requests in the stack's region alone; deregister an image of the region whose tag `Ec2ImageBuilderArn` names an image of the hosts' recipe; delete a snapshot of the region that carries Image Builder's tag `CreatedBy` | Launch; open a session; send a command; write the keys table; describe another stack; deregister an image of another recipe, or without the tag; delete a snapshot without Image Builder's tag |
| Host issuer | Send the enrolment document, and no other, to instances that carry the tag, and read a command's result. Describe instances. Read the roster table; read and write the keys table; update a host's row | Launch, terminate, open a session |
| Image execution role | What Image Builder needs to run one build in the hosts' subnets: start and end its build and test instances, create the image and delete the one it replaces | Launch from the hosts' template, or into a seat |
| Build instance role | What a build or test instance needs: the agent's channels, reading the recipe's components and Image Builder's own tooling, writing the build's log. It is written out, because the invariant admits no AWS managed policy on an instance role, where AWS's guide attaches two `[E39]`; `[S15]` confirms a build runs under it | Anything of the hosts table, the keys or the seats |

- **The launch statement follows the promotion job's,** which is this repository's one existing grant to start an instance: the launch template named and its resources not overridden, a tag required in the request, tagging allowed only as part of a launch, one role passed to one service `[E41][E43]`. The hosts' statement adds the instance types, the subnets and the seat tag on the security group. Tag keys are limited to the two, so that a host cannot be launched with the tag of a pool, of the promotion job or of a build.
- **Run Command is granted as the spikes' role holds it:** the document in one statement, the instances by their tag in another, and the result read by an action that AWS grants only on every resource, acknowledged `[E43]`.
- **A session is granted by the instance's tag and the stack's document,** and a pushed key by the tag and the operating-system user `[E36][E37]`.
- **IAM cannot restrict user data.** The template sets none and the API passes none, which a unit test of the API holds; the table above counts what a taken-over API could do with it.
- **The permissions boundary proves no grant.** It denies what no role of the stage may do, among it creating a service-linked role, which is why the image has an execution role (section 4.2). The bootstrap policies do not change. Whether these roles can do what the table says, and nothing near it, is read from the synthesized template by the tests of section 8.3 and tried on the deployed roles by `[S18]`.
- **The instructor's commands** run with the instructor's own credentials, as the session commands do: they write the hosts table and ask the sweeper for a run.

**What a deployment publishes** is unchanged in kind: statuses and reasons from fixed lists, and numbers (system design, section 8.4). Section 10 lists what hosts add to what must never be published.

### 8.5 Production without staging

There is one environment (system design, section 8.5). What stands in for staging, for hosts:

- **Launches open in three steps.** The class record says whether launches are `closed`, open to the `canary` only, or `open`. The first deployment creates it `closed`. `canary` admits the canary's key and the spikes' students, which is what the verification and `[S17]` use. The instructor opens launches to the class when phase H2 is done. No deployment moves the setting.
- **A deployment replaces no host** (section 4.2). The functions are replaced between requests; a launch that a deployment interrupts is finished or taken back by the sweeper, as any unanswered launch is (section 5.4).
- **`parked` keeps the hosts table and the seats, and nothing that acts.** The three functions, the sweeper's schedule, the alarms, the listener rule, the enrolment and SSH documents, the launch template and the image go, as the parked synthesis requires of functions, schedules and alarms today. Nothing can launch a host in a parked stage, and nothing could end one.
- **So a stage is parked only when it holds no host.** The park-and-unpark runbook gains a first step, `rhi_admin host close --now`, which ends every host within about two minutes. The pipeline enforces what the runbook asks: on a deployment that parks, the hold waits while the hosts table holds a host row (section 8.2). It closes nothing itself. A parking deployment that finds launches open and students launching waits, and fails at the hold's own limit: the stage stays unparked, which is the safe direction.
- **Unparking builds the image again,** which makes that deployment an estimated 20 to 60 minutes longer. Keeping the image while parked would cost under a dollar a month and need the launch template to stay with it; decision 23.

### 8.6 What the owner does once

Each needs the account, so no agent can do or check it. With the capability it needs and what discharges it:

1. **The quota.** Ask for "Running On-Demand Standard instances" to be raised to 112 vCPUs at the defaults: the class cap of 96, and 16 for what else runs under the same quota, which is the mock pool's instances and an image's build and test instances `[E40]`. The 16 is a round number, to be set from what the account shows in use: the quota is a bound of section 8.4, so it is asked no higher than needed. Capability: the account's Service Quotas. Done when `aws service-quotas list-service-quotas --service-code ec2` shows the new value.
2. **The family, per zone.** See that each of the four instance types is offered in each zone the private subnets use. Capability: read access to EC2. Done when `aws ec2 describe-instance-type-offerings --location-type availability-zone` lists them, filtered on the family.
3. **The signing notice.** Watch the account's AWS Health dashboard for a notice on Session Manager's signed data channel: AWS publishes no date. When one comes, record the date it gives in decision 14, and from that date take S13's run `linux` again. Its canary row, beside its control in the same run, a freshly signed address that opens, shows whether the service checks signatures yet; its `connects` shows whether the hand-off still works. If it does not, the fallback is taken by a decision of its own (sections 6.2 and 15). Capability: the account's Health dashboard, and what S13 needs. Done when the date is recorded and the run is merged.
4. **Session Manager's settings for the account.** Read the session preferences: the idle limit, which `[S13]` may ask to raise to 60 minutes, and whether a maximum duration is set for sessions, which would cut a long connection. Capability: read access to Systems Manager.
5. **Image Builder's role, before the first build.** Record whether the account already holds Image Builder's service-linked role: `[S15]`'s result means something only if it did not `[E39]`. Capability: read access to IAM.
6. **The alarms arrive.** Set one of the hosts' alarms to its alarm state by hand and see the notification come. Capability: write access to that alarm. Done when the message is received.
7. **The emergency drain, once.** With test hosts running, follow the runbook of section 9 that ends every instance carrying the tag with the owner's own credentials, and see none left. Capability: EC2, with the owner's credentials.
8. **The spikes.** Run S12 to S16 from a checkout, with the owner's credentials, against the fixture of phase H0; start S17 as a pipeline job and run S18 once phase H1 is deployed; take S13's client run on macOS, with the hand-off and the stack's document, as on Linux, and try its editor over SSH from Linux, where a student on Windows works, in WSL (HA5).
9. **The decisions** of section 15 that a phase waits for; the rollout table names them.

And recurring: after each class with hosts, read the Hosts dashboard for launch times, refusals and failed starts, and run `rhi_admin host check`.

### 8.7 Amendments to the system design

This design, accepted by [ADR 0004](../adr/0004-agent-hosts.md), changes these statements of the system design. The ADR records each as an amendment.

| Section | Today | Becomes |
| --- | --- | --- |
| 0, 5.6, 6.2, decision 13 | "Nothing runs outside a session"; "no student's request starts a machine"; "nothing a student sends starts a machine"; "no request that starts a machine" | True of the inference pools, and scoped to them. A student's `rhi host up` starts a host, whenever launches are open (decision 13 here) |
| 4.3 | "Instances have no public IP and no SSH"; "User data holds no settings" | The first is true of pool instances; a host has no public address and accepts SSH from its student through Session Manager. The second stands for hosts too |
| 5.1, 8.4 | One writer of a pool's size; only the promotion job starts an instance | Also three single writers for hosts (section 5.1). The hosts API launches hosts, and Image Builder launches a build and a test instance in a deployment that changes the image |
| 6.1 | `rhi login` configures the harnesses on the student's machine | Also: on a host, the enrolment configures Claude Code, OpenCode and Pi, and the login script Codex and OpenCode's variable `RHI_API_KEY`, which a host may keep set because its key is its own and ends with it (section 6.3); `rhi harness on` and `off` |
| 6.4 | "Leaves nothing reusable on the student's machine except the key itself"; one key per installation; the key gives inference "and nothing else" | The laptop also holds the student's SSH key pair, which opens nothing without a key pushed by the API. Also one inference key per host, issued by the host issuer, the third writer of the keys table beside the issuer and the admin CLI. The student's API key also commands their hosts |
| 6.5 | "The public ALB reaches only the gateway, the issuer and Grafana"; four WAF rules | The public load balancer also reaches the hosts API. A fifth rule limits the NAT gateway's address, which the general rule then excludes. "No security group for an instance or task admits traffic from the internet" stands, restated for seats (section 8.3) |
| 6.6 | What is kept, and what a student is told | Also the hosts' records; that the owner can reach a host; section 6.6 here |
| 8.1, 8.2 | The layout; the hold; what verification does and its reasons for not running | Sections 8.1 and 8.2 here |
| 8.5, 11.2, 11.3 | One environment; what `parked` removes; the guardrails | Sections 8.5, 11.2 and 11.3 here |
| 9 | The runbooks | Section 9 here |
| 17 | The defaults | Section 17 here |

Two further changes are not amendments. If the fallback of section 6.2, the connect role, is ever taken, the system design's statement that a student has no AWS identity changes: a student's machine then holds, for fifteen minutes at a time, credentials of a connect role for one host, which can start several sessions to its port 22. Public SSH (section 6.2) would change the network's first invariant, and is not proposed.

## 9. Operations

**For the instructor,** in the admin CLI, with the instructor's own AWS credentials as for sessions:

| Command | What it does |
| --- | --- |
| `rhi_admin host ls` | Every host: alias, name, size, state, age, time left; the vCPUs in use against the cap; the seats held and draining |
| `rhi_admin host rm <alias> [<name>]`, or `--all` | Ends a student's hosts, one of them, or every host |
| `rhi_admin host close [--now]` | Refuses new launches; with `--now`, also ends every host, by a cutoff that reopening does not undo |
| `rhi_admin host open [--canary]` | Accepts launches again, from the class or from the canary only |
| `rhi_admin host check` | Compares the rows, the counts, the seats, the hosts' inference keys and EC2's instances, and prints each difference. It changes nothing |

`close` and `open` write the class record; `rm` writes rows; each asks the sweeper for a run. None calls EC2 to end anything.

Runbooks delivered in phase H2, each tested once:

Close and drain every host · Emergency drain when the sweeper is broken, with the owner's credentials · A student's key has leaked: revoke, and what to revoke upstream · An abuse report against the account's address · The sweeper is not running · Hosts will not start: enrolment, image, capacity · Park and unpark with hosts · Course end

- **The emergency drain** is the one place where something other than the sweeper terminates hosts: the owner, with their own credentials, ends every instance that carries the tag `rhi-host`. It is tested before the first student launches a host (section 8.6).
- **A leaked key** is the existing runbook with two steps more. `rhi revoke --all`, or the admin's revocation, ends the student's hosts. Then the student revokes what was signed in on those hosts, a GitHub token or a model subscription's session, at its issuer: whoever held the key could open a shell where those were.
- **Course end** needs nothing for hosts beyond the system design's: there is no volume, snapshot or stopped instance to find. `rhi_admin host close --now`, then the retention runs out.

Patching: a host lives eight hours at most and starts from the image, so a host is patched by a new image. The base, the agent, Docker and the harnesses are pins in the recipe; a pull request that moves one rebuilds the image, and its test component runs before any host starts from it (section 4.2). The owner moves the pins when a harness or the base publishes a fix, as the GPU image's parameter is moved today.

## 10. Keeping the repository public-safe

The system design's three classes (its section 10) cover hosts with no new rule. What hosts add to each:

| Class | Hosts add | Rule |
| --- | --- | --- |
| Credentials | A session's ID, signed address and token, the connect role's credentials, a host's inference key, an SSH private key | Never in the repository, a log, an error, a status, a metric or a spike's record. The proxy and the functions do not log them at any level; the proxy drops the plugin's line that names the session, and starts no plugin that has a logging configuration |
| Private by policy | Instance IDs, private addresses, the NAT gateway's address, the IDs of seats and of the image, the names students give their hosts, aliases | In the functions' private log groups and in the admin CLI's output only. Never in the repository, in a public status or in `docs/measurements/` |
| Discoverable | That the subsystem exists, its routes, its causes, its defaults | Public, as this document is |

| Risk | Control |
| --- | --- |
| A spike publishes what it saw | A spike's record is numbers and outcomes from a fixed list: durations, counts, pass or fail per case. No instance ID, address, host name, session material, or line of the plugin's or of AWS's output |
| The plugin or AWS says something identifying, and a student pastes it into an issue | The proxy maps every failure of the plugin to one of the CLI's own fixed sentences and does not relay the plugin's diagnostics; the hosts API answers with a cause (section 5.3) |
| A student names a host after something private | A name is the student's text. It appears in their own terminal and in private logs, and nowhere public |
| The verification's status carries a detail | Its reasons are an enumerated set (section 8.2) |

As in the system design, these controls give no guarantee: keeping real values out of what is written is up to whoever writes.

## 11. Cost

Prices are US East list prices `[E40]`. Every figure that rests on how students will use hosts is an estimate, and so is every figure in section 11.2.

### 11.1 Host time

| Size | An hour | The default hour, with its disk | Eight hours, with its disk |
| --- | --- | --- | --- |
| `small` | $0.0958 | $0.10 | $0.79 |
| `medium` | $0.1915 | $0.19 | $1.56 |
| `large` | $0.3830 | $0.39 | $3.09 |
| `xlarge` | $0.7661 | $0.77 | $6.16 |

- **A plausible course.** Twenty students who each run one medium host for two hours in each of the five sessions use 200 host-hours: about $39. The usage is an assumption.
- **A student's worst case.** Every size at its maximum for eight hours: $8.59 with the disks, and then the hosts are gone.
- **The class's worst case, in instances and disks.** The cap of 96 vCPUs held full: $4.60 an hour of instances, and at most $4.76 with their disks, when all of it is small hosts. That is $114 a day and about $3,420 over thirty days. Only a class that relaunched everything every eight hours, day and night, reaches it.
- **Data has no ceiling.** Data through the NAT gateway is $0.045 a gigabyte `[E40]`, and egress is open: a host that pulls 10 GB of images and packages pays $0.45, more than four hours of a small host, and nothing in this design stops a host from sending a terabyte. The time and number bounds above are bounds on instances, not on the bill. AWS Budgets alerts, which exist, are what shows it.
- **A stopped host would cost** its volume: $2.40 a month for 30 GiB, per host kept `[E35]`. This design keeps none.

### 11.2 What does not scale to zero

| Item | A month | Note |
| --- | --- | --- |
| The image's snapshot | $0.50 to $1.50 | From the image's size; zero while parked |
| The WAF's fifth rule | $1 | A rule's list price `[E18]` |
| Four alarms and three custom metrics | about $1.30 | Prices from memory `[E43]`; zero while parked |
| The sweeper | cents | 43,800 short runs, each with a few reads |
| The hosts table, the logs | cents | On demand |
| Seats, launch template, document, the API and the host issuer at rest | $0 | |

Three to four dollars a month, against the endpoint's $150 (system design, section 11.2). An image build is two small instances, one to build and one to test, for under an hour between them: under twenty cents. The verification's host is under a cent per deployment.

### 11.3 Guardrails

As for the endpoint, nothing here stops a class on its own because of cost: the owner decides, and the system makes sure they see.

- **Time:** every host ends, at most eight hours after its launch, by the sweeper and, failing it, by the host itself.
- **Number:** the maximums per student; the class cap, held by a policy test; the account's quota, which holds whatever the functions do.
- **Sight:** an alert when the vCPUs in use, averaged over 24 hours, pass half the cap: 48, which is 1,152 vCPU-hours in a day; the Hosts dashboard; AWS Budgets alerts, which exist already and are the only sight on data.
- **Switches:** `rhi_admin host close --now`, and `parked`.

## 12. Why this will work

Each load-bearing mechanism, the evidence for it, and what is still assumed.

| Mechanism | Evidence | Still assumed |
| --- | --- | --- |
| A baked image is at a prompt in tens of seconds | Third-party measurements of comparable launches `[E35]` | The figure for this image and this family, and when the agent can take a command: `[S12]` |
| Run Command reaches a private instance by its ID and returns that instance's output | Documented; the pools' contract check uses it in this repository `[E43]` | That the baked script answers as specified, and what a command sent too early meets: `[S14]` |
| A transaction over items of several tables, all or nothing | Documented `[E43]` | — |
| Maximums by a DynamoDB transaction | The mechanism the system design uses for its counters | Under a race: `[S17]` |
| A repeated launch starts no second instance | Documented for one zone; another zone can start one `[E41]` | That an unanswered launch is found or ended: `[S17]` |
| SSH to a private instance through Session Manager | Documented, with AWS's SSH document; the stack's document, its port fixed, connected in `[S13]` `[E37]` | Idle behaviour, transfer speed, editors: `[S13]` |
| The plugin opens a session that the platform started and signed, on its token | The command form is documented, and the environment variable and the handling of a signed address are read from the plugin's source; that no check of a signature or of IAM stopped the openings tried was measured on Linux `[E37]` | That a token opens only its own session, once, and stops opening it within 120 s of its end, and the client on the three systems: `[S13]`. Whether the service accepts the signed address from another machine once it checks signatures: not documented; S13's canary row and the fallback (section 13) |
| A key pushed by Instance Connect is good for 60 seconds | Documented; preinstalled on Ubuntu `[E36]` | That the baked `sshd` settings keep it working: `[S14]` |
| `ssh` trusts an SSH host key that its proxy command wrote | How OpenSSH orders a proxied connection, from memory `[E43]` | On the three systems: `[S13]` |
| The stack builds the image and fails with it | The resource and its test stage are documented; the waiting and the failing are read from the provider's source `[E39]` | `[S15]`, under the bounded role |
| No service-linked role with an execution role | Documented since June 2026 `[E39]` | `[S15]` |
| A group that admits only itself isolates a seat | Documented behaviour of security groups `[E38]` | The paths sampled from a host on the ports listed, and the emptiness of a drained seat: `[S16]`. Every rule: the policy test of section 8.3 |
| A host that powers off is terminated | Documented `[E41]` | — |
| The roles' conditions | Each condition is documented, and the launch statement follows one that works in this repository `[E41][E43]` | That they hold together on the deployed roles: `[S18]` for the logic, the verification for the allowed cases |

### Validation spikes

Each is a short experiment with a pass condition and a consequence, on the smallest size unless it says otherwise, and each records what it measured under `docs/measurements/` as numbers and outcomes (section 10).

They do not all run as the system design's spikes do. S12 to S16 need a person's machine or a person's judgement, and powers that no pipeline job should hold: launching, pushing a key, opening a session. The owner runs them from a checkout, with the owner's own credentials, against a fixture that the pipeline deployed in phase H0: the image, the launch template, the hosts' instance role, the enrolment document, the stack's SSH document, the connect role of section 6.2's fallback and two seats, with no API. Their scripts do by hand what the three functions will do. S17 runs as a pipeline job that the owner starts, through the public API, as the spikes' students. S18 is the owner's, against the deployed roles.

| ID | Question | Pass | If it fails |
| --- | --- | --- | --- |
| S12 | How long from the launch call to an authenticated prompt, stage by stage, on each size offered: running, `sshd` up, the agent able to take a command, the enrolment's two lines read, the session and the plugin started, the prompt. The API's own part is added from the verification's timings in phase H1 | Under 60 s at the 95th percentile, over thirty launches of each size spread over a day | A provisioned initialization rate on the volume, then a smaller image `[E35]`; if still slow, the guide states the measured figure. Not a reserve: the owner ruled it out |
| S13 | What the hand-off of section 6.2 lets a token's holder do and not do, and whether the fallback works. A row that asks whether something opens is read from the channel, by the plugin's or the websocket's own answer, never from an `ssh` command that failed, and beside a matched control in the same run: the same steps with the right token, or with an address signed afresh, open. Deciding: `connects`, with the signed address and the stack's document, with the plugin's credential lookup off and on a machine that holds unrelated AWS credentials; `token_opens_another_session`, one session's address with its signature intact, given another session's token, its control that session's own token; `opens_an_ended_session` at 120 s, labelled `seconds`, a session's token tried 120 s after the session was terminated, its address signed afresh then, so that a refusal is the token's and not the 60-second signature's, its control a session started then and not terminated, its address signed: not one started with it, since a token left unopened for two minutes no longer opens; `refuses_a_wrong_host_key`; `quiet_connection_held_an_hour`. Each token of those two rows is fresh, never one already used. Recorded, to size the exposure: `opens_an_ended_session` at 0, 15, 30, 60 and 90 s after the end, each delay with a session of its own, terminated for it, and its own control, tried as at 120 s, and `seconds_until_refused_after_session_end`, the first of those delays, 120 s included, from which every delay tried was refused: the seconds an ended session's token takes to stop opening; `token_opens_while_in_use`, and whether the first connection survives it; `token_opens_after_minutes`, a token left unopened for 2 and for 10 minutes and tried with its address signed afresh, so that a refusal is the token's and not the 60-second signature's; `opens_with_a_broken_signature`, an address whose session ID was replaced by another session's, the canary that turns false on the day the service checks signatures, its control a freshly signed address. Recorded for the fallback, under the role of section 6.2: a session with the stack's document starts and connects, a request that names no document is refused, and the role is refused on another host, with another document, on another port, on a session it did not start, and for every other action tried. Also: that `ssh` reads the known-hosts file after the proxy wrote it; what a connection sees when its host ends; `scp`, port forwarding and an editor over SSH, the editor tried from Linux; the speed of a 1 GB copy | With the current plugin, `connects` and `refuses_a_wrong_host_key` hold on macOS and on Linux, the client cases using the hand-off with the stack's document on each, which also shows the known-hosts order on the two; and, on Linux, a token opens no other session and stops opening its own within 120 s of that session's end while each control opens, and a quiet connection stays up an hour. Linux stands for Windows too, where a student works in WSL (HA5). One form is tried, so the verdict follows from the rows of the two runs with no reading by hand; a row whose control did not open is not tried, and leaves the verdict pending. No recorded row decides, the fallback's included; the copy's speed decides only what the guide says about moving large files | A hand-off that does not connect, a token that opens another session, or an ended session's token that still opens 120 s after the end: a new design round on access, which starts from the fallback's rows, and no issue of phase H1 that depends on access is written before it. A quiet connection that closes: the account's idle limit raised to 60 minutes (section 8.6) and the row taken again |
| S14 | On the baked image: does a host answer the enrolment command with exactly the two lines, and with the same two when asked again; what does a command meet that is sent before the agent has registered; does `sshd` admit a key pushed for `ubuntu`, and refuse a new login with it after 60 seconds, with no standing key and no connection kept open to reuse; does each host have its own SSH host key | Each, on ten hosts; a command sent too early is refused or fails in a way the host issuer can tell from a failure of the script | Fix the image's settings or the script. If Run Command cannot carry the enrolment: a new design round on enrolment before phase H1. The first draft's token is the known alternative, with the faults section 16 names |
| S15 | Under the bounded deployment role: does the stack wait for the image and fail when its test fails, and does the previous image stay; after a successful replacement, are the replaced image and its snapshot gone; does a rollback leave one image; is a service-linked role created, in an account recorded as not holding one; does the build work with the written-out build role; how long is a build | The stack fails with the test and the previous image stays; after the cleanup, one image and one snapshot; no service-linked role appears; the time is recorded | An Image Builder pipeline started beside the deployment, writing the image's ID to a parameter that the launch template resolves `[E38]`, which is decision 24's other answer; the owner creates the role once |
| S16 | On the TCP ports it lists, with a service listening on a known port and a control that shows the probe sees a path that is open: do two hosts of one student reach each other; can a host reach a host of another seat, the internal load balancer, a pool instance or a task. Are a host's role credentials refused another host's control channel, beside a control in the same run in which they are granted their own. Does a seat that was drained hold any network interface, at two reads ten minutes apart. Recorded, deciding nothing: whether those credentials register the agent's end of another host's session, which IAM cannot refuse (section 4.3); and, apart from it, `opens_agent_end_of_other_session`, whether they then open that end with the registration's token, which shows whether a condition on the opening could ever bind a host to its own sessions | Yes for the first, on each port listed; no for each other path on the ports tried; another host's control channel refused while the host's own is granted; no interface in the drained seat. This decides the paths sampled and that a drained seat was empty, not reachability on every port, which rests on the rules that the policy test of section 8.3 reads, nor the handing on of seats in general. A row that is missing or inconclusive, a control that did not open among them, leaves the verdict pending, never passed | A missing or extra rule is a defect of the stack: fix and run again. Role credentials that open another host's control channel: a new design round on the instance role |
| S17 | Five of the spikes' students, whose maximums add up to 110 vCPUs against the cap of 96: launches raced against one student's maximum and against the cap; the cause of each refusal; a launch repeated after a timeout; a launch whose answer is dropped. A round costs under a dollar, an estimate | Two criteria, each its own: never more hosts than a maximum nor more vCPUs than the cap, with `rhi_admin host check` printing no difference after each round; and an instance that no row names is ended within two minutes of its grace | Fix the transaction or the sweeper; the case is first reproduced against a local DynamoDB |
| S18 | Do the deployed roles allow what section 8.4 says and deny what lies near it: IAM's policy simulator against each role, case by case, with the context of each case given by hand | Every allowed case is allowed and every denied case denied. The simulator evaluates the policies and does not call EC2 `[E43]`, so the cases that rest on what EC2 itself supplies are listed as untried, beside those the verification proves by doing them | Fix the statement. A condition that cannot be shown to hold is replaced by one that can, or the grant is removed |

S13 can change the design and runs first, with S12 and S15. Nothing of phase H1 that depends on access is written as an issue before S13 has passed.

## 13. Risks

| Risk | Likelihood | Effect | Response |
| --- | --- | --- | --- |
| The service starts checking the opening's signature, and refuses an address that the hosts API signed when another machine presents it | Not known. AWS gives no date; third parties quoting AWS's notice give 28 May 2027 `[E37]` | No student can connect from that day | The address is signed already, with the credentials that started the session; S13's canary row beside its control, and its `connects`, taken again from the notice's date (section 8.6); each deployment's verification connects through the proxy (section 8.2); the fallback, built and measured, taken by a decision of its own (section 6.2) |
| The hand-off fails a deciding row of `[S13]` | Not known: on Linux it connected, a token opened no other session, a wrong host key was refused and a quiet connection held an hour; an ended session's token opened it after the end, and that it stops within 120 s is untried | The design has no access path | A new design round on access before phase H1, starting from the fallback's rows (section 12) |
| A host's role credentials, with a leaked live session ID, open the agent's end of that session: untried, `[S16]` saw the registration only | Not known | Before SSH checks the host key, that end could make the plugin open a listener on the student's machine that relays to it whatever connects there, read from the plugin's source and not tried; then the pinned host key refuses it and the connection is lost. A student who bypasses the pin gets a false shell | S16's row `opens_agent_end_of_other_session`; the session ID kept out of sight; the stanza and the pinned host key; a new design round on the instance role if the opening is shown |
| A session's token or ID leaks: a pasted output, a shared machine, a laptop taken over | Low | That one connection is cut or stalled, that host's `sshd` is reached before authentication, up to 120 s after the session's end, and what SSH sends in clear is seen; while the plugin runs, a process of the same user can read the session from its initial environment | The session in the plugin's environment alone, never on a command line; the plugin's line that names the session dropped, and no plugin started with a logging configuration; the pinned host key and the stanza; the pushed key's sixty seconds (section 6.2) |
| A student or an agent misuses open egress: scanning, mining, spam | Low to medium | An abuse report against the account that also runs the class's GPUs; AWS can restrict an account | The records say who had hosts at that time (section 6.6); `host rm`, `host close --now`; the maximums; decisions 19 and 21 |
| A student's API key is stolen | Low | A shell on that student's running hosts, and whatever was signed in on them | `rhi revoke --all` ends the hosts; the runbook's step upstream; fine-grained tokens with an expiry; decision 18 |
| The hosts API is taken over through a defect | Low | Every student's host, and instances up to the quota (section 8.4) | Few routes and a closed vocabulary; reviewed as the issuer is; the quota; the eight-hour rule; the alarms |
| The host issuer can write any key | Low | A defect there is a defect in authentication | Built from the issuer's package and reviewed as it is; no route from any network; its role is in the policy tests |
| The enrolment fails, or is slow | Medium at first | A host is not ready within the minute, or ends at `ready_timeout` | `[S12]` and `[S14]`; the image's test component; the metric on failed attempts; a runbook |
| Work is lost at the end of the hour | Likely in the first class | Uncommitted work and the sign-ins are gone | The warnings; `--for` at launch; the time left at each connection; the guide; decisions 11 and 12 |
| A harness set up for the course is signed in to a personal subscription | Medium | The harness sends to the course's endpoint what the student meant for their own provider, the sign-in's token included | `rhi harness off` before signing in; the guide; the endpoint's redaction of key headers |
| One host floods the endpoint from the shared address | Low | The hosts of the whole class are refused at the WAF for some minutes; laptops are not | Four concurrent requests per student; the rule's own limit; `rhi_admin host rm` |
| Docker Hub's anonymous limit, shared by the class | Likely on a day that pulls images | Pulls refused for up to six hours | `docker login`; AWS's public gallery; the public-address variant (decision 20) |
| The vCPU quota is not raised in time | Medium: the default is 5 | Launches answer `capacity_unavailable` | The owner asks in phase H0; refusals by cause on the dashboard |
| The sweeper does not run, or runs and cannot end | Low | Hosts outlive their end | Two alarms; the host's own power-off; the quota; a runbook |
| An image build fails or takes an hour | Medium at first | That execution fails after the endpoint's stacks changed, and its verification does not run; hosts keep the previous image | A pull request for the image alone; the test component; `[S15]`; decision 24 |
| Launches are closed, or the cap is full, when a deployment verifies | Medium | The hosts' part of the verification is not run | It is reported as not run, with its reason, and never as passed (section 8.2) |
| A parking deployment meets running hosts | Low | The execution waits, then fails at the hold's limit; the stage stays live | The runbook's first step, `rhi_admin host close --now` |
| No capacity for the family in any zone | Low | `capacity_unavailable` | Zones in turn; `m7i` as a second type is one setting; the owner's observation (section 8.6) |
| Sustained CPU on a flex instance | Low | Slower builds past the baseline | `m7i`, 5% dearer |
| Cost, with no allowance | Medium | Up to $114 a day at the cap, and data on top with no ceiling | The alert on vCPUs in use; AWS Budgets; `host close`; the cap is one reviewed number |
| The idle limit closes quiet terminals | Medium | A terminal closes; agents in `tmux` go on | The keepalive; `[S13]`; the account's limit raised to 60 minutes (section 8.6) |
| The harnesses in the image go stale | Certain over weeks | Students update them on each new host | A pull request that moves the pins rebuilds the image |
| The class outgrows the seats | Low | A first launch is refused with `class_limit` | 48 seats for a class of 40 at most; `seats` is one setting; seats held and draining on the dashboard |

## 14. Rollout

| Phase | Delivers | Exit criteria |
| --- | --- | --- |
| H0 | The ADR that accepts this design and amends the system design; the quota; the fixture of section 12, deployed by the pipeline with the policy tests it touches amended, and built on the recommendations of decisions 15, 17, 20 and 24; spikes S12 to S16 | The measurements are recorded; the hand-off has passed `[S13]` on macOS and on Linux; decisions 11 to 14 are given |
| H1 | One path from a launch to an end, closed to students: the hosts stack, the three functions, `rhi host up` waiting for `ready`, `ls`, `set`, `rm`, `ssh` and `ssh-config`, the admin commands, the metrics and the alarms, the amended policy tests, the verification. Launches `closed`, then `canary` | `scripts/check.sh all`; the verification launches a host, connects, reaches the mock pool with the host's inference key and sees the host end; S17 and S18 pass. Decisions 15 to 17, 19, 20 and 24 are given before its issues are written |
| H2 | What opening needs: each of the four harnesses configured on a host and completing one request against the mock pool from it; `rhi harness on` and `off`; the WAF's fifth rule; the Hosts dashboard; the runbooks of section 9, each tested once; the student guide's chapter; the privacy notice | The owner connects from macOS and from Windows through WSL; the emergency drain has been run once; decisions 18 and 21 to 23 are given |
| H3 | The first class with hosts: launches `open` | A session in which students launch hosts; launch-to-ready, refusals and failed starts read from the dashboard; `rhi_admin host check` prints no difference |

Phase H0 costs the fixture's image, under a dollar a month, and the spikes' hosts, a few dollars; both are estimates. Phase H1 turns on the floor of section 11.2. No dates are given, as in the system design.

## 15. Decisions for the owner

**Settled** (by the owner, on 2026-12-07, and decision 14 on 2026-12-11):

| # | Decision | Settled as | Where |
| --- | --- | --- | --- |
| 1 | Hosting | Personal EC2 hosts, the first option of the proposal | 2 |
| 2 | Allowance | None: no weekly allowance | 5.5, 11 |
| 3 | Reserve | None: no hosts in reserve | 4, 5 |
| 4 | Credentials | A host uses the course's inference endpoint, and only the student it is locked to can access it; nothing else is given to it, and no GitHub or model credential is brokered | 6.1, 6.3, 6.4, 8.4 |
| 5 | Egress | A host pulls from the internet as it wants | 6.5 |
| 6 | Host to host | Hosts communicate with each other | 6.5 |
| 7 | Expiry | One hour by default, up to eight | 5.6 |
| 8 | Access | SSH | 6.1 |
| 9 | Commands | The CLI lists a student's machines and manages their lifetime | 5.3 |
| 10 | Services | Idiomatic AWS services; no storage or compute kept that is not needed | 2, 11.2 |
| 14 | The access path | The hand-off of one session: the hosts API starts a session with the stack's document, signs its address with the same credentials, and hands its ID, the signed address and its token to the student's proxy, which passes them to the plugin in its environment. The token is the credential of a connection, bounded by SSH's authentication and the pinned host key, once `[S13]` has shown each token tied to its own session and refused within 120 s of that session's end. The connect role, with no condition on the document check and the stack's document alone, is the fallback for the day the service refuses the hand-off: built, measured by `[S13]`, and given to no student unless a decision of its own takes it. AWS publishes no date for that day; the date the Health dashboard gives, once it gives one, is recorded here (section 8.6) | 6.1, 6.2, 8.4, 8.6, 13 |

**Open.** Each has a recommendation, which stands until the owner decides otherwise.

- **11. What the eight hours count from.** From the launch (recommended, section 5.6), or from the latest command, as sessions count. The second lets a student keep one host for days by a deliberate act every eight hours; it removes the host's own power-off and the sweeper's eight-hour rule as absolute limits, and makes the worst case of one student unbounded in time.
- **12. What ending means.** Terminate and delete (recommended), or stop and keep the disk, as first proposed. Keeping saves the sign-ins and the installed dependencies, costs $2.40 a month per kept host, and brings back a stopped state, a limit on kept hosts and a clean-up at course end.
- **13. Hosts outside sessions.** Allowed whenever the endpoint is not parked (recommended), with `host close` as the switch, or allowed only while a session is active. Outside a session a host is useful with the student's own subscription, and it is where homework agents would run.
- **15. Isolation between students.** One seat per student (recommended), or one network for the class, or seats per team. A class network lets students' agents work together and lets any student's host reach any port of another's.
- **16. The numbers, and the five proposals.** The maximums per size (3, 2, 1, 0), the class cap (96 vCPUs), the seats (48) and the quota request (112) follow the class's size, which is the system design's own open decision. And the five things the owner did not ask for (section 1): four sizes; six hosts at once at the defaults; `--count`; the software in the image; under a minute as the reading of "fast boot". Each can be dropped or changed alone.
- **17. Intel or Graviton.** Intel (recommended): the students' tools and containers are x86 by default. Graviton is about 15% cheaper `[E40]`.
- **18. Whether a command on hosts needs more than the API key.** The key alone (recommended for the first class), or a fresh GitHub confirmation for `connect`, as `rhi revoke --all` asks for. The second closes the stolen-key path at the price of a browser step at each connection or each day.
- **19. The same account or a separate one.** The same (recommended for the first class, with low maximums): the API, the keys and the endpoint are here. A separate account for hosts keeps an abuse report away from the GPU fleet and needs the API to launch across accounts.
- **20. The network variant.** Private subnets behind the NAT gateway (recommended to start), or a public address per host with no inbound rule (section 6.5).
- **21. Flow logs.** Off (recommended): they record every address each student's host contacted. On, they are what attributes an abuse report made against the shared address to one host; without them, the records say who had hosts at that time and no more.
- **22. The privacy notice's wording** on hosts (section 6.6), before the first student launches one.
- **23. The image while parked.** Removed and rebuilt at unparking (recommended), or kept, with its launch template, for under a dollar a month.
- **24. Where the image is built.** In the deployment, as a resource of the stack (recommended): one mechanism, and the image is what the commit says. Or beside it: an Image Builder pipeline that a deployment starts and does not wait for, with the image's ID in a parameter that the launch template resolves `[E38]`. The second keeps a failed build from failing an execution whose endpoint stacks have already changed; it adds a promotion step, and a time during which the deployed commit and the image differ.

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
| Lifecycle | The hosts API also terminates, for `rm` | Two terminators that race; and the public function would hold the power to end any host |
| Maximums | IAM conditions, or the quota alone | IAM cannot count; the quota is the account's, not a student's `[E40][E41]` |
| Image | Install at boot | Twice the time to ready, and every launch depends on the registries `[E35]` |
| Image | An Image Builder pipeline, the image's ID in a parameter | Works `[E38]`, and separates a build from a deployment at the price of a promotion step; decision 24, and S15's fallback |
| Image | Packer | A tool and credentials outside CloudFormation, where Image Builder is a resource |
| Image | Fast Snapshot Restore | $540 a month for one zone `[E35]` |
| Access | EC2 Instance Connect Endpoint, with tunnels the API presigns | One endpoint per VPC, 20 connections at once per endpoint and one hour a connection, none of it adjustable; and every seat would admit the endpoint on port 22 `[E36]` |
| Access | A jump host | A machine that always runs and that every connection crosses |
| Access | Tailscale, or an editor's tunnel | A third-party account per student, and plan limits `[E42]` |
| Access | AWS credentials for every student from the start | It is the fallback of section 6.2, the connect role; a student with no AWS identity is the simpler rule while the hand-off works |
| Access | Public addresses, with SSH admitted from the student's address | The public SSH of section 6.2: a different network design, and a function that writes security group rules |
| Access | The SSH host key looked up by `ssh` itself, with `KnownHostsCommand` | No file to write; but the OpenSSH that older Windows versions ship does not have the option, from memory |
| Access | Trust the SSH host key at the first connection | A name is reused by new hosts with new keys, so students would learn to accept a changed key |
| Credentials | The student's own key on the host | It outlives the host and commands the student's hosts |
| Credentials | A one-time token in user data, which the host exchanges for a key | The first draft. A bearer secret in user data, which the instance metadata serves to anything on the host; it can be spent before the host is the student's, spent twice by a retry, or lost with a response, and each case needed a rule of its own |
| Credentials | A claim by the instance's signed identity document | It proves which instance asks, not that the request is fresh, and it needs a public route and a certificate to verify per region `[E42]` |
| Credentials | A secret per host in Secrets Manager | An object to create and delete with each host, and a permission on the hosts' role, for what the enrolment does with neither |
| Credentials | The hosts API writes hosts' inference keys itself | The function that faces the internet would hold key issuance for every student |
| Network | One group for the class | Decision 15 |
| Network | Groups created at launch | The function that creates them could write any rule (section 6.5) |
| Network | A seat given back when the student's last host ends | It rests on EC2 saying that the seat is empty, and an instance from an unanswered launch can appear late, in the next student's network `[E41]` |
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
| Launch grace | 2 minutes |
| A draining seat | freed after two complete reads, 10 minutes apart, that show it empty |
| An `ending` row whose instance EC2 no longer lists | deleted after 2 hours |
| Sweeper | every minute, and after each command; alarm after 5 minutes without a completed run |
| A host's own power-off | 8 hours and 5 minutes after its launch |
| Warnings on the host | 10 and 2 minutes before the end |
| Root volume | 30 GiB gp3, encrypted, deleted on termination |
| Enrolment attempts | at most one in 5 seconds for a host |
| A host's inference key | until the host ends; expires at the eight-hour mark |
| A pushed SSH key | 60 seconds, which is Instance Connect's own figure |
| A session's signed address | valid 60 seconds; a token tried later is tried with its address signed afresh |
| The connect role's credentials, if the fallback is taken | 15 minutes, for one host |
| Hosts API | reserved concurrency 10; 6 launches a minute per student |
| A throttled launch | retried for 20 s, then `busy` |
| `Retry-After` | 60 s `capacity_unavailable`, 10 s `busy`, 5 s `not_ready` |
| The CLI's poll while a host starts | 3 s |
| SSH keepalive | 60 s |
| WAF, the NAT gateway's address | 6,000 requests per 5 minutes |
| Alert on vCPUs in use | the 24-hour average over half the cap: 48 |
| Alarm on the oldest instance | 8 hours and 15 minutes |
| Launches, at the first deployment | `closed` |
| Records | to the course end plus 90 days, as the system design's |
