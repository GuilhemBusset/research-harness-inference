# Provider trials: the worker's engine check on the disposable GPU

A trial's VM is useful only if it can run our engine. This guide prepares what the VM runs, and
says what its one synthetic check proves
([design](../design/external-coursework-gpus.md), sections 5 and 7). The check is
`tools/provider_trials/worker.py`, and it is the same at UpCloud and at Nebius. It does not
create, find or delete the VM: the provider's trial module does that, and the
[trials guide](provider-trials.md) and the [expiry guide](provider-trials-expiry.md) run it.

**It is a feasibility check.** It shows that this VM, with its GPU, driver and container runtime,
serves the approved test image and the pinned coursework model, and that the four
engine-contract routes answer on loopback. It qualifies nothing else. It does not qualify the
release's own image, a different build, or the AWS request path (gateway, relay, private link).

What this guide never does, and nobody does while following it:

- run Docker, or give a GPU, on the operator host. The bundle is prepared from public files with
  no container daemon;
- fetch anything from AWS, or give the VM an AWS identity, a cloud-management credential, a
  registry credential or the pool's bearer;
- open an interactive SSH session, give the VM a public interface, or expose vLLM, its metrics
  or the worker on a public network;
- enable model repository code (`--trust-remote-code`) or a download from the model hub at run
  time.

Never paste a key, a provider message, a host name, an address or the plan into an issue, a pull
request, a chat or CI. The examples use `example.com` and placeholders in angle brackets.

## When

- **Before each trial that launches a GPU**: prepare and stage the bundle (Act, steps 1 to 5),
  then verify the staged copy (step 6). A failed verification means no trial: nothing is
  launched and no GPU is paid for.
- **For a pair of trials** (one VM at each site): use one plan selection, the same image digest
  and the same model revision, and one bundle with one index digest. Stage that bundle at both
  sites and verify each staged copy.
- **After the attempt is reconciled**: remove the bundle and its keys (step 9).

## Check

1. **The offline tests pass**, in the operator's shell, from the checkout's root. They need no
   provider, no GPU and no container runtime:

   ```sh
   uv run --locked pytest -p no:cacheprovider tools/provider_trials/tests/test_worker.py tests/contract/test_engine_contract.py
   ```

2. **The plan is approved** ([trials guide](provider-trials.md), "Run one trial"). Its
   `image_digest` and `model_revision` select the inputs. Exactly one manifest of
   `models/manifests/` pins that revision. The coursework pool of `config.example.toml` pins
   the same model and revision, and has no `trust_remote_code`.
3. **The provider's trial module binds the worker's key.** The worker draws an Ed25519 key when
   it starts and prints its public half once, as `rhi-trial-worker key <base64>`, on the VM's
   console. The module's approved bootstrap channel reads it for the created VM and generation
   alone, and gives the relay a `worker.Binding`: the worker's private URL and that key. Until a
   module does so, the relay accepts no report (`RemoteWorker`), and the trial can only fail.
   Nebius's module (`nebius_trial.py`) has no console to read: its bootstrap channel is the VM's
   own user data, which carries a one-time bootstrap key (`bootstrap` in the worker's
   configuration). The worker's `ready` then carries that key's endorsement of its own key, and
   the relay pins the worker's key only if it verifies under the bootstrap key's public half,
   which the helper read from the VM's label at Nebius with the VM it bound.

## Act

The commands use shell variables of your own:

- `$commit`: the reviewed commit of `main` you trial, as in the trials guide;
- `$plan`: the approved plan file;
- `$image_digest` and `$revision`: the plan's `image_digest` and `model_revision`;
- `$image`: the public repository of the approved test image, such as `docker.io/vllm/vllm-openai`.

The bundle is prepared at the same absolute path that the VM uses, `/opt/rhi-trial/bundle`. The
Python environment it carries holds absolute paths, so both hosts use that path. In the owner's
shell, once:

```sh
sudo install -d -o rhi-trials -g rhi-trials -m 0700 /opt/rhi-trial /opt/rhi-trial/bundle
sudo apt-get install --yes skopeo rclone
```

Everything else runs in the operator's shell (`sudo -iu rhi-trials`), from the checkout's root.

### 1. The test image, as an OCI archive Docker can load

The plan's digest is the image's manifest for `linux/amd64`, not a multi-platform index. To find
it, read the index once with `skopeo inspect --raw docker://$image@<index digest>`. Then copy that
one manifest and its blobs, unchanged, and add the loader manifest that Docker's classic image
store needs:

```sh
bundle=/opt/rhi-trial/bundle
skopeo copy --preserve-digests "docker://$image@$image_digest" "oci-archive:$bundle/image.oci.tar"
PYTHONPATH=src:services/common uv run --locked python -m tools.provider_trials.worker bundle image "$bundle/image.oci.tar"
```

`--preserve-digests` refuses any copy that would rewrite the manifest. If it refuses, that digest
cannot be the test image: choose an image published in OCI form. The image's configuration must
carry `CUDA_VERSION`: the worker compares the driver with it.

Skopeo writes `index.json`, `oci-layout` and `blobs/` only. The VM's Docker uses its classic
image store (step 7), whose `docker load` reads an archive by its `manifest.json` and rejects one
without it. `bundle image` appends that `manifest.json`, which names the same configuration and
layer blobs as the plan's manifest, with no tag. It changes no blob, so the archive still holds
the plan's manifest unchanged. It prints `bundle image loadable`. The worker refuses an archive
with no loader manifest, or one that names other blobs (`image-mismatch`).

### 2. The model's files, at the pinned revision

Fetch exactly the manifest's files, anonymously over HTTPS, into `model/`:

```sh
manifest=models/manifests/qwen--qwen3.8-27b-fp8.json   # the one that pins $revision
repository=$(uv run --locked python -c 'import json,sys; print(json.load(open(sys.argv[1]))["repository"])' "$manifest")
uv run --locked python -c 'import json,sys; [print(f["path"]) for f in json.load(open(sys.argv[1]))["files"]]' "$manifest" |
  while read -r path; do
    curl --fail --silent --show-error --location --create-dirs --output "$bundle/model/$path" \
      "https://huggingface.co/$repository/resolve/$revision/$path"
  done
```

Nothing else goes into `model/`: no Python file, no file the manifest does not list.

### 3. The runtime archive

This archive holds the repository at `$commit` and its locked environment, with uv's own Python.
Prepare it from a checkout of `$commit`: verification compares the archive with the checkout it
runs in.

```sh
git archive --prefix=repo/ "$commit" | tar -x -C "$bundle"
(cd "$bundle/repo" && UV_PYTHON_INSTALL_DIR="$bundle/runtime/python" UV_PROJECT_ENVIRONMENT="$bundle/runtime/venv" \
  UV_LINK_MODE=copy uv sync --locked --python-preference only-managed)
"$bundle/runtime/venv/bin/python" -I -c 'import pytest, httpx, uvicorn, prometheus_client, cryptography'
(cd "$bundle/repo" && env -i PATH=/usr/bin:/bin \
  PYTHONPATH=services/engine/contract:services/common:services/engine/mock:src \
  "$bundle/runtime/venv/bin/python" -P -m pytest --collect-only -q -p no:cacheprovider -p rhi_contract_outcomes \
  tests/contract/test_engine_contract.py::test_inference tests/contract/test_engine_contract.py::test_health \
  tests/contract/test_engine_contract.py::test_metrics tests/contract/test_engine_contract.py::test_bearer_secret \
  3>/dev/null)
tar -C "$bundle" -cf "$bundle/runtime.tar" repo runtime
```

The import line proves that the staged interpreter runs and finds the contract's packages, at
the path the VM uses. The collection line then loads the outcome plugin, the conftest and the
contract with that interpreter and the worker's search path, offline: it must end with
`4 tests collected`. It runs no test and needs no engine. A missing module, such as the mock
engine's `cache.py` that the conftest's import of `app.py` needs, ends it with a
`ModuleNotFoundError` and a nonzero status: stage the checkout again.

`bundle verify` (step 4) then reads the archive itself. It must hold the worker and its package,
the four contract tests with their conftest and outcome plugin, `pyproject.toml`,
`config.example.toml`, the manifest that pins `$revision`, and every module of the repository
those import, at any depth, each package's `__init__.py` with it. The worker finds those imports
by reading the verifying checkout's own code, from `tools`, the contract's folder and pytest's
`pythonpath` in `pyproject.toml`. Each file must have the same bytes as in that checkout. It must also hold a
`runtime/venv` with its `pyvenv.cfg`, a `bin/python` whose links lead to an executable file in the
bundle, and the packages `pytest`, `httpx`, `uvicorn`, `prometheus_client` and `cryptography`.
An empty, partial or stale archive fails there (`inputs-missing` or `hash-mismatch`), before any
GPU is launched.

### 4. The index and the worker's configuration

The index lists the two archives and every model file with its SHA-256, in `sha256sum`'s format.
Its own digest goes into the worker's configuration, with the plan's selection. Verification
checks the index, every file it lists, the model against the manifest, the image archive and its
loader manifest, and the runtime archive's contents (step 3):

```sh
digest=$(PYTHONPATH=src:services/common uv run --locked python -m tools.provider_trials.worker bundle index "$bundle" | cut -d' ' -f2)
PYTHONPATH=src:services/common uv run --locked python -m tools.provider_trials.worker config --plan "$plan" --bundle-sha256 "$digest" \
  > ~/.config/rhi-provider-trials/worker.toml
chmod 0600 ~/.config/rhi-provider-trials/worker.toml
PYTHONPATH=src:services/common uv run --locked python -m tools.provider_trials.worker bundle verify "$bundle" --config ~/.config/rhi-provider-trials/worker.toml
```

The last command prints `bundle verified`, or `bundle <step>` with a code of the table below. Fix
the bundle and repeat from the step that made the file.

### 5. Stage the bundle at the site

In the trial's isolated project, create one private bucket of the provider's S3-compatible object
storage for bundles. It is not the mailbox's bucket. It has no public access, no website and no
lifecycle rule. Create two access keys, each for a separate service identity:

- `bundle-upload`: writes new objects under `<attempt>/`, and nothing else;
- `bundle-read`: lists and reads objects under `<attempt>/`, and nothing else. This is the only
  key the VM ever holds.

"New objects" includes the multipart upload calls that large objects use. Put each key in its
own `rclone` remote of type `s3` (`provider = Other`, the provider's HTTPS endpoint and region), in
a 0600 file such as `~/.config/rhi-provider-trials/rclone.conf`, never on a command line. Upload
the index and what it lists, and nothing else:

```sh
cut -c67- "$bundle/bundle.sha256" > /tmp/rhi-bundle-files
echo bundle.sha256 >> /tmp/rhi-bundle-files
rclone --config ~/.config/rhi-provider-trials/rclone.conf copy --files-from /tmp/rhi-bundle-files \
  --no-check-dest --s3-no-check-bucket --s3-no-head "$bundle" "bundle-upload:<bucket>/<attempt>/"
```

The three flags keep `rclone` to the writes that `bundle-upload` may make. By default it lists the
destination (`--no-check-dest`), checks or creates the bucket (`--s3-no-check-bucket`), and
reads each object back after its upload (`--s3-no-head`). The upload key may do none of these,
and the read-back that counts is step 6, with `bundle-read`. Start each upload under a new,
empty prefix: without the destination check, `rclone` copies every listed file.

Then delete the `bundle-upload` key at the provider. With only a read key left, nobody can
change what is staged. A provider that offers object lock or a write-once retention for the
bucket should have it on.

### 6. Verify the staged bundle before any GPU is paid for

This verification counts, because it reads what the VM will read, with the VM's own key. Copy
the staged objects into an empty folder with `bundle-read`, check that the listing holds exactly
the index's names, and verify the copy:

```sh
staged=$(mktemp -d /var/tmp/rhi-staged.XXXXXX)
rclone --config ~/.config/rhi-provider-trials/rclone.conf copy "bundle-read:<bucket>/<attempt>/" "$staged"
rclone --config ~/.config/rhi-provider-trials/rclone.conf lsf --recursive --files-only "bundle-read:<bucket>/<attempt>/" | sort > /tmp/rhi-staged-files
sort /tmp/rhi-bundle-files | diff - /tmp/rhi-staged-files
PYTHONPATH=src:services/common uv run --locked python -m tools.provider_trials.worker bundle verify "$staged" --config ~/.config/rhi-provider-trials/worker.toml
rm -rf "$staged"
```

Only `bundle verified`, with no difference in the listing, lets the trial go on. A missing or
partial upload, a changed object or a stray one stops it here. In that case nothing has been
launched, and you repeat step 5 under a new prefix.

### 7. The VM: remote runtime and automatic startup

The provider's trial module creates the VM with no public interface, no SSH key and no
management credential. Its user data (cloud-init), filled in from the plan, does all of the
following at the first boot, with no person logged in:

1. **The runtime.** It uses the provider's GPU image, which ships the NVIDIA driver, Docker
   Engine and the NVIDIA Container Toolkit. If one is missing, it installs pinned versions from
   Ubuntu's and NVIDIA's package repositories. It runs `nvidia-ctk runtime configure --runtime=docker`.
   It writes `/etc/docker/daemon.json` with `"features": {"containerd-snapshotter": false}`.
   This selects Docker's classic image store, in which an image's ID is its configuration's
   digest, as the worker checks. That store loads the archive by the `manifest.json` that
   `bundle image` added (step 1). Then it masks `ssh.service`.
2. **Its files**, each 0600 and owned by root:
   - `/etc/rhi-trial/worker.toml`: the configuration of step 4;
   - `/etc/rhi-trial/bundle.conf`: the `bundle-read` remote, or an equivalent `--netrc-file` for
     `curl --aws-sigv4`;
   - `/etc/rhi-trial/listen`: `LISTEN=<the VM's address on the test network>`, read from the
     private interface the module names.
3. **`rhi-trial-fetch.service`**, a oneshot. It reads the index first and checks its digest
   against `bundle_sha256` with `sha256sum --check --strict`. It then fetches each object the
   index lists, and nothing else, into `/opt/rhi-trial/bundle`. It runs
   `sha256sum --check --strict bundle.sha256`, unpacks `runtime.tar` and makes `model/`
   read-only. Any failure stops it, and the worker never starts.
4. **`rhi-trial-worker.service`**, after the fetch and after `docker.service`:

   ```ini
   [Service]
   EnvironmentFile=/etc/rhi-trial/listen
   Environment=PYTHONPATH=src:services/common
   WorkingDirectory=/opt/rhi-trial/bundle/repo
   ExecStart=/opt/rhi-trial/bundle/runtime/venv/bin/python -m tools.provider_trials.worker serve --config /etc/rhi-trial/worker.toml --listen ${LISTEN}
   ExecStopPost=/usr/bin/docker rm --force rhi-trial-engine
   RuntimeMaxSec=<the plan's max_duration_minutes, in seconds>
   KillMode=control-group
   StandardOutput=journal+console
   ```

   The worker refuses to listen on a wildcard, loopback or public address. The firewall of the
   test network admits the relay's address to the worker's port, and nothing else. The relay
   sends nothing to a worker URL that is not a private address, and follows no redirect. The
   worker serves until the plan's expiry, and the unit's runtime limit stops it before that. On
   SIGTERM or SIGINT it starts no further check and cancels the running one. It then kills its
   children, waits for the check's own cleanup, and removes the trial's containers.
   `ExecStopPost` removes the engine's container in any case.

The VM holds the `bundle-read` key, scoped to the bundle and good for nothing else, and its own
worker key, in memory. It holds no other credential. The provider-side cleanup and the plan's
deadline bound the VM, whatever the worker does ([expiry guide](provider-trials-expiry.md)).

### 8. The check, and what each code means

The relay, once the cleanup path has bound the VM, asks `ready`, then starts the one check with a
fresh challenge and the authorization's deadline. The worker runs the check under the earlier of
that deadline and the plan's expiry. It reads the time left before each step and bounds every
command by it. In order:

1. **inputs**: the index has the configured digest, and the bundle holds what the index lists and
   nothing else. Each file has its hash. `model/` holds exactly the manifest's files, each with
   its size and SHA-256, none of them code. The image archive's one manifest has the plan's
   digest, and each of its blobs has its own;
2. **device**: one GPU, an NVIDIA RTX PRO 6000 Blackwell Server Edition, the whole card (about
   97,800 MiB, MIG off), read with `nvidia-smi --query-gpu=name,uuid,memory.total,driver_version,mig.mode.current`.
   Its virtualization mode, read from `nvidia-smi -q`, is `None` or `Pass-Through`, never a vGPU.
   Its driver is of the 575 branch or later, and the CUDA version `nvidia-smi -q` reports is at
   least the image's;
3. **image**: Docker answers, any container left by an earlier start is removed, and the archive
   loads with its configuration's digest as the image ID. A one-shot container of that image,
   named `rhi-trial-probe`, sees the same single GPU;
4. **engine**: vLLM runs in container `rhi-trial-engine`. `model/` is mounted read-only at
   `/var/lib/rhi-model`, and port 8000 is published on `127.0.0.1` only. The container has the
   image's environment (no usage statistics, `HF_HUB_OFFLINE=1`) and a bearer drawn for this
   check alone, given in the environment, never in an argument or a file. The arguments are the
   coursework pool's on the download loader, without the AWS-only `--rhi-fetch-model`. Once
   `/health` answers, the worker reads back the running image, the arguments' launch
   fingerprint, the mount and the ports. Every socket listening on port 8000 must be a loopback
   one, which covers both inference and metrics;
5. **contract**: `test_inference`, `test_health`, `test_metrics` and `test_bearer_secret`, with
   `RHI_ENGINE_URL=http://127.0.0.1:8000` and `RHI_ENGINE_NAME=vllm`. pytest's output goes
   nowhere, and only the plugin's outcome words are read. All four must pass, and the engine's
   generated-token counter must have grown;
6. **recheck**, after warm-up: the running image, fingerprint, mount, ports and listeners again,
   and every model file hashed again against the manifest.

Whatever the outcome, the worker then kills its children and removes `rhi-trial-engine` and
`rhi-trial-probe`. It tries for at most a minute, past the deadline if need be, until
`docker ps --all` lists neither. A check passes only if that removal is confirmed and the whole
check, cleanup included, ended before the deadline. The engine's generated-token counter must
read as a finite, nonnegative number, both times.

The report holds the attempt, generation, VM and challenge, `passed`, one code, the four
outcome words and whole seconds since the start. The worker signs it with its bound key. The
relay accepts it only under that key and for its own challenge, and it signs only `passed` or
`failed` into the mailbox. Codes:

| Code | Meaning |
| --- | --- |
| `passed` | Every step above held |
| `timeout` | The deadline or the plan's expiry came first, or the check, cleanup included, ended past it |
| `inputs-missing` | The index, an archive, the manifests or a model file is not there, or the runtime archive lacks a file, the interpreter or a package of step 3 |
| `inputs-unexpected` | A file the index or the manifest does not list, a malformed index, model code, or a pool that runs remote code |
| `hash-mismatch` | The index's digest, or a file's hash, is not the one expected, or a file of the runtime archive differs from the verifying checkout's |
| `revision-mismatch` | No single manifest pins the plan's revision, or the coursework pool pins another model |
| `image-mismatch` | The archive's manifest is not the plan's digest, a blob is wrong, the loader manifest is missing or names other blobs, the load failed, or the loaded image has another ID |
| `device-mismatch` | Not exactly one whole RTX PRO 6000 Blackwell Server Edition, a vGPU, or no device at all |
| `driver-incompatible` | A driver branch below 575, a CUDA version below the image's, or no CUDA version in the image |
| `container-unavailable` | Docker does not answer |
| `container-gpu` | A container of the image does not see that GPU |
| `engine-unready` | vLLM did not start or stopped before it was healthy |
| `model-mount` | The model is not mounted read-only from the bundle, alone |
| `engine-exposed` | Port 8000 is published or listening off loopback |
| `fingerprint-mismatch` | The running arguments are not the expected ones, are unknown, or run remote code |
| `target-refused` | A contract target that is missing, not loopback, or the mock; or a start for another attempt |
| `contract-failed` | A test that did not pass: failed, error, skipped, missing or reported twice |
| `engine-unused` | The tests passed, but the engine's counter did not grow, or did not read as a count |
| `image-changed`, `fingerprint-changed`, `model-changed` | The recheck after warm-up found another image, other arguments or a changed model |
| `cleanup-failed` | A container of the trial could not be confirmed removed |
| `cancelled` | The worker was stopped (SIGTERM or SIGINT) during the check |
| `worker-error` | Anything else went wrong |

### 9. Remove the bundle and its keys

Once the attempt is reconciled (expiry guide, step 8), or once both trials of a pair are:

1. delete the objects under `<attempt>/` and, if no other attempt uses it, the bucket;
2. delete the `bundle-read` key, and the `bundle-upload` key if it is still there;
3. on the operator host, remove `/opt/rhi-trial/bundle`, `/tmp/rhi-bundle-files`,
   `/tmp/rhi-staged-files`, the worker's configuration and the remotes in `rclone.conf`;
4. check at the provider that the bucket's listing under `<attempt>/` is empty, and that neither
   key works any more.

## Recover

- **`bundle verify` fails on the operator host**: the code says which input. Prepare that input
  again (Act, steps 1 to 4). A new index gives a new digest, and so a new worker configuration.
- **The staged copy fails, or its listing differs**: the upload is incomplete or was changed.
  Remove that prefix, create a new upload key and stage again (steps 5 and 6).
- **The VM never becomes ready**: the fetch or the runtime failed, and nothing logs in to see
  why. The trial fails at readiness, and its deadline and the provider-side cleanup delete the
  VM. Rehearse the user data on a CPU VM first (expiry guide, step 7), where only the device
  steps can fail.
- **A result fails**: the attempt's `result` says only `passed` or `failed`. The relay keeps the
  worker's step code, test outcomes and timings (`CheckResult.detail`) in its own state folder,
  `relay-detail.txt` (0600), and never sends them. Read the step there, then look for the cause
  offline: run `bundle verify` again on the operator host, and compare the site's GPU, driver and
  image with what step 8 requires. Then fix the
  cause, approve a new plan and run a new attempt. A failed check is never repeated on the same
  VM.

## Verify

- The offline tests of Check, step 1, pass.
- For a real trial, these are the owner's obligations, which need a GPU at the site
  (`gpu:capacity`): the relay's `result` is `passed` (expiry guide, step 8), and the bundle's
  prefix and keys are gone (step 9, item 4).
