"""The `rhi` command: one subcommand per module, each added here by its `register`."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from typing import NoReturn

# The command modules are imported in `parser`, after `main` has checked the platform: some import
# `fcntl`, which native Windows lacks, and a student there gets this sentence, not a traceback.
WINDOWS_REFUSAL = (
    "rhi runs on Linux and macOS: on Windows, install WSL with Ubuntu and run rhi in its terminal,"
    " as the student guide's section 1 says."
)

# The parser's messages that go on to repeat a word as it was typed, up to that word.
_REPEATS = re.compile(
    r"(unrecognized arguments|ambiguous option|ignored explicit argument|invalid choice|unknown parser"
    r"|invalid \S+ value)\b.*",
    re.DOTALL,
)


class _Parser(argparse.ArgumentParser):
    """A parser whose errors do not repeat what was typed: a word in the wrong place may be the key."""

    def error(self, message: str) -> NoReturn:
        super().error(_REPEATS.sub(r"\1 (what was typed is not repeated)", message))


def parser() -> argparse.ArgumentParser:
    """The parser of the `rhi` command, with every subcommand registered."""
    from rhi_cli import harness_switch, host, login, revoke, token, wait

    parsed = _Parser(prog="rhi", description="Use the course's inference endpoint.")
    commands = parsed.add_subparsers(title="commands", metavar="command")
    for command in (login, token, wait, revoke, harness_switch, host):
        command.register(commands)
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command `argv` names (the process's arguments by default); return its exit status."""
    if sys.platform == "win32":
        print(WINDOWS_REFUSAL, file=sys.stderr)
        return 1
    cli = parser()
    arguments = cli.parse_args(argv)
    run = getattr(arguments, "run", None)
    if run is None:
        cli.print_help()
        return 2
    return run(arguments)
