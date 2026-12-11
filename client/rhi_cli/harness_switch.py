"""`rhi harness off` and `rhi harness on`: take the course's entries out of a harness, and write them back
(agent hosts design, section 6.4).

A harness configured for the course sends what it is given to the course's endpoint. Before signing
a harness in to a subscription of their own, a student takes the course's entries out of it:

    rhi harness off claude
    rhi harness on claude

The harness is named by the command that starts it: `claude`, `codex`, `opencode` or `pi`.

- `off` removes that harness's entries (`rhi_cli.harness`, the `clear_` functions): the settings a
  login owns in Claude Code's settings and in Codex's profile, the provider `rhi` in OpenCode's and
  Pi's files. Every other setting stays.
- `on` writes them with the stored endpoint: Claude Code's and Codex's as `rhi login` does, Codex's
  model read from the gateway's `GET /v1/models` with the stored key, and OpenCode's and Pi's as
  the student guide gives them. OpenCode reads its key from the variable `RHI_API_KEY` of the shell
  that starts it, which neither command sets or unsets: with no provider `rhi`, OpenCode does not
  read it.

Both work on what `rhi login` stored, or the enrolment of an agent host: with no endpoint or no
key stored, a command changes nothing, says so in one sentence and exits 1, as it does when the
gateway names no default model for Codex and when a file cannot be changed. A command prints the
file it changed, and nothing when the file already was as asked. The key is never printed, and is
written to no file.
"""

from __future__ import annotations

import argparse
import sys
from typing import TextIO

from rhi_cli import harness, login, store

# Each harness by the command that starts it: what writes its entries for an endpoint, and what
# takes them out. Codex's are written apart: they name a model.
ON = {
    "claude": harness.configure_claude_code,
    "opencode": harness.configure_opencode,
    "pi": harness.configure_pi,
}
OFF = {
    "claude": harness.clear_claude_code,
    "codex": harness.clear_codex,
    "opencode": harness.clear_opencode,
    "pi": harness.clear_pi,
}
STATES = {
    "on": "write the course's entries into a harness's settings",
    "off": "take the course's entries out of a harness's settings",
}


def _stored() -> tuple[str, str]:
    """The stored endpoint's address and the stored key; `LoginError` when one is missing."""
    address = store.load_config().endpoint
    if not address:
        raise login.LoginError("No endpoint is stored: run rhi login --endpoint <address> first.")
    key = store.load_key()
    if not key:
        raise login.LoginError("No key is stored: run rhi login first.")
    return address, key


def switch(
    state: str, name: str, *, transport: login.Transport = login.http_transport, out: TextIO | None = None
) -> None:
    """Switch the course's entries of one harness on or off, and print the file that changed.

    `LoginError` when no endpoint or key is stored or the gateway names no default model,
    `HarnessError` when the harness's file cannot be changed.
    """
    out = out or sys.stdout
    address, key = _stored()
    if state == "off":
        changed = OFF[name]()
    elif name == "codex":
        changed = harness.configure_codex(address, login.default_model(address, key, transport))
    else:
        changed = ON[name](address)
    if changed is not None:
        print(f"Wrote {changed}", file=out)


def _run(arguments: argparse.Namespace) -> int:
    try:
        switch(arguments.state, arguments.harness, transport=login.http_transport)
    except (login.LoginError, harness.HarnessError, store.StoreError) as error:
        print(f"rhi harness: {error}", file=sys.stderr)
        return 1
    return 0


def register(commands: argparse._SubParsersAction) -> None:
    """Add `rhi harness on` and `rhi harness off` to the CLI's commands."""
    parser = commands.add_parser("harness", help="take the course's entries out of a harness, or write them back")
    states = parser.add_subparsers(dest="state", metavar="{on,off}", required=True)
    for state, does in STATES.items():
        one = states.add_parser(state, help=does)
        one.add_argument("harness", choices=sorted(OFF), help="the harness, by the command that starts it")
        one.set_defaults(run=_run)
