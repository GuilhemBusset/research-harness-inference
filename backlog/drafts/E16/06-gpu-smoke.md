+++
id = "E16-06"
title = "Check the real GPU and run a synthetic vLLM contract on the disposable worker"
labels = ["size:M", "kind:test"]
epic = "E16"
blocked_by = ["E16-05"]
+++

## Context

A VM is useful only if it can run our engine. Build one portable worker check
for both sites, with no local GPU or local container requirement on the operator
host. Keep provider orchestration separate. The private run plan selects one
approved test image by digest and one pinned coursework model manifest. Reuse
the same selection for paired trials. This is a feasibility check, never a
qualification of a different build or of the AWS request path.

Use an owner-prepared provider-local immutable test bundle. On this host the
guide must start from accessible inputs and explain how to stage and verify them
without a local Docker daemon or granting the GPU access to AWS. A missing
artifact blocks the engine check before GPU spend. Use the channel from E16-05. Do not fetch from
AWS, grant registry-wide access, enable remote model code or expose vLLM on
the public network. The current contract shell wrapper uses AWS and cannot
be invoked unchanged. The pytest fixtures default to a mock when no address is set.
Require explicit vLLM selection and test_inference, test_health, test_metrics
and test_bearer_secret on the live engine. Verify that only loopback serves
inference and metrics. Recheck the running identity after warm-up.

## Deliverables

- [ ] `tools/provider_trials/worker.py` checks the host device and container access, exact single full 96 GB RTX PRO 6000 Blackwell Server Edition, driver compatibility, verified image, manifest hashes and actual launch fingerprint before accepting a result.
- [ ] `tools/provider_trials/worker.py` starts local vLLM from a read-only model directory with a fresh trial-only bearer and invokes the four deployed-address contract tests with an explicit loopback URL and engine name, rejecting a missing or mock target.
- [ ] `tools/provider_trials/worker.py` enforces the deadline, stops its children on every exit and returns only authenticated attempt-bound outcomes and relative timings through the approved private channel.
- [ ] `docs/runbooks/provider-trials-worker.md` documents reproducible preparation, verification and removal of the test bundle, remote runtime and automatic startup without local Docker, interactive SSH or credentials for managing the cloud.

## Acceptance criteria

- [ ] `tools/provider_trials/tests/test_worker.py` exercises fake device, process and artifact responses for wrong hardware, missing inputs, bad hashes, image or fingerprint changes, timeout and successful cleanup.
- [ ] `tools/provider_trials/tests/test_worker.py` proves absent URL, mock execution, skipped or missing tests, stale results and untrusted output cannot produce a passing report or leak content.
- [ ] `uv run --locked pytest tools/provider_trials/tests/test_worker.py tests/contract/test_engine_contract.py` passes without provider access or a container runtime.

## References

- `tools/provider_trials/channel.py`
- `docs/design/external-coursework-gpus.md`, sections 5 and 7
- `tests/contract/conftest.py` and `tests/contract/test_engine_contract.py`
- `services/engine/contract/run.sh` and `services/engine/contract/rhi_contract_outcomes.py`
- `services/common/rhi_common/launch_settings.py` and `src/rhi/pools/vllm_command.py`
- `services/engine/vllm/Dockerfile` and `models/manifests/`
