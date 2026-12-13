"""The host issuer's series in Managed Prometheus (agent hosts, section 7); their names, kinds and
labels are `rhi_common.host_metrics`'.

From what an enrolment attempt returns (`rhi_issuer.host_enrol.Attempt`), for this process:

- `rhi_hosts_enrolment_attempts_total`, by outcome: every attempt counts once, under its outcome of
  E11-16's fixed list; every outcome but `enrolled`, `not_launching` and `instance_refused` is a
  failed attempt (`rhi_common.host_metrics.NOT_FAILED`);
- for a host made `ready`, one sample of `rhi_hosts_launch_to_ready_seconds`, from the row's creation
  to its move to `ready`, and one of `rhi_hosts_enrolment_seconds`, from the launch time EC2 reported
  for its instance to that move: the part the host's boot, its agent and the enrolment take.

An event that is not a request (`request_refused`) made no attempt, and a revocation is not an
attempt: neither is counted, and neither reaches this module. Every series carries `process`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rhi_common import host_metrics
from rhi_common.host_metrics import Counters, Labels, gauge

if TYPE_CHECKING:
    from rhi_common.remote_write import Series
    from rhi_issuer.host_enrol import Attempt

# The counters of this process.
COUNTERS = Counters()


def attempt_series(attempt: Attempt, counters: Counters, milliseconds: int) -> list[Series]:
    """Counts one enrolment attempt, and returns its samples and every counter of the process at the
    time `milliseconds`."""
    process: Labels = (("process", host_metrics.PROCESS),)
    stamp = counters.stamp(milliseconds)
    out = []
    if attempt.outcome.value == "enrolled" and attempt.size is not None and attempt.enrolled_at is not None:
        labels: Labels = (("size", attempt.size), *process)
        if attempt.created_at is not None:
            out.append(gauge(host_metrics.LAUNCH_TO_READY, labels, attempt.enrolled_at - attempt.created_at, stamp))
        if attempt.launch_time is not None:
            out.append(gauge(host_metrics.ENROLMENT, labels, attempt.enrolled_at - attempt.launch_time, stamp))
    counters.add(host_metrics.ENROLMENT_ATTEMPTS, (("outcome", attempt.outcome.value), *process))
    return out + counters.series(stamp)
