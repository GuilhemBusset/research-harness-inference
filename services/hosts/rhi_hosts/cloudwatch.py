"""What the sweeper tells CloudWatch, for the alarms that must work when Grafana is down (agent hosts
design, sections 5.1 and 7).

At the end of every completed run (`rhi_hosts.sweeper`), and never at an incomplete one, whose
numbers would rest on a partial read, the sweeper publishes in one call, in the namespace
`NAMESPACE`, three data points with no dimension at all:

| Data point | Value |
| --- | --- |
| `RunCompleted` | 1: a run completed. Its absence for five minutes is the alarm (section 7) |
| `OldestInstanceAgeSeconds` | The age, in seconds, of the oldest instance that carries the tag `rhi-host` and is not terminated, 0 with none: a sweeper that runs and fails to end a host |
| `VcpusInUse` | The class record's vCPUs in use, whose average over a day the third alarm reads |

They are a pure function of what the run read and its time. The data points carry no timestamp:
CloudWatch dates them when it receives them. None of them is per student: a CloudWatch metric cannot
be deleted for 15 months, so nothing that names a student goes there (section 6.6).
"""

from __future__ import annotations

from typing import Any

from rhi_hosts.decide import Inputs, InstanceState

NAMESPACE = "rhi/hosts"
RUN_COMPLETED = "RunCompleted"
OLDEST_INSTANCE_AGE = "OldestInstanceAgeSeconds"
VCPUS_IN_USE = "VcpusInUse"


def oldest_instance_age(inputs: Inputs) -> int:
    """The seconds since the oldest instance the run read that is not terminated was launched, 0 with
    none. Every instance the run reads carries the tag `rhi-host` (`rhi_hosts.sweeper_reads`)."""
    launched = [each.launched_at for each in inputs.instances if each.state is not InstanceState.TERMINATED]
    return max(0, inputs.now - min(launched)) if launched else 0


def metric_data(inputs: Inputs) -> list[dict[str, Any]]:
    """The data points of a completed run that read these inputs, at their time `inputs.now`."""
    vcpus = 0 if inputs.class_record is None else inputs.class_record.vcpus_in_use
    return [
        {"MetricName": RUN_COMPLETED, "Value": 1.0, "Unit": "Count"},
        {"MetricName": OLDEST_INSTANCE_AGE, "Value": float(oldest_instance_age(inputs)), "Unit": "Seconds"},
        {"MetricName": VCPUS_IN_USE, "Value": float(vcpus), "Unit": "Count"},
    ]


def publish(client: Any, inputs: Inputs) -> None:
    """Publishes a completed run's data points, in one call, with the CloudWatch client given."""
    client.put_metric_data(Namespace=NAMESPACE, MetricData=metric_data(inputs))
