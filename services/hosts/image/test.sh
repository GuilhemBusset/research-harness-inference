#!/bin/bash
# The test a new image of the agent hosts must pass before a host starts from it
# (docs/design/agent-hosts.md, "One image, baked"): what install.sh cannot be shown to have left
# without systemd, snapd, cloud-init and Instance Connect, checked on an instance started from the
# new image.
#
# The image's test unpacks the archive the build used and runs this script as root from there,
# with no argument. It prints one line for each check, the check's name and `passed` or `failed`,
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
# authorized keys is looked for wherever a file sshd reads names one, in a `Match` block or not:
# a key in it is one sshd reads for some connection.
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

# The two users of a host, root and the one a student logs in as, with their homes.
users=(root ubuntu)
declare -A home=([root]=/root [ubuntu]=/home/ubuntu)

# What Ubuntu's package of EC2 Instance Connect gives sshd as its command for a user's keys: the
# package's own program, asked for the keys of the user who logs in (%u) and for the fingerprint
# of the key they offer (%f).
eic_command="/usr/share/ec2-instance-connect/eic_run_authorized_keys %u %f"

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

# What reads the files sshd reads: its configuration, the one the last `-f` of its command line
# names or else /etc/ssh/sshd_config, and every file an `Include` in one of them names, as sshd
# finds them: a name that is not a path from the root is one under /etc/ssh, a name may be a
# pattern, and one that no file answers to is no error. A keyword is read as sshd reads one: in
# either case, after blanks or a `=`, and through quotes. It prints `read`, then `match` for each
# `Match` block, and `keys` with each name an `AuthorizedKeysFile` gives, in a `Match` block or
# not. It fails when a file cannot be read, and when an `Include` or an `AuthorizedKeysFile` is
# written in a way this script does not follow, with a quote, a backslash or, for a file to
# include, a `~`.
IFS= read -r -d '' sshd_files <<'PY'
import glob
import re
import sys

root, arguments = sys.argv[1], sys.argv[2:]
config, at = "/etc/ssh/sshd_config", 0
while at < len(arguments) and arguments[at].startswith("-") and arguments[at] not in ("-", "--"):
    word, at = arguments[at], at + 1
    for place, letter in enumerate(word[1:], 2):
        # An option of sshd that takes a value: the rest of the word, or the next word.
        if letter in "CEbcfghkopu":
            value = word[place:]
            if not value:
                value, at = arguments[at], at + 1
            if letter == "f":
                config = value
            break
if not config.startswith("/"):
    sys.exit(1)
pending, read, found = [root + config], set(), ["read"]
while pending:
    path = pending.pop()
    if path in read:
        continue
    read.add(path)
    with open(path, encoding="latin-1") as file:
        lines = file.read().split("\n")
    for line in lines:
        said = re.match(r"[\s=]*([a-z]+)(?:[\s=]+|$)(.*)", line.replace('"', ""), re.IGNORECASE)
        keyword = said[1].lower() if said else ""
        if keyword == "match":
            found.append("match")
        if keyword not in ("include", "authorizedkeysfile"):
            continue
        if re.search(r"""["'\\]""", line):
            sys.exit(1)
        for name in said[2].split():
            if name.startswith("#"):
                break
            if keyword == "authorizedkeysfile":
                found.append("keys " + name)
            elif name.startswith("~"):
                sys.exit(1)
            else:
                pending += glob.glob(glob.escape(root) + (name if name.startswith("/") else "/etc/ssh/" + name))
sys.stdout.write("\n".join(found) + "\n")
PY

sshd_read() {   # what the files sshd reads hold, as the program above prints it, in `files`
  # Without sshd's command line, its configuration is not known. Held to a time: it reads files
  # of the instance.
  files=""
  [ "${#arguments[@]}" -gt 0 ] || return 1
  answer 30 python3 -c "$sshd_files" "$root" "${arguments[@]:1}" || return 1
  files="$answered"
}

sshd_settings() {   # the settings of the sshd that runs, as `sshd -T` prints them, in `settings`
  # As sshd gives them to no connection in particular: what a `Match` block sets is not among
  # them, and a `Match` block fails a check of its own.
  settings=""
  [ "${#arguments[@]}" -gt 0 ] || return 1
  answer 30 sshd -T "${arguments[@]:1}" || return 1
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

keys_file() {   # keys_file <user> <name>: the file a name of sshd's AuthorizedKeysFile is for that user
  local name="$2" path=""
  while [ -n "$name" ]; do
    case "$name" in
      %%*) path+="%" name="${name:2}" ;;
      %h*) path+="${home[$1]}" name="${name:2}" ;;
      %u*) path+="$1" name="${name:2}" ;;
      # Another token, the user's number, is one this script does not follow.
      %*) return 1 ;;
      *) path+="${name:0:1}" name="${name:1}" ;;
    esac
  done
  [[ "$path" == /* ]] || path="${home[$1]}/$path"
  printf '%s\n' "$path"
}

no_authorized_key() {   # a file of authorized keys may be there, as cloud-init leaves one: it holds no key
  local user name file
  local -a names held
  # The files sshd reads a user's keys from. With none named, sshd's settings could not be read,
  # and this check cannot say.
  read -r -a names <<<"$(setting authorizedkeysfile)"
  [ "${#names[@]}" -gt 0 ] || return 1
  # And the files it reads them from for some connections only: every name a file sshd reads
  # gives, which a `Match` block may give for some users or addresses. With nothing read of
  # those files, this check cannot say either.
  grep --quiet --line-regexp --fixed-strings read <<<"$files" || return 1
  while IFS= read -r name; do
    names+=("$name")
  done < <(sed -n 's/^keys //p' <<<"$files")
  for user in "${users[@]}"; do
    # The usual files, whatever sshd reads, and the files sshd reads that user's keys from.
    held=("$root${home[$user]}"/.ssh/authorized_keys*)
    for name in "${names[@]}"; do
      [ "$name" != none ] || continue
      file="$(keys_file "$user" "$name")" || return 1
      held+=("$root$file")
    done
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
check sshd-authorized-keys-command sshd_setting authorizedkeyscommand "$eic_command"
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
