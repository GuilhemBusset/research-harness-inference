# Hosts will not start: enrolment, image, capacity

An agent host is a machine a student launches to run coding agents (agent hosts design). A host
starts in two parts (sections 5.1 and 5.2). First the hosts API takes the launch and asks EC2 for an
instance. Then the host issuer enrols the instance: it sends the instance the stack's enrolment
document, `rhi-host-enrol`, through Run Command, and accepts the output only when it is exactly two
lines of the expected shapes, 64 hexadecimal characters and one `ssh-ed25519` public key. The host is
then `ready`. This runbook says, for each way a start goes wrong, what is wrong and where, and what
fixes it.

- **A launch refused** is answered at once with one cause of a fixed list (section 5.3), and with
  nothing of AWS's text. Some causes are rules working as they should, and only
  `capacity_unavailable` and `busy` say that something outside the rules is short.
- **A start that fails** is a host that stays `launching`. A host that is not `ready` within
  `ready_timeout`, 10 minutes by default (the configuration's `hosts` table,
  `ready_timeout_minutes`), is ended by the sweeper and counted as a failed start. `rhi host up`
  waits a fixed 10 minutes from its launch, whatever the setting, then stops waiting and says that
  the platform ends the host: with a setting other than 10, the command's wait and the sweeper's
  timeout are not the same moment. Nothing is left for anyone to clean up, and the cleanup is
  automatic, over the sweeper's next runs, a minute apart: the run that counts the failed start
  marks the host `ending`; the runs after it terminate the instance, then delete the row and give
  back the counts once the instance is shutting down. `rhi host ls` lists the host `ending` until
  then, a few minutes.
- **A new image that fails its build or its test,** on a stage that runs, leaves the launch
  template on the image it had, so hosts go on starting from the previous image (section 4.2). On
  the execution that unparks there is no previous image: parking removed the image and the launch
  template, and no host starts until an image has passed its build and its test (Check 4).

**Who acts, with which credentials.** The instructor reads what the students and the dashboard show,
and runs `rhi_admin host ls` and `rhi_admin host check` with their own AWS credentials, as for
sessions. Every `aws` step is the owner's, with the owner's own credentials: the quota, EC2's
offerings and instances, Systems Manager's record of the agent and of the enrolment command, the
instance's console output, and the functions' logs.

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of the
repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A change to the
configuration in SSM is an edit of your configuration file, kept outside the working tree, followed
by the configuration step of `setup/owner-setup.sh`. A step that reads the account is the `aws`
command you run with your own credentials, in the region of the endpoint; it is tested only by
walking through the runbook. A name the account gives is a placeholder: `<instance-id>` is the
instance of the host that failed, `<command-id>` the enrolment command sent to it, `<pipeline>` the
pipeline. Each step says which command prints it.

**No step connects to a host or runs a command on one.** What happened to a host is read from the
rows, EC2, Systems Manager's record of the enrolment command, the instance's console output, and the
logs of the three functions, each in a log group of a fixed name: the hosts API's, `/rhi/hosts/api`
(in `src/rhi/hosts/api.py`), which says what it launched; the sweeper's, `/rhi/hosts/sweeper` (in
`src/rhi/hosts/sweeper.py`), which says what each run ended and why; and the host issuer's,
`/rhi/hosts/issuer` (in `src/rhi/hosts/issuer.py`), with one line for each enrolment attempt and
its outcome. The lines and the outputs hold students' aliases, hosts' addresses and AWS's own text:
read them in your terminal, and paste them nowhere. A host that is `ready` and that the student
cannot reach is not this runbook: it is a fault of the access path.

The admin CLI is run from the repository's root. The code blocks call it `rhi_admin`; define that
name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

- **A student's `rhi host up` names a cause** in place of a host: one of the causes of the table
  below.
- **A student's host stays `launching`,** and `rhi host up` stops waiting after its 10 minutes.
- **The Hosts dashboard in Grafana** shows it, after a class or while one runs (section 8.6):
  - the panel "Launches and refusals, dashboard's range": refusals by cause beside the launches,
    by cause only and with no size;
  - the panel "Failures, dashboard's range": failed starts by size, and the host issuer's enrolment
    attempts by outcome (`rhi_hosts_enrolment_attempts_total`). Every outcome is a failed attempt
    except `enrolled`, `not_launching` (the host was no longer `launching`, so no attempt was
    made) and `instance_refused` (EC2 does not show the instance running with the row's launch
    ID): the three of `NOT_FAILED` in `services/common/rhi_common/host_metrics.py`, which the
    metric of failed enrolment attempts leaves out;
  - the panel "Launch to ready": starts that take far longer than the estimated 30 to 50 seconds.
- **An execution of the pipeline failed in the hosts stack,** on a change to the image's files.

| What the student or the dashboard shows | What is wrong, and where | Fix |
| --- | --- | --- |
| `capacity_unavailable` | Capacity (sections 5.4 and 8.6): AWS has no instance of that size in any zone of the private subnets, or the account's quota is reached. The quota can refuse below its figure: instances that have just been terminated count against it for a while | Check 2, then Act 1 |
| A host that stays `launching`, then a failed start | Enrolment (sections 4.3, 5.1 and 5.2): the instance did not boot, its agent did not register, or the enrolment command did not give two lines of the expected shapes | Check 3, then Act 2 |
| Enrolment attempts `send_refused`, then `enrolled`, and the host `ready` | The first commands were sent before the agent had registered | None: the next attempt sends again |
| A failed execution of the pipeline, in the hosts stack | The image (section 4.2): its build or its test failed. On a stage that runs, hosts start from the previous image; on an unpark, no host starts | Check 4, then Act 3 |
| `hosts_closed`, `class_limit`, `host_limit`, `lifetime_limit`, `name_taken` | A rule, not a fault | Check 1: what the instructor tells the student |
| `invalid_key`, `request_refused` | The student's key, or the launch's arguments | Check 1: what the instructor tells the student |
| `busy`, after `rhi host up` has stopped repeating it | A throttled or unanswered call, the limit of launches a minute, or a seat still draining | Check 1: `rhi host ls`, then a new launch |

## Check

1. **What the students' causes say.** Read the hosts, the vCPUs in use against the cap, the seats
   and the setting of launches:

   ```sh
   rhi_admin host ls
   ```

   Then, for each cause, what it is and what the instructor tells the student:

   | Cause | What it is | What the instructor tells the student |
   | --- | --- | --- |
   | `hosts_closed` | Launches are closed, or open to the `canary` only (`launches:` in the output above) | Launches are closed for now: wait until they are opened |
   | `class_limit`, the vCPUs | The class's vCPUs are at the cap: `vCPUs in use:` at the cap, or within the size's vCPUs of it | The class's hosts use every vCPU it may: wait until other hosts end, or end a host of your own, or launch a smaller size |
   | `class_limit`, the seats | A student's first launch found no free seat: `seats:` shows every seat of the configuration's `seats`, 48 by default, held or draining. A seat stays its student's with no host running (section 6.5), so other students ending hosts frees none | Ending hosts does not help: the student tells the instructor. A draining seat is freed by the sweeper once it has been seen empty twice, `seat_drain_minutes` apart, then the student launches again. With every seat held by students on the roster, the class has outgrown the seats: the owner raises `seats` in the configuration's `hosts` table, as Act 1 changes `family` |
   | `host_limit` | The student is at their maximum of hosts of that size | Remove a host of that size with `rhi host rm`, or launch another size |
   | `lifetime_limit` | The length asked for is under the shortest, 10 minutes by default, or past eight hours after the launch | Ask for a length between the shortest and eight hours, with `--for` |
   | `name_taken` | The student already has a host of that name, from another launch | Choose another name with `--name`, or leave it out for the first free one |
   | `invalid_key` | The key `rhi host up` sends is missing or not valid (revoked, expired, never issued), or a key that does not open launches, such as a host's own inference key | Run `rhi host up` from your own machine, after `rhi login` for a new key |
   | `request_refused` | A malformed launch: a size that is not `small`, `medium`, `large` or `xlarge`, a name that is not 1 to 63 lower-case letters, digits and hyphens beginning and ending with a letter or a digit, or a length the API does not take | Correct the command's `--size`, `--name` or `--for`, as `rhi host up --help` gives them |
   | `busy` | A call to EC2 throttled or left unanswered, the student's limit of launches a minute, or, for a student enrolled again, their old seat still draining (section 6.5) | See below: first `rhi host ls`, then a new launch only if no host of the last one is listed |

   **`busy`.** `rhi host up` repeats a launch answered `busy` by itself, every ten seconds, with
   the same launch ID, for its 10 minutes: those repeats charge nothing twice (section 5.4). A
   student sees `busy` only once the command has stopped, in its line that the launch was not
   accepted within 10 minutes. Running `rhi host up` again is a new launch, with a new launch ID:
   it does not repeat the first, and could start a second host beside one the first started. So
   the student first runs `rhi host ls`. A host listed `launching` or `ready` with the name asked
   for is the first launch's: they wait for it or use it, or remove it with `rhi host rm`. Only
   with no such host listed do they launch again.

   None of the rules is a fault, and none needs the owner. A `busy` that every student meets
   for many minutes is the hosts API's or EC2's: read the hosts API's log for its launches, and the
   runbook [the sweeper is not running](sweeper-not-running.md) if launches that were left
   unanswered stay charged.

   ```sh
   aws logs tail /rhi/hosts/api --since 30m --filter-pattern '"launch"'
   ```

2. **Capacity: the quota and the offerings,** with the owner's credentials. The hosts' four sizes
   run under the quota "Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances", counted
   in vCPUs. Its value:

   ```sh
   aws service-quotas list-service-quotas --service-code ec2 \
       --query "Quotas[?QuotaName=='Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances'].[QuotaCode,Value]" \
       --output text
   ```

   Its usage, the most vCPUs in use at once in each five minutes of the last three hours:

   ```sh
   aws cloudwatch get-metric-statistics --namespace AWS/Usage --metric-name ResourceCount \
       --dimensions Name=Service,Value=EC2 Name=Type,Value=Resource Name=Resource,Value=vCPU \
         Name=Class,Value=Standard/OnDemand \
       --start-time "$(date -u -d '3 hours ago' +%FT%TZ)" --end-time "$(date -u +%FT%TZ)" \
       --period 300 --statistics Maximum \
       --query 'sort_by(Datapoints,&Timestamp)[].[Timestamp,Maximum]' --output text
   ```

   A usage at the value, or within a host's vCPUs of it, is the quota (Act 1, the headroom). A usage
   well under it at the refusal can still be the quota: instances terminated in the minutes before
   still counted, as when a class launches and removes hosts quickly.

   Then the offerings: the zone of each private subnet of the endpoint's VPC, then the four types of
   the family in those zones. The types below are of the default family, `m7i-flex`; with the
   family set to `m7i`, write `m7i` in their place:

   ```sh
   aws ec2 describe-subnets --filters 'Name=tag:Name,Values=Rhi/Network/Network/Vpc/PrivateSubnet*' \
       --query 'Subnets[].AvailabilityZone' --output text
   aws ec2 describe-instance-type-offerings --location-type availability-zone \
       --filters Name=location,Values=<zones> \
         Name=instance-type,Values=m7i-flex.large,m7i-flex.xlarge,m7i-flex.2xlarge,m7i-flex.4xlarge \
       --query 'InstanceTypeOfferings[].[Location,InstanceType]' --output text
   ```

   `<zones>` is the first command's zones, separated by commas. Each zone should list each type. A
   type a zone does not offer is never launched there. A type offered in every zone and still
   refused is one of two, which the answer `capacity_unavailable` does not tell apart: the quota,
   which can refuse below its figure as above, or no instance of that type in those zones at that
   moment, which no command shows ahead. Keep both in mind for Act 1.

   The dashboard's panel "Launches and refusals, dashboard's range" counts the refusals by cause
   only: it shows how many `capacity_unavailable` there were and over which time, not of which
   size. The size refused is the one the student asked for, `--size` in their `rhi host up`
   command, `small` when left out: ask the students which sizes they launched.

3. **Enrolment, told apart without connecting to the host,** with the owner's credentials. Read
   the steps in order: each tells one cause from the next.

   - **The host and its instance.** The sweeper's log has one line for each host it ended, with the
     alias, the host's name, the size, the instance's ID where the row named one, and the reason:
     `ready_timeout` is a failed start. The lines of the last hour:

     ```sh
     aws logs tail /rhi/hosts/sweeper --since 1h --filter-pattern '"sweeper_act" "ready_timeout"'
     ```

     Each line is the runtime's prefix, then a JSON object: `"instance_id"` in it is
     `<instance-id>` below. A failed start with no instance ID is a launch whose instance never
     came: it is capacity or `busy`, not enrolment.

   - **The host issuer's attempts.** One line for each attempt, with its `"outcome"`, and for an
     error its class only:

     ```sh
     aws logs tail /rhi/hosts/issuer --since 1h --filter-pattern '"enrolment" "<instance-id>"'
     ```

     The outcomes are the fixed list of `rhi_issuer.host_enrol.Outcome`
     (`services/issuer/rhi_issuer/host_enrol.py`), and the dashboard's panel "Failures, dashboard's
     range" counts the same attempts by outcome. The ones a failed start shows:

     | Outcome | What it says |
     | --- | --- |
     | `send_refused` | Run Command refused the command: the agent had not registered |
     | `undeliverable`, `delivery_timed_out` | The command was not delivered to the agent |
     | `execution_timed_out`, `script_failed` | The enrolment script ran and did not end, or failed |
     | `malformed` | The script ended and printed something other than the two lines |
     | `no_result` | The result was not there within the attempt's wait: the next attempt reads it |
     | `instance_refused` | EC2 does not show the instance running with the row's launch ID; the metric does not count it as a failed attempt |
     | `send_failed`, `other` | A call that failed, throttled or in error: the line names the error's class |
     | `not_on_roster`, `generation_moved` | The student left the roster or revoked their keys: the host is ended on purpose |

   - **What is kept after the host has ended, and what is not.** The issuer's lines above and
     Run Command's record below are kept after the instance is terminated. Systems Manager's list
     of agents and the console output are not to be relied on then: Systems Manager lists no
     stopped or terminated instance, whether its agent had registered or not, and EC2 may keep no
     console output of a terminated instance. So read those two while a host is still
     `launching`: for a start that fails again and again, the next launch, its instance's ID taken
     from the issuer's lines of the last minutes (`--filter-pattern '"enrolment"'`, by the
     student's alias and the host's name). For a host already ended, an empty answer from either
     is inconclusive: judge from the issuer's outcomes and Run Command's record, and look again on
     the next affected launch before deciding that the image is at fault.

   - **Systems Manager lists the instance's agent, or does not,** read while the host is
     `launching`. One line when the agent has registered, with its ping status and its version;
     nothing when it has not registered yet, or no longer runs:

     ```sh
     aws ssm describe-instance-information --filters Key=InstanceIds,Values=<instance-id> \
         --query 'InstanceInformationList[].[InstanceId,PingStatus,AgentVersion]' --output text
     ```

   - **The enrolment command, as Run Command records it for that instance.** Every command sent to
     it, with its document, its status and its status details:

     ```sh
     aws ssm list-command-invocations --instance-id <instance-id> \
         --query 'CommandInvocations[].[CommandId,DocumentName,Status,StatusDetails,RequestedDateTime]' \
         --output text
     ```

     No line: no command reached Run Command's record, as when every send was refused. For the
     latest line of the document `rhi-host-enrol`, its `CommandId` is `<command-id>`, and its output:

     ```sh
     aws ssm get-command-invocation --command-id <command-id> --instance-id <instance-id> \
         --query '[Status,StatusDetails,ResponseCode,StandardOutputContent]' --output text
     ```

     A command that ended `Success` with an output of exactly two lines, 64 hexadecimal characters
     then `ssh-ed25519` and a key, is what the issuer accepts. Anything else is not: a status of
     `Failed` with a response code above zero, an output with more or fewer lines, or lines of
     other shapes. The output's first line is a hash and its second a public key, neither a
     secret: still, paste them nowhere. Run Command keeps its record of a command for 30 days.

   - **The instance's console output shows that the boot reached its end, or not,** read while
     the host is `launching`, a few minutes after its launch:

     ```sh
     aws ec2 get-console-output --instance-id <instance-id> --latest --output text
     ```

     A boot that reached its end ends with cloud-init's line that it finished, then the login
     prompt. An output that stops before that is a boot that did not reach its end. No output at
     all proves nothing: EC2 may have none yet in the first minutes of a boot, and may keep none of
     a terminated instance. Read it again a few minutes later, or on the next affected launch.

   What the steps say together:

   | What the steps show | Cause | Act |
   | --- | --- | --- |
   | The console output, read while the host is `launching`, stops before the end of the boot | The image does not boot | Act 2: the image |
   | The boot ended, Systems Manager lists no agent while the host is still `launching` near its timeout, the attempts are all `send_refused` | The agent never registers: a fault of the image | Act 2: the image |
   | The host has already ended: Systems Manager lists nothing and the console output is empty | Inconclusive: neither is kept after the end | Judge from the issuer's outcomes and Run Command's record, as the rows below; confirm on the next affected launch, while it is `launching`, before Act 2 |
   | The agent is listed, the command ended `Failed`, or `Success` with an output of other shapes; the attempts `script_failed` or `malformed` | The enrolment script fails or prints something else: a fault of the image | Act 2: the image |
   | A few attempts `send_refused`, then the agent listed and later attempts `no_result` or `enrolled` | The command was sent too early | None: the next attempt retries |
   | Attempts `send_failed` or `other` only | The issuer's calls failed | Act 2: the issuer |
   | `instance_refused`, and the console output ends with the host powering off | The instance stopped before it was enrolled | Act 2: the issuer |

4. **The image,** after a failed execution of the pipeline. Its build and its test run as a
   resource of the hosts stack, which deploys last (section 4.2): a build or a test that fails,
   fails the execution after the endpoint's stacks have changed, and the stage's verification does
   not run for it. The execution's statuses and its failure report are read as the runbook
   [a bad deployment](bad-deployment.md) says, in its Check: the failed action is the hosts stack's
   `Deploy`, and the failed resource is the image. The image's build and test logs are in the log
   group `/rhi/hosts/image` (in `src/rhi/hosts/image_roles.py`): `install.sh` in the build
   instance's steps, `test.sh` in the test instance's.

   ```sh
   aws logs tail /rhi/hosts/image --since 3h
   ```

   What hosts start from then depends on the execution:

   - **A replacement build, on a stage that runs.** The launch template keeps the image it had, so
     hosts still start, from the previous image. A host that will not start after such an
     execution is not the new image's: read Check 3.
   - **The execution that unparks.** Parking removed the image and the launch template (section
     8.5), so there is no previous image to fall back on: the hosts stack rolls back to what it
     was parked, and no host can start until an execution builds and tests an image that passes.
     Launches stay closed meanwhile, as the runbook [park and unpark](park-and-unpark.md) left
     them, and are not opened until that execution has succeeded.

## Act

1. **Capacity.** One of three, from Check 2:

   - **Wait for the `Retry-After`.** The answer `capacity_unavailable` carries one, 60 seconds:
     the student runs the same command again after it. A zone short of the type now may have one in
     minutes, and nothing is charged meanwhile.
   - **Ask for headroom on the quota,** when the usage is at the value or the refusals came while
     hosts were being removed quickly. The request and its check are those of the runbook
     [owner setup](owner-setup.md), "Hosts step 1": the class cap, plus what else runs under the
     quota, plus the headroom the refusals showed, and no higher than needed, since the quota is
     the bound on number of the trust boundary (section 8.4).

     ```sh
     aws service-quotas request-service-quota-increase --service-code ec2 \
         --quota-code <quota-code> --desired-value <vCPUs>
     ```

     `<quota-code>` is the first column of the quota's line in Check 2. A request can take days.

   - **Move the family to `m7i`,** when the flex family has no capacity in the zones (section 13).
     It is 5% dearer at the same sizes. First run Check 2's offerings with the four `m7i` types. The
     family is the setting `family` of the configuration's `hosts` table: set it in your
     configuration file, kept outside the working tree,

     ```toml
     [hosts]
     family = "m7i"
     ```

     then validate the file and write it to SSM:

     ```sh
     setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
     ```

     An edit of SSM changes no commit, so nothing deploys it by itself. With no session active,
     start an execution with **Release change** on the pipeline's page in the CodePipeline
     console, or from the CLI, where the first command prints the pipeline's name, `<pipeline>`:

     ```sh
     aws codepipeline list-pipelines --query 'pipelines[].name' --output text
     aws codepipeline start-pipeline-execution --name <pipeline> --query pipelineExecutionId --output text
     ```

     The deployment applies the family to the hosts API's launches. It replaces no host: a running
     host keeps its type until its end. Setting `family = "m7i-flex"` back is the same edit.

2. **Enrolment.** From the table of Check 3:

   - **A fault of the image** (a boot that does not end, an agent that never registers, an
     enrolment script that prints something else) is fixed by a pull request that changes the
     image's files, under `services/hosts/image/` (section 4.2): the agent's pin, the enrolment
     script `rhi_host_enrol.py`, `install.sh` or the image's test `test.sh`, which should have
     caught it. Its merge builds and tests a new image, and hosts start from it once it has passed.
     A pull request that changes the image changes nothing else. Until then every start fails the
     same way: close launches, as the runbook [close and drain every host](hosts-close-and-drain.md)
     does, and tell the class.
   - **A command sent too early** is retried by the next attempt: the hosts API asks for one at
     most every five seconds while the student waits, and the sweeper at each of its runs. Nothing
     to do.
   - **The issuer's calls failing**, or an instance that stops before it is enrolled, again and
     again, is a fault of this repository's functions, not of the image: file it as an issue, with
     the outcome and the error's class from the issuer's log, never AWS's text. A sweeper that does
     not ask for attempts is the runbook [the sweeper is not running](sweeper-not-running.md).

   A failed start leaves nothing for anyone to end: the cleanup is automatic, over the sweeper's
   next runs. The run that counts the failed start marks the host `ending`; the runs after it, a
   minute apart, terminate the instance, then delete the row and give back the student's count and
   the class's vCPUs once the instance is shutting down. The student waits until `rhi host ls` no
   longer lists the host, a few minutes, then launches again: before that, the same name is still
   taken and the count still charged.

3. **The image.** A failed build or test is the runbook [a bad deployment](bad-deployment.md), its
   Act: fix forward with a pull request that changes the image's files, or revert the change. The
   endpoint's stacks of that execution are deployed and unverified until the next execution
   passes. On a stage that runs, hosts start from the previous image meanwhile, so the class can go
   on. After an unpark, no host starts until that next execution has built and tested an image
   that passes: launches stay closed until then, and the canary's are opened as the runbook
   [park and unpark](park-and-unpark.md) does in its Verify.

## Verify

1. **Launches give hosts again.** On the Hosts dashboard, the panel "Launches and refusals,
   dashboard's range" shows launches and no new refusal of the cause that was fixed, and the panel
   "Failures, dashboard's range" no new failed start; the panel "Launch to ready" shows starts
   within the estimate. A student's `rhi host up` prints that the host is ready.

2. **The rows and the hosts agree.**

   ```sh
   rhi_admin host ls
   ```

   The student's new host is listed `ready`. Then the comparison, which changes nothing:

   ```sh
   rhi_admin host check
   ```

   `No difference: the rows, the counts, the seats, the keys and the instances agree.` A difference
   that a second check, a few minutes later, still prints is the runbook
   [the sweeper is not running](sweeper-not-running.md).

3. **After a quota request,** the value is the one asked for: Check 2's first command. **After a
   move of the family,** Check 2's offerings list the `m7i` types in every zone, and the execution
   that applied it ended with every action `Succeeded`, as the runbook
   [park and unpark](park-and-unpark.md) reads an execution's actions in its Verify, step 1.

4. **After an image fix,** the execution of its merge ended with every action `Succeeded`, the
   hosts stack's included, and the commit's `verify/<stage>` status is a success, as the runbook
   [a bad deployment](bad-deployment.md) reads it in its Verify.

Walked through on the deployed system: not yet.
