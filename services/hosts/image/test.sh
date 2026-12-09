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
# No program of the instance is waited for without end: one that gives no answer is ended, its
# check fails, and the checks after it still run.
#
# RHI_IMAGE_TEST_ROOT and RHI_IMAGE_TEST_WAIT are for the tests, which run the script against a
# temporary root: the files of the instance are read under the first, and the second is the
# seconds a program is waited for, in place of each wait written here.

set -u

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

pins() {   # pins <table>: every `name=version` of a table of versions.toml, as install.sh reads them
  awk -v table="[$1]" '
    /^#/ { next }
    /^\[/ { inside = ($0 == table); next }
    inside && / = "/ { gsub(/"/, ""); print $1 "=" $3; found = 1 }
    END { exit !found }
  ' "$versions"
}

pin() {   # pin <table> <key>: one value of a table of versions.toml; fails when it is not there
  local value
  value="$(pins "$1" | sed -n "s/^$2=//p")"
  [ -n "$value" ] && printf '%s\n' "$value"
}

# --- The Systems Manager agent and the Docker daemon.

agent_active() {
  bounded 30 systemctl is-active --quiet amazon-ssm-agent.service
}

agent_version() {
  local version
  version="$(pin amazon-ssm-agent version)" || return 1
  bounded 30 amazon-ssm-agent -version | grep --quiet --line-regexp --fixed-strings "SSM Agent version: $version"
}

docker_daemon() {   # the daemon answers, with the engine's version: its package's, less the epoch and the revision
  local version answered
  version="$(pin docker.packages docker-ce)" || return 1
  version="${version#*:}"
  version="${version%%-*}"
  # The command fails when the daemon refuses, and is ended when the daemon gives no answer at all.
  answered="$(bounded 30 docker version --format '{{.Server.Version}}')" || return 1
  [ "$answered" = "$version" ]
}

# --- Instance Connect, and the settings of the sshd that runs.

instance_connect_installed() {
  [ "$(bounded 30 dpkg-query --show --showformat='${db:Status-Status}' ec2-instance-connect)" = installed ]
}

# The command systemd starts sshd with, each argument ended by a NUL. It reads three properties of
# sshd's unit as busctl prints them, one JSON value on a line: the unit's command, each argument
# whole, the unit's own variables, and the files it reads more from. It puts the variables in as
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


(command,), settings, files = (json.loads(line)["data"] for line in sys.stdin if line.strip())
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
sys.stdout.write("".join(argument + "\0" for argument in arguments))
PY

sshd_settings() {   # sshd_settings [<user>]: the effective settings of the sshd that runs, as `sshd -T` prints them
  # Instance Connect gives sshd its command for a user's keys on sshd's command line, in the
  # unit systemd starts it from, and sshd keeps an option of its command line before any file's.
  # So sshd is asked for its settings with the arguments systemd gives it: they are then those of
  # the sshd that runs, cloud-init's file of this boot included. With a user, they are the
  # settings of a login of that user: a `Match` block for that user or one of its groups counts.
  local arguments=()
  # sshd answers a connection only once its unit has started, and reads its settings only where
  # its unit's runtime folder exists. A start of a unit that runs changes nothing.
  bounded 30 systemctl start ssh.service || return 1
  mapfile -d '' -t arguments < <(
    bounded 30 busctl --json=short get-property org.freedesktop.systemd1 \
      /org/freedesktop/systemd1/unit/ssh_2eservice org.freedesktop.systemd1.Service \
      ExecStart Environment EnvironmentFiles |
      python3 -c "$sshd_command" "$root"
  )
  # The first is sshd itself. With none, the command could not be read.
  [ "${#arguments[@]}" -gt 0 ] || return 1
  bounded 30 sshd -T ${1:+-C "user=$1"} "${arguments[@]:1}"
}

setting() {   # setting <user or nothing> <keyword>: each value sshd gives the keyword, one on a line
  sed -n "s/^$2 //p" <<<"${settings[login:$1]}"
}

sshd_setting() {   # sshd_setting <keyword> <value>: exactly that value, for a login of no one named and of each user
  local login words
  for login in "" "${users[@]}"; do
    # With one space between its words.
    read -r -a words <<<"$(setting "$login" "$1")"
    [ "${words[*]}" = "$2" ] || return 1
  done
}

# --- What the image must not hold: an SSH host key, an authorized key, an inference key.

host_key_ed25519() {   # the key the enrolment prints: sshd presents it, it is an ed25519 key, and its public half is its own
  local key=/etc/ssh/ssh_host_ed25519_key derived
  local -a made=() held=()
  setting "" hostkey | grep --quiet --line-regexp --fixed-strings "$key" || return 1
  # The public half, made again from the private one: its type, then the key.
  derived="$(ssh-keygen -y -f "$root$key")" || return 1
  read -r -a made <<<"$derived"
  read -r -a held <"$root$key.pub"
  [ "${made[0]-}" = ssh-ed25519 ] && [ -n "${made[1]-}" ] &&
    [ "${held[0]-} ${held[1]-}" = "${made[0]} ${made[1]}" ]
}

host_keys_after_boot() {   # each host key was written later than the second the instance booted in
  local boot key file written
  local -a files=()
  boot="$(awk '$1 == "btime" { print $2 }' "$root/proc/stat")"
  [[ "$boot" =~ ^[0-9]+$ ]] || return 1
  # The keys sshd presents, wherever its settings put them, each with its public half. With none
  # named, sshd's settings could not be read, and this check cannot say.
  while IFS= read -r key; do
    files+=("$root$key" "$root$key.pub")
  done < <(setting "" hostkey)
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
  local -a names files
  for user in "${users[@]}"; do
    # The files sshd reads that user's keys from, and the usual ones whatever sshd reads.
    files=("$root${home[$user]}"/.ssh/authorized_keys*)
    read -r -a names <<<"$(setting "$user" authorizedkeysfile)"
    [ "${#names[@]}" -gt 0 ] || return 1
    for name in "${names[@]}"; do
      [ "$name" != none ] || continue
      file="$(keys_file "$user" "$name")" || return 1
      files+=("$root$file")
    done
    for file in "${files[@]}"; do
      [ -e "$file" ] || [ -L "$file" ] || continue
      # grep ends with 1 when every line is empty or a comment.
      grep --quiet --invert-match --extended-regexp '^[[:space:]]*(#|$)' "$file"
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
  local version printed word found=1
  local -a words=()
  version="$(pin harnesses "$2")" || return 1
  # In a login shell of ubuntu, as a student's own. A harness that does not end has failed.
  printed="$(bounded 60 runuser --login --command="$1 --version" ubuntu)" || return 1
  # Whatever it prints around it, it prints its pin and no other version: every word that begins
  # as a version does is the pin and nothing more, and there is one.
  read -r -d '' -a words <<<"$printed"
  for word in "${words[@]}"; do
    [[ "$word" =~ ^[vV]?[0-9]+\.[0-9] ]] || continue
    [ "$word" = "$version" ] || return 1
    found=0
  done
  return "$found"
}

# --- Every check, one line each.

failed=0

# sshd's settings, read once: for a login of no one named, and of each user. With none, each check
# that needs them fails.
declare -A settings=()
for login in "" "${users[@]}"; do
  settings["login:$login"]="$(sshd_settings ${login:+"$login"} </dev/null 2>/dev/null)" || settings["login:$login"]=""
done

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
check host-key-ed25519 host_key_ed25519
check host-keys-after-boot host_keys_after_boot
check no-authorized-key no_authorized_key
check no-inference-key no_inference_key
check harness-claude harness claude claude_code
check harness-codex harness codex codex
check harness-opencode harness opencode opencode
check harness-pi harness pi pi

exit "$failed"
