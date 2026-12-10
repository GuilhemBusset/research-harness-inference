"""`rhi harness on` and `rhi harness off`, for each of the four harnesses, in a scratch home folder.

The commands are run as a student runs them, through `rhi_cli.main`. The gateway is a stand-in of
its `GET /v1/models`, in place of the command's transport; the endpoint's address is an example
one, and the key and the model's name are made at run time.
"""

from __future__ import annotations

import json
import re
import secrets
import tomllib
from pathlib import Path
from typing import Any

import keyring
import pytest
from keyring.backends import fail

from rhi_cli import login, main, store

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
# The guide's section of each harness whose entry `rhi login` does not write.
GUIDE_SECTIONS = {"opencode": "OpenCode", "pi": "Pi"}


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
    # Codex's helper as a dotted key, which no change of one line removes or sets; for the others, no JSON.
    unchangeable = 'model_providers.rhi.auth = { command = "another" }\n' if name == "codex" else "{ // mine\n}\n"
    path.write_text(unchangeable, encoding="utf-8")

    assert str(path) in refused(run(capsys, state, name))
    assert path.read_text(encoding="utf-8") == unchangeable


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
