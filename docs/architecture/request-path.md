# The request path

A student's harness sends each turn over HTTPS to one public endpoint. The public load balancer
passes it through the web ACL and on to the gateway, which checks the key, the pool's session and
the body before it forwards anything. The internal load balancer sends the request to an engine of
the chosen pool, keeping the student on the instance that served their last turn, and the answer
streams back through the gateway, which reads the token usage on the way and logs it.

```mermaid
flowchart LR
  H["Harness<br/>Claude Code, Codex, OpenCode, SDK"]
  subgraph net["Rhi-Network"]
    WAF["WAF web ACL"]
    PALB["Public ALB<br/>HTTPS 443"]
  end
  subgraph gwt["Rhi-Gateway: each Fargate task"]
    GW["Gateway<br/>port 8080"]
    COL["Collector<br/>OpenTelemetry"]
  end
  subgraph acc["Rhi-Access"]
    KEYS[("keys table")]
    USAGE[("usage table")]
  end
  subgraph fleet["Rhi-Pools"]
    PS[("pool-state table")]
    IALB["Internal ALB<br/>HTTP 80, four routes per pool"]
    ENG["Engine on a pool instance<br/>port 8000"]
  end
  AMP[("Managed Prometheus")]
  H -->|"HTTPS and API key"| WAF
  WAF --> PALB
  PALB -->|"/v1/*, /status, /api/hello"| GW
  GW -->|"key hash"| KEYS
  GW -->|"slot and cookie"| USAGE
  GW -->|"session and note, every 5 s"| PS
  GW -->|"POST and X-Rhi-Pool"| IALB
  IALB --> ENG
  COL -->|"scrape 127.0.0.1:9091"| GW
  COL -->|"remote write"| AMP
```

## Components

| Component | AWS resource | Code | Role |
| --- | --- | --- | --- |
| Name and certificate | Route 53 alias record, ACM certificate validated by DNS | [`src/rhi/network/edge.py`](../../src/rhi/network/edge.py) | The endpoint's name on the owner's domain (`example.com` in this repository) and its TLS certificate |
| Web ACL | WAFv2 web ACL on the public load balancer | [`src/rhi/network/waf.py`](../../src/rhi/network/waf.py) | The AWS reputation list and four rate limits per source address, one of them for the NAT gateway's address alone |
| Public load balancer | Internet-facing ALB, HTTPS listener on 443, idle timeout 1200 s | [`src/rhi/network/edge.py`](../../src/rhi/network/edge.py) | Terminates TLS and routes by path to the gateway, the issuer, Grafana and the hosts API |
| Gateway | ECS Fargate service, container `Gateway` | [`services/gateway/rhi_gateway/`](../../services/gateway/rhi_gateway/), [`src/rhi/gateway/service.py`](../../src/rhi/gateway/service.py) | Authenticates, checks the pool, filters the body, forwards, streams back, logs |
| Collector | Container `Collector` in the gateway's task, not essential | [`services/gateway/collector/config.yaml`](../../services/gateway/collector/config.yaml) | Scrapes the gateway's metrics and pushes them to the Prometheus workspace |
| Keys table | DynamoDB table `keys`, keyed by `key_hash` | [`services/gateway/rhi_gateway/keystore.py`](../../services/gateway/rhi_gateway/keystore.py) | One record per key: alias, concurrency limit, expiry, revocation |
| Usage table | DynamoDB table `usage`, keyed by `github_id` and `day` | [`services/gateway/rhi_gateway/budget.py`](../../services/gateway/rhi_gateway/budget.py) | Per student and UTC day: `leases` (the concurrency slots), `affinity_cookies`, `rebalance_applied` |
| Pool-state table | DynamoDB table `pool-state`, keyed by `pool` and `record` | [`services/gateway/rhi_gateway/readiness.py`](../../services/gateway/rhi_gateway/readiness.py) | Each pool's `session` record and the scaler's `note` |
| Internal load balancer | Internal ALB, HTTP listener on 80, one target group per pool | [`src/rhi/pools/routing.py`](../../src/rhi/pools/routing.py) | The second route allow-list, health checks, stickiness per student, draining |
| Pool secret | Secrets Manager secret `/rhi/pools/<pool>/bearer` | [`src/rhi/pools/secret.py`](../../src/rhi/pools/secret.py) | The engine's bearer key, which the gateway reads once at start |
| Engine | vLLM, or the mock engine, on the pool's Auto Scaling group | [`services/engine/`](../../services/engine/) | Serves the four inference routes of the [engine contract](../design/system-design.md#41-engine-contract) |

## The edge

The public load balancer's HTTPS listener has four rules. A path no rule takes gets the load
balancer's fixed 404, and nothing listens on port 80: a redirect would mean the key already crossed
in cleartext.

| Priority | Paths | Target |
| --- | --- | --- |
| 10 | `/v1/*`, `/status`, `/api/hello` | The gateway's target group, port 8080 |
| 20 | `/auth/*` | The key issuer (see [access and security](access-and-security.md)) |
| 30 | `/oauth2/idpresponse`, `/grafana/*` | Cognito sign-in, then Grafana (see [observability and guardrails](observability-and-guardrails.md)) |
| 40 | `/hosts`, `/hosts/*` | The hosts API, a Lambda function (see [agent hosts](agent-hosts.md)) |

A harness on an agent host takes the same path as one on a laptop, with the host's own key: the
host has no public address, so its requests leave through the NAT gateway and come back in through
the public load balancer, under the NAT gateway's address.

The web ACL applies five rules in this order: `ip-reputation` (the AWS managed list),
`issuer-rate` (under `/auth/`), `grafana-rate` (under `/grafana/`), `per-address-rate`, a
generous one, since a campus shares one address, and `nat-address-rate`, for the NAT gateway's
address, which every agent host leaves through and `per-address-rate` leaves out. Each counts one
source address over 5 minutes against the configuration's `rate_limits`. No rule inspects a body (the cross-site-scripting rule
blocks real coding prompts) or samples requests (a sample would show the key headers), and the
ACL's log redacts both key headers.

## Wire formats

The gateway forwards three wire formats and converts none into another: vLLM serves all three
([design, section 6.1](../design/system-design.md#61-wire-formats)).

| Route | Wire format | Sent by | Usage read from |
| --- | --- | --- | --- |
| `POST /v1/messages` | Anthropic Messages | Claude Code, the Anthropic SDK | `message_start` and `message_delta` |
| `POST /v1/messages/count_tokens` | Anthropic Messages | Claude Code | The count, logged as a count and not as tokens generated |
| `POST /v1/chat/completions` | OpenAI Chat Completions | OpenAI SDK scripts, OpenCode, Pi, aider | A final usage chunk the gateway asks for and hides from a client that did not |
| `POST /v1/responses` | OpenAI Responses | Codex | The terminal event |

The body's `model` field chooses the pool: a pool's name selects it, a name that starts with
`claude-` selects the default pool, and any other name is refused. The gateway writes
`X-Rhi-Pool` itself and drops one a client sent.

## How it works

1. **The edge.** The harness resolves the endpoint's name through Route 53 and connects on 443. The
   public load balancer terminates TLS under the TLS 1.3 policy
   [`test_tls_policy.py`](../../tests/policy/test_tls_policy.py) pins, the web ACL applies its
   rules, and rule 10 sends the request to a gateway task.
2. **The route table.** The gateway serves seven routes and nothing else
   ([`routes.py`](../../services/gateway/rhi_gateway/routes.py)): the four forwarded ones above, and
   `GET /v1/models`, `GET /status` and `HEAD /api/hello`, which it answers itself. Paths compare
   as sent bytes, so a trailing slash or an encoded spelling is `not_found`. The engine's URL comes
   from the table, never from the client's path.
3. **Authentication, from the headers alone.** The key arrives in `Authorization: Bearer` or
   `x-api-key`; every key header present must hold the same key. Its `rhi_` shape and checksum are
   checked first, so junk costs no lookup. Then its SHA-256 is read from the keys table, with a
   consistent read cached for 60 seconds ([`auth.py`](../../services/gateway/rhi_gateway/auth.py)).
   Every refusal is `invalid_key`, which never says why. While no pool has an active session, an
   accepted request then ends with `no_session` before its body is read.
4. **The body filter** ([`body.py`](../../services/gateway/rhi_gateway/body.py)) reads at most the
   body limit (8 MB by default), parses strict JSON with no key twice, and finds the pool from
   `model`. At that moment the pool is checked: `no_session` if its session is not active, and, if
   no target of its group is healthy, `warming` when the scaler's note counts an instance starting
   and `capacity_unavailable` when it counts none. Then the filter replaces the Messages blocks no
   engine here can read with a line of text, refuses a `tools` entry for a tool Anthropic runs,
   keeps an allow-list of each format's standard fields
   ([`formats/`](../../services/gateway/rhi_gateway/formats/)), clamps numbers to the pool's
   limits, refuses a media reference that is not inline `data:`, and writes its own `model`,
   `request_id` and `cache_salt` (per student, unless the pool's `cache_salt_scope` is `class`).
   Any refusal is `request_refused`.
5. **The request profile.** The pool's `request_profile` names rewrites, each a module of
   [`profile/`](../../services/gateway/rhi_gateway/profile/) that works around one named engine
   defect inside the wire format. The coursework pool uses five: `reasoning_effort`,
   `system_in_place`, `document_as_text`, `tool_reference_as_text` and
   `no_tool_call_without_tools`. The gateway forwards its own serialization, never the client's bytes.
6. **The concurrency slot.** One conditional write to the student's usage row adds a lease, on the
   condition that the live leases are fewer than the key's `concurrency_limit`; otherwise the answer
   is `concurrency_limit`. A lease lasts the longest request plus 60 seconds. The same write returns
   the student's `AWSALB` cookie for the pool and the last rebalance number applied. The key is then
   read again past the cache, so a key revoked while the body arrived gives the slot back.
7. **Affinity.** If the pool's rebalance number is new to the student and a hash of the student and
   the number falls under the pool's `rebalance_share`, the cookie is dropped for this request
   ([`affinity.py`](../../services/gateway/rhi_gateway/affinity.py)).
8. **The hop to the engine** ([`proxy.py`](../../services/gateway/rhi_gateway/proxy.py)). The proxy
   posts the body to the internal load balancer with headers it writes itself: the pool's bearer
   secret, `X-Rhi-Pool`, `Accept-Encoding: identity` and the cookie, if any. No header of the
   client's is copied, so the student's key never reaches an engine. The load balancer has four
   rules per pool, each a `POST`, the `X-Rhi-Pool` header and one inference path, and a fixed 404
   for the rest. It sends a request with a valid cookie to the instance the cookie names, and one
   without to the instance with the fewest requests in flight, which names itself in a new cookie.
9. **Streaming back.** Each chunk goes to the client as it arrives, through one usage parser per
   wire format ([`usage/`](../../services/gateway/rhi_gateway/usage/)). An event that reports an
   engine error is withheld, and none of the engine's headers is copied, so neither the engine's
   text nor the `Set-Cookie` reaches the student.
10. **Settlement, exactly once.** However the request ends, one conditional write removes the lease
    and stores the cookie and rebalance number it ended with. The gateway writes one log record of
    metadata (alias, pool, route, tokens with their cached part, time to first token, latency,
    status, cause; never a body or a key) and counts the request in its per-student metrics, which
    the collector scrapes every 15 seconds and pushes to Prometheus.

Token usage is logged and counted, never charged: the usage table holds slots and cookies, not
tokens, and no per-student token budget exists
([ADR 0003](../adr/0003-sessions-only-and-usage-logged.md)).

```mermaid
sequenceDiagram
  participant H as Harness
  participant E as Public ALB and WAF
  participant G as Gateway
  participant K as keys table
  participant U as usage table
  participant I as Internal ALB
  participant V as Engine
  H->>E: POST /v1/messages with the API key
  E->>G: rule 10, port 8080
  G->>K: look up the key's SHA-256, cached 60 s
  G->>G: read and filter the body, check the pool
  G->>U: take a slot, get the cookie
  G->>K: read the key again, past the cache
  G->>I: POST with X-Rhi-Pool, the pool's secret, the cookie
  I->>V: the instance the cookie names
  V-->>G: event stream
  G-->>H: each event as it arrives, usage read on the way
  G->>U: release the slot, store the cookie
  Note over G: one log record, metrics counted
```

## The local routes

| Route | Key | Answer |
| --- | --- | --- |
| `GET /status` | needed | One record per pool: its model name, its state (`ready`, `warming`, `unavailable`), the cause when unavailable, and `session_ends_at` while its session is active |
| `GET /v1/models` | needed | Every pool's name, and which one the `claude-` names map to |
| `HEAD /api/hello` | none | 200 with no body |

The status says of a pool what a request for it would be told now
([`local.py`](../../services/gateway/rhi_gateway/local.py)); `rhi wait` reads it every 10 seconds
and starts nothing ([`wait.py`](../../client/rhi_cli/wait.py)). The gateway's target group checks
health with `GET /v1/models` and no key, and counts the 401 as healthy.

## What a client sees when it fails

Every error the gateway produces names one cause of a fixed list, with a fixed sentence, in the
request's wire format, or in its error event once a stream has started
([`causes.py`](../../services/common/rhi_common/causes.py),
[`errors.py`](../../services/gateway/rhi_gateway/errors.py)). None carries text from AWS or the engine.

| Cause | Status | `Retry-After` (default) | When |
| --- | --- | --- | --- |
| `invalid_key` | 401 | | The key is missing, malformed, unknown, revoked or expired, or the two key headers differ |
| `not_found` | 404 | | A route outside the table |
| `request_refused` | 400 | | The body filter refuses the body |
| `concurrency_limit` | 429 | 5 s | The student is at their limit of concurrent requests |
| `no_session` | 503 | | The pool has no active session |
| `warming` | 503 | 30 s | The session is active, no instance is in service, one is starting |
| `capacity_unavailable` | 503 | 60 s | The session is active, no instance is in service or starting |
| `engine_error` | 502 | | The engine failed or ended the answer early |
| `time_limit` | 504 | | The request reached its limit, 30 minutes by default |
| `context_length_exceeded` | 400 | | The prompt is longer than the pool's context; the sentence begins "prompt is too long" |

Outside this list, a request the web ACL blocks gets the load balancer's own 403 and never reaches
the gateway, and a fault of the gateway itself is a 500 with no body, logged with the cause `none`.

## When things go wrong

- **The pool cannot serve.** Nothing is held and nothing starts a machine: the gateway answers at
  once from what it last read, and only the instructor's booking brings instances
  ([sessions and the fleet](sessions-and-fleet.md)). Harnesses retry `warming` and
  `capacity_unavailable` a few times by themselves; a student who arrives early runs `rhi wait`.
- **An instance leaves, fails or arrives.** The internal load balancer gives a student whose target
  left a new one and a new cookie, and the next turn pays once for its transcript there. A new
  instance fills as the scaler raises the rebalance number, which moves about one student in ten
  ([design, section 5.5](../design/system-design.md#55-keeping-a-student-on-one-instance)).
- **The engine fails or breaks off.** Before anything is sent the client gets `engine_error`; on a
  started stream the gateway closes the open event and ends with that format's error event. A 400
  whose message holds "maximum context length" becomes `context_length_exceeded` instead, on which
  Claude Code compacts the session rather than retrying.
- **A request runs too long, or the client leaves.** Every wait races the request's deadline and
  ends in `time_limit`; both load balancers and the proxy allow 1200 seconds of silence, so only
  that limit ends a quiet stream. A client that leaves has the engine's answer closed. Either way
  the slot is released and the tokens observed are logged.
- **A gateway task is replaced.** New tasks start before old ones stop, and a deregistration delay
  of 1800 seconds lets every stream in flight finish.
- **A read of AWS fails.** A failed target-health read leaves the pool not ready; a failed table
  read keeps the last value. Any failure the gateway does not expect is a 500 with no body, counted
  as its own fault, which an alarm watches
  ([observability and guardrails](observability-and-guardrails.md)).
- **The collector stops.** The gateway goes on serving and ECS restarts the collector; the metrics
  have a gap, the log does not.

## Where to go next

- The reasons, in the system design: [3](../design/system-design.md#3-request-flow),
  [5.3](../design/system-design.md#53-what-the-client-sees-while-it-waits), [5.5](../design/system-design.md#55-keeping-a-student-on-one-instance),
  [6.1](../design/system-design.md#61-wire-formats), [6.2](../design/system-design.md#62-what-the-gateway-does),
  [6.3](../design/system-design.md#63-why-a-custom-gateway-and-not-litellm) and [6.5](../design/system-design.md#65-edge-and-network).
- The other pages: [sessions and the fleet](sessions-and-fleet.md) (how instances come and what
  they run), [access and security](access-and-security.md) (keys, login, the trust boundary),
  [agent hosts](agent-hosts.md) (the machines whose harnesses send requests from inside the VPC,
  through the NAT gateway) and [observability and guardrails](observability-and-guardrails.md).
- The tests: [`tests/unit/gateway/`](../../tests/unit/gateway/), the replayed harness traffic in
  [`tests/replay/`](../../tests/replay/) and its captures in [`tests/captures/`](../../tests/captures/).
- What students are told: [the student guide](../student-guide.md).
