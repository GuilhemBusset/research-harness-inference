# Access and security

A student gets an API key by signing in with GitHub: the `rhi` CLI runs GitHub's device flow, and
the key issuer redeems the confirmed code for a key if the student's numeric GitHub ID is on the
roster. The instructor manages the roster, keys, sessions and personal data with an admin CLI
that uses their own AWS credentials, and signs in to Grafana through a Cognito user pool. Only the
public load balancer faces the internet; everything behind it is in private subnets, and each hop
admits one port from one source. A student's agent hosts are opened to that student alone: the
hosts API pushes the student's SSH key for 60 seconds and hands over one Session Manager session,
so a host has no public address and no inbound rule from outside its student's seat, and the
student holds no AWS identity. The reasons are in the system design, sections
[6.4](../design/system-design.md#64-student-login) to [6.6](../design/system-design.md#66-privacy)
and [8.4](../design/system-design.md#84-the-trust-boundary), and for hosts in the agent hosts
design, sections [6](../design/agent-hosts.md#6-access-and-credentials) and
[8.4](../design/agent-hosts.md#84-the-trust-boundary).

## Student login

```mermaid
sequenceDiagram
    actor S as Student
    participant C as rhi CLI
    participant G as GitHub
    participant I as Key issuer
    participant T as Roster and Keys tables
    S->>C: rhi login
    C->>I: GET /auth/config
    I-->>C: the login app's client ID
    C->>G: ask for a device code
    G-->>C: device code and user code
    C-->>S: show the user code
    loop until the code is confirmed or expires
        C->>I: POST /auth/login (device code, installation)
        I->>G: redeem the device code
        G-->>I: authorization_pending
        I-->>C: authorization_pending
    end
    S->>G: confirm the user code in the browser
    C->>I: POST /auth/login (device code, installation)
    I->>G: redeem the device code, then read the user ID
    I->>T: read the roster entry by GitHub ID
    I->>T: store the new key's SHA-256, revoke the installation's old key
    I-->>C: the key, once
    C->>C: keep the key, point the harnesses at rhi token
```

## The network boundary

```mermaid
flowchart LR
    net["Internet"]
    subgraph vpc["VPC"]
        subgraph pub["Public subnets"]
            alb["Public ALB<br/>HTTPS 443, WAF"]
            nat["NAT gateway"]
        end
        subgraph priv["Private subnets"]
            gw["Gateway tasks<br/>port 8080"]
            graf["Grafana task<br/>port 3000"]
            ialb["Internal ALB<br/>HTTP 80"]
            inst["Pool instances<br/>engine port 8000"]
            hosts["Agent hosts<br/>one seat per student,<br/>admitting only itself"]
        end
        s3e["S3 gateway endpoint"]
    end
    issuer["Key issuer<br/>Lambda"]
    hapi["Hosts API<br/>Lambda"]
    cognito["Cognito user pool"]
    ssm["Session Manager"]
    aws["DynamoDB, Secrets Manager,<br/>other AWS APIs"]
    bucket["Model bucket"]
    net -->|"HTTPS only"| alb
    alb -->|"/v1/*, /status, /api/hello"| gw
    alb -->|"/auth/*"| issuer
    alb -->|"/grafana/* after sign-in"| graf
    alb -->|"/hosts, /hosts/*"| hapi
    alb -.->|"sign-in"| cognito
    gw -->|"POST, X-Rhi-Pool, 4 paths"| ialb
    ialb -->|"pool bearer secret"| inst
    inst -->|"weights"| s3e
    s3e --> bucket
    gw -->|"outbound"| nat
    inst -->|"outbound"| nat
    graf -->|"outbound"| nat
    hosts -->|"outbound, open egress"| nat
    nat --> aws
    net -.->|"a session the hosts API handed over"| ssm
    ssm -.->|"SSH to port 22, over the agent's outbound channel"| hosts
```

## Components

| Component | AWS resource | Code | Role |
| --- | --- | --- | --- |
| `rhi` CLI | None: runs on the student's machine | [`client/rhi_cli/`](../../client/rhi_cli/) | `login`, `token`, `status`, `wait`, `revoke`, `harness`, `host`; keeps the key in the keychain or a private file, and the SSH key pair and the hosts' known-hosts file in its own folder |
| Key issuer | Lambda in `Rhi-Access`, target of the public ALB's rule for `/auth/*` | [`services/issuer/`](../../services/issuer/), [`src/rhi/access/issuer.py`](../../src/rhi/access/issuer.py) | Redeems a device code, checks the roster, applies the issuance rules, mints a key |
| Roster table | DynamoDB `Roster`: `github_id`, index `by_alias` | [`src/rhi/access/tables.py`](../../src/rhi/access/tables.py), [`services/common/rhi_common/tables.py`](../../services/common/rhi_common/tables.py) | Who may get a key: alias and concurrency limit per numeric GitHub ID |
| Keys table | DynamoDB `Keys`: `key_hash`, index `by_student` | [`services/common/rhi_common/students.py`](../../services/common/rhi_common/students.py) | One item per key: its SHA-256, owner, installation, issue, expiry and revocation times; a host's key also carries the kind `host` and its launch ID. One item per student holds their revocation generation |
| Usage table | DynamoDB `Usage`: `github_id` and `day` | [`services/common/rhi_common/students.py`](../../services/common/rhi_common/students.py) | One item per student and UTC day: concurrency leases, affinity cookies |
| Hosts API | Lambda in `Rhi-Hosts`, target of the public ALB's rule for `/hosts` and `/hosts/*` | [`services/hosts/rhi_hosts/`](../../services/hosts/rhi_hosts/), [`src/rhi/hosts/api.py`](../../src/rhi/hosts/api.py) | Commands a student's hosts on the student's key; opens a connection to a host for its own student only ([agent hosts](agent-hosts.md)) |
| Host issuer | Lambda in `Rhi-Hosts`, behind no route | [`services/issuer/rhi_issuer/host_handler.py`](../../services/issuer/rhi_issuer/host_handler.py), [`src/rhi/hosts/issuer.py`](../../src/rhi/hosts/issuer.py) | The third writer of the keys table: records the hash of the key a host made for itself, and revokes it at the host's end |
| Admin CLI | None: runs with the instructor's AWS credentials | [`admin/rhi_admin/`](../../admin/rhi_admin/) | Roster, direct keys, revocation, sessions, hosts, privacy export and erase |
| Admin sign-in | Cognito user pool, hosted domain, load balancer client | [`src/rhi/access/sign_in.py`](../../src/rhi/access/sign_in.py) | One user, no sign-up, an authenticator app required; guards Grafana |
| Edge | Public ALB, HTTPS listener, ACM certificate, alias record | [`src/rhi/network/edge.py`](../../src/rhi/network/edge.py) | The only thing that faces the internet |
| Web ACL | WAFv2 web ACL and its log group | [`src/rhi/network/waf.py`](../../src/rhi/network/waf.py) | Reputation list and four per-address rate limits, one of them for the NAT gateway's address alone |
| VPC | Public and private subnets, one NAT gateway, S3 gateway endpoint | [`src/rhi/network/vpc.py`](../../src/rhi/network/vpc.py) | Keeps tasks and instances off the internet |
| Security groups | Five groups in `Rhi-Network` | [`src/rhi/network/security.py`](../../src/rhi/network/security.py) | Each admits one port from one source |
| Seats | 48 security groups in `Rhi-Hosts`, tagged `rhi-seat` | [`src/rhi/hosts/seats.py`](../../src/rhi/hosts/seats.py) | One per student, kept for the course: admits only itself, so a student's hosts reach each other and no one else's |
| Host access | EC2 Instance Connect; the Session document `rhi-host-ssh`; the hosts' instance role | [`src/rhi/hosts/connect.py`](../../src/rhi/hosts/connect.py), [`src/rhi/hosts/role.py`](../../src/rhi/hosts/role.py) | A key that a host accepts for 60 seconds; a session to port 22 alone; a role with the Systems Manager agent's five actions and nothing else |
| Internal ALB | Internal load balancer in `Rhi-Pools` | [`src/rhi/pools/routing.py`](../../src/rhi/pools/routing.py) | Route allow-list in front of the engines |
| Bearer secret | Secrets Manager, `/rhi/pools/<pool>/bearer`, one per pool | [`src/rhi/pools/secret.py`](../../src/rhi/pools/secret.py) | Second lock on the engine's routes |
| Configuration | SSM parameters under `/rhi/config/` | [`src/rhi/config.py`](../../src/rhi/config.py) | Every real value; nothing of it in git |
| Invariants and cdk-nag | None: tests over the synthesized templates | [`tests/policy/`](../../tests/policy/), [`src/rhi/nag.py`](../../src/rhi/nag.py) | Fail the build on a change that crosses the boundary |

## How it works

### A student gets a key

1. The instructor adds the student to the roster: `roster add <github-id> <alias>`, with a limit
   of concurrent requests (4 unless given). The roster is keyed by numeric GitHub ID, because a
   handle can be renamed; the alias names the student in logs and dashboards.
2. The student runs `rhi login --endpoint <address>` once, with the address from the course's
   private channel. The CLI stores it, and creates an identifier for this installation.
3. The CLI reads the login app's client ID from `GET /auth/config`: neither the address nor the
   client ID is in the repository. It asks GitHub for a device code for that **GitHub App** and
   shows the student a short code to confirm in the browser.
4. The CLI polls `POST /auth/login` with the device code and its installation at the interval
   GitHub gave, slowing down on `slow_down`. The issuer checks the shape of both values before it
   calls GitHub.
5. The issuer redeems the code with GitHub under the app's client ID, which GitHub refuses for a
   code another app started. It reads the user's numeric ID with the token, then drops the token:
   it is returned to nobody, stored nowhere and never logged. The app has no permissions, so the
   token could read public data only.
6. The issuer reads the roster entry and applies the issuance rules
   ([`rules.py`](../../services/issuer/rhi_issuer/rules.py)): at most two installations with
   active keys, one key per installation, and at most `key_issuances_per_day` keys a UTC day (5
   by default). One transaction stores the new key and revokes the installation's previous one.
7. A key is `rhi_`, 40 random characters and a 6-character checksum
   ([`keys.py`](../../services/common/rhi_common/keys.py)): secret scanners can find one, and the
   gateway refuses junk without a lookup. Only its SHA-256 is stored. It expires at the course
   end, and the answer that carries it is marked `no-store`.
8. The CLI keeps the key in the keychain, or in a file only the user can read, and never prints
   it. It prints when the previous key was issued, so a login the student did not start shows. It
   points Claude Code (`apiKeyHelper`) and Codex (profile `rhi`, an auth command) at `rhi token`,
   so the key is in no settings file a student might commit. `rhi harness off <harness>` takes the
   course's entries out of a harness before the student signs it in to a subscription of their
   own, and `rhi harness on <harness>` writes them back.
9. On every request the gateway checks the key's shape and checksum, then looks up its SHA-256,
   caching the answer for 60 seconds ([request path](request-path.md)). `rhi status` and
   `rhi wait` use the same key to read `GET /status` ([sessions and the fleet](sessions-and-fleet.md)).
   The same key also commands the student's agent hosts, through the hosts API.
10. `rhi revoke` revokes the installation's own key, authenticated by that key. `rhi revoke --all`
    runs a fresh device flow and revokes every key of the student, so it works when a key is lost.
    A revoked key stops working within the gateway's 60-second cache. Before it revokes anything,
    it raises the student's revocation generation, which ends every host of theirs within about two
    minutes, those still starting included.

### A student reaches a host

The details, with the launch and the end, are on the [agent hosts](agent-hosts.md) page.

1. **The student's key commands, and does not travel.** The hosts API authenticates the student's
   API key as the gateway does, and refuses a host's own key on every route but
   `GET /hosts/self`. The student's key never goes to a host.
2. **A host's key is made on the host.** At its enrolment, the host issuer sends the host one fixed
   command through Run Command; the host makes an inference key for itself and prints its hash and
   its SSH public host key. The host issuer records the hash under the student, of kind `host`,
   expiring at the earliest of the host's latest end, eight hours after its launch and the course's
   key expiry, and revokes it at the host's end. No secret is in user data or in the enrolment's
   answer: the key leaves the host only as the bearer of its own requests to the endpoint. The issuer's limits, two installations and the issuances a day, count
   students' keys only.
3. **A connection is opened for its student only.** `rhi host ssh` makes the student's SSH key pair
   at its first use; its private half never leaves the laptop. For a host's own student, and a host
   that is `ready`, the hosts API pushes the public half with EC2 Instance Connect, which the host
   accepts for 60 seconds, starts a session with the document `rhi-host-ssh`, which opens port 22
   and nothing else, and hands the session's ID, signed address and token to the CLI's proxy.
4. **The host is known before the first connection.** The proxy pins the SSH host key that the
   host reported at its enrolment, under the host's alias and launch ID, and `ssh` checks it
   strictly. A leaked session token gives a stream of bytes to one host's port 22 and no login:
   `sshd` admits only a key authorised on the host, which the token's holder lacks, and SSH
   encrypts what is typed.
5. **The student holds no AWS identity.** The proxy starts AWS's Session Manager plugin with the
   session in `AWS_SSM_START_SESSION_RESPONSE` and no other `AWS_` variable of the student's, and
   prints and logs nothing of
   the session. The owner of the account can still reach any host with their own credentials, as
   any instance of the account; the privacy notice says so.

### The instructor

1. The admin CLI ([`main.py`](../../admin/rhi_admin/main.py)) runs from the repository with the
   instructor's own AWS credentials. There is no public admin API. It finds each table by its
   logical ID in the deployed stack, so it names no account, region or table.
2. `roster add`, `list`, `set` and `remove`; `key issue` (a key without a login, printed once,
   the fallback when GitHub's device flow is unavailable) and `key revoke`; `session` commands
   ([sessions and the fleet](sessions-and-fleet.md)); `host` commands, which list, end, close and
   open the hosts and compare them with EC2 ([agent hosts](agent-hosts.md#8-the-instructor));
   `privacy export` and `privacy erase`. `roster remove` and `key revoke` raise the student's
   revocation generation, so their hosts end too, and `roster remove` drains their seat.
3. Grafana sits behind the public ALB's rule for `/grafana/*` and `/oauth2/idpresponse`. Its first
   action authenticates against the Cognito user pool, and only then forwards to Grafana, which
   has no login of its own and trusts the identity header the ALB sets
   ([`grafana.py`](../../src/rhi/observability/grafana.py)). The pool has one user, created by the
   deployment from the configuration's `admin_email`, no self sign-up, and a time-based one-time
   password as the only second factor. No student has access to Grafana.

### Privacy

1. Prompts, responses and GitHub tokens are not stored. What is kept is personal data: the roster
   entry, key hashes and times, usage rows, the gateway's log records and Prometheus series under
   the alias, and source addresses in load balancer, WAF and gateway logs. For agent hosts: lines
   for each launch, enrolment attempt, change of end, connection, and each act of a host's end
   (ending, revocation, termination, deletion), under the alias when the line can name the host's
   row, in the log groups of the hosts API,
   the sweeper and the host issuer, and the series of hosts per student,
   in Prometheus only. Nothing typed or shown on a host is kept, no file of one, and no record of
   what a host connected to: VPC flow logs are off.
2. Every store has a retention: table items expire by `expires_at`, never after the course end
   plus 90 days, and log groups and the Prometheus workspace keep 90 days
   ([`retention.py`](../../src/rhi/retention.py)). Nothing per student goes to CloudWatch metrics,
   which cannot be deleted.
3. `privacy export <github-id>` gathers what is kept of a student as one JSON document: the
   roster entry, the keys' times, the usage rows, and the log records and series under the alias,
   the hosts functions' included; the hosts table's rows, which go at each host's end, are not in
   it. `privacy erase <github-id>` removes the roster entry, holding the alias back so no other
   student inherits its records, and revokes the keys, which raises the revocation generation;
   it then asks the sweeper for a run, waits until the student's hosts have ended, marks their
   seat draining, and deletes the keys, the usage rows and the revocation generation. The sweeper
   frees the seat later and deletes the student's hosts record with it; the log records and
   series under the alias go with their retention ([`privacy.py`](../../admin/rhi_admin/privacy.py)). Students read
   the [privacy notice](../privacy-notice.md).

### The network and the trust boundary

1. **VPC.** Each zone has a public and a private subnet. The public subnets hold the public ALB
   and the one NAT gateway, and assign no public address at launch. Gateway tasks, Grafana's task,
   the internal ALB, pool instances and agent hosts are in the private subnets and reach out
   through the NAT gateway. The S3 gateway endpoint is the only VPC endpoint, and the model bucket
   refuses a read that does not come through it. The issuer, the scaler and the hosts' three
   functions are Lambda functions outside the VPC.
2. **Security groups.** The public ALB's group admits TCP 443 from anywhere; the gateway's and
   Grafana's admit only the public ALB, on 8080 and 3000; the internal ALB's admits only the
   gateway, on 80; the instances' admits only the internal ALB, on the engine's 8000. Pool
   instances have no public address and no SSH, and require IMDSv2; debugging is through Session
   Manager. A host's only group is its student's seat, whose one inbound rule is from the seat
   itself; no other group names a seat or admits a range of the VPC, so a host reaches no pool
   instance, task or load balancer but by the endpoint's public name, like any client. A host has
   no public address either and requires IMDSv2 with a hop limit of 1. From outside its seat, port
   22 is reached through Session Manager only; inside the seat, the student's other hosts reach it
   directly, and `sshd` admits any key authorised on the host, the one Instance Connect pushes or
   one the student added. The image's build runs in a group of its own with no inbound rule.
3. **Edge.** The HTTPS listener uses `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09`, and nothing
   listens on port 80: a redirect would mean the key already crossed in cleartext. Four rules
   forward: the gateway at priority 10, the issuer at 20, Grafana at 30, the hosts API at 40.
   Anything else gets a fixed 404. The issuer's and the hosts API's invoke permissions hold only
   for a load balancer of the same account.
4. **WAF.** In order: the AWS IP reputation list, a rate limit on `/auth/`, one on `/grafana/`,
   a generous per-address one, since a campus shares one address, and one for the NAT gateway's
   address, which the per-address one leaves out; the values are the configuration's
   `rate_limits`. No rule inspects bodies, because the managed cross-site
   scripting rule blocks real coding prompts. Request sampling is off and the `authorization` and
   `x-api-key` headers are redacted wherever WAF logs, so no key reaches a sample or a log.
5. **Internal ALB.** Per pool, four rules, each `POST` with the header `X-Rhi-Pool` and exactly one
   of `/v1/chat/completions`, `/v1/responses`, `/v1/messages`, `/v1/messages/count_tokens`;
   everything else is a 404. vLLM leaves some routes unauthenticated, so this allow-list is the
   control. The gateway sets `X-Rhi-Pool` and drops one a client sent.
6. **Bearer secret.** Secrets Manager generates each pool's secret, so no template, parameter or
   user data holds it. The pool's instance role and the gateway's task role may read it; the
   gateway sends it to the engine, and the engine's entrypoint refuses to start without it.
7. **IAM.** The roles of the issuer, the gateway, Grafana, the scaler, the instances and the hosts'
   functions list their actions on named resources and carry no AWS managed policy. The issuer may
   read the roster and read and write the keys table, nothing else. An instance role reads only its
   own pool's parameters and secret, never `/rhi/config/`. Of the hosts' roles:
   - the **hosts API** may launch only from the launch template `rhi-host`, of the four sizes'
     types, into the private subnets and a seat, with the tags `rhi-host` and `rhi-seat` and no
     other, passing the hosts' instance role alone; push a key for the user `ubuntu` and start a
     session with `rhi-host-ssh`, both on instances tagged `rhi-host`; and open the data channel of
     its own sessions. It may not terminate, stop or modify an instance, write the keys table or
     send a command;
   - the **sweeper** may terminate instances tagged `rhi-host` and no other, and deregister only
     images whose Image Builder tag starts with the hosts' recipe's name (the function itself
     matches the recipe exactly and picks those the launch template no longer names); it may not launch, open a session or write the keys table;
   - the **host issuer** may send the document `rhi-host-enrol` and no other, to instances tagged
     `rhi-host`, and read and write the keys table; it may not launch, terminate or open a session;
   - the **hosts' instance role** has the Systems Manager agent's five actions and nothing else: a
     student has `sudo` on a host and can read its credentials.

   A wildcard resource is allowed only for an action AWS grants no other way, with its reason in
   the module's file under [`tests/policy/acknowledged/`](../../tests/policy/acknowledged/). Spike
   S18 tried five deployed roles against the IAM policy simulator, case by case: the hosts API's,
   the sweeper's, the host issuer's, and the image's execution and build roles
   ([`docs/measurements/s18.md`](../measurements/s18.md)).
8. **Secrets and configuration.** Credentials live in Secrets Manager: the bearer secrets,
   `rhi/reporter/github-app`, `rhi/canary-key`, `rhi/spike-keys`. Every real value (domain,
   client ID, course end, pools, limits) is an SSM parameter under `/rhi/config/`, which the
   pipeline's synth step and the admin CLI read; none is a credential. Stacks are
   environment-agnostic and do no context lookups.
9. **Checks before a merge.** cdk-nag's AWS Solutions pack runs inside synthesis and fails it on
   any finding not listed, with a reason, in `tests/policy/acknowledged/`. The invariants below
   run in CI on every pull request, and the bounded bootstrap
   ([`setup/bootstrap/`](../../setup/bootstrap/)) caps what any deployed role can do.

| Invariant in `tests/policy/` | What it holds |
| --- | --- |
| [`test_no_public_ingress.py`](../../tests/policy/test_no_public_ingress.py) | No group of a task or instance admits an open range; only the public ALB's, on 443. A seat's only ingress is itself; no other group names a seat or admits a range of the VPC; no template places anything in a seat |
| [`test_tls_policy.py`](../../tests/policy/test_tls_policy.py) | Every public listener uses the TLS 1.3 policy; none listens on port 80 |
| [`test_admin_surfaces.py`](../../tests/policy/test_admin_surfaces.py) | Every rule that forwards to Grafana signs in against the user pool first |
| [`test_iam_wildcards.py`](../../tests/policy/test_iam_wildcards.py) | No identity policy allows every action; every resource only where acknowledged with a reason |
| [`test_instance_role.py`](../../tests/policy/test_instance_role.py) | An instance role reads only its own pool's parameters and secret; the hosts' role allows exactly the agent's five actions |
| [`test_single_writer.py`](../../tests/policy/test_single_writer.py) | One role sets a group's capacity, the scaler's; one role launches hosts, the hosts API's; one terminates them, the sweeper's; of the hosts' roles only the host issuer's writes the keys table |
| [`test_trust.py`](../../tests/policy/test_trust.py) | No IAM user, access key, identity provider or cross-account trust |
| [`test_bootstrap_policies.py`](../../tests/policy/test_bootstrap_policies.py) | The bootstrap policies keep their denials |
| [`test_nag_acknowledgements.py`](../../tests/policy/test_nag_acknowledgements.py) | No cdk-nag acknowledgement outside the protected files |
| [`test_stateful_resources.py`](../../tests/policy/test_stateful_resources.py) | The tables, the hosts table among them, the user pool and the other stateful resources keep their protections and logical IDs |
| [`test_retention.py`](../../tests/policy/test_retention.py) | Log groups, access-log buckets and the metrics workspace keep at most 90 days |

The fleet cap, with the hosts' class cap and maximums per student, and the pipeline's own
invariants, among them which roles may start an instance, are in
[sessions and the fleet](sessions-and-fleet.md), [agent hosts](agent-hosts.md#sizes-and-limits)
and the design's [delivery section](../design/system-design.md#8-delivery).

## When things go wrong

| What fails | What the system does |
| --- | --- |
| The GitHub account is not on the roster | `not_enrolled` (403), with one sentence that says nothing of who is on the roster |
| GitHub cannot be reached, or its 50 confirmations an hour per app run out | `github_unavailable` (502). Students log in before the first session; `key issue` is the fallback |
| A third installation logs in | `too_many_installations` (403); the sentence names `rhi revoke --all` |
| Too many logins in one UTC day | `too_many_issuances` (429), counting revoked keys; a refused login writes nothing |
| Two logins of one student race | One write lands; the other reads again and retries, and after 12 tries answers `login_conflict` (409) |
| A key leaks | The admin's `key revoke`, or the student's `rhi revoke --all`; it stops working within 60 seconds for inference and at once for the hosts API, and the student's hosts end within about two minutes. Until then whoever holds it can launch hosts in the student's name, up to the student's maximums. Runbook [a leaked key](../runbooks/leaked-key.md) |
| Someone talks a student into confirming their device code | The key gives inference only during sessions, in that student's name; the next login shows when the previous key was issued |
| A flood on `/auth/` | The WAF rate rule blocks the address; the issuer's reserved concurrency caps what reaches it |
| A flood on `/hosts` | The WAF rate rules and the API's reserved concurrency of 10; a student's seventh launch in a minute is refused `busy` |
| Someone reports an attack from the account's address | A host's egress is open, through the NAT gateway's one address, and flow logs are off: the records narrow a report to the hosts running at that time, not to one. The instructor removes hosts with `rhi_admin host rm` or stops launches with `host close`. Runbook [an abuse report](../runbooks/hosts-abuse-report.md) |
| A bearer secret or App key may be exposed | Runbook [secret rotation](../runbooks/secret-rotation.md); a new bearer secret needs every engine and the gateway restarted |
| The instructor forgets the password | Cognito recovers it through the verified address; the user pool and its user are retained on deletion and replacement |
| A change opens ingress, adds a wildcard or a port-80 listener, lets a second role launch or terminate hosts, or widens the hosts' instance role | A policy test fails in CI and the pull request cannot merge |
| The course ends | Keys expire at the course end, records by the course end plus 90 days. Runbook [course end](../runbooks/course-end.md) |

## Where to go next

- System design: [student login](../design/system-design.md#64-student-login),
  [edge and network](../design/system-design.md#65-edge-and-network),
  [privacy](../design/system-design.md#66-privacy),
  [the trust boundary](../design/system-design.md#84-the-trust-boundary),
  [keeping the repository public-safe](../design/system-design.md#10-keeping-the-repository-public-safe).
- Agent hosts design: [access and credentials](../design/agent-hosts.md#6-access-and-credentials),
  [the trust boundary](../design/agent-hosts.md#84-the-trust-boundary).
- The other architecture pages: [request path](request-path.md), [sessions and the fleet](sessions-and-fleet.md),
  [agent hosts](agent-hosts.md), [observability and guardrails](observability-and-guardrails.md).
- Runbooks: [a leaked key](../runbooks/leaked-key.md), [secret rotation](../runbooks/secret-rotation.md),
  [course end](../runbooks/course-end.md), [park and unpark](../runbooks/park-and-unpark.md),
  [an abuse report from a host](../runbooks/hosts-abuse-report.md).
- For students: the [student guide](../student-guide.md) and the
  [privacy notice](../privacy-notice.md).
- Accepted cdk-nag findings and wildcards: [`tests/policy/acknowledged/`](../../tests/policy/acknowledged/README.md).
