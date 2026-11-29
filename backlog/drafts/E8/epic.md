+++
id = "E8"
kind = "epic"
title = "Class live: a projected dashboard of who is working, the tokens each student uses, and the machines serving them"
labels = ["kind:app"]
+++

A seventh dashboard, **Class live** (UID `class-live`), that the instructor projects to the class
during a session. It shows which students are working now, by their roster alias, which the owner
sets to the student's GitHub handle in lower case; the tokens each student uses, through time; and
how each pool's machines are booked and used. It is made to be read from the back of a room: four
large numbers, a wall of names that lights up, stacked bars of each student's tokens, dials and
colour strips for each machine.

## What it is, and what it is not

- **Projected, not shared.** The instructor opens it signed in, behind the load balancer's existing
  sign-in, and shares that tab. Students get no access path of their own: no anonymous access, no
  Grafana shared dashboard (Grafana 13 supports no variable there, and creates one imperatively),
  no listener rule, no change to `tests/policy/test_admin_surfaces.py` (system design, section 7.4).
- **Prometheus only.** No query of the CloudWatch data source, whose logs hold source addresses.
  Nothing of cost, billing, keys, GitHub IDs, raw instance or task IDs: what the system shows to
  students comes from fixed vocabularies (`AGENTS.md`, public-repository hygiene).
- **A student is the roster alias.** The owner enters each student's GitHub handle in lower case as
  the alias (a close variant when it does not fit), so no code maps an ID to a handle. The aliases of
  automation, `canary` and `spike-<n>`, are left out.
- **"Logged in" is not shown**, because a key is issued long before class. The wall shows each
  student seen in the time range in one of three states: generating now (a generation in flight,
  green), active (a request or a generation in the last five minutes, blue), idle (grey).
- **No ranking.** Per-student totals are alphabetical: a race to consume tokens on a shared fleet
  slows every stream (section 4.7).
- **No student-to-machine attribution.** The gateway cannot know which instance serves a student
  (section 5.5); the machine panels are the whole pool's.

## What it adds to the system

- One gateway gauge, `rhi_gateway_student_requests_in_flight{alias, pool}`: the generations
  forwarded and not yet ended. The per-student counters move only when a request ends, and an
  agent's request can stream for minutes.
- One label on every node series, `machine`: the SHA-256 digest of the instance's ID, made by the
  node's collector. A dashboard shows "Machine" and its first four characters.
- No new exporter, recording rule, Grafana base-image pin, sign-in setting or data source. The
  built Grafana image gains the provisioned dashboard, as it holds every other.

## The screen

| Place | Panel | Visualization |
| --- | --- | --- |
| Top | Students active, last 5 minutes · Students generating now · Machines in service / booked · Output tokens, time range | Four stats, 6 columns each |
| Then | Who's here | Stat wall, one tile per alias, coloured by state |
| Then | Activity through time | Status history, one lane per alias |
| Then | Output tokens per minute · Input tokens per minute | Bars stacked by alias |
| Then | Output per student · Input per student · Read from cache | Two horizontal bar gauges, one gauge |
| One row per pool | Allocation (requested, waiting for capacity, starting, in service) | Stepped lines |
| One row per pool | GPU compute busy, memory bandwidth busy (one dial per machine) · KV cache in use · GPU compute busy through time · Output tokens a second by machine · Streams running and waiting · Board power | Gauges, bar gauge, status history, stacked area, lines; no GPU panel on a mock pool |

A Student variable narrows every student panel to one or more aliases; the machine panels keep the
whole fleet. Last hour, 30-second refresh, dark theme by URL, kiosk mode.

## Order

The two documentation issues, the gateway gauge, the collector label and the token panels start
together. The presence panels follow the gauge and the token panels, the machine panels follow the
label, and the last issue provisions the dashboard once the privacy notice says what the class
sees and both panel modules are merged.

Done when every sub-issue is closed and the owner has given students the revised privacy notice.
