+++
id = "E1-29"
title = "Pipeline: a self-update that changes the pipeline starts a new execution, and the runbooks stop asking for a second Release change"
labels = ["size:M", "kind:infra"]
epic = 3
+++

## Context

The owner approved this change on 2026-11-29.

The pipeline stack builds its own CodePipeline (`codepipeline.Pipeline` in
`src/rhi/pipeline/stack.py`, V2, superseded) and hands it to CDK Pipelines. When CDK Pipelines
creates the pipeline itself it sets restart on update; a pipeline handed to it keeps CodePipeline's
default, which is not to restart. So when an execution's self-update (the stage `UpdatePipeline`,
its action `SelfMutate`) changes the pipeline, CodePipeline cancels that execution and starts none
after it. A commit or a configuration change that changes the pipeline then reaches the stage `Rhi`
only from a second execution someone starts by hand. The runbooks say so: parking and unparking
change the pipeline (the weekly canary and the verification's tests go or come back), and so does a
new engine image (its asset steps), and each runbook asks the owner to start one more execution
with **Release change** when the first one ended at the self-update.

With `restart_execution_on_update=True` on that pipeline (`RestartExecutionOnUpdate` in the
template), the update that the self-update makes starts a new execution, from the latest commit of
`main`, which synthesizes from SSM again and runs through. The first execution still ends
cancelled; the reporter already names, on its commit, the execution that covers it, so nothing
changes there. A change to SSM alone still changes no commit, so the first **Release change** of a
configuration change stays.

`src/rhi/pipeline/` is a protected path: this issue names it.

## Deliverables

- [ ] `src/rhi/pipeline/stack.py`: the pipeline given to CDK Pipelines is created with restart_execution_on_update=True, and its comment says why.
- [ ] `tests/synth/test_pipeline.py` gains a test that the pipeline's resource in the synthesized template has `RestartExecutionOnUpdate` set to true.
- [ ] `docs/runbooks/park-and-unpark.md`: Act, steps 1 and 2, no longer say that the pipeline is not set to restart, nor ask for one more **Release change** after an execution that ended at the self-update; they say that the pipeline then starts the next execution by itself, and how to find `<execution>`, the execution whose actions of the stage `Rhi` ran.
- [ ] `docs/runbooks/image-and-engine-upgrade.md`: the two passages that say the pipeline is not set to restart an execution after its self-update, and ask for one more execution, say instead that the pipeline starts the next execution by itself.
- [ ] `docs/design/system-design.md`, section 8.2, step 3, says that a self-update that changes the pipeline starts a new execution.

## Acceptance criteria

- [ ] `uv run --locked pytest tests/synth/test_pipeline.py` passes, the new test included.
- [ ] `uv run --locked pytest tests/unit/test_runbooks.py` passes.
- [ ] `bash -c "! git grep -n -i -e 'not set to' -e 'set to restart' -e 'start one more' -e 'none started after' -e 'no other execution starts' -- docs/runbooks"` exits 0.
- [ ] `scripts/check.sh synth` exits 0.
- [ ] After the merge, an execution whose self-update changes the pipeline is followed by an execution that the pipeline starts by itself and that runs the actions of the stage `Rhi` (needs aws:deployed-environment).

## References

- `src/rhi/pipeline/stack.py`
- `services/reporter/rhi_reporter/superseded.py`
- `docs/design/system-design.md`, section 8.2
- `docs/design/evidence.md`, the row on a pipeline's self-update
