# Close and drain every host

An agent host is a machine a student launches to run coding agents (agent hosts design). This
runbook leaves none running: at the end of a class day, before the endpoint is parked, on an abuse
report, or when the alert on the vCPUs in use fires. It rests on three things of the design
(sections 5.1 and 8.4):

- **The sweeper is the only role that ends a host.** It is a function that runs every minute, and
  once more when a command asks for it. The instructor's `rhi_admin host close` terminates nothing
  by itself: it writes the class record, then asks the sweeper for a run.
- **`close --now` writes a cutoff in the class record:** every host created before it has ended.
  The sweeper's run marks each such host ending, has its inference key revoked and its instance
  ended, and deletes its row, which gives back the student's count and the class's vCPUs. That
  takes about two minutes, a few of the sweeper's runs.
- **`open` leaves the cutoff where it is,** so reopening brings no host back. A host launched after
  the reopening is created after the cutoff, and runs to its own end.

A drain frees no seat. A student keeps their seat for the course, with or without a host
(section 6.5): `host ls` reads as many seats held after the drain as before, and that is expected.

**Who acts, with which credentials.** The instructor, with their own AWS credentials, as for
sessions: the admin CLI writes the class record and invokes the sweeper with them, and calls EC2
for nothing but `host check`'s reads. The step that lists EC2's instances needs the same
credentials to be allowed to describe them; the owner's are, when the instructor's are not. No step
ends an instance by hand: that is the owner's alone, in the runbook
[an emergency drain](hosts-emergency-drain.md), when the sweeper does not work.

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A step that
reads the account directly is the `aws` command you run with your own credentials, in the region of
the endpoint; it is tested only by walking through the runbook. No step connects to a host or runs
a command on one: what happened to a host is read from the rows, EC2, and the logs of the three
functions, each in a log group of a fixed name: the sweeper's, `/rhi/hosts/sweeper`
(`LOG_GROUP_NAME` in `src/rhi/hosts/sweeper.py`), which says what each run ended, terminated and
deleted; the hosts API's, `/rhi/hosts/api` (in `src/rhi/hosts/api.py`), which says what it launched
and what the students changed; and the host issuer's, `/rhi/hosts/issuer` (in
`src/rhi/hosts/issuer.py`), which says which keys it enrolled and revoked. Each is read with
`aws logs tail` and its name. The lines hold students' aliases and hosts' addresses: read them in
your terminal, and paste them nowhere.

The admin CLI is run from the repository's root. The code blocks call it `rhi_admin`; define that
name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

- **No host should run:** the end of a class day, or the end of the work that needed hosts.
- **Before parking the endpoint.** A parked stage holds nothing that could end a host, so it is
  parked only when it holds none (section 8.5; runbook [park and unpark](park-and-unpark.md)).
- **An abuse report** against the account's address: every host leaves through the same address,
  so ending them all stops whatever the report is about while it is looked into.
- **The alert on the vCPUs in use,** `VcpusInUse` in `src/rhi/hosts/alarms.py`: an e-mail from
  the alerts topic for the alarm that says the
  hosts' vCPUs in use, averaged over 24 hours, are above half the class cap. It reads a day's
  average, so it says that hosts have run long, not that one runs now: Check says whether any does,
  and the instructor decides whether to drain them.

A parked endpoint holds no sweeper, and so no host: `host close` is then refused with a line that
says the hosts stack holds no sweeper, having written nothing, and this runbook does not apply.

## Check

1. **What runs.** Every host, then the vCPUs in use against the class cap, the seats, and the
   setting of launches:

   ```sh
   rhi_admin host ls
   ```

   One line for each host: the student's alias, the host's name, its size, its state (`launching`,
   `ready` or `ending`), its age and the minutes it has left. Then three lines: `vCPUs in use:` and
   the number against the cap, `seats:` held and draining, and `launches:` with the setting
   (`closed`, `canary` or `open`) and the cutoff when there is one. Note the setting: reopening
   (Verify, step 4) comes back to it, or stays closed.

   No host listed and `vCPUs in use: 0`: no row runs now. Act is still the next step all the same:
   launches may be open, and a host launched in the meantime would run on. Act closes them, and
   Verify sees that the rows, the counts and EC2 agree.

## Act

1. **Close launches and end every host.**

   ```sh
   rhi_admin host close --now
   ```

   It writes the class record, then asks the sweeper for a run, and says what came of each:

   - `Launches are closed.`: the record is written. The hosts API refuses every new launch from
     now on, with `hosts_closed`.
   - `Every host created before` a time `ends.`: the cutoff is written at that time. Or
     `A later cutoff stays:` a time: a cutoff written by a clock ahead of yours is kept, and it
     covers every host created before it, which includes every host `host ls` listed.
   - `The sweeper has run: the change applies now.`: its run marked every host before the cutoff
     ending, and asked for their ends.
   - `The sweeper is already running: its next run, within a minute, applies the change.`: no run
     was made for this command; the next one, within a minute, does the same.
   - After those lines, a line that starts `Refused:` and says the sweeper's run failed, did not
     complete, or that an act of it failed, naming its log group, `/rhi/hosts/sweeper`: the record
     and the cutoff are written all the same, and the sweeper does not apply them. Go to the
     runbook [the sweeper is not running](sweeper-not-running.md).
   - A `Refused:` line and no `Launches are closed.` line: nothing was written, and launches stay
     as they were. The line says why, as that the class record kept changing: run the command
     again, until it prints `Launches are closed.`. Verify is for a record that is written.

   Nothing is undone by running the command again: launches stay closed, and the cutoff never
   moves back.

## Verify

Within about two minutes of Act. A host still listed after that sends you to the runbook
[the sweeper is not running](sweeper-not-running.md).

1. **The rows are gone.**

   ```sh
   rhi_admin host ls
   ```

   No host line, `vCPUs in use: 0` against the cap, and `launches: closed` with the cutoff of Act.
   A host still listed as `ending`, with 0 minutes left, is being ended: read again a minute later.
   The `seats:` line reads as before Act: seats stay held (section 6.5).

2. **The rows, the counts, the seats, the keys and the instances agree.** It changes nothing, and
   asks the sweeper for no run:

   ```sh
   rhi_admin host check
   ```

   `No difference: the rows, the counts, the seats, the keys and the instances agree.`, then a line
   on the differences the sweeper resolves at its next run. A difference that a second check, a few
   minutes later, still prints is a fault: a host created before the cutoff, or an instance that
   no row names, points to [the sweeper is not running](sweeper-not-running.md).

3. **EC2 lists no host's instance.** Every instance the hosts API launches carries the tag
   `rhi-host`; this lists those that are not ended, with their state and launch time:

   ```sh
   aws ec2 describe-instances \
       --filters Name=tag-key,Values=rhi-host Name=instance-state-name,Values=pending,running,stopping,stopped \
       --query 'Reservations[].Instances[].[InstanceId,State.Name,LaunchTime]' --output text
   ```

   It prints nothing. The filter on the states is what makes nothing the answer: EC2 keeps listing
   a terminated instance for about an hour, and one that is shutting down is already ending. An
   instance listed here is billed: read again a minute later, and if it is still listed, go to
   [the sweeper is not running](sweeper-not-running.md).

4. **Reopen, or not.** Launches stay closed until someone opens them. For the canary and the
   spikes' students, while launches are open to the `canary` only:

   ```sh
   rhi_admin host open --canary
   ```

   It prints `Launches are open to the canary only.` and the cutoff, which stays: no host of before
   it comes back. Opening launches to the class is the instructor's decision, once phase H2 is done
   (section 8.5), and is not a step of this runbook.

Walked through on the deployed system: 2026-12-13, with launches open to the canary and one test host that a spikes' student launched: Check, Act and Verify 1 to 4; the host left the rows within about two minutes and EC2 listed none.
