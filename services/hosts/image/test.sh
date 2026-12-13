#!/bin/bash
# The test a new image of the agent hosts must pass before a host starts from it
# (docs/design/agent-hosts.md, "One image, baked"): what install.sh cannot be shown to have left
# without systemd, snapd, cloud-init and Instance Connect, checked on an instance started from the
# new image.
#
# The image's test unpacks the archive the build used and runs this script as root from there,
# with no arguments. It prints one line for each check, the check's name and `passed` or `failed`,
# and nothing else: nothing a command printed and nothing read from the instance reaches the
# build's log (section 10 of that design). Every check runs, so one run names every failure. It
# exits 0 when every check passed, and 1 otherwise.
#
# Every version comes from versions.toml beside this script, and this script names none. A pin
# that cannot be read fails the checks that need it, and so do settings of sshd that cannot be
# read.
#
# sshd's settings must hold for every connection. They are read from sshd once, as it gives them
# to no connection in particular, and a `Match` block is what would make one differ for some
# users or addresses: a check of its own fails when any file sshd reads holds one. A file of
# authorized keys is looked for wherever a file sshd reads names one for root or ubuntu, in a
# `Match` block or not: a key in it is one sshd reads for some connection of theirs.
#
# Nothing of the instance is waited for without end. A program that has not ended in its time is
# ended, whatever it has printed by then, and a file is read by a program held to the same time.
# The check that needed it fails, and the checks after it still run.
#
# RHI_IMAGE_TEST_ROOT and RHI_IMAGE_TEST_WAIT are for the tests, which run the script against a
# temporary root: the files of the instance are read under the first, and the second is the whole
# seconds a program is waited for, in place of each wait written here.

set -u

# Only a check's line is printed: what the shell itself or a program would say of an error is not.
exec </dev/null 2>/dev/null

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
versions="$here/versions.toml"
root="${RHI_IMAGE_TEST_ROOT:-}"
[ -n "$root" ] || exit 1   # spike S15, failed-test: the image's test fails on an instance; reverted at once

# The two users of a host, root and the one a student logs in as. The home of each is the one the
# instance holds for the account, read below: it is where sshd and the rhi CLI look for its keys.
users=(root ubuntu)
declare -A home=([root]="" [ubuntu]="")

# What Ubuntu's package of EC2 Instance Connect gives sshd as its command for a user's keys: the
# package's own program, asked for the keys of the user who logs in (%u) and for the fingerprint
# of the key they offer (%f).
eic_command=(/usr/share/ec2-instance-connect/eic_run_authorized_keys %u %f)

bounded() {   # bounded <seconds> <command>...: the command, ended when it has not ended by itself in that time
  # Ended for good a little later if it does not heed the first signal. Its status is then not 0.
  timeout --kill-after=5 "${RHI_IMAGE_TEST_WAIT:-$1}" "${@:2}"
}

answer() {   # answer <seconds> <command>...: what the command printed, in `answered`, without the newlines that end it
  # It fails, and `answered` is empty, when the command failed or was ended: what a program printed
  # before it had to be ended is no answer.
  local got marked reader
  answered=""
  # Read up to a mark written once the command has ended, not to the end of its output: a program
  # that the command started can hold that output open long after the command has ended.
  IFS= read -r -d '' -t "$((${RHI_IMAGE_TEST_WAIT:-$1} + 10))" got < <(
    bounded "$@"
    status="$?"
    printf '\0'
    exit "$status"
  )
  marked="$?" reader="$!"
  [ "$marked" -eq 0 ] || return 1
  # The command's own status: a NUL it printed is not the mark of an end.
  wait "$reader" || return 1
  answered="${got%"${got##*[!$'\n']}"}"
}

pin() {   # pin <table> <key>: one value of a table of versions.toml; fails when it is not there
  local value
  # Every `name=version` of the table, as install.sh reads them. The reader's own end decides:
  # what a reader printed before it had to be ended names no pin.
  answer 30 awk -v table="[$1]" '
    /^#/ { next }
    /^\[/ { inside = ($0 == table); next }
    inside && / = "/ { gsub(/"/, ""); print $1 "=" $3; found = 1 }
    END { exit !found }
  ' "$versions" || return 1
  value="$(sed -n "s/^$2=//p" <<<"$answered")"
  [ -n "$value" ] && printf '%s\n' "$value"
}

user_homes() {   # the home of each of the two users, in `home`: empty when the instance does not say
  local user
  local -a account
  for user in "${users[@]}"; do
    home[$user]=""
    answer 30 getent passwd -- "$user" || continue
    IFS=: read -r -a account <<<"$answered"
    [[ "${account[5]-}" == /* ]] && home[$user]="${account[5]}"
  done
}

# --- The Systems Manager agent and the Docker daemon.

agent_active() {
  bounded 30 systemctl is-active --quiet amazon-ssm-agent.service
}

agent_version() {
  local version
  version="$(pin amazon-ssm-agent version)" || return 1
  answer 30 amazon-ssm-agent -version || return 1
  grep --quiet --line-regexp --fixed-strings "SSM Agent version: $version" <<<"$answered"
}

docker_daemon() {   # the daemon answers, with the engine's version: its package's, less the epoch and the revision
  local version
  version="$(pin docker.packages docker-ce)" || return 1
  version="${version#*:}"
  version="${version%%-*}"
  # The command fails when the daemon refuses, and is ended when the daemon gives no answer at all.
  answer 30 docker version --format '{{.Server.Version}}' || return 1
  [ "$answered" = "$version" ]
}

# --- Instance Connect, and the settings of the sshd that runs.

instance_connect_installed() {
  answer 30 dpkg-query --show --showformat='${db:Status-Status}' ec2-instance-connect || return 1
  [ "$answered" = installed ]
}

# The command systemd starts sshd with, each argument on a line of its own, after a `=`. It reads
# three properties of sshd's unit as busctl prints them, one JSON value on a line: the unit's
# command, each argument whole, the unit's own variables, and the files it reads more from. An
# argument that holds a newline is one this script does not follow. It puts the variables in as
# systemd does when it starts the command (systemd.service(5), "Command lines"; systemd.exec(5),
# EnvironmentFile=): `$NAME` as a word of its own becomes the words of the value, split at blanks
# with quotes kept together and then removed; `${NAME}` within a word becomes the value as it is.
# A variable that systemd itself gives a service is not known here, and counts as not set.
IFS= read -r -d '' sshd_command <<'PY'
import json
import re
import sys

root = sys.argv[1]
NEWLINE, BLANK = "\n\r", " \t\n\r"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def assignments(text):
    """The variables a file of EnvironmentFile= sets, read as systemd reads one."""
    found, state, key, value, blank = {}, "pre-key", "", "", None

    def push(chomp):
        if NAME.fullmatch(key.rstrip(BLANK)):
            found[key.rstrip(BLANK)] = value[:blank] if chomp and blank is not None else value

    for c in text:
        if state == "pre-key":
            if c in "#;":
                state = "comment"
            elif c not in BLANK:
                state, key = "key", c
        elif state == "key":
            if c in NEWLINE:
                state = "pre-key"
            elif c == "=":
                state, value, blank = "pre-value", "", None
            else:
                key += c
        elif state == "pre-value":
            if c in NEWLINE:
                push(False)
                state = "pre-key"
            elif c in "'\"":
                state = "single" if c == "'" else "double"
            elif c == "\\":
                state = "escape"
            elif c not in BLANK:
                state, value = "value", value + c
        elif state == "value":
            if c in NEWLINE:
                push(True)
                state = "pre-key"
            elif c == "\\":
                state, blank = "escape", None
            else:
                if c not in BLANK:
                    blank = None
                elif blank is None:
                    blank = len(value)
                value += c
        elif state == "escape":
            state = "value"
            if c not in NEWLINE:
                value += c
        elif state == "single":
            if c == "'":
                state = "pre-value"
            else:
                value += c
        elif state == "double":
            if c == '"':
                state = "pre-value"
            elif c == "\\":
                state = "double-escape"
            else:
                value += c
        elif state == "double-escape":
            state = "double"
            if c in '"\\`$':
                value += c
            elif c != "\n":
                value += "\\" + c
        elif state == "comment":
            if c == "\\":
                state = "comment-escape"
            elif c in NEWLINE:
                state = "pre-key"
        else:
            state = "pre-key" if c in NEWLINE else "comment"
    if state not in ("pre-key", "key", "comment", "comment-escape"):
        push(state == "value")
    return found


def words(value):
    """The words of a value: split at blanks, with a quoted part and the character after a backslash kept."""
    found, word, quote, escaped = [], None, "", False
    for c in value:
        if escaped:
            word, escaped = word + c, False
        elif c == "\\":
            word, escaped = word or "", True
        elif quote:
            if c == quote:
                quote = ""
            else:
                word += c
        elif c in "'\"":
            word, quote = word or "", c
        elif c not in BLANK:
            word = (word or "") + c
        elif word is not None:
            found.append(word)
            word = None
    return found if word is None else [*found, word]


(command,), settings, files = (json.loads(line)["data"] for line in sys.argv[2].splitlines() if line.strip())
environment = dict(setting.split("=", 1) for setting in settings)
for path, optional in files:
    try:
        with open(root + path, encoding="utf-8") as file:
            environment.update(assignments(file.read()))
    except FileNotFoundError:
        if not optional:
            raise
arguments = []
for word in command[1]:
    if word.startswith("$") and word[1:2] not in ("{", "$"):
        arguments += words(environment.get(word[1:], ""))
    else:
        arguments.append(
            re.sub(
                r"\$(?:\$|\{([^}:]*)\})",
                lambda found: "$" if found[1] is None else environment.get(found[1], ""),
                word,
            )
        )
if any("\n" in argument for argument in arguments):
    sys.exit(1)
sys.stdout.write("".join("=" + argument + "\n" for argument in arguments))
PY

sshd_arguments() {   # the arguments systemd starts sshd with, in `arguments`: the first is sshd itself
  # Instance Connect gives sshd its command for a user's keys on sshd's command line, in the
  # unit systemd starts it from, and sshd keeps an option of its command line before any file's.
  # So sshd is asked for its settings with the arguments systemd gives it: they are then those of
  # the sshd that runs, cloud-init's file of this boot included.
  arguments=()
  # sshd answers a connection only once its unit has started, and reads its settings only where
  # its unit's runtime folder exists. A start of a unit that runs changes nothing.
  bounded 30 systemctl start ssh.service >/dev/null || return 1
  answer 30 busctl --json=short get-property org.freedesktop.systemd1 \
    /org/freedesktop/systemd1/unit/ssh_2eservice org.freedesktop.systemd1.Service \
    ExecStart Environment EnvironmentFiles || return 1
  # Held to a time as well: it reads files of the instance.
  answer 30 python3 -c "$sshd_command" "$root" "$answered" || return 1
  # With none, the command could not be read.
  [ -n "$answered" ] || return 1
  mapfile -t arguments <<<"$answered"
  arguments=("${arguments[@]#=}")
}

# What reads the files sshd reads, as OpenSSH 9.6 reads them (its servconf.c and misc.c): its
# configuration, the one the last `-f` of its command line names or else /etc/ssh/sshd_config, and
# every file an `Include` in one of them names. A name that is not a path from the root is one
# under /etc/ssh, a name may be a pattern, and one that no file answers to is no error.
# A keyword is read in either case, after blanks or a `=`, and its values through quotes.
#
# It prints `read`, then `match` for each `Match` block, then `keys`, a user and a path for each
# file sshd reads that user's keys from for some connection, as `AuthorizedKeysFile` names it on
# sshd's command line, outside every block, or in a block that is for that user: one whose `User`
# and `Group` are theirs, whatever else it asks of the connection. It fails when a file cannot be
# read, and on a line sshd would refuse.
#
# Its arguments: the root, the two users, each with its home after a `=`, and sshd's arguments.
IFS= read -r -d '' sshd_files <<'PY'
import functools
import os
import re
import subprocess
import sys

BLANK = " \t\r\n"
# A file's bytes are kept as they are, one character for each, and a name goes to the system as
# the same bytes.
root, *given = (os.fsencode(argument).decode("latin-1") for argument in sys.argv[1:])
homes = dict(user.split("=", 1) for user in given[:2])
arguments = given[2:]


def word(text):
    """The next word of a line and what follows it, as sshd's strdelim cuts them: at blanks, at one
    `=`, and through a quote."""
    if text is None:
        return None, None
    cut = re.search(r'[ \t\r\n"=]', text)
    if not cut:
        return text, None
    at = cut.start()
    if text[at] == '"':
        end = text.find('"', at + 1)
        if end < 0:
            return None, None
        return text[:at] + text[at + 1 : end], text[end + 1 :].lstrip(BLANK)
    rest = text[at + 1 :].lstrip(BLANK)
    if text[at] != "=" and rest.startswith("="):
        rest = rest[1:].lstrip(BLANK)
    return text[:at], rest


def said(line):
    """A line's keyword, in lower case, and what follows it; None for a line that sets nothing."""
    keyword, rest = word(line[:1] + line[1:].rstrip(BLANK + "\f"))
    if keyword == "":
        keyword, rest = word(rest)
    if not keyword or keyword.startswith("#"):
        return None
    return keyword.lower(), rest or ""


def values(text):
    """The values a keyword is given, as sshd's argv_split reads them: through quotes of both kinds
    and backslashes, up to a comment. None for a quote that does not end."""
    found, at = [], 0
    while at < len(text):
        if text[at] in " \t":
            at += 1
            continue
        if text[at] == "#":
            break
        value, quote = "", ""
        while at < len(text):
            c, after = text[at], text[at + 1 : at + 2]
            if c == "\\" and after and (after in "'\"\\" or (after == " " and not quote)):
                value, at = value + after, at + 1
            elif not quote and c in " \t":
                break
            elif not quote and c in "'\"":
                quote = c
            elif c == quote:
                quote = ""
            else:
                value += c
            at += 1
        if quote:
            return None
        found.append(value)
    return found


def criteria(text):
    """What a `Match` line asks of a connection, each with its value: nothing, for `all`."""
    found = []
    while True:
        name, text = word(text)
        if not name or name.startswith("#") or name.lower() == "all":
            return tuple(found)
        value, text = word(text)
        found.append((name.lower(), value or ""))


def listed(name, patterns):
    """sshd's match_pattern_list: 1 when a pattern of the list is the name's, -1 when one after a
    `!` is, and 0 when none is."""
    matched = 0
    for pattern in patterns.split(","):
        refused = pattern.startswith("!")
        form = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern[refused:])
        if re.fullmatch(form, name, re.DOTALL):
            if refused:
                return -1
            matched = 1
    return matched


def asked(*command):
    """What a program of the instance prints."""
    command = [argument.encode("latin-1") for argument in command]
    return subprocess.run(command, stdout=subprocess.PIPE, check=True, timeout=20).stdout.decode("latin-1")


@functools.cache
def groups(user):
    return [group for group in asked("id", "--groups", "--name", "--zero", "--", user).split("\0") if group]


def logins(user, block):
    """The logins of a user a block's settings are for: 2 for every one, 1 for some, 0 for none.
    What a block asks of the connection itself, an address or a port, some connection answers."""
    every = 2
    for name, value in block:
        if name == "user":
            if listed(user, value) != 1:
                return 0
        elif name == "group":
            among = [listed(group, value) for group in groups(user)]
            if -1 in among or 1 not in among:
                return 0
        else:
            every = 1
    return every


def from_home(name):
    """A name as sshd's tilde_expand makes it when it reads it: `~` is the home of the user sshd
    runs as, root, and `~user` that user's."""
    if not name.startswith("~"):
        return name
    user, _, path = name[1:].partition("/")
    user = user or "root"
    home = homes[user] if user in homes else asked("getent", "passwd", "--", user).split(":")[5]
    return home + ("" if home.endswith("/") else "/") + path.lstrip("/")


def for_user(name, user):
    """The file a name is for a user, as sshd's expand_authorized_keys makes it: with the user's
    home, name and number where the name asks for them, and from the user's home when it is not a
    path from the root. sshd refuses any other `%`."""

    def asked_for(token):
        if token[1] == "U":
            return asked("id", "--user", "--", user).strip()
        return {"%": "%", "h": homes[user], "u": user}[token[1]]

    path = re.sub("%(.?)", asked_for, name, flags=re.DOTALL)
    return path if path.startswith("/") else homes[user] + "/" + path


# A pattern as OpenSSH's own glob keeps it (openbsd-compat/glob.c, which Ubuntu's sshd is built
# with): a number for each character, these for what stands for more than itself, and 0 at its end.
# A class of characters is kept as its place in the list below, and the first one's is 0: that glob
# takes it for the end of the pattern when it looks for the files, so a pattern with `[:alnum:]`
# names only what answers to it up to the set that holds the class, and nothing longer.
ALL, ONE, SET, NOT, RANGE, CLASS, END = range(0x8000, 0x8007)
PROTECTED = 0x4000
CLASSES = {
    "alnum": "[0-9A-Za-z]",
    "alpha": "[A-Za-z]",
    "blank": "[ \t]",
    "cntrl": "[\0-\x1f\x7f]",
    "digit": "[0-9]",
    "graph": "[!-~]",
    "lower": "[a-z]",
    "print": "[ -~]",
    "punct": "[!-/:-@[-`{-~]",
    "space": "[ \t\n\v\f\r]",
    "upper": "[A-Z]",
    "xdigit": "[0-9A-Fa-f]",
}


def pattern_of(text):
    """A pattern as that glob reads one: a backslash keeps the character after it from standing
    for more than itself, `!` alone turns a set around, and a set that does not end is no set.
    None for a class of characters it does not know, which names no file."""
    quoted, at = [], 0
    while at < len(text):
        c, at = ord(text[at]), at + 1
        if c == ord("\\"):
            if at < len(text):
                c, at = ord(text[at]), at + 1
            c |= PROTECTED
        quoted.append(c)
    quoted.append(0)
    made, at = [], 0
    while quoted[at]:
        c, at = quoted[at], at + 1
        if c == ord("?"):
            made.append(ONE)
        elif c == ord("*"):
            if made[-1:] != [ALL]:
                made.append(ALL)
        elif c != ord("["):
            made.append(c & 0xFF)
        else:
            turned = quoted[at] == ord("!")
            at += turned
            if not quoted[at] or ord("]") not in quoted[at + 1 :]:
                made.append(c)
                at -= turned
                continue
            made += [SET, NOT] if turned else [SET]
            c, at = quoted[at], at + 1
            while True:
                if c == ord("[") and quoted[at] == ord(":"):
                    while c == ord("[") and quoted[at] == ord(":"):
                        colon = quoted.index(ord(":"), at + 1) if ord(":") in quoted[at + 1 :] else None
                        if colon is None or quoted[colon + 1] != ord("]"):
                            break
                        name = "".join(map(chr, quoted[at + 1 : colon]))
                        if name not in CLASSES:
                            return None
                        made += [CLASS, list(CLASSES).index(name)]
                        c, at = quoted[colon + 2], colon + 3
                    if c == ord("]"):
                        break
                made.append(c & 0xFF)
                if quoted[at] == ord("-") and quoted[at + 1] != ord("]"):
                    made += [RANGE, quoted[at + 1] & 0xFF]
                    at += 2
                c, at = quoted[at], at + 1
                if c == ord("]"):
                    break
            made.append(END)
    return [*made, 0]


def answers_to(name, pattern, at, end):
    """Whether a name of a folder answers to the part of a pattern that is for it, from `at` up to
    `end`. A set is read to its own end, wherever the part ends."""
    name = [*map(ord, name), 0]
    of = 0
    again = None
    while True:
        while at < end:
            c, at = pattern[at], at + 1
            if c == ALL:
                if at == end:
                    return True
                if not name[of]:
                    return False
                again = (at - 1, of + 1)
                continue
            k, of = name[of], of + 1
            if not k:
                break
            if c == SET:
                turned = pattern[at] == NOT
                at += turned
                among = False
                while pattern[at] != END:
                    c, at = pattern[at], at + 1
                    if c == CLASS:
                        among |= bool(re.fullmatch(list(CLASSES.values())[pattern[at]], chr(k)))
                        at += 1
                    if pattern[at] == RANGE:
                        among |= c <= k <= pattern[at + 1]
                        at += 2
                    else:
                        among |= c == k
                at += 1
                if among == turned:
                    break
            elif c not in (ONE, k):
                break
        else:
            if not name[of]:
                return True
        if again is None:
            return False
        at, of = again


def named(path, pattern, at=0):
    """The files a pattern names from a path, as that glob finds them, from `at` in the pattern: a
    name that begins with a `.` answers only to a pattern that begins with one."""
    while pattern[at]:
        end = at
        while pattern[end] not in (0, ord("/")):
            end += 1
        if any(c >= ALL for c in pattern[at:end]):
            try:
                names = [".", "..", *(name.decode("latin-1") for name in os.listdir((path or ".").encode("latin-1")))]
            except OSError:
                return []
            return [
                found
                for name in names
                if (not name.startswith(".") or pattern[at] == ord(".")) and answers_to(name, pattern, at, end)
                for found in named(path + name, pattern, end)
            ]
        path, at = path + "".join(map(chr, pattern[at:end])), end
        while pattern[at] == ord("/"):
            path, at = path + "/", at + 1
    return [path] if os.path.lexists(path.encode("latin-1")) else []


def from_root(path):
    """A path sshd is given, from the root: one that is not is from the folder sshd starts in,
    and systemd starts a service in the root."""
    return ("" if path.startswith("/") else "/") + path


found, files = ["read"], []


def read(path, outer, depth):
    """One file sshd reads, and each file it includes. `outer` is the block the file is included
    in: None outside every block, or else what the block asks."""
    if depth > 16:
        sys.exit(1)
    try:
        with open(path.encode("latin-1"), "rb") as file:
            text = file.read().decode("latin-1")
    except IsADirectoryError:
        text = ""
    # As sshd keeps a file: each line without the blanks before it, and cut at a NUL, which takes
    # the end of the line with it.
    text = "".join(line.lstrip(" \t\r").split("\0")[0] for line in re.findall(r"[^\n]*\n?", text))
    block = outer
    for line in text.split("\n"):
        keyword, rest = said(line) or ("", "")
        if keyword == "match":
            found.append("match")
            # A block of an included file holds only where the block it is included in does.
            block = (outer or ()) + criteria(rest)
        if keyword not in ("include", "authorizedkeysfile"):
            continue
        names = values(rest)
        # sshd refuses a quote that does not end, an empty name, and an `Include` of nothing.
        if names is None or "" in names or not names and keyword == "include":
            sys.exit(1)
        if keyword == "authorizedkeysfile":
            # With no name, the line sets nothing, and a later one may.
            if names:
                files.append((block, [from_home(name) for name in names]))
            continue
        for name in names:
            # A name that is not a path is one under sshd's folder; one that begins with `~` is
            # read as it is written, from the folder sshd starts in.
            pattern = name if name[0] in "/~" else "/etc/ssh/" + name
            try:
                pattern = pattern_of(from_root(pattern))
            except IndexError:
                # A set whose only `]` is a class's: that glob reads on past the end of the
                # pattern, and what sshd then reads is not known.
                sys.exit(1)
            for included in sorted(named(root, pattern)) if pattern else []:
                read(included, block, depth + 1)


# sshd's command line, as its getopt reads it: the last `-f` names its configuration, and each
# `-o` is a line it reads before any file.
config, at = "/etc/ssh/sshd_config", 0
while at < len(arguments) and arguments[at].startswith("-") and arguments[at] not in ("-", "--"):
    option, at = arguments[at], at + 1
    for place, letter in enumerate(option[1:], 2):
        # An option of sshd that takes a value: the rest of the word, or the next word.
        if letter in "CEbcfghkopu":
            value = option[place:]
            if not value:
                value, at = arguments[at], at + 1
            if letter == "f":
                config = value
            if letter == "o" and (said(value) or ("",))[0] == "authorizedkeysfile":
                names = values(said(value)[1])
                if names is None or "" in names:
                    sys.exit(1)
                if names:
                    files.append((None, [from_home(name) for name in names]))
            break
read(root + from_root(config), None, 0)

# The files sshd reads a user's keys from. Of the settings sshd reads for a connection, the first
# is the one kept: outside every block that is the first of all, and a block's is kept over it.
for user in homes:
    outside, blocks, seen = [names for block, names in files if block is None][:1], [], set()
    for block, names in files:
        if block is None or block in seen or not logins(user, block):
            continue
        seen.add(block)
        blocks.append(names)
        if logins(user, block) == 2:
            # For every login of the user: sshd keeps for none of them a setting it reads later,
            # or the one outside every block.
            outside = []
            break
    # sshd reads no file for `none`.
    found += [
        f"keys {user} {for_user(name, user)}"
        for names in outside + blocks
        for name in names
        if name.lower() != "none"
    ]
sys.stdout.buffer.write("\n".join(found).encode("latin-1") + b"\n")
PY

sshd_read() {   # what the files sshd reads hold, as the program above prints it, in `files`
  # Without sshd's command line, its configuration is not known. Held to a time: it reads files
  # of the instance.
  files=""
  [ "${#arguments[@]}" -gt 0 ] || return 1
  answer 30 python3 -c "$sshd_files" "$root" "root=${home[root]}" "ubuntu=${home[ubuntu]}" \
    "${arguments[@]:1}" || return 1
  files="$answered"
}

sshd_settings() {   # the settings of the sshd that runs, as `sshd -T` prints them, in `settings`
  # As sshd gives them to no connection in particular: what a `Match` block sets for some
  # connections only is not among them, and a `Match` block fails a check of its own. sshd is
  # asked from the root, where systemd starts it: a name on its command line may be one from there.
  settings=""
  [ "${#arguments[@]}" -gt 0 ] || return 1
  answer 30 env --chdir="$root/" sshd -T "${arguments[@]:1}" || return 1
  settings="$answered"
}

setting() {   # setting <keyword>: each value sshd gives the keyword, one on a line
  sed -n "s/^$1 //p" <<<"$settings"
}

sshd_setting() {   # sshd_setting <keyword> <value>: exactly that value
  local words
  # With one space between its words.
  read -r -a words <<<"$(setting "$1")"
  [ "${words[*]}" = "$2" ]
}

sshd_runs_as_an_account() {   # the account sshd runs the command as, for each of the two users, is one of the instance
  # sshd looks the account up by its name when a user logs in, and runs nothing when there is
  # none: the user is then asked for no key of Instance Connect's. In the name, `%u` is the user
  # who logs in and `%%` a `%`, and sshd refuses any other `%` (percent_expand of its misc.c).
  local user text account
  for user in "${users[@]}"; do
    text="$(setting authorizedkeyscommanduser)" account=""
    while [ -n "$text" ]; do
      case "$text" in
        %%*) account+="%" text="${text:2}" ;;
        %u*) account+="$user" text="${text:2}" ;;
        %*) return 1 ;;
        *) account+="${text:0:1}" text="${text:1}" ;;
      esac
    done
    [ -n "$account" ] || return 1
    answer 30 getent passwd -- "$account" || return 1
    # The account of that name: getent also answers to an account's number, and sshd does not.
    [ "${answered%%:*}" = "$account" ] || return 1
  done
}

sshd_authorized_keys_command() {   # sshd runs Instance Connect's program, with its two arguments, and the program is there
  # sshd keeps the command as it is written, and `sshd -T` prints it so. When a user logs in, sshd
  # cuts it into arguments (argv_split of OpenSSH's misc.c): at blanks, through quotes of both
  # kinds, which it removes, and with a backslash before a quote, a backslash or, outside quotes,
  # a space. The arguments it makes are what is compared, so quotes around one change nothing.
  local text c next word quote
  local -i at=0
  local -a made=()
  text="$(setting authorizedkeyscommand)"
  while [ "$at" -lt "${#text}" ]; do
    c="${text:at:1}"
    if [ "$c" = " " ] || [ "$c" = $'\t' ]; then
      at+=1
      continue
    fi
    word="" quote=""
    while [ "$at" -lt "${#text}" ]; do
      c="${text:at:1}" next="${text:at+1:1}"
      if [ "$c" = "\\" ]; then
        if [ "$next" = "'" ] || [ "$next" = '"' ] || [ "$next" = "\\" ] ||
          { [ -z "$quote" ] && [ "$next" = " " ]; }; then
          at+=1
          word+="$next"
        else
          word+="$c"
        fi
      elif [ -z "$quote" ] && { [ "$c" = " " ] || [ "$c" = $'\t' ]; }; then
        break
      elif [ -z "$quote" ] && { [ "$c" = "'" ] || [ "$c" = '"' ]; }; then
        quote="$c"
      elif [ "$c" = "$quote" ]; then
        quote=""
      else
        word+="$c"
      fi
      at+=1
    done
    # sshd runs nothing for a quote that does not end.
    [ -z "$quote" ] || return 1
    made+=("$word")
  done
  [ "${#made[@]}" -eq "${#eic_command[@]}" ] || return 1
  for at in "${!made[@]}"; do
    [ "${made[at]}" = "${eic_command[at]}" ] || return 1
  done
  # And sshd can run it. It looks for the program before it runs it, and runs nothing when it is
  # not there (subprocess of OpenSSH's misc.c): the program is a file, and one that can be run.
  [ -f "$root${eic_command[0]}" ] && [ -x "$root${eic_command[0]}" ] || return 1
  # A command it has no account to run as is one it does not ask either.
  sshd_runs_as_an_account
}

sshd_no_match_block() {   # no file sshd reads holds a `Match` block
  # With nothing read of them, this check cannot say.
  grep --quiet --line-regexp --fixed-strings read <<<"$files" || return 1
  ! grep --quiet --line-regexp --fixed-strings match <<<"$files"
}

# --- What the image must not hold: an SSH host key, an authorized key, an inference key.

host_key_ed25519() {   # the key the enrolment prints: sshd presents it, it is an ed25519 key, and its public half is its own
  local key=/etc/ssh/ssh_host_ed25519_key
  local -a made=() held=()
  setting hostkey | grep --quiet --line-regexp --fixed-strings "$key" || return 1
  # The public half, made again from the private one: its type, then the key.
  answer 30 ssh-keygen -y -f "$root$key" || return 1
  read -r -a made <<<"$answered"
  answer 30 cat "$root$key.pub" || return 1
  read -r -a held <<<"$answered"
  [ "${made[0]-}" = ssh-ed25519 ] && [ -n "${made[1]-}" ] &&
    [ "${held[0]-} ${held[1]-}" = "${made[0]} ${made[1]}" ]
}

host_keys_after_boot() {   # each host key was written later than the second the instance booted in
  local boot key file written
  local -a files=()
  answer 30 awk '$1 == "btime" { print $2 }' "$root/proc/stat" || return 1
  boot="$answered"
  [[ "$boot" =~ ^[0-9]+$ ]] || return 1
  # The keys sshd presents, wherever its settings put them, each with its public half. With none
  # named, sshd's settings could not be read, and this check cannot say.
  while IFS= read -r key; do
    files+=("$root$key" "$root$key.pub")
  done < <(setting hostkey)
  [ "${#files[@]}" -gt 0 ] || return 1
  # And every file under the names cloud-init makes host keys at, whether sshd presents it or not.
  for file in "${files[@]}" "$root"/etc/ssh/ssh_host_*; do
    [ -e "$file" ] || continue
    # Of the file a link leads to: a link made at this boot can lead to a key of the image.
    written="$(stat --dereference --format=%Y "$file")" || return 1
    [ "$written" -gt "$boot" ] || return 1
  done
}

no_authorized_key() {   # a file of authorized keys may be there, as cloud-init leaves one: it holds no key
  local user name file
  local -a held
  # The files sshd reads a user's keys from come from the files sshd reads: sshd itself prints
  # their names with nothing between two but a space, which a name may hold. With nothing read of
  # those files, this check cannot say.
  grep --quiet --line-regexp --fixed-strings read <<<"$files" || return 1
  for user in "${users[@]}"; do
    # Without the user's home, this check cannot say.
    [ -n "${home[$user]}" ] || return 1
    # The usual files, whatever sshd reads, and the files sshd reads that user's keys from.
    held=("$root${home[$user]}"/.ssh/authorized_keys*)
    while IFS= read -r name; do
      [[ "$name" == "keys $user "* ]] || continue
      held+=("$root${name#"keys $user "}")
    done <<<"$files"
    for file in "${held[@]}"; do
      [ -e "$file" ] || [ -L "$file" ] || continue
      # grep ends with 1 when every line is empty or a comment, and not when the file cannot be
      # read or gives nothing to read in grep's time.
      bounded 30 grep --quiet --invert-match --extended-regexp '^[[:space:]]*(#|$)' "$file"
      [ "$?" -eq 1 ] || return 1
    done
  done
}

no_inference_key() {   # the key file of the rhi CLI, where rhi_cli.store keeps it
  local user file
  for user in "${users[@]}"; do
    [ -n "${home[$user]}" ] || return 1
    file="$root${home[$user]}/.config/rhi/key"
    [ ! -e "$file" ] && [ ! -L "$file" ] || return 1
  done
}

# --- The harnesses.

harness() {   # harness <command> <its name in versions.toml>: as a student starts it, it prints its pin
  local version word found=1
  local -a words=()
  version="$(pin harnesses "$2")" || return 1
  # In a login shell of ubuntu, as a student's own. A harness that does not end has failed,
  # whatever it printed, and it is waited for no longer because a program it started goes on.
  answer 60 runuser --login --command="$1 --version" ubuntu || return 1
  # Whatever it prints around it, it prints its pin and no other version: every word that begins
  # as a version does is the pin and nothing more, and there is one.
  read -r -d '' -a words <<<"$answered"
  for word in "${words[@]}"; do
    [[ "$word" =~ ^[vV]?[0-9]+\.[0-9] ]] || continue
    [ "$word" = "$version" ] || return 1
    found=0
  done
  return "$found"
}

# --- Every check, one line each.

failed=0

# sshd's command line, its settings and what the files it reads hold, each read once. When one
# cannot be read, it is kept empty, and each check that needs it fails.
arguments=()
settings=""
files=""
user_homes
sshd_arguments || arguments=()
sshd_settings || settings=""
sshd_read || files=""

check() {   # check <name> <command>...: the check's line. Nothing the command prints is printed.
  local name="$1"
  shift
  # In a shell of its own, so that a check that cannot go on ends itself only.
  if ("$@") </dev/null >/dev/null 2>&1; then
    echo "$name passed"
  else
    echo "$name failed"
    failed=1
  fi
}

check agent-active agent_active
check agent-version agent_version
check docker-daemon docker_daemon
check instance-connect-installed instance_connect_installed
check sshd-authorized-keys-command sshd_authorized_keys_command
check sshd-authentication-methods sshd_setting authenticationmethods publickey
check sshd-password-authentication sshd_setting passwordauthentication no
check sshd-kbd-interactive-authentication sshd_setting kbdinteractiveauthentication no
check sshd-no-match-block sshd_no_match_block
check host-key-ed25519 host_key_ed25519
check host-keys-after-boot host_keys_after_boot
check no-authorized-key no_authorized_key
check no-inference-key no_inference_key
check harness-claude harness claude claude_code
check harness-codex harness codex codex
check harness-opencode harness opencode opencode
check harness-pi harness pi pi

exit "$failed"
