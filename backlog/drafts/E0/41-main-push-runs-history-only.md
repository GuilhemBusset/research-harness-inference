+++
id = "E0-41"
title = "CI: a push to main runs the history scan alone; pull requests, the nightly run and a dispatch run every job"
labels = ["size:S", "kind:factory"]
epic = 2
+++

## Context

The owner approved this change on 2026-11-29.

`.github/workflows/ci.yml` runs the same jobs on a pull request, on every push to `main`, on its
nightly schedule and on a manual dispatch: hygiene, history, checks, tests, container-tests,
engine-tests, synth, then required. Every change reaches `main` through a pull request whose run
already tested its merge with `main`, and the nightly run catches drift of the runner and the
tools. What a push to `main` adds is the job history, which there scans the whole history and not
only the branch's commits. So a push to `main` runs that job alone. A pull request, the schedule
and a dispatch keep every job, and on them the job required still needs, and checks, every other
job. On a push the job required does not run: the ruleset reads it on pull requests only, and the
implement loop reads it on the head it is about to merge.

Three examiner tests of an earlier issue read the jobs' conditions literally:
`tests/unit/test_examiner_issue22_a3.py` and `tests/unit/test_examiner_issue22_d1.py` assert that
the job container-tests has no condition, and `tests/unit/test_examiner_issue22_d2.py` that the
job required's condition is exactly `always()`. They change with the workflow and keep asserting
the rest of what they assert.

This issue names `.github/workflows/ci.yml`, a protected path: a certified change to a workflow is
landed by the owner, not pushed by the loop.

## Deliverables

- [ ] `.github/workflows/ci.yml`: on a push to `main` the job history runs and no other job does; on a pull request, on the schedule and on a manual dispatch every job runs as today, and required still needs and checks every other job.
- [ ] The comment at the head of `.github/workflows/ci.yml` says which jobs each event runs, and why a push to `main` runs the history scan alone.
- [ ] `tests/unit/test_ci_workflow.py` gains a test that reads each job's condition and finds that a push runs only the job history, and that a pull request, the schedule and a dispatch run every job.
- [ ] `tests/unit/test_examiner_issue22_a3.py`, `tests/unit/test_examiner_issue22_d1.py` and `tests/unit/test_examiner_issue22_d2.py` accept the condition that skips a job on a push and keep their other assertions.

## Acceptance criteria

- [ ] `uv run --locked pytest tests/unit/test_ci_workflow.py tests/unit/test_examiner_issue22_a3.py tests/unit/test_examiner_issue22_d1.py tests/unit/test_examiner_issue22_d2.py` passes.
- [ ] `tests/unit/test_ci_workflow.py::test_ci_workflow_keeps_the_rules` passes: required still needs and checks every other job, and no job is given a secret.
- [ ] `scripts/check.sh fast` exits 0.

## References

- `.github/workflows/ci.yml`
- `setup/pr-only-main.json`
- `docs/design/system-design.md`, section 8.3
