"""`rhi harness on` and `rhi harness off`, for each of the four harnesses, in a scratch home folder.

The commands are run as a student runs them, through `rhi_cli.main`. The gateway is a stand-in of
its `GET /v1/models`, in place of the command's transport; the endpoint's address is an example
one, and the key and the model's name are made at run time.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import resource
import secrets
import signal
import stat
import struct
import threading
import tomllib
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import keyring
import pytest
from keyring.backends import fail

from rhi_cli import harness, login, main, store

REPO = Path(__file__).resolve().parents[3]
ENDPOINT = "https://course.example.com"
# The address the student guide's entries are written with.
GUIDE_ENDPOINT = "https://inference.example.com"
HARNESSES = ("claude", "codex", "opencode", "pi")
STATES = ("on", "off")
# The file of each harness under the home folder, and what a student has in it before the course.
FILES = {
    "claude": ".claude/settings.json",
    "codex": ".codex/rhi.config.toml",
    "opencode": ".config/opencode/opencode.json",
    "pi": ".pi/agent/models.json",
}
OTHER = {"baseUrl": "https://other.example.com/v1", "api": "openai-completions", "models": [{"id": "mine"}]}
BEFORE = {
    "claude": json.dumps({"model": "opus", "permissions": {"allow": ["Read"]}, "env": {"EDITOR": "vi"}}),
    "codex": '# the student\'s own\nmodel_reasoning_effort = "low"\n\n[tui]\nnotifications = false\n',
    "opencode": json.dumps({"theme": "system", "provider": {"other": {"npm": "@ai-sdk/openai-compatible"}}}),
    "pi": json.dumps({"providers": {"other": OTHER}}),
}
# The guide's section of each harness whose entry `rhi login` does not write, and the member that holds its providers.
GUIDE_SECTIONS = {"opencode": "OpenCode", "pi": "Pi"}
PROVIDERS = {"opencode": "provider", "pi": "providers"}


class Gateway:
    """The stand-in: it lists its models, the default one marked, to the stored key alone."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.default: str | None = "model-" + secrets.token_hex(4)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, call: login.Call) -> tuple[int, Any]:
        self.calls.append((call.method, call.url))
        if (call.method, call.url) != ("GET", ENDPOINT + "/v1/models"):
            return 404, None
        if call.headers != {"Authorization": "Bearer " + self.key}:
            return 401, {"type": "error", "error": {"type": "invalid_key"}}
        names = ["model-" + secrets.token_hex(4), *([self.default] if self.default else [])]
        return 200, {"object": "list", "data": [{"id": name, "default": name == self.default} for name in names]}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch home folder with no keychain: nothing of the course is stored, and no harness has a file."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for variable in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(keyring, "get_keyring", fail.Keyring)
    return tmp_path


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Gateway:
    """The endpoint and a key are stored, and the commands reach the stand-in."""
    made = Gateway("rhi_" + secrets.token_urlsafe(32))
    store.save_config(store.Config(endpoint=ENDPOINT, installation=secrets.token_urlsafe(8)))
    store.save_key_file(made.key)
    monkeypatch.setattr(login, "http_transport", made)
    return made


@pytest.fixture
def student(home: Path) -> Path:
    """The home of a student who has settings of their own in every harness's file."""
    for name, text in BEFORE.items():
        (home / FILES[name]).parent.mkdir(parents=True)
        (home / FILES[name]).write_text(text, encoding="utf-8")
    return home


def held(home: Path, name: str) -> Any:
    """What a harness's file holds, as the harness reads it."""
    text = (home / FILES[name]).read_text(encoding="utf-8")
    return tomllib.loads(text) if name == "codex" else json.loads(text)


def run(capsys: pytest.CaptureFixture[str], *command: str) -> tuple[int, str, str]:
    """Run `rhi harness ...`: its exit status and what it printed, no line of which holds the stored key."""
    status = main.main(["harness", *command])
    printed = capsys.readouterr()
    key = store.load_key_file()
    assert key is None or key not in printed.out + printed.err
    return status, printed.out, printed.err


def refused(result: tuple[int, str, str]) -> str:
    """The one sentence of a command that exited 1 and printed nothing else."""
    status, out, error = result
    assert (status, out) == (1, "")
    assert re.fullmatch(r"rhi harness: [^\n]*[^\n.]\.\n", error), error
    assert ". " not in error
    return error


@pytest.mark.parametrize("name", HARNESSES)
def test_on_then_off_leaves_the_student_s_settings_and_a_second_run_writes_nothing(
    name: str, student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = student / FILES[name]
    before = held(student, name)

    assert run(capsys, "on", name) == (0, f"Wrote {path}\n", "")
    switched_on = path.read_bytes()
    assert ENDPOINT.encode() in switched_on
    assert run(capsys, "on", name) == (0, "", "")
    assert path.read_bytes() == switched_on

    assert run(capsys, "off", name) == (0, f"Wrote {path}\n", "")
    assert held(student, name) == before
    switched_off = path.read_bytes()
    assert run(capsys, "off", name) == (0, "", "")
    assert path.read_bytes() == switched_off
    if name == "codex":
        # The profile is edited line by line: the student's comment and layout are as they were.
        assert switched_off.decode() == BEFORE[name]


@pytest.mark.parametrize("name", HARNESSES)
def test_off_writes_nothing_where_no_entry_of_the_course_is(
    name: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / FILES[name]
    assert run(capsys, "off", name) == (0, "", "")
    assert not path.exists()

    path.parent.mkdir(parents=True)
    path.write_text(BEFORE[name], encoding="utf-8")
    assert run(capsys, "off", name) == (0, "", "")
    assert path.read_text(encoding="utf-8") == BEFORE[name]
    assert gateway.calls == []


def test_after_off_no_file_names_the_endpoint_or_the_key_s_command(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    def naming() -> dict[str, list[str]]:
        texts = {name: (student / path).read_text(encoding="utf-8") for name, path in FILES.items()}
        return {word: [name for name in HARNESSES if word in texts[name]] for word in (ENDPOINT, "rhi token", "rhi")}

    for name in HARNESSES:
        assert run(capsys, "on", name)[0] == 0
    # Each file names the endpoint; Codex's gives the key's command as a command and its argument.
    assert naming() == {ENDPOINT: [*HARNESSES], "rhi token": ["claude", "pi"], "rhi": [*HARNESSES]}
    for name in HARNESSES:
        assert run(capsys, "off", name)[0] == 0
    assert naming() == {ENDPOINT: [], "rhi token": [], "rhi": []}


def test_on_codex_writes_the_model_the_gateway_names_to_the_stored_key(
    home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "on", "codex")[0] == 0
    profile = held(home, "codex")
    assert (profile["model_provider"], profile["model"]) == ("rhi", gateway.default)
    assert profile["model_providers"]["rhi"]["base_url"] == ENDPOINT + "/v1"
    assert gateway.calls == [("GET", ENDPOINT + "/v1/models")]

    # No other command asks the gateway for anything.
    for state, name in [
        ("off", "codex"),
        *((state, name) for state in STATES for name in HARNESSES if name != "codex"),
    ]:
        assert run(capsys, state, name)[0] == 0
    assert len(gateway.calls) == 1


@pytest.mark.parametrize("name", HARNESSES)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("stored", ["nothing", "the endpoint alone"])
def test_a_command_exits_1_with_one_sentence_when_no_endpoint_or_no_key_is_stored(
    stored: str, state: str, name: str, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (home / FILES[name]).parent.mkdir(parents=True)
    (home / FILES[name]).write_text(BEFORE[name], encoding="utf-8")
    if stored == "the endpoint alone":
        store.save_config(store.Config(endpoint=ENDPOINT))

    sentence = refused(run(capsys, state, name))

    assert ("endpoint" if stored == "nothing" else "key") in sentence
    assert (home / FILES[name]).read_text(encoding="utf-8") == BEFORE[name]


def test_on_codex_exits_1_with_one_sentence_when_the_gateway_names_no_default_model(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway.default = None
    assert "default model" in refused(run(capsys, "on", "codex"))
    assert (student / FILES["codex"]).read_text(encoding="utf-8") == BEFORE["codex"]


@pytest.mark.parametrize("name", HARNESSES)
@pytest.mark.parametrize("state", STATES)
def test_a_file_that_cannot_be_changed_is_left_as_it_is_and_named_in_one_sentence(
    state: str, name: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / FILES[name]
    path.parent.mkdir(parents=True)
    # A file its harness cannot read either: no TOML for Codex, no JSON for the others.
    unchangeable = 'model = "mine\n' if name == "codex" else '{ "mine"\n}\n'
    path.write_text(unchangeable, encoding="utf-8")

    assert str(path) in refused(run(capsys, state, name))
    assert path.read_text(encoding="utf-8") == unchangeable


@contextlib.contextmanager
def no_room() -> Generator[None]:
    """No file of this process grows past eight bytes: a write of more stops part of the way, as on a full disk."""
    limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (8, limit[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limit)
        signal.signal(signal.SIGXFSZ, handler)


@pytest.mark.parametrize("name", HARNESSES)
@pytest.mark.parametrize("state", STATES)
def test_a_write_that_fails_part_of_the_way_leaves_the_file_as_it_was(
    state: str, name: str, student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = student / FILES[name]
    if state == "off":
        assert run(capsys, "on", name)[0] == 0
    before = path.read_bytes()

    with no_room():
        status, out, error = main.main(["harness", state, name]), *capsys.readouterr()

    assert str(path) in refused((status, out, error))
    assert path.read_bytes() == before
    assert [*path.parent.iterdir()] == [path]


@pytest.mark.parametrize("name", HARNESSES)
def test_a_new_file_that_cannot_be_written_whole_is_not_left(
    name: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / FILES[name]
    with no_room():
        status, out, error = main.main(["harness", "on", name]), *capsys.readouterr()

    assert str(path) in refused((status, out, error))
    assert [*path.parent.iterdir()] == []


@pytest.mark.parametrize("name", HARNESSES)
@pytest.mark.parametrize("at", ["open", "lock"])
def test_a_command_interrupted_before_it_writes_a_file_it_made_does_not_leave_it(
    at: str, name: str, home: Path, gateway: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Left holding nothing, the file would be taken for one written by the next command, which would not write it.
    The interruption comes as the file is made, before its descriptor reaches the command, or as it is locked."""
    path, open_file = home / FILES[name], os.open

    def made_then_interrupted(name: Any, flags: int, *rest: Any, **named: Any) -> int:
        fd = open_file(name, flags, *rest, **named)
        if flags & os.O_EXCL and Path(name) == path:
            os.close(fd)
            raise KeyboardInterrupt
        return fd

    def interrupted(fd: int, until: float) -> None:
        raise KeyboardInterrupt

    if at == "open":
        monkeypatch.setattr(os, "open", made_then_interrupted)
    else:
        monkeypatch.setattr(harness, "_lock", interrupted)
    with pytest.raises(KeyboardInterrupt):
        main.main(["harness", "on", name])
    capsys.readouterr()
    assert not os.path.lexists(path)


@pytest.mark.parametrize("name", HARNESSES)
def test_a_command_interrupted_while_another_holds_the_file_it_made_leaves_it_to_that_one(
    name: str, home: Path, gateway: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, flock, saved = home / FILES[name], fcntl.flock, b"the other command's"
    other: list[int] = []

    def taken_then_interrupted(fd: int, operation: int) -> None:
        if not other:
            # Another command opens the file this one made and locks it first; this one is interrupted as it waits.
            other.append(os.open(path, os.O_RDWR))
            flock(other[0], fcntl.LOCK_EX | fcntl.LOCK_NB)
            raise KeyboardInterrupt
        return flock(fd, operation)

    monkeypatch.setattr(fcntl, "flock", taken_then_interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            main.main(["harness", "on", name])
        os.write(other[0], saved)
    finally:
        os.close(other[0])
    capsys.readouterr()
    assert path.read_bytes() == saved


# The attribute that holds a file's access list, and a list for a file of mode 640 that lets this user and one
# other read it, and its group nothing: the mode's middle digit is then what the list allows at most.
ACCESS_LIST = "system.posix_acl_access"


def access_list(owner: int, group: int) -> bytes:
    """An access list as the disk keeps it: what the owner may do, this user by name may read, the group may do
    `group`, the list allows reading at most, and others nothing."""
    entries = [(1, owner, 0xFFFFFFFF), (2, 4, os.getuid()), (4, group, 0xFFFFFFFF), (16, 4, 0xFFFFFFFF)]
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *one) for one in [*entries, (32, 0, 0xFFFFFFFF)])


def keep_to_one_reader(path: Path) -> tuple[int, bytes | None]:
    """Give the file the mode 640 and, where the disk keeps access lists, one that lets its group read nothing;
    the access it then has."""
    path.chmod(0o640)
    with contextlib.suppress(OSError):
        os.setxattr(path, ACCESS_LIST, access_list(6, 0))
    return access(path)


def access(path: Path) -> tuple[int, bytes | None]:
    """A file's mode and its access list, None when it has none."""
    try:
        listed = os.getxattr(path, ACCESS_LIST)
    except OSError:
        listed = None
    return stat.S_IMODE(path.stat().st_mode), listed


@pytest.mark.parametrize("more", [None, 10], ids=["forty bytes", "what the file holds and ten bytes more"])
def test_a_disk_that_takes_no_more_writes_after_the_first_bytes_leaves_the_file_holding_what_it_held(
    more: int | None,
    student: Path,
    gateway: Gateway,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A disk that takes some bytes and then refuses every write, to any file, so that nothing written over can be
    written back: the file's content is still what it was, and who may read it."""
    path = student / FILES["pi"]
    assert run(capsys, "on", "pi")[0] == 0
    allowed = keep_to_one_reader(path)
    before = path.read_bytes()
    room = [40 if more is None else len(before) + more]

    def faulty_write(fd: int, data: Any, offset: int) -> int:
        if not room[0]:
            raise OSError(errno.EIO, "no write reaches the disk")
        written = write(fd, bytes(data[: room[0]]), offset)
        room[0] -= written
        return written

    write = os.pwrite
    monkeypatch.setattr(os, "pwrite", faulty_write)
    status, out, error = main.main(["harness", "off", "pi"]), *capsys.readouterr()
    monkeypatch.undo()

    assert room == [0]
    assert str(path) in refused((status, out, error))
    assert (path.read_bytes(), access(path)) == (before, allowed)
    assert [*path.parent.iterdir()] == [path]


def test_a_write_that_stops_once_is_undone_in_the_file_itself(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = student / FILES["pi"]
    assert run(capsys, "on", "pi")[0] == 0
    path.chmod(0o640)
    before, file = path.read_bytes(), path.stat()
    stopped = []

    def faulty_write(fd: int, data: Any, offset: int) -> int:
        if stopped or not os.path.samestat(os.fstat(fd), file):
            return write(fd, data, offset)
        stopped.append(write(fd, bytes(data[:10]), offset))
        raise OSError(errno.EIO, "this write does not reach the disk")

    write = os.pwrite
    monkeypatch.setattr(os, "pwrite", faulty_write)
    status, out, error = main.main(["harness", "off", "pi"]), *capsys.readouterr()
    monkeypatch.undo()

    assert stopped == [10]
    assert str(path) in refused((status, out, error))
    assert path.read_bytes() == before
    assert os.path.samestat(path.stat(), file) and stat.S_IMODE(path.stat().st_mode) == 0o640
    assert [*path.parent.iterdir()] == [path]


def test_what_a_file_of_providers_holds_is_in_no_other_file_that_anyone_but_its_owner_can_read(
    home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The student's other providers have keys of their own in the file: while it is written, a copy of it is its
    owner's alone, whatever the file's mode, and the file's own access stays what it was."""
    path, theirs = home / FILES["pi"], "theirs-" + secrets.token_hex(8)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"providers": {"other": {**OTHER, "apiKey": theirs}}}), encoding="utf-8")
    allowed = keep_to_one_reader(path)
    copies = []

    def watching(fd: int) -> None:
        for other in path.parent.iterdir():
            if other != path and theirs.encode() in other.read_bytes():
                copies.append(stat.S_IMODE(other.stat().st_mode) & 0o077)
        sync(fd)

    sync = os.fsync
    monkeypatch.setattr(os, "fsync", watching)
    for state in STATES:
        assert run(capsys, state, "pi") == (0, f"Wrote {path}\n", "")
        assert access(path) == allowed
    assert copies and not any(copies)
    assert [*path.parent.iterdir()] == [path]


def test_a_file_that_takes_the_name_of_a_spare_is_left_alone(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = student / FILES["pi"]
    assert run(capsys, "on", "pi")[0] == 0
    taken = []

    def racing(name: Any, flags: int, *rest: Any, **named: Any) -> int:
        if flags & os.O_EXCL and not taken:
            # Another program makes a file of that name first.
            taken.append(Path(name))
            taken[0].write_bytes(b"another program's")
        return open_file(name, flags, *rest, **named)

    open_file = os.open
    monkeypatch.setattr(os, "open", racing)
    assert run(capsys, "off", "pi") == (0, f"Wrote {path}\n", "")
    monkeypatch.undo()

    assert held(student, "pi") == json.loads(BEFORE["pi"])
    assert taken[0].read_bytes() == b"another program's"
    assert sorted(path.parent.iterdir()) == sorted([path, taken[0]])


def test_two_commands_at_once_write_one_after_the_other(student: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second waits until the first is done with the file, and edits what the first wrote: the file is whole,
    with the student's provider in it."""
    path, longer = student / FILES["pi"], ENDPOINT + "/longer" * 30
    file, writing, go = path.stat(), threading.Event(), threading.Event()

    def slow_truncate(fd: int, length: int) -> None:
        # The first command stops with its bytes written and the file not yet cut to their length.
        if not writing.is_set() and os.path.samestat(os.fstat(fd), file):
            writing.set()
            assert go.wait(10)
        truncate(fd, length)

    truncate = os.ftruncate
    monkeypatch.setattr(os, "ftruncate", slow_truncate)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(harness.configure_pi, longer)
        assert writing.wait(10)
        second = pool.submit(harness.configure_pi, ENDPOINT)
        with pytest.raises(TimeoutError):
            second.result(0.3)
        go.set()
        assert (first.result(10), second.result(10)) == (path, path)

    assert held(student, "pi") == {"providers": {"other": OTHER, "rhi": harness.pi_entry(ENDPOINT)}}
    assert [*path.parent.iterdir()] == [path]


def test_a_file_that_another_program_holds_is_left_as_it_is(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = student / FILES["pi"]
    monkeypatch.setattr(harness, "WAIT", 0.1)
    with path.open("rb") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        assert str(path) in refused(run(capsys, "on", "pi"))
    assert path.read_text(encoding="utf-8") == BEFORE["pi"]
    assert run(capsys, "on", "pi") == (0, f"Wrote {path}\n", "")


def test_a_file_put_back_from_its_copy_opens_to_no_reader_that_its_folder_s_list_names(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder can give each file made in it an access list that names one more reader, and the copy is made in
    it: when no write reaches the file and the copy takes its name, the file has the access it had and no list."""
    path = student / FILES["pi"]
    assert run(capsys, "on", "pi")[0] == 0
    path.chmod(0o640)
    with contextlib.suppress(OSError):  # a disk that keeps no access lists gives the copy none
        os.setxattr(path.parent, "system.posix_acl_default", access_list(7, 4))
    before, file = path.read_bytes(), path.stat()

    def faulty_write(fd: int, data: Any, offset: int) -> int:
        if os.path.samestat(os.fstat(fd), file):
            raise OSError(errno.EIO, "no write reaches this file")
        return write(fd, data, offset)

    write = os.pwrite
    with monkeypatch.context() as patch:
        patch.setattr(os, "pwrite", faulty_write)
        assert str(path) in refused(run(capsys, "off", "pi"))

    assert not os.path.samestat(path.stat(), file)
    assert (path.read_bytes(), access(path)) == (before, (0o640, None))
    assert [*path.parent.iterdir()] == [path]


def test_a_file_put_back_from_a_copy_that_cannot_have_its_owner_and_group_is_its_owner_s_alone(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is another user's and group's, open to that group: when no write reaches it and its copy, which
    cannot be given that owner and group, takes its name, the copy opens to no group and no other user."""
    path = student / FILES["pi"]
    path.write_text(json.dumps({"providers": {"rhi": {"baseUrl": ENDPOINT + "/v1"}, "theirs": OTHER}}))
    path.chmod(0o640)
    before, file = path.read_bytes(), path.stat()
    theirs = (file.st_uid + 1, file.st_gid + 1)

    def reported(fd: int) -> os.stat_result:
        result = fstat(fd)
        if os.path.samestat(result, file):
            return os.stat_result((*result[:4], *theirs, *result[6:]))
        return result

    def refused_owner(name: Any, uid: int, gid: int) -> None:
        if (uid, gid) == theirs:
            raise PermissionError(errno.EPERM, "only the owner can be given")
        chown(name, uid, gid)

    def faulty_write(fd: int, data: Any, offset: int) -> int:
        if os.path.samestat(fstat(fd), file):
            raise OSError(errno.EIO, "no write reaches this file")
        return write(fd, data, offset)

    fstat, chown, write = os.fstat, os.chown, os.pwrite
    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", reported)
        patch.setattr(os, "chown", refused_owner)
        patch.setattr(os, "pwrite", faulty_write)
        assert str(path) in refused(run(capsys, "off", "pi"))

    assert path.read_bytes() == before
    assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    assert [*path.parent.iterdir()] == [path]


def saved_meanwhile(path: Path, patch: pytest.MonkeyPatch, *, fails: bool) -> bytes:
    """Another program saves the file during the command's first write to it, as an editor does: a new file takes
    the name. With `fails`, no write then reaches the file the command holds. What that program saved: the
    course's provider at another address, and one of the student's that no file held before."""
    saved = json.dumps({"providers": {"rhi": {"baseUrl": ENDPOINT + "/v0"}, "theirs": OTHER}}).encode()
    left: list[os.stat_result] = []

    def write(fd: int, data: Any, offset: int) -> int:
        file = os.fstat(fd)
        if not left and path.exists() and os.path.samestat(file, path.stat()):
            left.append(file)
            new = path.with_name("the editor's")
            new.write_bytes(saved)
            new.replace(path)
        if fails and left and os.path.samestat(file, left[0]):
            raise OSError(errno.EIO, "this write does not reach the disk")
        return pwrite(fd, data, offset)

    pwrite = os.pwrite
    patch.setattr(os, "pwrite", write)
    return saved


@pytest.mark.parametrize("state", STATES)
def test_a_write_that_fails_takes_nothing_from_what_another_program_saved_meanwhile(
    state: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`on` makes the file here and `off` writes over the one that is there: undoing either write, the command
    neither removes the file that has the name by then nor puts an older one in its place."""
    path = home / FILES["pi"]
    if state == "off":
        assert run(capsys, "on", "pi")[0] == 0

    with monkeypatch.context() as patch:
        saved = saved_meanwhile(path, patch, fails=True)
        assert str(path) in refused(run(capsys, state, "pi"))

    assert path.read_bytes() == saved
    assert [*path.parent.iterdir()] == [path]


def test_a_file_saved_while_its_copy_is_given_its_mode_keeps_the_name(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No write reaches the file, so its copy is to take its name, with the file's mode. Another program saves the
    file while the copy is given that mode: what it saved stays, whole, and the copy goes."""
    path = student / FILES["pi"]
    assert run(capsys, "on", "pi")[0] == 0
    path.chmod(0o640)
    file, saved = path.stat(), json.dumps({"providers": {"theirs": OTHER}}).encode()

    def faulty_write(fd: int, data: Any, offset: int) -> int:
        if os.path.samestat(os.fstat(fd), file):
            raise OSError(errno.EIO, "no write reaches this file")
        return write(fd, data, offset)

    def saving(name: Any, mode: int) -> None:
        chmod(name, mode)
        if Path(name) != path and path.read_bytes() != saved:
            new = path.with_name("the editor's")
            new.write_bytes(saved)
            new.replace(path)

    write, chmod = os.pwrite, os.chmod
    with monkeypatch.context() as patch:
        patch.setattr(os, "pwrite", faulty_write)
        patch.setattr(os, "chmod", saving)
        assert str(path) in refused(run(capsys, "off", "pi"))

    assert path.read_bytes() == saved
    assert [*path.parent.iterdir()] == [path]


def test_off_takes_the_entry_out_of_a_file_another_program_saved_while_it_read_one_that_held_none(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An `off` that says nothing has read the file the harness reads: one saved with the course's provider while
    the command read a file with none is the one it takes the provider out of."""
    path, file = student / FILES["pi"], (student / FILES["pi"]).stat()
    saved = json.dumps({"providers": {"rhi": harness.pi_entry(ENDPOINT), "theirs": OTHER}}).encode()

    def reading(fd: int, length: int) -> bytes:
        if path.read_bytes() != saved and os.path.samestat(os.fstat(fd), file):
            new = path.with_name("the editor's")
            new.write_bytes(saved)
            new.replace(path)
        return read(fd, length)

    read = os.read
    with monkeypatch.context() as patch:
        patch.setattr(os, "read", reading)
        assert run(capsys, "off", "pi") == (0, f"Wrote {path}\n", "")

    assert held(student, "pi") == {"providers": {"theirs": OTHER}}
    assert [*path.parent.iterdir()] == [path]


@pytest.mark.parametrize("kept", ["as a file", "as a link"])
@pytest.mark.parametrize("state", STATES)
def test_a_command_that_says_it_wrote_has_written_the_file_another_program_saved_meanwhile(
    state: str,
    kept: str,
    student: Path,
    gateway: Gateway,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file the harness reads is the one at its name: where that was a link, the program's save put a file in
    the link's place, and that file is the one written."""
    path = student / FILES["pi"]
    if kept == "as a link":
        path.symlink_to(path.rename(student / "models.json"))
    if state == "off":
        assert run(capsys, "on", "pi")[0] == 0

    with monkeypatch.context() as patch:
        saved_meanwhile(path, patch, fails=False)
        assert run(capsys, state, "pi") == (0, f"Wrote {path}\n", "")

    course = {"rhi": harness.pi_entry(ENDPOINT)} if state == "on" else {}
    assert held(student, "pi") == {"providers": {**course, "theirs": OTHER}}
    assert [*path.parent.iterdir()] == [path]


def test_a_file_that_another_program_saves_at_every_write_is_one_sentence(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path, saved = student / FILES["pi"], BEFORE["pi"].encode() + b"\n"

    def write(fd: int, data: Any, offset: int) -> int:
        if os.path.samestat(os.fstat(fd), path.stat()):
            new = path.with_name("the editor's")
            new.write_bytes(saved)
            new.replace(path)
        return pwrite(fd, data, offset)

    pwrite = os.pwrite
    monkeypatch.setattr(harness, "WAIT", 0.1)
    with monkeypatch.context() as patch:
        patch.setattr(os, "pwrite", write)
        assert str(path) in refused(run(capsys, "on", "pi"))

    assert path.read_bytes() == saved
    assert [*path.parent.iterdir()] == [path]


def stops_after_forty_bytes(file: os.stat_result, patch: pytest.MonkeyPatch, meanwhile: Callable[[], object]) -> None:
    """The command's first write to that file takes forty bytes, another program then does `meanwhile`, and no
    write reaches the file after that: what was written over cannot be written back."""
    taken: list[int] = []

    def write(fd: int, data: Any, offset: int) -> int:
        if not os.path.samestat(os.fstat(fd), file):
            return pwrite(fd, data, offset)
        if taken:
            raise OSError(errno.EIO, "no write reaches this file again")
        taken.append(pwrite(fd, bytes(data[:40]), offset))
        meanwhile()
        return taken[0]

    pwrite = os.pwrite
    patch.setattr(os, "pwrite", write)


def test_a_write_that_fails_is_undone_in_the_file_whose_link_another_program_pointed_elsewhere_meanwhile(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pi's file is a link to one the student keeps. The link is pointed at another file while the kept one is
    written, and the write fails: the kept one holds what it held, under its own name and with its mode, and the
    link and the file it now leads to are as the other program left them."""
    path = student / FILES["pi"]
    kept, other = path.with_name("kept.json"), path.with_name("other.json")
    path.symlink_to(path.rename(kept).name)
    assert run(capsys, "on", "pi")[0] == 0
    kept.chmod(0o640)
    before, theirs = kept.read_bytes(), json.dumps({"providers": {"theirs": OTHER}}).encode()
    other.write_bytes(theirs)

    def point_elsewhere() -> None:
        link = path.with_name("the new link")
        link.symlink_to(other.name)
        link.replace(path)

    with monkeypatch.context() as patch:
        stops_after_forty_bytes(kept.stat(), patch, point_elsewhere)
        assert str(path) in refused(run(capsys, "off", "pi"))

    assert (kept.read_bytes(), stat.S_IMODE(kept.stat().st_mode)) == (before, 0o640)
    assert (os.readlink(path), other.read_bytes()) == (other.name, theirs)
    assert sorted(path.parent.iterdir()) == sorted([path, kept, other])


def test_a_file_moved_to_another_name_while_a_write_to_it_fails_keeps_the_copy_of_what_it_held(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is somewhere, written over, under a name the command does not know: the copy of what it held
    stays, its owner's alone, and the one sentence names it."""
    path = student / FILES["pi"]
    assert run(capsys, "on", "pi")[0] == 0
    before, moved = path.read_bytes(), path.with_name("moved.json")

    with monkeypatch.context() as patch:
        stops_after_forty_bytes(path.stat(), patch, lambda: path.rename(moved))
        error = refused(run(capsys, "off", "pi"))

    (copy,) = set(path.parent.iterdir()) - {moved}
    assert str(path) in error and str(copy) in error
    assert (copy.read_bytes(), stat.S_IMODE(copy.stat().st_mode) & 0o077) == (before, 0)


@pytest.mark.skipif(os.geteuid() == 0, reason="no file is read-only to root")
def test_a_file_kept_as_a_link_stays_that_file_with_its_mode_and_a_read_only_one_is_refused(
    home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path, kept = home / FILES["pi"], home / "dotfiles" / "models.json"
    kept.parent.mkdir()
    kept.write_text(BEFORE["pi"], encoding="utf-8")
    kept.chmod(0o640)
    file = kept.stat().st_ino
    path.parent.mkdir(parents=True)
    path.symlink_to(kept)

    assert run(capsys, "on", "pi") == (0, f"Wrote {path}\n", "")
    assert path.is_symlink() and "rhi" in held(home, "pi")["providers"]
    assert (kept.stat().st_ino, stat.S_IMODE(kept.stat().st_mode)) == (file, 0o640)
    assert [*kept.parent.iterdir()] == [kept]

    kept.chmod(0o440)
    switched_on = kept.read_bytes()
    assert str(path) in refused(run(capsys, "off", "pi"))
    assert kept.read_bytes() == switched_on


def test_codex_s_profile_keeps_a_string_over_several_lines_whose_lines_read_as_a_table_and_a_setting(
    home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / FILES["codex"]
    before = """developer_instructions = '''
See the guide.
[guide]: https://example.com/guide
model = "mine"
'''
model_reasoning_effort = "low"
notify = [
  [ "one" ],
]

[tui]
notifications = false
"""
    path.parent.mkdir(parents=True)
    path.write_text(before, encoding="utf-8")
    mine = tomllib.loads(before)

    assert run(capsys, "on", "codex") == (0, f"Wrote {path}\n", "")
    profile = held(home, "codex")
    assert (profile["model_provider"], profile["model"]) == ("rhi", gateway.default)
    assert {name: profile[name] for name in mine} == mine

    assert run(capsys, "off", "codex") == (0, f"Wrote {path}\n", "")
    assert path.read_text(encoding="utf-8") == before


def test_off_codex_takes_out_a_setting_written_over_several_lines(
    student: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = student / FILES["codex"]
    assert run(capsys, "on", "codex")[0] == 0
    one_line = path.read_text(encoding="utf-8")
    assert 'args = ["token"]' in one_line
    path.write_text(one_line.replace('args = ["token"]', 'args = [\n    "token",\n]'), encoding="utf-8")
    assert held(student, "codex") == tomllib.loads(one_line)

    assert run(capsys, "off", "codex") == (0, f"Wrote {path}\n", "")
    assert path.read_text(encoding="utf-8") == BEFORE["codex"]


# The course's settings as TOML lets a profile write them, each with a setting of the student's beside them.
PROFILES = {
    "after a string that ends with quotes of its own": '''notify = ["sh", "-c", """printf "%s" "done""""]
model_provider = "rhi"
model = "coursework"

[model_providers.rhi]
name = "rhi"
base_url = "https://course.example.com/v1"
wire_api = "responses"
''',
    "the helper with dotted keys": """model_reasoning_effort = "low"
model_provider = "rhi"
model = "coursework"

[model_providers.rhi]
name = "rhi"
base_url = "https://course.example.com/v1"
wire_api = "responses"
auth.command = "rhi"
auth . "args" = ["token"]
""",
    "every setting with a dotted key": """model_reasoning_effort = "low"
model_provider = "rhi"
model_providers.rhi.name = "rhi"
model_providers.rhi.base_url = "https://course.example.com/v1"
model_providers.'rhi'.auth.command = "rhi"
model_providers.mine.name = "mine"
""",
    "inline tables": """model_reasoning_effort = "low"
model = "coursework"

[model_providers]
mine = { name = "mine" }
rhi = { name = "rhi", base_url = "https://course.example.com/v1", auth = { command = "rhi", args = ["token"] }, \
request_max_retries = 2 }
""",
    "one inline table": """model_reasoning_effort = "low"
model_provider = "rhi"
model_providers = { rhi = { base_url = "https://course.example.com/v1", auth = { args = ["token"] } } }
""",
}
STUDENT_S = {
    "after a string that ends with quotes of its own": {"notify": ["sh", "-c", 'printf "%s" "done"']},
    "the helper with dotted keys": {"model_reasoning_effort": "low"},
    "every setting with a dotted key": {"model_reasoning_effort": "low", "model_providers": {"mine": {"name": "mine"}}},
    "inline tables": {
        "model_reasoning_effort": "low",
        "model_providers": {"mine": {"name": "mine"}, "rhi": {"request_max_retries": 2}},
    },
    "one inline table": {"model_reasoning_effort": "low"},
}


@pytest.mark.parametrize("written", sorted(PROFILES))
def test_off_codex_takes_out_the_course_s_settings_however_the_profile_writes_them(
    written: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / FILES["codex"]
    path.parent.mkdir(parents=True)
    path.write_text(PROFILES[written], encoding="utf-8")
    assert ENDPOINT in path.read_text(encoding="utf-8")

    assert run(capsys, "off", "codex") == (0, f"Wrote {path}\n", "")
    assert held(home, "codex") == STUDENT_S[written]
    assert ENDPOINT not in path.read_text(encoding="utf-8")
    assert run(capsys, "off", "codex") == (0, "", "")


def test_on_codex_sets_a_helper_that_the_profile_writes_with_dotted_keys(
    home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path = home / FILES["codex"]
    path.parent.mkdir(parents=True)
    path.write_text('[model_providers.rhi]\nauth.command = "another"\nauth.env = { MINE = "1" }\n', encoding="utf-8")

    assert run(capsys, "on", "codex") == (0, f"Wrote {path}\n", "")
    provider = held(home, "codex")["model_providers"]["rhi"]
    assert provider["base_url"] == ENDPOINT + "/v1"
    assert provider["auth"] == {"command": "rhi", "args": ["token"], "env": {"MINE": "1"}}

    assert run(capsys, "off", "codex") == (0, f"Wrote {path}\n", "")
    assert held(home, "codex") == {"model_providers": {"rhi": {"auth": {"env": {"MINE": "1"}}}}}


def with_comments(text: str) -> Any:
    """A file of providers as Pi reads it: without its `//` comments and its trailing commas."""
    string = r'"(?:\\.|[^"\\])*"'
    text = re.sub(rf"{string}|//[^\n]*", lambda found: found[0] if found[0].startswith('"') else "", text)
    return json.loads(re.sub(rf"{string}|,(\s*[}}\]])", lambda found: found[1] or found[0], text))


@pytest.mark.parametrize("name", sorted(GUIDE_SECTIONS))
def test_a_file_with_comments_and_trailing_commas_keeps_them(
    name: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    path, member = home / FILES[name], PROVIDERS[name]
    mine = {"options": {"baseURL": "https://other.example.com/v1"}}
    before = f'// what the student wrote\n{{\n  "{member}": {{\n    "other": {json.dumps(mine)}, // theirs\n  }},\n}}\n'
    path.parent.mkdir(parents=True)
    path.write_text(before, encoding="utf-8")
    ours = guide_entry(GUIDE_SECTIONS[name])[member]["rhi"]

    assert run(capsys, "on", name) == (0, f"Wrote {path}\n", "")
    assert with_comments(path.read_text(encoding="utf-8")) == {member: {"other": mine, "rhi": ours}}
    assert run(capsys, "on", name) == (0, "", "")
    assert run(capsys, "off", name) == (0, f"Wrote {path}\n", "")
    assert path.read_text(encoding="utf-8") == before

    # The entry as a student adds it by hand: the last one, under a comment, with no comma after it.
    by_hand = f'    // the course\'s\n    "rhi": {json.dumps(ours)}\n  }},\n'
    path.write_text(before.replace("  },\n", by_hand), encoding="utf-8")
    assert with_comments(path.read_text(encoding="utf-8")) == {member: {"other": mine, "rhi": ours}}
    assert run(capsys, "off", name) == (0, f"Wrote {path}\n", "")
    left = path.read_text(encoding="utf-8")
    assert with_comments(left) == {member: {"other": mine}}
    assert "// what the student wrote" in left and "// theirs" in left
    assert run(capsys, "off", name) == (0, "", "")


@pytest.mark.parametrize("name", ["claude", "pi"])
def test_a_setting_whose_text_utf_8_cannot_hold_keeps_its_value(
    name: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    # Half a surrogate pair, which a JSON text can name with an escape.
    path, mine = home / FILES[name], {"mine": chr(0xD800) + " é"}
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(mine), encoding="utf-8")

    for state in STATES:
        assert run(capsys, state, name) == (0, f"Wrote {path}\n", "")
        assert held(home, name)["mine"] == mine["mine"]


@pytest.mark.parametrize("unusable", ["an empty configuration", "a key that others can read"])
def test_a_store_that_cannot_be_used_is_one_sentence(
    unusable: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    if unusable == "an empty configuration":
        (store.config_dir() / store.CONFIG_FILE).write_text("", encoding="utf-8")
    else:
        (store.config_dir() / store.KEY_FILE).chmod(0o644)

    status, out, error = main.main(["harness", "off", "pi"]), *capsys.readouterr()

    assert gateway.key not in out + error
    assert str(store.config_dir()) in refused((status, out, error))


def guide_entry(section: str) -> Any:
    """The JSON entry the student guide gives in that section, with the stored endpoint as its address."""
    guide = (REPO / "docs" / "student-guide.md").read_text(encoding="utf-8")
    # The section's text, up to the next heading, and the first JSON block in it.
    text = re.split(r"^#+ .*$", guide.partition(f"\n### {section}\n")[2], maxsplit=1, flags=re.MULTILINE)[0]
    found = re.search(r"^```json\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    assert found is not None, f"the guide's section {section} gives no JSON entry"
    assert GUIDE_ENDPOINT + "/v1" in found.group(1)
    return json.loads(found.group(1).replace(GUIDE_ENDPOINT, ENDPOINT))


@pytest.mark.parametrize("name", sorted(GUIDE_SECTIONS))
def test_the_entries_are_the_guides(
    name: str, home: Path, gateway: Gateway, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(capsys, "on", name) == (0, f"Wrote {home / FILES[name]}\n", "")
    assert held(home, name) == guide_entry(GUIDE_SECTIONS[name])
