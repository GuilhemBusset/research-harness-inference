+++
id = "E3-68"
title = "The engines keep an idle connection open longer than the internal load balancer, so a reused connection is never closed under a request"
labels = ["size:S", "kind:app"]
epic = 5
+++

## Context

In the load test of #960 (2026-12-02), the dry-run hour on the coursework pool sent 8660
requests, and two were answered 502 with the cause `engine_error`, 31 and 33 ms after they were
sent, with no token. The internal load balancer counted both as its own 502s
(`HTTPCode_ELB_502_Count` 1 at each moment, `HTTPCode_Target_5XX_Count` and
`TargetConnectionErrorCount` 0), and the engine logged no answer other than 200 for either. No
instance was leaving at those moments.

That is the load balancer sending a request on a connection the target was closing. The internal
load balancer keeps an idle connection to a target for `IDLE_TIMEOUT_SECONDS` (1200 s,
`src/rhi/pools/routing.py`), while vLLM's server closes an idle keep-alive connection after
`VLLM_HTTP_TIMEOUT_KEEP_ALIVE` seconds, 5 by default (vLLM 0.33.0, `vllm/envs.py`), and nothing
in this repository sets it. AWS's guidance for a 502 of this kind is a target keep-alive longer
than the load balancer's idle timeout. The mock engine (uvicorn, whose own default is also 5 s)
has the same gap.

Two in 8660 is under the failed-request target (0.5%), so this is not what fails a class, but a
student whose turn meets it reads an engine error for a request the engine never saw. The engine
image changes, so the change is a release change (section 4.3): the pipeline's verification books
a GPU for it, and when it is deployed relative to a class is the owner's call.

## Deliverables

- [ ] `services/engine/vllm/Dockerfile` sets VLLM_HTTP_TIMEOUT_KEEP_ALIVE to a whole number of seconds greater than the internal load balancer's idle timeout, `IDLE_TIMEOUT_SECONDS` of the pools' routing module.
- [ ] `services/engine/mock/rhi_mock_engine/app.py` starts uvicorn with a keep-alive timeout greater than that same idle timeout.
- [ ] `tests/unit/engine/test_vllm_image.py` fails when the image's keep-alive is unset or is not greater than `IDLE_TIMEOUT_SECONDS`.
- [ ] `tests/unit/engine/test_mock.py` fails when the mock's keep-alive is not greater than `IDLE_TIMEOUT_SECONDS`.

## Acceptance criteria

- [ ] `uv run --locked pytest tests/unit/engine/test_vllm_image.py tests/unit/engine/test_mock.py` passes.
- [ ] `scripts/check.sh fast` exits 0.
- [ ] A booked hour of traffic on the coursework pool after the release is deployed shows `HTTPCode_ELB_502_Count` at 0 on the internal load balancer (needs gpu:capacity).

## References

- #960: the load test, the two 502s.
- `src/rhi/pools/routing.py` (`IDLE_TIMEOUT_SECONDS`), `services/engine/vllm/Dockerfile`, `services/engine/mock/rhi_mock_engine/app.py`.
- Application Load Balancer troubleshooting, HTTP 502: https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-troubleshooting.html
