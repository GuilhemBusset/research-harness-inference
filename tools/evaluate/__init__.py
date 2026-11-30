"""The operator-run evaluation of agent sessions (docs/design/agent-session-evaluation.md).

A package, unlike the other tools: its modules import each other, and `booking` is also the name of
the pipeline's module (`scripts/pipeline/booking.py`), which this one books through. With `tools`
on the path, this one is `evaluate.booking`.

`evaluate.contracts` is the public format of a run: its manifest, its suite and its evidence
records, which other tools exchange and recompute a scorecard from. It imports nothing of the
package, and what `booking` keeps in its journal is private and is never written in it.

`evaluate.workers` starts and disposes of the containers a trial and its submitted code run in,
from the image `evaluate.image` prepares.

`evaluate.course` holds the course tasks, one package for each family.
`evaluate.course.optimization` is the production-planning task: its three instances, the files a
trial's workspace is given, and, kept outside every workspace, the reference fix and the grader that
reads the plan and the table a run wrote. `evaluate.course.revision` is the debug-and-revise task:
three broken solvers, the two prompts of its conversation, and, kept outside, the reference repairs,
the original and changed cases and the grader that reads what the final program wrote on each.
`evaluate.course.analysis` is the parallel-analysis task: its three paired-data instances and, kept
outside every workspace, the reference solution and the grader of the two series, their figure, the
named comparison and the spans of the workers the run delegated to. `evaluate.course.research` is
the grounded-research task: its packet, its search tool and, kept outside every workspace, its
grader. The four graders need the standard library only.

`evaluate.plan` expands a suite (`suites/`) into the ordered workload of a profile and the bookings
that hold it, offline. `evaluate.cli` is the command line, which `scripts/evaluate.sh` runs.

`evaluate.streams` reads one streamed attempt on each of the three routes: how it ended, when its
output came, the usage it reported and its speed. It reads with the gateway's and the load
generator's readers, so it needs `services/gateway` and `spikes` on the path as well.

`evaluate.forwarding` is a trial's own way to the endpoint, on the operator's side: a forwarder
that streams the three routes to one gateway and one pool with the student's key, the budget that
holds the whole agent tree to the plan's wall time, turns and generated tokens, and the supervisor
that stops a trial at a limit. It reads each attempt with `evaluate.streams`.

`evaluate.adapters` runs the five student harnesses in a trial's worker, each with its student's
profile and the trial's forwarder as its only destination: the command of each prompt, a follow-up
in the same conversation, the delegated workers Claude Code's output shows, and how the trial
ended. `evaluate.sdk_tool_loop` is the fifth harness, the script it copies into the trial's home.
`evaluate.scripted` is a scripted stand-in for the pool, which the tests put behind a forwarder to
drive a harness through tool exchanges without a model.

`evaluate.traces` freezes the conversations a replay sends, from a seed and the course fixture
under `fixtures/replay/`, before any of them is sent: the requests and pauses of each, in the form
the load generator's recorded-session reader reads. It needs `spikes` on the path too.

`evaluate.telemetry` reads from the Prometheus workspace what served a measured window: the hosts
and what each ran, their engines' counters through the drain, and the gateway's traffic. It says
which treatments that evidence leaves unverified and why a window cannot qualify. It reads with
spike S5's readers, by the names the services export, so it needs `spikes`, the services and
`dashboards` on the path.

`evaluate.replay` drives one cell of a plan on the student gateway: each slot's conversations as
their seat's canary student, independently of the other seats, for the cell's admissions and a
bounded drain, with a record of every request and of what the driver planned and observed. It
sends the traces of `evaluate.traces` and reads their streams with `evaluate.streams`, so it needs
the same paths.

`evaluate.journal` is the driver's private journal of one run, under the ignored `.cache/eval/`:
the run's ID, its issue number, what it was about to book or deliver, and each attempt of a cell
with its observations, held by one owner at a time. A restart reads from it what to reconcile and
which whole cells are left to run. It needs the standard library only.

`evaluate.quality` reads the course quality of a run from its public records: successes and the
absolute floor for each family, harness and load, the weighted rates of the shapes, and the time
and host cost of a successful task. It also decides a candidate against a reference of the same
workload, with a seeded paired bootstrap. It reads nothing but the records it is given, and needs
`spikes` on the path for the percentile the spikes share.

`evaluate.report` reads a saved evidence bundle (its manifest, the checkpoint and observations of
each attempt of a cell) and regenerates its `summary.json`, `report.md` and digest offline, with
`capacity` and `quality`: capacity, quality and the replay against the live tasks by shape, harness
and load, the requested and observed settings, and the recommendation. It compares two bundles,
diff first, and exports a validated, scanned bundle under `docs/evaluations/`.

`evaluate.publisher` persists the results on GitHub as the driver: one issue per experiment,
created or selected before any booking, and a terminal comment per run and per paired comparison,
rendered from allow-listed fields, scanned before each write and queued in the run's journal. It
reconciles a lost answer by its marker against the driver's own records and resumes delivery from
the journal alone. It needs the standard library, `evaluate.journal` and the hygiene scanner only.

`evaluate.controller` is the operator controller: one bounded invocation of a run, scoped to the
selected pool and the experiment's repository. It binds the journal, the preflight, the issue, the
booking, the phases, the cleanup, the local report and the terminal comment in that order, resumes a
run after reconciling what it booked, and gives the exit code of the verdict. `evaluate.cli` runs it
for `run`, `status`, `cancel`, `publish --resume` and `compare --issue`. `evaluate.live` resolves
the instruments of the selected pool for a live run, from the driver's AWS session and this host.
"""
