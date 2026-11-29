+++
id = "E8-01"
title = "The system design describes the projected Class live dashboard"
labels = ["size:S", "kind:docs"]
epic = "E8"
+++

## Context

Section 7.3 of the system design lists six primary dashboards, beside the cost dashboard's
companion view of one session. Section 6.6 describes the personal usage data and its retention, and
the privacy notice limits who sees it to the administrators. Epic E8 adds a seventh primary
dashboard, **Class live**, that the instructor projects to the class, and two pieces of telemetry
for it. The design must say what the class sees and why, in the design's own voice: reasons, not
the history of the decision.

What each section states:

- **Section 6.6, Privacy.** The roster alias is the student's GitHub handle in lower case, or a
  close variant when the handle starts with a digit, is longer than 32 characters, is reserved
  (`canary`, `spike-<n>`), or is taken or held. During a session the instructor projects Class live
  to the class: classmates see each student's alias, whether they are active or generating, and the
  tokens their requests used. Nothing else per student is shown, and no student has access to
  Grafana. Deleting the roster entry does not make the records kept under an alias anonymous: an
  alias that is a handle may still identify the student until those records expire, at the course
  end plus 90 days at the latest.
- **Section 7.2, What is collected.** The per-student row gains the gauge
  `rhi_gateway_student_requests_in_flight`, by alias and pool: the generations the gateway has
  forwarded and not yet ended, never a token count. It exists because the per-student counters move
  only when a request ends. The node's collector adds the label `machine` to every node series: the
  SHA-256 digest of the instance's ID, which a dashboard shown to students names a machine by
  instead of the ID.
- **Section 7.3, Dashboards.** Seven primary dashboards: the six, and Class live, for the class to watch
  during a session. It reads only the Prometheus data source; names a student by alias only and
  leaves out the aliases of automation; shows each student seen in the range as idle, active (a
  request or a generation in the last five minutes) or generating now (a generation in flight);
  counts tokens as the gateway settles them, while a session is active; orders students by alias,
  never by use, because a race to consume tokens on a shared fleet slows every stream (section
  4.7); has a Student variable that narrows the student panels and never the machine panels; and
  attributes no student to a machine (section 5.5). The instructor projects it signed in; it is not
  a shared dashboard (section 7.4).

## Deliverables

- [ ] `docs/design/system-design.md` states, in section 6.6, the alias convention, what the class sees on Class live, and that a handle used as an alias may still identify an erased student in the records kept until they expire.
- [ ] `docs/design/system-design.md` adds, in section 7.2, the per-student in-flight gauge and the machine label, each with its reason.
- [ ] `docs/design/system-design.md` lists, in section 7.3, seven primary dashboards and the cost companion view, and describes Class live as the Context says.

## Acceptance criteria

- [ ] `grep -q 'Class live' docs/design/system-design.md` exits 0.
- [ ] `grep -q 'rhi_gateway_student_requests_in_flight' docs/design/system-design.md` exits 0.
- [ ] `scripts/check.sh hygiene` exits 0.

## References

- `docs/design/system-design.md`, sections 4.7, 5.5, 6.6, 7.2, 7.3 and 7.4
- `docs/privacy-notice.md`
