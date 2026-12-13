# The owner's one-time steps

What only the owner can do, once, in this order (system design, section 8.6).
[`setup/owner-setup.sh`](../../setup/owner-setup.sh) walks through the nine steps. This page says,
for each one, what it needs, the command, how to check it, and the decision of section 15 of the
design that it rests on. Step 4 has a second half, 4b, which is not a step of section 8.6: it
writes the list of real values that the hygiene scanner checks for on your machine. After step 9,
the section [Agent hosts: before a first host](#agent-hosts-before-a-first-host) gives the five
steps that come before a first agent host: the script runs none of them. The page ends with the
one task that recurs: booking each session ahead of its class, and stopping it after.

**The owner runs the script, from a shell no agent runs in.** No agent runs it, and nothing here
is claimed as done until the owner has seen the check.

Every value on this page is a placeholder: `123456789012` for the account, `us-east-1` for the
region, `example.com` for the domain. The real ones go on the command line, into your file outside
the working tree and into SSM. They are never written into a file of this repository, an issue, a
pull request or a commit message, and neither is anything AWS prints.

## The script

```sh
setup/owner-setup.sh --dry-run                                  # print every step and every command
setup/owner-setup.sh                                            # the walkthrough
setup/owner-setup.sh --step configuration --config <file>       # one step on its own
setup/owner-setup.sh --step values --config <file>              # the scanner's list of real values
setup/owner-setup.sh --step apps --reporter-key <file> --factory-key <file>   # the Apps, read back
```

- It shows each command before it runs it, and runs it only after a `y`. Any other answer skips
  the command.
- `--dry-run` reads no answer and calls neither AWS nor GitHub: `aws`, `gh` and `cdk` are never
  started. It prints `123456789012`, `us-east-1`, `<quota code>`, `<app id>` and
  `<installation id>` where a real run reads the value from your credentials, from you or from
  GitHub. Start with it.
- `--step <name>` runs one step: `quotas`, `domain`, `apps`, `configuration`, `values`, `billing`,
  `bootstrap`, `connection`, `repository` or `roster`. A step can be repeated.
- It writes nothing to the working tree. What it learns (the account, a quota's code, an address,
  an App's ID) goes to the terminal, the configuration goes to SSM, the status reporter's
  credentials go to Secrets Manager, and the configuration's private values go to the scanner's
  list, a file outside the repository (step 4b). The tools it starts write nothing to the working
  tree either: Python keeps no bytecode, and uv's project environment and the CDK's output go to
  a temporary folder that is removed when the script ends. So the script needs no `uv sync` first
  and leaves no `.venv` and no `cdk.out` behind.

It needs, on the machine: the AWS CLI with your credentials and their region set, `gh` logged in
as the repository's admin (for step 8), `uv`, `openssl` (for step 3), and for step 6 the CDK CLI (`npm ci --ignore-scripts`,
[`setup/README.md`](../../setup/README.md)).

**The region and the sign-in.** Two kinds of command reach AWS, and they read the region from
different places:

- the AWS CLI (the `aws` commands, and the CDK CLI of step 6) reads `AWS_REGION`, then
  `AWS_DEFAULT_REGION`, then the `region` of your profile;
- the AWS SDK of the Python steps (the reporter's secret in step 3, the configuration in step 4)
  reads `AWS_DEFAULT_REGION`, then the `region` of your profile, and never `AWS_REGION`.

A region in your profile, or `AWS_DEFAULT_REGION`, reaches both. When you set only `AWS_REGION`,
the script copies it into `AWS_DEFAULT_REGION` before any step runs a command, so every step
works in the same region. When both are set, the script changes neither: keep them equal.

Any profile the AWS CLI accepts works in every step, a profile signed in with `aws login` (your
console credentials) included: the project installs the SDK with its crt extra, which that
sign-in needs. When the SDK cannot make a client, the step says so by the name of the SDK's error
(for example `NoCredentialsError`), never by its text; a missing region it reports as such.

## 1. Request the GPU quotas

**Needs.** The coursework pool's `max_instances`, the largest instance type it lists, whether the
upgrade pool is wanted, and whether the optional xl pool is. The quota is per region, so the
credentials name the region the endpoint lives in.

**Command.**

```sh
setup/owner-setup.sh --step quotas --max-instances 2          # add --upgrade-pool, --xl-pool
```

The G-family request is the vCPUs of one coursework instance of the largest type the pool lists,
for one instance more than `max_instances`: a draining instance and a cold launch can overlap
(system design, section 5.4), and a fallback type may be the one launched. The example's pool lists
`g7e.2xlarge` alone, 8 vCPUs, the default. A pool that lists a choice of single-GPU sizes (the
runbook [a session short of capacity](capacity-failure.md), Act, step 7) names its largest with
`--coursework-type`: `g7e.4xlarge` has 16 vCPUs and `g7e.8xlarge` 32, and the script refuses any
other type before it asks anything. The upgrade pool adds 96 vCPUs. So `max_instances = 2` asks for
24 vCPUs, and 120 with the upgrade pool; `max_instances = 12` asks for 104, 208 with
`g7e.4xlarge`, 304 with `g7e.4xlarge` and the upgrade pool, and 416 with `g7e.8xlarge`. A P-family
quota, 192 vCPUs for one xl instance, is requested only with `--xl-pool`.

```sh
setup/owner-setup.sh --step quotas --max-instances 12 --coursework-type g7e.4xlarge --upgrade-pool
```
The step looks up each quota's code by its name, then asks before it sends the request:

```sh
aws service-quotas list-service-quotas --service-code ec2 \
  --query "Quotas[?QuotaName=='Running On-Demand G and VT instances'].[QuotaCode,Value]" --output text
aws service-quotas request-service-quota-increase --service-code ec2 \
  --quota-code <quota code> --desired-value 24
```

Phases 0 and 1 need no GPU quota, but nobody documents how long a request takes (section 14):
send it the day the design is approved. The quota is also a ceiling: no bug can run more than it
allows.

**Check.** The request and its status, then the quota once it is granted:

```sh
aws service-quotas list-requested-service-quota-change-history-by-quota --service-code ec2 \
  --quota-code <quota code> --query 'RequestedQuotas[].[Status,DesiredValue]' --output text
aws service-quotas get-service-quota --service-code ec2 --quota-code <quota code> --query Quota.Value
```

The second command prints the **applied** quota, the value launches are held to; a request that is
open or was refused leaves it as it was. Done when it is at least the figure the step printed.

The figure is these pools' need, and the G and VT quota is not theirs alone: every G-family and
VT-family On-Demand instance of the account in the region counts against it, a rehearsal, another
project's instance, or a pool already in service. Before a booking, and whenever the coursework
pool's list of types changes, check the spare headroom: the applied quota less what holds it
now. That is the larger of two figures. One is what the account's usage metric counts. The other
is the vCPUs of the On-Demand G and VT instances running in the region, counted by type, plus the
unused capacity of the region's active G and VT Capacity Reservations. A Spot instance is left
out, since Spot has quotas of its own. An instance that runs in a reservation is counted once,
as an instance. The runbook [a session booked, changed and stopped](sessions.md), Check, step 1,
gives the commands, with the metric's class `G/OnDemand`. A metric with no sample is no reading
of zero: then the count alone is the reading. Instances still pending are demand about to hold
the quota. The headroom must cover them, the booking's pools at their largest listed type, and
every other G or VT instance planned for the same hours. If it does not, request the applied
quota you need, which is the pools' needs plus that other use, rather than the step's figure.

**Decision.** 5, class size: it sets `max_instances`, and with it the quota. The defaults of
section 4.2, 2 instances, fit a class of twenty working hands-on. 3, for the upgrade pool. 9, for
the region. The xl pool is built only if the owner asks for it (section 4.2).

## 2. Register the domain

**Needs.** The choice of a domain or a subdomain.

**Command.** None: register the domain, or delegate the subdomain, so that a public hosted zone of
Route 53 in this account answers for it. `setup/owner-setup.sh --step domain` prints this. The
domain and the ID of its hosted zone then go into the configuration file of step 4, as `domain`
and `hosted_zone_id`.

**Check.** The zone exists and is public, and the domain's name servers are the zone's:

```sh
aws route53 list-hosted-zones-by-name --dns-name example.com --max-items 1 \
  --query 'HostedZones[].[Name,Id,Config.PrivateZone]' --output text
dig +short NS example.com
```

**Decision.** 10, the domain.

## 3. Create the three GitHub Apps

**Needs.** A browser: a script cannot set a GitHub App's permissions. Then, to read the Apps back
and store the reporter's credentials:

- the status reporter's and the factory's App's IDs, each on its App's settings page (About);
- the login App's slug, the last part of the address of its settings page,
  `https://github.com/settings/apps/<slug>`;
- the reporter's and the factory's App's private key files, as GitHub downloaded them, kept
  outside every checkout and readable by you alone: the reporter's for instance under
  `$HOME/.config/rhi/`, the factory's where [`green-light.md`](../factory/green-light.md), step 7,
  put it;
- `openssl`, which signs with a key so that the step can read an App back as the App itself;
- your AWS credentials and their region, to store the reporter's secret.

Your `gh` login is not among them. Each App is installable only on your account, which makes it
private, and GitHub answers a request for a private App only to the App's own tokens: your login
gets 404. No command of this step uses it.

**Command.**

```sh
setup/owner-setup.sh --step apps --reporter-key <reporter's key file> --factory-key <factory's key file>
```

The step first prints, for each App, the permissions to set, and the page where an App is
registered: `https://github.com/settings/apps/new` (GitHub, Settings, Developer settings, GitHub
Apps, New GitHub App). For each: Webhook not active, installable only on this account.

| App | Permissions | Installed on | What it leaves you with |
| --- | --- | --- | --- |
| Student login | None. Device flow on | Nobody installs it | Its client ID, which goes into the configuration as `login_client_id` (step 4). It needs no secret |
| Status reporter | Commit statuses, read and write. Nothing else | This repository only | Its private key, which this step stores in the reporter's secret with the IDs GitHub reports |
| The factory's identity | Contents, Pull requests and Issues, read and write; Commit statuses, Checks and Actions, read-only. No Workflows, no Administration | This repository only | Its private key, which stays on the factory's host: the factory has no AWS credentials to read a secret with. [`green-light.md`](../factory/green-light.md), step 7, creates this App |

**Reading each App back.** The step reads the Apps in this order, each after a `y`, through
`src/rhi/owner_apps.py`. An empty answer to an App's ID or slug skips an App that is not
registered yet, and the step can be run again.

1. The status reporter. The step asks for its App ID, and for its key file when `--reporter-key`
   did not name it. It takes this repository's name, `<owner>/<name>`, from the clone's `origin`
   remote, and asks for it when there is none. Then:

   ```sh
   env PYTHONPATH=src uv run --locked --no-dev python -m rhi.owner_apps reporter \
     --app-id <app id> --key-file <reporter's key file> --repository <owner>/<name>
   ```

   The module signs a JSON Web Token with the App's own key (`openssl` reads the key; its issuer
   is the App's ID) and reads the App with it (`GET /app`), then its installations
   (`GET /app/installations`). For each installation it mints an installation token and lists the
   repositories the installation reaches (`GET /installation/repositories`).
2. The student login App. It has no key, so it is read by its slug with an installation token of
   the status reporter (`GET /apps/<slug>`), and only once the reporter was read back. The module
   then asks GitHub for a device code with the App's client ID
   (`POST https://github.com/login/device/code`): GitHub gives one only when the App's device flow
   is on.

   ```sh
   env PYTHONPATH=src uv run --locked --no-dev python -m rhi.owner_apps login \
     --slug <slug> --app-id <app id> --key-file <reporter's key file>
   ```

3. The factory's identity, as the reporter, with `factory`, its App ID and the file
   `--factory-key` names (or that the step asks for).

For each App it prints the slug, the ID and the permissions, under the names GitHub's API gives
them, and one line that says whether they are those of section 8.6 of the design. For the reporter
and the factory's App it prints each installation: its ID, its repository selection (`selected`,
or `all`) and the repositories it reaches. For the login App it says that its device flow is on.

| App | The permissions GitHub answers with |
| --- | --- |
| Student login | none |
| Status reporter | `statuses=write` |
| The factory's identity | `actions=read checks=read contents=write issues=write pull_requests=write statuses=read` |

`write` is read and write. GitHub grants `metadata=read` by itself to an App that has a repository
permission, so the step does not count it for the reporter and the factory's App. For the login
App it does: that App has no permission at all. When the line says the permissions are not those
of section 8.6, correct them on the App's settings page (Permissions & events) and run the step
again. An App's ID and its key do not change with its permissions.

**What it refuses.**

- A reporter or a factory's App with an installation on anything other than this repository
  alone: an installation on all repositories, one that reaches another repository too, or a second
  installation, on another account. Change the installation to "Only select repositories", with
  this repository alone (GitHub, Settings, Applications, Installed GitHub Apps, Configure), and run
  the step again.
- A login App whose device flow is off: turn on Enable Device Flow on its settings page.
- A key file inside the working tree, and a link in the tree to a file outside it.
- A key that does not sign for the App's ID: GitHub refuses the token, and the step names the HTTP
  status.

A refused App stops nothing but itself: the step goes on to the next App. Nothing the step prints
holds a key, a token, a device code or the login App's client ID, which is a private value of the
configuration; and it repeats no text GitHub answered.

**The reporter's secret.** Once the reporter is read back and not refused, the step stores its
credentials, after a `y`. The installation ID is the one GitHub reported for this repository: the
step does not ask for it. When the reporter has no installation yet, nothing is stored.

```sh
env PYTHONPATH=src uv run --locked --no-dev python -m rhi.owner_secret rhi/reporter/github-app \
  --app-id <app id> --installation-id <installation id> --private-key-file <reporter's key file>
```

This writes the Secrets Manager secret `rhi/reporter/github-app`, in the region of your
credentials: it creates the secret when it is absent, and replaces its value when it exists. The
value is one JSON object with the fields `app_id`, `installation_id` (both as GitHub reported
them) and `private_key` (the text of the file). The key is read from the file, which stays where
it is, and is never printed. The reporter's stack refers to this secret by its name and does not
create it: until the secret is stored, the reporter posts nothing. To replace the key later,
generate a new one on the App's settings page and run the step again.

A dry run prints these commands with `<app id>`, `<slug>`, `<installation id>`, `<owner>/<name>`
(when the clone has no `origin` on GitHub) and `<private key file>` (when no option named one) in
place of the values. It checks where the files `--reporter-key` and `--factory-key` name are, and
opens neither.

**Check.**

- The step's line for each App says that its permissions are those of section 8.6, the reporter
  and the factory's App each show one installation, `selected`, on this repository alone, and the
  login App's device flow is on.
- The secret exists, which the step offers to check, and holds its three fields. The second
  command prints the names of the fields and no value:

  ```sh
  aws secretsmanager describe-secret --secret-id rhi/reporter/github-app --query Name --output text
  aws secretsmanager get-secret-value --secret-id rhi/reporter/github-app --query SecretString --output text \
    | jq -r 'keys | join(" ")'      # app_id installation_id private_key
  ```

- For the factory's App, `scripts/implement.sh doctor` shows `github identity` as `PASS`.

**Decision.** None of section 15. The Apps are those of sections 6.4 and 8.4 of the design and of
ADR 0001, amendment 2. That the reporter's credential can write commit statuses on this
repository and nothing else is part of the trust boundary (section 8.4; ADR 0001, amendment 4).

## 4. Write the configuration to SSM

**Needs.** A configuration file that you keep outside the working tree, for instance
`$HOME/.config/rhi/config.toml`, readable by you alone. Start from a copy of
[`config.example.toml`](../../config.example.toml) and replace every placeholder:

| Key | What it holds |
| --- | --- |
| `domain`, `hosted_zone_id` | The domain of step 2 and the ID of its hosted zone |
| `admin_email` | The address of the one admin user, which the alerts go to |
| `instructor_phone` | The phone the class-day notice also goes to |
| `github_owner`, `github_repo` | The repository the pipeline deploys from |
| `login_client_id` | The client ID of the student login App of step 3 |
| `monthly_budget_usd` | The monthly budget, in whole US dollars |
| `time_zone`, `course_end` | The IANA time zone a session's times are read and shown in, and the day the course ends |
| `pools` | An empty table for now: `pools = {}` |

The loader requires every one of these keys. Sessions have no schedule in the configuration: the
instructor books each one ([a session booked, changed and stopped](sessions.md), and "Recurring"
at the end of this page). A pool is a
`[pools.<name>]` table, which the loader checks with the pool parser; the mock pool of
`config.example.toml` is the first one added. Two keys go with the pools and may be left out: `allowed_instance_types` (by default the
instance types the pools list) and
`default_pool` (by default the only pool; with two pools or more it must be given). Each pool is
added later, by running this step again.

Three keys go with the sessions. Each is a whole number and may be left out, which reads its
default (section 17):

| Key | Default | What it sets |
| --- | --- | --- |
| `session_max_hours` | 12 | The longest a session may last, in hours: its end is at most this long after the later of its start and the moment it was booked or changed, so a session nobody remembers ends by itself (section 5.6) |
| `capacity_alarm_minutes` | 30 | The minutes a session may have fewer instances in service than it asks for before an alarm says so on the alerts topic, from 1 to 1440 (section 5.4) |
| `check_wait_minutes` | 45 | The minutes a check of the pipeline that booked a session, the verification or the weekly canary, waits for its instance. It books for twice as long, so twice this must fit in `session_max_hours` (section 8.2) |

`config.example.toml` lists every other key the loader knows, each with its default. There is no
key for a schedule or for a pool's behaviour between sessions: a pool has its session's instances
while the session is active, and none otherwise (section 5.1).

Two lists of zones may be left out too, and say where the pools launch:

- `zones`, a key of the file: the zones the VPC spans, by name, in the order of its subnets. At
  least three, no two ending in the same letter. The first three are the region's first three
  zones by name, which are the zones the VPC spans without the key, and a zone is only ever
  appended to the list: a zone moved or removed would replace subnets of the deployed VPC.
- `zones`, a field of a pool: the zones the pool's group launches in, each one of the key's. Left
  out, the group spans the first three zones of the VPC. A pool may give it only when the file
  gives the key.

A pool whose instance type one of the first three zones does not offer lists its zones: the zones
that offer the type, among them a fourth or a later zone of the key when one offers it. Until the
change that builds the network and the groups from the lists is merged, a deployment reads
neither. To see which zones the region has and which offer a type, on your terminal only:

```sh
aws ec2 describe-availability-zones --filters Name=zone-type,Values=availability-zone \
  --query 'AvailabilityZones[].ZoneName' --output text
aws ec2 describe-instance-type-offerings --location-type availability-zone \
  --filters Name=instance-type,Values=<instance type> --query 'InstanceTypeOfferings[].Location' --output text
```

**Command.**

```sh
setup/owner-setup.sh --step configuration --config "$HOME/.config/rhi/config.toml"
```

The step refuses a file inside the working tree, and a link in the tree to a file outside it.
It then runs three commands, the third after a `y`:

```sh
env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config check <file>
env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config plan <file>
env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config write <file> --accept-changes
```

The first is the configuration loader (`src/rhi/config.py`), reading the file as the pipeline
will read it: a file it refuses stops the step, with a message that names the key and never its
value. The third is the configuration writer: one String parameter per key under `/rhi/config/`,
over those that exist. It deletes none. A dry run runs the first command too, since it reads the
file and calls nothing; it shows the other two and runs neither.

**The file is the whole configuration.** The writer does not skip a key the file leaves out:
`allowed_instance_types` and `default_pool` are derived from the file's pools, every other key
takes its default, and that overwrites what SSM holds. A file older than SSM therefore reverts
every value written to SSM since, and a pool that only SSM holds is left in place, against keys
that may no longer allow it.

The second command, the plan, shows what the writing would do before you confirm it. It reads
every parameter under `/rhi/config/` with your credentials (`ssm:GetParametersByPath`) and writes
nothing. It prints one line per parameter:

| Line | What the writing does |
| --- | --- |
| `added <name>` | Creates the parameter, which SSM does not hold yet |
| `changed <name>: <old> -> <new>` | Replaces the text SSM holds. A private key (the domain, the hosted zone ID, the admin e-mail address, the instructor's phone number, the login App's client ID) is shown by its name alone, never its value |
| `unchanged <name>` | Writes the text SSM already holds |
| `kept <name>` | Leaves a parameter SSM holds and the file does not give, such as a pool only SSM holds |

It then reads what SSM would hold after the writing, as the pipeline reads it. When that does not
load, the plan prints `refused:` with the loader's message, which names a key and never a value,
and the step stops with nothing written. **Read every `changed` line before you confirm the
writing**: the step's `y` writes the changes too (`--accept-changes`). Run on its own, `write`
without `--accept-changes` writes only when every parameter is added or unchanged, and refuses
otherwise.

**When SSM was changed directly** (a value written with `aws ssm put-parameter`, or a pool added
by another file), bring your file up to date before you run this step: write what SSM holds into a
new file, which the command creates readable by you alone and refuses to write over a file that
exists, and work from that one. Keep the old file until the new one is checked.

```sh
env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config pull <new file>
```

After the plan, and before it writes any parameter, the writer checks the zones with EC2, in the region of
your credentials, which need `ec2:DescribeAvailabilityZones` and
`ec2:DescribeInstanceTypeOfferings`. It refuses the file, and writes nothing, when:

- a zone of the key `zones` is not one of the region's zones;
- the key `zones` does not begin with the region's first three zones by name;
- a zone of a pool does not offer one of the pool's instance types, its fallback types included.
  A pool's zones are its own list; without one, the first three of the key `zones`; without the
  key, the region's first three zones by name, and a region that gives the account fewer than
  three refuses the pool.

The refusal names the pool, and the zone and the instance type by their positions in the file
(the pool's third zone, its second instance type), never by name. A pool whose instance type one
of the first three zones does not offer is refused until it lists its zones.

**To change the configuration later**, edit the file and run the same command again: the plan
then shows the change you made as `changed` or `added`, and every other parameter as `unchanged`.
Other runbooks and the owner's steps of later changes use this step for that.

**Check.** The names of the parameters, not their values: one per key of the table, except
`pools`, which has a parameter per entry, `/rhi/config/pools/<name>`, holding the entry as a JSON
object: none while the table is empty.

```sh
aws ssm get-parameters-by-path --path /rhi/config/ --recursive --query 'Parameters[].Name' --output text
```

**Decision.** 10, for the domain. 1, dates, for the course end date. 6, money, for the monthly
budget. 9, for the region the parameters are written in. The first deployment of step 6 reads this configuration.

## 4b. Write the list of real values the scanner checks for

No public pattern can name your domain or the admin's address: writing the pattern would publish
the value (system design, section 10). The hygiene scanner therefore also reads a list of real
values, kept outside the repository, and reports each one as `local-value` in every scan on your
machine: the git hooks, `scripts/check.sh`, and the implement loop before each push
([`tools/hygiene/README.md`](../../tools/hygiene/README.md), "Values only the owner knows"). This
step writes that list, so that the check does not depend on your remembering to create it. The
second check of section 10, in the pipeline's synth step, looks for the same values.

**Needs.** The configuration file of step 4. No AWS credentials: the step calls nothing.

**Command.**

```sh
setup/owner-setup.sh --step values --config "$HOME/.config/rhi/config.toml"
```

The whole walkthrough runs it right after step 4, with the same file. The list is the file the
environment variable `HYGIENE_LOCAL_VALUES` names or, when it is unset, the scanner's default
file: `research-harness-inference/hygiene-values` under `$XDG_CONFIG_HOME`, which is
`$HOME/.config` by default. The step prints that path, then asks for further values, one per
line, ended by an empty line: anything else no file of the repository may hold, a student's name
for instance. Then, after a `y`:

```sh
env PYTHONPATH=src:services/common uv run --locked --no-dev python -m rhi.owner_config values <file> --list <list>
```

- It adds the value of each private key of the configuration (`domain`, `hosted_zone_id`,
  `admin_email`, `instructor_phone` and `login_client_id`: `PRIVATE_KEYS` in `src/rhi/config.py`)
  and each value you entered. The further values reach the command on its standard input, not on
  its command line.
- A value is added once, however often the step runs: one the list holds already, in any letter
  case, is not added again. The lines and the comments the list holds are kept. After a change to
  one of the private keys, run the step again: the new value is added, and the old one stays.
- The list is created readable and writable by you alone (mode `600`, its folder `700`), and a
  list that exists is set to that mode.
- It prints how many values the list holds, and never a value.
- It refuses a list whose path is inside the working tree, and a link in the tree to a file
  outside it: nothing is written, in a dry run either.
- It refuses a value the scanner could not read as one line of the list: shorter than four
  characters, or starting with `#`. The refusal names the key, or the number of the entered value.

A dry run prints the path of the list and the command, reads no answer and writes no file.

**Check.** Write one of the values to a scratch file outside the working tree, the real domain
for instance, and scan that file. The scan exits 1 and reports the file under the rule
`local-value`, with the value masked:

```sh
scratch="$(mktemp)"
cat > "$scratch"          # type the domain, then Enter and Ctrl-D: it stays out of the shell's history
python3 tools/hygiene/scan.py --paths "$scratch"      # <scratch file>:1: local-value: ...
rm -- "$scratch"
ls -l "${HYGIENE_LOCAL_VALUES:-${XDG_CONFIG_HOME:-$HOME/.config}/research-harness-inference/hygiene-values}"
```

The last command shows the list as `-rw-------`.

**Decision.** None of section 15. It is the owner-local check of section 10 of the design.

## 5. Turn on billing alerts

**Needs.** The account's root user, or a user allowed to change the billing preferences.

**Command.** None: it is a setting of the Billing console. Under Billing preferences, Alert
preferences, turn on the CloudWatch billing alerts. `setup/owner-setup.sh --step billing` prints
this. Each SNS subscription is confirmed later, from the e-mail it sends to the admin address,
when the stack that creates its topic is deployed.

**Check.** The preference shows as on. Some hours later the account publishes its billing metric,
which AWS keeps in one region whatever the endpoint's own:

```sh
aws cloudwatch list-metrics --namespace AWS/Billing --region us-east-1 \
  --query 'Metrics[].MetricName' --output text      # EstimatedCharges
```

**Decision.** None of its own. The amounts are those of decision 6, in the configuration of step 4.

## 6. Bootstrap the account, then deploy the pipeline stack once

**Needs.** The CDK CLI (`npm ci --ignore-scripts`), and credentials for the region the endpoint
lives in. [`setup/bootstrap/README.md`](../../setup/bootstrap/README.md) describes the two
policies and what they deny.

**Command.**

```sh
setup/owner-setup.sh --step bootstrap
```

It deploys the two policies, reads the account and the region from your credentials, and
bootstraps with the execution policy and the permissions boundary:

```sh
aws cloudformation deploy --stack-name rhi-bootstrap-policies \
  --template-file setup/bootstrap/policies.yaml --capabilities CAPABILITY_NAMED_IAM
aws sts get-caller-identity --query Account --output text
RHI_CONFIG=example node_modules/.bin/cdk bootstrap aws://123456789012/us-east-1 \
  --cloudformation-execution-policies arn:aws:iam::123456789012:policy/rhi-cfn-execution \
  --custom-permissions-boundary rhi-permissions-boundary --output <a temporary folder>
```

After bootstrap, deploy the pipeline stack from the same terminal, in the region where you wrote
the configuration in step 4:

```sh
RHI_CONFIG=ssm node_modules/.bin/cdk deploy RhiPipeline --lookups=false \
  -c pipeline-first-deploy=true --output "$(mktemp -d)"
```

Use `pipeline-first-deploy` for the first deployment only. CloudFormation creates the pipeline
and its pending GitHub connection. Once you authorize the connection in step 7, the first pipeline
execution adds the spike jobs during self-update. By then, CodeBuild can validate their GitHub
source credentials.

**Check.** Both read, and change nothing. The first lists `rhi-cfn-execution` and nothing else,
the second names `rhi-permissions-boundary`. The script offers both.

```sh
aws iam list-attached-role-policies --role-name cdk-hnb659fds-cfn-exec-role-123456789012-us-east-1
aws iam get-role --role-name cdk-hnb659fds-cfn-exec-role-123456789012-us-east-1 --query Role.PermissionsBoundary
```

**Decision.** 9, the region: it is the one of the credentials you bootstrap with.

## 7. Authorize the GitHub connection

**Needs.** The first deployment of step 6: the pipeline stack creates the connection, and a
connection that CloudFormation creates starts pending.

**Command.** None: authorize it once in the console (Developer Tools, Settings, Connections), and
install the AWS connector on this repository only. `setup/owner-setup.sh --step connection` prints
this.

**Check.**

```sh
aws codeconnections list-connections --provider-type-filter GitHub \
  --query 'Connections[].[ConnectionName,ConnectionStatus]' --output text      # AVAILABLE
```

**Decision.** None of section 15. That the connector reaches this repository alone is part of the
trust boundary (system design, section 8.4).

## 8. Apply the ruleset and the repository's settings

**Needs.** `gh` logged in as the repository's admin, and `jq`. These are the steps 2 and 4 of
[`green-light.md`](../factory/green-light.md): if they are done, there is nothing to run.

**Command.**

```sh
setup/owner-setup.sh --step repository
```

It offers the ruleset, secret scanning with push protection, and the no-reply address to commit
with, which you then set yourself with `git config user.email`:

```sh
bash setup/apply-ruleset.sh
gh repo edit --enable-secret-scanning --enable-secret-scanning-push-protection
gh api user --jq '"\(.id)+\(.login)@users.noreply.github.com"'
```

**Check.** As in `green-light.md`, step 4: the ruleset is `active` and refuses a probe push to
`main`, and both scanners report `enabled`. `git log --format='%an <%ae>' -1` shows the no-reply
address.

**Decision.** None of section 15.

## 9. Enter the roster

**Needs.** The students' numeric GitHub IDs and GitHub handles, your AWS credentials and their
region, and the access stack deployed by the pipeline: the admin CLI finds the tables in it by
their logical IDs, and reads the course end from the configuration of step 4.

**Alias.** Each entry has an alias: the student's metrics carry it, never the ID, and the class
dashboard projected during sessions shows it. Derive it from the handle when adding the entry,
with this rule and no judgement:

1. Lower-case the handle, and prefix `gh-` when it starts with a digit. Call that the base.
2. Try the suffixes in order: none, `-2`, `-3`, and so on. For each, take the first
   `32 - len(suffix)` characters of the base and append the suffix.
3. Use the first candidate that is neither `canary` nor a full match of `spike-[1-9][0-9]*` (the
   aliases of automation, `admin/rhi_admin/canary.py` and `admin/rhi_admin/spikes.py`), and is
   neither taken by another entry nor held back (`admin/rhi_admin/roster.py`, `hold_alias`).

The result matches the roster's rule: a lower-case letter, then up to 31 lower-case letters,
digits, `-` or `_`. For example, `Example-Student` gives `example-student`, or
`example-student-2` when that one is taken, and `42example` gives `gh-42example`.

An existing entry keeps its alias. It changes only if the entry is removed and added again, which
revokes the student's keys and asks them for a new `rhi login`.

**Notice first.** Give the students the revised privacy notice (`docs/privacy-notice.md`), filled
in and signed, before the class dashboard is first projected: it says that the class sees usage
by alias, and that the alias is the GitHub handle.

**Command.** The admin CLI, `admin/rhi_admin/main.py`. `setup/owner-setup.sh --step roster` prints
the commands and offers the last two. The roster is never written to the repository.

```sh
admin=(env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main)
"${admin[@]}" roster add <github-id> <alias>          # 4 concurrent requests; or --limit N
"${admin[@]}" canary                                   # once, before the pipeline's verification is merged
"${admin[@]}" roster list
```

`roster set <github-id> --limit N` changes a student's limit on the entry and on each of their
active keys; the gateway applies it within a minute. `roster remove <github-id>`
removes a student and revokes their keys; their alias is held back from any other entry for 91
days, while what was written under it is kept, so a student put back on the roster takes another
alias. `key issue <github-id>` issues a key without a login,
when GitHub's 50 confirmations an hour run out, and prints it once; `key revoke <github-id>`
revokes every key of a student.

The canary command puts the pipeline's verification on the roster, under the alias `canary`, and
writes its key into the Secrets Manager secret `rhi/canary-key`, creating the secret if it does not
exist. It never prints the key. Running it again replaces the key.

**Check.** `roster list` shows each student, and `canary`, with their limit. The
secret exists:

```sh
aws secretsmanager describe-secret --secret-id rhi/canary-key --query Name --output text
```

**Decision.** None of section 15.

## Agent hosts: before a first host

Agent hosts add steps to what the owner does once
([agent hosts design](../design/agent-hosts.md), section 8.6). Its steps 1 to 5 come before a first
host, the hosts fixture's included, and are given here under the same numbers, as hosts steps 1 to
5. Each needs the account, so no agent can do or check it.

**`setup/owner-setup.sh` runs none of them.** Run each by hand, from a shell no agent runs in, with
credentials for the account and the region the endpoint lives in. The script's steps 1 to 9 do not
change.

The other steps of that section are not here. Steps 6 and 7, the alarms arriving and the emergency
drain, wait for the phase that builds the alarms and the runbook. Step 9, the decisions, is the
ADR's and the spikes'. Step 8, the spikes, is run as each spike's own issue says: the end of this
section says only what it needs on your machine.

**The issues.** A step names an issue by its backlog ID, which the first line of the issue's body
carries: E10-03 asks for these five steps, E10-12 adds the image the hosts stack builds, E10-19 is
the script of spike S13, E10-20 is spike S15, and E10-22 closes spike S13.

**Recording a result.** The rule of this page holds here: no real value goes to GitHub, and
neither does anything AWS prints. This section adds one rule: it names no region, not even as a
placeholder. No command below takes one. Each reads the region from your credentials, as "The
region and the sign-in" says for the AWS CLI.

A result is recorded on the GitHub issue that asks for the step, in the comment that discharges its
owner item. It is one outcome of this list, written by hand, and nothing else:

| Outcome | What it records |
| --- | --- |
| `done` | The quota of hosts step 1 shows the value asked for; the date of hosts step 3 is recorded where it belongs |
| A zone by its position | A zone of hosts step 2: the first, the second and so on in the order of the private subnets' zones, as many as there are, never its name |
| A date | The date the notice of hosts step 3 gives |
| A number of minutes | The idle limit of hosts step 4 |
| `present` or `absent` | An instance type in a zone (hosts step 2), a maximum session duration (hosts step 4), the role (hosts step 5). Also `absent` for a notice not found yet (hosts step 3), which leaves that step open |

Never the text AWS printed: no account, no ARN, no ID, no zone name, no region. Read the output on
your terminal, then write the outcome yourself.

### Hosts step 1. Raise the quota of standard instances

**Needs.** The account's Service Quotas, with the right to ask for an increase, and read access to
CloudWatch for what the account has in use. The class cap the hosts are configured with, and the
instance type of their image's builds. The quota is per region.

The hosts' family runs under another quota than the GPU pools of step 1: "Running On-Demand Standard
(A, C, D, H, I, M, R, T, Z) instances", counted in vCPUs. A new account may run 5
([evidence](../design/evidence.md), E40). The request is 112 vCPUs at the defaults:

- the class cap, the most vCPUs the hosts of the class may hold at once: 96 at the defaults;
- what else runs under the same quota, 16 at the defaults for the two together: the mock pool's
  instances, and an image's build instance and test instance.

Neither number is copied from this page: each part is set as follows.

**The class cap.** It is `max_vcpus` (agent hosts design, sections 5.5 and 17). Take the value the
hosts are configured with: 96 is its default, and a class of another size has another cap. When
the cap changes later, the request changes by as much, and this step is done again.

**What else runs under the quota.** The 16 is a round number, and neither a floor nor a ceiling:
it is set from what the account shows in use. The account seldom shows its two parts at once, so
each is worked out on its own and the two are added.

**The mock pool's instances.** This prints a line for each of the last fourteen days (UTC) on
which the account ran anything under this quota: the day, then the most vCPUs it had in use at
once that day.

```sh
aws cloudwatch get-metric-statistics --namespace AWS/Usage --metric-name ResourceCount \
  --dimensions Name=Service,Value=EC2 Name=Type,Value=Resource Name=Resource,Value=vCPU \
    Name=Class,Value=Standard/OnDemand \
  --start-time "$(date -u -d '14 days ago' +%F)T00:00:00Z" --end-time "$(date -u +%FT%TZ)" \
  --period 86400 --statistics Maximum \
  --query 'sort_by(Datapoints,&Timestamp)[].[Timestamp,Maximum]' --output text
```

The reading is the highest number among the days that count. A day counts when:

- a session ran the mock pool with as many instances as it is ever booked for. The pipeline's
  verification books one, and the pool's `max_instances` allows more: a day that only saw a
  deployment shows less than the pool can run;
- no image of the hosts stack was built on it. No day holds a build until the change that adds
  the image (E10-12) is merged; after that, a deployment that changes the image builds one;
- no host ran on it. There is none before a first host, and hosts are the class cap's part.

When no day counts, book a session on the mock pool for its `max_instances`, stop it, and read
again. The reading holds whatever else the account runs under this quota as well, which is right:
it all counts against the quota.

**An image's build and test instances.** They are added to the reading in every case, and never
taken as being in it. A build lasts minutes, in a deployment, and the account shows it only while
it runs: a day's highest number holds it only if the build ran at the moment the pool was at its
most, which is why a day with a build does not count above. Add the vCPUs of one build instance
and of one test instance, of the instance type the hosts stack gives its image's builds. That type
is in the change that adds the image (E10-12), from its pull request on, so the sum does not wait
for the merge. Count both instances, though the test instance starts after the build instance has
ended: an instance that was just terminated still counts against the quota for a while (evidence
E40).

**The request** is the class cap, plus the reading, plus the build instance's vCPUs and the test
instance's. At the defaults that is 96 and 16, so 112. Ask for the sum, whatever it comes to: less
than 112 when it is less, more when it is more. Do not round it up, and ask no higher than needed.
The quota is the bound on number of the trust boundary (agent hosts design, section 8.4): it holds
whatever the hosts' functions do, a hosts API that was taken over included.

**Command.** Look the quota's code up by its name, then ask, as step 1 does for the G family, with
the sum worked out above as the value: 112 at the defaults.

```sh
aws service-quotas list-service-quotas --service-code ec2 \
  --query "Quotas[?QuotaName=='Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances'].[QuotaCode,Value]" --output text
aws service-quotas request-service-quota-increase --service-code ec2 \
  --quota-code <quota code> --desired-value <vCPUs>
```

**Check.** While the request is open, its status, with the first check of step 1 and this quota's
code. Done when the first command above, `aws service-quotas list-service-quotas --service-code
ec2` filtered on the quota's name, shows the value asked for.

**Record.** `done`, on the issue that asks for these steps (E10-03). Not the value, and not the
request's ID.

**Decision.** 16 of the agent hosts design (its section 15), the numbers: the class cap and the
quota request follow the class's size.

### Hosts step 2. See the four instance types in each zone

**Needs.** Read access to EC2, and the network stack deployed by the pipeline, as step 9 needs the
access stack: the zones are read from the private subnets themselves, which that stack holds, and
the hosts launch in those subnets.

Do not take the zones from the configuration of step 4. Its key `zones` names them, but the first
three subnets are in the first three zones CloudFormation listed for the account when it created
them, which are not always the region's first three by name: what counts is where the subnets are.
The CDK names each private subnet after its position, `PrivateSubnet1` for the first zone,
`PrivateSubnet2` for the second and so on, and that number is the position a result is recorded
under.

**Command.** It reads the zone of each private subnet of the endpoint's VPC, then the offerings
with the command of step 4 for a pool's type, here for the hosts' four types, `m7i-flex.large`,
`m7i-flex.xlarge`, `m7i-flex.2xlarge` and `m7i-flex.4xlarge`. It prints four lines for each private
subnet, in the order of the positions, and no zone's name:

```sh
subnets="$(aws ec2 describe-subnets \
  --filters 'Name=tag:Name,Values=Rhi/Network/Network/Vpc/PrivateSubnet*' \
  --query "Subnets[].[Tags[?Key=='Name'].Value|[0],AvailabilityZone]" --output text)" &&
offered="$(aws ec2 describe-instance-type-offerings --location-type availability-zone \
  --filters Name=instance-type,Values=m7i-flex.large,m7i-flex.xlarge,m7i-flex.2xlarge,m7i-flex.4xlarge \
  --query 'InstanceTypeOfferings[].[Location,InstanceType]' --output text)" &&
[ -n "$subnets" ] &&
printf '%s\n' "$subnets" | sed 's/^.*PrivateSubnet//' | sort -n | while read -r position zone; do
  for type in m7i-flex.large m7i-flex.xlarge m7i-flex.2xlarge m7i-flex.4xlarge; do
    if printf '%s\n' "$offered" | grep -q "^$zone[[:space:]]$type\$"; then
      echo "zone $position: $type present"
    else
      echo "zone $position: $type absent"
    fi
  done
done || { echo "not read" >&2; false; }
```

A line is `zone 3: m7i-flex.4xlarge absent`: the zone of the third private subnet does not offer
that type. A zone that holds no private subnet has no line, whatever it offers.

When a read failed, or the account holds no such subnet, the command prints `not read` and no
line, and fails. That is not a result. Until the pipeline has deployed the network stack there is
no private subnet to read, and the step waits for it.

**Check.** Done when every line says `present`, and the lines cover every private subnet: four
for each, so twelve for three zones and sixteen for four. The positions run from 1 to the number
of zones the VPC spans, which is the number the key `zones` of step 4 lists, and three without the
key.

**Record.** On the issue that asks for these steps (E10-03), for every zone of the private subnets
by its position, the first to the last, whether it offers each of the four types: `present` or
`absent`, four outcomes for each zone. For example, for the second zone: `large` present, `xlarge`
present, `2xlarge` present, `4xlarge` absent. Never a zone's name: its position says which one to
whoever can read the account's subnets, and to nobody else.

A type that a zone does not offer is recorded as `absent`, and the step is then not done. The
comment says so and discharges nothing: the step stays open until the hosts' design says what a
launch does about a zone that lacks a size (its section 5.4), or the command shows the type there.

A zone appended later to the key `zones` adds a private subnet: run the command again then, and
record the new position.

**Decision.** None of its own. Whether the family has capacity in those zones on a class day is
not something an offering shows (agent hosts design, section 5.4).

### Hosts step 3. Read the notice on Session Manager's signed data channel

**Needs.** The console, and in it the account's AWS Health dashboard.

**Command.** None: it is an observation. AWS's Session Manager plugin signs the opening of a
session's data channel since its version 1.2.764.0, and AWS has said that it will stop supporting
earlier versions. No public page of AWS gives the date from which an unsigned opening is refused
(evidence E37): AWS tells each account in a notice. In the Health dashboard, under the account's
own health, look for that notice among the scheduled changes, the other notifications and the
event log.

**Check.** Done when the notice is read and the date it gives is known: the date from which
Session Manager refuses a data channel that is opened unsigned. Without that date the step is not
done.

**Record.** The date, with decision 14 of the agent hosts design (the access path, its section
15), on the issue that closes spike S13 (E10-22), which asks for it. Then, on the issue that asks
for these steps (E10-03), `done`. Nowhere the notice's text, its title or its identifier.

An account that shows no such notice has no date to record. Write `absent` on the issue that asks
for these steps, which says that the notice was looked for and not found, and discharges nothing:
the step stays open, and the dashboard is read again before decision 14 is given.

**Decision.** 14 of the agent hosts design: the hand-off of a session rests on what the service
accepts, and until when (its section 6.2).

### Hosts step 4. Read Session Manager's preferences for the account

**Needs.** Read access to Systems Manager, and `jq`. The step reads, and changes nothing.

**Command.** Session Manager keeps an account's preferences, for one region, in the document
`SSM-SessionManagerRunShell`. The document exists once preferences were saved. First, whether the
account has it: this prints `1` when it does and `0` when it does not.

```sh
aws ssm list-documents --filters Key=Name,Values=SSM-SessionManagerRunShell \
  --query "length(DocumentIdentifiers[?Name=='SSM-SessionManagerRunShell'])" --output json
```

On `0` there is nothing more to read, and both defaults hold: an idle limit of 20 minutes, and no
maximum session duration (evidence E37). On `1`, read the two settings that matter to a host's
connection:

```sh
content="$(aws ssm get-document --name SSM-SessionManagerRunShell --document-format JSON \
  --query Content --output text)" && printf '%s\n' "$content" | jq -r '
  (.parameters // {}) as $parameters
  | def minutes:
      (. // "" | tostring)
      | gsub("\\{\\{ *(?<name>[^ {}]+) *\\}\\}";
          $parameters[.name].default // error("a parameter has no default") | tostring)
      | if test("^[0-9]*$") then . else error("not a number of minutes") end;
    (.inputs.idleSessionTimeout | minutes) as $idle
  | (.inputs.maxSessionDuration | minutes) as $maximum
  | "idle limit: \(if $idle == "" then "20, the default" else $idle end)",
    "maximum session duration: \(if $maximum == "" then "absent" else "present, \($maximum)" end)"
' || { echo "not read" >&2; false; }
```

It prints two lines, each a number of minutes or what stands for none:

- `idle limit` is the document's `idleSessionTimeout`: Session Manager ends a session with no
  activity after that time. It is 20 minutes by default and 60 at most (evidence E37), and an
  empty field is the default.
- `maximum session duration` is the document's `maxSessionDuration`, the longest a session may
  last. There is none by default, and an empty field is none. One that is set would cut a long
  connection, busy or not.

A document may give a setting as a reference to one of its parameters, `{{name}}`: the command
prints the parameter's default, which is what a session gets.

When the document was not read, or holds a setting the command does not understand, the command
prints `not read` and neither line, and fails. That is not a result: no default is to be assumed
from it. Read the two settings in the console instead, in the Preferences tab of Session Manager:
the idle session timeout, in minutes, and whether a maximum session duration is enabled. The tab
shows what is in effect in every case, the defaults of an account with no document included.

**Check.** Both are read, from the two lines or from the tab: the idle limit as a number from 1 to
60, and whether a maximum session duration is set.

**Record.** On the issue that asks for these steps (E10-03), two outcomes: the idle limit as a
number of minutes, and the maximum session duration as `present` or `absent`. Then give the idle
limit, in minutes, to the run of spike S13's script (E10-19), which measures whether a quiet
connection outlasts it.

**Decision.** None of its own. Spike S13 may ask to raise the idle limit to 60 minutes (agent hosts
design, section 13): that is a later change of the preferences, and not part of this step.

### Hosts step 5. Read whether the account holds Image Builder's service-linked role

**Needs.** Read access to IAM. **Do it before the first deployment that builds the hosts' image**:
before the change that adds the image to the hosts stack (E10-12) is merged, since a merge to
`main` is a deployment.

**Command.** It prints a count and nothing else: `1` when the account holds the role, `0` when it
does not.

```sh
aws iam list-roles --path-prefix /aws-service-role/ \
  --query "length(Roles[?RoleName=='AWSServiceRoleForImageBuilder'])" --output json
```

**Check.** The command printed `0` or `1`, and no image of the hosts stack was built before it
ran.

**Record.** `present` or `absent`, on the issue that asks for these steps (E10-03). The same
outcome is then repeated as a row of spike S15's record (E10-20).

Image Builder creates this role at an account's first image, unless the image names an execution
role. The hosts' image names one so that none is needed, and the permissions boundary denies the
deployment the creation of a service-linked role (agent hosts design, sections 4.2 and 8.4;
evidence E39). Spike S15 reads whether a deployment created the role all the same, which means
something only if the role was not there before. An account that already holds it proves nothing:
record `present`, and S15's record says so.

**Decision.** None of section 15 of the agent hosts design. It is the condition of spike S15's
question on the role (its section 12, "Validation spikes").

### What the spikes need on your machine

Step 8 of section 8.6: the owner runs the spikes S12 to S16 from a checkout, with the owner's own
credentials. They need two programs on your machine that the script's steps do not:

- AWS's Session Manager plugin, at version 1.2.764.0 or later: the first version that signs the
  opening of the data channel, and the oldest that AWS supports (evidence E37).
  `session-manager-plugin --version` prints the version.
- an SSH client: `ssh -V` prints its version.

Each spike's own issue says how it runs.

## Recurring: book each session ahead of its class, and stop it after

The nine steps are done once. One task comes back with every class (section 8.6): **book each
session ahead of its class, and stop it when the class is over.** Nothing starts by itself: a pool
has instances only while a session is active on it, and a request never starts one (section 5.6).

**Needs.** Step 9 done, your AWS credentials and their region, and the pool's `max_instances`
covered by the quota of step 1. The admin CLI, under the name the runbooks give it:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

**Command.** Hours before the class, book the pool: a number of instances and an end, here two
instances until 18:00 in the configuration's `time_zone`. The start of a session is when its
instances are asked for, and AWS may take half an hour or more to give a GPU instance (section
5.4), so the hours before the class are what booking ahead buys, and they are paid for:

```sh
rhi_admin session start 2 --until 18:00
```

When the class is over, stop the session. The end gives the GPUs back; a session that is not
stopped ends by itself at its end, at most `session_max_hours` after it was booked:

```sh
rhi_admin session stop
```

**Check.** Before the class, the session reads `active` and `in_service` reads the number booked;
after the stop, the session reads `none` and, within about eleven minutes, `in_service` reads zero:

```sh
rhi_admin session status
```

The runbook [a session booked, changed and stopped](sessions.md) has the whole of it: the checks of
the day before, a session changed during a class, and what students see. A session that stays
short of its instances is the runbook [a session short of capacity](capacity-failure.md).

**Decision.** 13, capacity: the instructor books each session, and nothing scales by load. 5,
class size, for the number of instances a class books.
