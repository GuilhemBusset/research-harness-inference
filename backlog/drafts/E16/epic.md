+++
id = "E16"
kind = "epic"
title = "Validate UpCloud and Nebius for a shared coursework GPU fleet"
labels = ["kind:infra"]
+++

## Why this comes first

In #969 only one of twelve requested GPU machines served. The design in #1295
keeps one AWS endpoint and fills missing places progressively across eligible
providers, or honours a fixed mix. Can our **real accounts** supply the right
machine privately, run the engine and release everything even when the operator
host disappears?

This epic stops at evidence for each provider. A measured limitation, unavailable
stock or a decision against using a provider is useful. Neither a platform listing
nor one successful boot establishes classroom capacity.

## Start here

1. **E16-01** guides the owner through setting up the existing Ubuntu Linux host
   under WSL2. No local GPU, container daemon or AWS login is required. The owner
   sets permissions and spending bounds privately. The operator starts the trusted
   process. Coding agents never handle account credentials.
2. **E16-02 and E16-03** check the two real accounts independently without creating
   resources. Start with one provider if the other is still pending. Establish
   permissions, limits, private access options and cost before considering a paid run.
3. **E16-04 to E16-06** provide the bounded disposable test, independent expiration
   and synthetic worker check. These are isolated probes. Nothing joins a pool.
4. **E16-07 and E16-08** prove each provider separately. After one explicit owner
   authorization for a single attempt the host manages the run, including recovery,
   teardown and reporting. Never run two billable trials together. Check the bill
   and orphan inventory privately before repeating.
5. **E16-09** compares the evidence. Record what worked, what failed and what remains
   unknown for each site. Share only the approved summary. A merged tool does not
   discharge a live observation.

## Stop here

Hold every implementation issue until the owner reviews both reports. Do not
change AWS, CodePipeline, the production scaler, fleet ledger, gateway, private
links, Grafana or student access. No student data, reservations, account upgrades,
automatic quota increases, two-GPU experiments or twelve-host rehearsals.
No billable action is authorized by publishing or merging these issues.

Done when both provider outcomes and the owner's next decision are recorded,
including gaps and the disposition of every resource. An unresolved create,
unverified teardown or missing cost evidence stays visible. Never classify a site
as production approved from this experiment.

## References

- `docs/adr/0005-multicloud-coursework.md`
- `docs/design/external-coursework-gpus.md`, especially sections 3, 5 and 7
- `docs/factory/operating.md`, Outcomes
