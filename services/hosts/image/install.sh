#!/bin/bash
# What a build of the agent hosts' image installs (docs/design/agent-hosts.md, "One image, baked"
# and "What happens on a host"): everything a host needs, so that nothing is installed at its boot.
#
# A build unpacks one archive, the files of this folder with the CLI's package folder client/
# beside them, and runs this script as root from there. It runs on Ubuntu for x86-64, on the
# image Ubuntu publishes for EC2 or, for the container test, on the image `ubuntu` of Docker Hub.
#
# Every version comes from versions.toml beside this script, and this script names none:
# - the packages of Ubuntu's archive, from that archive as it was at the moment versions.toml
#   names. apt reads Ubuntu's snapshot of that moment in place of the archive, for this build
#   only: the settings are a file of the build, and a host reads Ubuntu's archive as it is. apt
#   knows where the snapshots of Ubuntu's own mirrors are, the regional ones of EC2 among them;
# - Docker's packages, the GitHub CLI, uv, Node.js and the Systems Manager agent, each as the
#   file its project publishes for that version; what such a package needs of Ubuntu's archive
#   comes from the snapshot;
# - the four harnesses, from npm at their versions, on that Node.js;
# - the rhi CLI, from client/ of the archive, with the libraries of requirements.txt, each
#   checked against its hashes. Nothing of this project comes from the network;
# - rhi-host-enrol, the script rhi_host_enrol.py beside this one, as a command that runs it on
#   the CLI's interpreter. The enrolment command runs it on a host; a build does not;
# - rhi-host-expiry, the program rhi_host_expiry.py and its unit rhi-host-expiry.service, which
#   powers a host off eight hours and five minutes after its launch. The unit is enabled, so that
#   it starts at every boot of a host, and it is not started here;
# - the login script rhi-host-login.sh, as /etc/profile.d/rhi-host-login.sh, which every login
#   shell sources, and one line at the end of /etc/bash.bashrc that sources it in an interactive
#   bash that is not a login shell. A second run of this script does not add the line again.
#
# The agent: Ubuntu's image carries it as a snap, which snapd replaces by itself whenever its
# publisher releases another. The script removes that snap and installs AWS's package of the
# pinned version, which no source on a host updates. It stops when snapd does not say which
# snaps are installed.
#
# It ends by removing the SSH host keys of the machine it ran on: a host makes its own at its
# first boot. It writes no authorized key, and no settings of the rhi CLI or of a harness for
# any user.
#
# The first step that fails ends the script with a failure.

set -euo pipefail
# A failure inside `$(...)` ends the script too.
shopt -s inherit_errexit

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
versions="$here/versions.toml"

fail() {
  echo "install.sh: $1" >&2
  exit 1
}

pins() {   # pins <table>: every `name=version` of a table of versions.toml; fails when it has none
  awk -v table="[$1]" '
    /^#/ { next }
    /^\[/ { inside = ($0 == table); next }
    inside && / = "/ { gsub(/"/, ""); print $1 "=" $3; found = 1 }
    END { exit !found }
  ' "$versions" || fail "versions.toml has no table $1"
}

pin() {   # pin <table> <key>: one value of a table of versions.toml; fails when it is not there
  local value
  value="$(pins "$1" | sed -n "s/^$2=//p")"
  [ -n "$value" ] || fail "versions.toml names no $2 in $1"
  printf '%s\n' "$value"
}

fetch() {   # fetch <url> <file>: one published file, or a failure
  curl --fail --silent --show-error --location --retry 5 --connect-timeout 20 --max-time 600 --output "$2" "$1"
}

retry() {   # retry <seconds> <command>: a command that only downloads, given that long, tried again when it fails
  # Ubuntu's snapshot service refuses a request now and then, for some files many times over,
  # and apt gives up on a file after the tries it is set; a download can also stall. Nothing is
  # installed by these commands, so one that is cut short or run again leaves the machine as it
  # was, and apt does not download again a file it has whole.
  local seconds="$1" try
  shift
  for try in 1 2 3; do
    if timeout "$seconds" "$@"; then
      return
    fi
    echo "install.sh: did not finish, try $try: $*" >&2
    sleep "$((try * 10))"
  done
  fail "failed: $*"
}

step() {   # step <what is done>: said in the build's log, with the seconds the script has run
  echo "install.sh: $1, after $SECONDS s" >&2
}

apt_settings() {   # apt_settings [<setting>...]: apt's settings for this build, and those given with them
  # The snapshot; an index that cannot be read is a failure, not a warning; a wait for the lock
  # another apt of the machine may hold at its boot; a longer wait for an answer, because the
  # snapshot service is slow to answer for a file it has not served lately; many tries at a
  # file, a few seconds apart at most, because the service refuses requests in runs, at once,
  # and has refused one file for minutes before sending it; and no question about a settings
  # file the machine has changed, which is kept.
  cat >"$work/apt.conf" <<EOF
APT::Snapshot "$moment";
APT::Update::Error-Mode "any";
DPkg::Lock::Timeout "600";
Acquire::http::Timeout "120";
Acquire::https::Timeout "120";
Acquire::Retries "30";
Acquire::Retries::Delay::Maximum "10";
DPkg::Options { "--force-confdef"; "--force-confold"; };
EOF
  printf '%s\n' "$@" >>"$work/apt.conf"
}

install_packages() {   # install_packages <package=version or package file>...: installed, with what they need
  # What apt must download for them comes from the snapshot. Its service takes a third of a
  # minute over a file it has not served lately, however many others it is asked for meanwhile,
  # and one apt asks a server for one file at a time: left to one apt, the files of a machine
  # that has few of them yet take longer than a build can wait. So they are downloaded here
  # first, by many apts at a time, each asked for two files, which it checks against the
  # snapshot's signed indices. apt then finds them where it keeps the files it downloads, and
  # installs from them.
  local needed="$work/needed" partial=/var/cache/apt/archives/partial
  # A line of --print-uris is a file's address, then its name: the package's name, its version
  # and its architecture.
  apt-get install --print-uris --yes "$@" |
    sed -n "s/^'http[^ ]* \([^_ ]*\)_\([^_ ]*\)_[^_ ]*\.deb .*/\1=\2/p" | sed 's/%3a/:/' >"$needed"
  if [ -s "$needed" ]; then
    (cd "$partial" && retry 900 xargs --arg-file "$needed" --max-procs 24 --max-args 2 apt-get download)
    mv "$partial"/*.deb /var/cache/apt/archives/
  fi
  step "downloaded $(wc -l <"$needed") packages of the snapshot"
  apt-get install --yes "$@"
  step "installed them"
}

package() {   # package <url> <file> <version>: a package file, refused unless it is that version
  local held
  fetch "$1" "$2"
  held="$(dpkg-deb --field "$2" Version)"
  # A package's version may end with the packager's revision, which versions.toml need not name.
  [ "$held" = "$3" ] || [ "${held%-*}" = "$3" ] || fail "$(basename "$2") is version $held, not $3"
}

[ "$(id -u)" -eq 0 ] || fail "run as root"

# Everything this script installs, read before anything is installed.
moment="$(pin ubuntu snapshot)"
ca_certificates="$(pin ubuntu.packages ca-certificates)"
ubuntu_packages="$(pins ubuntu.packages)"
docker_packages="$(pins docker.packages)"
gh="$(pin gh version)"
uv="$(pin uv version)"
agent="$(pin amazon-ssm-agent version)"
node="$(pin node version)"
harnesses="$(pins harnesses)"

# The npm package of each harness, by its name in versions.toml (spikes/harnesses.py).
declare -A npm_package=(
  [claude_code]="@anthropic-ai/claude-code"
  [codex]="@openai/codex"
  [opencode]="opencode-ai"
  [pi]="@earendil-works/pi-coding-agent"
)

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# --- The packages of Ubuntu's archive, as it was at the moment.

export APT_CONFIG="$work/apt.conf"
export DEBIAN_FRONTEND=noninteractive

# The snapshot is served over TLS only. A machine with no certificate authorities yet (the
# container's image has none; Ubuntu's image for EC2 has them) cannot check the server's
# certificate, so it reads the indices and takes ca-certificates without that check. apt still
# checks the signature of the snapshot's indices against Ubuntu's key, which the image holds, and
# each package against those indices, as it does for the archive it reads over plain HTTP: what
# is installed is what Ubuntu signed.
if [ -s /etc/ssl/certs/ca-certificates.crt ]; then
  apt_settings
  retry 900 apt-get update
  step "read the indices of the snapshot"
else
  apt_settings 'Acquire::https::Verify-Peer "false";' 'Acquire::https::Verify-Host "false";'
  retry 900 apt-get update
  step "read the indices of the snapshot"
  install_packages "ca-certificates=$ca_certificates"
  apt_settings
fi

mapfile -t packages <<<"$ubuntu_packages"
install_packages "${packages[@]}"

# --- Docker Engine with its plugins, and the GitHub CLI: each project's own package files.

. /etc/os-release   # VERSION_CODENAME, Ubuntu's name for the release Docker packages for
files=()
while IFS='=' read -r name version; do
  # A file's name holds the version without its epoch.
  file="$work/$name.deb"
  package "https://download.docker.com/linux/ubuntu/dists/$VERSION_CODENAME/pool/stable/amd64/${name}_${version#*:}_amd64.deb" "$file" "$version"
  files+=("$file")
done <<<"$docker_packages"

package "https://github.com/cli/cli/releases/download/v$gh/gh_${gh}_linux_amd64.deb" "$work/gh.deb" "$gh"
files+=("$work/gh.deb")

# What these packages need of Ubuntu's archive comes from the snapshot.
install_packages "${files[@]}"

# --- uv, then Node.js with the harnesses.

fetch "https://github.com/astral-sh/uv/releases/download/$uv/uv-x86_64-unknown-linux-gnu.tar.gz" "$work/uv.tar.gz"
tar --extract --gzip --file "$work/uv.tar.gz" --directory /usr/local/bin --strip-components=1 --no-same-owner

fetch "https://nodejs.org/dist/v$node/node-v$node-linux-x64.tar.gz" "$work/node.tar.gz"
mkdir -p /opt/node
tar --extract --gzip --file "$work/node.tar.gz" --directory /opt/node --strip-components=1 --no-same-owner

specs=()
while IFS='=' read -r name version; do
  specs+=("${npm_package[$name]}@$version")
done <<<"$harnesses"
[ "${#specs[@]}" -eq "${#npm_package[@]}" ] || fail "versions.toml does not name every harness"

# npm is told the two packages whose install scripts the image needs: the ones that put the
# native binary of Claude Code and of OpenCode in place, without which the two commands are
# placeholders. The npm of the pinned Node.js still runs a script it was not told of, and says
# so; a later one is to refuse it. Its home, its cache and its temporary folder are the build's,
# so that what npm and those scripts keep for themselves is not left in root's home.
mkdir "$work/home" "$work/tmp"
PATH="/opt/node/bin:$PATH" HOME="$work/home" TMPDIR="$work/tmp" \
  npm_config_cache="$work/npm" npm_config_update_notifier=false \
  npm install --global --no-audit --no-fund \
  --allow-scripts="${npm_package[claude_code]},${npm_package[opencode]}" "${specs[@]}"
# node, npm and each harness's command, for every user.
ln --symbolic --force /opt/node/bin/* /usr/local/bin/
step "installed uv, Node.js and the harnesses"

# --- The rhi CLI of the archive, in its own environment on Ubuntu's Python.

export UV_CACHE_DIR="$work/uv"
uv venv --python /usr/bin/python3 /opt/rhi
uv pip install --python /opt/rhi/bin/python --require-hashes --no-deps --requirement "$here/requirements.txt"
uv pip install --python /opt/rhi/bin/python --no-deps "$here/client"
ln --symbolic --force /opt/rhi/bin/rhi /usr/local/bin/rhi
step "installed the rhi CLI"

# --- rhi-host-enrol: the script, beside the CLI's environment, and the command that runs it.

# The script imports the CLI's package, so the command runs it on that environment's interpreter.
# Every user can run the command; the enrolment command runs it as the hosts' user.
install --owner root --group root --mode 0644 "$here/rhi_host_enrol.py" /opt/rhi/rhi_host_enrol.py
printf '%s\n' '#!/bin/sh' 'exec /opt/rhi/bin/python /opt/rhi/rhi_host_enrol.py "$@"' >"$work/rhi-host-enrol"
install --owner root --group root --mode 0755 "$work/rhi-host-enrol" /usr/local/bin/rhi-host-enrol

# --- rhi-host-expiry: the program and its unit, enabled and not started.

# The unit runs the program on Ubuntu's Python, at the path it is given here. Enabled, the unit is
# part of every boot of a host. Started here, it would count from the launch of the build's
# instance, so nothing starts it: a host's first boot does.
install --owner root --group root --mode 0644 "$here/rhi_host_expiry.py" /opt/rhi/rhi_host_expiry.py
install --owner root --group root --mode 0644 "$here/rhi-host-expiry.service" /etc/systemd/system/rhi-host-expiry.service
systemctl enable rhi-host-expiry.service

# --- sshd: the image's settings, read before Ubuntu's own and before cloud-init's.

install --owner root --group root --mode 0644 "$here/sshd_config" /etc/ssh/sshd_config.d/00-rhi.conf

# --- The login script: in /etc/profile.d/ for login shells, and from /etc/bash.bashrc for the others.

# An interactive bash that is not a login shell, an editor's terminal over SSH among them, reads
# /etc/bash.bashrc and not /etc/profile.d/. The line is added once, at the end, after the check by
# which Ubuntu's file returns early in a shell that is not interactive.
install --owner root --group root --mode 0644 "$here/rhi-host-login.sh" /etc/profile.d/rhi-host-login.sh
login_line='if [ -r /etc/profile.d/rhi-host-login.sh ]; then . /etc/profile.d/rhi-host-login.sh; fi'
if ! grep --quiet --line-regexp --fixed-strings -- "$login_line" /etc/bash.bashrc; then
  # A last line with no line end is ended first, so that the line stands on its own.
  if [[ -s /etc/bash.bashrc && -n "$(tail --bytes=1 /etc/bash.bashrc)" ]]; then
    printf '\n' >>/etc/bash.bashrc
  fi
  printf '%s\n' "$login_line" >>/etc/bash.bashrc
fi

# --- The Systems Manager agent, at its pin.

# The snap goes first, and AWS's package is installed only once snapd has said what is installed:
# beside the snap, the package would leave an agent that snapd goes on replacing. snapd first
# ends installing the snaps the image came with; its list then names the agent's snap, which is
# removed, or shows that there is none. A snapd that does not answer ends the script here, as any
# step that fails. The snap's service leaves the commands the agent started running when it
# stops, this script among them in a build.
snap wait system seed.loaded
snaps="$(snap list)"
if grep --quiet '^amazon-ssm-agent[[:space:]]' <<<"$snaps"; then
  snap remove --purge amazon-ssm-agent
fi
package "https://s3.amazonaws.com/ec2-downloads-windows/SSMAgent/$agent/debian_amd64/amazon-ssm-agent.deb" "$work/amazon-ssm-agent.deb" "$agent"
apt-get install --yes "$work/amazon-ssm-agent.deb"

# --- What a host must not inherit from the machine of the build.

step "installed the Systems Manager agent"
# The packages apt downloaded, and its indices of the snapshot, which a host's apt does not read.
apt-get clean
rm -rf /var/lib/apt/lists/*

# Last: the SSH host keys of this machine. A host makes its own at its first boot.
rm -f /etc/ssh/ssh_host_*
