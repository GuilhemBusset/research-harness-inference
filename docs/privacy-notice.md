# Privacy notice: the course's inference endpoint

This notice tells students of the course what the inference endpoint records about them, where,
for how long, and how to get a copy or have it deleted. It follows the system design, sections
6.4 and 6.6.

Values in `[[double brackets]]` are the owner's to fill in (decision 9 of the design, section 15).
This file keeps them as placeholders, because the region and the owner's details stay out of the
public repository: the owner fills them in and signs the copy given to students.

## Who is responsible

The controller of this data is `[[controller's name, to be filled in by the owner]]`, who runs
the endpoint for the course. Contact: `[[contact address, to be filled in by the owner]]`.

## What is recorded

- **Your login.** You sign in with your GitHub account. The course roster keeps your numeric
  GitHub user ID and an alias, which is your GitHub handle in lower case (or a close variant when
  it does not fit). It keeps no name and no e-mail. The API key you receive is stored only as a
  hash.
- **Usage metadata, per student.** For each request: your roster alias, when, which model pool
  and route, the token counts, timings, the status and the cause of a failure.
- **Source addresses.** The network address your requests come from, in the load balancer, WAF
  (firewall) and gateway logs.
- **Per-student series.** Usage counters for dashboards, labelled with your roster alias, not
  your GitHub ID.
- **Your hosts.** Each time a host of yours is launched, enrolled, given a new end or ended, one
  line is logged: your alias, the host's name, its size, the instance's ID and private address,
  and the time. While a host runs there is a record of it, deleted when it ends, and a record of
  how many hosts of each size you have and of your seat (your own network for the course). Each
  host has an API key of its own, stored only as a hash and revoked when the host ends. A
  per-student series counts your running hosts by size. When a host is enrolled, its key's hash
  and its public SSH key stay in AWS Systems Manager's command history for as long as that
  service keeps it.
  Each connection to a host of yours is logged too, as one more line of the same kind, under your alias.
- **Your hosts' address.** All hosts reach the internet from one address shared by the course. A
  report of abuse from that address at a given time can be narrowed to the students who had hosts
  running then, not to one host.

## What the class sees

During class sessions the instructor projects a live dashboard to the class. It shows, by alias:
whether you are active or generating now, and the tokens your requests used (read, of which
served from the cache, and generated). It shows no prompt, response, address, error or key.

## What is not recorded

Your prompts and the model's responses are not stored. Neither is your GitHub token: it is used
once, at login, to read your user ID, and then discarded.

Nothing you type on a host, and nothing it shows you, is kept. A host's disk is encrypted and
deleted with the host. What a host connects to is not recorded, and a host sends no metrics.

## Where it is kept

In an AWS account run for the course, in the region `[[AWS region, to be chosen by the owner:
US East by default; an EU region, chosen before the first login, if students are in the EU]]`.
Login goes through GitHub, which handles the sign-in under its own privacy terms.

## For how long

Nothing is kept past the end of the course plus 90 days. Every store has that retention set:
the roster and key records, the logs and the per-student series.

## Who can see it

Your classmates see what is projected during a session: the live dashboard above, by alias.
Everything else stays with the course's administrators, through the course's AWS account and its
monitoring dashboards, which sit behind a sign-in. No student has access to the dashboards. AWS
and GitHub process the data as service providers.

The administrators can list every student's hosts by alias. The owner of the course's AWS account
can connect to a running host and read its disk while it runs. The projected dashboard shows
nothing about hosts.

## Whether it counts toward grading

`[[The owner states whether usage of the endpoint counts toward grading, and how.]]`

## How to ask for a copy or for deletion

Write to the contact above. The administrators can export the data held about you, and erase it.
The export includes your hosts' log lines. An erasure removes your roster entry and revokes your
keys, then waits for the logins in progress and for the gateway's cache. An erasure first ends
your hosts and frees your seat, then does the rest: a successful erase deletes your keys and your
usage rows. The logs and per-student series already written, which carry your alias, are not edited:
they expire with their retention, at the latest at the end of the course plus 90 days. Since your
alias is your GitHub handle, or close to it, those records may still identify you until then.

---

Signed: `[[owner's signature and date]]`
