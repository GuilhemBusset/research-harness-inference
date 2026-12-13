# Park and unpark

`parked` is how the whole endpoint is switched off (system design, sections 5.6 and 11.2). It is a
flag of the owner's configuration, and a deployment through the pipeline applies it: parked, the
stage drops what costs money at idle, about 170 dollars a month, and keeps its data and the
pipeline, which then cost a few dollars a month. Unparked, the same deployment brings everything
back. While the endpoint is parked nothing answers students, and they use their own subscriptions.

Parking is not how a class ends: that is the stop of its session. A session (runbook
[a session booked, changed and stopped](sessions.md)) is a record that says when a pool serves
students and with how many instances; booking or stopping one removes nothing and deploys nothing.
The sessions are records in the pool-state table, and parking keeps the table. A session cannot be
booked or stopped while the endpoint is parked, since no pool is deployed, and a deployment that
parks waits while one is active (Check, step 2).

**What parking removes.** The public load balancer with its certificate, its HTTPS listener, its
alias record and its web ACL; the NAT gateway, so the private subnets have no way out; the internal
load balancer; the three Fargate services (the gateway, the key issuer and Grafana); each pool's
group, its lifecycle hooks and its release; the scaler and its schedule; the fleet's
alarms; and, beside the pipeline, the weekly GPU canary job and its schedule. A pool has no
instance outside a session, so the groups are empty when they go.

**What parking keeps.** Every table, with what it holds: the roster, the keys, the usage rows, the
pools' sessions and the scaler's records, the heartbeats. The model bucket, the bucket of the load
balancers' access logs, the Prometheus workspace, and the log groups with fixed names (`/rhi/gateway`,
`/rhi/scaler`, `/rhi/issuer`, `/rhi/pools/<pool>`, the web ACL's): every record and sample there still
expires 90 days after it was written. The VPC, its subnets, its security groups and its S3 endpoint;
each pool's instance role and secret; the admin's sign-in; the alerts topic, the cost budget and
Cost Anomaly Detection. The pipeline, with its reporter, its spike jobs and the image promotion job.
The canary's key in the secret `rhi/canary-key`, which the admin CLI wrote and no stack holds.

So a key issued before parking is still valid after unparking: parking deletes no key, and a key
stops working only when it is revoked or when it expires at the course end (section 6.4). The admin
CLI works while the endpoint is parked, since its tables are there.

**Agent hosts** (agent hosts design, section 8.5). Parking keeps the hosts table, with its class
record, and the seats, the security groups students' hosts are launched in. It keeps nothing that
acts: the three functions (the hosts API, the sweeper and the host issuer) go, with the sweeper's
schedule, the hosts' alarms, the listener rule of the hosts API, the enrolment document, the
launch template and the image. Nothing can launch a host in a parked stage, and nothing could end
one: **so a stage is parked only when it holds no host** (Check, step 1). While parked,
`rhi_admin host ls` reads the table, which is kept, and lists no host; a command that needs the
sweeper (`host rm`, `host close`, `host open`) is refused with a line that says the hosts stack
holds no sweeper, having written nothing. Launches stay as the class record holds them: closed,
after Check, step 1.

**What does not work while parked.** `rhi login`, `rhi status`, `rhi wait` and every request: the
endpoint's address no longer resolves. Grafana, which is a Fargate service. The image promotion
job, which refuses a pool that has no group (`no-group`). And the verification: every execution of
the pipeline, a merge to `main` included, deploys the parked stage and runs no test, so what a merge
changes in the endpoint is first tested by the execution that unparks.

**What this runbook rests on.** The deployment hold: a step before each stage's deployment that
waits while a session is active on any pool (section 8.2, step 5). An execution that parks during
a class waits for the session's end. It is a check before the deployment, not a pause of one: a
deployment that has passed it runs to its end, so book no session until the execution has ended
(Check, step 2). On a deployment that parks, the same hold also waits while the hosts table holds a
host row (Act, step 1).

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A change to the
configuration in SSM is an edit of your configuration file, kept outside the working tree, followed
by the configuration step of `setup/owner-setup.sh`. Anything else (the AWS console, GitHub, `aws`,
`gh`, `git`) is written out in full and is tested only by walking through the runbook.

`OWNER/REPOSITORY` below stands for this repository on GitHub, `<pipeline>` for the pipeline's
name and `<execution>` for the ID of an execution of it. The admin CLI is run from the repository's
root, with your own AWS credentials; define its name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

- **Park between cohorts:** once the course has ended and the runbook [course end](course-end.md)
  has been followed, or for any break of weeks.
- **Park between sessions** only when you accept a deployment to unpark before each class (section
  11.2). An unpark is a whole pipeline execution and a new certificate validated through the
  hosted zone, and the session is booked only after it, hours ahead of the class: start the unpark
  the day before the class, not shortly before. The deployment starts no instance; its
  verification books one for its tests (Verify, step 3).
- **Unpark** before the next session or the next cohort, with that much time ahead.

## Check

1. **Before parking only: no host runs.** Close launches and end every host, as the runbook
   [close and drain every host](hosts-close-and-drain.md) does (its Act, then its Verify):

   ```sh
   rhi_admin host close --now
   ```

   It prints `Launches are closed.`, then the cutoff, then that the sweeper has run or runs within
   a minute. A `Refused:` line is that runbook's, not this one's: follow it there. Within about two
   minutes, the hosts are gone:

   ```sh
   rhi_admin host ls
   ```

   It lists no host, and reads `vCPUs in use: 0` and `launches: closed`. A host still listed as
   `ending` is being ended: read again a minute later. So a stage is parked only when it holds no
   host. Launches stay closed from here on, through the park and the unpark, until Verify, step 7
   opens them again.

2. **No session is booked or active.** A deployment that parks removes the gateway and the pools
   under a class. Read the sessions:

   ```sh
   rhi_admin session status
   ```

   Before parking, every pool must read `none`: stop a session that is still booked or active
   (runbook [a session booked, changed and stopped](sessions.md)). An execution started while a
   session is active waits before the stage's deployment until the session has ended, and one that
   has passed that check parks under a session booked after it: book none until the execution has
   ended (Verify). Before unparking, a parked stage has no pool deployed, and the command prints
   no pool's line.

3. **No execution of the pipeline is in progress,** on the pipeline's page in the CodePipeline
   console. The pipeline runs its executions one after the other: an execution in progress deploys
   before yours, and a merge of it may change what yours deploys. Let it end first.

4. **Before unparking only:**

   - **The course end is still ahead, or this is a new cohort.** Every key, the canary's too,
     expires at the course end. Unparking for the cohort that was parked keeps its keys, the
     canary's included. Unparking for a new cohort needs its `course_end` and a new key for the
     canary before the execution starts (Act, step 2): the verification of the unpark reads the
     canary's key, and the old one expired with the old course.

   - **The GPU quota covers each pool's `max_instances` plus one** (runbook
     [a session booked, changed and stopped](sessions.md), Check, step 1). The unpark's
     verification may book one coursework instance, and the first session after it books its own.
   - **A machine image change waits for the unpark.** The promotion job refuses a parked pool;
     promote the image after the unpark (runbook
     [machine image and engine upgrade](image-and-engine-upgrade.md)).

## Act

1. **To park,** set the flag in your configuration file, kept outside the working tree:

   ```toml
   parked = true
   ```

   then validate the file and write it to SSM:

   ```sh
   setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
   ```

   An edit of SSM changes no commit, so nothing starts on its own: start an execution with
   **Release change** on the pipeline's page in the CodePipeline console. Note the execution's ID:
   it is the first row of the pipeline's execution history, with the trigger
   `StartPipelineExecution` and your identity:

   ```sh
   aws codepipeline list-pipeline-executions --pipeline-name <pipeline> --max-items 5 \
       --query 'pipelineExecutionSummaries[].[pipelineExecutionId,status,startTime,trigger.triggerType]' \
       --output text
   ```

   **The pipeline's self-update.** The flag also changes the pipeline itself (the weekly canary
   goes, and the verification no longer runs tests), so the execution's self-update (the stage
   `UpdatePipeline`, its action `SelfMutate`) updates the pipeline. The execution you started then
   ends there, cancelled, without reaching the stage `Rhi`, and the pipeline starts the next
   execution by itself, from the latest commit of `main`: it synthesizes from SSM again, finds the
   pipeline already in its new shape, and runs through. Run the command above again: that
   execution is the newer row, which you did not start. Read its actions (Verify, step 1).
   `<execution>` below is the execution whose actions of the stage `Rhi` ran: the one the pipeline
   started, or the one you started when its self-update changed nothing.

   **A newer merge.** The pipeline runs in superseded mode: a newer merge can supersede an
   execution waiting between stages, the one you started with **Release change** included, which
   then ends `Superseded` in the history above without reaching the stage `Rhi`. The newer
   execution synthesizes from SSM again, so it deploys its own commit and the configuration SSM
   holds, the flag included: it is then `<execution>`, and you need not start another.

   The stage's stacks deploy in the order parking needs (`src/rhi/stage.py`): the stacks that
   import from others drop their imports first, then the network stack removes the load balancer
   and the NAT gateway. The gateway's tasks drain before they stop, for up to 30 minutes (section
   8.5), so the execution can take that long and more.

   **The hold, while a host row exists** (`scripts/pipeline/deploy_hold.py`; agent hosts design,
   sections 8.2 and 8.5). On a deployment that parks, the hold waits while the hosts table holds a
   host row. It closes nothing itself: ending the hosts is Check, step 1. While it waits, the step
   `Hold` prints, at each read, about once a minute, the number of host rows it found, and nothing
   of a row: no name, no student. Its CodeBuild log, from the action's details, reads
   `deploy_hold: the hosts table holds 1 host row`, then
   `deploy_hold: a host row is left: the parking deployment waits`, and once the last row is gone
   `deploy_hold: the hosts table holds 0 host rows`, then that the deployment goes ahead.

   A parking deployment that still finds a host row at the hold's limit, CodeBuild's limit for one
   build, fails at the step `Hold`, before the stage's stacks change: the stage stays unparked,
   with everything it had. Verify, step 1 shows the action `Hold` `Failed`. The fix is Check,
   step 1 again: `rhi_admin host close --now`, then `rhi_admin host ls` until it lists no host;
   then start the deployment again as this step starts it, with **Release change**.

2. **To unpark,** set the flag back, or remove its line, which reads `false`:

   ```toml
   parked = false
   ```

   For a new cohort, set its course end in the same edit (the date below is the example's):

   ```toml
   course_end = 2099-12-31
   ```

   and write it to SSM the same way:

   ```sh
   setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
   ```

   **For a new cohort, give the canary a new key now,** before any execution: the command reads
   the course end from SSM, so the key it writes expires at the new one, and the verification of
   the unpark reads it. It works while the stage is parked, since its tables are there:

   ```sh
   rhi_admin canary
   ```

   The new cohort joins the roster as runbook [owner setup](owner-setup.md), step 9, says, before
   or after the unpark.

   Then start an execution with **Release change**, and find `<execution>` as in step 1: the
   pipeline updates itself again, since the weekly canary and the verification's tests come back,
   so the execution you started ends at the self-update and the pipeline starts the next execution
   by itself. That newer row of the history, which you did not start, is the execution whose
   actions of the stage `Rhi` ran (Verify, step 1), and so `<execution>`. As in
   step 1, a newer merge can also supersede the execution you started while it waits between
   stages: the newer one deploys its commit and the configuration SSM holds, and is then
   `<execution>`.

   **No approval.** Unparking adds back the roles, policies and security group rules that parking
   removed. The pipeline holds no approval (system design, section 8.4, control 6), so the
   execution deploys them without waiting for you: they are the ones the stage's code declares,
   which the examiner and `tests/policy/` held when that code merged, under the bounded
   bootstrap's boundary.

   The deployment creates the load balancers, the certificate (validated through the hosted
   zone), the NAT gateway, the services, the scaler and each pool's group, at zero instances: a
   pool has none until a session is booked on it.

   **Unparking builds the hosts' image again** (agent hosts design, sections 4.2 and 8.5): parking
   removed it, and the hosts stack, which deploys last, waits for its build and its test. That
   deployment takes an estimated 20 to 60 minutes longer. A build or a test that fails, fails the
   execution after the endpoint's other stacks have changed, and here there is no previous image
   to fall back on: parking removed it with the launch template, so no host can start until an
   execution builds and tests an image that passes. Launches stay closed until then, and Verify,
   steps 6 and 7 wait for it. The execution and the image's logs are read as the runbook
   [hosts will not start](hosts-will-not-start.md), Check, step 4 says. The deployment also brings back
   the hosts' three functions, the sweeper's schedule, the alarms, the listener rule, the enrolment
   document and the launch template; launches stay closed, as the class record kept them.

   **One alarm notification, expected.** The hosts' alarm `SweeperRunCompleted` treats missing data
   as a breach, and the unpark creates it before the sweeper has completed a run: it goes to `ALARM`
   once, sends one notification to the admin address, and returns to `OK` at the sweeper's first
   completed runs, within a few minutes. That notification needs nothing; one that stays in `ALARM`
   past those minutes is the runbook [the sweeper is not running](sweeper-not-running.md).

## Verify

1. **The execution ended.** Read every action of `<execution>`, with its status, the latest attempt
   first:

   ```sh
   aws codepipeline list-action-executions --pipeline-name <pipeline> \
       --filter pipelineExecutionId=<execution> \
       --query 'actionExecutionDetails[].[stageName,actionName,status,startTime]' --output text
   ```

   Every action reads `Succeeded`, `Verify` included. A failed action is the runbook
   [a bad deployment](bad-deployment.md): an SSM edit is reverted by the same configuration step.

2. **After parking, nothing answers and the data is there.** The verification ran no test: the
   commit at the head of `main` carries a `verify/<stage>` status whose description reads "No test
   ran: the system is parked and has no endpoint. The deployment is not verified." A status names a
   commit, not an execution, so read it beside step 1:

   ```sh
   gh api repos/OWNER/REPOSITORY/commits/main/statuses \
       --jq '.[] | "\(.created_at) \(.context) \(.state) \(.description)"'
   ```

   No pool has a group any more (an empty list), and the stage's NAT gateway is gone (no line reads
   `available`):

   ```sh
   aws autoscaling describe-auto-scaling-groups --filters Name=tag-key,Values=rhi-pool \
       --query 'AutoScalingGroups[].AutoScalingGroupName'
   aws ec2 describe-nat-gateways --filter Name=tag:aws:cloudformation:stack-name,Values=Rhi-Network \
       --query 'NatGateways[].State' --output text
   ```

   The CLI no longer reaches the endpoint, and the roster is still there:

   ```sh
   rhi status
   rhi_admin roster list
   ```

   `rhi status` fails to reach the endpoint's address; `rhi_admin roster list` lists every entry
   as before.

3. **After unparking, the verification's tests ran and passed with the canary's key.** For the
   cohort that was parked, that key was issued before parking, so this also shows that such a key
   still works; for a new cohort, it is the key of Act, step 2. In the execution's detail page, in the stage the endpoint deploys
   from, open the details of the action Verify, which link to its CodeBuild log, and read the end of
   the log:

   - a line of pytest's summary that reports tests `passed` and none `failed` or `error`: the smoke
     tests ran against the endpoint with the canary's key, and passed;
   - the line `verify: no test was run:` followed by `listener-off` or `canary-missing`: the
     endpoint is not verified, even though Verify succeeded. For `canary-missing`, run
     `rhi_admin canary`, start another execution and read its log again; for `listener-off`, the
     configuration's `https_listener` is off;
   - a summary with tests `failed`: the verification failed. On a new cohort's unpark, first make
     sure the canary's key is the new one: run `rhi_admin canary`, start another execution and
     read its log again. If its tests fail too, the runbook [a bad deployment](bad-deployment.md)
     applies.

   The verification books one instance of the mock pool for its tests, and stops that session. It
   books the coursework pool as well only when the execution changed what only a GPU instance can
   test (section 8.2, step 6), which it reads from each GPU pool's release parameter. Parking
   removed each pool's release and the unpark writes it anew, which the decision reads as a
   change. The log says which it was. After `gpu-verification: the smoke tests run on coursework`,
   the tests ran on a booked coursework instance too, or were recorded as not run for lack of
   capacity. After `gpu-verification: the smoke tests run on no GPU pool`, this execution tested
   the mock pool only, and the coursework pool is first tested by the next weekly canary, or at
   its first session (step 5).

4. **A student's key still works.** For the cohort that was parked: with a key issued to your own
   roster entry before parking, the status of the pools is answered, which the gateway does only
   for a valid key:

   ```sh
   rhi status
   ```

   For a new cohort, whose keys are issued after the unpark, log in first with your own roster
   entry, which issues a key and keeps it for the CLI, then ask for the status with that key:

   ```sh
   rhi login
   rhi status
   ```

   It lists each pool with its state. A refusal reads `invalid_key` whatever its cause: the
   gateway never says whether a key expired, was revoked or was never issued. Parking deletes no
   key, so look for the cause elsewhere. If the course end has passed (Check, step 4), every key
   has expired. Otherwise the key may have been revoked. Log in again for a new key and ask for
   the status once more.

5. **The pools are back.** In Grafana, on the dashboard "Fleet and scaling", in each pool's row,
   the panel "Instances: requested, asked of AWS, waiting for capacity, starting, in service" has
   data again, zero for each until a session is booked on the pool: the scaler runs and reads the
   pool's group. At the pool's first session, the dashboard "Deployments and releases", panel
   "Release each instance serves: image digest and model revision", shows the release its
   instances serve.

6. **After unparking, the hosts' rows, counts, seats, keys and instances agree.** It changes
   nothing, and asks the sweeper for no run:

   ```sh
   rhi_admin host check
   ```

   It prints no difference: `No difference: the rows, the counts, the seats, the keys and the
   instances agree.` A difference that a second check, a few minutes later, still prints is the
   runbook [the sweeper is not running](sweeper-not-running.md). Then the hosts and the setting:

   ```sh
   rhi_admin host ls
   ```

   No host, `vCPUs in use: 0` against the cap, which reads again now that the sweeper is back, and
   `launches: closed` with the cutoff of Check, step 1.

7. **After unparking, reopen launches to the canary.** Launches stay closed until someone opens
   them, and this runbook opens them to the canary and the spikes' students only:

   ```sh
   rhi_admin host open --canary
   ```

   It prints `Launches are open to the canary only.` and the cutoff, which stays: no host of before
   the park comes back. Opening launches to the class is the instructor's, once phase H2 is done
   (agent hosts design, section 8.5), and is not a step of this runbook.

Walked through on the deployed system: 2026-11-28, a park and an unpark at night with no session booked, for the cohort that was parked: the flag written to SSM by a script that validates the configuration as the configuration step does, each Release change started from the CLI, and each first execution cancelled at the pipeline's self-update, then completed by a second Release change; Verify 1 to 4 as written, step 4 with a key issued before parking answered on the models route in place of `rhi status`; Verify 5's fleet panel on 2026-11-29, at the first coursework session after the unpark. The new-cohort branches of Check 3 (now Check 4) and Act 2, and the panel "Release each instance serves", were not walked. The hosts steps on 2026-12-13, a park and an unpark by day with no session booked: a test host that a spikes' student launched was left running in place of Check 1, so that the hold would find it; the step `Hold` read the hosts table 22 times, once a minute, each time finding one host row, its lines reaching the log only when the step ended (fixed by #1251); then Check 1's `rhi_admin host close --now` ended the host, its row was gone within two minutes, and the hold went ahead at its next read; the parked hosts stack kept only the table, the seats with their ingress rules and the log groups; each first execution ended at the self-update, and the pipeline started the next one by itself; the unpark built the image again, the hosts stack's deployment taking 21 minutes, and its verification booked and stopped the mock and coursework pools; Verify 1 to 4, 6 and 7 as written, step 4 with a spikes' student's key issued before the park, answered on the models route; the alarm `SweeperRunCompleted` went to `ALARM` once when the unpark created it, and back to `OK` three minutes later.
