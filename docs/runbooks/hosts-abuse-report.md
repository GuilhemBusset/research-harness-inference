# An abuse report against the account's address

An agent host is a machine a student launches to run coding agents (agent hosts design). Its egress
is open: it reaches any address on any port, and nothing filters or inspects its traffic (section
6.5). Every host leaves through the NAT gateway's address, and so do the pools' image pulls, the
gateway's tasks and every other workload of the VPC (sections 6.5 and 7). A report that someone
was attacked, scanned or spammed from that address, at a time, is therefore about the account as a
whole until the records say otherwise.

**What the records can attribute** (section 6.6). They say which students had hosts running at a
given time, from which launch to which end. Every host leaves from one address, and flow logs are
off, so a report that gives a time and that address narrows to the hosts running then, **not to
one**. Nothing here says which host sent the traffic: decision 21, flow logs, is what would narrow
it to a host, and it leaves them off. No step connects to a host or runs a command on one: reading
what ran on a host would need a connection to it, which the access work adds, or flow logs.

**What the report and the records hold is private** (section 10). The account's address, the
instances' IDs and addresses, the hosts' names and the students' aliases go in no issue, commit,
pull request, public channel or message to the class. Read them in your terminal, keep the report
where the owner keeps their mail, and paste the lines nowhere.

**Who acts, with which credentials.** The owner, with their own AWS credentials, reads the account
(the NAT gateway, CloudWatch and the functions' logs) and answers the report. The commands that
end hosts are the instructor's, run with their own credentials as for sessions; the owner may run
them too. The
sweeper is the only role that ends a host (section 5.1): every command here writes a row or the
class record and asks it for a run.

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A step that
reads the account directly is the `aws` command you run with your own credentials, in the region of
the endpoint; it is tested only by walking through the runbook. A word between `<` and `>` is a
value you type in its place: `<time>` is the report's time in UTC, written as
`2026-03-02T14:05:00Z`, and `ALIAS` in a command of this repository is a student's alias, as Check
prints it. The functions' log lines are read from two log groups of fixed names: the hosts API's,
`/rhi/hosts/api` (in `src/rhi/hosts/api.py`), which has one line for each launch, a bare JSON
object; and the sweeper's, `/rhi/hosts/sweeper` (`LOG_GROUP_NAME` in `src/rhi/hosts/sweeper.py`),
which has one line for each act of a run, among them each instance it writes to a host's row and
each instance it terminates. A sweeper line is a JSON object behind the prefix the function's
runtime puts before each line (its level, time and request ID), so it is found by the words it
holds, not by a JSON filter. Each log group keeps its lines for 90 days (section 6.6): a report
about an older time cannot be attributed.

The admin CLI is run from the repository's root. The code blocks call it `rhi_admin`; define that
name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

A report from AWS (an abuse notice about the account) or from a third party (an e-mail to the
course's or the owner's address, a ticket from a network's abuse desk) names the account's address
and a time: traffic from that address, at that time, that someone calls abuse. A report usually has
a deadline to answer by; note it.

A report that names no time cannot be narrowed by the records: go straight to Act, step 1, and ask
the reporter for the time in the answer of Act, step 4.

## Check

1. **The address is the NAT gateway's.** With the owner's credentials, the account's NAT gateway,
   its state and its address:

   ```sh
   aws ec2 describe-nat-gateways --filter Name=tag:aws:cloudformation:stack-name,Values=Rhi-Network \
       --query 'NatGateways[].[NatGatewayId,State,NatGatewayAddresses[0].PublicIp]' --output text
   ```

   One line, `available`, and the address the report names: the report is about the account, and
   about everything that leaves through the gateway. Keep the gateway's ID, the first column, for
   step 3. Another address: the traffic did not leave from the gateway as it is now. The address
   changes when the stage is parked and unparked (runbook [park and unpark](park-and-unpark.md)):
   a park between the report's time and now, which the `deploy/<stage>` statuses of the merge
   commits since show, means the address then was another, and the report may still be the
   account's; with no park in between, the address is not the account's, and Act, step 4, says so
   to the reporter. Nothing printed, or only
   `deleted`: the stage is parked, and no host runs.

2. **The hosts that ran at the reported time.** A host ends at most eight hours after its launch
   (section 5.1), so a host that ran at `<time>` was launched in the nine hours before it, unless
   the alarm on the oldest instance, `OldestInstanceAge`, fired then: widen the hours if it did. The
   launches of those hours, from the hosts API's log:

   ```sh
   aws logs filter-log-events --log-group-name /rhi/hosts/api \
       --start-time "$(date -u -d '<time> 9 hours ago' +%s000)" --end-time "$(date -u -d '<time>' +%s000)" \
       --filter-pattern '{ $.act = "launch" }' --query 'events[].message' --output text
   ```

   One line for each launch, with `"act": "launch"`, the student's alias, the host's name, its size,
   its instance's ID, its private address and the time, in seconds since the epoch (section 6.6).
   The API writes that line only when it has read the instance back into the host's row: a launch
   whose write of the instance was lost has no line there, and the sweeper writes that instance to
   the row at a later run, in a line of its own. So read the sweeper's log too, from the same nine
   hours before the time to nine hours after it: the instances it wrote to a row, then the instances
   it terminated.

   ```sh
   aws logs filter-log-events --log-group-name /rhi/hosts/sweeper \
       --start-time "$(date -u -d '<time> 9 hours ago' +%s000)" --end-time "$(date -u -d '<time> 9 hours' +%s000)" \
       --filter-pattern '"sweeper_act" "instance_write" "applied"' --query 'events[].message' --output text
   ```

   ```sh
   aws logs filter-log-events --log-group-name /rhi/hosts/sweeper \
       --start-time "$(date -u -d '<time> 9 hours ago' +%s000)" --end-time "$(date -u -d '<time> 9 hours' +%s000)" \
       --filter-pattern '"sweeper_act" "termination" "applied"' --query 'events[].message' --output text
   ```

   Each line is the runtime's prefix, then a JSON object: read in it `"act"`, `"outcome"`
   (`"applied"`), `"instance_id"` and `"at"`, the time of the run in seconds since the epoch, and,
   when the sweeper could name the host, `"alias"` and `"name"`. An `instance_write` line is a
   launch the API did not log: the instance was launched shortly before its `at`, by the alias it
   names. A `termination` line is an instance's end; its `"reason"` says why, and `no_row` is an
   instance that no host's row named, which the line may not attribute to anyone.
   `date -u -d @<seconds>` turns a line's time into a date.

   Match the lines by the instance's ID. **A host ran at the reported time** when it was launched
   before the time (a launch line before it, or an `instance_write` line before it or within a few
   minutes after it) and no termination line of its instance is before it. A launched instance
   with no termination line at all ran then and may run still: Check, step 4, and Verify read
   `rhi_admin host ls` for it. A termination line after the time, of an instance that no launch or
   `instance_write` line names, is an instance that ran then and that the records do not attribute
   to a student: note it, and note that the list is incomplete.

   Write the result down for yourself, never anywhere public: for each host that ran, the alias,
   the host's name and the instance's ID, and the distinct aliases among them. That list is what the
   records can attribute: the students whose hosts ran then, not the host that sent the traffic.
   An empty list, or a short one, is not proof: a line can be missing (a function that failed before
   it wrote one, an instance terminated outside the sweeper), so the records show only the hosts
   they name. An empty list says that the records name no host then; it does not show that no host
   ran, nor which workload sent the traffic. Keep it as inconclusive, and go on to step 3 and Act.

3. **The NAT gateway's bytes around the time,** from CloudWatch, with the gateway's ID of step 1 in
   place of `<nat-gateway-id>`:

   ```sh
   aws cloudwatch get-metric-statistics --namespace AWS/NATGateway --metric-name BytesOutToDestination \
       --dimensions Name=NatGatewayId,Value=<nat-gateway-id> --statistics Sum --period 300 \
       --start-time "$(date -u -d '<time> 1 hour ago' +%FT%TZ)" --end-time "$(date -u -d '<time> 1 hour' +%FT%TZ)" \
       --query 'sort_by(Datapoints, &Timestamp)[].[Timestamp,Sum]' --output text
   ```

   One line for each five minutes: the bytes that left through the gateway. It is an **upper bound**
   on what the hosts sent, never a measure of it: the gateway also carries the pools' image pulls,
   the tasks' traffic and every other workload of the VPC (section 7). A sum far above the hours
   around it, at the reported time, fits a report of a flood; a flat sum does not clear the hosts,
   since a scan or a spam run can be small.

4. **Whether the abuse goes on.** The report, or the reporter's follow-up, says whether the traffic
   still arrives; the hosts that run now are:

   ```sh
   rhi_admin host ls
   ```

   One line for each host: the student's alias, the host's name, its size, its state, its age and
   the minutes it has left. A host of step 2's list still listed is one that ran at the reported
   time and runs now.

## Act

1. **If the abuse goes on, or you cannot tell,** end every host and close launches, as the runbook
   [close and drain every host](hosts-close-and-drain.md) does, and follow its Verify:

   ```sh
   rhi_admin host close --now
   ```

   It prints `Launches are closed.` and `Every host created before` a time `ends.`, then what came
   of the sweeper's run; a `Refused:` line is read there. Every host ends within about two minutes,
   and launches stay closed until the instructor opens them again. Then go to step 3.

2. **Otherwise, end the hosts of each student whose hosts ran at the reported time,** one command
   for each distinct alias of Check, step 2's list, whether or not `rhi_admin host ls` lists a host
   of theirs now, with the alias in place of `ALIAS`:

   ```sh
   rhi_admin host rm ALIAS
   ```

   It ends the hosts of the student that run now, which may not be the ones of the reported time:
   those may have ended already, and a host launched since is ended too. It prints
   `The host ALIAS/<name> ends now.` for each host it ended, then what came of the sweeper's run.
   `No host to end: nothing written.` means it ended nothing: the student has no host that runs now,
   or only hosts already `ending` or past their end, which the sweeper ends anyway. Write down, for
   the answer of step 4, what each command printed and when. It does not stop the student from
   launching others: step 3 decides that.

   Then tell each of those students, every alias of the list, those with no host now included, in
   the course's private channel and one by one, never in a channel the class shares: that a report
   named the course's address at that time, while a host of theirs ran; whether their hosts were
   ended now, as the command printed it, and, if so, that what they had not pushed is lost (section
   5.6); and ask what their hosts ran then. The report and its details stay with you: tell them the
   time and the kind of traffic, not the report itself.

3. **A student found responsible** loses their keys, or their entry when they are to lose access
   altogether, with their GitHub ID (as `rhi_admin roster list` prints it) in place of `1234567`.
   Either ends every host of theirs within about two minutes, those still `launching` included,
   and a host launched before it never obtains a key after it (runbook
   [a leaked key](leaked-key.md), Act, step 1):

   ```sh
   rhi_admin key revoke 1234567
   ```

   ```sh
   rhi_admin roster remove 1234567
   ```

   With their keys revoked, a student can log in again and launch hosts again; with their entry
   removed, they cannot. Which is the instructor's decision, under the course's rules.

4. **Answer the report,** from the owner's own address, never from a shared or a course address,
   and within the report's deadline. Say what was done and when, as the commands printed it: that
   launches were closed and every host ended (step 1); or how many hosts step 2 ended and when, and
   that the hosts that ran at the reported time and had ended before were already gone, or that
   nothing was left to end; and whether launches are closed. Say what the records cannot: which
   host sent the traffic, and, when Check, step 2, was inconclusive, whether a host did. Name no
   student, alias, host or instance: the reporter is told what the account did, not who in the
   class. A report from AWS is answered where AWS asked for the answer, as it says.

## Verify

1. **None of those students' hosts runs.** About two minutes after Act:

   ```sh
   rhi_admin host ls
   ```

   No line of an alias of Check, step 2's list, or, after Act, step 1, no host line at all and
   `launches: closed`. A host still listed as `ending`, with 0 minutes left, is being ended: read
   again a minute later. A host still listed after that, older than the time of Act, sends you to
   the runbook [the sweeper is not running](sweeper-not-running.md). A host younger than that is one
   the student launched since, which step 2 of Act does not forbid.

2. **The traffic stopped.** The reporter's follow-up, if any, says that the traffic from the address
   stopped after the time of Act. A follow-up that says it goes on, with every host ended, points
   to another workload of the VPC, or to a host launched since: start again from Check with the
   new time.

Walked through on the deployed system: not yet.
