+++
id = "E9"
kind = "epic"
title = "Tidy the comments and the prose before the first class"
labels = ["kind:docs"]
+++

The endpoint is ready for its first class. Its code and documents were written issue by issue, and
some of their text no longer matches what the code does: references to the issue that wrote a line,
notes about one-time transitions that are over, descriptions of the design that booked sessions
replaced (system design, section 5.6), and paragraphs edited without being rewrapped.

This epic corrects that text and nothing else: no code changes, and every test passes as it did.
Each issue lists the exact entries to fix, found by reading the code and checked against it.

Left out on purpose: the protected paths (the engine, the hygiene scanner, `.github/`, the agents'
configuration, the gate scripts, `tests/policy/`, the pipeline stack, the bootstrap policies);
`services/engine/`, because any change there, a comment included, changes a pool's release, its
user data or its machine image; the student-task fixtures; the dated measurement records under
`docs/measurements/`; and the ADRs, which are dated records.

Done when every sub-issue is closed.
