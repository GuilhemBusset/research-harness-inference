# Access and security

A student gets an API key by signing in with GitHub: the `rhi` CLI runs GitHub's device flow, and
the key issuer redeems the confirmed code for a key if the student's numeric GitHub ID is on the
roster. The instructor manages the roster, keys, sessions and personal data with an admin CLI
that uses their own AWS credentials, and signs in to Grafana through a Cognito user pool. Only the
public load balancer faces the internet; everything behind it is in private subnets, and each hop
admits one port from one source. The reasons are in the system design, sections
[6.4](../design/system-design.md#64-student-login) to [6.6](../design/system-design.md#66-privacy)
and [8.4](../design/system-design.md#84-the-trust-boundary).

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
        end
        s3e["S3 gateway endpoint"]
    end
    issuer["Key issuer<br/>Lambda"]
    cognito["Cognito user pool"]
    aws["DynamoDB, Secrets Manager,<br/>other AWS APIs"]
    bucket["Model bucket"]
    net -->|"HTTPS only"| alb
    alb -->|"/v1/*, /status, /api/hello"| gw
    alb -->|"/auth/*"| issuer
    alb -->|"/grafana/* after sign-in"| graf
    alb -.->|"sign-in"| cognito
    gw -->|"POST, X-Rhi-Pool, 4 paths"| ialb
    ialb -->|"pool bearer secret"| inst
    inst -->|"weights"| s3e
    s3e --> bucket
    gw -->|"outbound"| nat
    inst -->|"outbound"| nat
    graf -->|"outbound"| nat
    nat --> aws
```

## Components

| Component | AWS resource | Code | Role |
| --- | --- | --- | --- |
| `rhi` CLI | None: runs on the student's machine | [`client/rhi_cli/`](../../client/rhi_cli/) | `login`, `token`, `status`, `wait`, `revoke`; keeps the key in the keychain or a private file |
| Key issuer | Lambda in `Rhi-Access`, target of the public ALB's rule for `/auth/*` | [`services/issuer/`](../../services/issuer/), [`src/rhi/access/issuer.py`](../../src/rhi/access/issuer.py) | Redeems a device code, checks the roster, applies the issuance rules, mints a key |
| Roster table | DynamoDB `Roster`: `github_id`, index `by_alias` | [`src/rhi/access/tables.py`](../../src/rhi/access/tables.py), [`services/common/rhi_common/tables.py`](../../services/common/rhi_common/tables.py) | Who may get a key: alias and concurrency limit per numeric GitHub ID |
| Keys table | DynamoDB `Keys`: `key_hash`, index `by_student` | [`services/common/rhi_common/students.py`](../../services/common/rhi_common/students.py) | One item per key: its SHA-256, owner, installation, issue, expiry and revocation times |
| Usage table | DynamoDB `Usage`: `github_id` and `day` | [`services/common/rhi_common/students.py`](../../services/common/rhi_common/students.py) | One item per student and UTC day: concurrency leases, affinity cookies |
| Admin CLI | None: runs with the instructor's AWS credentials | [`admin/rhi_admin/`](../../admin/rhi_admin/) | Roster, direct keys, revocation, sessions, privacy export and erase |
| Admin sign-in | Cognito user pool, hosted domain, load balancer client | [`src/rhi/access/sign_in.py`](../../src/rhi/access/sign_in.py) | One user, no sign-up, an authenticator app required; guards Grafana |
| Edge | Public ALB, HTTPS listener, ACM certificate, alias record | [`src/rhi/network/edge.py`](../../src/rhi/network/edge.py) | The only thing that faces the internet |
| Web ACL | WAFv2 web ACL and its log group | [`src/rhi/network/waf.py`](../../src/rhi/network/waf.py) | Reputation list and three per-address rate limits |
| VPC | Public and private subnets, one NAT gateway, S3 gateway endpoint | [`src/rhi/network/vpc.py`](../../src/rhi/network/vpc.py) | Keeps tasks and instances off the internet |
| Security groups | Five groups in `Rhi-Network` | [`src/rhi/network/security.py`](../../src/rhi/network/security.py) | Each admits one port from one source |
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
   so the key is in no settings file a student might commit.
9. On every request the gateway checks the key's shape and checksum, then looks up its SHA-256,
   caching the answer for 60 seconds ([request path](request-path.md)). `rhi status` and
   `rhi wait` use the same key to read `GET /status` ([sessions and the fleet](sessions-and-fleet.md)).
10. `rhi revoke` revokes the installation's own key, authenticated by that key. `rhi revoke --all`
    runs a fresh device flow and revokes every key of the student, so it works when a key is lost.
    A revoked key stops working within the gateway's 60-second cache.

### The instructor

1. The admin CLI ([`main.py`](../../admin/rhi_admin/main.py)) runs from the repository with the
   instructor's own AWS credentials. There is no public admin API. It finds each table by its
   logical ID in the deployed stack, so it names no account, region or table.
2. `roster add`, `list`, `set` and `remove`; `key issue` (a key without a login, printed once,
   the fallback when GitHub's device flow is unavailable) and `key revoke`; `session` commands
   ([sessions and the fleet](sessions-and-fleet.md)); `privacy export` and `privacy erase`.
3. Grafana sits behind the public ALB's rule for `/grafana/*` and `/oauth2/idpresponse`. Its first
   action authenticates against the Cognito user pool, and only then forwards to Grafana, which
   has no login of its own and trusts the identity header the ALB sets
   ([`grafana.py`](../../src/rhi/observability/grafana.py)). The pool has one user, created by the
   deployment from the configuration's `admin_email`, no self sign-up, and a time-based one-time
   password as the only second factor. No student has access to Grafana.

### Privacy

1. Prompts, responses and GitHub tokens are not stored. What is kept is personal data: the roster
   entry, key hashes and times, usage rows, the gateway's log records and Prometheus series under
   the alias, and source addresses in load balancer, WAF and gateway logs.
2. Every store has a retention: table items expire by `expires_at`, never after the course end
   plus 90 days, and log groups and the Prometheus workspace keep 90 days
   ([`retention.py`](../../src/rhi/retention.py)). Nothing per student goes to CloudWatch metrics,
   which cannot be deleted.
3. `privacy export <github-id>` gathers everything kept of a student as one JSON document;
   `privacy erase <github-id>` revokes and deletes the keys, the usage rows and the roster entry,
   and holds the alias back so no other student inherits its records
   ([`privacy.py`](../../admin/rhi_admin/privacy.py)). Students read the
   [privacy notice](../privacy-notice.md).

### The network and the trust boundary

1. **VPC.** Each zone has a public and a private subnet. The public subnets hold the public ALB
   and the one NAT gateway, and assign no public address at launch. Gateway tasks, Grafana's task,
   the internal ALB and pool instances are in the private subnets and reach out through the NAT
   gateway. The S3 gateway endpoint is the only VPC endpoint, and the model bucket refuses a read
   that does not come through it. The issuer and the scaler are Lambda functions outside the VPC.
2. **Security groups.** The public ALB's group admits TCP 443 from anywhere; the gateway's and
   Grafana's admit only the public ALB, on 8080 and 3000; the internal ALB's admits only the
   gateway, on 80; the instances' admits only the internal ALB, on the engine's 8000. Instances
   have no public address and no SSH, and require IMDSv2; debugging is through Session Manager.
3. **Edge.** The HTTPS listener uses `ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09`, and nothing
   listens on port 80: a redirect would mean the key already crossed in cleartext. Three rules
   forward: the gateway at priority 10, the issuer at 20, Grafana at 30. Anything else gets a
   fixed 404. The issuer's invoke permission holds only for a load balancer of the same account.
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
7. **IAM.** The roles of the issuer, the gateway, Grafana, the scaler and the instances list their
   actions on named resources and carry no AWS managed policy. The issuer may read the roster and
   read and write the keys table, nothing else. An instance role reads only its own pool's
   parameters and secret, never `/rhi/config/`. A wildcard resource is
   allowed only for an action AWS grants no other way, with its reason in the module's file under
   [`tests/policy/acknowledged/`](../../tests/policy/acknowledged/).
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
| [`test_no_public_ingress.py`](../../tests/policy/test_no_public_ingress.py) | No group of a task or instance admits an open range; only the public ALB's, on 443 |
| [`test_tls_policy.py`](../../tests/policy/test_tls_policy.py) | Every public listener uses the TLS 1.3 policy; none listens on port 80 |
| [`test_admin_surfaces.py`](../../tests/policy/test_admin_surfaces.py) | Every rule that forwards to Grafana signs in against the user pool first |
| [`test_iam_wildcards.py`](../../tests/policy/test_iam_wildcards.py) | No identity policy allows every action; every resource only where acknowledged with a reason |
| [`test_instance_role.py`](../../tests/policy/test_instance_role.py) | An instance role reads only its own pool's parameters and secret |
| [`test_trust.py`](../../tests/policy/test_trust.py) | No IAM user, access key, identity provider or cross-account trust |
| [`test_bootstrap_policies.py`](../../tests/policy/test_bootstrap_policies.py) | The bootstrap policies keep their denials |
| [`test_nag_acknowledgements.py`](../../tests/policy/test_nag_acknowledgements.py) | No cdk-nag acknowledgement outside the protected files |
| [`test_stateful_resources.py`](../../tests/policy/test_stateful_resources.py) | The tables, the user pool and the other stateful resources keep their protections and logical IDs |
| [`test_retention.py`](../../tests/policy/test_retention.py) | Log groups, access-log buckets and the metrics workspace keep at most 90 days |

The fleet cap, the scaler as single writer and the pipeline's own invariants are in
[sessions and the fleet](sessions-and-fleet.md) and the design's [delivery section](../design/system-design.md#8-delivery).

## When things go wrong

| What fails | What the system does |
| --- | --- |
| The GitHub account is not on the roster | `not_enrolled` (403), with one sentence that says nothing of who is on the roster |
| GitHub cannot be reached, or its 50 confirmations an hour per app run out | `github_unavailable` (502). Students log in before the first session; `key issue` is the fallback |
| A third installation logs in | `too_many_installations` (403); the sentence names `rhi revoke --all` |
| Too many logins in one UTC day | `too_many_issuances` (429), counting revoked keys; a refused login writes nothing |
| Two logins of one student race | One write lands; the other reads again and retries, and after 12 tries answers `login_conflict` (409) |
| A key leaks | The admin's `key revoke`, or the student's `rhi revoke --all`; it stops working within 60 seconds. Runbook [a leaked key](../runbooks/leaked-key.md) |
| Someone talks a student into confirming their device code | The key gives inference only during sessions, in that student's name; the next login shows when the previous key was issued |
| A flood on `/auth/` | The WAF rate rule blocks the address; the issuer's reserved concurrency caps what reaches it |
| A bearer secret or App key may be exposed | Runbook [secret rotation](../runbooks/secret-rotation.md); a new bearer secret needs every engine and the gateway restarted |
| The instructor forgets the password | Cognito recovers it through the verified address; the user pool and its user are retained on deletion and replacement |
| A change opens ingress, adds a wildcard or a port-80 listener | A policy test fails in CI and the pull request cannot merge |
| The course ends | Keys expire at the course end, records by the course end plus 90 days. Runbook [course end](../runbooks/course-end.md) |

## Where to go next

- System design: [student login](../design/system-design.md#64-student-login),
  [edge and network](../design/system-design.md#65-edge-and-network),
  [privacy](../design/system-design.md#66-privacy),
  [the trust boundary](../design/system-design.md#84-the-trust-boundary),
  [keeping the repository public-safe](../design/system-design.md#10-keeping-the-repository-public-safe).
- The other architecture pages: [request path](request-path.md), [sessions and the fleet](sessions-and-fleet.md),
  [observability and guardrails](observability-and-guardrails.md).
- Runbooks: [a leaked key](../runbooks/leaked-key.md), [secret rotation](../runbooks/secret-rotation.md),
  [course end](../runbooks/course-end.md), [park and unpark](../runbooks/park-and-unpark.md).
- For students: the [student guide](../student-guide.md) and the
  [privacy notice](../privacy-notice.md).
- Accepted cdk-nag findings and wildcards: [`tests/policy/acknowledged/`](../../tests/policy/acknowledged/README.md).
