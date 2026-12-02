# RunRelay

**English** · [简体中文](README.zh-CN.md)

[![CI](https://github.com/jiweibo/RunRelay/actions/workflows/test.yml/badge.svg)](https://github.com/jiweibo/RunRelay/actions/workflows/test.yml)

Edit code on macOS or Linux and run it on the Linux server that has your GPU, dataset, or build environment. With one command, RunRelay uploads selected files from your working tree over SSH, runs a task, and brings back diagnostics if it fails. Developers, Codex, and Pi use the same CLI.

Each run gets an ID and its own source directory, so you can test uncommitted changes. The server can use dependencies, models, and data already on the private network. RunRelay needs no remote daemon. A task can be as small as a Bash script or as involved as starting a model server, benchmarking it, and analyzing a trace. [vLLM and Perfetto example (Chinese)](examples/vllm/README.md)

[Requirements](#requirements) · [Installation](#installation) · [Quick start](#quick-start) · [Project preflight checks](#project-preflight-checks) · [Project configuration](#project-configuration) · [Shared GPUs and named resources](#shared-gpus-and-named-resources) · [Offline Python dependencies](#offline-python-dependencies) · [Offline Go and Rust builds](#offline-go-and-rust-builds) · [Existing remote checkouts](#existing-remote-checkouts) · [Runs and diagnostics](#runs-and-diagnostics) · [Downloading artifacts](#downloading-artifacts) · [Performance experiments](#performance-experiments) · [Codex and Pi](#codex-and-pi) · [Contributing](#contributing)

## Requirements

The **client** runs RunRelay and needs Python 3.8+, Git, the OpenSSH client, and rsync. The online installer also needs curl and access to GitHub. If you edit on a Mac and run on an Ubuntu GPU server, follow the macOS client steps on the Mac and the Ubuntu server steps on the GPU host.

### macOS client

macOS includes the OpenSSH client and curl. If you use Homebrew, install Python, Git, and rsync and put Homebrew first on the current shell's search path. [Install Homebrew](https://brew.sh/)

```sh
brew install python git rsync
export PATH="$(brew --prefix)/bin:$PATH"
python3 --version
command -v rsync
```

Check the Python version and confirm that `command -v rsync` prints the Homebrew path. If your existing tools meet the requirements, continue to installation.

### Ubuntu client

On the machine where you edit code and submit tasks, install these packages. The commands work on Ubuntu 22.04 and 24.04. The installer uses curl and the CA certificates to download over HTTPS.

```sh
sudo apt-get update
sudo apt-get install python3 git openssh-client rsync curl ca-certificates
```

### Ubuntu server

Install these packages on the machine that runs your tasks. You can use an internal Ubuntu mirror on a restricted network and reuse an existing SSH service.

```sh
sudo apt-get update
sudo apt-get install openssh-server bash rsync coreutils findutils util-linux
```

`coreutils` supplies `nohup`, `sha256sum`, `stat`, and `dd`. `findutils` supplies GNU `find`, and `util-linux` supplies `flock`. The SSH user needs read access to `/proc` and write access to a run directory on a filesystem that supports file locks and atomic directory renames. Install any Git tools, Python environments, GPU drivers, or model servers that your tasks use.

Source uploads need rsync with `--from0` and `--copy-dest` on both ends. After creating `runrelay.json`, run `runrelay doctor` for the [project preflight checks](#project-preflight-checks).

## Installation

Run this on the **client**. The public installer works without a GitHub account. You can also use it to upgrade versions older than `v0.1.013`.

```sh
curl -fsSL https://raw.githubusercontent.com/jiweibo/RunRelay/main/install.sh | sh
```

The default destination is `~/.local/bin/runrelay`. If needed, add it to your shell's search path with `export PATH="$HOME/.local/bin:$PATH"` and check `runrelay --version`. The installer verifies the download and runs the version command before atomically replacing the executable.

To choose another directory, export `RUNRELAY_INSTALL_DIR` before installation. To pin the CLI to a commit SHA or select a branch, export `RUNRELAY_REF` (default `main`). On an offline client with a copy of the source, run `mkdir -p "$HOME/.local/bin" && install -m 755 runrelay "$HOME/.local/bin/runrelay"` from the source directory.

### Update the CLI

From `v0.1.013` onward, run `runrelay update` on the client. To install the CLI from a specific GitHub branch, tag, or commit, use `runrelay update --ref REF`. The ref defaults to `RUNRELAY_REF` if set, or `main` otherwise. For authenticated downloads the updater uses `GH_TOKEN` or `GITHUB_TOKEN`, like the installer.

The updater replaces the executable you invoked and preserves its permissions. It verifies the download and runs the candidate's `--version` before replacing the file atomically. An identical download leaves the executable in place.

## Quick start

This CPU-only smoke test checks the upload, remote execution, and failure diagnostics. Replace `build-box` with a host alias from your `~/.ssh/config`. Verify the host fingerprint on the first connection.

```sh
ssh build-box 'uname -s'
ssh -o BatchMode=yes build-box true
```

Create a temporary Git working directory on the client. You can leave both the script and its input uncommitted.

```sh
demo=$(mktemp -d)
cd "$demo"
git init -q
cat > check.sh <<'SH'
read -r actual < input.txt
if [[ "$actual" != ready ]]; then
    echo "Expected ready, got <$actual>" >&2
    exit 7
fi
echo 'check passed'
SH
echo ready > input.txt
runrelay init --host build-box --project first-run --name smoke --script check.sh --include input.txt
runrelay files
runrelay doctor
rid=$(runrelay run smoke)
runrelay log "$rid"
```

If the log shows `check passed`, the server ran the script and read the input you uploaded. Change the input to exercise the failure path.

```sh
echo pending > input.txt
runrelay run smoke
```

The CLI now exits with code `7`. Standard error shows `Expected ready, got <pending>` and the local diagnostics directory. Open `output.log` there for the full run output.

## Project preflight checks

Run `runrelay doctor` to check all tasks before the first run or after changing the host, tasks, or environment. Use `runrelay doctor unit` to check one task. Task-specific checks use only that task's source mode, directories, virtual environment, and resource declarations. Both forms check the SSH host, remote tools, and run storage. Use `runrelay doctor --help` for the checklist in your terminal.

The report shows each selected task's source mode, remote working directory, and effective virtual environment. For rsync snapshots, `<run_id>` marks the directory that a later run will allocate. Each check performed is marked `[PASS]` or `[FAIL]`. A failed check makes the command exit with code 1.

- **Project configuration.** Validates task settings such as commands, working directories, and environment variables. For upload tasks, it builds the source file list from `include` and checks that a configured `cwd` contains selected files.
- **SSH and Linux tools.** Checks for the local SSH client and opens a non-interactive session. It checks the remote tools used to run tasks, record results, and retrieve diagnostics, including Bash, GNU utilities, `flock`, and access to `/proc`.
- **Source preparation.** For uploads, runs an rsync dry run with `--from0` and `--copy-dest` on both ends. Checks access to the working directory under `remote_project_dir` and to any `remote_basis` reference. For `remote_workspace`, also checks the permissions to write or create it.
- **Storage and task environment.** Checks permissions for remote run storage and its `.history` directory, and verifies that `bin/python` is executable in the virtual environments selected by the tasks. If tasks declare named resources, it checks access to the resource registry and that the registry enforces exclusive locking.

## Project configuration

`runrelay init` creates `runrelay.json` in the current directory by default. To write to a different path, use `runrelay --config PATH init ...`.

When reading project configuration, RunRelay uses the path supplied with `--config` and reports any error with that file directly. With no `--config`, it tries `runrelay.json` in the current directory. If that file is missing, it tries `.runrelay.json` in the same directory.

Set `host` to an alias from `~/.ssh/config`. Define file selection, tasks and their environments in `runrelay.json`. This example runs pytest on the server. [Configuration template](runrelay.json.example)

```json
{
  "project": "service-dev",
  "host": "build-box",
  "venv": "/opt/venvs/service",
  "include": ["services/api/", "scripts/"],
  "tasks": {
    "unit": {
      "cwd": "services/api",
      "command": ["python", "-m", "pytest", "-q", "tests"],
      "env": {"DATASET": "sample"}
    },
    "check": {"venv": "/opt/venvs/tools", "command": ["bash", "scripts/check.sh"]}
  }
}
```

| Setting | Behavior |
| --- | --- |
| `project`, `host` | The project name identifies its remote storage. `host` selects the SSH alias. |
| `include` | Git pathspecs relative to the configuration directory select tracked files and new files that Git does not ignore. Preview the upload with `runrelay files`. |
| `tasks` | Bash evaluates command strings. A `command` array passes each argument literally. `cwd` is relative to the source root and defaults to `.`. The source root is the uploaded snapshot, the configured `remote_workspace`, or the existing `remote_project_dir`. Tasks should wait for their children and return the actual exit code. |
| `env`, `venv` | Top-level values apply across the project. A task can override individual `env` keys or set its own `venv` to an absolute Linux path. Task-level `venv: null` skips virtual environment setup. RunRelay prepends the selected environment's `bin` to `PATH` before applying task-level `env`. |
| `remote_root`, `history_retention` | Set at the project level. The default root is `~/.runrelay`. Completed runs stay in the history index for `1h` by default. Use a positive number of seconds or a duration such as `30m` or `7d`. |
| `inspect_env`, `metrics` | List environment variables to record and define each metric's unit, direction, and tolerance. Commands and selected variables are stored in plain text. Keep credentials out of both. |

Use `runrelay --host build-staging run unit` to change the SSH alias for a single invocation. To use different environment paths or settings on a second server, select a separate project configuration with `--config`. When querying a previous run, use the same SSH host, project and remote root.

## Shared GPUs and named resources

Since v0.1.012, tasks from different projects, terminals, or agents can reserve GPUs, ports, and other named resources on a single Linux host. A task starts its command once it holds every resource it requested. This example reserves GPU 0 and the server port, waiting up to 120 seconds. You can also pass `--resource gpu0 --resource port:18901 --resource-wait 120` to `runrelay init`.

```json
{
  "tasks": {
    "bench": {
      "command": ["bash", "scripts/benchmark.sh"],
      "env": {"CUDA_VISIBLE_DEVICES": "0", "PORT": "18901"},
      "resources": ["gpu0", "port:18901"],
      "resource_wait": 120
    }
  }
}
```

```sh
rid=$(RUNRELAY_OWNER=perf-agent-a runrelay start bench)
runrelay --host build-box resources --json
runrelay status "$rid"
runrelay wait "$rid" --timeout 900
```

- **See who holds a resource.** `runrelay resources` prints the resource, owner, SSH user, project, task, run ID, and acquisition time. `--json` also includes the request ID and remote run directory. Pass `--host` before `resources` to query outside a project. For a shared registry, pass `resources --resource-dir PATH` as well. `RUNRELAY_OWNER` defaults to the client username and can identify the person or agent to contact.
- **Choose how long to wait.** With the default `resource_wait` of `0`, a conflict ends the run with exit code `75` before the command starts. The log identifies the holder and run ID. A positive value sets the remote wait in seconds. A run in `waiting_resources` keeps its ID and holds none of the requested resources. Waiters poll, so acquisition order can vary. `wait --timeout` limits the local wait. You can resume waiting on the same ID. If a run has already ended in a conflict, use a fresh request ID to retry.
- **Release resources.** The remote worker uses Linux `flock` to hold the whole set. A running task keeps its lock across SSH disconnects. The kernel releases the lock when the last process holding its file descriptor closes it. The next query or acquisition cleans up idle records. Locks have a lifetime independent of history retention. Leave a live task's lock files in place to preserve mutual exclusion.
- **Choose the registry.** The default is `~/.runrelay/.resources/<boot-id>/` under the remote login account. Projects using the same account and host coordinate even across SSH aliases and different `remote_root` settings. To coordinate across accounts, point each project's `resource_dir` at the same host-local directory. Coordination covers RunRelay tasks that use the same registry and declare matching names.

**Sharing across SSH accounts.** An administrator can create a dedicated directory for an existing, trusted Unix group such as `gpu-team`. It must be group-writable and support `flock`. The setgid bit makes new locks inherit the group. Set `resource_dir` to that directory in each project. Project source, logs, and virtual environments stay under each project's own `remote_root`.

```sh
# On the server, once, as an administrator
sudo install -d -o root -g gpu-team -m 2770 /var/lib/runrelay-gpu-locks

# On each client
runrelay --host gpu-box resources --resource-dir /var/lib/runrelay-gpu-locks --json
```

**Benchmarking on a shared GPU**

1. Agree on one name per device. Use `nvidia-smi -L` to map GPUs to stable UUIDs, use a key such as `gpu:<UUID>` across the team, and set `CUDA_VISIBLE_DEVICES` to the matching device. Keys are case-insensitive, but `gpu0` and `gpu:<UUID>` identify separate resources. The task is responsible for selecting the GPU and binding the port. Use `nvidia-smi` and `ss -ltn` before benchmarking to check for other GPU users and listeners.
2. Keep server startup, warmup, load generation, profiling, and cleanup in one foreground task. Declare every GPU and port together. Use `trap` to stop the server you started and `wait` for it to exit. For multi-GPU tasks, list each card. If full-GPU and MIG workloads share a host, agree on a common physical-GPU key for benchmarks that require the whole card and any workloads that could interfere.
3. Match the physical GPU, driver, power settings, concurrency, input lengths, and warmup across baseline and candidate. Record the device and workload in `inspect_env` or metric `conditions`. Run profiling separately from timed measurements, then use `experiment` for repeated pairs. `inspect --json` records the requested resources under `receipt.resources`. If the runs use different resource sets or registries, `compare` reports an inconclusive comparison.

**Slurm clusters.** On a host allowed to submit jobs, run `srun` in the foreground as the RunRelay task. Start the server and client inside the same Slurm job step so Slurm sets GPU visibility. This task uses a scheduler allocation and needs no claim on the login node's `gpu0`.

```json
{
  "tasks": {
    "bench-slurm": {
      "command": ["srun", "--nodes=1", "--ntasks=1", "--gres=gpu:1", "--time=00:20:00", "bash", "scripts/benchmark.sh"]
    }
  }
}
```

Supply the partition and account required by your site. The compute node needs access to the uploaded snapshot, virtual environment, data, and diagnostics directory. Record `SLURM_JOB_ID`, the node name, and the actual GPU UUID inside the job step. Use a site-assigned or reserved port. For tightly controlled comparisons, request an exclusive node if site policy permits. Foreground `srun` returns the job's exit code to RunRelay. A script that exits immediately after a background submission records only the submission result. [Slurm srun documentation](https://slurm.schedmd.com/srun.html)

## Offline Python dependencies

Since v0.1.009, you can prepare a wheelhouse on a connected macOS or Linux client for a Linux CPython server with restricted network access. The interpreter running RunRelay on the client needs pip 22+. The server needs CPython 3.8+, pip 22+, and working `venv` and `ensurepip` modules to create a virtual environment with pip. For Ubuntu's default Python, install `python3-pip` and `python3-venv` from an internal mirror if necessary. Run `python3 -m pip --version` on each end to check the selected interpreter.

This example installs `idna` on the `build-box` host from the quick start and checks its version in a task. Keep the wheelhouse outside the source upload. For a real project, use a dependency lock for the server’s Python environment.

```sh
printf 'idna==3.10\n' > wheelhouse-example.lock
runrelay deps probe > linux-python.json
bundle_id=$(runrelay deps prepare --profile linux-python.json \
  --lock wheelhouse-example.lock --output ../wheelhouse-idna)
env_path=$(runrelay deps install ../wheelhouse-idna --sha256 "$bundle_id")

# Use the installed environment as the project default.
runrelay --config wheel-check.json init --host build-box --venv "$env_path" --name check \
  --include wheelhouse-example.lock --command 'python -m pip show idna'
rid=$(runrelay --config wheel-check.json run check)
runrelay --config wheel-check.json log "$rid"
```

- **Save the remote Python profile.** `deps probe` records the remote architecture, Python version, SOABI, libc, and compatible wheel tags. It uses the project-level `venv/bin/python` if configured, otherwise `python3`. To select a different interpreter, pass the same `--python /absolute/path/bin/python` to `probe` and `install`. You can move the JSON to another connected machine for `prepare`. Omit `--profile` to probe the project's SSH host when preparing.
- **Prepare the wheels.** Use a pip requirements file that pins every applicable dependency, including transitive ones, as `name==version`. Extras, environment markers, and one or more SHA-256 hashes per entry are supported. If you use hashes, supply them for all active entries. RunRelay evaluates markers using the Python profile, checks wheel metadata, and verifies that dependencies are present. Use your client's configured pip indexes or pass `--wheel-dir /local/wheels` to select entirely from local files. For source-only distributions, build a wheel in a compatible Linux environment first. The server provides system dependencies such as CUDA drivers and shared libraries.
- **Install and retry.** `prepare` prints the SHA-256 of the bundle manifest. `install` sends missing wheels over SSH, verifies their digests, then runs `pip install --no-index --require-hashes` and `pip check` in a dedicated virtual environment. On success, stdout contains only the absolute path to the remote environment. Set the project or task `venv` to that path.
- **Reuse the cache.** `runrelay deps install ../wheelhouse-idna --json` reports `venv`, `reused`, `uploaded_wheels`, and `uploaded_bytes`. Projects under the same remote account and `remote_root` share wheels by SHA-256. A retry skips complete wheels. The same bundle and interpreter can reuse an installed environment. The cache lives under `<remote_root>/.deps/wheelhouse/` and is independent of history retention. Treat installed environments as read-only. When dependencies change, prepare a new bundle in a fresh output directory and install it.

### Prepare a wheelhouse from a uv project

Since v0.1.011, you can prepare dependencies directly from `pyproject.toml` and `uv.lock`. In addition to the wheelhouse requirements above, the client needs a version of uv that supports `uv export --format pylock.toml`. On macOS, use `brew install uv`. The server uses Python, pip, and venv. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

Run the following in a project configured for RunRelay. With no `--lock`, RunRelay searches upward from the current directory for `uv.lock`. Use `--project DIR` to select a project or `--lock path/to/uv.lock` to select the file explicitly. Create or update the lock with `uv lock`.

```sh
# Save the remote Python version, ABI, and compatible wheel tags.
runrelay deps probe > linux-python.json

# Use the existing uv.lock to prepare runtime dependencies for the server.
bundle_id=$(runrelay deps prepare --locked --no-dev \
  --profile linux-python.json --output ../uv-wheels)

# Install offline on the server. Use the returned venv path in your project or task configuration.
runrelay deps install ../uv-wheels --sha256 "$bundle_id" --json
```

| Goal | Options |
| --- | --- |
| Use the project's default groups | Omit group options. uv selects the project's default groups, which usually include `dev`. |
| Select extras, groups, or a workspace member | Use options such as `--extra cuda --group test`, `--only-group docs`, or `--package worker --no-dev`. RunRelay passes the selection to `uv export`. You can repeat `--group` and `--extra`. |
| Check that the lock is current | The default, `--locked`, fails if the lock and project manifest disagree. Use `--frozen` to export the existing lock without checking freshness. |
| Prepare on an offline client | Use `--offline`. RunRelay caches wheels downloaded over HTTP(S) by SHA-256 in `$XDG_CACHE_HOME/runrelay/uv-wheels` (default `~/.cache/runrelay/uv-wheels`). You can also supply an existing wheelhouse with `--wheel-dir ../uv-wheels/wheels`. Errors identify the wheel that is missing or failed verification. |

RunRelay selects wheels for the remote Python version, Linux architecture, and ABI from uv's export. It uses pip to fetch the locked wheel URLs and verifies their SHA-256 hashes. For authenticated downloads, configure the host in the client's `.netrc` or supply the wheels with `--wheel-dir`. For local find-links sources, uv computes hashes during export. The manifest records the original `uv.lock` digest and group selection. Install the result with `deps install` to use the same remote cache.

The project and its workspace members travel with the source. Each selected third-party dependency needs a compatible wheel. For Git, source-only, or external directory dependencies, build wheels in a compatible environment and lock them as project sources. RunRelay keeps complete wheel files in its own client cache, separate from uv's cache.

## Offline Go and Rust builds

Since v0.1.010, a connected client can use Go or Cargo to vendor third-party source dependencies. Upload the bundle once over SSH and reuse it across tasks. Compilation takes place on the Linux server, so the client and server may use different CPU architectures.

**Toolchains.** The client needs Go 1.18+ for Go modules or a version of Cargo supporting `cargo vendor` for Rust projects. The server needs the Python 3.8+ standard library to receive bundles, plus the project's Go or Rust toolchain, linker, and system development libraries. On macOS, use `brew install go` or `brew install rust`. Ubuntu provides `golang-go` or `cargo rustc build-essential`. Check versions against `go.mod`, the Rust edition, or `rust-toolchain.toml`.

**Prepare and upload.** Run the relevant pair of commands from the directory containing the RunRelay project configuration. Set `--source` to the Go module root or to the Rust workspace root containing `Cargo.lock`. Preparation alone works from any directory without SSH. Choose a new output directory outside the source upload.

```sh
# Go project
go_id=$(runrelay deps prepare --kind go --source . --output ../go-bundle)
runrelay deps install ../go-bundle --sha256 "$go_id" --json

# Rust project
rust_id=$(runrelay deps prepare --kind rust --source . --output ../rust-bundle)
runrelay deps install ../rust-bundle --sha256 "$rust_id" --json
```

**Attach a bundle to a task.** Copy the `bundle_id` from the installation result into the task's `deps` field. The two task entries below work independently. If the module or workspace is in a subdirectory, set the task's `cwd` to it. Include the source, manifests, lock files, and local Rust path dependencies in `include`.

```json
{
  "tasks": {
    "go-test": {
      "deps": {"go": "<go_id>"},
      "command": ["go", "test", "-mod=vendor", "./..."]
    },
    "rust-build": {
      "deps": {"rust": "<rust_id>"},
      "command": ["cargo", "build", "--frozen"]
    }
  }
}
```

Submit with `runrelay run go-test` or `runrelay run rust-build`. Inspect `receipt.deps` in `runrelay inspect RUN_ID --json` to see which bundle the task used.

| | Go | Rust |
| --- | --- | --- |
| Bundle contents | Runs `go mod vendor` for a single `go.mod` and binds the bundle to `go.mod` and `go.sum` when present. Prepare each module separately in a `go.work` workspace. Rebuild the bundle when a local `replace` dependency changes. | Runs `cargo vendor --locked` against `Cargo.lock` and saves Cargo's generated source replacement configuration. Supports registry and Git dependencies. |
| Remote build | Checks the manifests, places `vendor/` in the task's module directory, and sets `-mod=vendor`, `GOPROXY=off`, `GOWORK=off`, and `GOTOOLCHAIN=local`. Exclude any existing `vendor/` from the source upload. | Checks the root `Cargo.toml` and `Cargo.lock`, creates a per-run `CARGO_HOME`, and enables offline mode. `--frozen` fails if the build would change the lock file. Workspace members and path dependencies travel with the source. |

If the project's own `.cargo/config.toml` points at an internal mirror on the client network, run `cargo --config "$CARGO_HOME/config.toml" build --frozen` in the task shell so the per-run source replacement takes precedence.

Installing the same ID again under the same account and `remote_root` returns `reused: true` and `uploaded_bytes: 0`. After a lock file changes, prepare and install the new bundle and update the task's ID. A new ID requires the full archive. If interrupted, rerun the install. RunRelay publishes the bundle under `<remote_root>/.deps/vendor/` after verifying the SHA-256 and unpacking it. Each build uses its own copy. Filesystems with reflink support can share the underlying data blocks. The cache is independent of run history retention.

## Existing remote checkouts

Use `remote_project_dir` as the source root for a task that runs directly on an existing checkout. You can create this config in any client directory.

```sh
runrelay init --host build-box --project app-on-server --name unit \
  --remote-project-dir /srv/git/app --cwd services/api --command 'python -m pytest -q tests'
runrelay doctor
runrelay run unit
```

To add the same task to an existing `runrelay.json`, place this entry under `tasks`.

```json
"unit": {
  "remote_project_dir": "/srv/git/app",
  "cwd": "services/api",
  "command": ["python", "-m", "pytest", "-q", "tests"]
}
```

`remote_project_dir` takes an absolute Linux path. This task runs in `/srv/git/app/services/api` against the existing files, including uncommitted changes on the server. Omitting `cwd` runs from `/srv/git/app`. RunRelay skips the source upload and keeps the run ID, logs, diagnostics, and artifacts under `remote_root`.

`inspect` records the remote source root and the relative `cwd`. The shared directory may change between runs, so `compare` reports an inconclusive verdict for these runs and `experiment` requires snapshot-based tasks.

### Reuse files from a remote directory

An upload task with `remote_basis` alone uses that directory as an rsync reference and runs from a separate source snapshot each time. The reference can be a Git checkout or any directory with the same layout as the local project. RunRelay compares file contents and copies matching files on the server. The local `include` list still controls which files go into the snapshot, and `cwd` is relative to that snapshot. Keep the reference directory stable during transfer. RunRelay also checks its latest saved upload snapshot when available.

```sh
runrelay init --host build-box --name unit --remote-basis /srv/git/app \
  --include services/api/ --cwd services/api --command 'python -m pytest -q'
runrelay run unit
```

Use `remote_project_dir` on its own for tasks that run existing server files. A project can mix tasks that use different modes.

### Synchronize and run in a fixed remote directory

Set `remote_workspace` on an upload task to compare files, apply updates, and run in the same remote directory. Optionally set `remote_basis` to use a different reference directory. `remote_workspace` is a writable absolute Linux directory outside the project's RunRelay storage. The first run creates any missing directories on the path. `cwd` is relative to that directory and defaults to its root. For example, `serve` below always runs in `/srv/dev/app/services/api`.

```json
{
  "project": "app",
  "host": "gpu-lab",
  "include": ["services/api/", "shared/"],
  "tasks": {
    "serve": {
      "remote_workspace": "/srv/dev/app",
      "cwd": "services/api",
      "command": ["bash", "./start.sh"]
    }
  }
}
```

When initializing a project, pass `--remote-workspace PATH`. Add `--remote-basis PATH` to override the reference. Run `runrelay doctor serve` to confirm the working directory and the permissions to write or create it. A new submission prints both `Remote run directory` for logs and artifacts and `Remote task working directory` for the configured execution path. `runrelay log RUN_ID` shows the physical execution path as `Task working directory`.

RunRelay stages each submission separately, then uses rsync to apply content changes to the fixed directory. It removes previously synchronized files that are absent from the current file list. Build directories and caches outside that list persist. Keep caches out of `include` or Git-ignore untracked cache files. Logs, diagnostics, and artifacts remain under `remote_root/<project>/<run_id>`.

RunRelay locks the physical workspace from the update through the end of the foreground command. Later tasks wait for the lock. The command should wait for any child processes that use the workspace. A sync failure exits with code 125. By default, the workspace is the reference. If it is missing, the first run creates it and syncs from an empty reference. A separate `remote_basis` directory must already exist. Reading the workspace as a reference waits for any running task to release the lock. Leave the lock and file list in `.runrelay-sync/` intact. Coordinate separately with commands that access the directory directly, including tasks using `remote_project_dir`.

## Runs and diagnostics

| Goal | Command |
| --- | --- |
| Run a task, wait, and download diagnostics on failure | `runrelay run TASK` |
| Submit now and wait later | `runrelay start TASK`, then `runrelay wait RUN_ID --timeout 600` |
| Check status, get the exit code, or read the last 200 log lines | `runrelay status RUN_ID`, `runrelay result RUN_ID`, `runrelay log RUN_ID` |
| Download a diagnostics snapshot | `runrelay fetch RUN_ID --output ~/run-errors` |
| List completed and active runs on the server | `runrelay history --json` |
| List submission requests saved on this client | `runrelay requests --json` |
| Inspect uploaded file digests, task settings, status, and metrics | `runrelay inspect RUN_ID --json` |

**Recovering after a disconnect.** Give an expensive run a request ID, for example `runrelay run bench --request-id gpu-check-42`. If the launch acknowledgement is lost, retry the same command with the same host, project, remote root and task to reconnect to the published run. If the upload never finished, the retry uploads from the current local working tree. Use a new request ID for an intentional new run. By default, RunRelay generates a request ID and writes it to stderr. The run ID is printed on stdout. After `start` or `run` confirms the submission, stderr shows the absolute remote run directory as `Remote run directory: HOST:/path/to/run`. `wait --timeout` limits how long the client waits, so you can reconnect to the background task later.

**Results and logs.** A numeric `status` is the remote exit code. `result` returns that code. While `status` is `running` or `waiting_resources`, `result` returns 75. For `interrupted` or `unknown`, it returns 125 because the remote exit code is unconfirmed. On failure, `run` and `wait` print the log tail and local diagnostics path to stderr. The download includes `output.log` and `report.json`, plus metadata and the exit record when available.

Tasks can write additional logs to `$RUNRELAY_DIAGNOSTICS_DIR`. RunRelay downloads up to 12 top-level regular files in filename order. Names must match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. It keeps up to the last 1 MiB of each. `report.json` records original and downloaded sizes.

**Storage and retention.** The default remote source path is `~/.runrelay/<project>/<run-id>/src/`. When you run `history` or submit a new task, RunRelay prunes expired history index entries for that project. The default one-hour clock starts when the task finishes. You manage the run directories, logs, and profiles. After an index entry expires, a known run ID can still be queried while its directory exists. The remote `.requests/` directory stores retry bindings separately. Local requests default to `~/.local/state/runrelay/` and diagnostics to `~/.cache/runrelay/<host>/<project>/`, following `XDG_STATE_HOME` and `XDG_CACHE_HOME` respectively.

| Symptom | What to check |
| --- | --- |
| `doctor` reports an SSH login failure | Run `ssh -o BatchMode=yes build-box true` using the same host alias. Check the host fingerprint and the keys loaded in ssh-agent. |
| `doctor` reports unsupported rsync options | Check `rsync --version` and `PATH` on the affected host. RunRelay uses the rsync available in the remote SSH session. |
| Local changes appear to be missing | Check the upload list with `files` and the file digests with `inspect RUN_ID --json`. For a Python task, print the imported module's `__file__` to see which copy ran. |

## Downloading artifacts

Since v0.1.008, tasks can publish reports, build outputs, and profiling traces to `$RUNRELAY_ARTIFACTS_DIR`. Each run gets its own directory. `run`, `wait`, and `fetch` retrieve diagnostics. Use `artifacts get` for individual artifacts or `run --artifacts-output` for outputs collected by the task configuration.

Set `artifacts` in a `runrelay.json` task to collect outputs when its command exits. For example, this task keeps the paths of its report and traces relative to `benchmarks/`.

```json
{
  "cwd": "benchmarks",
  "command": ["bash", "./run.sh"],
  "artifacts": ["results/summary.json", "traces/**/*.json.gz"]
}
```

- Paths and globs are relative to the task's effective working directory. `*` matches within one path component and `**` can span directories. RunRelay collects regular files and skips hidden paths, symlinks, and files reached through symlinks. An unmatched pattern can leave the listing empty.
- Collection also runs after task failure and preserves the command's exit code. Collection errors are recorded in the run log. Artifacts published explicitly by the task take precedence at matching paths.
- For `remote_workspace` tasks, RunRelay collects only matches created or changed by the command. It records file state after synchronization and finishes collection before releasing the workspace lock.

Use `runrelay run bench --artifacts-output ./downloads` to download configured artifacts after a successful or failed run. For example, `results/summary.json` goes to `./downloads/results/summary.json`. A failed download leaves other files eligible for transfer and preserves any different local file at the destination. A failed task keeps its exit code. If only the download fails, the CLI exits with code 1. Use `--output` for diagnostic bundles.

To publish while the task is still running, write directly into `$RUNRELAY_ARTIFACTS_DIR`. Write to a hidden temporary file and rename it when complete.

```sh
mkdir -p "$RUNRELAY_ARTIFACTS_DIR/reports"
cp report.json "$RUNRELAY_ARTIFACTS_DIR/reports/.summary.tmp"
mv "$RUNRELAY_ARTIFACTS_DIR/reports/.summary.tmp" "$RUNRELAY_ARTIFACTS_DIR/reports/summary.json"
```

On the client, list artifacts by run ID and download the file you need. The JSON list is sorted by name and includes each file's relative path (`name`), byte count (`size_bytes`), and `sha256`. The server computes digests on first access and can reuse cached values on later queries. You can query successful and failed runs. Older runs without an artifacts directory return an empty list.

```sh
runrelay artifacts list "$rid" --json
runrelay artifacts get "$rid" reports/summary.json --output ./downloads
```

- **Select a file.** The example saves the verified file at `./downloads/reports/summary.json` and prints its local path. The default output directory is `~/.cache/runrelay/<host>/<project>/<run-id>/artifacts/` and respects `XDG_CACHE_HOME`. The local destination must support file locks and hard links, as APFS and ext4 do. Listings include regular files and skip symlinks and dot-prefixed paths.
- **Resume a transfer.** Retry the same `get` command with the same output directory to continue from the saved byte offset. Partial data lives in a hidden `.runrelay-*.part` file beside the destination. RunRelay verifies the total length, SHA-256, and SSH exit status before publishing the file. If the remote content changes, the new digest triggers a fresh download. You can remove abandoned partial files once there is no active download to resume.
- **Pin a version.** Add `--sha256 "$digest"` to request the version from a previous listing. If the destination already has that digest, the CLI prints its path. If the same name holds different content, choose another output directory.

## Performance experiments

A task can publish up to 1 MiB of measurements in `$RUNRELAY_DIAGNOSTICS_DIR/metrics.json`. Write an object of numeric values, or include measurement conditions such as the dataset version and batch size. Write to a temporary file and rename it once complete.

```sh
printf '%s\n' '{"values":{"throughput":1200},"conditions":{"dataset":"sample-v2","batch":8}}' \
  > "$RUNRELAY_DIAGNOSTICS_DIR/metrics.tmp"
mv "$RUNRELAY_DIAGNOSTICS_DIR/metrics.tmp" "$RUNRELAY_DIAGNOSTICS_DIR/metrics.json"
```

Define metric rules at the top level of the project configuration. The following rule allows throughput to fall up to 3% below the baseline. For latency, use `"direction": "lower"`. Before the task starts, its receipt records SHA-256 digests of uploaded files so you can distinguish two uncommitted working trees at the same Git commit.

```json
{
  "inspect_env": ["CUDA_VISIBLE_DEVICES"],
  "metrics": {
    "throughput": {"unit": "items/s", "direction": "higher", "max_regression_pct": 3}
  }
}
```

- **Compare existing runs.** `runrelay compare BASELINE_ID CANDIDATE_ID --json --check` shows differences in files, commands, environment, measurement conditions, and individual metrics. With `--check`, exit codes are 0 for a pass, 2 for a confirmed regression, 3 for an inconclusive comparison, and 1 for an operational error.
- **Run paired trials.** The command below snapshots the selected files from two local working trees and uses the same project configuration and metric rules for both. It runs five pairs sequentially, reversing the order in alternating rounds. The report includes run IDs, raw values, medians, and median absolute deviations (MAD). A verdict requires at least three complete, comparable pairs. If measurements for the same metric fall on both sides of its threshold, the result is inconclusive. After a disconnect, resume with the same inputs and experiment ID.

```sh
runrelay experiment bench --baseline ../project-baseline --candidate . \
  --rounds 5 --experiment-id scheduler-test-01 --json --check
```

The vLLM example includes server startup, warmup, load generation, trace collection, and Perfetto SQL. You can replace its workload with your own benchmark. [vLLM and Perfetto example (Chinese)](examples/vllm/README.md)

## Codex and Pi

Install the shared skill on the client that runs RunRelay. If you already have the CLI, use the command below. From a source checkout, you can copy the same file directly. [RunRelay skill](.agents/skills/runrelay/SKILL.md)

```sh
(
  set -e
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT
  curl -fsSL https://raw.githubusercontent.com/jiweibo/RunRelay/main/.agents/skills/runrelay/SKILL.md -o "$tmp"
  mkdir -p "$HOME/.agents/skills/runrelay"
  install -m 644 "$tmp" "$HOME/.agents/skills/runrelay/SKILL.md"
)
```

Start a new Codex session in a project with a RunRelay configuration, or run `/reload` in Pi. Use a task name defined in that project.

- **Codex** `$runrelay Run unit. If it fails, fetch the error, fix it, and rerun the test.`
- **Pi** `/skill:runrelay Run unit and report the run ID and result.`

## Contributing

Open an issue for a bug report or feature discussion. For a bug, include `runrelay --version`, the client and server operating systems, the command to reproduce it, and redacted error output. Before submitting a pull request, run the checks below from the repository root. [Issues](https://github.com/jiweibo/RunRelay/issues) · [Pull requests](https://github.com/jiweibo/RunRelay/pulls)

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tools/package.py --output-dir ../dist
```

Versions use `v0.1.xxx`. The packaging command produces `runrelay-v0.1.xxx.zip`. On Linux, install an OpenSSH server, rsync, Python pip and venv, libseccomp2, uv, Go, Cargo, rustc, and a C linker to run `bash tests/loopback.sh`. Its temporary loopback SSH server exercises transfers, diagnostics, submission recovery, and paired experiments. It also verifies wheelhouse installation, offline Go and Rust builds, and cache reuse with network access blocked for the build processes. macOS CI covers project setup, file selection, Linux wheel selection, and Go and Rust bundle preparation. [CI workflow](.github/workflows/test.yml)

**License.** The repository does not currently declare an open-source license.
