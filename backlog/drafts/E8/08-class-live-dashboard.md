+++
id = "E8-08"
title = "Provision the Class live dashboard, and the instructor's way to project it"
labels = ["size:M", "kind:app"]
epic = "E8"
blocked_by = ["E8-02", "E8-06", "E8-07"]
+++

## Context

The last issue of epic E8 assembles the Class live dashboard from the panels of
`dashboards/rhi_dashboards/class_students.py` (E8-05, E8-06) and
`dashboards/rhi_dashboards/class_machines.py` (E8-07), in a new module,
`dashboards/rhi_dashboards/class_live.py`, which the build discovers like every other
(`rhi_dashboards.build`). Grafana's image then holds it, behind the load balancer's existing
sign-in: nothing about Grafana's access, its data sources or `tests/policy/` changes. It waits for
E8-02 because the privacy notice must say what the class sees before the class sees it.

**The dashboard**: UID `class-live`, title "Class live", time range last hour (`now-1h` to `now`),
refresh 30 seconds, the Student variable of E8-06. Its `METRICS` joins the two modules'. On the
24-column grid, from the top:

| Place | Panels (width × height) |
| --- | --- |
| First line | Students active, last 5 minutes (6 × 4) · Students generating now (6 × 4) · Machines in service / booked (6 × 4) · Output tokens, time range (6 × 4) |
| Then | Who's here (24 × 7) |
| Then | Activity through time (24 × 8) |
| Then | Output tokens per minute, by student (12 × 8) · Input tokens per minute, by student (12 × 8) |
| Then | Output per student (9 × 9) · Input per student (9 × 9) · Read from cache (6 × 9) |
| One row per pool of the configuration, titled "Machines · <pool>" | The pool's panels of E8-07: on a GPU pool, Allocation (24 × 6); GPU compute busy (6 × 6), Memory bandwidth busy (6 × 6), KV cache in use (12 × 6); GPU compute busy through time (12 × 7), Output tokens a second, by machine (12 × 7); Streams running and waiting (12 × 6), Board power (12 × 6). On a mock pool, Allocation (24 × 6), KV cache in use (8 × 6), Output tokens a second (16 × 6), Streams (24 × 6) |

The row of the configuration's `default_pool` is open; the others are collapsed.

**What the class must never see**, held by a test of this dashboard alone, on its built JSON,
collapsed rows, hidden queries and the variable included, against a classroom allow-list the test
writes itself and never reads from `METRICS` (so a family added to a query and to the declarations
together still fails it):

- every query and the variable name the Prometheus data source;
- every metric queried is one of: the five student series of E8-05 and E8-06
  (`rhi_gateway_student_requests_total`, `rhi_gateway_student_requests_in_flight`,
  `rhi_gateway_student_input_tokens_total`, `rhi_gateway_student_cached_input_tokens_total`,
  `rhi_gateway_student_output_tokens_total`), the five scaler gauges of E8-07
  (`rhi_scaler_instances_requested`, `_waiting`, `_starting`, `_in_service`, and
  `rhi_scaler_session_active`), the three DCGM fields of E8-07, and the four engine quantities of
  E8-07 at the row of each configured pool's engine;
- a student's name comes only from the label `alias` and a machine's only from `machine4`: no
  legend, display-name override or transformation that names a field makes one from `instance`,
  `gpu` or the full `machine` (the last two may group a query, never name what is shown);
- no dashboard link, panel link or data link.

A copy of the document changed to hold a hidden CloudWatch query, a family outside the allow-list
even when it is also declared, a picker that is not restricted by the fixed exclusions, a legend of
`{{instance}}`, or a link, fails that test, inside a collapsed row too.

**The instructor's procedure**, in `docs/runbooks/sessions.md`: sign in to Grafana before sharing
the screen; open the dashboard in kiosk mode at
https://example.com/grafana/d/class-live/class-live?kiosk&theme=dark&from=now-1h&to=now&refresh=30s
(the domain is the deployment's own), written in running text, not in a code block, which
`tests/unit/test_runbooks.py` reads as commands; add `&var-student=<alias>` to follow one student,
or pick them in the Student control; Esc leaves kiosk mode; what grey, blue and green mean; that
tokens appear when a request ends; that the machine panels read "no session" while the scaler
reports the pool's session inactive and "waiting for capacity" while the session is active with no
machine in service, and that Allocation always shows the pool's four counts; share that tab only,
and stop sharing before opening any other dashboard.

## Deliverables

- [ ] `dashboards/rhi_dashboards/class_live.py` defines the Class live dashboard of the Context: its UID, title, time range, refresh, Student variable, layout and declarations.
- [ ] `tests/unit/dashboards/test_class_live.py` checks the dashboard and what the class must never see, as the Context states.
- [ ] `tests/synth/test_grafana_dashboards.py` checks that Grafana's staged image context holds the class dashboard under its UID.
- [ ] `docs/runbooks/sessions.md` gives the instructor's procedure of the Context.

## Acceptance criteria

- [ ] `tests/unit/dashboards/test_class_live.py` checks the UID, the title, the last-hour range, the 30-second refresh, the Student variable, the four stats of the first line, and one row for each pool of the example configuration with only the default pool's open.
- [ ] `tests/unit/dashboards/test_class_live.py` checks what the class must never see on the built JSON against its own allow-list, and rejects a hidden CloudWatch query, a family outside the allow-list even when declared, an unrestricted picker, a raw identity in a legend or a field name, and a link, inside a collapsed row too.
- [ ] `tests/synth/test_grafana_dashboards.py` finds class-live.json among the dashboards staged in Grafana's image context.
- [ ] `scripts/check.sh all` exits 0.
- [ ] The owner gives students the revised, signed privacy notice before the dashboard is first projected (needs human:owner-decision)
- [ ] In a rehearsal, the signed-in instructor opens the runbook's kiosk address and sees a student's tile turn green while a generation streams, then, while the session stays active, that student's tokens in the minute that holds the first scrape after the request ended, and the Student filter narrow the student panels while the machine panels stay whole (needs aws:deployed-environment)
- [ ] In a rehearsal, the instructor sees the same four-character name on every per-machine panel of a serving GPU pool, its busy readings change under load, and its instant machine panels read "no session" once the scaler reports the session ended (needs aws:deployed-environment)

## References

- `docs/design/system-design.md`, sections 6.6, 7.3 and 7.4
- `docs/runbooks/sessions.md`
- `dashboards/rhi_dashboards/build.py`
- `dashboards/rhi_dashboards/class_students.py`, written by E8-05 and E8-06
- `dashboards/rhi_dashboards/class_machines.py`, written by E8-07
- `tests/synth/test_grafana_dashboards.py`
