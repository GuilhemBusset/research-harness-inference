+++
id = "E8-02"
title = "The privacy notice, the roster step and the erase report say that the class sees usage by GitHub handle"
labels = ["size:M", "kind:docs"]
epic = "E8"
+++

## Context

Epic E8 projects a dashboard to the class that names each student by their roster alias, and the
owner enters each student's GitHub handle, in lower case, as that alias. Three texts now say the
opposite and must change before the dashboard is shown:

- `docs/privacy-notice.md` says the roster keeps "only your numeric GitHub user ID, not your
  handle", that "Other students cannot see your data", and that an erasure "cuts the link between
  your roster alias and you".
- `docs/runbooks/owner-setup.md`, step 9, asks for "an alias for each" with no rule.
- `docs/runbooks/course-end.md` and `admin/rhi_admin/privacy.py` (its module text and the erase
  report, `report`) say that once the entry is gone "the alias names nobody". With handles as
  aliases it still names the student, on every series and log record kept until expiry.

What the notice states afterwards:

- The roster keeps your numeric GitHub user ID and an alias, which is your GitHub handle in lower
  case (or a close variant when it does not fit). It keeps no name and no e-mail.
- During class sessions the instructor projects a live dashboard to the class. It shows, by alias:
  whether you are active or generating now, and the tokens your requests used (read, of which
  served from the cache, and generated). It shows no prompt, response, address, error or key.
- Who can see it: your classmates see what is projected during a session; everything else stays
  with the course's administrators, behind a sign-in. No student has access to the dashboards.
- An erasure removes your roster entry first and revokes your keys; after waiting for the logins
  in progress and the gateway's cache, a successful erase deletes your keys and usage rows. The
  series and log records already written are not edited: they expire with their retention. Since
  your alias is your handle, or close to it, those records may still identify you until then.
- The placeholders for the controller, the region, grading and the signature stay as they are.

The alias rule of step 9, deterministic so that the owner applies it without judgement, when
adding an entry: lower-case the handle and prefix `gh-` when it starts with a digit; call that the
base. Try the suffixes in order: none, `-2`, `-3`, and so on. For each, take the first
`32 - len(suffix)` characters of the base and append the suffix. Use the first candidate that is
neither `canary` nor a full match of `spike-[1-9][0-9]*` (the aliases of automation,
`admin/rhi_admin/canary.py` and `admin/rhi_admin/spikes.py`) and is neither taken nor held back
(`admin/rhi_admin/roster.py`, `hold_alias`). The result matches the roster's rule, a lower-case
letter then up to 31 lower-case letters, digits, `-` or `_`. Step 9 also says that an existing
entry keeps its alias unless it is removed and added again, which revokes the student's keys and
asks for a new `rhi login`, and that the owner gives students the revised, signed notice before
the dashboard is first projected.

The erase's behaviour does not change: what it deletes, what it exports, the alias held back. Only
what the texts say about the alias after an erase changes.

## Deliverables

- [ ] `docs/privacy-notice.md` states what the Context lists: the alias is the handle, what the projected dashboard shows and to whom, the order of an erasure, and that kept records may still identify an erased student until they expire.
- [ ] `docs/runbooks/owner-setup.md` gives, in step 9, the alias rule of the Context and the order: revised notice to students before the first projection.
- [ ] `docs/runbooks/course-end.md` says that deleting the roster entry does not make kept records anonymous: an alias that is a handle may still identify the student until they expire.
- [ ] `admin/rhi_admin/privacy.py` says the same in its module text and in the lines `report` prints, keeps the report's retention introduction, inventory and hold message, and changes nothing that the erase or the export does.

## Acceptance criteria

- [ ] `uv run --locked pytest tests/unit/admin/test_privacy.py tests/unit/test_runbooks.py tests/unit/test_docs.py` passes.
- [ ] `bash -c 'grep -q -z -i -E "names[[:space:]]+nobody|cannot[[:space:]]+see[[:space:]]+your[[:space:]]+data|cuts[[:space:]]+the[[:space:]]+link[[:space:]]+between|not[[:space:]]+your[[:space:]]+handle" docs/privacy-notice.md docs/runbooks/course-end.md admin/rhi_admin/privacy.py; test "$?" -eq 1'` exits 0.
- [ ] `bash -c 'sed -n "/^## 9\. Enter the roster/,/^## Recurring/p" docs/runbooks/owner-setup.md | grep -Fq "gh-"'` exits 0.
- [ ] `grep -q 'GitHub handle' docs/privacy-notice.md` exits 0.
- [ ] `scripts/check.sh hygiene` exits 0.

## References

- `docs/design/system-design.md`, sections 6.4 and 6.6
- `admin/rhi_admin/roster.py`
- `admin/rhi_admin/privacy.py`
