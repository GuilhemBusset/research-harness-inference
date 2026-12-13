# An emergency drain, when the sweeper is broken, with the owner's credentials

The sweeper is the only role of this system that terminates a host (agent hosts design, section
5.1): a student's `rm` and the instructor's `close` write rows or the class record and ask it for a
run. When it does not run, or runs and fails to end hosts, nothing of the system ends a host until
the host's own power-off, eight hours and five minutes after its launch. This runbook is what stays
outside the sweeper for that case (section 9): **the one place where something other than the
sweeper terminates hosts.** The owner, with their own credentials, ends every instance that carries
the tag `rhi-host`. It is the only runbook that terminates an instance by hand.

It rests on two facts:

- **Every host's instance carries the tag `rhi-host`,** set at its creation by the hosts API, and
  nothing else of the account carries it. The pools' instances, the image's build and test
  instances, and anything else are left alone by a filter on that tag.
- **The rows follow EC2 once the sweeper runs again,** over several of its runs, not at one
  (section 5.1). Its first completed run after the repair marks `ending` each row whose instance
  EC2 reports terminated, or that the cutoff of Act covers. Later runs have each such row's key
  revoked, and delete the row with its counts once its key is revoked and its instance terminated.

**Who acts, with which credentials.** The owner, with their own AWS credentials, which may
describe and terminate EC2's instances. No role of the system holds that right outside the
sweeper, the instructor's credentials need not, and no agent runs this runbook or any step of it.
It is tested once, with test hosts, before the first student launches a host (section 8.6, step 7).

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A step on EC2
is the `aws` command you run with your own credentials, in the region of the endpoint; it is tested
only by walking through the runbook. `<instance-id>` is an instance's ID, as Check prints it. No
step connects to a host or runs a command on one. What happened to a host is read afterwards from
the rows, EC2, and the logs of the three functions, each in a log group of a fixed name: the
sweeper's, `/rhi/hosts/sweeper` (`LOG_GROUP_NAME` in `src/rhi/hosts/sweeper.py`), which says why it
did not end the host; the hosts API's, `/rhi/hosts/api` (in `src/rhi/hosts/api.py`), which says
when the host was launched; and the host issuer's, `/rhi/hosts/issuer` (in
`src/rhi/hosts/issuer.py`), which says when its key was enrolled and revoked. None of them is
needed to drain: the runbook [the sweeper is not running](sweeper-not-running.md) reads them for
the cause.

The admin CLI is run from the repository's root. The code blocks call it `rhi_admin`; define that
name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

- **The sweeper is broken and hosts must end now:** the runbook
  [the sweeper is not running](sweeper-not-running.md) found that it fails, and the hosts that run
  cost money or are the subject of a report, so they cannot wait for the repair or for their own
  power-off.
- **The alarm on the oldest instance,** `OldestInstanceAge` in `src/rhi/hosts/alarms.py`: an
  e-mail from the alerts topic for the alarm that says an
  instance tagged `rhi-host` has been running for more than 8 hours and 15 minutes. The sweeper
  ends every host at eight hours, and the host powers itself off five minutes later: an instance
  past both is one that the sweeper did not end and whose power-off did not happen. Drain first,
  then find why with [the sweeper is not running](sweeper-not-running.md).

When the sweeper works, this is not the runbook: the runbook
[close and drain every host](hosts-close-and-drain.md) ends every host through it.

## Check

1. **The hosts' instances that are not ended.** Their IDs, states and launch times:

   ```sh
   aws ec2 describe-instances \
       --filters Name=tag-key,Values=rhi-host Name=instance-state-name,Values=pending,running,stopping,stopped \
       --query 'Reservations[].Instances[].[InstanceId,State.Name,LaunchTime]' --output text
   ```

   One line per instance. Nothing printed: no host's instance runs, and there is nothing to
   terminate. The filter on the states leaves out the instances already ending or ended: EC2 keeps
   listing a terminated instance for about an hour.

   The IDs are the account's: read them in your terminal, and paste them nowhere but the command
   of Act, step 2.

## Act

1. **Close launches first,** so that the hosts API launches no further host while you terminate:

   ```sh
   rhi_admin host close --now
   ```

   It writes the class record, then asks the sweeper for a run. The write and the run are two
   things, and the output says which of them failed:

   - `Launches are closed.`, then `Every host created before` a time `ends.` (or
     `A later cutoff stays:` a time): the record and its cutoff are written. The hosts API refuses
     every new launch from now on.
   - Then, here, most likely a line that starts `Refused:` and says the sweeper's run failed, did
     not complete, or that an act of it failed, naming its log group, `/rhi/hosts/sweeper`: that is
     the broken sweeper, and it is expected. The command reports a failed run, and the two lines
     above it say the record is written all the same: launches are closed.
   - `The sweeper has run: the change applies now.`: a run completed with no act failing. If the
     alarm on the oldest instance brought you here, the sweeper runs and the instance stays all the
     same: launches are closed, and the drain continues.
   - A `Refused:` line and no `Launches are closed.` line: the write itself failed, the class record
     is as it was, and launches may still be open. Do not terminate yet: a launch can add an
     instance as fast as you end one. The line says why, as that the class record kept changing:
     run the command again until it prints `Launches are closed.`. If it is refused every time,
     fix what it names first; nothing else closes launches.

   The `Launches are closed.` line and the cutoff's line are the proof that launches are closed:
   once the command has printed them, go to step 2, whatever it then says of the sweeper's run.
   Reading the record back is a second look, and the drain does not wait on it:

   ```sh
   rhi_admin host ls
   ```

   - Its last line reads `launches: closed`, with the cutoff: the record is as the command said. A
     listing of rows above it is what Act leaves to the sweeper (What it leaves, below).
   - `Refused: the sweeper's function does not hold the hosts' settings.`: `ls` reads the class's
     cap from the settings of the sweeper's function, and those are part of what is broken. It
     shows nothing, and changes nothing: the lines of `close --now` above stand, and you go on to
     step 2.
   - Its last line reads `launches: open` or `launches: canary`: someone opened launches since. Run
     `close --now` again, as above, before going on.

2. **Terminate every instance Check listed,** with your own credentials. Give the IDs of its first
   column, separated by spaces:

   ```sh
   aws ec2 terminate-instances --instance-ids <instance-id> <instance-id> \
       --query 'TerminatingInstances[].[InstanceId,CurrentState.Name]' --output text
   ```

   Each line reads `shutting-down`, or `terminated` for one that was already ended. An ID that the
   call refuses is one you typed wrong, or one already gone: the next Check says which.

3. **Repeat until none is listed.** Run Check, step 1, again, and Act, step 2, on whatever it lists.
   A launch that the hosts API had already started before the class record was written can still
   bring an instance after your first listing.

## Verify

1. **EC2 lists no host's instance that is not ended.**

   ```sh
   aws ec2 describe-instances \
       --filters Name=tag-key,Values=rhi-host Name=instance-state-name,Values=pending,running,stopping,stopped \
       --query 'Reservations[].Instances[].[InstanceId,State.Name,LaunchTime]' --output text
   ```

   It prints nothing. Nothing of a host is billed any more.

2. **Launches are still closed.**

   ```sh
   rhi_admin host ls
   ```

   Its last line reads `launches: closed`, with the cutoff of Act, step 1. They stay so until the
   sweeper runs again: nobody opens them in the meantime. Another reading means someone opened
   them: close them again with Act, step 1, and run Verify, step 1, again. A
   `Refused: the sweeper's function does not hold the hosts' settings.` line means `ls` cannot read
   the cap while the sweeper's settings are broken: the drain is verified by step 1 alone, and
   `rhi_admin host close --now` printing `Launches are closed.` again is the way to be sure of the
   record until the sweeper is repaired.

**What it leaves.** The hosts table is the sweeper's to bring into line, and nothing here writes
it. Until the sweeper runs again:

- the rows and the counts stay: each student's count of hosts and the class's vCPUs in use still
  hold the hosts that were terminated, so `rhi_admin host ls` lists them, and a student's
  `rhi host ls` lists their own;
- `rhi_admin host check` prints a difference for each such row, an instance that EC2 lists
  terminated;
- launches stay closed, as Act, step 1, wrote.

Once the sweeper completes runs again, it reconciles them over several runs. The first marks each
row `ending`, for the cutoff of Act, step 1. Later runs have its key revoked by the host issuer,
and delete the row, which gives back its student's count and the class's vCPUs, once its key is
revoked and EC2 reports its instance terminated. EC2 stops listing a terminated instance after
about an hour; a row whose instance it no longer lists is deleted only `ending_row_hours` (2 by
default) after the row was marked `ending`. The runbook
[the sweeper is not running](sweeper-not-running.md), Verify, sees the rows and the counts agree,
and reopens launches as they were.

Walked through on the deployed system: 2026-12-13, during an induced outage of the sweeper's schedule, with one test host running past its end: Check, Act 1 (whose run of the sweeper completed, since only the schedule was off), Act 2 with credentials of the account, not the sweeper's (the instance answered `shutting-down`), Act 3, and Verify 1 and 2; the rows it leaves were deleted by the sweeper's own runs once its schedule was enabled again.
