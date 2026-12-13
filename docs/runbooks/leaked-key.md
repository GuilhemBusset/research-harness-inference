# A leaked key

Over a term, a student will probably leak a key: pushed in a homework branch, pasted in a chat,
left in a harness's settings file (system design, section 13). A leaked key gives two things in
that student's name, and nothing else:

- **Inference.** The gateway serves a key only on a pool whose session is active (section 5.6;
  runbook [a session booked, changed and stopped](sessions.md)), and a request never starts an
  instance, so outside a session a leaked key gets `no_session` and costs nothing. During every
  session it works like any other key.
- **The student's agent hosts** (agent hosts design, section 6.4). The key commands them, in or
  out of a session: whoever holds it can launch hosts in the student's name, up to the student's
  maximums, move their ends and remove them. Each host runs, and is billed, until its end, at
  most eight hours after its launch.

The key works until it is revoked or until it expires at the course end: revoke it at once,
whether a session is active or not. Revoking it is the fix. A revoked key stops giving inference
within 60 seconds, which is the gateway's lookup cache (section 6.4); the hosts API reads the key
with no cache, so it stops commanding hosts at once. The revocation also ends the student's hosts
within about two minutes (Act, step 1).

This runbook shows no key, not even an invented one: the hygiene scanner refuses anything shaped
like one. A key starts with the prefix `rhi_`, followed by random characters and a checksum.

Revoking needs only the admin CLI. Reading the dashboards and logging in again assume the public
HTTPS listener is on, which it is not by default.

**How the steps are written.** A command of this repository (`rhi`, `rhi_admin`, or a script of
the repository) is in a code block and is checked by `tests/unit/test_runbooks.py`. A change to the
configuration in SSM is an edit of your configuration file, kept outside the working tree, followed
by the configuration step of `setup/owner-setup.sh`; this runbook needs none. Anything else (the
AWS console, GitHub, Grafana, `aws`, `gh`, `git`) is written out in full and is tested only by
walking through the runbook.

The admin CLI is run from the repository's root, with your own AWS credentials. The code blocks
call it `rhi_admin`; define that name once in your shell:

```sh
alias rhi_admin='env PYTHONPATH=admin:services/common:services/issuer:src uv run --locked --no-dev python -m rhi_admin.main'
```

The admin commands name a student by their numeric GitHub ID, the key of the roster. `1234567` in
the code blocks below is an example: replace it with the student's own ID, as `rhi_admin roster
list` prints it.

## When

A leak is noticed in one of these ways:

- **A scanner or a person finds a key.** A string that starts with `rhi_`, followed by random
  characters, in a repository, a branch, a pull request, an issue, a gist, a chat or a screenshot.
  The checksum lets a secret scanner tell a key from text that only starts the same way. A key
  that is public anywhere, even for a moment, even in a commit that was later removed, counts as
  leaked: the history keeps it.
- **A student says so:** they pushed their harness's settings, or lost a laptop with the CLI on it.
- **Usage that does not fit the student.** On the students dashboard, an alias asks for far more
  than its owner could, or asks while its owner is not in the class.

A key that only expired at the course end is not a leak: there is nothing to revoke.

## Check

1. **Whose key it is.** A key does not name its student, and the clear key is in no table: the keys
   table holds only its SHA-256. When the student reported it as their own, the student is known.
   Where the key was found is only a lead: a repository, a chat or a file can hold a key someone
   else pasted there (a teammate's, a classmate's that was copied, a fork of another student's
   work), so its owner is not, by that alone, the key's owner. Ask the person whose repository or
   message it is whose key it is, and where it came from; check it with that student, and with the
   usage of Check, step 2, which shows whose alias asks when the key is used. While the owner is
   still uncertain, revoke the keys of each student it could be (Act, step 1), without waiting: a
   key left working costs more. Each of those revocations costs its student a new login, and also
   ends every host of theirs within about two minutes, with whatever they had not pushed from it
   (Act, step 1): tell each of them so (Act, step 2). Find each student's GitHub ID and alias on
   the roster:

   ```sh
   rhi_admin roster list
   ```

   The first column is the GitHub ID that the commands below take; the second is the alias, the one
   name of a student the dashboards show (section 6.6).

2. **What the key spent.** In Grafana, open the dashboard "Students". Each panel has one series per
   alias and pool: "Requests, a second", "Input tokens, a second, cached or not", "Cached input
   tokens, a second", "Output tokens, a second", "Tokens of token counts, a second", and "Errors by
   cause, a second". Set the time range to start before the moment the key could first have
   leaked (the date of the commit that holds it, for instance) and look at the student's alias:
   these panels show *when* the alias asked, as rates a second, not how much it asked in all.

   For a total over the range, use Grafana's Explore on the Prometheus data source, keep the same
   time range, and run, with the student's alias in place of `ALIAS` and the family of the
   quantity you want (`requests`, `input_tokens`, `cached_input_tokens`, `output_tokens`,
   `counted_tokens`) in place of `output_tokens`:

   ```text
   sum by (pool, alias) (increase(rhi_gateway_student_output_tokens_total{alias="ALIAS"}[$__range]))
   ```

   The `increase` is taken on each series first, each gateway task's apart, and only then summed:
   a task's counters restart from zero when it starts, and summing first would hide that. Choose
   the "Instant" query type to get one number per pool for the whole range. Prometheus
   extrapolates at the edges of the range, so the result is an estimate.

   It can also undercount, down to nothing. A gateway task creates an alias's series for a pool
   only when it counts that alias's first request there, so the first sample of a series already
   holds that request, and `increase` sees no change from it: a single request, or the first
   request of each task, can be missing from the total. A zero or an empty result therefore does
   not show that the key was not used. When the result is zero, empty or small, cross-check with
   the gateway's own log, which holds one record per request with the alias, the pool, the time and
   the tokens, and no prompt: in the AWS console, open CloudWatch, then Logs Insights, select the
   log group `/rhi/gateway`, set the same time range, and run, with the student's alias in place
   of `ALIAS`:

   ```text
   filter alias = "ALIAS"
   | stats count(*) as requests, sum(output_tokens) as output by pool
   ```

   The log substantiates how many requests the alias made, when, and the output tokens; not the
   input. A record's `input_tokens` is a generation's input for a generation, but for a token count
   (`POST /v1/messages/count_tokens`, which generates nothing) it is the count asked, and the
   record has no field that tells the two apart: a generation of 5,000 input tokens and a token
   count of 900 sum to 5,900 in the log. Do not add up `input_tokens` from the log. For the input,
   take the dashboard's two families apart, `input_tokens` for generations and `counted_tokens` for
   token counts, and report them to the student apart. The requests the log counts include token
   counts too, which also produce no output.

   When the hours matter, list each request instead:

   ```text
   filter alias = "ALIAS"
   | fields time, pool, input_tokens, output_tokens, status, cause
   | sort time asc
   ```

   The log group keeps each record for 90 days (section 6.6): older requests are no longer in it.

   Read what the panels show as an indicator, never as proof of who sent a request. The dashboard
   counts by alias, not by key, and the student's own key and the leaked key draw under the same
   alias and pool: a student with two installations (section 6.4) also has the usage of both in
   one series. Usage outside the class's hours, or on days the student says they did not work,
   is a sign that the key is used by someone else; it does not show it, and it does not say which
   requests were whose.

3. **What the key did with hosts.** The student's hosts that run now, with every other host:

   ```sh
   rhi_admin host ls
   ```

   One line for each host: the student's alias, the host's name, its size, its state (`launching`,
   `ready` or `ending`), its age and the minutes it has left. Read the lines of the student's alias.
   A host the student does not know of, or more hosts than they use, is a sign that someone else
   holds the key.

   What the key did since the leak is in the hosts API's log, `/rhi/hosts/api` (in
   `src/rhi/hosts/api.py`): one line for each launch (`"act": "launch"`), each change of end
   (`"act": "set"`), each removal (`"act": "rm"`) and each connection (`"act": "connect"`). Each
   line holds the alias, the host's name, the size, the instance's ID, the private address and the
   time, in seconds since the epoch (agent hosts design, section 6.6); a `set` or `rm` line holds the instance's ID and the private
   address only once the host has them, and has neither for a host still `launching` without an
   instance. A `set` line says that the end changed, and when: it does not hold the new end, so it
   does not say whether the end was moved later or earlier; `rhi_admin host ls` shows the minutes
   each host has left now. With your own AWS credentials, in the region of the endpoint,
   with the student's alias in place of `<alias>` and the time the key could first have leaked, in
   UTC (`2026-03-02T14:05:00Z`, for instance), in place of `<since>`:

   ```sh
   aws logs tail /rhi/hosts/api --since <since> \
       --filter-pattern '{ ($.alias = "<alias>") && (($.act = "launch") || ($.act = "set") || ($.act = "rm") || ($.act = "connect")) }'
   ```

   A `connect` line says that, at that time, for whoever presented the student's key, the hosts
   API pushed the caller's SSH key to that host and started a session to it: a key push and a
   session start. The API writes the line before it signs the session's address and answers
   (`services/hosts/rhi_hosts/api.py`), so the line alone proves neither that the caller received
   the session nor that a login followed, and nothing records what was typed or run (section
   6.6). A connection is opened by the key alone, with no confirmation before it (decision 18,
   answered by the owner on 2026-12-10: the key alone): so a `connect` line at an hour the student
   did not connect means that someone else may have had a shell on that host, where whatever the
   student had signed in to was within reach (Act, step 3).

   Launches the student did not make, changes of end they did not make, removals they did not ask
   for, or connections they did not open are signs of the key's use, never proof of who sent them:
   the API knows the key, not the person. The lines name the student and their hosts' addresses: read them in your terminal, and
   paste them nowhere, the student's message included. The log group keeps each line for 90 days
   (section 6.6): older acts are no longer in it.

4. **Do not wait for the reading to revoke.** The readings of steps 2 and 3 are for what you tell
   the student, not a condition of acting: a key that is public is revoked whatever it has spent
   or launched.

## Act

1. **Revoke every key of the student.** The command revokes each of their keys, on every
   installation, whether or not the student is still on the roster, and prints how many it revoked:

   ```sh
   rhi_admin key revoke 1234567
   ```

   Each revoked key may still work for up to 60 seconds: the gateway keeps each lookup for 60
   seconds (section 6.4), so a gateway task that looked the key up just before the revocation keeps
   accepting it until that lookup expires. A request accepted through the cache, once its body has
   arrived, first writes its reservation against the student's budget, then has its key read again
   past the cache; when the key is revoked by then, the gateway withdraws that reservation and
   refuses the request, so it reaches no engine. Nothing makes the 60 seconds shorter; they bound
   the exposure.

   Run the revocation a second time now, before you tell the student anything and before any new
   key can be issued to them (step 2): it revokes only keys that are not revoked yet, so it prints
   that it revoked 0 keys. A number above 0 means a login stored a key between the two runs, and
   that key is revoked too; run it again until it prints 0. Never run it after the student has
   logged in again or been sent a key with `rhi_admin key issue`: it would revoke that replacement
   key as well.

   ```sh
   rhi_admin key revoke 1234567
   ```

   When the student is to lose access altogether rather than log in again, remove the entry
   instead, which revokes their keys as well:

   ```sh
   rhi_admin roster remove 1234567
   ```

   **The revocation also ends the student's hosts** (agent hosts design, section 6.3). Before it
   revokes a key, `rhi_admin key revoke` and `rhi_admin roster remove` raise the student's
   revocation generation, a count kept for each student in the keys table, and they revoke the
   hosts' own inference keys with the student's. The removal also marks the student's seat
   draining and asks the sweeper for a run, and says what came of it in its last two lines. The
   sweeper then ends every host whose generation is not the current one, those still `launching`
   included, within about two minutes: from the run the removal asks for, or, for a revocation,
   from its next scheduled run, within a minute. A host launched before the revocation never
   obtains a key after it: its enrolment checks that the generation has not moved. Nothing more is
   needed to end them; Verify, step 2, sees them gone.

2. **Tell the student,** in the course's private channel, never in the place where the key leaked:

   - their keys were revoked, every installation's, and why; what the dashboard shows their alias
     spent since the leak, if anything looked wrong (Check, step 2): numbers of tokens, not money,
     and nothing the student owes, with the input of generations and the tokens of token counts
     given apart, never added together;
   - that their agent hosts were ended with the revocation, every one of them, and that whatever
     they had not pushed or copied elsewhere from those hosts is lost: a host's disk is deleted
     with it (agent hosts design, section 5.6). A student whose keys alone were revoked launches
     new hosts once they have logged in again;
   - to log in again on each installation they use, which issues a new key there (the endpoint is
     stored from their first login):

     ```sh
     rhi login
     ```

     Logins are limited to 5 keys per student per UTC day by default. If the student is refused
     for that limit, issue the key yourself; the command prints it once, and you send it to them in
     the private channel, never anywhere else:

     ```sh
     rhi_admin key issue 1234567
     ```

   - to remove the key from where it leaked: delete the file or the message. In a repository,
     removing the file in a new commit leaves the key in the history; the revocation is what makes
     it harmless, so rewriting history is not required for this key;
   - to keep the key in the CLI's store and fetch it through the harness's key helper, which
     `rhi login` configures, rather than pasting it into a settings file that gets committed;
   - if they suspect a key was taken from their machine rather than pushed, they can revoke every
     key of theirs themselves, from any installation, with a fresh device flow, then log in again:

     ```sh
     rhi revoke --all
     ```

3. **Then the student revokes what was signed in on those hosts, a GitHub token or a model
   subscription's session, at its issuer: whoever held the key could open a shell where those
   were** (agent hosts design, sections 6.4 and 9). Tell the student so in the message of step 2,
   whatever Check, step 3, showed: no `connect` line of a stranger is not proof that none came,
   since the API knows the key and not the person, and a token read on a host outlives the host
   that the revocation ended.

   - **GitHub:** the student deletes, in their GitHub account's settings, each token they used on
     those hosts (a fine-grained token, as the student guide recommends, or any other), and revokes,
     under their authorized applications, each tool they signed in with a device flow there. A new
     host gets a new token.
   - **A model subscription:** the student signs out, at the provider's own account page, every
     session they signed in to from those hosts, or every session when they cannot tell which.

   None of these is in the course's account: the platform brokers no GitHub or model credential
   (decision 4), so only the student can revoke them. Ask the student to confirm, in the private
   channel, that it is done.

## Verify

1. **The keys are revoked, and the replacement key is not.** This check writes nothing, so it
   leaves a replacement key valid, whether from a new login or from `rhi_admin key issue`. Export
   what is kept of the student and read its list `keys`, each with its `issued_at`,
   `expires_at` and `revoked_at`, in seconds since the epoch:

   ```sh
   rhi_admin privacy export 1234567
   ```

   Every key issued before the revocation of Act, step 1 has a `revoked_at` that is a time; a key
   issued after it, the replacement or the key of a host launched since, has `revoked_at` `null`.
   The list holds the keys of the student's hosts too, each host's own inference key, issued at
   the host's enrolment, and it does not say which key is a host's: each host key of before the
   revocation reads revoked like the student's own keys, so no key issued before the revocation
   may read `null`. The export holds the student's data (their usage rows and log
   records as well): read it in the terminal and keep no copy of it. A student removed from the
   roster cannot be exported; for them the second run of the revocation in Act, step 1, which
   printed 0, is the check, and no key can be issued to them any more.

2. **No host of the student is left,** about two minutes after the revocation of Act, step 1:

   ```sh
   rhi_admin host ls
   ```

   No line of the student's alias. A host of theirs still listed as `ending`, with 0 minutes left,
   is being ended: read again a minute later. A host of theirs still listed after that, in any
   state, is one the sweeper does not end: go to the runbook
   [the sweeper is not running](sweeper-not-running.md). A host of theirs listed again later, after
   a new login, is one they launched with their new key.

3. **The leaked key no longer works.** The proof is step 1: every key the student held is revoked
   in the keys table, and the gateway refuses a revoked key once its 60-second lookup has
   expired. The dashboard is not the proof. A revoked key's requests are refused before the
   gateway accepts the key, so they carry no alias and draw on no student's series, but a request
   accepted before the revocation can still finish, and count, a little after it. And once the
   student logs in again, their new key draws under the same alias: the alias then shows the
   student's usage and nothing else of a revoked key, but it never says who sent each request.
   If the usage under the alias still looks wrong a few minutes after the student has logged in
   again, start again from Check: another of their keys, or the new one, may be leaking.

4. **The student is back.** The student confirms that `rhi login` succeeded on each of their
   installations and that their harness works during the next session.

Walked through on the deployed system: 2026-11-27, with a test roster entry and keys the admin CLI issued to it, in place of a student's login; Check 2's dashboard and Verify 4 were not walked; the hosts' steps (Check 3, Act 1's end of the hosts, Verify 1's host keys and Verify 2) on 2026-12-13, on a test roster entry with a test host, which left the rows about two and a half minutes after the revocation; Check 3's connection lines on 2026-12-13, with a host launched with launches open to the canary; Act 3, the revocation upstream, was read and not walked, since a test entry signs in to no GitHub account or model subscription.
