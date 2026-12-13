# Student guide: the course's inference endpoint

During class sessions, the course runs an open-weight model on its own GPU machines. You reach it
from Claude Code, Codex, OpenCode, Pi or a script of your own, through one small command, `rhi`. This guide
covers installing `rhi`, logging in, pointing your tools at the endpoint, what to do when a
request fails, and launching an agent host, a machine of your own on AWS to run agents on
([section 12](#12-agent-hosts)).

## 1. Install the CLI

**On Windows,** `rhi` runs in WSL, the Windows Subsystem for Linux, with its Ubuntu distribution,
and not in Windows itself: it relies on what Linux and macOS have and Windows lacks. Install WSL
first, as Microsoft's documentation of WSL says: run this in PowerShell, opened as administrator,

```powershell
wsl --install
```

restart Windows when it asks you to, and open the Ubuntu terminal. Run every command of this
guide in that terminal, starting with uv's installation: `rhi`, your harnesses, `ssh`. A harness
started in Windows itself does not read the settings that `rhi login` writes in Ubuntu, and cannot
run `rhi token`.

You need uv, the Python tool manager (install it as its own documentation says). Then run this
one command:

```sh
uv tool install "git+https://github.com/GuilhemBusset/research-harness-inference#subdirectory=client"
```

It installs the `rhi` command on your `PATH`. Do this on each machine you work on (at most two, see
below).

## 2. Log in

The endpoint's address comes once, from the course's private channel. Give it to your first login:

```sh
rhi login --endpoint https://inference.example.com
```

`rhi` stores the address, so later logins are just `rhi login`. Keep the address in the course's
channel: do not post it anywhere public.

The login uses your GitHub account. `rhi` prints a short code and a GitHub address. You open that
address in your browser and enter the code. When GitHub confirms it, the endpoint checks that you
are on the course roster and gives your machine a key. `rhi` stores the key in your operating
system's keychain, or in a file only you can read, and never prints it.

Three warnings:

- **Confirm only a code that your own terminal has just printed.** Someone who sends you a code
  (by message, by e-mail, as a "classmate") and gets you to confirm it receives a key in your
  name. Never confirm a code you did not ask for.
- **Each login tells you when your previous key was issued.** If that time is not one of your own
  logins, someone else got a key in your name: run `rhi revoke --all` at once (section 10) and
  tell the instructor.
- **You can have at most two installations**, a laptop and a desktop, say. Each holds one key. A
  new login on an installation replaces that installation's key, and the old key stops working
  within 60 seconds. The number of keys you can be issued in a day is also limited, so do not log
  in again and again to fix a problem: read section 8 first.

Your key expires at the end of the course.

## 3. Point your harness at the endpoint

### Claude Code

`rhi login` sets up Claude Code for you. In Claude Code's user settings (`~/.claude/settings.json`)
it sets the endpoint's address (`ANTHROPIC_BASE_URL`) and a key helper (`apiKeyHelper`) that runs
`rhi token` whenever Claude Code needs the key. The key itself is not written into the file.

It also sets the auto-compact window (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`) to 200,000 tokens. Claude
Code takes the endpoint's model for one of its own, with a window of a million tokens, and would
only summarise ("compact") a long conversation near that size. The coursework model reads a
little over 262,000 tokens, so a long session would end in an error first. With the setting,
Claude Code compacts the conversation at 200,000 tokens and goes on. Leave it as it is.

After the login, start Claude Code as usual:

```sh
claude
```

Anthropic does not support Claude Code with models other than its own. The course checks that it
completes a task on the coursework model (section 7), but expect rough edges.

### Codex

`rhi login` writes a Codex profile named `rhi` (`~/.codex/rhi.config.toml`): the endpoint, the
default model, and `rhi token` as the command that gives Codex the key. Use Codex with that
profile:

```sh
codex --profile rhi
```

Always pass `--profile rhi`: without it, Codex does not know the endpoint. The profile sets no
timeout, so Codex keeps its own. Your own `config.toml` is never changed by `rhi login`.

### An SDK script

A script of your own reads the key from `rhi token` each time it starts, and never keeps it in the
code or in a file. With the OpenAI Python SDK:

```python
import subprocess

from openai import OpenAI

key = subprocess.run(["rhi", "token"], capture_output=True, text=True, check=True).stdout.strip()
client = OpenAI(base_url="https://inference.example.com/v1", api_key=key)
reply = client.chat.completions.create(
    model="coursework",
    messages=[{"role": "user", "content": "Say hello."}],
)
print(reply.choices[0].message.content)
```

Use the endpoint's address from the course's channel, followed by `/v1`.

### OpenCode

`rhi login` does not write OpenCode's settings: you add the endpoint as a provider yourself. Put
this entry in OpenCode's configuration file, `~/.config/opencode/opencode.json` (if the file
already exists, add the `rhi` provider to its `provider`):

```json
{
  "provider": {
    "rhi": {
      "name": "Course endpoint",
      "npm": "@ai-sdk/openai-compatible",
      "options": {
        "baseURL": "https://inference.example.com/v1",
        "apiKey": "{env:RHI_API_KEY}"
      },
      "models": {
        "coursework": {
          "name": "Coursework model"
        }
      }
    }
  }
}
```

Replace `https://inference.example.com` with the endpoint's address from the course's channel, and
keep the `/v1`. The model's name, `coursework`, is the default pool's name, as `rhi status` lists it
(section 4); OpenCode shows it as "Coursework model".

The entry holds no key: `{env:RHI_API_KEY}` tells OpenCode to read the key from the environment
variable `RHI_API_KEY` of the process it runs in. So set the variable from `rhi token` in the shell
that starts OpenCode, start OpenCode in that same shell, and choose `rhi/coursework` with `/models`:

```sh
export RHI_API_KEY="$(rhi token)"
opencode
```

The key stays in that shell's memory and is never written into a file. Do not put the `export` line
in a shell startup file: it would keep the key beyond your shell. After a new login, the old key
stops working: set the variable again from `rhi token` and restart OpenCode.

An agent host of the course sets `RHI_API_KEY` in its interactive shells for you, from the host's
own key, which stops working when the host ends; on your own machine you still set the variable
by hand, as above.

The course tests OpenCode 1.19.5 (section 7). Check yours with `opencode --version`.

### Pi

`rhi login` does not write Pi's settings either. Pi reads providers from its `models.json`, in its
agent folder, `~/.pi/agent/models.json`. Put this entry in it (if the file already exists, add the
`rhi` provider to its `providers`):

```json
{
  "providers": {
    "rhi": {
      "baseUrl": "https://inference.example.com/v1",
      "api": "openai-completions",
      "apiKey": "!rhi token",
      "models": [
        { "id": "coursework" }
      ]
    }
  }
}
```

Replace `https://inference.example.com` with the endpoint's address from the course's channel, and
keep the `/v1`. `openai-completions` is Pi's name for OpenAI Chat Completions, which the endpoint
serves. The model's name, `coursework`, is the default pool's name, as `rhi status` lists it
(section 4).

The entry holds no key. The leading `!` of `apiKey` tells Pi to run a command for the key: Pi runs
`rhi token` each time it sends a request, so the key is in no file, and after a new login Pi uses
the new key with nothing to change. Start Pi as usual and choose `coursework` with `/model`.

The course tests Pi 1.5.2 (section 7). Check yours with `pi --version`.

## 4. Choose a model

Each model the endpoint serves is a **pool** of GPU machines, and you choose a pool by its model
name. `rhi status` lists the pools your key may use, by name:

```sh
rhi status
```

Any model name that starts with `claude-` goes to the default pool, the coursework model. This is
what Claude Code sends unless you tell it otherwise, so it needs no setting. The Codex profile
names the default pool's model. The OpenCode and Pi entries name it too (section 3). In an SDK
script, give the model's name as `model`.

## 5. The endpoint serves during class sessions only

The model serves students only during class sessions. A session is a booking of one pool, with a
start, an end and a number of GPU machines, and the instructor books each one ahead of the class.
The machines are asked for when the session starts, so that they are there when you arrive. The
endpoint has no timetable of the sessions to come: while a pool's session is on, `rhi status`
shows when it ends.

Sessions are booked pool by pool, so one pool can have a session on while another has none. A
request to a pool that has no session on gets its answer at once: an error with the cause
`no_session`. `rhi status` shows that pool as unavailable with that cause, whatever the other
pools show. When the coursework pool is the one with no session on, `rhi wait coursework` stops
with the same cause. Nothing you send starts a session or a machine. The rest of `rhi` works at
any time: log in before your first session, check `rhi status`, and revoke a key whenever you need
to. A request already running when its pool's session ends is allowed to finish.

For homework, between sessions, and whenever the endpoint is down or not ready, use your own
subscriptions to hosted models. The endpoint does not stand in for them.

## 6. Waiting for a session's machines

A pool answers once one of its session's machines is in service. A machine takes an estimated 3 to
13 minutes to start, and when no GPU machine is free in the cloud, the pool waits for one, which
can take half an hour or more. That is why the instructor books a session early. When you arrive
before the machines all the same, the pool is in one of two situations:

- a machine is starting: the pool's state is `warming`;
- the pool is waiting for a GPU machine to become available: its state is `unavailable`, with the
  cause `capacity_unavailable`. The pool keeps asking until it has its machines.

The endpoint keeps no request waiting. A request to a pool that cannot serve yet gets its answer at
once: an error with the cause `warming` or `capacity_unavailable`. Claude Code, Codex and the SDKs
retry such an error a few times by themselves, which covers the last moments of a start and
nothing longer. A token count, which Claude Code sends often to measure its context, gets the same
answer, and Claude Code carries on without it. No request, and no command of `rhi`, starts a
machine or makes one come faster.

So before you start your harness, wait until the pool is ready:

```sh
rhi wait coursework
```

The command reads the pool's state every 10 seconds, prints it each time it changes, and returns
when the pool is ready. It starts nothing: it only waits. It keeps waiting while the pool is
`warming` or waits for a machine, stops with the cause `no_session` when the pool has no session
on, and gives up after 20 minutes. Pass `--timeout` with a number of minutes to change that:

```sh
rhi wait coursework --timeout 45
```

`rhi status` shows each pool in one of three states, and, while its session is on, when the
session ends:

| State | Meaning |
| --- | --- |
| `ready` | The session is on and a machine is in service: the pool answers now |
| `warming` | The session is on and a machine is starting |
| `unavailable` | The pool cannot answer, and `rhi status` prints the cause (section 8): `capacity_unavailable` when the session is on and the pool waits for a GPU machine, `no_session` when the pool has no session on |

## 7. What the coursework model cannot do here

The endpoint runs an open-weight model behind its own gateway, not your harness vendor's service.
A few things your harness does elsewhere do not work here:

| What | Why | What to do instead |
| --- | --- | --- |
| Reading a PDF | Claude Code sends a PDF in a form the model cannot read. The endpoint replaces it with a line saying it cannot read the document | Convert the PDF to text first. You can ask the agent to do it: for example, "convert paper.pdf to text with a command-line tool and read the text file" |
| Claude Code's built-in web search and web fetch | They are run by Anthropic's own service, not by Claude Code on your machine, so they do not work through this endpoint | The course's science skills search public services from your machine, and they work here. You can also search in your browser and paste what you found |
| Running several agents at once | Each agent, and each subagent, takes a stream on the same shared GPU as the rest of the class, and counts toward your concurrent requests (section 9) | Run agents one after another, or limit how many subagents run at once. This leaves room on the GPU for your classmates |

**Harness versions.** The endpoint changes the requests each harness sends so that the model can
serve them, and a harness update can change those requests. These are the versions the course
tests the endpoint with: spike S3 installs exactly these, gives each harness a task of the course's
kind on the coursework model, and runs the task's check on what the harness left:

| Harness | Version |
| --- | --- |
| Claude Code | 2.1.323 |
| Codex | 0.169.0 |
| OpenAI Python SDK, for the SDK script | 3.57.0 |
| OpenCode | 1.19.5 |
| Pi | 1.5.2 |

The spike stops if an installed harness reports another version, and each run prints the versions
it used in its log. What those runs show decides which harnesses each model supports, and the
instructor tells you which those are. With a newer version, something may fail that worked before. If it
does, tell the instructor which version you run (`claude --version`, `codex --version`,
`opencode --version`, `pi --version`).

## 8. When a request fails: the causes

Every error the endpoint produces names one cause from this list, with a fixed sentence. When you
ask for help, give the cause's name. Never paste your key.

| Cause | What it means | What to do |
| --- | --- | --- |
| `invalid_key` | The key is missing, malformed, unknown, revoked or expired, or the request carried two different keys | Run `rhi login`. If you set an API key of your own for this harness (in an environment variable, say), remove it, so that only the key from `rhi token` is sent |
| `not_found` | The request went to an address the endpoint does not serve | Check the endpoint's address: Claude Code takes it as given, Codex, OpenCode, Pi and SDK scripts take it followed by `/v1`. Run `rhi login` again to rewrite the settings of Claude Code and Codex; for OpenCode and Pi, check the base URL of their entry (section 3) |
| `request_refused` | The endpoint refused the body of the request: not JSON, too large, an image given by URL instead of inline, or a request that asks for a tool Anthropic's service runs, such as Claude Code's built-in web search | Send images inline, and split very large inputs. For a web search, use the course's science skills or your browser (section 7). If a harness does this on its own otherwise, tell the instructor which harness and version |
| `concurrency_limit` | You already have as many requests running as you are allowed (section 9) | Wait for one to end: harnesses and SDKs retry by themselves. Run fewer agents at once |
| `no_session` | No session is on for this pool (section 5) | Use your own subscription to a hosted model. The pool answers again during the next session the instructor books |
| `warming` | The pool's session is on and a machine is starting, but none is in service yet (section 6) | Run `rhi wait coursework`, with the model's name, then try again |
| `capacity_unavailable` | The pool's session is on, and the pool waits for a GPU machine to become available (section 6) | Run `rhi wait coursework`, with the model's name: the pool keeps asking for its machines. If it lasts, use your own subscription for this session |
| `engine_error` | The model failed, or ended its answer early | Try again. If it keeps happening, start a fresh session of your harness and tell the instructor |
| `time_limit` | The request reached the 30-minute limit | Split the work into smaller requests |
| `context_length_exceeded` | The conversation has grown longer than the model's context | Nothing, in Claude Code: it compacts the session by itself and goes on. In another harness, compact the session (its own command for it), or start a new one |

## 9. The concurrency limit

You can have 4 requests running at once, unless the instructor tells you otherwise. Every agent and
subagent you run counts, on all your installations together. A request over the limit is refused
with `concurrency_limit`, and harnesses and SDKs retry it after a few seconds.

## 10. Keeping, revoking and replacing your key

Keys start with `rhi_`, so that scanners recognise one that leaks.

- **Never commit a key**, never paste it into a settings file, an issue, a chat or a script. The
  harnesses get it from `rhi token` when they need it; leave it there.
- **To stop using an installation** (before you sell or return a machine, say), revoke its key:

  ```sh
  rhi revoke
  ```

- **If a key is lost or leaked**, or a login shows a key you did not ask for, revoke every key of
  yours. This needs no key: it asks you to confirm a fresh code with GitHub, as a login does.

  ```sh
  rhi revoke --all
  ```

  On a machine where `rhi` has never logged in, give the endpoint's address as well:
  `rhi revoke --all --endpoint https://inference.example.com`.

- **To replace a key**, log in again with `rhi login`. The new key replaces that installation's old
  one.

A revoked key stops working within 60 seconds. After `rhi revoke --all`, run `rhi login` on each
installation you still use.

## 11. Privacy

What the endpoint records about you, where, for how long, and how to ask for a copy or for deletion
is in the [privacy notice](privacy-notice.md). The instructor gives you the signed copy. Your
prompts and the model's answers are not stored.

## 12. Agent hosts

An agent host is a machine of the course's, in the cloud, that you launch for a few hours to run
coding agents on, away from your laptop. You launch it, connect to it with SSH and work on it as on
a new Linux machine, with the harnesses already set up for the course's endpoint. It ends at a time
you choose, and everything on it ends with it.

Run the hosts commands, `rhi host up` and the others below, on your laptop. On a host they are
refused: the host's own key opens the endpoint, not the hosts.

### Install AWS's Session Manager plugin

A connection to a host, `rhi host ssh demo` say, goes through AWS's Session Manager plugin, which
is not a Python package, so `rhi` cannot install it for you. Install it once, from AWS's own
installers for macOS or Linux, which AWS's documentation of the Session Manager plugin gives. On
Windows, install it in WSL's Ubuntu, with AWS's package for Ubuntu and Debian, not with its
installer for Windows: `rhi` runs in Ubuntu and looks for the plugin there (section 1). You need
version 1.2.896.0 or later. Before each connection, `rhi` checks the plugin and its
version, and says so when it is missing or too old.

Do not give the plugin a logging configuration. With one, the plugin writes the address of your
connection to its log file, so `rhi` refuses to start it, connects nothing, and names the file to
remove.

### The commands

| Command | What it does |
| --- | --- |
| `rhi host up` | Launches a host and waits until it is ready. It prints the host's name once the launch is accepted, then its end once it is ready: connect to it with `rhi host ssh <name>`, with that name. `--name` names it, `--size` chooses its size (`small` by default), `--for` sets how long it lasts, and `--count` launches several |
| `rhi host ls` | Lists your hosts: name, size, state, private address and time left |
| `rhi host set demo --for 2h` | Moves the end of the host `demo` to two hours from now. `--max` moves it to the latest end allowed, and `--all` moves every host's |
| `rhi host rm demo` | Ends the host `demo` now. `--all` ends every host you have |
| `rhi host ssh demo` | Connects to the host `demo`. Words after `--` are one command to run on it instead |
| `rhi host ssh-config` | Writes the CLI's SSH settings for your hosts, and prints the line that includes them |

For example:

```sh
rhi host up --name demo --for 2h
rhi host ssh demo
rhi host ssh demo -- git status
```

**Ordinary SSH.** To use `ssh rhi-demo`, `scp`, port forwarding, or an editor that works over
SSH, run this once:

```sh
rhi host ssh-config
```

It writes a stanza for every host alias `rhi-<name>` into a file of the CLI's, and prints one line
that starts with `Include` and names that file. Add that line at the top of your own SSH
configuration, `~/.ssh/config` (on Windows, the one in WSL's Ubuntu, not the `.ssh` folder of
your Windows user folder). `rhi` edits no file of yours. From then on `ssh rhi-demo` connects to
the host `demo`, and so does every tool that runs your system's `ssh`: on Windows, the `ssh` of
WSL's Ubuntu.

The stanza's proxy command runs rhi host proxy for each connection. `ssh` runs it: do not type
it by hand.

**VS Code on Windows.** Its Remote - SSH extension runs the `ssh` of Windows itself, which does
not read WSL's configuration. Make it run WSL's instead: in a folder of your Windows user folder,
make a file `ssh.bat` that holds these two lines,

```bat
@echo off
C:\Windows\System32\wsl.exe ssh %*
```

and set VS Code's setting `remote.SSH.path` to that file's whole path. Leave the setting
`remote.SSH.configFile` empty: WSL's `ssh` reads its own `~/.ssh/config`. Then run the command
**Remote-SSH: Connect to Host…**, type `rhi-demo` (the list VS Code offers shows only the hosts
of your Windows configuration), choose Linux if it asks, and open a folder on the host,
`/home/ubuntu` for one.

### The host's key

Before each connection, the CLI writes the host's own SSH key, which the host reported when it
started, into the file the stanza names, and `ssh` checks the host against it. So you are never
asked to trust a key, and two rules follow:

- **Never accept a changed key.** If `ssh` warns that a host's key has changed, stop and tell the
  instructor.
- **Never connect to a host without the stanza:** use `rhi host ssh <name>` or `ssh rhi-<name>`,
  never `ssh` to an address of your own.

A student who bypasses the pinned key can be given a false shell, where whatever they type can be
read.

### The end of a host

Every host has an end, set when you launch it:

- **One hour by default.** `--for` at the launch sets another length, as `90m`, `2h` or `1h30m`,
  of ten minutes at least unless the instructor tells you otherwise.
- **You can move the end** with `rhi host set demo --for 30m`: `--for` puts it that length from
  now, sooner or later than it was, and `--max` puts it at the latest end allowed.
- **The latest end is eight hours after the launch**, whatever you do: no command moves an end past
  it. For longer work, launch a second host.
- **The host warns you** ten minutes and two minutes before its end, with a message in every
  terminal on it. `rhi host ls` shows the time left, and each connection prints it.

**The end is the end.** Nothing is saved and nothing waits: the host's disk is deleted with it.
What you or your agents had not pushed is lost. Commit and push often, and before the end.

### Long work

Run your agents in `tmux` on the host. A terminal can close: your laptop sleeps, the network
drops, or a connection stays quiet longer than the course's account allows. An agent in `tmux`
goes on, and you return to it with a new connection and `tmux attach`. The stanza also sets a
keepalive, which sends a little traffic every minute to keep a quiet connection open.

### Signing in on a host

A host comes with the course's endpoint set up and nothing else. Sign in to GitHub on it and, if
you wish, to your own model subscription, with the tools' own device flows (the tool prints a code,
and you confirm it in your browser), as on a new laptop.

For GitHub, prefer a **fine-grained token** limited to the repositories of the task and with an
expiry. A forwarded SSH agent stops working when you disconnect, and your agents keep running
without it.

A new host is a new machine: when a host ends, its sign-ins end with it, and you sign in again on
the next one.

**A harness on a personal subscription.** A harness set up for the course sends what you give it to
the course's endpoint. Before signing a harness in to a subscription of your own, take the
course's entries out of it, then write them back when you want the course's endpoint again:

```sh
rhi harness off claude
rhi harness on claude
```

Name the harness by the command that starts it: `claude`, `codex`, `opencode` or `pi`. Both
commands work on your laptop as on a host.

### Between your hosts

Your hosts reach each other on every port over their private addresses, which `rhi host ls`
prints. No one else's hosts can reach yours. There is no login from one host to another by default.
To `ssh` from the host `web` to the host `db`, add a key yourself, with three lines. On `web`, make
a key and print its public half:

```sh
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub
```

On `db`, add the line that `cat` printed, between the quotes:

```sh
echo "the line cat printed" >> ~/.ssh/authorized_keys
```

Then, on `web`, `ssh` to `db`'s private address.

### Images

Every host leaves for the internet from the same address, so services that limit by address count
the whole class as one client. Docker Hub does: run `docker login` with an account of your own
before you pull images, and prefer base images from AWS's public gallery of container images.

### A leaked key

Whoever holds your `rhi` key can launch hosts in your name and open a shell on the ones that run.
If your key leaks, run this at once:

```sh
rhi revoke --all
```

It revokes every key of yours (section 10), and ends every host you have within about two minutes.
Then revoke, at its issuer, everything you signed in to on those hosts: the GitHub token, and the
session of your model subscription. Whoever held your key could reach them.

### When a hosts command fails: the causes

When the hosts API refuses a request, the error names one cause from this list, with a fixed
sentence. When you ask for help, give the cause's name. Never paste your key. A problem on your own
machine, such as a missing or too old plugin or a logging configuration for it (above), is not one
of these causes: `rhi` says what to fix before it asks the hosts API anything.

| Cause | What it means | What to do |
| --- | --- | --- |
| `invalid_key` | The key is missing or not valid, or it does not open this command: a host's own key opens no hosts command | Run the hosts commands on your laptop. If that fails too, run `rhi login` |
| `not_found` | You have no host of that name, or the command went to an address the endpoint does not serve | Run `rhi host ls` for your hosts' names: a host that has ended is gone. If `rhi host ls` fails the same way, check the endpoint's address with `rhi login` |
| `request_refused` | The request was malformed: a name, a size, a length or a launch ID | Check the command. A name is lower-case letters, digits and hyphens. A length is written as `90m`, `2h` or `1h30m`. Ask the instructor which sizes are open |
| `lifetime_limit` | The length asked for is under the shortest allowed (ten minutes unless the instructor tells you otherwise), or the end asked for is past eight hours after the launch | For a length that is too short, ask for more, as `--for 10m`, or leave `--for` out for the default hour. For an end that is too late, ask for less: on a host that runs, `rhi host set demo --max` puts the end at the latest allowed. For longer work, launch a second host and push before the first ends |
| `name_taken` | You already have a host of that name, from another launch | Choose another name with `--name`, or end the old host first with `rhi host rm <name>` |
| `not_ready` | The host is not ready yet, or it is ending | Wait a moment and run the command again. A host that is ending cannot be moved or reached: launch a new one |
| `host_limit` | You already have as many hosts of that size as you may, or that size is not offered to you at all. Unless the instructor tells you otherwise, you may have three `small`, two `medium` and one `large`, and no `xlarge` | Only ending a host of the same size makes room: run `rhi host ls`, end one of that size you no longer need with `rhi host rm <name>`, then launch again. Or launch a size you still have room for, as `rhi host up --size small` |
| `class_limit` | The hosts the whole class runs leave too little room for a host of the size you asked for, or no seat, the network group that holds all your hosts, is free for your first host | Try a smaller size, as `rhi host up --size small`. Otherwise try again later, when classmates' hosts have ended. If it lasts, tell the instructor |
| `hosts_closed` | The instructor has closed launches of hosts. When closing them, the instructor may also have ended every host at once | Wait until the instructor opens launches again. Run `rhi host ls` to see which of your hosts still run, and push now what you need from them |
| `capacity_unavailable` | AWS has no machine of that size free, or the course's account has reached its limit | Try again in a minute or two, or with a smaller size |
| `busy` | The platform could not complete the request now | `rhi host up` already repeats a launch by itself without doubling it, so its `busy` comes once it has stopped: first run `rhi host ls`. A host listed launching or ready, with a name you asked for, is that launch's host: wait for it or use it. Running `rhi host up` again is a new launch, with new launch IDs, so launch only the hosts still missing: if `rhi host up --count 2 --name web` made only `web-1`, `rhi host up --name web-2` launches the second, with the same `--size` and `--for`. `rhi host set <name> --max` or `--for`, `rhi host rm <name>` and `rhi host ssh <name>` send their calls once: answered `busy`, run the same one again in a moment. For `rhi host ssh <name>`, the route that connects you was throttled |
