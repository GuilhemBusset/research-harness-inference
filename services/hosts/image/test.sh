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
# that cannot be read fails the checks that need it.
#
# RHI_IMAGE_TEST_ROOT is for the tests, which run the script against a temporary root: the files
# of the instance are read under it.

set -u

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
versions="$here/versions.toml"
root="${RHI_IMAGE_TEST_ROOT:-}"

# The two users of a host: root, and the one a student logs in as.
homes=("$root/root" "$root/home/ubuntu")

# What Ubuntu's package of EC2 Instance Connect gives sshd as its command for a user's keys: the
# package's own program, asked for the keys of the user who logs in (%u) and for the fingerprint
# of the key they offer (%f).
eic_command="/usr/share/ec2-instance-connect/eic_run_authorized_keys %u %f"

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
  systemctl is-active --quiet amazon-ssm-agent.service
}

agent_version() {
  local version
  version="$(pin amazon-ssm-agent version)" || return 1
  amazon-ssm-agent -version | grep --quiet --line-regexp --fixed-strings "SSM Agent version: $version"
}

docker_daemon() {   # the daemon answers, with the engine's version: its package's, less the epoch and the revision
  local version answered
  version="$(pin docker.packages docker-ce)" || return 1
  version="${version#*:}"
  version="${version%%-*}"
  # The command fails when the daemon does not answer.
  answered="$(docker version --format '{{.Server.Version}}')" || return 1
  [ "$answered" = "$version" ]
}

# --- Instance Connect, and the settings of the sshd that runs.

instance_connect_installed() {
  [ "$(dpkg-query --show --showformat='${db:Status-Status}' ec2-instance-connect)" = installed ]
}

sshd_settings() {   # the effective settings of the sshd that runs, as `sshd -T` prints them
  # Instance Connect gives sshd its command for a user's keys on sshd's command line, in the
  # unit systemd starts it from, and sshd keeps an option of its command line before any file's.
  # So sshd is asked for its settings with the arguments systemd gives it: they are then those of
  # the sshd that runs, cloud-init's file of this boot included.
  local unit=() arguments=() words=() options word
  # sshd answers a connection only once its unit has started, and reads its settings only where
  # its unit's runtime folder exists. A start of a unit that runs changes nothing.
  systemctl start ssh.service || return 1
  # The command of the unit as systemd holds it, each argument whole: sshd, then what it is given.
  mapfile -d '' -t unit < <(
    busctl --json=short get-property org.freedesktop.systemd1 \
      /org/freedesktop/systemd1/unit/ssh_2eservice org.freedesktop.systemd1.Service ExecStart |
      python3 -c '
import json, sys
[[path, arguments, *status]] = json.load(sys.stdin)["data"]
sys.stdout.write("".join(argument + "\0" for argument in arguments))
'
  )
  [ "${#unit[@]}" -gt 0 ] || return 1
  # systemd puts in the place of $SSHD_OPTS the words of the options /etc/default/ssh sets, a
  # file of shell assignments. Another variable is one this script cannot follow.
  options="$(
    unset SSHD_OPTS
    [ ! -e "$root/etc/default/ssh" ] || . "$root/etc/default/ssh"
    printf '%s' "${SSHD_OPTS-}"
  )" || return 1
  for word in "${unit[@]:1}"; do
    case "$word" in
      '$SSHD_OPTS' | '${SSHD_OPTS}') read -r -a words <<<"$options" && arguments+=("${words[@]}") ;;
      *'$'*) return 1 ;;
      *) arguments+=("$word") ;;
    esac
  done
  sshd -T "${arguments[@]}"
}

setting() {   # setting <keyword>: the value sshd gives it, with one space between its words
  local words
  read -r -a words <<<"$(sed -n "s/^$1 //p" <<<"$settings")"
  printf '%s\n' "${words[*]}"
}

sshd_setting() {   # sshd_setting <keyword> <value>: the keyword has exactly that value
  [ "$(setting "$1")" = "$2" ]
}

# --- What the image must not hold: an SSH host key, an authorized key, an inference key.

host_key_ed25519() {   # the key the enrolment prints, made at this boot
  [ -s "$root/etc/ssh/ssh_host_ed25519_key" ] && [ -s "$root/etc/ssh/ssh_host_ed25519_key.pub" ]
}

host_keys_after_boot() {   # each host key was written later than the second the instance booted in
  local boot key written
  boot="$(awk '$1 == "btime" { print $2 }' "$root/proc/stat")"
  [[ "$boot" =~ ^[0-9]+$ ]] || return 1
  for key in "$root"/etc/ssh/ssh_host_*; do
    [ -e "$key" ] || [ -L "$key" ] || continue
    written="$(stat --format=%Y "$key")" || return 1
    [ "$written" -gt "$boot" ] || return 1
  done
}

no_authorized_key() {   # a file of authorized keys may be there, as cloud-init leaves one: it holds no key
  local home file
  for home in "${homes[@]}"; do
    for file in "$home"/.ssh/authorized_keys*; do
      [ -e "$file" ] || [ -L "$file" ] || continue
      # grep ends with 1 when every line is empty or a comment.
      grep --quiet --invert-match --extended-regexp '^[[:space:]]*(#|$)' "$file"
      [ "$?" -eq 1 ] || return 1
    done
  done
}

no_inference_key() {   # the key file of the rhi CLI, where rhi_cli.store keeps it
  local home
  for home in "${homes[@]}"; do
    [ ! -e "$home/.config/rhi/key" ] && [ ! -L "$home/.config/rhi/key" ] || return 1
  done
}

# --- The harnesses.

harness() {   # harness <command> <its name in versions.toml>: as a student starts it, it prints its pin
  local version printed
  version="$(pin harnesses "$2")" || return 1
  # In a login shell of ubuntu, as a student's own. A harness that does not end has failed.
  printed="$(timeout 60 runuser --login --command="$1 --version" ubuntu)" || return 1
  # The first version it prints, whatever it prints around it.
  [ "$(grep --only-matching --extended-regexp '[0-9]+(\.[0-9]+)+(-[0-9A-Za-z.-]+)?' <<<"$printed" | head -n 1)" = "$version" ]
}

# --- Every check, one line each.

failed=0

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
# Read once. With no settings, each of the four checks fails.
settings="$(sshd_settings </dev/null 2>/dev/null)" || settings=""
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
