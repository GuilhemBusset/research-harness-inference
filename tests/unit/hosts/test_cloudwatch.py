"""The three numbers a completed run of the sweeper publishes to CloudWatch (`rhi_hosts.cloudwatch`),
with a client that records its calls. When the run publishes them is in test_sweeper.py."""

from __future__ import annotations

from typing import Any

import pytest

from rhi_common.host_records import ClassRecord, Launches
from rhi_common.host_settings import HostSettings
from rhi_hosts import cloudwatch
from rhi_hosts.decide import Inputs, Instance, InstanceState, Reads

NOW = 1_800_000_000


def inputs(*instances: tuple[InstanceState, int], vcpus: int = 12) -> Inputs:
    """What a complete read found: these instances, each by its state and its age in seconds."""
    return Inputs(
        rows=(),
        students=(),
        seats=(),
        class_record=ClassRecord(vcpus_in_use=vcpus, launches=Launches.OPEN, cutoff=None),
        instances=tuple(
            Instance(f"i-{n:08x}", f"launch-{n}", state, NOW - age, None, "us-east-1a")
            for n, (state, age) in enumerate(instances)
        ),
        interfaces={},
        keys={},
        generations={},
        settings=HostSettings(),
        now=NOW,
        reads=Reads(),
    )


@pytest.mark.parametrize(
    ("instances", "age"),
    [
        pytest.param((), 0, id="no instance"),
        pytest.param(((InstanceState.TERMINATED, 40_000),), 0, id="terminated only"),
        pytest.param(
            (
                (InstanceState.RUNNING, 100),
                (InstanceState.STOPPED, 30_000),
                (InstanceState.SHUTTING_DOWN, 600),
                (InstanceState.TERMINATED, 40_000),
            ),
            30_000,
            id="the oldest not terminated",
        ),
    ],
)
def test_the_age_of_the_oldest_instance_not_terminated(instances: tuple[tuple[InstanceState, int], ...], age: int) -> None:
    (point,) = [d for d in cloudwatch.metric_data(inputs(*instances)) if d["MetricName"] == "OldestInstanceAgeSeconds"]
    assert point["Value"] == float(age)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def put_metric_data(self, **call: Any) -> None:
        self.calls.append(call)


def test_one_call_in_rhi_hosts_with_no_dimension_and_no_timestamp() -> None:
    recorder = Recorder()
    cloudwatch.publish(recorder, inputs((InstanceState.RUNNING, 3600), vcpus=12))
    assert recorder.calls == [
        {
            "Namespace": "rhi/hosts",
            "MetricData": [
                {"MetricName": "RunCompleted", "Value": 1.0, "Unit": "Count"},
                {"MetricName": "OldestInstanceAgeSeconds", "Value": 3600.0, "Unit": "Seconds"},
                {"MetricName": "VcpusInUse", "Value": 12.0, "Unit": "Count"},
            ],
        }
    ]
