"""The table of the hosts' series (`rhi_common.host_metrics`): names, kinds, labels and senders."""

from __future__ import annotations

from rhi_common import host_metrics
from rhi_common.host_metrics import Kind, Sender


def test_every_series_is_named_with_its_kind() -> None:
    specs = host_metrics.SPECS
    assert len(specs) == 16
    for name, spec in specs.items():
        assert name.startswith("rhi_hosts_")
        assert name.endswith("_total") == (spec.kind is Kind.COUNTER)


def test_alias_is_on_one_series_and_process_on_the_concurrent_functions() -> None:
    specs = host_metrics.SPECS.values()
    assert [spec.name for spec in specs if "alias" in spec.labels] == [host_metrics.STUDENT_HOSTS]
    for spec in specs:
        assert ("process" in spec.labels) == (spec.sender is not Sender.SWEEPER)
        assert set(spec.vocabularies) == set(spec.labels) - {"alias", "process"}
