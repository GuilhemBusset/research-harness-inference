# A sweeper that does not run

One function, the sweeper, is the only role that terminates an agent host (agent hosts design,
section 5.1). It runs every minute, one run at a time, and once more when a command has asked for
it: a student's command that wrote, and every command of `rhi_admin host` after its write. Each
run reads the rows, the class record, the seats, the keys and EC2's instances tagged `rhi-host`,
and brings them to agreement: it ends a host at its end, at the cutoff of `close --now`, or when
its key is revoked; it has the host issuer revoke the key of an ending host and enrol a waiting
one; it ends the instances; it deletes the rows of ended hosts with their counts; and it frees the
seats that drain. The instructor's `host close` and `host rm` terminate nothing themselves.

**A sweeper that does not run leaves every host as it is.**

- **No host ends,** except by its own power-off, eight hours and five minutes after its launch,
  which terminates it (section 4.3). A host past its end, past the cutoff of `close --now`, or
  whose student's keys were revoked, runs on, and is billed.
- **Rows and counts stay.** A host that powered itself off keeps its row, its student's count and
  its vCPUs in the class record: the students reach their maximums of hosts, refused with
  `host_limit`, and the class its cap, refused with `class_limit`, with hosts that no longer exist.
- **No seat drains.** A student removed from the roster or erased keeps their seat draining, and
  their hosts are not ended: a student enrolled again is answered `busy`.
- **A launching row with no instance is not reconciled:** a launch whose answer was lost keeps its
  row and its counts, and an instance that EC2 started for it late is not written to the row.
- **Launches still succeed while launches are open.** The hosts API launches hosts by itself, and
  the CLI's polls still ask the host issuer for enrolments, so a launch the student waits for
  becomes `ready`. A host whose student stopped waiting is not enrolled, since the sweeper asks for
  that, and not ended at its ready timeout either.

What stays outside the sweeper, so that a broken sweeper cannot cost money unseen (section 5.1), is
what shows the fault: the alarm on the sweeper itself, which is the one to act on first; the alarm
on the oldest instance; each host's own power-off; the class cap in the launch's transaction; the
account's quota; and the runbook [an emergency drain](hosts-emergency-drain.md).

**Who acts, with which credentials.** The owner, or the instructor, with their own AWS credentials:
those that run the admin CLI may invoke the sweeper's function, which every command of
`rhi_admin host` already does, and the steps also read CloudWatch, the logs and EC2. Terminating an
instance by hand is the owner's alone, in the emergency drain.

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A step that
needs the account is the `aws` command you run with your own credentials, in the region of the
endpoint; it is tested only by walking through the runbook. A name the account gives is a
placeholder, and the step says which command prints it: `<sweeper-function>` is the sweeper's
function. No step connects to a host or runs a command on one: what happened on a host is read from
the rows, the logs of the three functions and EC2.

The admin CLI is run from the repository's root. The code blocks call it `rhi_admin`; define that
name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

- **The alarm on the sweeper:** an e-mail from the alerts topic for the alarm that says the sweeper
  has completed no run for 5 minutes. The sweeper publishes, in the namespace `rhi/hosts`, one
  `RunCompleted` data point at the end of each completed run and at no other time, and the alarm
  fires when five whole minutes in a row have none: a missing data point counts as no run. It is
  sent once, and nothing is sent when it clears.
- **A command of `rhi_admin host` says so.** `host close`, `host open` and `host rm` write, then ask
  the sweeper for a run, and fail with a line that starts `Refused:` and says that the sweeper's run
  failed, did not complete, or that an act of it failed, naming its log group. The write is made
  all the same: only the sweeper's part is missing.
- **`rhi_admin host ls` shows hosts past their end:** a host whose `minutes_left` reads 0 and whose
  state is not `ending`, minutes after its end or after a `close --now`, or a host older than its
  lifetime allowed.
- **The alarm on the oldest instance:** an e-mail for the alarm that says an instance tagged
  `rhi-host` has been running for more than 8 hours and 15 minutes. It catches a sweeper that runs
  and fails to end hosts. Its instance is past its power-off: end it first with the runbook
  [an emergency drain](hosts-emergency-drain.md), then come back here for the cause.

A parked endpoint has no sweeper, no schedule and none of these alarms (section 8.5; runbook
[park and unpark](park-and-unpark.md)): `host close` is then refused because the hosts stack holds
no sweeper, and this runbook does not apply.

## Check

1. **Whether the sweeper runs now.** The admin CLI has no command of its own for a run: every
   command of `rhi_admin host` asks for one after it writes. Ask for one run, which writes nothing,
   by invoking the sweeper's function. Its name first: the hosts stack's resource whose logical ID
   is `SWEEPER_FUNCTION_LOGICAL_ID` in `admin/rhi_admin/main.py`, the one the admin CLI invokes.
   This prints it, `<sweeper-function>` below:

   ```sh
   aws cloudformation describe-stack-resource --stack-name Rhi-Hosts \
       --logical-resource-id SweeperFunction15FDF226 \
       --query StackResourceDetail.PhysicalResourceId --output text
   ```

   Then one run, with an empty payload: the sweeper's handler reads no event, so whoever invokes
   it, a run does the same thing. The run's summary is written to the terminal, then what Lambda
   says of the invocation:

   ```sh
   aws lambda invoke --function-name <sweeper-function> --cli-read-timeout 70 /dev/stdout
   ```

   - A summary whose `"completed"` is `true`, and whose `"failed_acts"` are all 0, then a status
     code of 200: this run completed, and applied every act it decided. It proves this one run,
     which you asked for, and nothing about the next: the fault may be over, or the schedule may
     not start the sweeper any more. Step 2 says which.
   - `"completed": false`: the run ran and did not complete. `"incomplete_reads"` names the reads
     that failed or did not return every page, and `"read_errors"` the class of each one's error.
     Step 3.
   - `"completed": true` with a number above 0 in `"failed_acts"`: the run completed, and acts of
     that kind failed (`"termination"`, `"revocation"`, `"deletion"`, ...). A run that cannot end
     hosts is what the alarm on the oldest instance catches. Step 3.
   - A `"FunctionError"` in what Lambda says, and an error in place of the summary: the function
     raised before it could run, as with settings it cannot read. Step 3.
   - A refusal for too many requests, and no summary: a run was already under way, the sweeper's
     concurrency being 1, or Lambda throttled the request. No run was made for this command, and
     nothing says the sweeper fails. Ask again a minute later.

2. **Since when it has completed no run, and whether its schedule still starts it.** The alarm's
   state, and when it last changed:

   ```sh
   aws cloudwatch describe-alarms-for-metric --namespace rhi/hosts --metric-name RunCompleted \
       --query 'MetricAlarms[].[StateValue,StateUpdatedTimestamp]' --output text
   ```

   `ALARM` since a time: no run completed in the five minutes before it, and none has since.

   `OK` says less. The alarm fires only when none of its five minutes has a completed run, so one
   run is enough to clear it, a run someone asked for included: the run of step 1, the run of an
   `rhi_admin host` command, or the run a student's command asks for. After such a run the alarm
   reads `OK` within a minute or two and stays so for five minutes, whether or not anything starts
   the sweeper again. `OK` shows that a run completed in the last five minutes. It does not show
   that the sweeper runs every minute.

   What shows that is the completed runs themselves. Those of the last half hour, one line for each
   minute that has one, with the number of runs that completed in it, and no line for a minute
   without one:

   ```sh
   aws cloudwatch get-metric-statistics --namespace rhi/hosts --metric-name RunCompleted \
       --statistics Sum --period 60 \
       --start-time "$(date -u -d '30 minutes ago' +%Y-%m-%dT%H:%M:%SZ)" \
       --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
       --query 'sort_by(Datapoints, &Timestamp)[].[Timestamp,Sum]' --output text
   ```

   The last minute with a line before the gap is when the sweeper last completed a run. To tell the
   schedule's runs from those someone asked for, invoke nothing and run no command of
   `rhi_admin host` for five minutes, then read the list again. A student's command that writes
   also asks for a run, so a minute can count more than one:

   | The minutes in which you asked for no run | What it is |
   | --- | --- |
   | A line for each | The schedule starts the sweeper and its runs complete: the fault is over. Go to Verify |
   | No line, while the run of step 1 completed | The sweeper works when it is asked and its schedule no longer starts it. The alarm fires again five minutes after the last run someone asked for |
   | No line, and the run of step 1 did not complete | The sweeper runs and fails, or is not started at all: step 3 |

3. **Why it fails.** The sweeper's log group, `/rhi/hosts/sweeper`, holds what each run logged.
   `LOG_GROUP_NAME` in `src/rhi/hosts/sweeper.py` fixes the name, and the failed command of
   `rhi_admin host` printed it. The last half hour:

   ```sh
   aws logs tail /rhi/hosts/sweeper --since 30m
   ```

   A run logs one line for each act, `"event": "sweeper_act"`, with the act, its outcome and the
   host it concerns, then one line of its summary, `"event": "sweeper_run"`, which is the summary of
   step 1. An error of AWS appears by its class only. The lines hold students' aliases and hosts'
   addresses: read them in your terminal, and paste them nowhere. What they point to:

   | The log shows | The cause | Where it is fixed |
   | --- | --- | --- |
   | An error before any `sweeper_run` line, about a variable of the function or the hosts' settings | A deployment gave the function settings it cannot read | The runbook [a bad deployment](bad-deployment.md) |
   | `sweeper_run` with `"completed": false`, the same reads incomplete run after run | A deployment changed the function's role, or a table, if it began with one; AWS's fault otherwise | The runbook [a bad deployment](bad-deployment.md), if a deployment preceded it; Act, step 4, otherwise |
   | `"failed_acts"` above 0 for `termination`, run after run | The sweeper cannot end instances: a deployment that changed its role, if it began with one | The runbook [a bad deployment](bad-deployment.md); [an emergency drain](hosts-emergency-drain.md) for the hosts that must end now |
   | `"failed_acts"` above 0 for `revocation` or `enrolment`, or `ending` rows that stay while their instances are terminated | The host issuer does not answer the sweeper's requests: its own log group, `/rhi/hosts/issuer`, says why | The runbook [a bad deployment](bad-deployment.md), if a deployment preceded it |
   | `"event": "sweeper_publication"` after the summary | The run completed and could not publish what the alarms read: the hosts are right, and the alarm is not | AWS's fault if it passes; a deployment's if it began with one |
   | A run cut at its time limit, 50 seconds | Too much to do in one run, or AWS slow to answer | Act, step 4: the next runs go on from what they read |
   | Nothing at all for the minutes of the alarm | The function is not started: its schedule is disabled or gone | The runbook [a bad deployment](bad-deployment.md), if a deployment preceded it |

   The hosts API's log group, `/rhi/hosts/api` (`LOG_GROUP_NAME` in `src/rhi/hosts/api.py`), says
   what the API did meanwhile: the launches it made and the runs of the sweeper it asked for after
   a student's command. The host issuer's, `/rhi/hosts/issuer` (`LOG_GROUP_NAME` in
   `src/rhi/hosts/issuer.py`), says which enrolments and revocations it was asked for and how each
   ended. Each is read as the sweeper's is, with `aws logs tail` and its name.

4. **What changed last.** A deployment that ended just before the alarm's time is the first
   suspect. Each merge commit carries its `deploy/<stage>` status, and the runbook
   [a bad deployment](bad-deployment.md), Check, step 1, reads them.

5. **What the rows, the counts and EC2 hold now.** It reads only, and asks the sweeper for no run:

   ```sh
   rhi_admin host check
   ```

   One line for each difference, or `No difference:` and the rest of that line. With a sweeper that
   does not run, expect a host created before the cutoff, a host whose instance EC2 lists stopped
   or terminated, an instance launched more than 8 hours ago, or an instance tagged `rhi-host`
   that no row names: each is what a run would resolve. Then the setting of launches, which Verify
   restores:

   ```sh
   rhi_admin host ls
   ```

   Its last line, `launches:`, reads `closed`, `canary` or `open`: note it.

## Act

1. **Close launches,** so that no new host runs unattended while nothing ends it:

   ```sh
   rhi_admin host close
   ```

   It prints `Launches are closed.`: the class record is written, and the hosts API refuses every
   new launch. It then asks the sweeper for a run, and here most likely ends with a line that
   starts `Refused:` and says the sweeper's run failed: that is expected, and the record is written
   all the same. The hosts already running keep their ends.

2. **End now the hosts that cannot wait** for the repair or for their own power-off: the runbook
   [an emergency drain](hosts-emergency-drain.md), which the owner runs with their own credentials.

3. **Repair the sweeper,** with the cause Check, step 3, found. A deployment that caused it is
   repaired through the runbook [a bad deployment](bad-deployment.md). The rows of the hosts that
   ended meanwhile need nothing by hand: the first completed run ends each row whose instance EC2
   reports terminated, and gives back its counts.

4. **A cause that passes,** an error of AWS or a run cut at its time limit: ask for a run again, as
   in Check, step 1, a minute later. A run that completes goes to Verify.

## Verify

1. **A run completes:** as in Check, step 1, the summary reads `"completed": true` and every
   `"failed_acts"` 0.

   ```sh
   aws lambda invoke --function-name <sweeper-function> --cli-read-timeout 70 /dev/stdout
   ```

2. **The sweeper runs by itself again.** The run of step 1 does not show it, and neither does the
   alarm: one completed run, yours included, turns the alarm to `OK` for five minutes (Check, step
   2). Invoke nothing and run no command of `rhi_admin host` for five minutes, then read the
   completed runs. The list has a line for each of those minutes, a minute apart:

   ```sh
   aws cloudwatch get-metric-statistics --namespace rhi/hosts --metric-name RunCompleted \
       --statistics Sum --period 60 \
       --start-time "$(date -u -d '10 minutes ago' +%Y-%m-%dT%H:%M:%SZ)" \
       --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
       --query 'sort_by(Datapoints, &Timestamp)[].[Timestamp,Sum]' --output text
   ```

   The alarm then reads `OK` and stays so. Nothing is sent when it clears.

   ```sh
   aws cloudwatch describe-alarms-for-metric --namespace rhi/hosts --metric-name RunCompleted \
       --query 'MetricAlarms[].[StateValue,StateUpdatedTimestamp]' --output text
   ```

   A list with a gap in those minutes is a sweeper that still does not run by itself, whatever the
   alarm reads now: go back to Check, step 2.

3. **The rows, the counts, the seats, the keys and the instances agree.**

   ```sh
   rhi_admin host check
   ```

   `No difference: the rows, the counts, the seats, the keys and the instances agree.` A difference
   that the sweeper resolves can take a few of its runs: a host ending waits for its key's
   revocation and its instance's end. A difference that a check a few minutes later still prints is
   a fault: back to Check, step 3.

4. **Launches are reopened as they were before Act,** by the line `launches:` that Check, step 5,
   noted. Nothing to do when it read `closed`. When it read `canary`:

   ```sh
   rhi_admin host open --canary
   ```

   When it read `open`, launches were open to the class, by the instructor's decision, before the
   fault; restore that, and nothing more:

   ```sh
   rhi_admin host open
   ```

   It prints the setting written, the cutoff when there is one, which stays, and
   `The sweeper has run: the change applies now.`: a command of `rhi_admin host` asks for a run once more, and this one completes.
   The last line of `rhi_admin host ls` reads as Check noted.

Walked through on the deployed system: not yet.
