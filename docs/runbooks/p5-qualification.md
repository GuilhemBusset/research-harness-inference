# Qualifying p5.4xlarge for coursework against one G7e

This runbook asks one question: can a `p5.4xlarge` serve coursework as one `g7e.2xlarge` does? A
`p5.4xlarge` has one H100 with 80 GiB, and the reference `g7e.2xlarge` has one 96 GiB GPU. The
answer would give a class a second source of GPUs (after issue #969). The runbook runs the pool's
pinned 8-bit build, Qwen3.8-27B FP8 at the revision of
`models/manifests/qwen--qwen3.8-27b-fp8.json`, on each type in turn, with the coursework pool's
request profile. Everything else stays the same in both runs.

**What it covers, and what it does not.**

- **Only this build.** A result for the FP8 build says nothing about the 4-bit build, about a
  different model (issue #1258) or about a larger class. Each of those is a trial of its own.
- **Serving, not procurement.** The paired trial runs On-Demand and is bounded. It tests the
  hardware. Whether a Capacity Block could cover a session is a separate, read-only question
  ("The Capacity Block question", in Check), and it is answered before anyone proposes a
  purchase.
- **Nothing is bought, and no default changes.** The runbook buys no block and adds no automatic
  fallback to another type. The coursework pool's configuration changes only for the length of a
  trial session, and Act, step 5 puts the saved configuration back. `config.example.toml` and the
  pool's committed defaults are not edited.

**What it rests on.** The coursework pool's group, `rhi-pool-coursework`
(`src/rhi/pools/group.py`), is an Auto Scaling group with a mixed instances policy. It has one
override per instance type in `instance_types`, all On-Demand, in the order listed. During a
trial its configuration lists one type, so the group is the **experimental group** until the
configuration is restored. The jobs are the spike projects `rhi-spike-engine_contract`,
`rhi-spike-s3_harness_task`, `rhi-spike-s3_second_session` and `rhi-spike-s5_capacity`
(`src/rhi/pipeline/spikes.py`). Each runs in a session the owner has booked, and none of them
changes the pool. How the S5 runs are written and read is in `docs/measurements/s5.md`,
"Running it" and "A paired qualification".

**How the steps are written.** A command of this repository (`rhi_admin`, or a script of the
repository) appears in a code block, and `tests/unit/test_runbooks.py` checks it. A change to the
configuration in SSM is an edit of your configuration file, kept outside the working tree,
followed by the configuration step of `setup/owner-setup.sh`. A step that needs the account is an
`aws` command you run with your own credentials, in the endpoint's region. Those steps, and the
`gh`, `git` and `jq` commands, are tested only by walking through the runbook.

A name or an ID the account gives appears below as a placeholder, never as the name itself:

| Placeholder | What it stands for | Where it comes from |
| --- | --- | --- |
| `OWNER/REPOSITORY` | This repository on GitHub | |
| `<sha>` | The commit at the head of `main` that both runs use | Check, step 2 |
| `<pipeline>`, `<execution>` | The pipeline, and one execution of it | Runbook [machine image and engine upgrade](image-and-engine-upgrade.md), introduction and Verify, step 1 |
| `<release-parameter>`, `<image-parameter>` | The pool's release and machine image parameters | The same runbook's placeholders |
| `<region>` | The endpoint's region | Your credentials' configuration |
| `<zone>` | A zone of the coursework pool's `zones` | Your configuration file |
| `<earliest>`, `<latest>` | The range of block start times to search, in UTC | The session you would cover |
| `<hours>` | A block's length in hours: whole days, so 24, 48 and so on | Check, step 8 |

The admin CLI is run from the repository's root, with your own AWS credentials. Define its name
once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

## When

- The owner wants to know whether `p5.4xlarge` can carry coursework on the FP8 build before
  counting it as a source of GPUs. The usual reason is that G7e capacity has been short (runbook
  [a session short of capacity](capacity-failure.md)).
- **Between classes only.** Each run is a session of its own on the coursework pool, which a class
  cannot use at the same time. Book a run only when no class session is booked for the run's
  hours plus the restoration, which takes one pipeline execution.
- Not while the stage is parked: a parked stage has no group (runbook
  [park and unpark](park-and-unpark.md)).

## Check

The preflight. Each step below that fails blocks the trial, and the comparison is recorded as
`inconclusive`, with the cause `preflight` and the step named (Verify, step 4). It is not
recorded as a failure of either type.

1. **No session is booked or active, and no pool's launches are suspended:**

   ```sh
   rhi_admin session status
   rhi_admin pool status
   ```

   The coursework pool reads `none`, and no pool reads `launch_suspended` `true`.

2. **The commit both runs use, and what restoration puts back.** Note the head of `main` as
   `<sha>`. Both runs post their statuses on this commit, so nothing may be merged to `main` until
   the second run has been recorded. A merge in between deploys other code under one of the runs:
   the settings would differ, and the comparison is `inconclusive`.

   ```sh
   git fetch origin
   git rev-parse origin/main
   ```

   Copy your configuration file, outside the working tree, to a file you name the previous
   configuration. Then write down the pool's release as it stands now:

   ```sh
   aws ssm get-parameter --name <release-parameter> --query Parameter.Value --output text \
       | jq -S '{engine_image, model_revision, engine_flags}'
   ```

   These three keys are the release the two runs must share. They are also what Verify, step 2
   compares after restoration.

3. **The fixed settings.** The pool's `model` and `revision` are the manifest's. The engine image
   is the digest the Dockerfile pins. Its `context_length`, `largest_output`, `kv_cache_bits`,
   `prefix_caching`, `step_budget_tokens`, parsers, `request_profile` and `reasoning_effort` are
   those of `config.example.toml` for the coursework pool. `cache_salt_scope` is left out, so each
   student has their own salt.

   ```sh
   jq -r '.repository, .revision' models/manifests/qwen--qwen3.8-27b-fp8.json
   grep '^FROM' services/engine/vllm/Dockerfile
   ```

   Neither run changes any of these. Only `instance_types`, `prices`, `zones` and `max_instances`
   differ from the previous configuration (Act, step 1).

4. **The P-family On-Demand quota.** On-Demand launches of `p5.4xlarge` count against the quota
   "Running On-Demand P instances", in vCPUs. That is a different quota from the G quota the
   coursework pool uses. One `p5.4xlarge` needs 16 vCPUs, on top of whatever else of the P family
   runs at the time:

   ```sh
   aws service-quotas list-service-quotas --service-code ec2 \
       --query "Quotas[?QuotaName=='Running On-Demand P instances'].[QuotaCode,Value]" --output text
   ```

   Below 16, ask for an increase (runbook [owner setup](owner-setup.md), step 1, shows the request
   and how to follow it) and wait for it before booking. This quota decides only whether an
   On-Demand launch may be asked for. It says nothing about whether AWS has the capacity, and
   nothing about Capacity Blocks (step 8).

5. **An eligible zone.** At least one of the coursework pool's `zones` must offer `p5.4xlarge`.
   The zones that do:

   ```sh
   aws ec2 describe-instance-type-offerings --location-type availability-zone \
       --filters Name=instance-type,Values=p5.4xlarge --query 'InstanceTypeOfferings[].Location' --output text
   ```

   For the trial, the pool lists only the zones it already has that also appear here. When none of
   its zones appears, the trial cannot run without a change to the network, which is out of scope:
   the comparison is `inconclusive`, with the cause `preflight`.

6. **A supported image.** The pool's machine image is the one its image parameter names. AWS's
   release notes for that image must list the P5 family. The image in use now:

   ```sh
   aws ssm get-parameter --name <image-parameter> --query Parameter.Value --output text
   ```

   When the release notes for that image do not list P5, promote one that lists both G7e and P5
   first (runbook [machine image and engine upgrade](image-and-engine-upgrade.md)). Both runs then
   use the same image.

7. **The regional rate.** The price the trial gives `p5.4xlarge` in `prices` is AWS's On-Demand
   Linux rate for that type in the endpoint's region, taken from AWS's price list. It is not a
   figure from the design's evidence. S5's cost per million output tokens is computed from this
   price. The price list's API is served from `us-east-1`, whatever the endpoint's region:

   ```sh
   aws pricing get-products --region us-east-1 --service-code AmazonEC2 \
       --filters Type=TERM_MATCH,Field=instanceType,Value=p5.4xlarge Type=TERM_MATCH,Field=regionCode,Value=<region> \
       Type=TERM_MATCH,Field=operatingSystem,Value=Linux Type=TERM_MATCH,Field=tenancy,Value=Shared \
       Type=TERM_MATCH,Field=preInstalledSw,Value=NA Type=TERM_MATCH,Field=capacitystatus,Value=Used \
       --query 'PriceList[0]' --output text | jq -r '.terms.OnDemand[].priceDimensions[].pricePerUnit.USD'
   ```

   Read the reference type's rate the same way, with `g7e.2xlarge`. When it differs from what the
   pool's `prices` holds, the control run uses the price-list rate as well, so that both costs are
   computed the same way.

8. **The Capacity Block question: read-only, and separate from the quota.** A Capacity Block is
   GPU capacity reserved ahead of time, for a window, in one zone. It is a separate thing from the
   On-Demand quota of step 4: a block can be offered while the quota is zero, and the quota can be
   ample while no block is offered. This step reads offers and buys nothing. AWS's documentation
   ([EC2 Capacity Blocks](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-capacity-blocks.html),
   read on 2026-12-13) says the following, and the owner confirms it on the day:

   - a block lasts whole days, in steps of one day up to 14 days and of 7 days beyond. It ends at
     11:30 UTC, and EC2 begins terminating its instances 30 minutes before that end, at 11:00 UTC
     on its last day. It can start up to 8 weeks ahead;
   - its price is charged up front, for the whole window, when it is reserved, and a block cannot
     be cancelled;
   - `p5.4xlarge` is offered in some regions only.

   **The offer check.** One instance, for the shortest window that covers the session (24 hours
   unless the session crosses an 11:30 UTC boundary), with start times from `<earliest>` to
   `<latest>`:

   ```sh
   aws ec2 describe-capacity-block-offerings --instance-type p5.4xlarge --instance-count 1 \
       --capacity-duration-hours <hours> --start-date-range <earliest> --end-date-range <latest> \
       --query 'CapacityBlockOfferings[].[AvailabilityZone,StartDate,EndDate,CapacityBlockDurationHours,UpfrontFee,CurrencyCode]' \
       --output text
   ```

   **Allowed locations.** An offer is usable only in a zone of the coursework pool's `zones` (the
   subnets its group spans) in the endpoint's region. An offer in any other zone, or in a Local
   Zone, would need a change to the network, so it counts as no matching offer.

   **Coverage.** For a session from S to E, an offer from B to F (F being the block's end) covers
   it when all three hold:

   - **launch:** B is at or before S minus the boot-to-serving time the trial measured, plus a
     margin. Until the trial has measured it, use S1's budget of 13 minutes;
   - **the session:** the session runs from S to E inside the block;
   - **the drain, before forced termination:** the **latest safe drain start** is F minus 30
     minutes (EC2's termination start), minus the pool's `drain_seconds`, minus the time the
     released instances take to leave (within about eleven minutes, section 5.1 of the design),
     minus a margin. The session must end, by its own end or by `rhi_admin session stop`, no later
     than that time. A session whose end comes later loses its instances to EC2's termination while
     requests are still running.

   **The cost of the full paid window.** The upfront fee pays for the whole window, whatever share
   of it the session uses. Compare the fee with the On-Demand rate of step 7 times the session's
   hours. Express the cost per hour the session actually uses as the fee divided by the session's
   hours.

   **The integration gap: targeting with the group as it is.** A block holds capacity, but the
   group does not use it on its own. AWS's
   [Auto Scaling reservation targeting](https://docs.aws.amazon.com/autoscaling/ec2/userguide/capacity-reservation-create-asg-procedure.html)
   page says that a group targets a block in one of two ways. The first is through its launch
   template, with the market type `capacity-block` and the block's ID as the target, and AWS does
   not support that with a mixed instances policy, which is what this group uses. The second is
   through a distribution segment of the mixed instances policy, which points at a Capacity
   Reservation resource group that holds the block. Neither is in `src/rhi/pools/group.py`: the
   group has no distribution segment and no reservation specification, and the launch template has
   no market type. Adding either is a code change through a pull request and the pipeline, never an
   edit in the console or the CLI, which the next deployment would undo. That change has its own
   issue. A segment that lists `on-demand` after `capacity-block` falls back to On-Demand when the
   block is not there, which is the automatic fallback this runbook does not add. A segment without
   it launches nothing outside the block. AWS also refuses a warm pool beside a block-targeted
   launch template. This group has none.

   **What to record**, without dates, IDs or AWS's text: one outcome, from `offer-covers`,
   `offer-too-short` (it misses the launch, the session or the drain), `offer-outside-zones` and
   `no-matching-offer`. With it, the hours from B to S, from E to the latest safe drain start, and
   from the latest safe drain start to F. Finally, the fee for the full window and the cost per hour
   used, each rounded to the dollar. This check needs the account (needs aws:account).

## Act

The paired trial: two sessions of one instance each, the control on `g7e.2xlarge` and the trial
on `p5.4xlarge`. Run them on different days if you like, but both from `<sha>`. Each run has its own S5 lever
name, so neither overwrites the S5 baseline `8bit-baseline-1` or the other run:

| Run | `instance_types` | `RHI_S5_LEVER` | Run label |
| --- | --- | --- | --- |
| The control | `["g7e.2xlarge"]` | `p5-control` | `8bit-p5-control-1` |
| The trial | `["p5.4xlarge"]` | `p5-trial` | `8bit-p5-trial-1` |

1. **Deploy the run's single-type configuration.** In your configuration file, for the coursework
   pool only, set `instance_types` to the run's type, `prices` to that type's rate from Check,
   step 7, `max_instances = 1`, and, for the trial, `zones` to the pool's zones that offer
   `p5.4xlarge` (Check, step 5). Change nothing else. For the trial:

   ```toml
   instance_types = ["p5.4xlarge"]
   prices = { "p5.4xlarge" = 1.0 }
   max_instances = 1
   ```

   with the price-list rate in place of `1.0`, which is a placeholder. Write the file to SSM:

   ```sh
   setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
   ```

   An edit of SSM changes no commit, so start an execution yourself, and note its ID as
   `<execution>`:

   ```sh
   aws codepipeline start-pipeline-execution --name <pipeline> --query pipelineExecutionId --output text
   ```

   Wait until every action of `<execution>` has succeeded at its latest attempt, which runbook
   [machine image and engine upgrade](image-and-engine-upgrade.md), Verify, step 1 reads. The
   execution deploys `<sha>` with the new configuration. The release must hold the three keys
   of Check, step 2 unchanged:

   ```sh
   aws ssm get-parameter --name <release-parameter> --query Parameter.Value --output text \
       | jq -S '{engine_image, model_revision, engine_flags}'
   ```

   A release whose keys differ means the settings are not held fixed: stop (step 4).

2. **Book the run's session**, of one instance, long enough for the four jobs and their margin.
   Six hours is the example:

   ```sh
   rhi_admin session start 1 --pool coursework --for 6h
   rhi_admin session status
   ```

   **Readiness, throughout the run.** Note when the session started. Then note when the group's
   launch succeeded: the **launch wait** is the time between those two moments. **Boot to
   serving** is the sum of the launch's stages, `rhi_lifecycle_stage_seconds` with
   `transition="cold-launch"` (the fleet dashboard draws them). The group's instance, with its
   type, state and health:

   ```sh
   aws autoscaling describe-scaling-activities --auto-scaling-group-name rhi-pool-coursework --max-items 5 \
       --query 'Activities[].[StatusCode,StartTime,EndTime]' --output text
   aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names rhi-pool-coursework \
       --query 'AutoScalingGroups[].Instances[].[InstanceType,LifecycleState,HealthStatus]' --output text
   ```

   The run is valid only while this prints one line, with the run's type, `InService` and
   `Healthy`, and `rhi_admin session status` counts one instance in service. The instance must
   also serve the release of step 1, which you check through its heartbeat row (runbook
   [machine image and engine upgrade](image-and-engine-upgrade.md), Verify, step 3). Read all
   three before each job and after the last one.

3. **Run the jobs, one at a time, while nothing else sends to the pool.** Each is a build of its
   project on `main` at `<sha>`, given the variables its script describes. Each needs
   `RHI_SPIKE_POOL=coursework`, `RHI_SPIKE_INSTANCES=1`, the run's minutes in
   `RHI_SPIKE_RUN_MINUTES`, and the pools stack's pool-state table. The S3 and S5 jobs also need
   the gateway's endpoint and the workspace's address:

   1. **The engine contract** (section 4.1), `rhi-spike-engine_contract`. It passes when every
      test of the instance reads `pass`.
   2. **Both S3 exercises**, `rhi-spike-s3_harness_task` and then `rhi-spike-s3_second_session`.
      Section 12's pass condition for S3, applied to this build: Claude Code, Codex, OpenCode, Pi
      and the SDK script each complete the task, or the owner waives one in writing (name the
      waiver). Tool use works, an image inside a tool result arrives, and a session that fills its
      window compacts and goes on. At least 85% of the replayed session's input is cached. Each
      step of the second-session run works, or has a documented limit and workaround.
   3. **S5**, `rhi-spike-s5_capacity`, with `RHI_S5_BUILD=8bit`, the run's `RHI_S5_LEVER`,
      `RHI_S5_STREAMS=1,4,8,16` and `RHI_S5_CLASS_SIZE` at the same declared stand-in class size
      for both runs. The size is chosen once, and is never a real class's. One job measures both
      shapes, hands-on and several agents, at each number of streams and at that size. Keep
      `RHI_S5_DURATION_SECONDS` and the floors in the configuration the same for both runs.

   ```sh
   aws codebuild start-build --project-name rhi-spike-s5_capacity --source-version <sha> --query build.id --output text \
       --environment-variables-override '[{"name": "RHI_S5_LEVER", "value": "p5-trial"}, {"name": "RHI_S5_BUILD", "value": "8bit"}, {"name": "RHI_S5_STREAMS", "value": "1,4,8,16"}]'
   ```

   with every other variable of the job added to the list. Then stop the session:

   ```sh
   rhi_admin session stop --pool coursework
   ```

   Wait until the group is empty before the next run or the restoration (Verify, step 1).

4. **Stop conditions.** Stop the run, `rhi_admin session stop --pool coursework`, and go on to
   step 5 when any of these happens:

   - a class session needs the pool, or the run would overlap the hours kept for one;
   - no instance is in service after the launch wait you set aside, 45 minutes by default. This is
     missing capacity, and the comparison is `inconclusive`;
   - the group's instance is of another type, serves another release, or is not one healthy
     instance in service. That run's evidence counts as incomplete;
   - a pipeline execution fails, a merge reaches `main` before the second run is recorded, or the
     release's keys differ from Check, step 2. The settings differ;
   - the engine contract fails on the trial's type. That is a measured failure for that type, and
     the S3 and S5 jobs need not run;
   - the paid instance-hours you set yourself for the trial are spent.

5. **Restore the previous coursework configuration and its release,** after the second run or
   after a stop, whichever comes first. Copy the saved previous configuration (Check, step 2) back
   in place of your configuration file, write it to SSM, and start an execution:

   ```sh
   setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
   aws codepipeline start-pipeline-execution --name <pipeline> --query pipelineExecutionId --output text
   ```

   Note that execution as `<execution>`. Verify, step 2 decides whether the restoration worked.

6. **Write both runs into the S5 record,** each with its own type, as
   `docs/measurements/s5.md`, "A paired qualification", says:

   ```sh
   gh api --paginate "repos/{owner}/{repo}/commits/<sha>/statuses" |
       env PYTHONPATH=src:services/common:services/gateway:services/reporter:services/engine/lifecycle:spikes \
       uv run --locked python spikes/s5_capacity.py record --commit <sha> --instance-type g7e.2xlarge --run 8bit-p5-control-1
   gh api --paginate "repos/{owner}/{repo}/commits/<sha>/statuses" |
       env PYTHONPATH=src:services/common:services/gateway:services/reporter:services/engine/lifecycle:spikes \
       uv run --locked python spikes/s5_capacity.py record --commit <sha> --instance-type p5.4xlarge --run 8bit-p5-trial-1
   ```

   A run whose posting lacks a part is written pending. Write it again once every part is listed,
   and never by hand.

## Verify

1. **The experimental group is empty after the drain,** after each run and after the restoration,
   whether the trial finished or was stopped. A count of zero in service, or a desired capacity of
   zero, does not show this: an instance that is still draining or terminating counts in neither,
   yet it is still in the group and still paid for. The group must list no instance at all, so the
   command prints nothing:

   ```sh
   aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names rhi-pool-coursework \
       --query 'AutoScalingGroups[].Instances[].[InstanceId,InstanceType,LifecycleState]' --output text
   ```

   The instances are gone within about eleven minutes of the scaler's release (runbook
   [a session booked, changed and stopped](sessions.md), Verify, step 3). A group that still lists
   an instance after twenty minutes is the runbook [a scaler that does not run](scaler-not-running.md).

2. **The restored settings and release, once CodePipeline has succeeded.** Every action of the
   restoring `<execution>` must read `Succeeded` at its latest attempt (runbook
   [machine image and engine upgrade](image-and-engine-upgrade.md), Verify, step 1). The commit's
   statuses must show that deployment and its verification:

   ```sh
   gh api "repos/OWNER/REPOSITORY/commits/<sha>/statuses" --jq '.[] | select(.context | test("^(deploy|verify)/")) | [.context, .state] | @tsv'
   ```

   The newest `deploy/<stage>` and `verify/<stage>` of `<sha>` must read `success`. They may be
   another execution's, so step 1 of that runbook decides. Then compare the group's types and the
   pool's release with what Check, step 2 saved:

   ```sh
   aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names rhi-pool-coursework \
       --query 'AutoScalingGroups[].[MaxSize,MixedInstancesPolicy.LaunchTemplate.Overrides[].InstanceType]' --output text
   aws ssm get-parameter --name <release-parameter> --query Parameter.Value --output text \
       | jq -S '{engine_image, model_revision, engine_flags}'
   ```

   The group lists the previous configuration's types and `max_instances`. The release's three
   keys equal those saved. `rhi_admin session status` and `rhi_admin pool status` read as in Check,
   step 1. Both of these checks need the deployed environment (needs aws:deployed-environment).
   **Any of them you could not run is recorded as `unverified`**, by name, wherever the trial is
   reported, never as restored.

3. **The evidence of each run is recorded side by side.** For each type, and for each shape: the
   launch wait, boot to serving, the cache capacity the engine reported, the first turns' and the
   later turns' 95th-percentile time to first token, the median and slowest-tenth stream speed, the
   failed share, the preemptions and the cost. Add the engine contract's outcome and the S3
   outcomes, harness by harness, with any waiver, the cached share and the second-session
   workaround. Use relative durations and the fixed outcomes only (`docs/measurements/s5.md`, "A
   paired qualification"). Record each host's absolute results, even when the control misses a
   floor.

4. **A verdict for each workload, hands-on and several agents,** for the FP8 build on
   `p5.4xlarge`:

   - `qualified`: the contract passes, S3's criteria are met, and the trial's S5 run at the class
     size meets the configured floors for that shape;
   - `not-qualified`: the comparison is complete with the same settings, and the trial misses the
     contract, an S3 criterion or a configured floor for that shape. A measured miss is a valid
     negative result;
   - `inconclusive`: capacity was missing, evidence is incomplete (a pending S5 run, a job not
     run, a harness without a result or a waiver), or the settings differed. This is kept separate
     from a measured miss.

   Beside the configured verdict, report the design's separate objective for several agents, a
   95th-percentile time to first token under 10 seconds (section 12, S5), as met or missed for each
   type. Recording the paired measurements and their verdict needs the GPUs (needs gpu:capacity).

Walked through on the deployed system: not yet.
