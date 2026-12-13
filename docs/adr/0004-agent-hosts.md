# ADR 0004 — Accept the agent hosts design

- **Status:** Accepted
- **Date:** 2026-12-09
- **Deciders:** Guilhem Busset (repo owner)
- **Context:** [`docs/design/agent-hosts.md`](../design/agent-hosts.md), its evidence entries E35
  to E43 in [`docs/design/evidence.md`](../design/evidence.md), and the system design it amends,
  [`docs/design/system-design.md`](../design/system-design.md)

## Context

The system design, accepted by [ADR 0002](0002-accept-the-system-design.md) and amended by
[ADR 0003](0003-sessions-only-and-usage-logged.md), describes an inference endpoint on which
nothing runs outside a session and no student's request starts a machine. The agent hosts design
adds one subsystem to it: machines a student launches with `rhi host up` to run coding agents,
reached with SSH, ended one hour after their launch by default and eight at most. It keeps the
system design's section numbers, so that its section n reads beside that document's section n, and
it repeats nothing that document settles. "Section" below means a section of the agent hosts
design unless the system design is named.

The design was written on 2026-12-08 as a draft. Its section 15 lists twenty-four decisions for
the owner. The owner settled the first ten on 2026-12-07, before the design was written from them.
The other fourteen are open. Eleven of them carry a recommended answer. Two read differently:
decision 16 is not one answer but the design's numbers and five things the owner did not ask for,
and decision 22 asks for a wording that the design cannot give. One, decision 14, cannot be given
yet: it waits for what validation spike S13 shows.

Its section 8.7 lists, in eleven rows, the statements of the system design that accepting it
changes. The owner accepted the design by publishing the issue that asks for this record (#982),
as the system design was accepted. A design document describes the system as intended and carries
no history, so the date and who decided are here.

## Decision

The agent hosts design is accepted as the basis of the subsystem.

1. **Decisions 1 to 10 of section 15 are settled,** by the owner on 2026-12-07, as its table
   gives them:
   1. Hosting: personal EC2 hosts, the first option of the proposal.
   2. Allowance: none, no weekly allowance.
   3. Reserve: none, no hosts in reserve.
   4. Credentials: a host uses the course's inference endpoint, and only the student it is locked
      to can access it; nothing else is given to it, and no GitHub or model credential is
      brokered.
   5. Egress: a host pulls from the internet as it wants.
   6. Host to host: hosts communicate with each other.
   7. Expiry: one hour by default, up to eight.
   8. Access: SSH.
   9. Commands: the CLI lists a student's machines and manages their lifetime.
   10. Services: idiomatic AWS services; no storage or compute kept that is not needed.
2. **Where section 15 recommends an answer to an open decision, that answer is accepted** until
   the owner decides otherwise:
   - decision 11: the eight hours count from the launch, not from the latest command;
   - decision 12: ending a host terminates it and deletes its disk;
   - decision 13: hosts are allowed whenever the endpoint is not parked, also outside sessions,
     with `host close` as the switch;
   - decision 15: one seat per student, so that the hosts of different students do not reach each
     other;
   - decision 17: Intel, not Graviton;
   - decision 18: a command on hosts needs the student's API key alone, for the first class;
   - decision 19: hosts run in the same account as the endpoint, for the first class, with low
     maximums;
   - decision 20: private subnets behind the NAT gateway, to start;
   - decision 21: flow logs off;
   - decision 23: the image is removed while the endpoint is parked and rebuilt at unparking;
   - decision 24: the image is built in the deployment, as a resource of the stack.
3. **Decision 16 is the design's numbers and its five proposals, and the same rule holds for
   them:** each stands as the design gives it until the owner decides otherwise. The numbers are
   those of section 17 and the quota request made from them: at most 3 `small`, 2 `medium`,
   1 `large` and 0 `xlarge` hosts per student, a class cap of 96 vCPUs, 48 seats, and a quota
   request of 112 vCPUs (section 8.6, step 1). They follow the class's size, which is the system
   design's own open decision. The five proposals are the things in the design that the owner did
   not ask for (section 1): four sizes; six hosts at once for one student at the defaults; the
   `--count` shortcut; the list of software in the image; and a start in under a minute as the
   reading of "fast boot". The owner can drop or change each alone, without touching the rest.
4. **Decision 22 asks for a wording, which the owner gives** before the first student launches a
   host: the privacy notice's text on hosts. Section 15 recommends none. What the notice has to
   tell a student is accepted with the design (section 6.6): that launches and connections are
   logged under their alias, that the owner of the account can connect to a host and read its disk
   while it runs, and that a host's traffic leaves from the course's address.
5. **Decision 14, the access path, stays open** until spike S13 has run and the owner has
   decided. Nothing is built on the unsigned opening of Session Manager's data channel. Of the
   three forms of section 6.2, form 1, a signed address, is recommended if it passes S13: no AWS
   identity reaches a student. Form 2 needs the owner's explicit acceptance: a student's machine
   then holds, fifteen minutes at a time, a narrow AWS identity of the account. Form 3, public
   SSH, is not on offer: choosing it opens a new design round. The date that the AWS Health notice
   on the signed data channel gives is recorded with this decision. The owner reads it in the
   account's Health dashboard (section 8.6, step 3); no source read for the design gives it.

   > Superseded on 2026-12-11: decision 14 is settled as the hand-off of one session, with the
   > connect role as its fallback. Section 6.2 of the hosts design states the form, and section 12
   > what S13 must show.

6. **The system design is amended** in the eleven places that section 8.7 lists. The sections
   named first in each are the system design's.
   1. Sections 0, 5.6 and 6.2, and decision 13. "Nothing runs outside a session", "no student's
      request starts a machine", "nothing a student sends starts a machine" and "no request that
      starts a machine" are true of the inference pools, and scoped to them. A student's
      `rhi host up` starts a host, whenever launches are open (decision 13 of the hosts design).
   2. Section 4.3. "Instances have no public IP and no SSH" is true of pool instances: a host has
      no public address and accepts SSH from its student through Session Manager. "User data holds
      no settings" stands for hosts too.
   3. Sections 5.1 and 8.4. Beside the one writer of a pool's size and the promotion job as the
      only thing that starts an instance, hosts have three single writers (section 5.1 of the
      hosts design). The hosts API launches hosts, and Image Builder launches a build and a test
      instance in a deployment that changes the image.
   4. Section 6.1. `rhi login` configures the harnesses on the student's machine; the enrolment
      also configures them on a host, and `rhi harness on` and `off` are added.
   5. Section 6.4. Beside "leaves nothing reusable on the student's machine except the key
      itself", one key per installation and a key that gives inference "and nothing else": the
      laptop also holds the student's SSH key pair, which opens nothing without a key pushed by
      the API. There is also one inference key per host, issued by the host issuer, the third
      writer of the keys table beside the issuer and the admin CLI. The student's API key also
      commands their hosts.
   6. Section 6.5. The public load balancer, which reached only the gateway, the issuer and
      Grafana, also reaches the hosts API. A fifth WAF rule limits the NAT gateway's address,
      which the general rule then excludes. "No security group for an instance or task admits
      traffic from the internet" stands, restated for seats (section 8.3 of the hosts design).
   7. Section 6.6. What is kept and what a student is told also cover the hosts' records and that
      the owner can reach a host: section 6.6 of the hosts design.
   8. Sections 8.1 and 8.2. The layout, the hold, and what verification does and its reasons for
      not running become sections 8.1 and 8.2 of the hosts design.
   9. Sections 8.5, 11.2 and 11.3. One environment, what `parked` removes and the guardrails
      become sections 8.5, 11.2 and 11.3 of the hosts design.
   10. Section 9. The runbooks become section 9 of the hosts design.
   11. Section 17. The defaults become section 17 of the hosts design.
7. **Two further changes depend on decision 14 and are not amended.** The system design's
   statement that a student has no AWS identity stands: it changes only if the owner chooses
   form 2, under which a student's machine holds, for fifteen minutes at a time, credentials for
   one session. The network's first invariant, no ingress from the internet to instances, stands:
   form 3 would change it, and is not proposed. If decision 14 changes either, a new ADR records
   it.

## Consequences

- The subsystem is built in the four phases of section 14, with no dates, as in the system design:
  - **H0** delivers this ADR, the quota, the fixture of section 12, deployed by the pipeline with
    the policy tests it touches amended, and spikes S12 to S16. It ends when the measurements are
    recorded, one form of the hand-off has passed S13, and decisions 11 to 14 are given.
  - **H1** delivers one path from a launch to an end, closed to students: the hosts stack, the
    three functions, the student and admin commands, the metrics and the alarms, the amended
    policy tests and the verification, with launches `closed`, then `canary`. It ends when
    `scripts/check.sh all` passes, the verification launches a host, connects, reaches the mock
    pool with the host's inference key and sees the host end, and S17 and S18 pass.
  - **H2** delivers what opening needs: each of the four harnesses configured on a host and
    completing one request against the mock pool from it, `rhi harness on` and `off`, the WAF's
    fifth rule, the Hosts dashboard, the runbooks of section 9, each tested once, the student
    guide's chapter and the privacy notice. It ends when the owner has connected from macOS and
    from Windows, the emergency drain has been run once, and decisions 18 and 21 to 23 are given.

    > Superseded on 2026-12-13: a student on Windows works in WSL, with an Ubuntu distribution,
    > since the CLI is POSIX-only. H2 ends when the owner has connected from macOS and from
    > Windows through WSL, and S13 is held to macOS and Linux (assumption HA5 and sections 12 and
    > 14 of the hosts design).

  - **H3** is the first class with hosts, with launches `open`. Its exit is a session in which
    students launch hosts, with launch-to-ready, refusals and failed starts read from the
    dashboard and `rhi_admin host check` printing no difference.
- A recommendation that stands is what phase H0 is built on: its fixture follows the
  recommendations of decisions 15, 17, 20 and 24, and no issue of H0 waits for the owner on them.
- An answer the owner gives is what phase H1 waits for: its issues are written once the owner has
  given decisions 15 to 17, 19, 20 and 24 (section 14). A recommendation that stands is not that
  answer. The owner gives it by confirming the recommendation or by changing it, and for
  decision 16 by confirming or changing the numbers and the five proposals.
- No issue of phase H1 that depends on access is written before S13 has passed (section 12). If
  form 1 fails and form 2 passes, decision 14 is the owner's. If neither passes, access gets a new
  design round first.

  > Superseded on 2026-12-11: decision 14 is settled (section 6.2 of the hosts design). Access
  > issues of phase H1 still wait for S13 to pass, under the rows of section 12; if it fails,
  > access gets a new design round first.

- The amendments of point 6 are made in the system design's text by a separate issue. Until it
  lands, they are written here and in section 8.7 of the hosts design, and the system design
  reads as it did.
- What section 8.6 lists stays the owner's, because each needs the account: among them the quota,
  the Health notice's date, the spikes and the decisions a phase waits for.
- Nothing deployed changes with this record, and nothing of the hosts is built yet. The hosts
  design keeps describing the subsystem as intended; this record says how it became the plan.
