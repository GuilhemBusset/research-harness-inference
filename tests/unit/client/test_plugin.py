"""The Session Manager plugin check, with a stand-in plugin program and the platform given.

The stand-in is a Python script that prints a chosen line for `--version`; for Windows it carries
the `.exe` name. The Linux and macOS logging place is given as a path under the test's folder.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from rhi_cli import plugin

PLATFORMS = ("linux", "darwin", "win32")
# A string only the stand-in prints, which no refusal may carry.
MARKER = "printed-by-the-stand-in"


def stand_in(folder: Path, platform: str, printed: str) -> Path:
    """A plugin program in `folder` that prints `printed` and a marker on its error output."""
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / (plugin.PLUGIN + (plugin.EXECUTABLE if platform == "win32" else ""))
    program.write_text(f"#!{sys.executable}\nimport sys\nprint({printed!r})\nprint({MARKER!r}, file=sys.stderr)\n")
    program.chmod(0o755)
    return program


def run(tmp_path: Path, platform: str, path: Path) -> Path:
    environ = {"PATH": str(path), plugin.PROGRAM_FILES: str(tmp_path / "programs")}
    return plugin.check(platform, environ, logging=tmp_path / "usr-local" / plugin.SEELOG)


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize("printed", ["1.2.896.0", "1.2.900.1", "1.10.0.0"])
def test_a_plugin_at_the_minimum_or_later_is_accepted(tmp_path: Path, platform: str, printed: str) -> None:
    program = stand_in(tmp_path / "bin", platform, printed)
    assert run(tmp_path, platform, program.parent) == program


@pytest.mark.parametrize("platform", PLATFORMS)
@pytest.mark.parametrize(
    ("printed", "sentence"),
    [
        (None, plugin.MISSING),
        ("1.2.896", plugin.UNREAD),
        ("v1.2.896.0", plugin.UNREAD),
        (f"{MARKER} 1.2.896.0", plugin.UNREAD),
        ("1.2.764.0", plugin.BELOW),
    ],
)
def test_a_missing_unread_or_older_plugin_is_refused(
    tmp_path: Path, platform: str, printed: str | None, sentence: str
) -> None:
    folder = tmp_path / "bin"
    if printed is None:
        folder.mkdir()
    else:
        stand_in(folder, platform, printed)
    with pytest.raises(plugin.PluginRefused) as refused:
        run(tmp_path, platform, folder)
    message = str(refused.value)
    assert message == sentence
    assert "1.2.896.0" in message
    assert "AWS's own installers" in message
    assert MARKER not in message
    assert str(tmp_path) not in message
    if printed is not None:
        assert printed not in message.replace(plugin.MINIMUM, "")


def place_of(tmp_path: Path, where: str) -> tuple[str, Path, Path, str]:
    """The platform, the PATH folder, the logging file and its sentence for each place."""
    if where in ("linux", "darwin"):
        stand_in(tmp_path / "bin", where, "1.2.896.0")
        return where, tmp_path / "bin", tmp_path / "usr-local" / plugin.SEELOG, plugin.LOGGING_FIXED
    program = stand_in(tmp_path / "real", "win32", "1.2.896.0")
    if where == "beside":
        return "win32", program.parent, program.with_name(plugin.SEELOG), plugin.LOGGING_BESIDE
    if where == "target":
        (tmp_path / "links").mkdir()
        (tmp_path / "links" / program.name).symlink_to(program)
        return "win32", tmp_path / "links", program.with_name(plugin.SEELOG), plugin.LOGGING_TARGET
    installer = tmp_path / "programs" / "Amazon" / "SessionManagerPlugin" / plugin.SEELOG
    return "win32", program.parent, installer, plugin.LOGGING_INSTALLER


@pytest.mark.parametrize("where", ["linux", "darwin", "beside", "target", "installer"])
@pytest.mark.parametrize("held", [b"", b"<seelog><outputs><file path='log'/></outputs></seelog>"])
def test_a_logging_configuration_is_refused_and_left_as_it_was(tmp_path: Path, where: str, held: bytes) -> None:
    platform, path, configuration, sentence = place_of(tmp_path, where)
    configuration.parent.mkdir(parents=True, exist_ok=True)
    configuration.write_bytes(held)
    before = os.stat(configuration)
    with pytest.raises(plugin.PluginRefused) as refused:
        run(tmp_path, platform, path)
    assert str(refused.value) == sentence
    assert plugin.SEELOG in sentence
    assert str(tmp_path) not in sentence
    assert configuration.read_bytes() == held
    after = os.stat(configuration)
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)


def test_a_plugin_with_a_logging_configuration_is_not_started(tmp_path: Path) -> None:
    started = tmp_path / "started"
    program = stand_in(tmp_path / "bin", "win32", "1.2.896.0")
    program.write_text(f"#!{sys.executable}\nopen({str(started)!r}, 'w').close()\nprint('1.2.896.0')\n")
    program.with_name(plugin.SEELOG).write_bytes(b"")
    with pytest.raises(plugin.PluginRefused):
        run(tmp_path, "win32", program.parent)
    assert not started.exists()
