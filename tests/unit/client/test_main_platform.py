"""On native Windows, `rhi` refuses with one sentence before importing any module that needs `fcntl`."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from types import ModuleType

import pytest

# The modules of rhi_cli that import fcntl, directly or through another one.
FCNTL_MODULES = {
    "rhi_cli.harness",
    "rhi_cli.ssh_files",
    "rhi_cli.host_ssh",
    "rhi_cli.host",
    "rhi_cli.login",
    "rhi_cli.harness_switch",
    "rhi_cli.proxy",
}


@pytest.fixture
def windows_main(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """rhi_cli.main imported afresh on a win32 platform where `import fcntl` fails."""
    saved = dict(sys.modules)
    for name in [name for name in sys.modules if name == "rhi_cli" or name.startswith("rhi_cli.")]:
        del sys.modules[name]
    sys.modules["fcntl"] = None  # ty: ignore[invalid-assignment] - None makes `import fcntl` raise
    monkeypatch.setattr(sys, "platform", "win32")
    try:
        yield importlib.import_module("rhi_cli.main")
    finally:
        sys.modules.clear()
        sys.modules.update(saved)


@pytest.mark.parametrize("argv", [None, ["--help"], ["host", "ssh", "demo"]])
def test_main_refuses_on_windows(
    windows_main: ModuleType, argv: list[str] | None, capsys: pytest.CaptureFixture[str]
) -> None:
    status = windows_main.main() if argv is None else windows_main.main(argv)
    out, err = capsys.readouterr()
    assert status == 1
    assert out == ""
    assert err == (
        "rhi runs on Linux and macOS: on Windows, install WSL with Ubuntu and run rhi in its terminal,"
        " as the student guide's section 1 says.\n"
    )
    assert FCNTL_MODULES.isdisjoint(sys.modules)
