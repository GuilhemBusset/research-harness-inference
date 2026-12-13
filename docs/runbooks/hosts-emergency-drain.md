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
- **The rows follow EC2 once the sweeper runs again.** At its first run after the repair, it ends
  each row whose instance EC2 reports terminated, as for a host that powered itself off, and gives
  back its counts (section 5.1).

**Who acts, with which credentials.** The owner, with their own AWS credentials, which may
describe and terminate EC2's instances. No role of the system holds that right outside the
sweeper, the instructor's credentials need not, and no agent runs this runbook or any step of it.
It is tested once, with test hosts, before the first student launches a host (section 8.6, step 7).

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A step on EC2
is the `aws` command you run with your own credentials, in the region of the endpoint; it is tested
only by walking through the runbook. `<instance-id>` is an instance's ID, as Check prints it. No
step connects to a host or runs a command on one.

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
- **The alarm on the oldest instance:** an e-mail from the alerts topic for the alarm that says an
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

   It writes the class record, then asks the sweeper for a run. Its write lands whether or not that
   run succeeds:

   - `Launches are closed.`, then `Every host created before` a time `ends.` (or
     `A later cutoff stays:` a time): the record and its cutoff are written. The hosts API refuses
     every new launch from now on.
   - Then, here, most likely a line that starts `Refused:` and says the sweeper's run failed, did
     not complete, or that an act of it failed: that is the broken sweeper, and it is expected. The
     two lines above it say the record is written: go on.
   - `The sweeper has run: the change applies now.`: a run completed with no act failing. If the
     alarm on the oldest instance brought you here, the sweeper runs and the instance stays all the
     same: go on.
   - No `Launches are closed.` line: nothing was written, and launches stay as they were. Go on
     all the same, and repeat Act until Check lists nothing, since a new launch can then add an
     instance.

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

**What it leaves.** The hosts table is the sweeper's to bring into line, and nothing here writes
it. Until the sweeper runs again:

- the rows and the counts stay: each student's count of hosts and the class's vCPUs in use still
  hold the hosts that were terminated, so `rhi_admin host ls` lists them, and a student's
  `rhi host ls` lists their own;
- `rhi_admin host check` prints a difference for each such row, an instance that EC2 lists
  terminated;
- launches stay closed, as Act, step 1, wrote.

The sweeper's first completed run after the repair ends each row whose instance EC2 reports
terminated, and gives back its counts: the runbook [the sweeper is not running](sweeper-not-running.md),
Verify, sees it done, and reopens launches as they were.

Walked through on the deployed system: not yet.
