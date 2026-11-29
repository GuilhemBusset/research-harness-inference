+++
id = "E8-04"
title = "Every node series carries an opaque machine label"
labels = ["size:S", "kind:app"]
epic = "E8"
+++

## Context

The Class live dashboard (epic E8) is projected to students and shows one line, dial or lane per
machine. What the system shows to students comes from fixed vocabularies (`AGENTS.md`,
public-repository hygiene): an instance's ID, whole or cut, is text AWS produced, and the pool, the
type and the zone cannot tell two machines of one type in one zone apart. So the node's collector
adds a label of its own: `machine`, the SHA-256 digest, in 64 lower-case hexadecimal characters, of
the instance's ID (`host.id`, which the EC2 detector reads). A dashboard groups by the full digest
and shows "Machine" with its first four characters.

In `services/engine/collector/config.yaml`: a new resource processor, on the metrics pipeline only,
placed after the one that writes `pool`, `instance_type` and `zone` (named resource/origin there),
with two actions in this order: upsert the attribute machine from host.id, then hash machine. The
remote-write exporter's resource constant labels gain machine beside pool, instance_type and zone.
The `instance` label stays as it is: the other dashboards read it. The logs pipeline is unchanged.

The node runs Bindplane's collector 1.112.0, built from release 0.164.1 of the contrib repository
(`services/engine/units/rhi-collector.service`). At that release the hash action computes SHA-256
and writes it as lower-case hexadecimal (`internal/coreinternal/attraction/hasher.go` of that tag).

The configuration ships in each pool's release, which an instance reads when it starts: the label
appears on the samples of nodes booted with a deployed release that holds this configuration.
Older samples keep their labels as they were.

## Deliverables

- [ ] `services/engine/collector/config.yaml` adds, on the metrics pipeline only, a resource processor after the one that writes the pool label, whose two actions upsert the attribute machine from host.id and then hash it, and adds machine to the remote-write exporter's resource constant labels.
- [ ] `tests/unit/test_collectors.py` checks that processor, its two actions in that order, its place in the metrics pipeline, its absence from the logs pipeline, and machine among the exported labels.

## Acceptance criteria

- [ ] `uv run --locked pytest tests/unit/test_collectors.py` passes.
- [ ] `scripts/check.sh synth` exits 0.
- [ ] For a node booted with the release that holds this configuration, the owner finds on its node series scraped after boot one consistent machine value of 64 lower-case hexadecimal characters, beside its unchanged instance, instance_type and zone labels (needs aws:deployed-environment)

## References

- `docs/design/system-design.md`, sections 7.1 and 7.2
- `services/engine/collector/config.yaml`
- `services/engine/units/rhi-collector.service`
