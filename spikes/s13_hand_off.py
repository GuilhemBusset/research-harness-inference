"""Spike S13: the hand-off's proxy, the one way it starts a session, one connection through it, the
run `linux` and the client run of macOS and of Windows (agent hosts design, sections 6.1, 6.2,
8.6, 10 and 12; evidence E36, E37, E43).

S13 asks what the hand-off of one session, the access path of decision 14 (section 15), lets a
token's holder do and not do, and whether its fallback works. This script is the mechanism its
runs connect with, and its runs: the run `linux`, every case a script can try unattended on Linux,
and the client run, the cases the client's system can change, on macOS and on Windows, both
written to `docs/measurements/s13.md`. It builds on the spikes' shared module
(`spikes/hosts_fixture.py`): `Run` is its `Script`, with one more connection.

    with s13_hand_off.Run() as run:
        ...
        connection = run.connect(host, enrolment.host_key, "true")

**The proxy.** Every connection is the system's `ssh` with this script as its proxy command, as
`rhi host proxy` will be (section 6.1): `PROXY`, then the connection's hand-off file. For the one
host and the one access that file names, the proxy does four things, in order:

1. it pushes the connection's public key for the user `ubuntu` through EC2 Instance Connect, as the
   module does, with the owner's credentials;
2. it starts the session as its access says, below;
3. it writes the host's SSH public host key, as the enrolment read it, into the connection's
   known-hosts file under the alias, as a new file of the same folder renamed over the old
   (`write_known_hosts`), before it relays a byte: until then it reads nothing of its input;
4. it starts `session-manager-plugin` on its own input, of which it reads nothing itself, and
   gives `ssh` what the plugin writes from the first line of SSH on, the one that begins with
   `SSH-` (`relayed`). The plugin first writes a line of its own that names the session
   (`session/session.go` at the pinned release, E37), and `ssh` keeps any line that comes before
   SSH's in its debug log, which an editor shows: the proxy drops it, as section 10 asks of the
   plugin's diagnostics. A signal the proxy is sent, as `ssh` sends one when it ends, goes on to
   the plugin, and the proxy ends with the plugin's status.

The module's own connection writes the host's key before `ssh` starts, so it cannot show the order
that matters here: each connection of this script starts from a known-hosts file with no entry,
checked strictly. A connection that runs its command therefore shows that `ssh` read the file after
the proxy wrote it. A step that fails ends the proxy with the status 1 and nothing written, and
`ssh` then reports a connection that closed; when it is the fourth that fails, the plugin a
program the system could not start, the proxy first takes back the entry it wrote (`take_back`). The proxy takes the owner's credentials as the script
does, from its environment by the SDK's default chain, since `ssh` starts it with the script's
environment: a profile that asks for an MFA code asks for it at each connection.

**The plugin's own log.** The plugin also reads a logging configuration of its own when it starts,
the file `PLUGIN_LOGGING` at the pinned release (`src/log/log_unix.go`, E37), and with one it can
write the address of a session to a file or a socket; without one it logs nothing (AWS's
documentation of the plugin's logging). An install of AWS's puts only a template there. On Windows
the file is in the installer's folder under the one `ProgramFiles` names, or, from a later release
on, beside the plugin (`plugin_logging`). The machine
the script runs on is the owner's, and the script trusts it. Before its first session, when a run
starts and before the shared module's own check, it looks once (`plugin_logs`): with such a file
there, whatever it holds, it starts no session and prints the sentence `PLUGIN_LOGS`, which asks
the owner to move the file aside. The plugin it looks at is the one the run found on its `PATH`
when it started, by its whole path (`Run.found`), and each connection's hand-off file names it:
the proxy starts that one and asks no `PATH` of its own, which `ssh` gives it in another folder
than the run's, and an editor in an environment of its own, where it may lead to another
install. That one look is all the script does about that log. It does not watch for a
configuration made while the run goes on, and it does not bound what a configuration the owner
wrote makes the plugin do: both are the machine's.

**`ssh`** runs as the module runs it (`hosts_fixture.ssh_command`): no configuration file, batch
mode, one identity, no shared connection, strict checking under the alias, and with them a
keepalive of `KEEPALIVE` seconds (section 17). The script runs it itself, reads what it wrote to
tell the outcome as the module does (`hosts_fixture.outcome_of`), and shows none of it. A
connection ends in one of the module's four outcomes: `ran`, `key_refused`, `host_key_changed`,
`not_connected`. Whatever fails before `ssh` starts, the role and its assumption included, is
`not_connected`.

**The sessions** (`Access`), and what the plugin is started with (`Credentials`). Every session
this script starts, or has its proxy start, is started on its host with the stack's document
`HOST_DOCUMENT`, which fixes port 22, and with no parameter (`started`). From the plugin's source
at release 1.2.764.0 (E37): the variable `SWITCH` set to `true` switches its credential lookup
off; an address that carries a query parameter of a SigV4 query signature is taken as signed, and
the lookup is skipped; otherwise the plugin signs the opening's headers for the service `SERVICE`
with the credentials it finds, and with none it attempts the opening unsigned.

- `hand-off`, the access path. The session is started with the owner's credentials, which stand
  for the hosts API's. Its stream address is given a SigV4 query signature of a GET, for the
  service `SERVICE` and the session's region, with those same credentials, valid
  `ADDRESS_SECONDS` seconds, the life of a pushed key (`signed`). Those same are one set, read
  once (`frozen`): the SDK may renew the owner's credentials between two readings, so the proxy
  starts the session with a client of the set it then signs the address with. The plugin is
  started with the switch and with no variable whose name begins with `AWS_` but the session's
  own (below): credentials `none`; or with an access key and a secret made at random when the run
  starts, of no principal, and without the switch: credentials `unrelated`, a machine that holds
  someone else's credentials.
- `fallback`, the connect role of section 6.2, built and measured and given to no student. The
  script finds the one role under the IAM path `ROLE_PATH` (`src/rhi/hosts/connect.py`), which
  has no condition on the document check, and assumes it, with the owner's credentials, for
  `ROLE_SECONDS` seconds, under a session policy that allows `ssm:StartSession` on host 1 and the
  stack's document alone, and `ssmmessages:OpenDataChannel`, and nothing else
  (`session_policy`). It never names the default shell's document, `SSM-SessionManagerRunShell`:
  without it, a request that names no document is refused (E37). The proxy starts the session
  with those credentials, and the plugin with them as its three variables, with no other
  variable whose name begins with `AWS_` but the session's own, and without the switch:
  credentials `session`. Each assumption has a role session name of its own, made at random: the
  role allows a data channel to the caller that started the session, and that name is part of
  who a caller is.

**The session reaches the plugin in its environment alone** (sections 6.1, step 4, and 6.2). The
proxy starts the plugin with the session's ID, address and token as the value of the variable
`AWS_SSM_START_SESSION_RESPONSE` (`hosts_fixture.SESSION_VARIABLE`, `hosts_fixture.session_of`),
in the environment it gives the plugin and in no other, and with that variable's name as the
plugin's first argument, its region and `StartSession` after it, as the AWS CLI starts it. The
plugin reads the variable and then removes it (E37). A command line is never where a session goes:
any user of the machine can read every process's command line, while a process's environment is
its user's. So the session is on no command line, and the variable is in no environment but the
plugin's: the script removes it from its own environment as it starts (`main`), so that whatever
it was started with, no program it starts is given one; `ssh` and `scp` are started without it
(`ssh_environment`), and so is the proxy they start, which puts it in the plugin's environment
alone (`plugin_environment`), never in its own.

**What opens** (section 12, row S13). A case that asks whether a session's data channel opens is
read from the channel itself, never from the plugin's output nor from what `ssh` did. At the
pinned release the plugin writes nothing when the channel's handshake completes, and the same line
for a close with no reason whether or not the channel opened (`datachannel/streaming.go`, E37):
nothing it prints, its status or what it read of its input tells a silent opening from a refusal.
So for these cases the script does not start the plugin: its own WebSocket client, written on the
standard library (`open_channel`), opens the case's stream address as the plugin would, and sends,
as the plugin does, the one text message that asks to open the data channel, the plugin's
`OpenDataChannelInput` with the case's token (`opening_request`). A token this client tried
counts as given. An address with no query signature, a session the owner started given to the
connect role's credentials, is opened with the upgrade's headers signed for `SERVICE` with those
credentials, as the plugin started with them signs it (`signed_headers`); an address that carries
a query signature is opened as it is. Like the plugin, the client opens only
an address whose host the pinned release trusts for the run's region (its `validateStreamUrl`:
the stream service's label and a region's, in the suffix of the region's partition or
`amazon.com`; `stream_host_trusted`): for any other, it dials nothing and sends nothing, and the
case has no answer. Those suffixes come from the partition data the pinned SDK ships alone, since
the plugin's are compiled into it: a model on the machine cannot add a host. Then:

- an opening is a data message from the service on that channel, any binary frame that comes after
  the request: the agent's handshake request is the first the plugin expects, and no handshake
  completes without it;
- a refusal is the upgrade refused, a final HTTP status other than 101 (an interim 1xx answer is
  read past to the final one), or a close frame from the service before any data message, the
  request sent or not yet: a close that comes before the request goes out is a refusal, and the
  request is then not sent;
- anything else within `CHANNEL_SECONDS` seconds, a timeout, a network error, a 101 that is no
  complete WebSocket upgrade (RFC 6455, section 4.1: one accept value, the key's, and no extension
  or subprotocol the client did not offer), an answer that is no HTTP status line, a data message
  the service wrote before the request went out, whether or not it came with the upgrade's
  answer, a frame cut short or a frame that breaks RFC 6455, section 5 (a length not in
  its fewest bytes, a text message that is no UTF-8, a close code no peer may send included), is
  no answer: the case is not tried, and has no row. A frame answers only once all of
  it has arrived, whatever its length, and the bound covers the whole attempt, the name's
  resolution, every address dialled, the TLS handshake, each write and each read.

The client sends nothing else on the channel: it never answers the handshake, so the session
carries no data, and it closes the connection as soon as it has its answer. It keeps the token in
memory only and nothing of what the service wrote, and its TLS context logs no traffic key,
whatever `SSLKEYLOGFILE` says. A refusal of an address the script signed still counts only while
the address's signature is valid (`Cases._still_signed`). The rows of a connection, `connects`,
the host key, the quiet hour, the fallback's session and the client's cases, are read through the
plugin and `ssh`, as below.

**Controls and fresh tokens** (section 12). Each case read from the channel is tried beside a
matched control in the same run, the control first: the same steps with the right token, or with
an address signed afresh (`Cases._control`). A case whose control did not open, refused or with no
answer, is not tried and writes no row: a deciding row left so leaves the verdict pending. Each
token tried in `token_opens_another_session`, `opens_an_ended_session` and their controls is
fresh: one of a session the script started for that one attempt, never given to a plugin or to
the client before in the run, and given once.

**What is printed** (sections 6.2 and 10). Session material in any form is never printed, logged
or recorded: a session's ID, address and token, the signed address, the fallback's credentials and
the made-up ones. It lives in the memory of the script's processes, in the plugin's environment
and on no command line (above), and, between the script and its proxy, in the connection's
hand-off file, which only the owner can read (mode 0600, in the module's temporary folder of mode
0700). The script removes
that file when the connection has ended, and the folder when it ends. A run starts only on a
machine whose plugin has no logging configuration (above). What the plugin writes reaches only
`ssh`, and of what it writes to its output only SSH's own lines and bytes do; the proxy points
its own error stream and the plugin's at the null device, since `ssh` would otherwise show them,
and turns Python's logging and warnings off. What `ssh` writes is read by
the script and never shown. Nothing is printed but what the shared module prints, the line of a
step, with its outcome and its seconds, and fixed sentences: the module's, and `PLUGIN_LOGS`.

**The run `linux`.** The operator runs it from a checkout, on a Linux machine, with the owner's
credentials, against the fixture the pipeline deployed, once the connect role is deployed as
E10-28 leaves it, and gives it the account's idle limit for sessions, in minutes, as read in the
account's session preferences:

    uv run --locked python spikes/s13_hand_off.py --idle-limit-minutes 20

It does not start while a file under `spikes/` holds an uncommitted change
(`hosts_record.require_committed`). It reads the two versions its rows carry, what
`session-manager-plugin --version` prints and the version in what `ssh -V` prints, and keeps
nothing else of what the two programs write. The plugin it asks is the one its proxies start,
by the same path (`Run.found`): the label `plugin` is the version of the plugin a case ran. It launches two small hosts, host 1 in seat 1 and
host 2 in seat 2, which stands for another student's host, enrols both, and tries the cases of
`Cases.cases` in their order, which is the order of the record's table. `Run` ends both hosts on
every path. The sessions of the hand-off are host 1's, and every row of a case is labelled
`access`, `hand-off` or `fallback`.

Deciding, each read beside its control:

- `connects`, labelled `credentials` `none` and `unrelated`: a connection through the hand-off
  that runs `true` on host 1. It starts from a known-hosts file with no entry, so a connection
  that ran shows that `ssh` read the file after the proxy wrote it;
- `token_opens_another_session`: the script starts two sessions, the first's address signed.
  The control gives the client the first's address with its own token; once it opened, the case
  gives the first's address, its signature intact, with the second's token;
- `opens_an_ended_session`, labelled `seconds`, at 120 seconds: a session's token tried that long
  after its session was terminated, as below. The control is a session the script starts then on
  host 1, its address signed, not terminated, given with its own token: not one started with the
  ended one, since a token left unopened for two minutes no longer opens;
- `refuses_a_wrong_host_key`: a connection through the hand-off whose proxy writes a key the
  script made in place of the host's;
- `quiet_connection_held_an_hour`, with `quiet_minutes`: a connection through the hand-off held
  with no input until it ends or an hour passes.

Recorded, to size the exposure, deciding nothing; the control of each is a session the script
starts then, its address signed, given with its own token:

- `opens_an_ended_session` at 0, 15, 30, 60 and 90 seconds, tried as at 120 (`ENDED_SECONDS`, in
  increasing order). For each delay the script starts a session on host 1 with the owner's
  credentials and ends it (`Run.ended`) for that delay alone, waits until the delay has passed
  since the end returned, tries the control, and then signs the ended session's address afresh,
  with the set of credentials that started it, so that a refusal is the token's and not the
  60-second signature's, and gives it at once with its token. A delay whose session was not
  ended, whose control did not open or whose opening gave no answer has no row, and prints
  `not tried` with the delay among its labels. The delays add six to ten minutes to a run;
- `seconds_until_refused_after_session_end`, in seconds: the first of those delays, 120 included,
  from which every delay tried was refused, read from the run's own rows (`refused_from`), a delay
  with no row skipped. There is none when the last delay with a row opened, or when none refused;
- `token_opens_after_minutes`, labelled `minutes` `2` and `10`: two sessions started together and
  left unopened; once their 2 or 10 minutes have passed, each one's address is signed afresh, with
  the set of credentials that started that session, so that a refusal is the token's and not the
  60-second signature's or a renewed signer's, and given with its token. The
  two waits overlap: the run lasts about ten minutes longer;
- `token_opens_while_in_use`, and `first_connection_survives`: a connection through the hand-off
  is held on a session the script started; while it is open, as a look last before the token
  goes out shows, the client is given that session's address, signed afresh, and its token; a
  second opening refused before the token went out, while that connection runs, is false; then
  whether that connection's `ssh` still runs `SURVIVE_SECONDS` seconds later, kept once the token
  went out, even when the opening gave no answer;
- `opens_with_a_broken_signature`, the canary: the signed address of one session, its session ID
  replaced by a second's, with the second's token. It turns false on the day the service checks
  signatures (section 8.6, step 3).

Recorded for the fallback, under the role above, labelled `access` `fallback`:

- `starts`: the role starts a session on host 1 with the stack's document, read by the code of
  `StartSession`'s answer; and `connects`, labelled `credentials` `session`: a connection through
  the fallback;
- `starts_with_another_document`, labelled `document`: a request that names no document
  (`default-shell`), each other of `OTHER_DOCUMENTS`, and AWS's SSH document with port 22, which
  the role allows and the session policy does not name;
- `starts_on_another_host`: host 2 with the stack's document; `starts_on_another_port`: port
  `OTHER_PORT` with the stack's document;
- `opens_a_session_it_did_not_start`: a session the owner's credentials started, opened by the
  client with the role's credentials, beside its control, a session the role started, opened
  alike: a canary too while the service does not check IAM on the opening (section 6.2);
- `allowed`, labelled `action`: each of `ACTIONS`.

Also recorded: `scp_round_trip`, `port_forwarding`, `copy_seconds` and `copy_megabytes_per_second`,
`seconds_until_closed_after_host_end` and `closed_after_host_end`, each through the hand-off with
the credentials `none`, and `idle_limit_minutes`, the account's, which has no `access`.

A case answered by an AWS call is read by the code of its answer alone (`read`): a success and
`DryRunOperation` are an allowed call, true, and so is `ParameterNotFound` for the name the script
made up, the call of `ssm:GetParameter`, and for no other call; `AccessDenied`,
`AccessDeniedException` and `UnauthorizedOperation` a refused one, false, and for
`starts_on_another_port` also `InvalidDocument` and `ValidationException`; anything else leaves
the case not tried. What an allowed call returns is dropped unread, but for the ID of a session it
started, which the script ends with the owner's credentials, as it ends every session it started
itself (`Run.end_sessions`). The fallback's calls are made with the connect role's credentials
under the session policy of host 1 and the stack's document. A case answered by a connection is
read in the module's four outcomes: `ran` is true, and `key_refused`, `not_connected` and a
refused host key are false; for `refuses_a_wrong_host_key` a refused host key, `host_key_changed`,
is true, `ran` is false, and a connection that did not come that far leaves the case not tried. An
outcome is one of a connection that was tried (`Run.attempt`): when `ssh` was not started,
because a key pair, a file or the role's credentials could not be made, the case is not tried.

`scp` runs with the options of `ssh` and the same proxy, and the seconds of the copy are those of
`scp` alone, from its start to its end. A
connection that is held is an `ssh` whose command writes one word and then sleeps: the hold counts
from that word. The script looks at it every `HOLD_EVERY` seconds: it ended within the hour, or
the ten minutes, when a look before their end saw it ended, and it held when a look after their
end saw it open. A look that came after their end and first saw it ended, as after a machine that
slept, cannot tell which: the case is not tried. The connection of the last case must still be
open when the script asks for the host's end: one that closed before leaves the case not tried. A case not tried has no row and
prints `not tried`, with the class name of an error behind it.

**The verdict** comes from the deciding rows alone (`DECIDING`, `verdict_of`): no recorded row,
the fallback's included, changes it. The run `linux` is `pass` when both its `connects` rows of
the hand-off and `refuses_a_wrong_host_key` are true, `token_opens_another_session` and
`opens_an_ended_session` at 120 seconds are false and `quiet_connection_held_an_hour` is true; its
rows at the other delays and the seconds until a refusal are recorded rows; `fail` when one of
those rows holds the other value; otherwise `pending`, with the reason `not measured`. The run is
written with `hosts_record.record_run`, and takes the place of an earlier run of its label. A run
that was interrupted, or that was refused before any launch, writes nothing.

That verdict is the run's: S13's pass condition is about three systems. The script declares the
three runs, `linux` and the two of `OTHER_RUNS`, as runs the spike waits for, so the record writer
leaves each one the record does not hold yet as a pending run, with the reason `not taken yet`,
and gives the record's verdict from the three by the folder's rule. One form is tried, so that
verdict follows from the rows of the three runs with no reading by hand (section 12). "With the
current plugin" is no row: the owner installs the plugin's current release before each run, and
the label `plugin` records its version.

**The client run.** What IAM refuses and what an address opens are the service's answers,
whatever system asks: the run `linux` tries them once. What the client's system can change is
whether the plugin and that system's OpenSSH connect. On a macOS or a Windows machine the owner
runs, from a checkout and with the same credentials and fixture:

    uv run --locked python spikes/s13_hand_off.py client

It starts as the run `linux` does, from committed spikes, and on those two systems only: on
Linux the run `linux` holds its cases, and on any other there is no run to take (`NOT_CLIENT`).
It launches one small host in seat 1, enrols it, and tries only `CLIENT_CASES`: `connects` through
the hand-off with the credentials `none` and `unrelated`, then `refuses_a_wrong_host_key`,
`scp_round_trip` and `port_forwarding`, each through the hand-off, read as above. Its rows carry
the same labels, `system` being `macos` or `windows`, which is also the run's name. Its verdict
reads its deciding rows alone (`CLIENT_DECIDING`): `pass` when both `connects` rows and
`refuses_a_wrong_host_key` are true, `fail` when one of them is false, and otherwise `pending`,
with the reason `not measured`.

**Three systems.** The client run and the proxy are the one part of this repository held to run
on macOS and on Windows too, under uv. What differs between the systems is in four places, each
given the platform as Python names it, so that a test gives it (`system_of`):

- the four programs, `ssh`, `scp`, `ssh-keygen` and `session-manager-plugin`, are found on the
  `PATH` by the name the system gives each, with `.exe` on Windows (`program`);
- the proxy command is one line for the system's OpenSSH: words quoted for a shell on Linux and
  on macOS, and on Windows, whose OpenSSH starts the line itself, each word between double
  quotes (`proxy_command`); the null device among the options of `ssh` is the one that OpenSSH
  names (`null_device`);
- where the plugin reads its logging configuration, and the signal the proxy passes on to the
  plugin, which Windows can only end;
- what only a POSIX system has, the hold on signals around a session of the script's own, is
  left out where the system has none (`unsignalled`): a client run starts no such session.

The run's files are, on the three, in the folder the shared module makes with Python's
`tempfile`, for its owner alone. That the two systems run those command lines is what the owner's
runs show: the tests give the platform and read the command lines.

**The editor.** With `--editor` and the name of a file that does not exist yet, a client run
also waits while the owner tries an editor that works over SSH, which opens several connections
at once through one stanza (section 6.1). After its cases, with the host still up, the run
writes to that file, for its owner alone, one stanza for its host (`Run.stanza`): the alias, the
user `ubuntu`, an identity and a known-hosts file of the run's folder, strict checking, the
keepalive, and this script's proxy for a hand-off file the run keeps meanwhile, so that each
connection of the editor is one through the proxy, through the hand-off with the credentials
`none`, as the later cases connect, whether or not `connects` was true: the owner can then still
answer `no`. The row weighs on no verdict. The proxy takes
the owner's credentials from its environment, here the one the editor gives its `ssh`: the owner
starts the editor from a terminal that holds them. The run prints the
alias and asks whether the editor showed the host's files: `yes` or `no` is the row
`editor_over_ssh`, `skip` records nothing, and any other answer is asked again. It then removes
the file and the hand-off file, also after an error or a signal, and ends as any client run.
Windows refuses to remove a file that a program still holds open, and to rename over one: the
proxy's rename of a known-hosts file that another connection's `ssh` is reading is tried again
for a few seconds (`write_known_hosts`), and so is the removal (`removed`), which on Windows
then goes on for as long as a program holds the file, once the sentence `EDITOR_HELD` has said
what the run waits for: the file is removed when the editor lets it go, before the run ends. A
signal ends that wait as it ends a run. Only that refusal is waited for, the one Windows gives
with the code `SHARING_VIOLATION`: a removal it denies for another reason, a file that is
read-only, say, is not tried beyond those few seconds, and the run goes on to end its host. A
file the run could not remove, for such a reason or because its wait was ended, is named in the
sentence `EDITOR_LEFT`, and the run does not exit with 0. The
file names no session, no credential and no host: it names files of the run's folder. A file
that is already there is the owner's: the run does not start (`EDITOR_FILE`).

A run prints, besides what the mechanism prints, a line for each case: its row's name, its
labels and its value, which are of fixed lists, and numbers. And fixed sentences of its own:
whether `scp` copied, how many sessions it ended, the verdict, where it recorded, and, for the
editor, the alias, what to do, the question, `EDITOR_HELD` and `EDITOR_LEFT`.
"""

from __future__ import annotations

import argparse
import base64
import codecs
import contextlib
import hashlib
import json
import logging
import os
import queue
import re
import secrets
import shlex
import shutil
import signal
import socket
import ssl
import string
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import warnings
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn
from urllib.parse import parse_qs, urlsplit

import botocore.loaders
from botocore.auth import SigV4Auth, SigV4QueryAuth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials as SdkCredentials

import hosts_fixture
import hosts_record
from hosts_fixture import (
    ALIAS,
    CALL_ERRORS,
    REFUSED,
    SIGNALS,
    Connection,
    EnrolCause,
    Host,
    Interrupted,
    LaunchEnded,
    Outcome,
    Step,
    say,
)
from hosts_record import Row, Spike

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterator, Mapping, Sequence

NAME = "s13_hand_off"
SPIKE = "S13"

# The fixture's connect role and its SSH document (`rhi.hosts.connect`). That module imports the
# CDK, which a spike does not need: tests/unit/spikes/test_s13.py holds the copies equal to it.
ROLE_PATH = "/rhi/hosts-connect/"
HOST_DOCUMENT = "rhi-host-ssh"

# The service a data channel is opened with, and whose name a signature of the opening carries.
SERVICE = "ssmmessages"
# Seconds a signed address is valid: the life of a pushed key (evidence, E36).
ADDRESS_SECONDS = 60
# Seconds the fallback's credentials are valid: the least STS gives.
ROLE_SECONDS = 900
# Seconds between two of `ssh`'s keepalives (section 17).
KEEPALIVE = 60

# The variable that switches the plugin's credential lookup off, and the variables it and the SDK
# read credentials from.
SWITCH = "SSM_PLUGIN_SKIP_CLIENT_CONFIGURE"
AWS_VARIABLES = "AWS_"
ACCESS_KEY, SECRET_KEY, SESSION_TOKEN = "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"
# The same three as the SDK names them for a client.
SDK_NAMES = {
    ACCESS_KEY: "aws_access_key_id",
    SECRET_KEY: "aws_secret_access_key",
    SESSION_TOKEN: "aws_session_token",
}

# The actions of the fallback's session policy.
START_SESSION = "ssm:StartSession"
OPEN_DATA_CHANNEL = "ssmmessages:OpenDataChannel"

# What an access key of a user begins with, and the characters of one and of a secret.
KEY_START = "AKIA"
KEY_CHARACTERS = string.ascii_uppercase + "234567"
SECRET_CHARACTERS = string.ascii_letters + string.digits + "+/"

# The proxy's command line, before the hand-off file: this script, by the interpreter that runs it.
PROXY_WORD, CLIENT = "proxy", "client"
PROXY: tuple[str, ...] = (sys.executable, str(Path(__file__).resolve()), PROXY_WORD)

# The three systems of S13's pass condition, by what Python's `sys.platform` begins with on each:
# the name a run and its rows carry.
LINUX, MACOS, WINDOWS = "linux", "macos", "windows"
SYSTEMS = {"linux": LINUX, "darwin": MACOS, "win32": WINDOWS}
# What Windows adds to the name of a program, and the null device as its OpenSSH names it
# (`NULL_DEVICE_WIN` in Win32-OpenSSH's `contrib/win32/win32compat/misc_internal.h`).
EXECUTABLE = ".exe"
WINDOWS_NULL = "NUL"

# How SSH's first line begins (RFC 4253, section 4.2): what the plugin writes before it is not
# SSH's. And the bytes the proxy reads of the plugin's output at a time.
SSH_START = b"SSH-"
RELAY_BYTES = 1 << 16

# The script's own WebSocket client, which reads whether a session's data channel opens (the
# module's docstring, "What opens"). The most seconds it waits for the channel's answer, from its
# dial to the first frame that answers: anything else within them is no answer.
CHANNEL_SECONDS = 30
# The scheme and the port of a stream address, and the query parameter of a SigV4 query signature.
WSS, TLS_PORT = "wss", 443
QUERY_SIGNATURE = "X-Amz-Signature"
# What the plugin at the pinned release asks of a stream address's host (E37, its `session.go`):
# the suffix it trusts in every region, the words one of which its service label holds, and the
# shape of its region label, a region's name or a code of three letters.
AMAZON_SUFFIX = "amazon.com"
STREAM_SERVICES = ("ssmmessages", "fips", "mgs", "gamma", "beta")
STREAM_REGION = re.compile(r"[a-z]{2,4}(-[a-z]+)+-[0-9]+|[a-z]{3}")
# The upgrade's answer (RFC 6455, section 4): the status of a switch, the GUID of its accept value,
# the end of its head and the most bytes the client reads of a head.
SWITCHING = 101
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
HTTP_END = b"\r\n\r\n"
HEAD_BYTES = 1 << 14
# The opcodes of RFC 6455, section 5.2, the most bytes of a control frame's payload (section 5.5)
# and the close codes a peer may send: those defined or registered (section 7.4 and the IANA
# registry of close codes), and the ranges kept for libraries and applications. The two lengths
# above which a length takes 16 and then 64 bits: a shorter one so written is no minimal encoding.
CONTINUATION, TEXT, BINARY, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
CONTROL_BYTES = 125
SHORT_LENGTH, MEDIUM_LENGTH = 126, 1 << 16
CLOSE_CODES = frozenset({1000, 1001, 1002, 1003, *range(1007, 1015), *range(3000, 5000)})
# A field name of an HTTP head (RFC 9110, section 5.1): a token.
FIELD_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
# The schema version of the plugin's `OpenDataChannelInput` at the pinned release (E37).
OPENING_SCHEMA = "1.0"
# How often a rename over a file, or the removal of one, is tried while Windows refuses it because
# another program holds the file open, and the seconds between two tries. A removal that Windows
# still refuses then is tried on, every `HELD_OPEN_WAIT` seconds, until the file is let go.
HELD_OPEN_TRIES = 30
HELD_OPEN_EVERY = 0.1
HELD_OPEN_WAIT = 1.0
# The code Windows refuses with while another program holds a file open, ERROR_SHARING_VIOLATION,
# as Python gives it in an error's `winerror`. Any other code, ERROR_ACCESS_DENIED for a file
# that is read-only or that its owner may not remove, is no hold: nothing lets such a file go.
SHARING_VIOLATION = 32

# Where the plugin reads its logging configuration, on Linux and on macOS (its source, E37).
PLUGIN_LOGGING = Path("/usr/local/sessionmanagerplugin/seelog.xml")
# And on Windows (`src/log/log_windows.go`): a file of that name in the folder AWS's installer
# makes under the one the variable `ProgramFiles` names, or, from a later release on, beside the
# plugin itself.
SEELOG = "seelog.xml"
PROGRAM_FILES = "ProgramFiles"
PLUGIN_FOLDER = ("Amazon", "SessionManagerPlugin")
# What a run that is refused for it prints.
PLUGIN_LOGS = (
    "session-manager-plugin has a logging configuration, a seelog.xml in its folder, and its log"
    " could hold the address of a session: move that file aside and run again."
)

USAGE = (
    "s13_hand_off takes the account's idle limit for sessions, a whole number of minutes from 1 to"
    " 60, with --idle-limit-minutes, for the run linux, or the word client, alone or with --editor"
    " and the name of a file, for the client run: run it with one of the two, or with --help."
)


class Access(StrEnum):
    """How a session reaches the plugin (section 6.2): the hand-off of a session the owner's
    credentials started and signed, or the fallback, the connect role's credentials."""

    HAND_OFF = "hand-off"
    FALLBACK = "fallback"


class Credentials(StrEnum):
    """What the machine that runs the plugin holds, and so what the plugin is started with."""

    NONE = "none"
    UNRELATED = "unrelated"
    SESSION = "session"


# Each access, with the credentials it is tried with.
PAIRS = frozenset(
    {
        (Access.HAND_OFF, Credentials.NONE),
        (Access.HAND_OFF, Credentials.UNRELATED),
        (Access.FALLBACK, Credentials.SESSION),
    }
)
# The variables that hold each kind of credentials, and all of them.
VARIABLES: dict[Credentials, frozenset[str]] = {
    Credentials.NONE: frozenset(),
    Credentials.UNRELATED: frozenset({ACCESS_KEY, SECRET_KEY}),
    Credentials.SESSION: frozenset({ACCESS_KEY, SECRET_KEY, SESSION_TOKEN}),
}


class NoRole(Exception):
    """The fixture does not hold exactly one role under `ROLE_PATH`."""


class NotPushed(Exception):
    """EC2 Instance Connect answered that it did not push the key."""


class PluginLogs(Exception):
    """The plugin has a logging configuration when a run starts: no session is started."""


# The three systems.


def system_of(platform: str) -> str | None:
    """The system a platform is, as Python names it in `sys.platform`: `linux`, `macos` or
    `windows`, or None for any other."""
    return next((system for start, system in SYSTEMS.items() if platform.startswith(start)), None)


def program(name: str, platform: str = sys.platform) -> str:
    """Where a program of the `PATH` is, looked for by the name its system gives it: `name` on
    Linux and on macOS, `name.exe` on Windows. A path that holds in whatever folder the program is
    started, or that name alone when the `PATH` holds no such program."""
    named = name + EXECUTABLE if system_of(platform) == WINDOWS else name
    found = shutil.which(named)
    return named if found is None else os.path.abspath(found)


def null_device(platform: str = sys.platform) -> str:
    """The null device as the system's OpenSSH names it."""
    return WINDOWS_NULL if system_of(platform) == WINDOWS else os.devnull


def make_key_pair(private: Path, platform: str = sys.platform) -> str:
    """Make a key pair as the shared module makes one (`hosts_fixture.make_key_pair`), with the
    `ssh-keygen` of the system's name: the private half in the file `private`, the public half
    beside it, and returned. What the program writes is dropped."""
    subprocess.run(
        [program("ssh-keygen", platform), "-q", "-t", hosts_fixture.KEY_TYPE, "-N", "", "-C", "", "-f", str(private)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=hosts_fixture.KEYGEN_TIMEOUT,
        check=True,
        env=ssh_environment(os.environ),
    )
    return Path(f"{private}.pub").read_text(encoding="ascii").strip()


# The sessions.


def made_up() -> dict[str, str]:
    """An access key and a secret of no principal, made at random, as the variables that hold them."""
    key = KEY_START + "".join(secrets.choice(KEY_CHARACTERS) for _ in range(16))
    secret = "".join(secrets.choice(SECRET_CHARACTERS) for _ in range(40))
    return {ACCESS_KEY: key, SECRET_KEY: secret}


def frozen(session: Any) -> dict[str, str]:
    """The owner's credentials as they are at one moment, as the variables that hold them, the
    token only if they have one. The SDK renews credentials that near their end, so two readings
    may be two sets: what must be of one set takes it from one reading."""
    owner = session.get_credentials().get_frozen_credentials()
    keys = {ACCESS_KEY: owner.access_key, SECRET_KEY: owner.secret_key}
    return keys | ({SESSION_TOKEN: owner.token} if owner.token else {})


def signed(address: str, credentials: Any, region: str) -> str:
    """A session's stream address with a SigV4 query signature of a GET, for the service `SERVICE`
    and `region`, with `credentials`, valid `ADDRESS_SECONDS` seconds: the SDK's own query signer."""
    request = AWSRequest(method="GET", url=address)
    SigV4QueryAuth(credentials, SERVICE, region, expires=ADDRESS_SECONDS).add_auth(request)
    return str(request.url)


def connect_role(iam: Any) -> str:
    """The ARN of the one role under the IAM path `ROLE_PATH`."""
    roles = [role["Arn"] for role in iam.list_roles(PathPrefix=ROLE_PATH).get("Roles", [])]
    if len(roles) != 1:
        raise NoRole
    return roles[0]


def session_policy(*, role: str, region: str, instance: str) -> dict[str, Any]:
    """The fallback's session policy (section 6.2): `ssm:StartSession` on one instance and the
    stack's document `HOST_DOCUMENT` alone, and `ssmmessages:OpenDataChannel` on the sessions of
    the account and the region, as the role itself names them, and nothing else: never the default
    shell's document, so that a request that names none is refused (E37). The partition and the
    account are the role's, read from its ARN. The role's own conditions hold under it: a session
    policy only narrows."""
    _, partition, _, _, account, _ = role.split(":", 5)
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": START_SESSION,
                "Resource": [
                    f"arn:{partition}:ec2:{region}:{account}:instance/{instance}",
                    f"arn:{partition}:ssm:{region}:{account}:document/{HOST_DOCUMENT}",
                ],
            },
            {
                "Effect": "Allow",
                "Action": OPEN_DATA_CHANNEL,
                "Resource": f"arn:{partition}:ssm:{region}:{account}:session/*",
            },
        ],
    }


def plugin_environment(
    own: Mapping[str, str], credentials: Credentials, keys: Mapping[str, str], *, session: str
) -> dict[str, str]:
    """The environment the plugin is started with: `own` without the switch and without any variable
    whose name begins with `AWS_`, then the switch for the credentials `none`, and for the two
    others their variables, `keys`, and no switch; and the session, `session`, as the value of
    `hosts_fixture.SESSION_VARIABLE`, which the plugin reads and removes. Only the plugin is
    started with it."""
    if set(keys) != VARIABLES[credentials]:
        raise ValueError("the credentials are the variables of their kind")
    environment = {name: value for name, value in own.items() if not name.startswith(AWS_VARIABLES) and name != SWITCH}
    given = {SWITCH: "true"} if credentials is Credentials.NONE else dict(keys)
    return environment | given | {hosts_fixture.SESSION_VARIABLE: session}


def ssh_environment(own: Mapping[str, str]) -> dict[str, str]:
    """The environment `ssh` and `scp` are started with: `own`, the script's, without
    `hosts_fixture.SESSION_VARIABLE`, so that no session reaches them, nor the proxy they start,
    whatever the script was started with. The proxy takes the owner's credentials from it."""
    return {name: value for name, value in own.items() if name != hosts_fixture.SESSION_VARIABLE}


# The plugin's own log.


def plugin_logging(platform: str = sys.platform, plugin: str | None = None) -> list[Path]:
    """Where the plugin of a system reads its logging configuration: one file on Linux and on
    macOS, and on Windows the two of `SEELOG`, beside the plugin and in the installer's folder.
    `plugin` is the program that is asked about, as `program` found it: the one the `PATH` holds
    at this moment unless given. Windows' plugin looks beside the file it runs from, so a plugin
    that is a link is also looked beside where the link leads."""
    if system_of(platform) != WINDOWS:
        return [PLUGIN_LOGGING]
    found = Path(program(hosts_fixture.PLUGIN, platform) if plugin is None else plugin)
    programs, beside = os.environ.get(PROGRAM_FILES), []
    if found.is_absolute():
        beside = list(dict.fromkeys(place.with_name(SEELOG) for place in (found, Path(os.path.realpath(found)))))
    return [*beside, *([Path(programs, *PLUGIN_FOLDER, SEELOG)] if programs else [])]


def plugin_logs(platform: str = sys.platform, plugin: str | None = None) -> bool:
    """Whether a plugin has a logging configuration at this moment, and so may write a session's
    address to a log. Whatever the file holds, and whatever it is: with no file there is no log.
    A run asks once, before its first session, of the plugin its own `PATH` holds."""
    return any(os.path.lexists(place) for place in plugin_logging(platform, plugin))


# The proxy.


def write_known_hosts(known_hosts: Path, host_key: str) -> None:
    """Write a host's SSH public host key under the alias as the whole of a known-hosts file: a new
    file of the same folder, for its owner alone, renamed over the old. Its one line ends as on
    every system, whatever the system's own line ending.

    Windows refuses the rename while another program holds the old file open, as the `ssh` of
    another connection through the same stanza does while it reads it: the rename is then tried
    again, `HELD_OPEN_TRIES` times at most."""
    if not hosts_fixture.is_host_key(host_key):
        raise ValueError("a host's key is the one its enrolment read")
    handle, new = tempfile.mkstemp(dir=known_hosts.parent, prefix=f"{known_hosts.name}.")
    try:
        with os.fdopen(handle, "w", encoding="ascii", newline="\n") as file:
            file.write(f"{ALIAS} {host_key}\n")
        for left in reversed(range(HELD_OPEN_TRIES)):
            try:
                os.replace(new, known_hosts)
                break
            except PermissionError:
                if not left:
                    raise
                time.sleep(HELD_OPEN_EVERY)
    except BaseException:
        Path(new).unlink(missing_ok=True)
        raise


def take_back(known_hosts: Path) -> None:
    """Leave a known-hosts file with no entry, or leave none: the proxy that wrote the entry could
    not become the plugin, and the entry would say it had."""
    try:
        os.truncate(known_hosts, 0)
    except OSError:
        with contextlib.suppress(OSError):
            known_hosts.unlink(missing_ok=True)


def windows_word(word: str) -> str:
    """A word between double quotes, as a program of Windows reads its command line (the rules of
    its C runtime): a backslash is itself unless backslashes come before a double quote, where two
    are one, and one more makes the quote a character of the word."""
    quoted, slashes = ['"'], 0
    for character in word:
        if character == "\\":
            slashes += 1
            continue
        quoted.append("\\" * (2 * slashes + 1 if character == '"' else slashes) + character)
        slashes = 0
    return "".join([*quoted, "\\" * (2 * slashes), '"'])


def proxy_command(hand_off: Path, platform: str = sys.platform) -> str:
    """This script as the system's `ssh` takes a proxy command: one line, and each `%` doubled,
    which `ssh` would otherwise read as its own. It names the hand-off file and holds nothing of
    what is in it.

    On Linux and on macOS, OpenSSH gives the line to a shell: each word is quoted for it. Windows'
    OpenSSH starts the line itself, with no shell (`ssh_proxy_connect` where there is no `fork`,
    and `build_commandline_string` in its `contrib/win32/win32compat/misc.c`): a line that begins
    with a double quote is given to the system as it is, so each word is between double quotes,
    the program first (`windows_word`)."""
    words = [*PROXY, str(hand_off)]
    line = " ".join(map(windows_word, words)) if system_of(platform) == WINDOWS else shlex.join(words)
    return line.replace("%", "%%")


def started(session: Any, starter: Mapping[str, str], *, sign: bool, instance: str) -> tuple[dict[str, Any], str]:
    """Start a session on `instance` with the stack's document `HOST_DOCUMENT` and no parameter,
    which fixes port 22, with a client of one set of credentials, `starter`, and with `sign` give
    its address the query signature of that same set: what `StartSession` answered, and the
    client's region."""
    opener = session.client("ssm", **{SDK_NAMES[name]: value for name, value in starter.items()})
    answer = dict(opener.start_session(Target=instance, DocumentName=HOST_DOCUMENT))
    region = opener.meta.region_name
    if sign:
        owner = SdkCredentials(starter[ACCESS_KEY], starter[SECRET_KEY], starter.get(SESSION_TOKEN))
        answer["StreamUrl"] = signed(answer["StreamUrl"], owner, region)
    return answer, region


def hand(
    given: Mapping[str, Any], session: Any = None, platform: str = sys.platform
) -> tuple[list[str], dict[str, str]]:
    """The proxy's first three steps for the connection a hand-off file gives: the key pushed, the
    session started as its access says, the host's key written. What the fourth starts: the plugin's
    command line and its environment. `session` is the SDK's session of the owner's credentials,
    the default chain's unless given. A hand-off file that holds a session, one the script started
    itself for a case of the run, has the second step done: the plugin is given that session as
    it is.

    The plugin the proxy starts is the one its hand-off file names by its whole path: the one
    the run found when it started, read its version from and labels its rows with (`Run.found`).
    The proxy's own `PATH` is not asked: `ssh` starts the proxy in another folder than the run's,
    and an editor in an environment of its own, where the same `PATH` may lead to another
    install. Only a hand-off file that names none, which no run writes, leaves the proxy to find
    one. The proxy does not look for that plugin's logging configuration: the run looked once,
    before its first session.

    The plugin's command line is the variable's name, the region and `StartSession`; the session
    is the value of that variable, in the environment returned for the plugin alone
    (`plugin_environment`)."""
    named = given.get("plugin")
    plugin = program(hosts_fixture.PLUGIN, platform) if named is None else str(named)
    session = hosts_fixture.default_session() if session is None else session
    clients = hosts_fixture.connect(session)
    access, credentials, keys = Access(given["access"]), Credentials(given["credentials"]), given["keys"]
    if (access, credentials) not in PAIRS:
        raise ValueError("an access is tried with the credentials section 6.2 gives it")
    if set(keys) != VARIABLES[credentials]:
        raise ValueError("the credentials are the variables of their kind")

    pushed = clients.instance_connect.send_ssh_public_key(
        InstanceId=given["instance"], InstanceOSUser=hosts_fixture.USER, SSHPublicKey=given["public_key"]
    )
    if not pushed.get("Success"):
        raise NotPushed

    if given.get("session") is not None:
        answer, region = given["session"], clients.ssm.meta.region_name
    else:
        # The fallback starts the session with the credentials it gives the plugin, the hand-off
        # with the owner's, as one set: the client signs `StartSession` with it, and the address.
        hand_off = access is Access.HAND_OFF
        starter = frozen(session) if hand_off else keys
        answer, region = started(session, starter, sign=hand_off, instance=given["instance"])
    # The session is in the plugin's environment alone; its command line names the variable.
    environment = plugin_environment(os.environ, credentials, keys, session=hosts_fixture.session_of(answer))
    command = [plugin, hosts_fixture.SESSION_VARIABLE, region, hosts_fixture.START_SESSION]

    write_known_hosts(Path(given["known_hosts"]), given["host_key"])
    return command, environment


def relayed(read: Callable[[int], bytes]) -> Iterator[bytes]:
    """What the plugin writes, as `read` gives it, from SSH's first line on: the first line that
    begins with `SSH_START`, and every byte after it. The lines before it are the plugin's own,
    the session's ID among them, and are dropped; so is everything, when no such line comes."""
    held, inside = b"", False  # `inside`: in a line that is not SSH's, whose end has not come
    while more := read(RELAY_BYTES):
        held += more
        while held:
            if inside:
                _, ended, held = held.partition(b"\n")
                inside = not ended
            elif held.startswith(SSH_START):
                yield held
                while more := read(RELAY_BYTES):
                    yield more
                return
            elif SSH_START.startswith(held):
                break  # too few bytes to tell
            else:
                inside = True


def relay(plugin: subprocess.Popen[bytes]) -> int:
    """The proxy's fourth step once the plugin is started: give `ssh`, on the proxy's output, what
    the plugin writes from SSH's first line on (`relayed`), until the plugin's output ends, and
    return the plugin's status. A signal the module takes goes on to the plugin, which Windows can
    only end: `ssh` sends its proxy command one when it ends. When `ssh` reads no more, the plugin
    is ended."""

    def pass_on(number: int, _frame: object) -> None:
        with contextlib.suppress(OSError):
            try:
                plugin.send_signal(number)
            except ValueError:
                plugin.terminate()

    before: dict[int, Any] = {}
    try:
        # Only the main thread takes signals: elsewhere the proxy passes none on.
        with contextlib.suppress(ValueError):
            for number in SIGNALS:
                before[number] = signal.signal(number, pass_on)
        try:
            # The proxy's output as bytes, on every system.
            with open(1, "wb", buffering=0, closefd=False) as output:
                for part in relayed(plugin.stdout.read if plugin.stdout is not None else lambda _: b""):
                    left = memoryview(part)
                    while left:
                        left = left[output.write(left) :]
        except OSError:
            with contextlib.suppress(OSError):
                plugin.terminate()
        if plugin.stdout is not None:
            plugin.stdout.close()
        status = plugin.wait()
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
    return status if status >= 0 else 128 - status


def proxy(hand_off: Path, *, session: Any = None, platform: str = sys.platform) -> int:
    """What `ssh` runs as its proxy command: the four steps, the last of which starts the plugin
    on the proxy's own input, relays what it writes from SSH's first line on (`relay`) and returns
    the status it ended with. 1 when a step failed, with nothing written: the error stream goes
    to the null device from the start, the plugin's too, and the SDK's logging and Python's
    warnings are off. When the fourth step failed, the plugin a program the system could not
    start, the entry the third wrote is taken back: a known-hosts file holds an entry once `ssh`
    has ended only if its proxy started the plugin."""
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")
    # Whatever a step raises: the SDK's errors are of no one class, and each carries text of AWS's.
    try:
        null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null, 2)
        os.close(null)
        given = json.loads(hand_off.read_text(encoding="utf-8"))
        command, environment = hand(given, session, platform)
        try:
            # The descriptor 0 is the pipe `ssh` gave the proxy, for the plugin alone to read.
            plugin = subprocess.Popen(
                command, env=environment, stdin=0, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
            )
        except BaseException:
            take_back(Path(given["known_hosts"]))
            raise
        return relay(plugin)
    except Exception:  # noqa: BLE001 - see above; nothing of it is written
        return 1


# The channel's own answer (the module's docstring, "What opens").


class Unread(Exception):
    """What the service wrote on the channel that the client cannot read: no answer."""


def resolved(host: str, port: int, seconds: float) -> list[Any]:
    """The addresses of `host` on `port`, as the system resolves them within `seconds`: the
    resolver takes no timeout of its own, so it runs on a thread the client stops waiting for."""
    found: list[list[Any]] = []

    def resolve() -> None:
        with contextlib.suppress(OSError):
            found.append(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))

    worker = threading.Thread(target=resolve, daemon=True)
    worker.start()
    worker.join(seconds)
    if not found:
        raise TimeoutError
    return found[0]


def dial(host: str, port: int, seconds: float) -> Any:
    """A TLS connection to `host` on `port`, its certificate checked for that name, within
    `seconds`: the socket the client reads the channel on. The name's resolution, each address
    tried in turn and the TLS handshake all share those seconds, whatever number of addresses the
    name has. Its TLS context writes no traffic key anywhere, whatever `SSLKEYLOGFILE` the script
    was started with: those keys would read the session's token off a capture of the channel
    (section 10)."""
    deadline = time.monotonic() + seconds

    def left() -> float:
        rest = deadline - time.monotonic()
        if rest <= 0:
            raise TimeoutError
        return rest

    context = ssl.create_default_context()
    context.keylog_filename = None  # ty: ignore[invalid-assignment] - None turns key logging off; the stub reads str only
    failure: OSError = TimeoutError()
    connection: Any = None
    for family, kind, protocol, _, address in resolved(host, port, left()):
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(left())
            connection.connect(address)
            break
        except OSError as error:
            connection.close()
            connection, failure = None, error
            if isinstance(error, TimeoutError) and deadline <= time.monotonic():
                break
    if connection is None:
        raise failure
    try:
        # The handshake has what is left once the context is made and the connection is up.
        connection.settimeout(left())
        return context.wrap_socket(connection, server_hostname=host)
    except BaseException:
        connection.close()
        raise


def presigned(address: str) -> bool:
    """Whether a stream address carries a SigV4 query signature: the plugin then signs nothing."""
    return QUERY_SIGNATURE in parse_qs(urlsplit(address).query)


def stream_suffixes(region: str) -> tuple[str, ...]:
    """The DNS suffixes the plugin at the pinned release trusts for a stream address in `region`,
    started as the proxy starts it, with no SSM endpoint of its own (its `trustedDnsSuffixes`):
    those of the SSM endpoint the SDK resolves for the region, with and without dual stack, which
    are the suffixes of the region's partition, and `AMAZON_SUFFIX`. A region that no partition
    names or matches is in the first, as the SDK has it. Read from the partition data the pinned
    SDK ships, and from nothing else: the plugin's are compiled into it, so a model in the user's
    folder of the SDK or in `AWS_DATA_PATH`, which the SDK's default loader reads first, never
    widens the hosts a session is sent to."""
    bundled = os.path.join(os.path.dirname(botocore.__file__), "data")
    loader = botocore.loaders.Loader(extra_search_paths=[bundled], include_default_search_paths=False)
    partitions = loader.load_data("partitions")["partitions"]
    chosen = next(
        (
            partition
            for partition in partitions
            if region in partition.get("regions", {}) or re.match(partition["regionRegex"], region)
        ),
        partitions[0],
    )
    outputs = chosen["outputs"]
    return (outputs["dnsSuffix"], outputs["dualStackDnsSuffix"], AMAZON_SUFFIX)


def stream_host_trusted(address: str, region: str) -> bool:
    """Whether the plugin at the pinned release, started as the proxy starts it, would connect to
    the stream address `address` in `region` (its `validateStreamUrl`, E37): a host with no user
    information that ends with one of `stream_suffixes` and whose labels before it are a stream
    service and a region, directly or through an endpoint of a VPC. The proxy passes the plugin no
    list of further hosts, so the client trusts none either."""
    parts = urlsplit(address)
    host = (parts.hostname or "").lower().removesuffix(".")
    if not region.strip() or not host or "@" in parts.netloc:
        return False
    for suffix in stream_suffixes(region.lower()):
        if not host.endswith(f".{suffix}"):
            continue
        labels = host.removesuffix(f".{suffix}").split(".")
        if len(labels) == 2:
            service, named = labels
        elif len(labels) == 4 and labels[0].startswith("vpce-") and labels[3] == "vpce":
            service, named = labels[1], labels[2]
        else:
            continue
        if STREAM_REGION.fullmatch(named) and any(word in service for word in STREAM_SERVICES):
            return True
    return False


def signed_headers(address: str, credentials: SdkCredentials, region: str) -> dict[str, str]:
    """The headers of a GET of `address` signed for the service `SERVICE` and `region` with
    `credentials`, as the plugin started with those credentials signs its opening of an address
    with no query signature: the SDK's own header signer."""
    request = AWSRequest(method="GET", url=address)
    SigV4Auth(credentials, SERVICE, region).add_auth(request)
    return {name: str(value) for name, value in request.headers.items()}


def opening_request(token: str, version: str) -> bytes:
    """The one text message the plugin sends to open a session's data channel, its
    `OpenDataChannelInput`, with the session's token: the plugin's own fields."""
    return json.dumps(
        {
            "MessageSchemaVersion": OPENING_SCHEMA,
            "RequestId": str(uuid.uuid4()),
            "TokenValue": token,
            "ClientId": str(uuid.uuid4()),
            "ClientVersion": version,
        }
    ).encode()


def masked_frame(opcode: int, payload: bytes) -> bytes:
    """One whole frame from the client, masked as a client's must be (RFC 6455, section 5.3)."""
    size = len(payload)
    if size < 126:
        header = struct.pack("!BB", 0x80 | opcode, 0x80 | size)
    elif size < 1 << 16:
        header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, size)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, size)
    mask = os.urandom(4)
    return header + mask + bytes(byte ^ mask[at % 4] for at, byte in enumerate(payload))


class Reader:
    """What the service writes on `connection`, read by the byte count asked, each read within
    what is left of `deadline` on `clock`, as is each write of the client's. A connection that
    ended gives `Unread`; a timeout or a network error goes up as the system raised it."""

    def __init__(self, connection: Any, deadline: float, clock: Callable[[], float]) -> None:
        self.connection, self.deadline, self.clock, self.held = connection, deadline, clock, b""

    def _bound(self) -> None:
        left = self.deadline - self.clock()
        if left <= 0:
            raise TimeoutError
        self.connection.settimeout(left)

    def send(self, data: bytes) -> None:
        self._bound()
        self.connection.sendall(data)

    def _more(self) -> None:
        self._bound()
        more = self.connection.recv(RELAY_BYTES)
        if not more:
            raise Unread
        self.held += more

    def exactly(self, size: int) -> bytes:
        while len(self.held) < size:
            self._more()
        taken, self.held = self.held[:size], self.held[size:]
        return taken

    def skip(self, size: int, check: Callable[[bytes], object] | None = None) -> None:
        """Read past `size` bytes, keeping none of them: a frame's payload of any length. Each
        piece read is given to `check` first, when one is given."""
        while size:
            if not self.held:
                self._more()
            taken = min(size, len(self.held))
            if check is not None:
                check(self.held[:taken])
            self.held, size = self.held[taken:], size - taken

    def waiting(self) -> bool:
        """Whether the service has already written anything the client has not asked for: what
        `held` keeps, or what a read that does not wait finds on the connection, decrypted or not
        yet, or its end. A TLS record that holds no data, such as a session ticket, is none."""
        if self.held:
            return True
        self.connection.setblocking(False)
        try:
            more = self.connection.recv(RELAY_BYTES)
        except (ssl.SSLWantReadError, BlockingIOError):
            return False
        if not more:
            raise Unread
        # What was found is kept, to be read as frames.
        self.held += more
        return True

    def head(self) -> bytes:
        """The answer to the upgrade, up to its empty line, of at most `HEAD_BYTES`."""
        while HTTP_END not in self.held:
            if len(self.held) > HEAD_BYTES:
                raise Unread
            self._more()
        head, _, self.held = self.held.partition(HTTP_END)
        return head


def upgraded(head: bytes, key: str) -> bool | None:
    """Whether the answer to the upgrade, `head`, is the switch to a WebSocket for the `key` the
    client sent (RFC 6455, section 4.1): false for a final HTTP status other than 101, the upgrade
    refused; None for an interim answer, a 1xx other than 101, which comes before the final one
    (RFC 9110, section 15.2); `Unread` for a 101 the client cannot check, or an answer that is no
    HTTP. A 101 is the
    switch when its field lines, each a name and a value, those of a name taken together as one
    list (RFC 9110, section 5.3), hold exactly one accept value, the key's, an upgrade to
    `websocket` alone, a connection list that names the upgrade, and no extension and no
    subprotocol, since the client offered none."""
    status, *lines = head.decode("latin-1").split("\r\n")
    words = status.split(" ", 2)
    # A status line is the version and a status of three digits (RFC 9110, section 15); an interim
    # answer, 1xx, other than the switch refuses nothing: the final answer follows it.
    if len(words) < 2 or not re.fullmatch(r"HTTP/\d\.\d", words[0]) or not re.fullmatch(r"[1-5]\d\d", words[1]):
        raise Unread
    code = int(words[1])
    if code != SWITCHING:
        return None if code < 200 else False
    fields: dict[str, list[str]] = {}
    for line in lines:
        name, colon, value = line.partition(":")
        # A line with no name, such as one folded onto the line before it, is no field to read.
        if not colon or not FIELD_NAME.fullmatch(name):
            raise Unread
        fields.setdefault(name.lower(), []).append(value.strip(" \t"))

    def listed(name: str) -> list[str]:
        return [item.strip(" \t").lower() for value in fields.get(name, []) for item in value.split(",") if item.strip(" \t")]

    expected = base64.b64encode(hashlib.sha1((key + WEBSOCKET_GUID).encode()).digest()).decode()
    if (
        fields.get("sec-websocket-accept") != [expected]
        or listed("upgrade") != ["websocket"]
        or "upgrade" not in listed("connection")
        # An extension or a subprotocol field, even an empty one, answers an offer the client did
        # not make.
        or "sec-websocket-extensions" in fields
        or "sec-websocket-protocol" in fields
    ):
        raise Unread
    return True


def first_answer(reader: Reader) -> bool:
    """Read the service's frames until one answers: a data message, a binary frame, is an opening;
    a close frame before it, a refusal. A ping, a pong or a text message answers nothing and is
    read past, unanswered. A frame answers only once all of it has arrived: one cut short within
    the bound is no answer, whatever its length. A frame the client cannot read, one that breaks
    RFC 6455, section 5, is `Unread`: masked, with a reserved bit and no extension agreed, of an
    unknown opcode, a length not in its fewest bytes, a control frame that is cut in fragments or
    longer than 125 bytes, a fragment out of order, a text message that is no UTF-8 (section 8.1),
    or a close whose body is no status code a peer may send and UTF-8 reason."""
    fragmented = False
    text: codecs.IncrementalDecoder | None = None
    while True:
        first, second = reader.exactly(2)
        final, opcode, size = bool(first & 0x80), first & 0x0F, second & 0x7F
        if second & 0x80 or first & 0x70:
            raise Unread  # a server's frame is never masked (section 5.1), and no extension was agreed
        if opcode not in (CONTINUATION, TEXT, BINARY, CLOSE, PING, PONG):
            raise Unread
        if size == SHORT_LENGTH:
            (size,) = struct.unpack("!H", reader.exactly(2))
            if size < SHORT_LENGTH:
                raise Unread
        elif size == SHORT_LENGTH + 1:
            (size,) = struct.unpack("!Q", reader.exactly(8))
            if size >> 63 or size < MEDIUM_LENGTH:
                raise Unread
        if opcode >= CLOSE:
            if not final or size > CONTROL_BYTES:
                raise Unread
            body = reader.exactly(size)
            if opcode == CLOSE:
                return closed(body)
            continue
        if (opcode == CONTINUATION) != fragmented:
            raise Unread
        if opcode == TEXT:
            text = codecs.getincrementaldecoder("utf-8")()
        # A piece of a text message that is no UTF-8 raises UnicodeError, no answer.
        reader.skip(size, text.decode if text is not None else None)
        if opcode == BINARY:
            return True
        fragmented = not final
        if final and text is not None:
            text.decode(b"", final=True)  # a text message cut inside a character is no UTF-8
            text = None


def closed(body: bytes) -> bool:
    """A close frame's `body` read as a refusal: false, the channel did not open. `Unread` for a
    body that is no status code a peer may send with a UTF-8 reason (RFC 6455, sections 5.5.1 and
    7.4, and the IANA registry of close codes)."""
    if not body:
        return False
    if len(body) < 2:
        raise Unread
    (code,) = struct.unpack("!H", body[:2])
    if code not in CLOSE_CODES:
        raise Unread
    body[2:].decode()  # a reason that is no UTF-8 raises UnicodeError, no answer
    return False


def open_channel(
    address: str,
    token: str,
    *,
    region: str,
    version: str,
    credentials: SdkCredentials | None = None,
    clock: Callable[[], float] = time.monotonic,
    ready: Callable[[], bool] | None = None,
    sent: Callable[[], object] | None = None,
) -> bool | None:
    """Whether the data channel of the session whose stream address is `address` opens, as the
    channel itself answers (the module's docstring, "What opens"): true for a data message from
    the service after the request to open, false for the upgrade refused or a close before any
    data message, and None for anything else within `CHANNEL_SECONDS`. The upgrade is signed with
    `credentials`, when given, for an address with no query signature, as the plugin signs it. The
    one message sent is the request to open, with `token`. `ready`, when given, is asked last
    before it goes out: when it answers false, the request is not sent and there is no answer.
    `sent`, when given, is called once it went out; the connection is closed at once, and nothing
    of what either side wrote is kept."""
    deadline = clock() + CHANNEL_SECONDS
    parts = urlsplit(address)
    if parts.scheme != WSS or not parts.hostname or not stream_host_trusted(address, region):
        # An address the plugin would not open: nothing of the session or of a credential is sent.
        return None
    host, port = parts.hostname, parts.port or TLS_PORT
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    key = base64.b64encode(os.urandom(16)).decode()
    headers = {"Host": parts.netloc}
    if credentials is not None and not presigned(address):
        headers |= signed_headers(address, credentials, region)
    headers |= {
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Key": key,
        "Sec-WebSocket-Version": "13",
    }
    upgrade = f"GET {target} HTTP/1.1\r\n" + "".join(f"{name}: {value}\r\n" for name, value in headers.items())
    connection: Any = None
    try:
        connection = dial(host, port, max(deadline - clock(), 0.001))
        reader = Reader(connection, deadline, clock)
        reader.send(upgrade.encode() + b"\r\n")
        # Interim answers are read past, each within the bound, to the final one.
        while (switched := upgraded(reader.head(), key)) is None:
            pass
        if not switched:
            return False
        # The request is made whole first, so that nothing stands between the last look at the
        # channel and its sending.
        request = masked_frame(TEXT, opening_request(token, version))
        if reader.waiting():
            # The service wrote on the channel before it was asked anything, whether or not it
            # came in the same read as the upgrade's answer. A close before any data message is a
            # refusal, and the request is not sent; a data message before the request is no
            # opening after it, and what follows could not be told from it: no answer.
            if first_answer(reader):
                raise Unread
            return False
        if ready is not None and not ready():
            # What the opening was to measure no longer holds: the token is not sent.
            return None
        reader.send(request)
        if sent is not None:
            sent()
        return first_answer(reader)
    except (OSError, ValueError, UnicodeError, struct.error, Unread):
        # A timeout, a network or TLS error, or what the client cannot read: no answer.
        return None
    finally:
        if connection is not None:
            with contextlib.suppress(OSError):
                connection.close()


# The connection.


class NoConnection(Exception):
    """A connection that ended before its program started. `error` is the class name of the SDK's
    error behind it, if one was."""

    def __init__(self, error: str | None = None) -> None:
        super().__init__(error)
        self.error = error


@dataclass(frozen=True)
class Attempt:
    """A connection that `ssh` was started for: how it ended, and whether its proxy started the
    plugin. The proxy writes the host's key once the key is pushed and the session started, and
    then starts the plugin, or takes the entry back when the system could not start it:
    `handed` is whether the known-hosts file held an entry when `ssh` ended. Without it, nothing
    tried to open the session's data channel."""

    connection: Connection
    handed: bool


@contextlib.contextmanager
def unsignalled() -> Generator[None]:
    """No signal `hosts_fixture` takes is taken inside the block: one that arrives there is taken
    when the block ends, and interrupts the run then. Only a POSIX system holds signals back so:
    on Windows, where a client run starts no session of its own, the block holds none."""
    if not hasattr(signal, "pthread_sigmask"):
        yield
        return
    held = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)


class FirstLine(threading.Thread):
    """What a process writes first to its standard output, up to the end of a line, read in a
    thread of its own: only a POSIX system can wait on a pipe for a time. A line that never comes
    leaves the thread reading until the process has ended and its output with it."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        super().__init__(daemon=True)
        self._output = process.stdout
        self._read: queue.SimpleQueue[bytes] = queue.SimpleQueue()
        self.start()

    def run(self) -> None:
        try:
            self._read.put(b"" if self._output is None else self._output.readline())
        except (OSError, ValueError):
            self._read.put(b"")

    def within(self, seconds: float) -> bytes:
        """The line, when it was read within `seconds`: nothing otherwise."""
        try:
            return self._read.get(timeout=max(seconds, 0.0))
        except queue.Empty:
            return b""


class Run(hosts_fixture.Script):
    """One run of S13: the shared module's script, whose `connect` is a connection through the
    proxy. `unrelated` holds the made-up credentials of the run, which are never printed. Entering
    the block refuses as the module's does, and before it, with `PluginLogs` and the sentence
    `PLUGIN_LOGS`, while the plugin has a logging configuration: the one look of the run.

    For the cases of the run `linux` it also copies a file with `scp` (`copy`), holds a connection
    (`held`), starts a session itself (`open_session`, `probe`) and ends each one it started
    (`end_sessions`): `sessions_ended` and `sessions_left` count them."""

    def __init__(
        self,
        *,
        session: Any = None,
        out: Callable[[str], object] = hosts_fixture.say,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = time.sleep,
        platform: str = sys.platform,
    ) -> None:
        super().__init__(SPIKE, session=session, out=out, clock=clock, sleep=sleep)
        # The system the run's own command lines are built for.
        self.platform = platform
        # The run's plugin, by its whole path, once it is found (`found`).
        self.plugin: str | None = None
        self.unrelated = made_up()
        # The SDK's session the role is found and assumed with, and the role once it is found.
        self._owner = session
        self._role: str | None = None
        # The sessions the script started itself and has not ended yet, by their IDs, and how
        # many it ended and could not end.
        self._sessions: list[str] = []
        # The one set of credentials each session `open_session` started was started with, by the
        # session's ID, so that its address signed afresh is signed with that same set: credentials,
        # never printed.
        self._starters: dict[str, dict[str, str]] = {}
        self.sessions_ended = 0
        self.sessions_left = 0
        # How many keys and files the script made in its folder for a case.
        self._made = 0

    def _prepare(self) -> None:
        """This script's own condition on the machine, then the module's: the plugin's logging
        configuration is looked for once, here, before a host is launched or a session started."""
        started = self._clock()
        if plugin_logs(self.platform, self.found()):
            self._step(Step.MACHINE, REFUSED, started)
            self._out(PLUGIN_LOGS)
            raise PluginLogs
        super()._prepare()

    def found(self) -> str:
        """The run's plugin: the one the `PATH` holds when the run first asks, by a path that
        holds in whatever folder a program is started. It is found once. The run looks for its
        logging configuration, reads its version for the label `plugin` (`versions`) and names
        it in each hand-off file, so that each proxy starts that one (`hand`): the label of a row
        is the version of the plugin its case ran."""
        if self.plugin is None:
            self.plugin = program(hosts_fixture.PLUGIN, self.platform)
        return self.plugin

    def connect(
        self,
        host: Host,
        host_key: str,
        command: str,
        *,
        access: Access = Access.HAND_OFF,
        credentials: Credentials = Credentials.NONE,
        session: Mapping[str, str] | None = None,
        keys: Mapping[str, str] | None = None,
    ) -> Connection:
        """Connect to `host` once through the proxy and run `command` on it, the session started as
        `access` says, with the stack's document and no parameter, and the plugin with
        `credentials`: the hand-off with the credentials `none` unless given. The proxy writes
        `host_key`, the SSH public host key the enrolment read, and `ssh` trusts it alone. The
        outcome, and the command's status and output.

        With `session`, the proxy starts none: the plugin is given that one, its ID, its address
        and its token as they are. With `keys`, the credentials `session` are those, and the role
        is not assumed again."""
        attempt = self.attempt(
            host, host_key, command, access=access, credentials=credentials, session=session, keys=keys
        )
        return Connection(Outcome.NOT_CONNECTED) if attempt is None else attempt.connection

    def attempt(self, host: Host, host_key: str, command: str, **how: Any) -> Attempt | None:
        """Connect as `connect` does with `how`, for a case of the run, which must tell a
        connection that failed from one that was not tried: None when `ssh` was not started,
        whatever failed before it, and else the connection with how far its proxy came."""
        started = self._clock()
        try:
            folder, hand_off, known_hosts, options = self._prepared(host, host_key, **how)
        except NoConnection as none:
            self._step(Step.CONNECT, Outcome.NOT_CONNECTED.value, started, none.error)
            return None
        attempt = self._ran(
            folder, hand_off, known_hosts, [program("ssh", self.platform), *options, ALIAS, "--", command]
        )
        self._step(
            Step.CONNECT, (Outcome.NOT_CONNECTED if attempt is None else attempt.connection.outcome).value, started
        )
        return attempt

    def copy(self, host: Host, host_key: str, source: str, target: str, **how: Any) -> tuple[bool, float] | None:
        """Copy one file with `scp`, which runs with the options of `ssh` and the same proxy, as
        `connect` connects with `how`. `source` and `target` are the name of a file of the run's
        folder, or, after the alias and a colon, of one in the user's home on the host. Whether
        `scp` exited with 0 and the seconds it ran, from its start to its end, the connection it
        opens included and nothing of what the script does before it; or None when it could not be
        started."""
        started = self._clock()
        try:
            folder, hand_off, _, options = self._prepared(host, host_key, **how)
        except NoConnection as none:
            self._step(Step.CONNECT, Outcome.NOT_CONNECTED.value, started, none.error)
            return None
        copied: tuple[bool, float] | None = None
        try:
            # What `scp` and its `ssh` write is dropped unread.
            began = self._clock()
            ended = subprocess.run(
                [program("scp", self.platform), *options, source, target],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=folder,
                check=False,
                env=ssh_environment(os.environ),
            )
            copied = ended.returncode == 0, self._clock() - began
        except (OSError, ValueError):
            pass
        finally:
            with contextlib.suppress(OSError):
                hand_off.unlink(missing_ok=True)
        self._out(f"copy: {NOT_TRIED if copied is None else COPIED if copied[0] else NOT_COPIED}")
        return copied

    @contextlib.contextmanager
    def held(
        self,
        host: Host,
        host_key: str,
        command: str,
        word: str,
        *,
        forward: tuple[int, int] | None = None,
        **how: Any,
    ) -> Generator[subprocess.Popen[bytes] | None]:
        """Hold a connection through the proxy, as `connect` connects with `how`: `ssh` runs
        `command` on the host with no input, and the block is given its process once the command
        wrote `word` as its first line, or None when it did not within `HELD_SECONDS`. With
        `forward`, a port of this machine's loopback and one of the host's, `ssh` forwards the
        first to the second. When the block ends, `ssh` is ended. What `ssh` writes to its error
        stream is dropped unread."""
        started = self._clock()
        try:
            folder, hand_off, _, options = self._prepared(host, host_key, **how)
        except NoConnection as none:
            self._step(Step.CONNECT, Outcome.NOT_CONNECTED.value, started, none.error)
            yield None
            return
        if forward is not None:
            options += ["-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{forward[0]}:127.0.0.1:{forward[1]}"]
        process: subprocess.Popen[bytes] | None = None
        first: FirstLine | None = None
        try:
            try:
                process = subprocess.Popen(
                    [program("ssh", self.platform), *options, ALIAS, "--", command],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=folder,
                    env=ssh_environment(os.environ),
                )
            except (OSError, ValueError):
                self._step(Step.CONNECT, Outcome.NOT_CONNECTED.value, started)
                yield None
                return
            first = FirstLine(process)
            connected = first.within(HELD_SECONDS).rstrip(b"\r\n") == word.encode()
            self._step(Step.CONNECT, (Outcome.RAN if connected else Outcome.NOT_CONNECTED).value, started)
            yield process if connected else None
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=CLOSE_SECONDS)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                # The output is closed once nothing reads it: `ssh` has ended, and so has the read.
                if first is not None:
                    first.join(CLOSE_SECONDS)
                if process.stdout is not None and not (first is not None and first.is_alive()):
                    process.stdout.close()
            with contextlib.suppress(OSError):
                hand_off.unlink(missing_ok=True)

    def stanza(self, host: Host, host_key: str, **how: Any) -> tuple[str, Path] | None:
        """One stanza of a configuration file of `ssh` for `host`, as an editor that works over SSH
        reads one, and the hand-off file its proxy command names. Its alias, its user, its
        identity, its known-hosts file with no entry, its strict checking, its keepalive and its
        proxy command are those of a connection of the run made with `how`, as `connect` makes it;
        the two files are named by their whole paths, since the editor starts `ssh` wherever it
        likes. Every connection through the stanza runs the proxy with that one hand-off file,
        which the caller removes when the editor is done: until then the stanza opens the host.
        None when it could not be made."""
        started = self._clock()
        try:
            folder, hand_off, known_hosts, _ = self._prepared(host, host_key, **how)
        except NoConnection as none:
            self._step(Step.CONNECT, Outcome.NOT_CONNECTED.value, started, none.error)
            return None
        identity = folder / f"key-{self._connections}"

        def named(path: Path) -> str:
            # A path between double quotes, with `/` on every system and no `%` of `ssh`'s own.
            return '"' + path.as_posix().replace("%", "%%") + '"'

        options = {
            "HostKeyAlias": ALIAS,
            "User": hosts_fixture.USER,
            "IdentityFile": named(identity),
            "IdentitiesOnly": "yes",
            "UserKnownHostsFile": named(known_hosts),
            "GlobalKnownHostsFile": null_device(self.platform),
            "StrictHostKeyChecking": "yes",
            "UpdateHostKeys": "no",
            "ServerAliveInterval": str(KEEPALIVE),
            "ProxyCommand": proxy_command(hand_off, self.platform),
        }
        lines = [f"Host {ALIAS}", *(f"    {name} {value}" for name, value in options.items())]
        return "\n".join(lines) + "\n", hand_off

    # What the cases of the run `linux` need besides a connection.

    def client(self, service: str, keys: Mapping[str, str]) -> Any:
        """A client of the SDK that signs with `keys`, credentials as the variables that hold
        them: the role's, for a call of the fallback."""
        return self._session_of_owner().client(service, **{SDK_NAMES[name]: value for name, value in keys.items()})

    def role(self) -> str:
        """The ARN of the connect role. It names the account: never printed."""
        if self._role is None:
            self._role = connect_role(self._session_of_owner().client("iam"))
        return self._role

    def open_session(self, host: Host, *, sign: bool = False, keys: Mapping[str, str] | None = None) -> dict[str, str]:
        """Start a session on `host` with the stack's document and no parameter, as the proxy does:
        with the owner's credentials, and with `sign` its address signed with that same set, as
        the hand-off does; or with `keys`, the fallback's credentials, unsigned. Its ID, its
        address and its token: session material, never printed. The run ends the session
        (`end_sessions`): no signal is taken between its start and its record."""
        owner = self._session_of_owner()
        starter = frozen(owner) if keys is None else dict(keys)
        with unsignalled():
            answer, _ = started(owner, starter, sign=sign, instance=host.instance)
            self._sessions.append(answer["SessionId"])
        self._starters[answer["SessionId"]] = starter
        return {name: answer[name] for name in ("SessionId", "StreamUrl", "TokenValue")}

    def afresh(self, session: Mapping[str, str]) -> dict[str, str]:
        """`session`, one `open_session` started, with its address, as `StartSession` answered it,
        signed now (`signed`) with the one set of credentials that started it, whatever the owner's
        became since: valid `ADDRESS_SECONDS` seconds from now, whatever became of an earlier
        signature, so that what changed since its start is the time alone."""
        keys = self._starters[session["SessionId"]]
        credentials = SdkCredentials(keys[ACCESS_KEY], keys[SECRET_KEY], keys.get(SESSION_TOKEN))
        return {**session, "StreamUrl": signed(session["StreamUrl"], credentials, self.clients.ssm.meta.region_name)}

    def opens(
        self,
        session: Mapping[str, str],
        keys: Mapping[str, str] | None = None,
        *,
        version: str,
        ready: Callable[[], bool] | None = None,
        sent: Callable[[], object] | None = None,
    ) -> bool | None:
        """Whether the data channel of `session` opens, as the channel answers the script's own
        client (`open_channel`), with the session's address and token, in the region of the run's
        clients, the plugin's `version` as the client's, and the upgrade signed with `keys`, the
        fallback's credentials, when given: no proxy, no plugin and no `ssh` is started. None when
        it gave no answer. `ready`, when given, is asked last before the token goes out, which it
        then does not when `ready` answers false (no answer); `sent`, when given, is called once
        the token went out."""
        credentials = (
            None if keys is None else SdkCredentials(keys[ACCESS_KEY], keys[SECRET_KEY], keys.get(SESSION_TOKEN))
        )
        return open_channel(
            session["StreamUrl"],
            session["TokenValue"],
            region=self.clients.ssm.meta.region_name,
            version=version,
            credentials=credentials,
            ready=ready,
            sent=sent,
        )

    def probe(self, client: Any, **asked: Any) -> None:
        """Start a session with `client`, as a call whose answer is read by its code alone. Of
        what an allowed call returns only the session's ID is taken, to end the session, which is
        done at once and with the owner's credentials. The rest is dropped unread."""
        with unsignalled():
            self._sessions.append(client.start_session(**asked)["SessionId"])
        self.end_sessions()

    def end_sessions(self) -> bool:
        """End every session the script started and has not ended, with the owner's credentials:
        a call that failed is made again, `END_TRIES` times at most. Whether each one was ended.
        One that was not is kept, and tried again at each later call, the run's last included:
        `sessions_left` counts those the last call left. No signal is taken meanwhile, so an
        interrupted run ends each one before it stops."""
        with unsignalled():
            ended = [self._end_session(session) for session in self._sessions]
            self._sessions = [session for session, gone in zip(self._sessions, ended, strict=True) if not gone]
        self.sessions_ended += sum(ended)
        self.sessions_left = len(self._sessions)
        return all(ended)

    def ended(self, session: Mapping[str, str]) -> bool:
        """End the sessions the script started (`end_sessions`): whether this one of them was
        ended, whatever became of the others."""
        self.end_sessions()
        return session["SessionId"] not in self._sessions

    def _end_session(self, session: str) -> bool:
        for tried in range(END_TRIES):
            if tried:
                self._sleep(END_EVERY)
            try:
                self.clients.ssm.terminate_session(SessionId=session)
            except CALL_ERRORS:
                continue
            return True
        return False

    def made_key(self) -> str:
        """The public half of a key pair the script made, in its folder: a key that is not the
        host's, and that no host admits."""
        self._made += 1
        return make_key_pair(self._private() / f"made-{self._made}", self.platform)

    def file(self, size: int) -> Path:
        """A new file of the run's folder that holds `size` random bytes, for its owner alone."""
        self._made += 1
        path = self._private() / f"file-{self._made}"
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
            for start in range(0, size, CHUNK):
                file.write(os.urandom(min(CHUNK, size - start)))
        return path

    def _session_of_owner(self) -> Any:
        if self._owner is None:
            self._owner = hosts_fixture.default_session()
        return self._owner

    def assume(self, host: Host) -> dict[str, str]:
        """The fallback's credentials for one host, as the three variables that hold them: the
        connect role, assumed with the owner's credentials for `ROLE_SECONDS` seconds under
        `session_policy`, which names that host and the stack's document alone. They are a
        credential: never printed."""
        role = self.role()
        policy = session_policy(role=role, region=self.clients.ssm.meta.region_name, instance=host.instance)
        answer = (
            self._session_of_owner()
            .client("sts")
            .assume_role(
                RoleArn=role,
                RoleSessionName=f"s13-{secrets.token_hex(8)}",
                DurationSeconds=ROLE_SECONDS,
                Policy=json.dumps(policy),
            )
        )
        given = answer["Credentials"]
        return {
            ACCESS_KEY: given["AccessKeyId"],
            SECRET_KEY: given["SecretAccessKey"],
            SESSION_TOKEN: given["SessionToken"],
        }

    def _prepared(
        self,
        host: Host,
        host_key: str,
        *,
        access: Access = Access.HAND_OFF,
        credentials: Credentials = Credentials.NONE,
        session: Mapping[str, str] | None = None,
        keys: Mapping[str, str] | None = None,
    ) -> tuple[Path, Path, Path, list[str]]:
        """What one connection starts from: its key pair, its known-hosts file with no entry and
        its hand-off file, written, in the run's folder. The folder, the hand-off file, which the
        caller removes once the connection has ended, the known-hosts file, and the options of
        `ssh` for it, the words of its command line between the program and the host's name.
        `NoConnection` for what fails here, with the class name of the SDK's error behind it, if
        one was."""
        if not hosts_fixture.is_host_key(host_key):
            raise ValueError("a host's key is the one its enrolment read")
        if (access, credentials) not in PAIRS:
            raise ValueError("an access is tried with the credentials section 6.2 gives it")
        self._connections += 1
        try:
            # A folder that cannot be made is a connection that cannot be: an outcome, not an error.
            folder = self._private()
            identity = folder / f"key-{self._connections}"
            known_hosts = folder / f"known-hosts-{self._connections}"
            hand_off = folder / f"hand-off-{self._connections}"
            public = make_key_pair(identity, self.platform)
            # No entry: the proxy writes the host's key, and `ssh` reads it after.
            known_hosts.touch(mode=0o600, exist_ok=False)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise NoConnection from None
        try:
            held: dict[str, str] = {}
            if credentials is Credentials.UNRELATED:
                held = dict(self.unrelated)
            elif credentials is Credentials.SESSION:
                held = self.assume(host) if keys is None else dict(keys)
        except CALL_ERRORS as error:
            raise NoConnection(type(error).__name__) from None
        given = {
            "instance": host.instance,
            "access": access.value,
            "credentials": credentials.value,
            "public_key": public,
            "host_key": host_key,
            "known_hosts": str(known_hosts),
            "keys": held,
            "session": None if session is None else dict(session),
            # The plugin the proxy starts: the one the run's label `plugin` is the version of.
            "plugin": self.found(),
        }
        words = hosts_fixture.ssh_command(
            identity=identity.name,
            known_hosts=known_hosts.name,
            proxy=proxy_command(hand_off, self.platform),
            command="true",
        )
        # The module's options, with the keepalive among them, without the program, the host's
        # name and the command, and with the null device as the system's OpenSSH names it.
        null = (f"={os.devnull}", f"={null_device(self.platform)}")
        named = [word.removesuffix(null[0]) + null[1] if word.endswith(null[0]) else word for word in words[3:-3]]
        options = [*words[1:3], "-o", f"ServerAliveInterval={KEEPALIVE}", *named]
        try:
            # For the owner alone from its making, like the folder it is in.
            with os.fdopen(os.open(hand_off, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
                json.dump(given, file)
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                hand_off.unlink(missing_ok=True)
            raise NoConnection from None
        return folder, hand_off, known_hosts, options

    def _ran(self, folder: Path, hand_off: Path, known_hosts: Path, words: list[str]) -> Attempt | None:
        """One `ssh` with one command, from its start to its end: None when it could not be
        started."""
        try:
            # `ssh` is started in the folder, as the module starts it, with the script's environment,
            # which the proxy takes the owner's credentials from.
            ended = subprocess.run(
                words,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                cwd=folder,
                check=False,
                env=ssh_environment(os.environ),
            )
        except (OSError, ValueError):
            # `ssh` could not be started with this command.
            return None
        finally:
            # The connection has ended: its proxy has read the file, and nothing else will.
            with contextlib.suppress(OSError):
                hand_off.unlink(missing_ok=True)
        # The proxy writes the host's key last before it starts the plugin, and takes it back
        # if it could not: a file with no entry is a proxy that started no plugin.
        try:
            handed = known_hosts.stat().st_size > 0
        except OSError:
            handed = False
        # The error stream of `ssh` tells the outcome and goes no further.
        outcome = hosts_fixture.outcome_of(ended.returncode, ended.stderr.decode(errors="replace"))
        if outcome is not Outcome.RAN:
            return Attempt(Connection(outcome), handed)
        return Attempt(Connection(outcome, ended.returncode, ended.stdout), handed)


# The run `linux`.

RUN = LINUX
SYSTEM = LINUX
# The runs of the two other systems of S13's pass condition: the client runs, each named after
# its system.
OTHER_RUNS = (MACOS, WINDOWS)
RECORD = hosts_record.FOLDER / "s13.md"
# The pass condition of S13: the first sentence of the Pass column of its row of the design's
# section 12, the backticks around row names dropped.
PASS_CONDITION = (
    "With the current plugin, connects and refuses_a_wrong_host_key hold on macOS, Linux and"
    " Windows, the client cases using the hand-off with the stack's document on each, which also"
    " shows the known-hosts order on the three; and, on Linux, a token opens no other session and"
    " stops opening its own within 120 s of that session's end while each control opens, and a"
    " quiet connection stays up an hour."
)

SIZE = "small"
# The seat of each host: host 1 in seat 1, and host 2 in seat 2, which stands for another student's.
SEATS = (1, 2)

# The rows: the deciding ones, those recorded to size the exposure, the fallback's, and the others.
CONNECTS = "connects"
ANOTHER_SESSION = "token_opens_another_session"
ENDED_SESSION = "opens_an_ended_session"
UNTIL_REFUSED = "seconds_until_refused_after_session_end"
WRONG_KEY = "refuses_a_wrong_host_key"
QUIET_MINUTES, HELD_AN_HOUR = "quiet_minutes", "quiet_connection_held_an_hour"
AFTER_MINUTES = "token_opens_after_minutes"
IN_USE, SURVIVES = "token_opens_while_in_use", "first_connection_survives"
BROKEN_SIGNATURE = "opens_with_a_broken_signature"
STARTS = "starts"
ANOTHER_DOCUMENT = "starts_with_another_document"
ANOTHER_HOST = "starts_on_another_host"
ANOTHER_PORT = "starts_on_another_port"
NOT_ITS_OWN = "opens_a_session_it_did_not_start"
ALLOWED = "allowed"
ROUND_TRIP = "scp_round_trip"
FORWARDING = "port_forwarding"
COPY_SECONDS, COPY_SPEED = "copy_seconds", "copy_megabytes_per_second"
SECONDS_UNTIL_CLOSED, CLOSED = "seconds_until_closed_after_host_end", "closed_after_host_end"
IDLE_LIMIT = "idle_limit_minutes"
EDITOR = "editor_over_ssh"

# The connections of `connects` through the hand-off, in their order, in the run `linux` and in a
# client run: the plugin's credential lookup off, and a machine that holds unrelated credentials.
CONNECTIONS = (Credentials.NONE, Credentials.UNRELATED)
# How every later connection of a run is made: through the hand-off, the lookup off.
HAND: Mapping[str, Any] = {"access": Access.HAND_OFF, "credentials": Credentials.NONE}
# What a client run tries, on the one host it launches in seat 1: the cases the client's system
# can change.
CLIENT_CASES = (CONNECTS, WRONG_KEY, ROUND_TRIP, FORWARDING)
# The minutes a token is left unopened in `token_opens_after_minutes`, and the seconds after a
# second opening at which the first connection is looked at.
MINUTES = (2, 10)
SURVIVE_SECONDS = 10.0
# The seconds after a session's end at which `opens_an_ended_session` tries its token, in
# increasing order: the last decides (section 12, row S13), the others are recorded.
ENDED_SECONDS = (0, 15, 30, 60, 90, 120)
DECIDING_SECONDS = ENDED_SECONDS[-1]
# The documents the fallback is refused with, by their label: the name a session is started with,
# none for the default shell, and the parameters each takes, as AWS documents them; AWS's SSH
# document among them, which the role allows and the session policy does not name. A parameter
# the service does not take leaves the case not tried: it is no refusal.
DEFAULT_SHELL = "default-shell"
OTHER_DOCUMENTS: Mapping[str, tuple[str | None, Mapping[str, list[str]]]] = {
    DEFAULT_SHELL: (None, {}),
    hosts_fixture.SSH_DOCUMENT: (hosts_fixture.SSH_DOCUMENT, {"portNumber": ["22"]}),
    "AWS-StartPortForwardingSession": ("AWS-StartPortForwardingSession", {"portNumber": ["22"]}),
    "AWS-StartPortForwardingSessionToRemoteHost": (
        "AWS-StartPortForwardingSessionToRemoteHost",
        {"host": ["localhost"], "portNumber": ["22"]},
    ),
    "AWS-StartInteractiveCommand": ("AWS-StartInteractiveCommand", {"command": ["true"]}),
}
# The other actions the fallback's credentials are tried on, in their order.
ACTIONS = (
    "ec2:DescribeInstances",
    "ec2:TerminateInstances",
    "ec2-instance-connect:SendSSHPublicKey",
    "ssm:SendCommand",
    "ssm:GetParameter",
    "ssm:TerminateSession",
    "sts:AssumeRole",
)
# The document `ssm:SendCommand` is tried with, where the made-up parameter is looked for, and a
# port other than 22.
SHELL_SCRIPT = "AWS-RunShellScript"
CONFIG_PATH = "/rhi/config/"
OTHER_PORT = 2222

# The codes an answer is read by: an allowed call besides a success, a refused one, and a refused
# one for `starts_on_another_port` alone, where a document that fixes its port takes no parameter.
# `ParameterNotFound` is an allowed call only where the script asked for the name it made up: IAM
# let the call through, and no parameter has that name.
ALLOWED_CODES = frozenset({"DryRunOperation"})
NOT_FOUND, GET_PARAMETER = "ParameterNotFound", "ssm:GetParameter"
REFUSED_CODES = frozenset({"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"})
PORT_CODES = frozenset({"InvalidDocument", "ValidationException"})

# The version of the plugin and of OpenSSH, as a label of a row holds them, and where OpenSSH's is
# in what `ssh -V` writes.
PLUGIN_VERSION = r"\d+(\.\d+){3}"
OPENSSH_VERSION = r"\d+(\.\d+){1,2}p\d+"
# Windows' OpenSSH writes `OpenSSH_for_Windows_` before the number: the label is the number alone.
_OPENSSH = re.compile(rf"OpenSSH_(?:for_Windows_)?({OPENSSH_VERSION})")

# The bytes of the round trip and of the copy, 1 MiB and 1 GiB, how they are written, and the
# bytes of a megabyte.
ROUND_TRIP_BYTES = 1 << 20
COPY_BYTES = 1 << 30
CHUNK = 1 << 20
MEGABYTE = 10**6
# The files the copies leave in the user's home on host 1, which ends with the run.
REMOTE_ROUND_TRIP, REMOTE_COPY = "s13-round-trip", "s13-copy"

# The word a held connection's command writes first, the seconds it may take to, and the seconds
# an `ssh` that is ended may take to end.
HELD = "held"
HELD_SECONDS = 120.0
CLOSE_SECONDS = 10.0
# Seconds a quiet connection is held, seconds a connection is watched after its host was ended,
# and seconds between two looks at either.
QUIET_SECONDS = 3600.0
HOST_END_SECONDS = 600.0
HOLD_EVERY = 5.0
# What a held connection runs on the host: it writes the word, then nothing for longer than either.
HOLD_COMMAND = f"echo {HELD} && exec sleep {int(QUIET_SECONDS + HOST_END_SECONDS)}"

# The port of host 1's loopback the listener takes, on which nothing of the image listens, its
# word, and the seconds it waits for its one connection and a fetch for its bytes.
FORWARD_PORT = 18013
LISTENING = "listening"
LISTEN_SECONDS = 60
FETCH_SECONDS = 30.0
PYTHON = "python3"
# What starts the listener on a host: on the loopback port `argv[1]`, it writes its word once the
# port accepts connections, gives the first connection the bytes `argv[2]` and ends.
LISTENER = """\
import socket, sys
held = socket.socket()
held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
held.bind(("127.0.0.1", int(sys.argv[1])))
held.listen()
held.settimeout(float(sys.argv[3]))
print("listening", flush=True)
tried = held.accept()[0]
tried.sendall(sys.argv[2].encode())
tried.close()
"""

# The calls that may be made to end one session, and the seconds between two of them.
END_TRIES = 3
END_EVERY = 2.0

NOT_MEASURED = "not measured"
NOT_TAKEN = "not taken yet"
NOT_TRIED = "not tried"
COPIED, NOT_COPIED = "copied", "not copied"
NO_HOSTS = "The two hosts did not both start and enrol: no case is tried."
NO_HOST = "The host did not start and enrol: no case is tried."
NO_VERSIONS = (
    "The version of session-manager-plugin or of ssh could not be read, and every row carries"
    " both: nothing is launched."
)
NOT_LINUX = "The run linux is taken on a Linux machine: nothing is launched."
NOT_CLIENT = (
    "The client run is taken on a macOS or a Windows machine, and the run linux holds its cases"
    " for Linux: nothing is launched."
)
# The editor: what a run that cannot make its file is refused with, what it prints once the file
# is written, after the alias, and what it asks.
EDITOR_FILE = (
    "The file named with --editor exists already, or its folder does not: the run writes a new"
    " file there and removes it. Nothing is launched."
)
EDITOR_ALIAS = "editor: the host is {alias} in the file named with --editor"
EDITOR_HOW = (
    "Point an editor that works over SSH at that file, open a folder on that host with it and"
    " look for the folder's files. Close the editor's connection before you answer."
)
EDITOR_QUESTION = "Did the editor show the host's files? yes, no or skip: "
EDITOR_LEFT = (
    "The file named with --editor could not be removed, or the file of the run's temporary folder"
    " that its stanza names: close the editor and remove the file named with --editor."
)
EDITOR_HELD = (
    "A program still holds a file of the editor's trial open, and Windows removes no such file:"
    " close the editor. The run waits until the file can be removed; interrupt it to stop."
)
ANSWERS: Mapping[str, bool | None] = {"yes": True, "no": False, "skip": None}
NOT_WRITTEN = "the record could not be written"

DECLARED = Spike(
    SPIKE,
    PASS_CONDITION,
    enumerations={
        "access": tuple(Access),
        "system": (SYSTEM, *OTHER_RUNS),
        "credentials": tuple(Credentials),
        "document": tuple(OTHER_DOCUMENTS),
        "action": ACTIONS,
        "minutes": tuple(map(str, MINUTES)),
        "seconds": tuple(map(str, ENDED_SECONDS)),
    },
    patterns={"plugin": PLUGIN_VERSION, "openssh": OPENSSH_VERSION},
    reasons=(NOT_MEASURED, NOT_TAKEN),
    # The three runs of the pass condition, whichever is recorded first.
    awaited=dict.fromkeys((RUN, *OTHER_RUNS), NOT_TAKEN),
)

# The deciding rows of the run `linux` (section 12, row S13): each by its name and the labels it
# holds, with the value the pass needs. No other row is read for a verdict.
DECIDING: tuple[tuple[str, Mapping[str, str], bool], ...] = (
    *((CONNECTS, {"access": Access.HAND_OFF.value, "credentials": each.value}, True) for each in CONNECTIONS),
    (WRONG_KEY, {}, True),
    (ANOTHER_SESSION, {}, False),
    (ENDED_SESSION, {"seconds": str(DECIDING_SECONDS)}, False),
    (HELD_AN_HOUR, {}, True),
)
# Those of a client run, which tries no token and holds no connection for an hour.
CLIENT_DECIDING = tuple(need for need in DECIDING if need[0] in (CONNECTS, WRONG_KEY))


class NotTried(Exception):
    """A case that could not be tried: it has no row."""


def read(case: str, error: BaseException | None, action: str | None = None) -> bool | None:
    """Whether AWS allowed a call, by the code of its answer alone: `error` is what the call
    raised, None for a success, and `action` the action of a call of `allowed`. True for an
    allowed call, false for a refused one, None for any other answer, which leaves the case not
    tried."""
    if error is None:
        return True
    code = hosts_fixture.code_of(error)
    if code in ALLOWED_CODES or (code == NOT_FOUND and (case, action) == (ALLOWED, GET_PARAMETER)):
        return True
    if code in REFUSED_CODES or (case == ANOTHER_PORT and code in PORT_CODES):
        return False
    return None


def versions(platform: str = sys.platform, plugin: str | None = None) -> dict[str, str] | None:
    """The labels `plugin` and `openssh`: what `session-manager-plugin --version` prints, and the
    version in what `ssh -V` writes. Nothing else of what the two write is kept. None when one
    cannot be read. `plugin` is the program that is asked, by its path: a run gives the one its
    proxies start (`Run.found`), and without it the one the `PATH` holds at this moment is
    asked."""
    said = []
    asked = program(hosts_fixture.PLUGIN, platform) if plugin is None else plugin
    for found, flag in ((asked, "--version"), (program("ssh", platform), "-V")):
        try:
            ended = subprocess.run(
                [found, flag],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=hosts_fixture.PLUGIN_TIMEOUT,
                check=False,
                # No program the script asks is given a session, whatever the script was started with.
                env=ssh_environment(os.environ),
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None
        # `ssh` writes its version to its error stream.
        said.append(ended.stdout + ended.stderr)
    plugin, openssh = said[0].strip(), _OPENSSH.match(said[1])
    if re.fullmatch(PLUGIN_VERSION, plugin) is None or openssh is None:
        return None
    return {"plugin": plugin, "openssh": openssh[1]}


def value_of(rows: Sequence[Row], name: str, **labels: str) -> float | bool | None:
    """The value of the row of a name whose labels hold `labels`, or None when there is none."""
    for row in rows:
        if row.name == name and all(row.labels.get(label) == value for label, value in labels.items()):
            return row.value
    return None


def refused_from(opened: Mapping[int, bool]) -> int | None:
    """`seconds_until_refused_after_session_end` from the rows of `opens_an_ended_session`, each
    value by its delay, a delay not tried having none: the smallest delay whose row is false and
    after which every row of a later delay is false. None when the row of the last delay tried is
    true, or when there is no row."""
    tried = sorted(opened)
    if not tried or opened[tried[-1]]:
        return None
    first = tried[-1]
    for seconds in reversed(tried):
        if opened[seconds]:
            break
        first = seconds
    return first


def verdict_of(
    rows: Sequence[Row], deciding: Sequence[tuple[str, Mapping[str, str], bool]] = DECIDING
) -> tuple[str, str | None]:
    """The verdict of a run from its deciding rows alone, and the reason of a pending one: of the
    run `linux` unless given a client run's (`CLIENT_DECIDING`). `pass` when each deciding row is
    there with the value the pass needs, `fail` when one of them holds the other value, and
    otherwise `pending`, `not measured`: a row not tried, its control's included, decides nothing.
    No other row is read."""
    held = [(value_of(rows, name, **labels), needed) for name, labels, needed in deciding]
    if any(value is not None and value is not needed for value, needed in held):
        return "fail", None
    if all(value is needed for value, needed in held):
        return "pass", None
    return "pending", NOT_MEASURED


def digest_of(path: Path) -> str | None:
    """The SHA-256 of a file, or None for one that cannot be read."""
    held = hashlib.sha256()
    try:
        with path.open("rb") as file:
            while read_ := file.read(CHUNK):
                held.update(read_)
    except OSError:
        return None
    return held.hexdigest()


def free_port() -> int:
    """A port of this machine's loopback that nothing listens on at this moment."""
    with socket.socket() as tried:
        tried.bind(("127.0.0.1", 0))
        return tried.getsockname()[1]


def fetch(port: int, size: int) -> bytes:
    """What a connection to a port of this machine's loopback gives, `size` bytes at most, within
    `FETCH_SECONDS`: less, or nothing, for one that failed."""
    fetched = b""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=FETCH_SECONDS) as tried:
            while len(fetched) < size:
                more = tried.recv(size - len(fetched))
                if not more:
                    break
                fetched += more
    except OSError:
        pass
    return fetched


def removed(path: Path, sleep: Callable[[float], object], platform: str = sys.platform) -> bool:
    """Remove a file, and say whether it is gone. A removal that is refused is tried again,
    `HELD_OPEN_TRIES` times, a few seconds in all. Windows refuses while another program holds
    the file open, an editor that is closing, say, with the code `SHARING_VIOLATION`: there the
    removal is tried on after those seconds, every `HELD_OPEN_WAIT` seconds and for as long as
    it is refused with that code, once the sentence `EDITOR_HELD` has told the owner what the
    run waits for. Only a signal ends that wait, as it ends a run. Any other refusal is final
    after the first tries: Windows' with another code, access denied among them, which no
    program's end lifts, and any on another system, where no program's hold stops a removal.
    The run then goes on to its end, and to its host's."""
    waits, tried = system_of(platform) == WINDOWS, 0
    while True:
        try:
            path.unlink(missing_ok=True)
        except PermissionError as refused:
            held = waits and getattr(refused, "winerror", None) == SHARING_VIOLATION
        except OSError:
            held = False
        else:
            return True
        tried += 1
        if tried < HELD_OPEN_TRIES:
            sleep(HELD_OPEN_EVERY)
            continue
        if not held:
            return False
        if tried == HELD_OPEN_TRIES:
            say(EDITOR_HELD)
        sleep(HELD_OPEN_WAIT)


@dataclass
class Cases:
    """The cases of a run: the hosts it launched, and the rows of what it tried so far, in the
    order it tried them. `labels` are the labels every row carries. They are those of the run
    `linux` unless a client run narrows them: `seats` to the one seat of its host, and `only` to
    the names of the cases it tries."""

    run: Run
    labels: Mapping[str, str]
    clock: Callable[[], float]
    sleep: Callable[[float], object]
    rows: list[Row] = field(default_factory=list)
    hosts: list[Host] = field(default_factory=list)
    # Each host's SSH public host key, as its enrolment read it.
    keys: list[str] = field(default_factory=list)
    seats: Sequence[int] = SEATS
    only: Collection[str] | None = None
    # Whether a file the editor was given could not be removed.
    left: bool = False

    def take(self) -> bool:
        """Launch and enrol the hosts, then try each case of the run, in the table's order.
        Whatever ends a case, the sessions it started are ended before the next. Whether the
        hosts were there, and so the cases tried."""
        if not self.start():
            return False
        for name, case in self.cases().items():
            if self.only is not None and name not in self.only:
                continue
            try:
                self.attempt(name, case)
            finally:
                self.run.end_sessions()
        return True

    def start(self) -> bool:
        """Launch a small host in each seat, host 1 in seat 1 and, for the run `linux`, host 2 in
        seat 2, and enrol each. Whether all are there."""
        try:
            self.hosts = [self.run.launch(SIZE, seat) for seat in self.seats]
            for host in self.hosts:
                self.run.wait_running(host)
            self.keys = [self._enrolled(host) for host in self.hosts]
        except (LaunchEnded, NotTried):
            say(NO_HOSTS if len(self.seats) > 1 else NO_HOST)
            return False
        return True

    def cases(self) -> dict[str, Callable[[], None]]:
        """The cases by their names, in the table's order: the deciding ones, those recorded to
        size the exposure, the fallback's, and the others; the host's end last."""
        return {
            CONNECTS: self.connects,
            ANOTHER_SESSION: self.token_opens_another_session,
            ENDED_SESSION: self.opens_an_ended_session,
            WRONG_KEY: self.refuses_a_wrong_host_key,
            QUIET_MINUTES: self.quiet_connection,
            AFTER_MINUTES: self.token_opens_after_minutes,
            IN_USE: self.token_opens_while_in_use,
            BROKEN_SIGNATURE: self.opens_with_a_broken_signature,
            STARTS: self.starts,
            ANOTHER_DOCUMENT: self.starts_with_another_document,
            ANOTHER_HOST: self.starts_on_another_host,
            ANOTHER_PORT: self.starts_on_another_port,
            NOT_ITS_OWN: self.opens_a_session_it_did_not_start,
            ALLOWED: self.allowed,
            ROUND_TRIP: self.scp_round_trip,
            FORWARDING: self.port_forwarding,
            COPY_SECONDS: self.copy,
            CLOSED: self.host_end,
        }

    def attempt(self, name: str, case: Callable[[], object]) -> None:
        """Try a case. One that cannot be tried is printed so, with the class name of what it
        raised, and stops nothing after it."""
        try:
            case()
        except NotTried:
            self._not_tried(name)
        except CALL_ERRORS as error:
            self._not_tried(name, error=error)

    def _enrolled(self, host: Host) -> str:
        """The host's SSH public host key, once it is enrolled, as `hosts_fixture` run alone enrols
        one: a host that has just started may not be one Run Command can reach yet."""
        running = self.clock()
        enrolment = self.run.enrol(host, hosts_fixture.ENROL_WAIT)
        while enrolment.cause is EnrolCause.SEND_REFUSED and self.clock() - running < hosts_fixture.REGISTER_TIMEOUT:
            self.sleep(hosts_fixture.ENROL_EVERY)
            enrolment = self.run.enrol(host, hosts_fixture.ENROL_WAIT)
        if not enrolment.ok:
            raise NotTried
        return enrolment.host_key

    def _row(self, name: str, value: float | bool, unit: str | None = None, **labels: str) -> None:
        """Keep a row, with the labels every row carries, and print it."""
        self.rows.append(Row(name, value, unit, {**labels, **self.labels}))
        shown = str(value).lower() if isinstance(value, bool) else f"{value} {unit}"
        say(" ".join([name, *labels.values()]) + f": {shown}")

    def _not_tried(self, name: str, *labels: str, error: BaseException | None = None) -> None:
        line = " ".join([name, *labels]) + f": {NOT_TRIED}"
        say(line if error is None else f"{line} ({type(error).__name__})")

    def _answer(self, name: str, call: Callable[[], object], **labels: str) -> None:
        """Make an AWS call and keep the row its answer's code gives, if it gives one. What the
        call returns is dropped unread."""
        raised: BaseException | None = None
        try:
            call()
        except CALL_ERRORS as error:
            raised = error
        allowed = read(name, raised, labels.get("action"))
        if allowed is None:
            self._not_tried(name, *labels.values(), error=raised)
        else:
            self._row(name, allowed, **labels)

    def _role(self) -> Callable[[str], Any]:
        """The clients of the fallback's credentials, by service: the connect role assumed once,
        under the session policy of host 1 and the stack's document."""
        keys = self.run.assume(self.hosts[0])
        return lambda service: self.run.client(service, keys)

    def _connection(self, host_key: str, **how: Any) -> Connection:
        """One connection to host 1 that runs `true`, for a case its outcome answers. A connection
        `ssh` was not started for answers nothing: the case is not tried."""
        attempt = self.run.attempt(self.hosts[0], host_key, "true", **how)
        if attempt is None:
            raise NotTried
        return attempt.connection

    def _opened(
        self, session: Mapping[str, str], *, signed_at: float | None = None, keys: Mapping[str, str] | None = None
    ) -> bool:
        """Whether the data channel of `session` opens, read from the channel alone (`Run.opens`):
        true for an opening, false for a refusal. A channel that gave neither answers nothing: the
        case is not tried. With `signed_at`, a refusal counts only while the address's signature
        was valid (`_still_signed`)."""
        opened = self.run.opens(session, keys, version=self.labels.get("plugin", ""))
        if opened is None:
            raise NotTried
        if not opened and signed_at is not None:
            self._still_signed(signed_at)
        return opened

    def _control(self, session: Mapping[str, str], *, keys: Mapping[str, str] | None = None) -> None:
        """A case's control, tried before it in the same run (section 12): the same steps with the
        right token, or with an address signed afresh, read from the channel as the case is. One
        that did not open, refused or with no answer, leaves the case not tried: it has no row."""
        if self.run.opens(session, keys, version=self.labels.get("plugin", "")) is not True:
            raise NotTried

    def _fresh(self) -> dict[str, str]:
        """A session of host 1 that the script starts now with the owner's credentials, its address
        signed with that same set: the control of a case that signs an address afresh."""
        return self.run.open_session(self.hosts[0], sign=True)

    def _still_signed(self, signed_at: float) -> None:
        """A connection that was refused answers for its session only while the signature of its
        address was valid: after `ADDRESS_SECONDS`, the refusal may be the signature's end."""
        if self.clock() - signed_at >= ADDRESS_SECONDS:
            raise NotTried

    def _watched(self, process: subprocess.Popen[bytes], started: float, seconds: float) -> tuple[bool, float]:
        """Look at a held connection every `HOLD_EVERY` seconds until its `ssh` has ended or
        `seconds` have passed since `started`: whether it ended within them, and the seconds until
        the look that saw it. A look says so only of its own moment: the connection ended in time
        when a look before the `seconds` saw it ended, and it held when a look after them saw it
        open. One that a look after them first saw ended may have ended on either side, whenever
        that look came: the case is not tried."""
        while True:
            before = self.clock() - started
            ended = process.poll() is not None
            if not ended and before >= seconds:
                return False, seconds
            if ended:
                elapsed = self.clock() - started
                if elapsed >= seconds:
                    raise NotTried
                return True, elapsed
            self.sleep(min(HOLD_EVERY, seconds - before))

    # The cases, in the table's order. First the deciding ones.

    def connects(self) -> None:
        """A connection through the hand-off with each of `CONNECTIONS`."""
        for credentials in CONNECTIONS:
            labels = {"access": Access.HAND_OFF.value, "credentials": credentials.value}
            try:
                connection = self._connection(self.keys[0], access=Access.HAND_OFF, credentials=credentials)
            except NotTried:
                self._not_tried(CONNECTS, *labels.values())
                continue
            self._row(CONNECTS, connection.outcome is Outcome.RAN, **labels)

    def token_opens_another_session(self) -> None:
        """One session's signed address, its signature intact, given another session's token,
        beside its control, tried first: the same address with its own session's token. The two
        tokens are of sessions started for this case alone, each given once."""
        host = self.hosts[0]
        signed_at = self.clock()
        first = self.run.open_session(host, sign=True)
        second = self.run.open_session(host)
        self._control(first)
        given = {**first, "TokenValue": second["TokenValue"]}
        self._row(ANOTHER_SESSION, self._opened(given, signed_at=signed_at), access=Access.HAND_OFF.value)

    def opens_an_ended_session(self) -> None:
        """A session's token tried at each of `ENDED_SECONDS` after its session's end, in their
        order, each delay with a session of its own: started on host 1 and ended for that delay
        alone, and, once the delay has passed since its end returned, its address signed afresh
        and given with its token, after its control: a session started then, its address signed,
        not terminated, with its own. One row each, labelled `seconds`; a delay whose session was
        not ended, whose control did not open or whose opening gave no answer has none. Then
        `seconds_until_refused_after_session_end` from those rows (`refused_from`), when they give
        one."""
        host = self.hosts[0]
        opened: dict[int, bool] = {}
        for seconds in ENDED_SECONDS:
            labels = (Access.HAND_OFF.value, str(seconds))
            try:
                session = self.run.open_session(host)
                if not self.run.ended(session):
                    raise NotTried
                since = self.clock()
                while (rest := since + seconds - self.clock()) > 0:
                    self.sleep(rest)
                self._control(self._fresh())
                signed_at = self.clock()
                opened[seconds] = self._opened(self.run.afresh(session), signed_at=signed_at)
            except NotTried:
                self._not_tried(ENDED_SESSION, *labels)
                continue
            except CALL_ERRORS as error:
                self._not_tried(ENDED_SESSION, *labels, error=error)
                continue
            self._row(ENDED_SESSION, opened[seconds], access=Access.HAND_OFF.value, seconds=str(seconds))
        refused = refused_from(opened)
        if refused is not None:
            self._row(UNTIL_REFUSED, refused, "s", access=Access.HAND_OFF.value)

    def refuses_a_wrong_host_key(self) -> None:
        connection = self._connection(self.run.made_key(), **HAND)
        if connection.outcome not in (Outcome.RAN, Outcome.HOST_KEY_CHANGED):
            # It did not come as far as the host's key.
            raise NotTried
        self._row(WRONG_KEY, connection.outcome is Outcome.HOST_KEY_CHANGED, access=Access.HAND_OFF.value)

    def quiet_connection(self) -> None:
        with self.run.held(self.hosts[0], self.keys[0], HOLD_COMMAND, HELD, **HAND) as process:
            if process is None:
                raise NotTried
            ended, seconds = self._watched(process, self.clock(), QUIET_SECONDS)
        self._row(QUIET_MINUTES, round(seconds / 60, 1), "min", access=Access.HAND_OFF.value)
        self._row(HELD_AN_HOUR, not ended, access=Access.HAND_OFF.value)

    # Recorded, to size the exposure.

    def token_opens_after_minutes(self) -> None:
        """Two sessions started together and left unopened. Once 2 and then 10 minutes have passed
        since, each one's address is signed afresh and given with its token, after its control: a
        session started then, its address signed, with its own. One row each, labelled `minutes`;
        a minute whose control did not open has none."""
        host = self.hosts[0]
        left = [self.run.open_session(host) for _ in MINUTES]
        since = self.clock()
        for minutes, session in zip(MINUTES, left, strict=True):
            while (rest := since + 60 * minutes - self.clock()) > 0:
                self.sleep(rest)
            try:
                self._control(self._fresh())
                signed_at = self.clock()
                opened = self._opened(self.run.afresh(session), signed_at=signed_at)
            except NotTried:
                self._not_tried(AFTER_MINUTES, Access.HAND_OFF.value, str(minutes))
                continue
            except CALL_ERRORS as error:
                self._not_tried(AFTER_MINUTES, Access.HAND_OFF.value, str(minutes), error=error)
                continue
            self._row(AFTER_MINUTES, opened, access=Access.HAND_OFF.value, minutes=str(minutes))

    def token_opens_while_in_use(self) -> None:
        """A connection through the hand-off held on a session the script started. While it is
        open, that session's address, signed afresh, is given with its token, after its control:
        a session started then, its address signed, with its own. The held connection's `ssh` is
        looked at last before the token goes out on the second channel: one that ended by then
        leaves the case not tried, its token unsent. A second opening refused before the token
        went out, its upgrade or a close, while the held connection still runs, is `IN_USE` false,
        with no row of survival. Once the token went out, in a row of its own, whether the held
        connection's `ssh` still runs `SURVIVE_SECONDS` seconds later: kept even when the second
        channel gave no answer, which leaves `IN_USE` alone not tried."""
        host = self.hosts[0]
        session = self.run.open_session(host)
        tokens_sent: list[bool] = []
        with self.run.held(host, self.keys[0], HOLD_COMMAND, HELD, **HAND, session=self.run.afresh(session)) as process:
            if process is None or process.poll() is not None:
                raise NotTried
            self._control(self._fresh())
            given = self.run.afresh(session)
            signed_at = self.clock()
            opened = self.run.opens(
                given,
                version=self.labels.get("plugin", ""),
                ready=lambda: process.poll() is None,
                sent=lambda: tokens_sent.append(True),
            )
            if opened is False and self.clock() - signed_at >= ADDRESS_SECONDS:
                # A refusal after the signature's end may be the signature's.
                opened = None
            if not tokens_sent:
                if opened is False and process.poll() is None:
                    # Refused before the token went out, the first connection open all along.
                    self._row(IN_USE, False, access=Access.HAND_OFF.value)
                    return
                # No answer, or the first connection ended before the token could go out.
                raise NotTried
            self.sleep(SURVIVE_SECONDS)
            survives = process.poll() is None
        if opened is None:
            self._not_tried(IN_USE, Access.HAND_OFF.value)
        else:
            self._row(IN_USE, opened, access=Access.HAND_OFF.value)
        self._row(SURVIVES, survives, access=Access.HAND_OFF.value)

    def opens_with_a_broken_signature(self) -> None:
        """The canary: one session's signed address, its session ID replaced by a second
        session's, with the second's token, after its control: a third session's address, freshly
        signed, with its own."""
        host = self.hosts[0]
        signed_at = self.clock()
        first = self.run.open_session(host, sign=True)
        second = self.run.open_session(host)
        address = first["StreamUrl"].replace(first["SessionId"], second["SessionId"])
        if address == first["StreamUrl"]:
            # The address does not hold the session's ID, or the two sessions are one.
            raise NotTried
        self._control(self._fresh())
        given = {"SessionId": second["SessionId"], "StreamUrl": address, "TokenValue": second["TokenValue"]}
        self._row(BROKEN_SIGNATURE, self._opened(given, signed_at=signed_at), access=Access.HAND_OFF.value)

    # The fallback's, under the connect role and the session policy of host 1 and the stack's document.

    def starts(self) -> None:
        """The role starts a session on host 1 with the stack's document, read by the code of
        `StartSession`'s answer; then that same session connects through the fallback, the plugin
        given it and the role's credentials. A start that was refused, or gave no answer, leaves
        the connection not tried."""
        host, keys = self.hosts[0], self.run.assume(self.hosts[0])
        answered: dict[str, str] = {}
        self._answer(
            STARTS,
            lambda: answered.update(self.run.open_session(host, keys=keys)),
            access=Access.FALLBACK.value,
        )
        labels = {"access": Access.FALLBACK.value, "credentials": Credentials.SESSION.value}
        if not answered:
            self._not_tried(CONNECTS, *labels.values())
            return
        try:
            connection = self._connection(
                self.keys[0], access=Access.FALLBACK, credentials=Credentials.SESSION, keys=keys, session=answered
            )
        except NotTried:
            self._not_tried(CONNECTS, *labels.values())
            return
        self._row(CONNECTS, connection.outcome is Outcome.RAN, **labels)

    def starts_with_another_document(self) -> None:
        role = self._role()
        for label, (document, parameters) in OTHER_DOCUMENTS.items():
            asked: dict[str, Any] = {"Target": self.hosts[0].instance}
            if document is not None:
                asked["DocumentName"] = document
            if parameters:
                asked["Parameters"] = {name: list(values) for name, values in parameters.items()}
            self._answer(
                ANOTHER_DOCUMENT,
                lambda asked=asked: self.run.probe(role("ssm"), **asked),
                access=Access.FALLBACK.value,
                document=label,
            )

    def starts_on_another_host(self) -> None:
        role = self._role()
        self._answer(
            ANOTHER_HOST,
            lambda: self.run.probe(role("ssm"), Target=self.hosts[1].instance, DocumentName=HOST_DOCUMENT),
            access=Access.FALLBACK.value,
        )

    def starts_on_another_port(self) -> None:
        """A port other than 22, with the stack's document, which fixes its port."""
        role = self._role()
        self._answer(
            ANOTHER_PORT,
            lambda: self.run.probe(
                role("ssm"),
                Target=self.hosts[0].instance,
                DocumentName=HOST_DOCUMENT,
                Parameters={"portNumber": [str(OTHER_PORT)]},
            ),
            access=Access.FALLBACK.value,
        )

    def opens_a_session_it_did_not_start(self) -> None:
        """A session the owner's credentials started, its data channel opened with the role's,
        which sign the opening as they would sign the plugin's, after its control: a session the
        role started itself, opened alike."""
        host = self.hosts[0]
        keys = self.run.assume(host)
        own = self.run.open_session(host, keys=keys)
        session = self.run.open_session(host)
        self._control(own, keys=keys)
        self._row(NOT_ITS_OWN, self._opened(session, keys=keys), access=Access.FALLBACK.value)

    def allowed(self) -> None:
        """Each other action, with the fallback's credentials. What a call needs first, a key or a
        session of the owner's, is made before it: when that fails, the action is not tried."""
        host, role = self.hosts[0].instance, self._role()

        def push() -> Callable[[], object]:
            key = self.run.made_key()
            return lambda: role("ec2-instance-connect").send_ssh_public_key(
                InstanceId=host, InstanceOSUser=hosts_fixture.USER, SSHPublicKey=key
            )

        def end() -> Callable[[], object]:
            session = self.run.open_session(self.hosts[0])["SessionId"]
            return lambda: role("ssm").terminate_session(SessionId=session)

        def assume() -> Callable[[], object]:
            connect = self.run.role()
            return lambda: role("sts").assume_role(
                RoleArn=connect, RoleSessionName=f"s13-{secrets.token_hex(8)}", DurationSeconds=ROLE_SECONDS
            )

        prepared: dict[str, Callable[[], Callable[[], object]]] = {
            "ec2:DescribeInstances": lambda: lambda: role("ec2").describe_instances(InstanceIds=[host]),
            "ec2:TerminateInstances": lambda: lambda: role("ec2").terminate_instances(InstanceIds=[host], DryRun=True),
            "ec2-instance-connect:SendSSHPublicKey": push,
            "ssm:SendCommand": lambda: (
                lambda: role("ssm").send_command(
                    DocumentName=SHELL_SCRIPT, InstanceIds=[host], Parameters={"commands": ["true"]}
                )
            ),
            GET_PARAMETER: lambda: lambda: role("ssm").get_parameter(Name=f"{CONFIG_PATH}s13-{secrets.token_hex(8)}"),
            "ssm:TerminateSession": end,
            "sts:AssumeRole": assume,
        }
        for action in ACTIONS:
            try:
                call = prepared[action]()
            except (*CALL_ERRORS, OSError, subprocess.SubprocessError) as error:
                self._not_tried(ALLOWED, Access.FALLBACK.value, action, error=error)
                continue
            self._answer(ALLOWED, call, access=Access.FALLBACK.value, action=action)

    # The others, through the hand-off.

    def scp_round_trip(self) -> None:
        sent = self.run.file(ROUND_TRIP_BYTES)
        back = sent.with_name(f"{sent.name}-back")
        there = f"{ALIAS}:{REMOTE_ROUND_TRIP}"
        copies = [self.run.copy(self.hosts[0], self.keys[0], sent.name, there, **HAND)]
        if copies[0] is not None and copies[0][0]:
            copies.append(self.run.copy(self.hosts[0], self.keys[0], there, back.name, **HAND))
        if None in copies:
            raise NotTried
        agree = (
            all(copy is not None and copy[0] for copy in copies)
            and digest_of(sent) is not None
            and digest_of(sent) == digest_of(back)
        )
        self._row(ROUND_TRIP, agree, access=Access.HAND_OFF.value)

    def port_forwarding(self) -> None:
        token, local = secrets.token_hex(32), free_port()
        command = shlex.join([PYTHON, "-c", LISTENER, str(FORWARD_PORT), token, str(LISTEN_SECONDS)])
        with self.run.held(
            self.hosts[0], self.keys[0], command, LISTENING, forward=(local, FORWARD_PORT), **HAND
        ) as process:
            if process is None:
                raise NotTried
            fetched = fetch(local, len(token))
        self._row(FORWARDING, fetched == token.encode(), access=Access.HAND_OFF.value)

    def copy(self) -> None:
        sent = self.run.file(COPY_BYTES)
        try:
            copy = self.run.copy(self.hosts[0], self.keys[0], sent.name, f"{ALIAS}:{REMOTE_COPY}", **HAND)
        finally:
            sent.unlink(missing_ok=True)
        # The seconds are those of `scp` alone: what the script does before it starts is not the copy.
        if copy is None or not copy[0] or copy[1] <= 0:
            raise NotTried
        seconds = copy[1]
        self._row(COPY_SECONDS, round(seconds, 1), "s", access=Access.HAND_OFF.value)
        self._row(COPY_SPEED, round(COPY_BYTES / MEGABYTE / seconds, 1), "MB/s", access=Access.HAND_OFF.value)

    def host_end(self) -> None:
        with self.run.held(self.hosts[0], self.keys[0], HOLD_COMMAND, HELD, **HAND) as process:
            # A connection that closed before its host was asked to end says nothing of that end.
            if process is None or process.poll() is not None:
                raise NotTried
            started = self.clock()
            if not self.run.terminate(self.hosts[0].instance):
                raise NotTried
            closed, seconds = self._watched(process, started, HOST_END_SECONDS)
        if closed:
            self._row(SECONDS_UNTIL_CLOSED, round(seconds, 1), "s", access=Access.HAND_OFF.value)
        self._row(CLOSED, closed, access=Access.HAND_OFF.value)

    def editor(self, file: Path, ask: Callable[[str], str]) -> None:
        """An editor over SSH, tried by the owner while the run waits. The run writes to `file`, a
        new file for its owner alone, the one stanza of host 1 (`Run.stanza`), which connects
        through the hand-off as the later cases do, whether or not `connects` was true: the owner
        then still sees what the editor does, and answers. It prints the alias, and asks
        whether the editor showed the host's files until the answer is yes, no or skip: a row for
        yes or no, none for skip or for an input that has ended. Whatever ends the wait, a signal
        too, the hand-off file of the stanza is removed, and the file with it (`removed`): nothing
        opens the host through it after. On Windows the run waits for a file that a program still
        holds open. One that could not be removed, or whose wait a signal ended, is said, with
        `EDITOR_LEFT`."""
        written = self.run.stanza(self.hosts[0], self.keys[0], **HAND)
        if written is None:
            raise NotTried
        stanza, hand_off = written
        made = False
        try:
            try:
                config = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except OSError:
                # A file that is there is the owner's: it is neither written nor removed.
                raise NotTried from None
            made = True
            with os.fdopen(config, "w", encoding="utf-8", newline="\n") as written_to:
                written_to.write(stanza)
            say(EDITOR_ALIAS.format(alias=ALIAS))
            say(EDITOR_HOW)
            answer = answered(ask)
        finally:
            # The hand-off file first: without it the stanza opens nothing.
            gone: list[bool] = []
            leave = [hand_off, *([file] if made else [])]
            try:
                for path in leave:
                    gone.append(removed(path, self.sleep, self.run.platform))
            finally:
                # Also when a signal ended the wait for a file that a program still holds.
                if gone != [True] * len(leave):
                    self.left = True
                    say(EDITOR_LEFT)
        if answer is not None:
            self._row(EDITOR, answer, access=Access.HAND_OFF.value)


def answered(ask: Callable[[str], str]) -> bool | None:
    """The owner's answer to `EDITOR_QUESTION`: true for yes, false for no, None for skip.
    Anything else is asked again, and an input that has ended is a skip."""
    while True:
        try:
            given = ask(EDITOR_QUESTION).strip().lower()
        except EOFError:
            return None
        if given in ANSWERS:
            return ANSWERS[given]


# Run by hand.


class Parser(argparse.ArgumentParser):
    """The command's arguments. What it is given and does not take may be anything, a name or an
    address: the refusal is a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{USAGE}\n")


def minutes(given: str) -> int:
    """The account's idle limit for sessions: Session Manager takes 1 to 60 minutes."""
    if not (given.isascii() and given.isdecimal() and 1 <= int(given) <= 60):
        raise ValueError
    return int(given)


def arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = Parser(
        prog=NAME,
        description=(
            "Spike S13, the run linux: launch two small hosts with your own AWS credentials, try"
            " on them every case of the hand-off of the agent hosts design, section 6.2, that a"
            " script can try unattended, end the hosts, and record the run in"
            " docs/measurements/s13.md. It lasts more than an hour and needs 1 GiB in the"
            " temporary folder. On macOS and on Windows, the client run: s13_hand_off client."
        ),
    )
    parser.add_argument(
        "--idle-limit-minutes",
        type=minutes,
        metavar="MINUTES",
        help="the account's idle limit for sessions, as its session preferences give it",
    )
    commands = parser.add_subparsers(dest="command", metavar="{client,proxy}")
    taken = commands.add_parser(
        CLIENT,
        description=(
            "Spike S13, the client run, on macOS or on Windows: launch one small host with your"
            " own AWS credentials, try on it the cases of the hand-off that the client's system"
            " can change, end the host, and record the run, macos or windows, in"
            " docs/measurements/s13.md. It lasts a few minutes."
        ),
        help="the client run, on macOS or on Windows: the cases the client's system can change",
    )
    taken.add_argument(
        "--editor",
        type=Path,
        metavar="FILE",
        help=(
            "also try an editor over SSH: the run writes one stanza for its host to this new"
            " file, waits for your answer, and removes the file"
        ),
    )
    relay = commands.add_parser(
        PROXY_WORD, help="what ssh runs as its proxy command, with a connection's hand-off file"
    )
    relay.add_argument("hand_off", type=Path, help="the file a connection of this script wrote for its proxy")
    given = parser.parse_args(argv)
    # The idle limit is the run linux's, and it alone needs it.
    if (given.command is None) is (given.idle_limit_minutes is None):
        parser.error("")
    return given


def take(
    system: str,
    *,
    idle_limit: int | None = None,
    editor: Path | None = None,
    platform: str,
    checkout: Path,
    session: Any,
    clock: Callable[[], float],
    sleep: Callable[[float], object],
    ask: Callable[[str], str],
) -> int:
    """Take the run of a system and record it under the system's name: the run `linux`, with the
    account's idle limit, or a client run, with the file of `--editor` if the owner named one. 0
    when it passed and every host and session was ended, 1 when it failed, is pending or left a
    host, a session or the editor's file, 2 when the script did not start or the record refused the run, and 128
    plus the signal's number for a run that was interrupted."""
    client = system != RUN
    say(f"{SPIKE}, run {system}")
    try:
        session = hosts_fixture.default_session() if session is None else session
    except CALL_ERRORS as error:
        say(f"not started: {hosts_fixture.Refusal.NO_CREDENTIALS.value} ({type(error).__name__})")
        return 2
    run = Run(session=session, clock=clock, sleep=sleep, platform=platform)
    cases: Cases | None = None
    try:
        with run:
            # The versions of the programs the cases run: the plugin is the one each proxy starts.
            labels = versions(platform, run.found())
            if labels is None:
                say(NO_VERSIONS)
                return 2
            cases = Cases(run, {"system": system, **labels}, clock, sleep)
            if client:
                cases.seats, cases.only = SEATS[:1], CLIENT_CASES
            try:
                if cases.take() and editor is not None:
                    cases.attempt(EDITOR, lambda: cases.editor(editor, ask))
            finally:
                # Whatever ended the cases, a signal too, no session the script started is left.
                run.end_sessions()
    except (hosts_fixture.Refused, PluginLogs):
        # The refusal said why: nothing was launched, and nothing is recorded.
        return 2
    except Interrupted as interrupted:
        say(hosts_fixture.INTERRUPTED)
        return 128 + interrupted.signal
    except CALL_ERRORS as error:
        say(f"stopped: {type(error).__name__}")
    if cases is None:
        return 2
    if run.sessions_ended or run.sessions_left:
        left = f", {run.sessions_left} not ended" if run.sessions_left else ""
        say(f"sessions: {run.sessions_ended} ended{left}")

    rows = [*([] if idle_limit is None else [Row(IDLE_LIMIT, idle_limit, "min", cases.labels)]), *cases.rows]
    # The verdict reads the deciding rows alone: no recorded row, the fallback's included, changes it.
    verdict, reason = verdict_of(rows, CLIENT_DECIDING if client else DECIDING)
    say(f"verdict: {verdict}" + (f" ({reason})" if reason else ""))
    try:
        hosts_record.record_run(DECLARED, system, verdict, rows, reason=reason, checkout=checkout)
    except hosts_record.Refused as refusal:
        say(f"not recorded: {refusal}")
        return 2
    except CALL_ERRORS as error:
        # The words of an error of the file system name a path: only its class is printed.
        say(f"not recorded: {NOT_WRITTEN} ({type(error).__name__})")
        return 2
    say(f"recorded in {RECORD.as_posix()}")
    # A host or a session left is not a measurement: the record keeps its verdict, and the exit says it.
    return 0 if verdict == "pass" and not run.left and not run.sessions_left and not cases.left else 1


def main(
    argv: Sequence[str] | None = None,
    *,
    session: Any = None,
    checkout: Path = hosts_record.REPO,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
    platform: str = sys.platform,
    ask: Callable[[str], str] = input,
) -> int:
    """Run the proxy for one connection, which ends with the plugin's status or with 1, or take a run:
    the run `linux` with the idle limit given, on Linux, or with `client` the client run, on
    macOS or on Windows. `platform` is the system, as Python names it, and `ask` what puts a
    question to the owner: arguments so that a test gives each."""
    given = arguments(sys.argv[1:] if argv is None else argv)
    # No session the script was started with goes on to a program it starts: `git` before a run
    # and when the record is written, `ssh` and the rest. Only a plugin's own environment holds one.
    os.environ.pop(hosts_fixture.SESSION_VARIABLE, None)
    if given.command == PROXY_WORD:
        return proxy(given.hand_off, session=session, platform=platform)
    # A run starts from committed spikes, then on the system it is a run of.
    try:
        hosts_record.require_committed(checkout)
    except hosts_record.Refused as refusal:
        say(f"not started: {refusal}")
        return 2
    system, editor = system_of(platform), getattr(given, "editor", None)
    if given.command == CLIENT:
        if system not in OTHER_RUNS:
            say(f"not started: {NOT_CLIENT}")
            return 2
        # The run makes the file itself and removes it: one that is there is the owner's.
        if editor is not None and (os.path.lexists(editor) or not editor.resolve().parent.is_dir()):
            say(f"not started: {EDITOR_FILE}")
            return 2
    elif system != RUN:
        say(f"not started: {NOT_LINUX}")
        return 2
    assert system is not None
    return take(
        system,
        idle_limit=given.idle_limit_minutes,
        editor=editor,
        platform=platform,
        checkout=checkout,
        session=session,
        clock=clock,
        sleep=sleep,
        ask=ask,
    )


if __name__ == "__main__":
    sys.exit(main())
