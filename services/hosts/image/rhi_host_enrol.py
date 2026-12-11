"""`rhi-host-enrol <address>`: give an agent host its inference key, and say what the platform records of it.

The enrolment command runs this on a host, as the user `ubuntu`, with the one thing a host is told:
the endpoint's address (docs/design/agent-hosts.md, sections 4.3 and 5.1). No secret is sent to the
host. The script:

- makes the host's inference key when the CLI's key file does not exist yet, and writes it to that
  file, which only its owner can read, in a folder only its owner can open. Never to a keychain:
  `rhi token` reads the file first, and that is what the harnesses' key helpers call;
- stores the address in the CLI's configuration, as `rhi login --endpoint` stores it, so that
  `rhi status` and `rhi wait` work on the host;
- writes Claude Code's settings as `rhi login` does, and OpenCode's and Pi's entries as `rhi harness
  on` does, the student guide's, which need the address alone (section 6.3). OpenCode's entry reads
  the key from the variable `RHI_API_KEY` of the shell that starts it, which this script does not
  set; Pi's asks `rhi token`. It writes no Codex profile: the profile names a model that only the
  gateway can tell, and the host's key is not recorded yet. How a host's Codex learns the model,
  and whether a host sets OpenCode's variable, are the owner's to decide: until then a student runs
  `rhi harness on codex` on a `ready` host, and sets the variable;
- then prints two lines on standard output and nothing else: the SHA-256 of the stored key, and
  the type and base64 body of the host's ed25519 SSH public host key, without the file's comment,
  which names the host.

Run again with the same address, it writes nothing and prints the same two lines. Everything is
checked before anything is written, the key is written last, and the two lines are printed once
every write has succeeded. A run that cannot do all of it prints nothing on standard output, says
why in one fixed sentence on standard error and exits 1; a key file that is there is left as it
is. The key is never printed, and no sentence quotes the address or a file's content, a failure
nobody foresaw included: what Run Command records is a hash and a public key.

Every file is written by the CLI's own writers, as `rhi login` writes it: the key file and the
configuration by `rhi_cli.store`, Claude Code's settings by `configure_claude_code`, OpenCode's and
Pi's files by `configure_opencode` and `configure_pi`, each of which writes in place so that a link
or a mode a student keeps stays so. A write that fails refuses the run,
and nothing here undoes a write: what a write that the system cuts short leaves (a full disk, a
file-size limit), and what a path that is a link does, is the CLI's behaviour, the same as for
`rhi login`.

One run at a time: the host issuer sends the command again when the one it sent timed out, and
that one may still be running. From before it reads or writes any of those files until it ends,
with the two lines printed or the refusal said, a run holds an exclusive lock on a file of its own
in the CLI's folder, so a second run waits for the first, then finds its key and prints the same
hash. The lock is the whole answer to runs that overlap: nothing else here guards a file against
another process that writes it meanwhile.

A host holds the standard library and the CLI's package, not `rhi_common`. So the form of a key and
its hash, which `services/common/rhi_common/keys.py` decides for the issuer and the gateway, are
written again here; tests/unit/hosts/test_rhi_host_enrol.py holds the two together.

install.sh installs this file beside the CLI's environment, with the command `rhi-host-enrol`,
which runs it on that environment's interpreter.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import os
import re
import secrets
import string
import sys
import zlib
from collections.abc import Generator, Sequence
from pathlib import Path

from rhi_cli import harness, login, store

# The host's SSH public host key, which cloud-init makes at the host's first boot.
HOST_KEY_FILE = Path("/etc/ssh/ssh_host_ed25519_key.pub")
HOST_KEY_TYPE = b"ssh-ed25519"
# What the base64 body of such a key holds: the type's name, then the 32 bytes of the key, each
# after its length.
_HOST_KEY_START = len(HOST_KEY_TYPE).to_bytes(4) + HOST_KEY_TYPE + (32).to_bytes(4)

# The file a run holds its lock on, in the CLI's folder. It holds nothing and is never removed.
LOCK_FILE = "rhi-host-enrol.lock"

# A key's form, as rhi_common.keys writes it: the prefix, 40 random characters, and the CRC-32 of
# both as 6 digits in base 62.
_PREFIX = "rhi_"
_ALPHABET = string.digits + string.ascii_uppercase + string.ascii_lowercase
_RANDOM_LENGTH = 40
_CHECKSUM_LENGTH = 6
_KEY = re.compile(rf"{_PREFIX}[0-9A-Za-z]{{{_RANDOM_LENGTH + _CHECKSUM_LENGTH}}}", re.ASCII)


class Refusal(Exception):
    """The run cannot be done; the message is the sentence for standard error."""


def _checksum(body: str) -> str:
    number = zlib.crc32(body.encode("ascii"))
    digits = []
    for _ in range(_CHECKSUM_LENGTH):
        number, digit = divmod(number, len(_ALPHABET))
        digits.append(_ALPHABET[digit])
    return "".join(reversed(digits))


def make_key() -> str:
    """A new inference key, of the form the gateway accepts."""
    body = _PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(_RANDOM_LENGTH))
    return body + _checksum(body)


def is_well_formed(key: str) -> bool:
    """Whether `key` is a key and nothing else: the prefix, the characters and the checksum."""
    if _KEY.fullmatch(key) is None:
        return False
    return key[-_CHECKSUM_LENGTH:] == _checksum(key[:-_CHECKSUM_LENGTH])


def hash_of(key: str) -> str:
    """The SHA-256 of a key, in lowercase hexadecimal: what the keys table holds of it."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _address(arguments: Sequence[str]) -> str:
    if len(arguments) != 1:
        raise Refusal("give one argument, the endpoint's address.")
    try:
        address = login.address_of(arguments[0], store.Config())
    except (login.LoginError, ValueError) as error:  # ValueError: an address that cannot be split
        raise Refusal("the endpoint must be an https:// address.") from error
    if address is None:  # not with an address given: address_of then gives it or refuses it
        raise Refusal("the endpoint must be an https:// address.")
    return address


def _host_key() -> str:
    """The type and the base64 body of the host's SSH public host key, without the comment after them."""
    try:
        records = [line for line in HOST_KEY_FILE.read_bytes().splitlines() if line.strip()]
    except OSError as error:
        raise Refusal(f"{HOST_KEY_FILE} cannot be read: the host has no ed25519 SSH host key.") from error
    refusal = Refusal(f"{HOST_KEY_FILE} is not an ed25519 SSH public key.")
    # One record on one line: the type, the body, and a comment that is not read, whatever it holds.
    fields = records[0].split(None, 2) if len(records) == 1 else []
    if len(fields) < 2 or fields[0] != HOST_KEY_TYPE:
        raise refusal
    body = fields[1]
    try:
        blob = base64.b64decode(body, validate=True)
    except ValueError as error:
        raise refusal from error
    if len(blob) != len(_HOST_KEY_START) + 32 or not blob.startswith(_HOST_KEY_START):
        raise refusal
    if base64.b64encode(blob) != body:  # the body as OpenSSH writes it, which is ASCII
        raise refusal
    return f"{HOST_KEY_TYPE.decode('ascii')} {body.decode('ascii')}"


def _stored_key() -> str | None:
    """The key the CLI's key file holds, None when there is no file; a file that holds anything else is refused."""
    try:
        key = store.load_key_file()
    except (store.StoreError, OSError, ValueError) as error:
        raise Refusal("the key file cannot be read as the file of this user alone: it is left as it is.") from error
    if key is not None and not is_well_formed(key):
        raise Refusal("the key file does not hold a well-formed key: it is left as it is.")
    return key


def _stored_config() -> store.Config:
    try:
        return store.load_config()
    except (store.StoreError, OSError, ValueError) as error:
        raise Refusal("the rhi CLI's configuration cannot be read: it is left as it is.") from error


@contextlib.contextmanager
def _one_run_at_a_time() -> Generator[None]:
    """Hold the exclusive lock of a run, after waiting for the run that holds it to end."""
    try:
        folder = store.config_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(folder / LOCK_FILE, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise Refusal("the rhi CLI's folder cannot hold the lock of this run.") from error
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError as error:
            raise Refusal("the lock of this run cannot be taken.") from error
        yield
    finally:
        os.close(lock)  # which gives the lock up, as the end of the process does


def enrol(address: str) -> tuple[str, str]:
    """Do what the module says, under the lock; return the hash of the stored key and the host's SSH public host key."""
    # Everything that can be checked, before anything is written.
    host_key = _host_key()
    key = _stored_key()
    config = _stored_config()

    # Each file by the CLI's own writer. The harnesses' files first, the files whose content can
    # still refuse the run; the key last, so that a run refused before it leaves no key file.
    harnesses = (
        (harness.configure_claude_code, "Claude Code's settings cannot be read or written."),
        (harness.configure_opencode, "OpenCode's configuration cannot be read or written."),
        (harness.configure_pi, "Pi's providers cannot be read or written."),
    )
    for configure, refusal in harnesses:
        try:
            configure(address)
        except (harness.HarnessError, OSError) as error:
            raise Refusal(refusal) from error
    try:
        if config.endpoint != address:
            store.save_config(store.Config(endpoint=address, installation=config.installation))
    except OSError as error:
        raise Refusal("the rhi CLI's configuration cannot be written.") from error
    if key is None:
        key = make_key()
        try:
            # The folder may be older than this run, with another mode: the key goes into one
            # that only its owner can open.
            store.config_dir().chmod(0o700)
            store.save_key_file(key)
        except OSError as error:
            raise Refusal("the key file cannot be written.") from error
    return hash_of(key), host_key


def main(argv: Sequence[str] | None = None) -> int:
    """Run with the process's arguments by default; the exit status."""
    # The lock is given up last, once a run that is refused has said so too.
    with contextlib.ExitStack() as held:
        try:
            address = _address(sys.argv[1:] if argv is None else argv)  # which reads no file
            held.enter_context(_one_run_at_a_time())
            digest, host_key = enrol(address)
            sys.stdout.write(f"{digest}\n{host_key}\n")
            sys.stdout.flush()
        except Refusal as refusal:
            print(f"rhi-host-enrol: {refusal}", file=sys.stderr)
            return 1
        except Exception as error:  # noqa: BLE001 - a traceback quotes what failed, which may be the address or a file's content
            print(f"rhi-host-enrol: the run failed ({type(error).__name__}).", file=sys.stderr)
            return 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
