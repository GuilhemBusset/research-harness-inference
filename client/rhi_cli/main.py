"""The `rhi` command: one subcommand per module, each added here by its `register`."""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from typing import NoReturn

from rhi_cli import harness_switch, host, login, revoke, token, wait

COMMANDS = [login, token, wait, revoke, harness_switch, host]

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
    """The parser of the `rhi` command, with every subcommand of `COMMANDS` registered."""
    parsed = _Parser(prog="rhi", description="Use the course's inference endpoint.")
    commands = parsed.add_subparsers(title="commands", metavar="command")
    for command in COMMANDS:
        command.register(commands)
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command `argv` names (the process's arguments by default); return its exit status."""
    cli = parser()
    arguments = cli.parse_args(argv)
    run = getattr(arguments, "run", None)
    if run is None:
        cli.print_help()
        return 2
    return run(arguments)
