#!/usr/bin/env bash
# Installs AWS's Session Manager plugin for the current user, without sudo, at the version and
# digest pinned below. Spikes S12 to S16 need it (setup/README.md, "Prerequisites").
#
# It downloads AWS's Ubuntu package of that version, checks its SHA-256, unpacks the plugin's
# folder into the user's data folder and links the program from ~/.local/bin, which must be on
# PATH. It runs no installer and starts no service. The plugin reads a logging configuration only
# from /usr/local/sessionmanagerplugin/seelog.xml, whatever folder it is installed in, and without
# one it logs nothing, as after AWS's own installer: this script writes no such file. It starts the
# plugin once, for its version, without any AWS_ variable of its own environment.
#
# Run it again after a pin moves; an installed version stays until its folder is removed:
#   rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/session-manager-plugin" ~/.local/bin/session-manager-plugin
set -euo pipefail

VERSION="1.2.896.0"
SHA256="53f51fcc67314a4bf85888a38a3967cd41f8d0f28a60a9469a63acf935ba713e"
URL="https://s3.amazonaws.com/session-manager-downloads/plugin/${VERSION}/ubuntu_64bit/session-manager-plugin.deb"

parent="${XDG_DATA_HOME:-$HOME/.local/share}/session-manager-plugin"
folder="$parent/$VERSION"
bin="$HOME/.local/bin"

if [ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]; then
  echo "This script installs the plugin on Linux x86-64 only; elsewhere use AWS's installer." >&2
  exit 1
fi
for program in curl sha256sum dpkg-deb; do
  command -v "$program" >/dev/null || { echo "$program is needed and was not found." >&2; exit 1; }
done

if [ ! -x "$folder/bin/session-manager-plugin" ]; then
  mkdir -p "$parent"
  # Unpacked next to its final place, so that the move is one rename and a failed run leaves no
  # half-installed version behind.
  work="$(mktemp -d "$parent/.install.XXXXXX")"
  trap 'rm -rf "$work"' EXIT
  curl --fail --silent --show-error --location --proto '=https' -o "$work/plugin.deb" "$URL"
  echo "$SHA256  $work/plugin.deb" | sha256sum --check --quiet -
  dpkg-deb -x "$work/plugin.deb" "$work/root"
  mv "$work/root/usr/local/sessionmanagerplugin" "$folder"
fi
mkdir -p "$bin"
ln -sfn "$folder/bin/session-manager-plugin" "$bin/session-manager-plugin"

case ":$PATH:" in
  *":$bin:"*) ;;
  *) echo "Add $bin to PATH: the spikes find the plugin there." >&2 ;;
esac
# The plugin is started without any variable whose name begins with AWS_, as the CLI starts it
# (client/rhi_cli/plugin.py): the caller's AWS credentials, a build's among them, never reach it.
version="$(
  for name in $(compgen -e); do
    case "$name" in AWS_*) unset "$name" ;; esac
  done
  exec "$bin/session-manager-plugin" --version
)"
echo "session-manager-plugin $version installed."
