"""What the spikes run by hand share: the fixture found, a host launched by hand, enrolled and
connected to, and every host ended (agent hosts design, sections 5.1, 5.4, 6.1, 10 and 12).

Spikes S12 to S16 try on the fixture of phase H0 what the three functions of phase H1 will do. They
run on the owner's machine, from a checkout, with the owner's own credentials taken from the
environment by the AWS SDK's default chain, the region included. No job runs them and no role of
the stage or of the pipeline holds what they do. This module is the part they share. The folder is
on the import path, so a script imports it as `hosts_fixture`:

    with hosts_fixture.Script("S12") as script:
        host = script.launch("small")
        script.wait_running(host)
        enrolment = script.enrol(host, wait=30)
        connection = script.ssh(host, enrolment.host_key, "true")

**The machine.** Two programs that nothing here installs (`setup/README.md`): AWS's Session Manager
plugin, `session-manager-plugin`, at `MINIMUM_PLUGIN` or later, and an OpenSSH client, `ssh` and
`ssh-keygen`. A script refuses to start without them, so that a spike fails before its first launch
rather than after it.

**The fixture.** A script cannot refer to a resource of the stage, so it finds each by what the
stage fixed: the launch template by its name, `LAUNCH_TEMPLATE_NAME`; the seats, the security
groups that carry the tag `SEAT_TAG`, whose value is the seat's number, and the fixture has `SEATS`
of them, numbered from 1; the enrolment document by its name, `DOCUMENT_NAME`; the private subnets,
the subnets of the seats' VPC whose tag `SUBNET_GROUP_TAG` is `PRIVATE`, in the order of their
zones, and the VPC has one in each zone that holds a subnet of it, `ZONES` at least. The modules
that hold those names import the CDK, which a spike does not need:
`tests/unit/spikes/test_hosts_fixture.py` holds the copies here equal to them. A parked stage has
no launch template and no document.

**The refusals.** Before any launch a script refuses with one sentence of `Refusal`: no credentials
or no region; a part of the fixture missing; the plugin missing or too old; `ssh` or `ssh-keygen`
missing; a fixture that cannot be read; another run of the script under way on the fixture, or a
lock that cannot be taken; a host of an earlier run that cannot be ended; an MFA code that the
terminal cannot hide.

**The launch** (section 5.1, step 3) is `Script.launch`: one `RunInstances` call per attempt, with
the launch template at its latest version, the size's instance type (`SIZES`), the tags `HOST_TAG`,
with the launch ID, and `SEAT_TAG`, with the seat's number, a client token made of the launch ID and
the attempt's ordinal, one instance, and nothing else. The template holds one network interface
that names no subnet and no group, so the call gives both in its own network interface of device
index 0, which asks for no public address. A launch ID is `spike-`, the spike's id in lower case, a
hyphen and 32 random hexadecimal digits: the prefix is how a script finds what it launched. The
first attempt is in the first private subnet unless the script names another by its place in the
list (`first`), counted around it, as a script does that spreads its launches over the zones: the
attempts after a refusal then follow from that one, each subnet once.

What EC2 answers decides the rest (section 5.4). No capacity of the type in the zone
(`NO_CAPACITY`): the next private subnet, with the next ordinal and so a new token. Every subnet
refused, or the account's quota reached (`QUOTA`): the launch ends with the cause
`capacity_unavailable`. Anything else the call raises ends it with `launch_failed`, an answer the
SDK cannot read included, and no other zone is tried: a call whose result is unknown may have
started an instance. So does a request EC2 calls unsupported: that answer does not say the zone
lacks capacity. An attempt is one request: the SDK would send a call again by itself after an error
of the service, which is how EC2 answers that a zone has no capacity, and would ask the same zone
again. `one_request` turns that off for this call alone.

**The wait** is `Script.wait_running`, apart from the launch so that a spike can act between the
two. It reads the instance's state every second until EC2 reports it running, then checks that EC2
reports it in the subnet asked, in the seat's security group alone and with no public address.
Otherwise it terminates the instance and ends the launch with the cause `placement_wrong`. An
instance that ends, or is not running after `RUNNING_TIMEOUT` seconds, is terminated as
`launch_failed`. It returns the moment of the read that showed the instance running, a reading of
the script's clock.

**The enrolment** (section 5.1, steps 3 and 4) is `Script.enrol`, read as the host issuer will read
it. One attempt is one command of the document `DOCUMENT_NAME`, sent to the instance by its ID
through Run Command with nothing else, then the invocation read every second until it ends or the
wait the caller gives has passed, counted from the moment the send began. The wait is the caller's:
no read is started after it, whatever took the time, the send itself or a second that lasted
longer, and a read whose answer comes after it is not taken, whatever it holds. An attempt is one
submission: the SDK
would send the call again by itself after an answer that was lost, and Systems Manager would then
hold two commands, so `one_request` turns that off for this call too. A read is one request as
well: the SDK would send again by itself a read that failed, after the wait as within it, so the
module alone reads again, a second later and only within the wait. A read answered that the
invocation does not exist is the ordinary answer before Run Command shows it (evidence, E43): the
next read is a second later, as after a read that failed. Only the invocation's standard output is
read. The program may write to its error stream, which is no fault: that field is never looked at.
The output is accepted only when it is exactly two lines, each ended by one newline: 64 lower-case
hexadecimal characters, the hash of the host's inference key, then `ssh-ed25519`, one space and a
base64 body with nothing after it, the host's SSH public host key. The body is read as the host's
program writes it (`services/hosts/image/rhi_host_enrol.py`): base64 that decodes, to the type's
name and the 32 bytes of an ed25519 key, and that is written in the one way OpenSSH writes it
(`is_host_key`). Anything else is a failed
attempt with one cause of `EnrolCause`: `send_refused`, the send answered that the instance is not
one Run Command can reach (`NOT_REACHABLE`); `send_failed`, any other error of the send;
`undeliverable`, `delivery_timed_out`, `execution_timed_out` and `cancelled`, the invocation's end
as its status details give it; `script_failed`, it ended `Failed` with the script's exit code, its
details saying so or nothing;
`malformed`, it ended `Success` and the output is not the two lines; `no_result`, no end within the
wait; `other`, any other end. An attempt never raises for a failure: it returns an `Enrolment`,
which also holds the moment the attempt was sent, the moment of the first read that showed the
invocation delivered to the agent, in progress or ended, and the moment of the read that showed it
ended, all readings of the script's clock. A script that times a step takes these moments, and
the one `wait_running` returns, not a reading of its own once the call has returned: the step's
line is printed in between, and a line may take long to print. A
read shows a delivery only by what it holds (`reached`): an invocation in progress, one that ended
in `Success` or by an execution that timed out, and any other end that holds the moment an
execution started or an exit code. An end that says the command never reached the agent,
`undeliverable` or `delivery_timed_out`, shows none, and neither does a command cancelled while it
was pending: after it that moment is None, unless an earlier read showed the invocation in
progress. It asks nothing of EC2, so a
spike can send it while the instance is still pending, between `launch` and `wait_running`.

**The connection** (section 6.1) is `Script.ssh`, done by hand. `ssh-keygen` makes a key pair of
type ed25519, with no passphrase and no comment, one for each connection. Its public half is pushed
through EC2 Instance Connect for the user `USER`. A Session Manager session is opened with AWS's
document `SSH_DOCUMENT`, naming port 22 in the call. Then the system's `ssh` runs the one command
the caller gives, with the plugin as its proxy command, started as evidence E37 gives it: the
session, the region and `StartSession`. The session is a credential, and the arguments of a
process are any local user's to read, so it is on no command line, `ssh`'s or the plugin's. The
plugin reads it from its environment when its first argument is the name of a variable that begins
as `SESSION_VARIABLE` does, and then removes the variable: that is how the AWS CLI starts it, and
the plugin's source at `MINIMUM_PLUGIN` reads it so (the function `ValidateInputAndStartSession`
of `src/sessionmanagerplugin/session/session.go`). `ssh` is started with that variable added to
its environment, which only the owner can read, and the plugin, its child, with it. `ssh` reads no
configuration file (`-F none`), runs in
batch mode, offers that key only, with no agent, shares no connection (no master, no control path),
and trusts only the SSH public host key the enrolment read: it is written to a known-hosts file of
its own under the alias `ALIAS`, and checked strictly, with no other known-hosts file. `ssh` reads
the value of an option that names files as words, `%` in it as its own, and `${...}` in it as a
variable of its environment, which nothing written in the value prevents. So `ssh` is started in
the temporary folder and given the two files by their names in it, which hold none of those: it
reads the files the module wrote, whatever the folder's path holds. Three things
are the caller's to give: the Systems Manager client that opens the session, the owner's unless
given; the document and its parameters; and the environment `ssh` starts with, and so the plugin,
its child, the process's own unless given: the session's variable is added to either.

The outcome is one of `Outcome`. `ssh` exits with 255 for an error of its own and with the
command's status otherwise, so any other status is `ran`. At 255, what `ssh` and the plugin wrote
to their error stream tells which. `ssh` is asked to write there, as it does at its second debug
level, that it authenticated (`AUTHENTICATED`) and then that the host accepted the request to run
the command (`ACCEPTED`), which the host answers once it has started it. After both the outcome is
`ran` too, for a command that itself exits with 255 and for a connection that broke while it ran.
What the command wrote to its error stream comes on the same stream and changes nothing: only a
command that started writes there, so no line of it is read as saying that none did. After the
first alone the outcome is `not_connected`: the host admitted the key and started nothing, because
it refused the channel or the request, or because the connection ended first. Without either:
`host_key_changed` when the host's key was not the enrolment's (`HOST_KEY_SENTENCE`), `key_refused`
when `sshd` refused the key (`KEY_SENTENCE`), and `not_connected` for anything else, a temporary
folder or a key that could not be made, a key that could not be pushed and a session that could not
be opened included. The command's standard output goes to the caller, in the `Connection`. Its
error stream is dropped with `ssh`'s own. The `Connection` also holds the moment the session was
opened, the key pushed before it, and the moment `ssh` ended, as readings of the script's clock:
None when no session was opened, and when `ssh` did not run to its end. The session is opened when
`StartSession` answers: the reading is taken then, before the machine's own work on the proxy
command and on `ssh`, which is in no part of it. A script
that has a deadline gives the connection the seconds it may take (`timeout`): `ssh` is given what
is left of them once the session is opened and is killed when they have passed, which is
`not_connected`. A connection whose seconds are over starts nothing more: no key is pushed, no
session is asked for and no `ssh` is started once they have passed.

**The temporary folder.** The key pairs and the known-hosts files are in one folder that only the
owner can read (mode 0700), made the first time a script connects and removed when its `with` block
ends, with the hosts: after success, after an error and on the three signals. Nothing of it is
written anywhere else. A script killed with SIGKILL leaves it, in the system's temporary folder.

**Ending.** Every instance a script launched is terminated when its `with` block ends: after
success, after an error, and on SIGINT, SIGTERM and SIGHUP, which raise `Interrupted` in the block.
Once the ending has begun, a further signal does not stop it. EC2 may not show at once what it
started, to a read or to a termination, so the ending is patient for `LAUNCH_GRACE` seconds, the
design's launch grace: a termination EC2 answers with `NOT_SHOWN` is tried again every second for
that long. A launch whose call never answered (a timeout, an error of the service, a signal during
the call) may have started an instance the script holds no ID of: the ending looks for an instance
that carries that launch ID, every second until `LAUNCH_GRACE` seconds after the call ended,
however long the call took, and terminates it. A script killed with SIGKILL ends nothing, so before
its first launch a script terminates every instance that is not terminated and whose tag `HOST_TAG`
begins with its own prefix: what an earlier run left. So one run of a script at a time on a
fixture: a second one would end the first one's host as one an earlier run left. Before it ends
anything, a script takes a lock for its prefix and the fixture it found, the seats' groups and the
private subnets (`lock_of`): an empty file in the system's temporary folder, held with `flock`
until the block ends and removed then. The system lets it go when the process ends, however it
does: the file a killed script left holds nothing. A script that finds it held launches nothing
and ends nothing (`ANOTHER_RUN`), wherever it keeps what it writes, and so does one that cannot
take it (`NO_LOCK`). The lock is the machine's: a run from another machine, or one given another
temporary folder, is not seen, and is the owner's to avoid. Behind both, a
host powers itself off eight hours and five minutes after its launch, and the launch template makes
that a termination. A script that launches one host after another ends each before the next with
`Script.end_hosts`, which is that same ending, done within the block, and then a wait: EC2 takes a
termination at once and the instance is `shutting-down` for a while after, so the state of each
instance the script ended, those an earlier run left among them, is read every second until it is
`terminated`, for `TERMINATED_TIMEOUT` seconds at most. It says whether nothing is left, and a
script that is told otherwise launches nothing more.

**What is printed** (section 10). Each step as a line of its name, its outcome and its seconds, and
the sentences of this module: never an instance ID, an address, a launch ID, the region or a line of
AWS's. An enrolment and a connection see more, and none of it is printed: no host key, no hash, no
session ID, address or token, no output of the command, and no line of the plugin's or of `ssh`'s.
What the two write to their error stream is read to tell the outcome and then dropped, and the
results that hold a hash, a key or an output do not show them in their representation. An error of the SDK is printed as its class name, on the line of the step it failed: the
SDK's errors have no one base class, so whatever a call of the SDK raises is one (`CALL_ERRORS`).
The SDK also writes what it sends, signed with the session's credentials, what it receives and the
errors it meets, with their text, to Python's logging, on loggers of its own that a handler can be
set on at any depth, and Python prints a warning with the path of the file that gave it. So inside
the `with` block logging and warnings are off, the whole process's and whatever their
configuration, as `spikes/s15_image_build.py` has them while it reads: a script says what it has to
with `print`. The exceptions raised here carry a refusal or a cause, and no text of AWS's either.
The command takes no argument, and one it is given is refused with a sentence that does not repeat
it.

**An MFA code.** The owner's profile may assume a role that asks for one. The SDK's chain would ask
for it itself, at the first call it signs, with a prompt that names the device, an ARN with the
account in it, and would read the code with the terminal's echo on when it cannot turn the echo
off. So the session a script makes asks with `ask_code` instead: the fixed prompt `MFA_PROMPT`, on
the terminal, once its echo is off. Without a terminal whose echo it has turned off, nothing is
asked and the script refuses. What is typed goes to the SDK and nowhere else.

**Run alone**, it is the owner's whole check, before the spikes, that the fixture and the machine
are ready:

    uv run --locked python spikes/hosts_fixture.py

It launches one small host, waits until it runs, enrols it, connects once and runs `true`, prints
each step with its outcome and its seconds, and terminates the host. It exits 0 only if every step
passed: the enrolment read the two lines and the connection's outcome is `ran`. A host that has
just started running may not be one Run Command can reach yet, so the check sends the enrolment
again every `ENROL_EVERY` seconds while the cause is `send_refused`, for `REGISTER_TIMEOUT` seconds
at most, and prints a line for each attempt. Only that run shows that the fixture answers as the
tests' stand-ins do, the form of the network interface on the deployed template included.
Afterwards no host is pending or running:

    aws ec2 describe-instances --filters Name=tag-key,Values=rhi-host \\
        Name=instance-state-name,Values=pending,running --query 'Reservations[].Instances[].InstanceId'

The same holds after Ctrl-C while the host starts. After a run killed with SIGKILL while its host
runs, that command names the host left: a listing of what runs does not show that the next run ends
it before it launches. The next run prints `earlier hosts: 1 ended` before its own `launch` line,
and EC2 then holds the order, for the host left and the next run's own:

    aws ec2 describe-instances --filters 'Name=tag:rhi-host,Values=spike-fixture-*' \\
        --query 'Reservations[].Instances[].[InstanceId,State.Name,LaunchTime,StateTransitionReason]'

The host left is shutting down or terminated, and the time in its transition reason is no later
than the launch time of the other.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import warnings
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, Self

import boto3
import botocore.session
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from types import TracebackType

NAME = "hosts_fixture"

# The fixture's fixed names (`rhi.hosts.launch_template`, `rhi.hosts.enrolment`) and tags
# (`rhi.hosts.seats`, `rhi.network.vpc`). Those modules import the CDK, which a spike does not
# need: tests/unit/spikes/test_hosts_fixture.py holds the two names equal to theirs.
LAUNCH_TEMPLATE_NAME = "rhi-host"
DOCUMENT_NAME = "rhi-host-enrol"
SEAT_TAG = "rhi-seat"
SUBNET_GROUP_TAG = "aws-cdk:subnet-name"
PRIVATE = "Private"
# The seats of the fixture, numbered from 1 (`rhi.hosts.stack`).
SEATS = 2
# The fewest zones the fixture's VPC spans, with one private subnet in each (`rhi.network.vpc`).
ZONES = 3
# The tag a launcher gives a host: its launch ID.
HOST_TAG = "rhi-host"
# The template's version a launch names: what the last deployment wrote.
LATEST = "$Latest"

# The sizes and their instance types (design, sections 4.1 and 17).
SIZES = {
    "small": "m7i-flex.large",
    "medium": "m7i-flex.xlarge",
    "large": "m7i-flex.2xlarge",
    "xlarge": "m7i-flex.4xlarge",
}

# The programs the owner's machine needs, and the oldest plugin AWS supports (evidence, E37).
SSH_PROGRAMS = ("ssh", "ssh-keygen")
PLUGIN = "session-manager-plugin"
MINIMUM_PLUGIN = (1, 2, 764, 0)
# Seconds: how long the plugin may take to print its version.
PLUGIN_TIMEOUT = 10

# What EC2 answers when a zone has no capacity of the type asked for: the next subnet is tried.
NO_CAPACITY = frozenset({"InsufficientInstanceCapacity"})
# What it answers when the account's quota is reached: no other zone would answer otherwise.
QUOTA = frozenset({"InstanceLimitExceeded", "VcpuLimitExceeded"})
# What it answers of an instance it has just started and does not show yet.
NOT_SHOWN = frozenset({"InvalidInstanceID.NotFound"})
# The events on which the SDK decides to send again a launch call, the send of an enrolment and a
# read of its invocation.
LAUNCH_RETRY = "needs-retry.ec2.RunInstances"
SEND_RETRY = "needs-retry.ssm.SendCommand"
READ_RETRY = "needs-retry.ssm.GetCommandInvocation"

# What Systems Manager answers a send to an instance that Run Command cannot reach: one whose agent
# has not registered, among others.
NOT_REACHABLE = frozenset({"InvalidInstanceId"})
# What it answers a read of an invocation it does not show yet: the ordinary answer just after a send.
NOT_THERE_YET = frozenset({"InvocationDoesNotExist"})
# The statuses of an invocation that has ended, and the one of an end the two lines are read from.
ENDED = frozenset({"Success", "Cancelled", "TimedOut", "Failed"})
SUCCESS = "Success"
FAILED = "Failed"
CANCELLED = "Cancelled"
# The status of an invocation that reached the agent and has not ended.
IN_PROGRESS = "InProgress"
# The response code of an invocation whose command has not started to run, or never reached the agent.
NOT_RUN = -1

# The user a host admits, the document of AWS's that carries SSH and the port it is told.
USER = "ubuntu"
SSH_DOCUMENT = "AWS-StartSSHSession"
SSH_PARAMETERS = {"portNumber": ["22"]}
# The operation the plugin is started for, and the variable of its environment it reads the session
# from: it takes the session itself as its first argument, or the name of a variable that begins so.
START_SESSION = "StartSession"
SESSION_VARIABLE = "AWS_SSM_START_SESSION_RESPONSE"
# The alias a host's key is written under in a known-hosts file, and that `ssh` is told to look for.
ALIAS = "rhi-host"
KEY_TYPE = "ed25519"
# The status `ssh` exits with for an error of its own: any other is the command's.
SSH_ERROR = 255
# The level `ssh` writes at, and what it then writes once the host admitted it, when the host's key
# is not the one its known-hosts file holds, whichever the difference, and when `sshd` admitted none
# of the keys offered. They tell an outcome and no more.
LOG_LEVEL = "DEBUG2"
AUTHENTICATED = f"Authenticated to {ALIAS} "
HOST_KEY_SENTENCE = "Host key verification failed"
KEY_SENTENCE = "Permission denied ("
# What `ssh` writes at that level, as a line, once the host accepted the request to run the command,
# which a host answers when it has started it (the function `client_status_confirm` of OpenSSH's
# `clientloop.c`). Without it nothing was started.
ACCEPTED = re.compile(r"^debug2: exec request accepted on channel \d+\r?$", re.MULTILINE)
# The name of a pair's private half and of a known-hosts file, in the temporary folder: nothing
# that `ssh` reads as its own in the value of an option that names files.
FILE_NAME = re.compile(r"[a-z]+(-[a-z]+)*-\d+")
# Seconds: how long `ssh-keygen` may take, and how long `ssh` waits for the host's first answer.
KEYGEN_TIMEOUT = 30
CONNECT_TIMEOUT = 60

# Seconds between two reads of an instance's state, and between two tries of anything else.
POLL_SECONDS = 1.0
# Seconds an instance may take to run before the launch is given up.
RUNNING_TIMEOUT = 300.0
# How often a termination is tried when EC2 answers anything but `NOT_SHOWN`.
TERMINATE_TRIES = 5
# Seconds EC2 may take to show an instance it has started: the design's launch grace (section 17).
# For that long a termination answered with `NOT_SHOWN` is tried again, and the ending looks for
# the instance of a launch whose call never answered.
LAUNCH_GRACE = 120.0
# The states of an instance that is not terminated.
NOT_TERMINATED = ("pending", "running", "shutting-down", "stopping", "stopped")
TERMINATED = "terminated"
# Seconds an instance is given to be terminated, from the moment EC2 took its termination, before a
# script that launches one host after another is told that something is left.
TERMINATED_TIMEOUT = 300.0

# The signals that end a script, each after its hosts.
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

# The id under which the module, run alone, launches its one host.
CHECK = "fixture"
# Run alone: the seconds an enrolment's invocation may take to end, a little more than the document
# gives the program (`rhi.hosts.enrolment`); the seconds between two attempts, the least the design
# puts between two (section 5.1); and the seconds a host that runs may take to be one Run Command
# can reach.
ENROL_WAIT = 75.0
ENROL_EVERY = 5.0
REGISTER_TIMEOUT = 180.0
OK = "ok"
REFUSED = "refused"
TIMED_OUT = "timed_out"

READY = "The fixture and the machine are ready."
INTERRUPTED = "Interrupted by a signal."
NOT_ENDED = (
    "A host could not be ended. The next run of this script ends it, and it powers itself off"
    " eight hours and five minutes after its launch."
)
UNSETTLED = (
    "A launch never answered and no host of it shows yet. The next run of this script ends what it may have left."
)
NO_ARGUMENT = "hosts_fixture takes no argument: run it with none, or with --help."

# The terminal an MFA code is asked on, and what it is asked with.
TERMINAL = "/dev/tty"
MFA_PROMPT = "MFA code: "
# The provider of the SDK's chain that assumes a profile's role, and so asks for the code.
ASSUME_ROLE = "assume-role"

_SPIKE = re.compile(r"[A-Za-z0-9]+")
_VERSION = re.compile(r"\d+(\.\d+){3}")
# An SSH public host key as the enrolment gives it, and what its base64 body holds: the type's name
# then the 32 bytes of the key, each after its length (`services/hosts/image/rhi_host_enrol.py`).
_HOST_KEY = re.compile(r"ssh-ed25519 ([A-Za-z0-9+/]+={0,2})")
_KEY_START = (11).to_bytes(4) + b"ssh-ed25519" + (32).to_bytes(4)
# The enrolment's whole output: the hash, and a line that `is_host_key` reads.
_TWO_LINES = re.compile(r"([0-9a-f]{64})\n([^\n]+)\n")
# What a call of the SDK may raise. Its errors have no one base class: an answer of the service is
# a `ClientError`, most others a `BotoCoreError`, an answer it cannot read neither. So any exception
# of a call is the SDK's, and is printed as its class name. A signal is not one: `Interrupted`.
CALL_ERRORS = (Exception,)


class Refusal(StrEnum):
    """Why a script launches nothing. The value is the sentence it prints."""

    NO_CREDENTIALS = "No AWS credentials or no region: sign in, choose a region, and run again."
    NO_FIXTURE = (
        "A part of the fixture is missing: the launch template, the seats, the enrolment document"
        " or the private subnets. A parked stage has no launch template and no document."
    )
    NO_PLUGIN = "session-manager-plugin is missing or older than 1.2.764.0."
    NO_SSH = "ssh or ssh-keygen is missing: install an OpenSSH client."
    UNREAD = "The fixture could not be read with these credentials in this region."
    NOT_SWEPT = "A host that an earlier run left could not be ended: nothing is launched."
    ANOTHER_RUN = (
        "Another run of this script is under way on this fixture: nothing is launched and nothing"
        " is ended. One run at a time: wait until it has ended, or end it."
    )
    NO_LOCK = "The lock of a run could not be taken in the temporary folder: nothing is launched."
    # It names neither the thing asked for nor a prompt: a program that types at a prompt reads it.
    NO_HIDDEN_ENTRY = (
        "The profile asks for a second factor and this terminal cannot hide what is typed: nothing"
        " is asked and nothing is launched."
    )


class Cause(StrEnum):
    """Why a launch ended with no host."""

    CAPACITY_UNAVAILABLE = "capacity_unavailable"
    LAUNCH_FAILED = "launch_failed"
    PLACEMENT_WRONG = "placement_wrong"


class EnrolCause(StrEnum):
    """Why an attempt of an enrolment gave no two lines."""

    SEND_REFUSED = "send_refused"
    SEND_FAILED = "send_failed"
    UNDELIVERABLE = "undeliverable"
    DELIVERY_TIMED_OUT = "delivery_timed_out"
    EXECUTION_TIMED_OUT = "execution_timed_out"
    CANCELLED = "cancelled"
    SCRIPT_FAILED = "script_failed"
    MALFORMED = "malformed"
    NO_RESULT = "no_result"
    OTHER = "other"


# An invocation's end as its status details give it, in lower case and with no space: Systems
# Manager writes them with spaces, and `Cancelled` in two spellings.
DETAILS = {
    "undeliverable": EnrolCause.UNDELIVERABLE,
    "deliverytimedout": EnrolCause.DELIVERY_TIMED_OUT,
    "executiontimedout": EnrolCause.EXECUTION_TIMED_OUT,
    "cancelled": EnrolCause.CANCELLED,
    "canceled": EnrolCause.CANCELLED,
}
# The ends that say the command never reached the agent.
NOT_DELIVERED = frozenset({EnrolCause.UNDELIVERABLE, EnrolCause.DELIVERY_TIMED_OUT})


class Outcome(StrEnum):
    """How a connection ended."""

    RAN = "ran"
    KEY_REFUSED = "key_refused"
    HOST_KEY_CHANGED = "host_key_changed"
    NOT_CONNECTED = "not_connected"


class Step(StrEnum):
    """The steps a script prints, each with its outcome and its seconds."""

    MACHINE = "machine"
    FIXTURE = "fixture"
    EARLIER = "earlier hosts"
    LAUNCH = "launch"
    RUNNING = "running"
    ENROL = "enrol"
    CONNECT = "connect"
    HOSTS = "hosts"
    TERMINATED = "terminated"


class Refused(Exception):
    """A script that launches nothing, by its refusal. `error` is the class name of the SDK's
    error behind it, if one was."""

    def __init__(self, refusal: Refusal, error: BaseException | None = None) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal
        self.error = None if error is None else type(error).__name__


class LaunchEnded(Exception):
    """A launch that ended with no host, by its cause. `error` is the class name of the SDK's
    error behind it, if one was."""

    def __init__(self, cause: Cause, error: BaseException | None = None) -> None:
        super().__init__(cause.value)
        self.cause = cause
        self.error = None if error is None else type(error).__name__


class Interrupted(BaseException):
    """One of `SIGNALS` reached a script: `signal` is its number."""

    def __init__(self, number: int) -> None:
        super().__init__(number)
        self.signal = number


@dataclass
class Clients:
    """The AWS SDK's clients a script calls: EC2, Systems Manager and EC2 Instance Connect."""

    ec2: Any
    ssm: Any
    instance_connect: Any


@dataclass(frozen=True)
class Fixture:
    """What a script found of the fixture: each seat's security group by the seat's number, and
    the private subnets of the seats' VPC, in the order a launch tries them."""

    seats: dict[int, str]
    subnets: list[str]


@dataclass(frozen=True)
class Host:
    """A host a script launched. Only its size and its seat's number may be printed, and they are
    all that its representation shows."""

    size: str
    seat: int
    launch_id: str = field(repr=False)
    instance: str = field(repr=False)
    subnet: str = field(repr=False)
    group: str = field(repr=False)


@dataclass(frozen=True)
class Enrolment:
    """One attempt of an enrolment: `sent`, the moment it was sent, and `delivered`, the moment of
    the first read that showed its invocation delivered to the agent, in progress or ended otherwise
    than by a delivery that failed, None when no read did, both readings of the script's clock, as
    is `ended`, the moment of the read that showed the invocation ended, None when none did.
    Then either the two lines, `key_hash` and `host_key`, or the
    `cause` it failed with, and for `script_failed` the script's `exit_code`. The two lines are
    never printed, and its representation does not show them."""

    sent: float
    delivered: float | None
    cause: EnrolCause | None = None
    exit_code: int | None = None
    key_hash: str = field(default="", repr=False)
    host_key: str = field(default="", repr=False)
    ended: float | None = None

    @property
    def ok(self) -> bool:
        return self.cause is None


@dataclass(frozen=True)
class Connection:
    """How a connection ended, and for one that `ran` the command's exit status and what it wrote to
    its standard output, which is the caller's alone: its representation does not show it. `opened`
    is the moment its session was opened, once its key was pushed, a reading of the script's clock
    taken when `StartSession` answered: None for a connection that ended before. `ended` is the
    moment `ssh` ended, on that clock: None
    when `ssh` was not started or did not run to its end."""

    outcome: Outcome
    status: int | None = None
    output: bytes = field(default=b"", repr=False)
    opened: float | None = None
    ended: float | None = None


def say(line: str) -> None:
    """Print one line, at once: a script that is killed has still said what it did."""
    print(line, flush=True)


# The machine.


def version_of(printed: str) -> tuple[int, ...]:
    """The version the plugin printed, as its four numbers. Empty when it printed anything else."""
    text = printed.strip()
    return tuple(int(part) for part in text.split(".")) if _VERSION.fullmatch(text) else ()


def require_programs() -> None:
    """Refuse unless `ssh`, `ssh-keygen` and a plugin of `MINIMUM_PLUGIN` or later are on the `PATH`."""
    if any(shutil.which(program) is None for program in SSH_PROGRAMS):
        raise Refused(Refusal.NO_SSH)
    plugin = shutil.which(PLUGIN)
    if plugin is None:
        raise Refused(Refusal.NO_PLUGIN)
    try:
        printed = subprocess.run(
            [plugin, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PLUGIN_TIMEOUT,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Refused(Refusal.NO_PLUGIN) from None
    if version_of(printed) < MINIMUM_PLUGIN:
        raise Refused(Refusal.NO_PLUGIN)


# The fixture.


def ask_code(_asked: object = None) -> str:
    """Ask for an MFA code on the terminal, with `MFA_PROMPT` and with what is typed hidden. It
    stands in for the SDK's own prompt, which it is given and does not use: that one names the
    device. Refuses, before it asks, without a terminal whose echo it has turned off."""
    try:
        terminal = os.open(TERMINAL, os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise Refused(Refusal.NO_HIDDEN_ENTRY) from None
    try:
        try:
            shown = termios.tcgetattr(terminal)
        except termios.error:
            raise Refused(Refusal.NO_HIDDEN_ENTRY) from None
        hidden = [*shown]
        hidden[3] &= ~termios.ECHO
        try:
            try:
                # What was typed before the question is dropped with it: it was typed in the open.
                termios.tcsetattr(terminal, termios.TCSAFLUSH, hidden)
                off = not termios.tcgetattr(terminal)[3] & termios.ECHO
            except termios.error:
                off = False
            if not off:
                raise Refused(Refusal.NO_HIDDEN_ENTRY)
            os.write(terminal, MFA_PROMPT.encode())
            typed = b""
            while not typed.endswith(b"\n"):
                read = os.read(terminal, 1024)
                if not read:
                    break
                typed += read
            os.write(terminal, b"\n")
        finally:
            try:
                termios.tcsetattr(terminal, termios.TCSAFLUSH, shown)
            except termios.error:
                pass
    finally:
        os.close(terminal)
    return typed.decode(errors="replace").strip()


def default_session() -> Any:
    """The SDK's session of its default chain, which asks for an MFA code with `ask_code`."""
    core = botocore.session.get_session()
    provider = core.get_component("credential_provider").get_provider(ASSUME_ROLE)
    # The SDK offers no other way to set what its chain asks with: the test holds that this one works.
    provider._prompter = ask_code
    return boto3.Session(botocore_session=core)


def connect(session: Any = None) -> Clients:
    """The clients of `session`, by default the SDK's own: its default chain gives the credentials
    and the region. Refuses when it gives no credentials or no region."""
    try:
        session = default_session() if session is None else session
        signed_in = session.get_credentials() is not None and bool(session.region_name)
        clients = (
            Clients(
                ec2=session.client("ec2"),
                ssm=session.client("ssm"),
                instance_connect=session.client("ec2-instance-connect"),
            )
            if signed_in
            else None
        )
    except CALL_ERRORS as error:
        raise Refused(Refusal.NO_CREDENTIALS, error) from None
    if clients is None:
        raise Refused(Refusal.NO_CREDENTIALS)
    return clients


def pages(method: Callable[..., Any], key: str, **arguments: Any) -> Iterator[dict[str, Any]]:
    """What every page of a listing call holds under `key`."""
    token = None
    while True:
        answer = method(**arguments, **({"NextToken": token} if token else {}))
        yield from answer.get(key, [])
        token = answer.get("NextToken")
        if not token:
            return


def tag_of(resource: dict[str, Any], key: str) -> str | None:
    """The value of a resource's tag, or None."""
    return next((tag.get("Value") for tag in resource.get("Tags", []) if tag.get("Key") == key), None)


def find_fixture(clients: Clients) -> Fixture:
    """Find the fixture, or refuse when a part of it is missing. An error of the SDK is the
    caller's to turn into a refusal."""
    templates = pages(
        clients.ec2.describe_launch_templates,
        "LaunchTemplates",
        Filters=[{"Name": "launch-template-name", "Values": [LAUNCH_TEMPLATE_NAME]}],
    )
    if not any(template.get("LaunchTemplateName") == LAUNCH_TEMPLATE_NAME for template in templates):
        raise Refused(Refusal.NO_FIXTURE)
    documents = pages(
        clients.ssm.list_documents,
        "DocumentIdentifiers",
        Filters=[{"Key": "Name", "Values": [DOCUMENT_NAME]}, {"Key": "Owner", "Values": ["Self"]}],
    )
    if not any(document.get("Name") == DOCUMENT_NAME for document in documents):
        raise Refused(Refusal.NO_FIXTURE)
    groups = list(
        pages(
            clients.ec2.describe_security_groups,
            "SecurityGroups",
            Filters=[{"Name": "tag-key", "Values": [SEAT_TAG]}],
        )
    )
    numbers = [tag_of(group, SEAT_TAG) or "" for group in groups]
    networks = {group.get("VpcId") for group in groups}
    # Seats are numbered, each number once, share one VPC, and every seat of the fixture is there.
    if not groups or not all(number.isdecimal() for number in numbers) or len(networks) != 1:
        raise Refused(Refusal.NO_FIXTURE)
    seats = {int(number): group["GroupId"] for number, group in zip(numbers, groups, strict=True)}
    if len(seats) != len(groups) or not set(range(1, SEATS + 1)) <= set(seats):
        raise Refused(Refusal.NO_FIXTURE)
    (network,) = networks
    # Every subnet of the seats' VPC, of whatever group: they show the zones the VPC spans.
    every = list(pages(clients.ec2.describe_subnets, "Subnets", Filters=[{"Name": "vpc-id", "Values": [network]}]))
    subnets = sorted(
        (subnet for subnet in every if tag_of(subnet, SUBNET_GROUP_TAG) == PRIVATE),
        key=lambda subnet: (subnet.get("AvailabilityZone", ""), subnet["SubnetId"]),
    )
    # The VPC has a private subnet in each of its zones, `ZONES` at least: a zone of the VPC with
    # none, or fewer zones than that, is a part missing.
    zones = {subnet.get("AvailabilityZone") for subnet in every} - {None}
    private = {subnet.get("AvailabilityZone") for subnet in subnets} - {None}
    if len(private) < ZONES or private != zones:
        raise Refused(Refusal.NO_FIXTURE)
    return Fixture(seats=seats, subnets=[subnet["SubnetId"] for subnet in subnets])


# The launch.


def prefix_of(spike: str) -> str:
    """What every launch ID of a spike begins with: `spike-s12-` for S12."""
    if not _SPIKE.fullmatch(spike):
        raise ValueError("a spike's id is letters and digits")
    return f"spike-{spike.lower()}-"


def launch_parameters(
    *, launch_id: str, ordinal: int, instance_type: str, subnet: str, group: str, seat: int
) -> dict[str, Any]:
    """What one attempt of a launch gives `RunInstances`, and all it gives."""
    return {
        "LaunchTemplate": {"LaunchTemplateName": LAUNCH_TEMPLATE_NAME, "Version": LATEST},
        "InstanceType": instance_type,
        # The template's interface names no subnet and no group: the launch gives both, in the
        # interface of the same device index, and asks as the template does for no public address.
        "NetworkInterfaces": [
            {"DeviceIndex": 0, "SubnetId": subnet, "Groups": [group], "AssociatePublicIpAddress": False}
        ],
        "TagSpecifications": [
            {
                "ResourceType": "instance",
                "Tags": [{"Key": HOST_TAG, "Value": launch_id}, {"Key": SEAT_TAG, "Value": str(seat)}],
            }
        ],
        "ClientToken": f"{launch_id}-{ordinal}",
        "MinCount": 1,
        "MaxCount": 1,
    }


def _no_retry(**_event: object) -> bool:
    """What `one_request` answers the SDK when it asks whether to send a call again."""
    return False


def one_request(client: Any, event: str = LAUNCH_RETRY) -> None:
    """Make each call of one operation of a client of the SDK one request: by default
    `RunInstances`. EC2 answers that a zone has no capacity as an error of the service, which the
    SDK would send again by itself, to the same subnet: here an attempt is one request, and what
    EC2 answered decides the next. The send of an enrolment (`SEND_RETRY`) is one request too: sent
    again after an answer that was lost, it would be a second command. So is a read of its
    invocation (`READ_RETRY`): the SDK would read again after the caller's wait. The client's other
    calls keep the SDK's retries. A stand-in for a client has no events, and no retries."""
    events = getattr(getattr(client, "meta", None), "events", None)
    if events is not None:
        events.register_first(event, _no_retry, unique_id=f"{NAME}-{event}")


def code_of(error: BaseException) -> str | None:
    """The code of an error EC2 answered with, or None for an error that is no answer."""
    return error.response.get("Error", {}).get("Code") if isinstance(error, ClientError) else None


def is_refusal(error: BaseException) -> bool:
    """Whether an error is EC2's refusal of the request, which then started nothing. An error of
    the service itself, like a timeout, leaves the result unknown."""
    if not isinstance(error, ClientError):
        return False
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return isinstance(status, int) and 400 <= status < 500


def placed(instance: dict[str, Any], host: Host) -> bool:
    """Whether EC2 reports an instance, and each of its network interfaces, in the subnet asked, in
    the seat's security group alone and with no public address."""

    def groups(holder: dict[str, Any], key: str) -> list[Any]:
        return [group.get("GroupId") for group in holder.get(key, [])]

    return (
        instance.get("SubnetId") == host.subnet
        and groups(instance, "SecurityGroups") == [host.group]
        and not instance.get("PublicIpAddress")
        and all(
            interface.get("SubnetId") == host.subnet
            and groups(interface, "Groups") == [host.group]
            and not interface.get("Association", {}).get("PublicIp")
            for interface in instance.get("NetworkInterfaces", [])
        )
    )


def tagged(ec2: Any, prefix: str) -> list[tuple[str, str]]:
    """Every instance that is not terminated and whose tag `HOST_TAG` begins with `prefix`: its ID
    and the tag's value. What EC2 answers is checked again here, so that nothing is ended on the
    word of a filter alone."""
    reservations = pages(
        ec2.describe_instances,
        "Reservations",
        Filters=[
            {"Name": f"tag:{HOST_TAG}", "Values": [f"{prefix}*"]},
            {"Name": "instance-state-name", "Values": list(NOT_TERMINATED)},
        ],
    )
    found = []
    for reservation in reservations:
        for instance in reservation.get("Instances", []):
            value = tag_of(instance, HOST_TAG) or ""
            if value.startswith(prefix) and instance.get("State", {}).get("Name") in NOT_TERMINATED:
                found.append((instance["InstanceId"], value))
    return found


def lock_of(prefix: str, fixture: Fixture) -> Path:
    """The file a run of a script holds while it runs on a fixture, in the system's temporary
    folder: its name is a digest of the script's prefix and of the fixture's seats and private
    subnets, and shows none of them."""
    parts = [prefix, *(fixture.seats[seat] for seat in sorted(fixture.seats)), *fixture.subnets]
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()[:32]
    return Path(tempfile.gettempdir()) / f"{NAME}-{digest}.lock"


def is_file(held: int, path: Path) -> bool:
    """Whether the file a descriptor holds is the one of the name `path` now."""
    try:
        named, mine = os.stat(path, follow_symlinks=False), os.fstat(held)
    except FileNotFoundError:
        return False
    return (named.st_dev, named.st_ino) == (mine.st_dev, mine.st_ino)


def take(path: Path) -> int:
    """Hold the lock file `path`, made if it is not there: the descriptor that holds it, until it
    is closed or the process ends. Refuses at once when another holds it, and when it cannot be
    made, opened or locked. A run removes the file as it lets go, so a file that is no longer the
    one of that name once it is held is let go and the name taken again."""
    while True:
        try:
            held = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError:
            raise Refused(Refusal.NO_LOCK) from None
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(held)
            raise Refused(Refusal.ANOTHER_RUN) from None
        except OSError:
            os.close(held)
            raise Refused(Refusal.NO_LOCK) from None
        try:
            if is_file(held, path):
                return held
        except OSError:
            os.close(held)
            raise Refused(Refusal.NO_LOCK) from None
        os.close(held)


# The enrolment.


def is_host_key(line: str) -> bool:
    """Whether a line is an SSH public host key as a host's enrolment writes it: `ssh-ed25519`, one
    space and a base64 body with nothing after it, which decodes to the type's name and the 32
    bytes of a key, and is written in the one way OpenSSH writes those bytes."""
    found = _HOST_KEY.fullmatch(line)
    if found is None:
        return False
    try:
        blob = base64.b64decode(found[1], validate=True)
    except binascii.Error:
        return False
    whole = len(blob) == len(_KEY_START) + 32 and blob.startswith(_KEY_START)
    return whole and base64.b64encode(blob).decode("ascii") == found[1]


def two_lines(output: object) -> tuple[str, str] | None:
    """The hash and the SSH public host key of an enrolment's standard output, when it is exactly
    the two lines and nothing else. None otherwise."""
    found = _TWO_LINES.fullmatch(output) if isinstance(output, str) else None
    return None if found is None or not is_host_key(found[2]) else (found[1], found[2])


def cause_of(invocation: Mapping[str, Any]) -> EnrolCause:
    """Why an invocation that ended otherwise than in `Success` did: what its status details say
    first, which tell more than its status, then a script that ran and exited with a failure, when
    the details say that much or nothing: Systems Manager may leave them empty."""
    details = "".join(str(invocation.get("StatusDetails") or "").split()).lower()
    if details in DETAILS:
        return DETAILS[details]
    status, exit_code = invocation.get("Status"), invocation.get("ResponseCode")
    if status == CANCELLED:
        return EnrolCause.CANCELLED
    if status == FAILED and details in ("", FAILED.lower()) and isinstance(exit_code, int) and exit_code > 0:
        return EnrolCause.SCRIPT_FAILED
    return EnrolCause.OTHER


def reached(invocation: Mapping[str, Any]) -> bool:
    """Whether a read shows an invocation delivered to the agent. One in progress is, and one that
    ended in `Success` or by an execution that timed out, which began. Any other end shows it only
    by what it holds of an execution: the moment it started, or an exit code, which is `NOT_RUN`
    for a command that never ran. A command cancelled while it was pending holds neither, and an
    end by a delivery that failed says that the command never reached the agent."""
    status = invocation.get("Status")
    if status in (IN_PROGRESS, SUCCESS):
        return True
    if status not in ENDED:
        return False
    cause = cause_of(invocation)
    if cause in NOT_DELIVERED:
        return False
    exit_code = invocation.get("ResponseCode")
    ran = isinstance(exit_code, int) and exit_code > NOT_RUN
    return cause is EnrolCause.EXECUTION_TIMED_OUT or ran or bool(invocation.get("ExecutionStartDateTime"))


# The connection.


def make_key_pair(private: Path) -> str:
    """Make with `ssh-keygen` a key pair of type ed25519, with no passphrase and no comment: the
    private half in the file `private`, the public half beside it, and returned. What the program
    writes is dropped."""
    subprocess.run(
        [shutil.which("ssh-keygen") or "ssh-keygen", "-q", "-t", KEY_TYPE, "-N", "", "-C", "", "-f", str(private)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=KEYGEN_TIMEOUT,
        check=True,
    )
    return Path(f"{private}.pub").read_text(encoding="ascii").strip()


def session_of(answer: Mapping[str, Any]) -> str:
    """What the plugin is given of what `StartSession` answered: the session's ID, address and
    token, as the value of `SESSION_VARIABLE`. It is a credential: it goes into the environment of
    `ssh` and nowhere else."""
    return json.dumps({key: answer[key] for key in ("SessionId", "StreamUrl", "TokenValue")})


def program(name: str) -> str:
    """Where a program of the `PATH` is, as a path that holds in whatever folder it is started."""
    found = shutil.which(name)
    return name if found is None else os.path.abspath(found)


def proxy_command(region: str) -> str:
    """The plugin started for a session, as `ssh` takes a proxy command: one line that a shell
    reads, each word quoted for it, and each `%` doubled, which `ssh` would otherwise read as its
    own. The line names the variable the session is in, and holds nothing of the session."""
    words = [program(PLUGIN), SESSION_VARIABLE, region, START_SESSION]
    return shlex.join(words).replace("%", "%%")


def ssh_command(*, identity: str, known_hosts: str, proxy: str, command: str) -> list[str]:
    """The command line of `ssh` for one command on a host: no configuration file, batch mode, one
    identity and no agent, no shared connection, and the known-hosts file `known_hosts` alone,
    checked strictly under `ALIAS`. It writes that it authenticated and that the host accepted the
    command: `outcome_of` reads both. The two files are named as the folder `ssh` is started in holds them (`FILE_NAME`): `ssh` reads a
    path's spaces, its `%` and its `${...}` as its own, and those names hold none."""
    if not all(FILE_NAME.fullmatch(name) for name in (identity, known_hosts)):
        raise ValueError("ssh is given the names of two files of the folder it is started in")
    options = {
        "BatchMode": "yes",
        "IdentityFile": identity,
        "IdentitiesOnly": "yes",
        "IdentityAgent": "none",
        "PreferredAuthentications": "publickey",
        "ControlMaster": "no",
        "ControlPath": "none",
        "StrictHostKeyChecking": "yes",
        "UserKnownHostsFile": known_hosts,
        "GlobalKnownHostsFile": os.devnull,
        "UpdateHostKeys": "no",
        "HostKeyAlias": ALIAS,
        "User": USER,
        "ConnectTimeout": str(CONNECT_TIMEOUT),
        "LogLevel": LOG_LEVEL,
        "ProxyCommand": proxy,
    }
    chosen = [word for name, value in options.items() for word in ("-o", f"{name}={value}")]
    # After the host's name `ssh` still reads options: `--` ends them, whatever the command begins with.
    return [program("ssh"), "-F", "none", *chosen, ALIAS, "--", command]


def outcome_of(status: int, said: str) -> Outcome:
    """How a connection ended, from the status `ssh` exited with and what it and the plugin wrote
    to their error stream. A command ran when `ssh` wrote that it authenticated and, after it, that
    the host accepted the request to run the command (`ACCEPTED`). What the command wrote comes on
    that stream too, and only after that line: nothing it wrote makes a command that started one
    that did not. A host that admitted the key and started nothing, whether it refused or the
    connection ended first, is no connection."""
    if 0 <= status != SSH_ERROR:
        return Outcome.RAN
    _, authenticated, after = said.partition(AUTHENTICATED)
    if authenticated:
        return Outcome.RAN if ACCEPTED.search(after) else Outcome.NOT_CONNECTED
    if HOST_KEY_SENTENCE in said:
        return Outcome.HOST_KEY_CHANGED
    if KEY_SENTENCE in said:
        return Outcome.KEY_REFUSED
    return Outcome.NOT_CONNECTED


class Script:
    """One run of a spike's script, as the context its launches are made in.

    Entering it checks the machine, finds the fixture, takes the lock of the run on that fixture
    and ends what an earlier run left, or raises `Refused`. Leaving it, however that happens, ends
    every host the run launched and removes its
    temporary folder. `left` then counts the hosts that could not be ended. `out`, `clock` and `sleep` are arguments so that a
    test reads what is printed and waits for nothing."""

    def __init__(
        self,
        spike: str,
        *,
        session: Any = None,
        out: Callable[[str], object] = say,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = time.sleep,
    ) -> None:
        self.prefix = prefix_of(spike)
        self.left = 0
        self._session, self._out, self._clock, self._sleep = session, out, clock, sleep
        self._clients: Clients | None = None
        self._fixture: Fixture | None = None
        # The instances the run holds the IDs of, those it ended, and the launch IDs whose call
        # has not answered, each with the time at which its last call ended, None until it has: it
        # may be the tag of an instance the run holds no ID of.
        self._launched: list[str] = []
        self._ended: set[str] = set()
        # Those of the ended that EC2 has reported terminated.
        self._terminated: set[str] = set()
        self._unsettled: dict[str, float | None] = {}
        self._ending = False
        self._handlers: dict[signal.Signals, Any] = {}
        # The lock of the run on its fixture, once it is held: its file and the descriptor.
        self._lock: tuple[Path, int] | None = None
        # The temporary folder of the key pairs and the known-hosts files, once a connection needed
        # it, and how many connections have put theirs in it.
        self.folder: Path | None = None
        self._connections = 0
        # What logging and warnings were before the block turned them off.
        self._logging: int | None = None
        self._warnings: warnings.catch_warnings[None] | None = None

    @property
    def clients(self) -> Clients:
        if self._clients is None:
            raise RuntimeError("a script calls AWS inside its `with` block")
        return self._clients

    @property
    def fixture(self) -> Fixture:
        if self._fixture is None:
            raise RuntimeError("a script reads the fixture inside its `with` block")
        return self._fixture

    def __enter__(self) -> Self:
        self._handlers = {number: signal.signal(number, self._interrupt) for number in SIGNALS}
        try:
            self._silence()
            self._prepare()
        except BaseException:
            # Nothing was launched: `__exit__` will not run, and has nothing to end.
            self._restore()
            raise
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        # From its first statement on, a signal no longer interrupts the ending. One that arrived
        # just before it raises here, once: the ending starts again.
        try:
            while True:
                try:
                    self._ending = True
                    self._end()
                    break
                except Interrupted:
                    continue
        finally:
            # Whatever came of the hosts, the folder goes, before a signal can interrupt again.
            self._ending = True
            if self.folder is not None:
                shutil.rmtree(self.folder, ignore_errors=True)
            self._restore()

    def _interrupt(self, number: int, _frame: object) -> None:
        if not self._ending:
            raise Interrupted(number)

    def _silence(self) -> None:
        """Turn Python's logging and its warnings off until the block ends, whatever their
        configuration. The SDK logs each request it sends, with the session's credentials, each
        answer, and its errors with their text, on loggers that may each have a handler and a level
        of their own: turning off the process's logging reaches them all, those made later too."""
        self._logging = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        self._warnings = warnings.catch_warnings()
        self._warnings.__enter__()
        warnings.simplefilter("ignore")

    def _restore(self) -> None:
        self._release()
        if self._warnings is not None:
            self._warnings.__exit__(None, None, None)
            self._warnings = None
        if self._logging is not None:
            logging.disable(self._logging)
            self._logging = None
        for number, handler in self._handlers.items():
            signal.signal(number, handler)
        self._handlers = {}

    def _hold(self) -> None:
        """Take the lock of the run on its fixture, or refuse. No signal is taken between its
        taking and its record: the ending lets go what the script recorded."""
        held = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            path = lock_of(self.prefix, self.fixture)
            self._lock = (path, take(path))
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)

    def _release(self) -> None:
        """Let the lock go: its file is removed while it is still held, then the hold ends."""
        if self._lock is not None:
            path, held = self._lock
            self._lock = None
            try:
                # The file of that name, if it is still the one held: no other run's.
                if is_file(held, path):
                    os.unlink(path)
            except OSError:
                pass
            os.close(held)

    def _step(self, step: Step, outcome: str, started: float, error: str | None = None) -> None:
        """Print a step: its name, its outcome, its seconds and the class name of an error."""
        line = f"{step.value}: {outcome} in {self._clock() - started:.1f} s"
        self._out(line if error is None else f"{line} ({error})")

    def _refuse(self, step: Step, started: float, refused: Refused) -> Refused:
        self._step(step, REFUSED, started, refused.error)
        self._out(refused.refusal.value)
        return refused

    def _prepare(self) -> None:
        """The machine, the fixture, the lock of the run and what an earlier run left, in that
        order: nothing is ended before the lock is held."""
        started = self._clock()
        try:
            require_programs()
        except Refused as refused:
            raise self._refuse(Step.MACHINE, started, refused) from None
        self._step(Step.MACHINE, OK, started)

        started = self._clock()
        try:
            self._clients = connect(self._session)
            self._fixture = find_fixture(self._clients)
        except Refused as refused:
            raise self._refuse(Step.FIXTURE, started, refused) from None
        except CALL_ERRORS as error:
            raise self._refuse(Step.FIXTURE, started, Refused(Refusal.UNREAD, error)) from None
        self._step(Step.FIXTURE, OK, started)

        started = self._clock()
        try:
            # Another run's host is not what an earlier run left: no host is looked for without it.
            self._hold()
        except Refused as refused:
            raise self._refuse(Step.EARLIER, started, refused) from None
        try:
            earlier = [instance for instance, _ in tagged(self.clients.ec2, self.prefix)]
        except CALL_ERRORS as error:
            raise self._refuse(Step.EARLIER, started, Refused(Refusal.NOT_SWEPT, error)) from None
        # Each is tried, whatever came of the one before it.
        errors = [error for error in map(self._terminate, earlier) if error is not None]
        if errors:
            raise self._refuse(Step.EARLIER, started, Refused(Refusal.NOT_SWEPT, errors[-1])) from None
        self._step(Step.EARLIER, f"{len(earlier)} ended", started)

    def launch(self, size: str = "small", seat: int | None = None, *, first: int = 0) -> Host:
        """Launch one host of `size` in a seat, the first unless one is named: the `RunInstances`
        call, once for each private subnet until one has capacity, from the subnet at the place
        `first` of the list, counted around it, and in the list's order from there. The host, which
        is not running yet, or `LaunchEnded` with its cause."""
        instance_type = SIZES[size]
        number = min(self.fixture.seats) if seat is None else seat
        group = self.fixture.seats[number]
        launch_id = f"{self.prefix}{secrets.token_hex(16)}"
        started = self._clock()
        one_request(self.clients.ec2)
        refused: Exception | None = None
        turn = first % len(self.fixture.subnets)
        subnets = [*self.fixture.subnets[turn:], *self.fixture.subnets[:turn]]
        for ordinal, subnet in enumerate(subnets, start=1):
            # Until the call has answered, an instance may carry this launch ID unknown to the run.
            self._unsettled[launch_id] = None
            parameters = launch_parameters(
                launch_id=launch_id,
                ordinal=ordinal,
                instance_type=instance_type,
                subnet=subnet,
                group=group,
                seat=number,
            )
            try:
                answer = self.clients.ec2.run_instances(**parameters)
            except CALL_ERRORS as error:
                code = code_of(error)
                if code in NO_CAPACITY:
                    # A definite refusal: this attempt's token started nothing.
                    refused = error
                    continue
                if code in QUOTA or is_refusal(error):
                    self._unsettled.pop(launch_id, None)
                else:
                    # The result is unknown, from now: the ending looks for what the call started.
                    self._unsettled[launch_id] = self._clock()
                cause = Cause.CAPACITY_UNAVAILABLE if code in QUOTA else Cause.LAUNCH_FAILED
                ended = LaunchEnded(cause, error)
                self._step(Step.LAUNCH, cause.value, started, ended.error)
                raise ended from None
            instances = answer.get("Instances") or [{}]
            instance = instances[0].get("InstanceId")
            if not instance:
                # An answer that names no instance: what it started, if anything, is unknown too.
                self._unsettled[launch_id] = self._clock()
                self._step(Step.LAUNCH, Cause.LAUNCH_FAILED.value, started)
                raise LaunchEnded(Cause.LAUNCH_FAILED)
            self._launched.append(instance)
            self._unsettled.pop(launch_id, None)
            self._step(Step.LAUNCH, OK, started)
            return Host(size=size, seat=number, launch_id=launch_id, instance=instance, subnet=subnet, group=group)
        self._unsettled.pop(launch_id, None)
        ended = LaunchEnded(Cause.CAPACITY_UNAVAILABLE, refused)
        self._step(Step.LAUNCH, Cause.CAPACITY_UNAVAILABLE.value, started, ended.error)
        raise ended

    def wait_running(self, host: Host) -> float:
        """Wait until EC2 reports `host` running, where and as the launch asked: the moment of the
        read that showed it, a reading of the script's clock. Otherwise the
        instance is terminated and `LaunchEnded` raised: `placement_wrong` for an instance in
        another subnet, in another group or with a public address, `launch_failed` for one that
        ended or did not run in time."""
        started = read = self._clock()
        failure: str | None = None
        while True:
            instance: dict[str, Any] = {}
            try:
                found = self.clients.ec2.describe_instances(InstanceIds=[host.instance])
                # EC2 may not show yet the instance it has just started: it is read again.
                for reservation in found.get("Reservations", []):
                    for reported in reservation.get("Instances", []):
                        instance = reported
                failure = None
            except CALL_ERRORS as error:
                failure = type(error).__name__
            read = self._clock()
            state = instance.get("State", {}).get("Name")
            if state == "running":
                break
            if state not in (None, "pending") or self._clock() - started >= RUNNING_TIMEOUT:
                self.terminate(host.instance)
                self._step(Step.RUNNING, Cause.LAUNCH_FAILED.value, started, failure)
                raise LaunchEnded(Cause.LAUNCH_FAILED)
            self._sleep(POLL_SECONDS)
        if not placed(instance, host):
            self.terminate(host.instance)
            self._step(Step.RUNNING, Cause.PLACEMENT_WRONG.value, started)
            raise LaunchEnded(Cause.PLACEMENT_WRONG)
        self._step(Step.RUNNING, OK, started)
        return read

    def enrol(self, host: Host, wait: float) -> Enrolment:
        """One attempt of the enrolment of `host`: the document sent to its instance, once, and the
        invocation read every second until it ends or `wait` seconds have passed since the send.
        The two lines or the cause, never an exception for an attempt that failed. The instance
        need not be running."""
        one_request(self.clients.ssm, SEND_RETRY)
        # Nor does the SDK read again by itself: it would after the wait, which it knows nothing of.
        one_request(self.clients.ssm, READ_RETRY)
        sent = self._clock()
        try:
            answer = self.clients.ssm.send_command(DocumentName=DOCUMENT_NAME, InstanceIds=[host.instance])
            command = answer["Command"]["CommandId"]
        except CALL_ERRORS as error:
            cause = EnrolCause.SEND_REFUSED if code_of(error) in NOT_REACHABLE else EnrolCause.SEND_FAILED
            return self._enrolled(Enrolment(sent, None, cause), type(error).__name__)
        delivered: float | None = None
        failure: str | None = None
        while True:
            # The wait is the caller's: no read is started after it, whatever took the time, the
            # send itself or a second that lasted longer.
            if self._clock() - sent > wait:
                return self._enrolled(Enrolment(sent, delivered, EnrolCause.NO_RESULT), failure)
            invocation: Mapping[str, Any] = {}
            failure = None
            try:
                invocation = self.clients.ssm.get_command_invocation(CommandId=command, InstanceId=host.instance)
            except CALL_ERRORS as error:
                # An invocation that is not shown yet is no failure: like one, it is read again.
                failure = None if code_of(error) in NOT_THERE_YET else type(error).__name__
            now = self._clock()
            # An answer that comes after the wait is not taken either.
            if now - sent > wait:
                return self._enrolled(Enrolment(sent, delivered, EnrolCause.NO_RESULT), failure)
            status = invocation.get("Status")
            if delivered is None and reached(invocation):
                delivered = now
            if status in ENDED:
                break
            # The next read would start after the wait: the attempt ends now, not a second later.
            if now + POLL_SECONDS - sent > wait:
                return self._enrolled(Enrolment(sent, delivered, EnrolCause.NO_RESULT), failure)
            self._sleep(POLL_SECONDS)
        if status != SUCCESS:
            cause = cause_of(invocation)
            exit_code = invocation.get("ResponseCode") if cause is EnrolCause.SCRIPT_FAILED else None
            return self._enrolled(Enrolment(sent, delivered, cause, exit_code, ended=now))
        # The standard output and nothing else: what the program wrote to its error stream is not read.
        lines = two_lines(invocation.get("StandardOutputContent"))
        if lines is None:
            return self._enrolled(Enrolment(sent, delivered, EnrolCause.MALFORMED, ended=now))
        return self._enrolled(Enrolment(sent, delivered, key_hash=lines[0], host_key=lines[1], ended=now))

    def _enrolled(self, enrolment: Enrolment, error: str | None = None) -> Enrolment:
        self._step(Step.ENROL, OK if enrolment.cause is None else enrolment.cause.value, enrolment.sent, error)
        return enrolment

    def ssh(
        self,
        host: Host,
        host_key: str,
        command: str,
        *,
        ssm: Any = None,
        document: str = SSH_DOCUMENT,
        parameters: Mapping[str, Sequence[str]] | None = None,
        environment: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Connection:
        """Connect to `host` once and run `command` on it, trusting `host_key` alone, the SSH public
        host key its enrolment read. The session is opened by `ssm`, the owner's Systems Manager
        client unless given, with `document` and `parameters`, AWS's SSH document and port 22 unless
        given, and `ssh` starts with `environment`, the process's own unless given. The outcome,
        and the command's status and output. `timeout` is the seconds the connection may take, when
        the script has a deadline: once they have passed nothing more of it is started, and `ssh` is
        killed, which is `not_connected`."""
        if not is_host_key(host_key):
            raise ValueError("a host's key is the one its enrolment read")
        started = self._clock()
        connection, error = self._connect(
            host,
            host_key,
            command,
            opener=self.clients.ssm if ssm is None else ssm,
            document=document,
            parameters=SSH_PARAMETERS if parameters is None else parameters,
            environment=environment,
            until=None if timeout is None else started + timeout,
        )
        self._step(Step.CONNECT, connection.outcome.value, started, error)
        return connection

    def _private(self) -> Path:
        """The script's temporary folder, made at its first use, for its owner alone. No signal is
        taken between its making and its record: the ending removes what the script recorded."""
        if self.folder is None:
            held = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
            try:
                self.folder = Path(tempfile.mkdtemp(prefix=f"{NAME}-"))
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, held)
        return self.folder

    def _connect(
        self,
        host: Host,
        host_key: str,
        command: str,
        *,
        opener: Any,
        document: str,
        parameters: Mapping[str, Sequence[str]],
        environment: Mapping[str, str] | None,
        until: float | None,
    ) -> tuple[Connection, str | None]:
        """The connection, and the class name of the SDK's error that ended it, if one did. `until`
        is the reading of the script's clock from which nothing more is started, the push of the
        key, the request for the session and `ssh`, and after which `ssh` no longer runs."""
        nothing = Connection(Outcome.NOT_CONNECTED)

        def over() -> bool:
            return until is not None and self._clock() >= until

        self._connections += 1
        try:
            # A folder that cannot be made is a connection that cannot be: an outcome, not an error.
            folder = self._private()
            identity = folder / f"key-{self._connections}"
            known_hosts = folder / f"known-hosts-{self._connections}"
            public = make_key_pair(identity)
            known_hosts.touch(mode=0o600, exist_ok=False)
            known_hosts.write_text(f"{ALIAS} {host_key}\n", encoding="ascii")
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return nothing, None
        try:
            if over():
                return nothing, None
            pushed = self.clients.instance_connect.send_ssh_public_key(
                InstanceId=host.instance, InstanceOSUser=USER, SSHPublicKey=public
            )
            if not pushed.get("Success") or over():
                return nothing, None
            # An empty set of parameters is none: a document that fixes its port takes none.
            given = {"Parameters": {name: list(values) for name, values in parameters.items()}} if parameters else {}
            answer = opener.start_session(Target=host.instance, DocumentName=document, **given)
            # The session is opened when the call answers: what follows is the machine's own work.
            opened = self._clock()
            session = session_of(answer)
        except CALL_ERRORS as error:
            return nothing, type(error).__name__
        try:
            proxy = proxy_command(opener.meta.region_name)
        except CALL_ERRORS as error:
            return Connection(Outcome.NOT_CONNECTED, opened=opened), type(error).__name__
        left = None if until is None else until - self._clock()
        if left is not None and left <= 0:
            return Connection(Outcome.NOT_CONNECTED, opened=opened), None
        try:
            ran = subprocess.run(
                ssh_command(identity=identity.name, known_hosts=known_hosts.name, proxy=proxy, command=command),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                # `ssh` is started in the folder, and finds the two files by their names alone.
                cwd=folder,
                # The session is in the environment of `ssh`, and so of the plugin, and on no command line.
                env={**(os.environ if environment is None else environment), SESSION_VARIABLE: session},
                check=False,
                timeout=left,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            # `ssh` could not be started, or not with this command or this environment, or it was
            # killed because it had not ended in the time the script gave it.
            return Connection(Outcome.NOT_CONNECTED, opened=opened), None
        ended = self._clock()
        # The error stream, `ssh`'s and the plugin's, tells the outcome and goes no further.
        outcome = outcome_of(ran.returncode, ran.stderr.decode(errors="replace"))
        if outcome is not Outcome.RAN:
            return Connection(outcome, opened=opened, ended=ended), None
        return Connection(outcome, ran.returncode, ran.stdout, opened, ended), None

    def terminate(self, instance: str) -> bool:
        """Terminate one instance, by its ID. Whether EC2 took the call."""
        return self._terminate(instance) is None

    def _terminate(self, instance: str) -> Exception | None:
        """Terminate one instance: None once EC2 took the call, or the SDK's last error. The call
        can be repeated, so it is, every second: for `LAUNCH_GRACE` seconds while EC2 answers that
        it knows no such instance, which it says of one it has just started, and `TERMINATE_TRIES`
        times when it answers anything else."""
        started, others = self._clock(), 0
        while True:
            try:
                self.clients.ec2.terminate_instances(InstanceIds=[instance])
            except CALL_ERRORS as error:
                if code_of(error) not in NOT_SHOWN:
                    others += 1
                if others >= TERMINATE_TRIES or self._clock() - started >= LAUNCH_GRACE:
                    return error
            else:
                self._ended.add(instance)
                return None
            self._sleep(POLL_SECONDS)

    def end_hosts(self) -> bool:
        """End every host the run has launched so far, as the end of the block does, so that a
        script that launches one host after another leaves none behind a launch when it makes the
        next: the instances it holds the IDs of, then, until `LAUNCH_GRACE` seconds after its call,
        the instance of a launch whose call never answered. Then wait until EC2 reports terminated
        each instance the script ended, those an earlier run left among them. Whether nothing is
        left: False when an instance could not be ended, when a launch never answered and no host
        of it shows, and when an instance is not terminated `TERMINATED_TIMEOUT` seconds later. The
        block's end tries again what is left."""
        self._end()
        return not self.left and not self._unsettled and self._wait_terminated()

    def _wait_terminated(self) -> bool:
        """Read the state of each instance the script ended, every second, until EC2 reports each
        terminated: whether it does within `TERMINATED_TIMEOUT` seconds. An instance EC2 does not
        show, or whose read failed, is not known to be terminated: it is read again."""
        started = self._clock()
        failure: str | None = None
        while True:
            for instance in sorted(self._ended - self._terminated):
                try:
                    found = self.clients.ec2.describe_instances(InstanceIds=[instance])
                    failure = None
                except CALL_ERRORS as error:
                    failure = type(error).__name__
                    continue
                states = [
                    reported.get("State", {}).get("Name")
                    for reservation in found.get("Reservations", [])
                    for reported in reservation.get("Instances", [])
                ]
                if states == [TERMINATED]:
                    self._terminated.add(instance)
            if self._ended <= self._terminated:
                self._step(Step.TERMINATED, OK, started)
                return True
            if self._clock() - started >= TERMINATED_TIMEOUT:
                self._step(Step.TERMINATED, TIMED_OUT, started, failure)
                return False
            self._sleep(POLL_SECONDS)

    def _end(self) -> None:
        """End every host of the run: those it holds the IDs of, then those a launch whose call
        never answered may have started, found by the launch ID they carry."""
        if self._clients is None:
            return
        started = self._clock()
        # A call the ending interrupted ended now, however long ago it began: EC2 may have taken it
        # at its last moment, and is given the whole grace from here to show what it started.
        for launch_id, called in self._unsettled.items():
            if called is None:
                self._unsettled[launch_id] = started
        # The SDK's error behind what could not be ended or read, the last one.
        failure: Exception | None = None
        for instance in self._launched:
            if instance not in self._ended:
                failure = self._terminate(instance) or failure
        while self._unsettled:
            try:
                found = tagged(self.clients.ec2, self.prefix)
            except CALL_ERRORS as error:
                found, failure = [], error
            for instance, launch_id in found:
                if launch_id in self._unsettled:
                    if instance not in self._launched:
                        self._launched.append(instance)
                    failure = self._terminate(instance) or failure
                    del self._unsettled[launch_id]
            # A launch is looked for until the grace after its call ended, and once at least.
            now = self._clock()
            if all(called is not None and now - called >= LAUNCH_GRACE for called in self._unsettled.values()):
                break
            self._sleep(POLL_SECONDS)
        ended = [instance for instance in self._launched if instance in self._ended]
        self.left = len(self._launched) - len(ended)
        unfinished = self.left or self._unsettled
        error = type(failure).__name__ if unfinished and failure is not None else None
        self._step(Step.HOSTS, f"{len(ended)} ended", started, error)
        if self.left:
            self._out(NOT_ENDED)
        if self._unsettled:
            self._out(UNSETTLED)


# Run alone.


class Parser(argparse.ArgumentParser):
    """The command's arguments, of which there are none but `--help`. What it is given and does
    not take may be anything, a name or an address: the refusal is a fixed sentence."""

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{NO_ARGUMENT}\n")


def arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = Parser(
        prog=NAME,
        description=(
            "Check that the fixture and this machine are ready for spikes S12 to S16: launch one"
            " small host with your own AWS credentials, wait until it runs, enrol it, connect to"
            " it once with ssh and run `true`, and terminate it."
        ),
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    session: Any = None,
    out: Callable[[str], object] = say,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> int:
    """Run the check. 0 once the host ran where it was asked, was enrolled, ran `true` over one
    connection and was ended, 1 otherwise, and 128 plus the signal's number for a run that was
    interrupted."""
    arguments(sys.argv[1:] if argv is None else argv)
    script = Script(CHECK, session=session, out=out, clock=clock, sleep=sleep)
    passed = False
    try:
        with script:
            host = script.launch("small")
            script.wait_running(host)
            # A host that has just started may not be one Run Command can reach yet.
            running = clock()
            enrolment = script.enrol(host, ENROL_WAIT)
            while enrolment.cause is EnrolCause.SEND_REFUSED and clock() - running < REGISTER_TIMEOUT:
                sleep(ENROL_EVERY)
                enrolment = script.enrol(host, ENROL_WAIT)
            if enrolment.ok:
                connection = script.ssh(host, enrolment.host_key, "true")
                passed = connection.outcome is Outcome.RAN and connection.status == 0
    except (Refused, LaunchEnded):
        return 1
    except Interrupted as interrupted:
        out(INTERRUPTED)
        return 128 + interrupted.signal
    if script.left or not passed:
        return 1
    out(READY)
    return 0


if __name__ == "__main__":
    sys.exit(main())
