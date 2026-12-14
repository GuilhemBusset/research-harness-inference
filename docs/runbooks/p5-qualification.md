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
| `<earliest-start>`, `<latest-end>` | The earliest start and the latest end that a block may have, in UTC | Check, step 8, from the session you would cover |
| `<hours>` | The block's length to search for, in hours: whole days, so 24, 48 and so on | Check, step 8 |
| `<heartbeats-table>` | The stage's heartbeats table | Runbook [machine image and engine upgrade](image-and-engine-upgrade.md), Verify, step 3 |
| `<build>` | A build of one of the spike jobs, by its ID | Act, step 3 |
| `<instance>` | The one instance a run's session has in service, noted on your machine only | Act, step 2 |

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

   Copy your configuration file, outside the working tree, to the previous configuration,
   `previous.toml` beside it, and leave that copy alone until Verify, step 2. Check that SSM holds what that file holds: the plan reads SSM and writes nothing,
   and every line must read `unchanged`. A `changed` or `kept` line means SSM was changed by other
   means. Bring the file up to date first (runbook [owner setup](owner-setup.md), "When SSM was
   changed directly"), or the restoration would put back something other than what runs now:

   ```sh
   env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config plan "$HOME/.config/rhi/previous.toml"
   ```

   Then save, beside that file and outside the working tree, the pool's release and its group's
   placement as they stand now:

   ```sh
   aws ssm get-parameter --name <release-parameter> --query Parameter.Value --output text \
       | jq -S '{engine_image, model_revision, engine_flags}' > "$HOME/.config/rhi/previous-release.json"
   aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names rhi-pool-coursework --output json \
       --query 'AutoScalingGroups[0].{max: MaxSize, zones: AvailabilityZones, subnets: VPCZoneIdentifier, types: MixedInstancesPolicy.LaunchTemplate.Overrides[].InstanceType}' \
       | jq -S '.zones |= sort | .subnets |= (split(",") | sort)' > "$HOME/.config/rhi/previous-group.json"
   ```

   The release's three keys are what the two runs must share. The release, the group's placement
   and the previous configuration are what Verify, step 2 compares after restoration. These files
   hold identifiers of the account: they stay on your machine and are never published.

3. **The fixed settings.** The pool's `model` and `revision` are the manifest's. Its
   `context_length`, `largest_output`, `kv_cache_bits`, `prefix_caching`, `step_budget_tokens`,
   parsers, `request_profile` and `reasoning_effort` are those of `config.example.toml` for the
   coursework pool. `cache_salt_scope` is left out, so each student has their own salt.

   ```sh
   jq -r '.repository, .revision' models/manifests/qwen--qwen3.8-27b-fp8.json
   ```

   **The engine's identity is the deployed release's `engine_image`**, saved above: the pool's
   image repository at the digest after the `@`. The Dockerfile's `FROM` line pins only the
   upstream base. The pipeline builds the pool's image from it, adding the project's files and
   the entrypoint, so the built image has a digest of its own, which is the one the release names
   (`src/rhi/pools/release.py`). Both runs deploy `<sha>`, so both build from the same base and
   their releases name the same digest. What an instance serves is checked against the release's
   digest (Act, step 2), never against the `FROM` line.

   Neither run changes any of these. Only `instance_types`, `prices`, `zones`, `max_instances`
   and, when your file gives it, `allowed_instance_types` differ from the previous configuration
   (Act, step 1).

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

   For the trial, the pool lists only the zones it already spans that also appear here: its own
   `zones`, or, when it gives none, the first three of the configuration's key `zones`. A pool may
   give zones only when that key is in your file. When none of its zones appears, the trial cannot
   run without a change to the network, which is out of scope: the comparison is `inconclusive`,
   with the cause `preflight`.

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

   - a search asks for a length in whole days, in steps of one day up to 14 days and of 7 days
     beyond. Every block ends at 11:30 UTC, so an offer's actual length can be a little shorter or
     longer than the one asked for;
   - EC2 begins terminating a block's instances 30 minutes before its end, at 11:00 UTC on its
     last day ([how Capacity Blocks work](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/capacity-blocks-how.html));
   - a block can start up to 8 weeks ahead. Its price is charged up front, for the whole window,
     when it is reserved, and a block cannot be cancelled;
   - `p5.4xlarge` is offered in some regions only.

   **The interval the block must hold.** For a session from S to E, in UTC:

   - **the latest acceptable block start**, `L`, is S minus the boot to serving the trial
     measured, minus a margin of at least 30 minutes. Until the trial has measured boot to
     serving, use S1's budget of 13 minutes. The instance must be launched inside the block, so
     the block must have begun by then;
   - **the session's end with its departure**, `D`, is E plus the pool's `drain_seconds`, plus
     the time the released instances take to leave (within about eleven minutes, section 5.1 of
     the design), plus a margin of at least 15 minutes. By `D` the group must be empty;
   - **the block's end** must be at least 30 minutes after `D`, since EC2's termination begins
     30 minutes before the end. The block's end is therefore the first 11:30 UTC at or after
     `D` plus 30 minutes. For a session ending at 10:50 UTC, with a 5-minute drain, `D` is at
     11:21 at the earliest: past 11:00, so the block must run until 11:30 UTC on the next day.

   **The length to search for**, `<hours>`, is the time from `L` to the block's end, rounded up to
   whole days. Because every block ends at 11:30 UTC, the offers are close to the length asked
   for, not equal to it: search again with one more day when no offer of that length covers the
   interval.

   **The search's bounds.** `--start-date-range` is the earliest start you would pay for,
   `<earliest-start>`, and `--end-date-range` is the latest end, `<latest-end>`, the block's end
   computed above or later. AWS returns only blocks that start at or after the first and end at
   or before the second, so the two must be at least `<hours>` apart, or no offer can match.
   Take `<earliest-start>` as `<latest-end>` minus `<hours>`, minus a day of slack:

   ```sh
   aws ec2 describe-capacity-block-offerings --instance-type p5.4xlarge --instance-count 1 \
       --capacity-duration-hours <hours> --start-date-range <earliest-start> --end-date-range <latest-end> \
       --query 'CapacityBlockOfferings[].[AvailabilityZone,StartDate,EndDate,CapacityBlockDurationHours,UpfrontFee,CurrencyCode]' \
       --output text
   ```

   Then read each offer's `StartDate`, B, and `EndDate`, F, against the interval.

   **Allowed locations.** An offer is usable only in a zone of the coursework pool's `zones` (the
   subnets its group spans) in the endpoint's region. An offer in any other zone, or in a Local
   Zone, would need a change to the network, so it counts as no matching offer.

   **Coverage.** An offer from B to F covers the session when all three hold:

   - **launch:** B is at or before `L`, the latest acceptable block start;
   - **the session:** the session runs from S to E inside the block;
   - **the drain, before forced termination:** the **latest safe drain start** is F minus 30
     minutes (EC2's termination start), minus the pool's `drain_seconds`, minus the eleven
     minutes the released instances take to leave, minus the margin. E is at or before it. The
     session must end, by its own end or by `rhi_admin session stop`, no later than that time. A
     session whose end comes later loses its instance to EC2's termination while requests are
     still running.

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
   `p5.4xlarge` (Check, step 5). For the trial:

   ```toml
   instance_types = ["p5.4xlarge"]
   prices = { "p5.4xlarge" = 1.0 }
   max_instances = 1
   ```

   with the price-list rate in place of `1.0`, which is a placeholder.

   **The list of allowed types, the configuration's cap on types** (section 11.3). Look for the
   top-level key `allowed_instance_types` in your file. Left out, it is the types the pools list,
   and nothing more is needed. Given, as in `config.example.toml`, a pool that lists a type it
   lacks is refused, and the trial's pool would be. Add `p5.4xlarge` to the list for the trial,
   keeping every type already there, since another pool may list them:

   ```toml
   allowed_instance_types = ["t4g.small", "g7e.2xlarge", "p5.4xlarge"]
   ```

   with your own list in place of the example's two first types. The control run needs no such
   change. The restoration (step 5) puts back the list as the previous configuration holds it.
   The other caps stay as they are: `max_instances = 1` is under the fleet cap of `tests/policy/`,
   and the P quota of Check, step 4 bounds what AWS will launch. Change nothing else: not another
   pool, and not `config.example.toml`, whose defaults stay as committed.

   Check that the file loads before you write it. The loader refuses a type the list lacks, a
   zone the key `zones` lacks, and a price that is missing:

   ```sh
   env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config check "$HOME/.config/rhi/config.toml"
   ```

   Write the file to SSM. Its plan must show a `changed` line for `pools/coursework`, another for
   `allowed_instance_types` when you changed it, and `unchanged` for every other parameter:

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

   **The launch wait and boot to serving are two separate numbers.** The launch's hook holds the
   group's launch activity open while the engine loads and warms up, so the activity's end
   includes the boot. Do not measure the wait from it.

   - **The launch wait** is the time AWS took to give the instance: from the moment the scaler
     asked, `waiting_since` in `rhi_admin session status`, to the first status that reads
     `starting` above zero, with `waiting` back at zero. The dashboard "Fleet and scaling" draws
     it in its panel "Waiting for capacity: seconds waited, and the cause of the last failed
     launch": `rhi_scaler_waiting_seconds` rises from zero and falls back when the instance is
     launched, and its last value before the fall is the launch wait. The scaler runs once a
     minute, so the wait is known to the minute.
   - **Boot to serving** is the sum of the launch's stages, `rhi_lifecycle_stage_seconds` with
     `transition="cold-launch"`, which the same dashboard draws. The stages run from the kernel's
     start to the completed hook. The minute or so between the launch and the kernel's start is in
     neither number: say so beside them.

   **One healthy instance, of the run's type, serving the run's release, throughout each job.** A
   snapshot before and after a job misses an instance that left service and was replaced in
   between. Note the instance in service once the session reads one, as `<instance>`, on your
   machine only, with its type:

   ```sh
   aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names rhi-pool-coursework \
       --query 'AutoScalingGroups[].Instances[].[InstanceId,InstanceType,LifecycleState,HealthStatus]' --output text
   ```

   It prints one line, with the run's type, `InService` and `Healthy`. An instance's type never
   changes, so the type and the release hold over the whole run when the instance does. After each
   job, read the three things that cover the job's whole interval, from its start to its end
   (step 3 gives both):

   - **no replacement:** the group's activities since the session's start hold one launch, that of
     `<instance>`, and no termination. A second launch, or any termination before the session's
     stop, is a replacement:

     ```sh
     aws autoscaling describe-scaling-activities --auto-scaling-group-name rhi-pool-coursework --max-items 20 \
         --query 'Activities[].[StartTime,StatusCode,Description]' --output text
     ```

   - **in service at every minute:** in the panel "Instances: requested, asked of AWS, waiting for
     capacity, starting, in service" of "Fleet and scaling", over the job's interval, in service
     reads 1 at every point, and starting reads 0. A dip, even of one point, is a loss of service
     during the job;
   - **the release served:** in the dashboard "Deployments and releases", the panel "Release each
     instance serves: image digest and model revision" shows, over the job's interval, one
     instance only, serving the digest after the `@` of the release's `engine_image` (Check,
     step 2) and the manifest's revision. The heartbeats table holds the same, row by row (runbook
     [machine image and engine upgrade](image-and-engine-upgrade.md), Verify, step 3): the row of
     `<instance>` reads `serving`, with that digest and revision, and was written within the last
     minute.

   A gap in any of the three, a missing point included, during a job makes that job's evidence
   incomplete: the job is run again on a healthy instance, or the run counts as `incomplete`.

3. **Run the jobs, one at a time, while nothing else sends to the pool.** Each is a build of its
   project on `main` at `<sha>`, given the variables its script describes. Each needs
   `RHI_SPIKE_POOL=coursework`, `RHI_SPIKE_INSTANCES=1`, the run's minutes in
   `RHI_SPIKE_RUN_MINUTES`, and the pools stack's pool-state table. The S3 and S5 jobs also need
   the gateway's endpoint and the workspace's address:

   1. **The engine contract** (section 4.1), `rhi-spike-engine_contract`. Its log holds one JSON
      line a record (`spikes/engine_contract.py`). The contract passes when the build succeeded,
      no line has the kind `job_failed`, and one `instance_check` line, for the run's one
      instance, has the `status` `Success` and each of its four `tests`, `test_inference`,
      `test_health`, `test_metrics` and `test_bearer_secret`, reading `passed`. The rest is
      classified so:

      - **a measured contract failure:** an `instance_check` reports a test `failed`. That
        outcome is a test whose call ran against the engine and failed, and only it carries a
        reason: the test's three words in `reasons`, `none unexplained none` when the failure
        named none of the vocabulary. Record the test and those words;
      - **incomplete evidence, not a failure:** a test `error`, which is a setup or teardown that
        failed, so the test's call against the engine may never have run, and which carries no
        reason (its `reasons` entry is `null`); a `job_failed` line (the session refused the run,
        `IncompleteListing`, `RunElapsed`, `RunOutlastsBuild`, `AmbiguousSend` or another error's
        type); no `instance_check` line; a status other than `Success` with no test `failed`; a
        test `null`, `skipped` or `missing`; or a build that was stopped. Record which of these it
        was, with no reason words. Run the job again in the same session; a run whose contract
        never reaches its four outcomes, or a `failed`, counts as `incomplete`.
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

   with every other variable of the job added to the list. Note each build's ID as `<build>`. Its
   start and end bound the job's interval, which step 2 reads after the job:

   ```sh
   aws codebuild batch-get-builds --ids <build> --query 'builds[].[startTime,endTime,buildStatus]' --output text
   ```

   Once the last job has ended and step 2 has read it, stop the session:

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
     instance in service at some point of a job, or was replaced (step 2). That run's evidence
     counts as incomplete;
   - a pipeline execution fails, a merge reaches `main` before the second run is recorded, or the
     release's keys differ from Check, step 2. The settings differ;
   - the engine contract reports a test `failed` on the trial's type (step 3). That is a measured
     contract failure for that type. You may stop there, without running the trial's S3 and S5
     jobs: the trial cannot be `qualified` for either workload, and Verify, step 4 says how its
     verdict reads. A test `error`, or a contract job that ended without its four outcomes, is not
     this: it is incomplete evidence, and the job is run again;
   - the paid instance-hours you set yourself for the trial are spent.

5. **Restore the previous coursework configuration and its release,** after the second run or
   after a stop, whichever comes first. Copy the saved previous configuration (Check, step 2) back
   in place of your configuration file. It puts back the pool's types, prices, zones and
   `max_instances`, and `allowed_instance_types` as it was, given or left out. Write it to SSM, and
   start an execution:

   ```sh
   setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
   aws codepipeline start-pipeline-execution --name <pipeline> --query pipelineExecutionId --output text
   ```

   Note that execution as `<execution>`. Verify, step 2 decides whether the restoration worked.

6. **Write into the S5 record each run whose S5 job posted,** each with its own type, as
   `docs/measurements/s5.md`, "A paired qualification", says. First list the S5 runs that posted
   on `<sha>`:

   ```sh
   gh api --paginate "repos/{owner}/{repo}/commits/<sha>/statuses" \
       --jq '.[].context | select(startswith("measure/S5/")) | split("/")[2]' | sort -u
   ```

   Write only the labels it prints, with the two commands below, one per label. A run that did not
   post, because its S5 job never ran (a stop of step 4, a measured contract failure included) or
   ended before its first part, has nothing to write: the recorder refuses a run the statuses lack,
   and writes nothing. Leave that side's S5 line `pending` in the measurement file, with the
   cause of the stop beside it, and never write it from the other run or by hand. After a stop,
   the run that did post is still written, so the control's measurements are kept:

   ```sh
   gh api --paginate "repos/{owner}/{repo}/commits/<sha>/statuses" |
       env PYTHONPATH=src:services/common:services/gateway:services/reporter:services/engine/lifecycle:spikes \
       uv run --locked python spikes/s5_capacity.py record --commit <sha> --instance-type g7e.2xlarge --run 8bit-p5-control-1
   gh api --paginate "repos/{owner}/{repo}/commits/<sha>/statuses" |
       env PYTHONPATH=src:services/common:services/gateway:services/reporter:services/engine/lifecycle:spikes \
       uv run --locked python spikes/s5_capacity.py record --commit <sha> --instance-type p5.4xlarge --run 8bit-p5-trial-1
   ```

   Give `--instance-type` and `--run` on every writing, the first included. The recorder labels
   what it writes with the type it is given and catches a wrong type only against rows it already
   holds, so a first writing without `--run` would label both runs with one type. A run whose
   posting lacks a part is written pending. Write it again once every part is listed, and never by
   hand.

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

2. **The restored settings and release, once CodePipeline has succeeded.** Five checks, each
   recorded by name as `restored`, `differs` or `unverified`:

   1. **The pipeline.** Every action of the restoring `<execution>` reads `Succeeded` at its
      latest attempt (runbook [machine image and engine upgrade](image-and-engine-upgrade.md),
      Verify, step 1). The commit's newest `deploy/<stage>` and `verify/<stage>` statuses read
      `success`, but they may be another execution's, and a `success` of `verify/<stage>` is also
      what a Verify that ran no GPU test posts. They are read, and decide nothing on their own:

      ```sh
      gh api "repos/OWNER/REPOSITORY/commits/<sha>/statuses" --jq '.[] | select(.context | test("^(deploy|verify)/")) | [.context, .state, .description] | @tsv'
      ```

   2. **The whole configuration.** SSM holds the previous configuration, every key of it: the
      pool's types, prices, zones and `max_instances`, and `allowed_instance_types`. The plan of
      the saved file prints `unchanged` on every line. A `changed` or `kept` line is a setting the
      restoration missed:

      ```sh
      env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config plan "$HOME/.config/rhi/previous.toml"
      ```

   3. **The deployed group, its placement included.** The group's maximum, its types, its zones
      and its subnets equal what Check, step 2 saved. The command prints nothing when they do:

      ```sh
      aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names rhi-pool-coursework --output json \
          --query 'AutoScalingGroups[0].{max: MaxSize, zones: AvailabilityZones, subnets: VPCZoneIdentifier, types: MixedInstancesPolicy.LaunchTemplate.Overrides[].InstanceType}' \
          | jq -S '.zones |= sort | .subnets |= (split(",") | sort)' | diff "$HOME/.config/rhi/previous-group.json" -
      ```

   4. **The release parameter.** Its three keys equal those saved:

      ```sh
      aws ssm get-parameter --name <release-parameter> --query Parameter.Value --output text \
          | jq -S '{engine_image, model_revision, engine_flags}' | diff "$HOME/.config/rhi/previous-release.json" -
      ```

   5. **The release served on the restored type: live verification.** A parameter that holds the
      release does not show that an instance of the restored type serves it. Read the log of the
      restoring execution's Verify, at its latest attempt, as runbook
      [machine image and engine upgrade](image-and-engine-upgrade.md), Verify, step 2 does. A
      restoration changes no key of the release, so its Verify normally reads
      `gpu-verification: the smoke tests run on no GPU pool` and books no GPU instance, and the
      commit's status then reads `success` all the same. Any Verify end other than a summary of
      the run on the coursework pool with tests `passed` leaves this check `unverified`. It
      becomes `restored` at the pool's next session, when the heartbeat row of its first
      instance, of the restored type, reads `serving` with the saved digest and revision (that
      runbook's Verify, step 3). Until then the trial's report says the restored release is
      deployed and not verified live.

   `rhi_admin session status` and `rhi_admin pool status` read as in Check, step 1. Every check
   of this step needs the deployed environment (needs aws:deployed-environment). **Any of them you
   could not run, or whose live part did not run, is recorded as `unverified`**, by name, wherever
   the trial is reported, never as restored, even when the pipeline and the configuration checks
   succeeded.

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

   - `qualified`: the contract passed (Act, step 3), S3's criteria are met, and the trial's S5 run
     at the class size meets the configured floors for that shape;
   - `not-qualified`, with the settings held the same, in either of two cases, each recorded with
     its cause:
     - **the contract:** the trial's contract reported a test `failed` (Act, step 3). This
       decides both workloads by itself, since a positive verdict needs a passing contract, and it
       needs neither S3 nor S5. When the trial stopped there (Act, step 4), its S3 and S5 lines
       stay `pending`, not measured, and the report says so: the verdict is `not-qualified` with
       the cause `contract <test>`, and the workload comparison of S3 and S5 is not made, which is
       not a measured S5 miss;
     - **a measured miss:** the comparison is complete, both runs' S5 records written and not
       pending, and the trial misses an S3 criterion or a configured floor for that shape. A
       measured miss is a valid negative result;
   - `inconclusive`: capacity was missing, evidence is incomplete (a pending S5 run or a job not
     run, other than the trial's S3 and S5 after a measured contract failure; a contract test
     `error` or a contract job without its four outcomes; a harness without a result or a waiver; a
     loss of service or a replacement during a job), or the settings differed. This is kept
     separate from a measured miss and from a contract failure.

   Beside the configured verdict, report the design's separate objective for several agents, a
   95th-percentile time to first token under 10 seconds (section 12, S5), as met or missed for each
   type. Recording the paired measurements and their verdict needs the GPUs (needs gpu:capacity).

Walked through on the deployed system: once, with the comparison inconclusive for lack of trial capacity.
