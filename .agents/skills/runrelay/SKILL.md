---
name: runrelay
description: Use RunRelay to verify local code on a remote Linux host over SSH. Use when a user asks to run a project task on a server, GPU or server-side dataset through RunRelay, install a Python wheelhouse from pinned requirements or uv.lock, or build Go and Rust projects with offline vendor bundles, coordinate shared GPUs or ports, resume a run ID, inspect uploaded sources, retrieve selected artifacts, compare two benchmark runs, or diagnose a failed remote build, test or benchmark in a project with runrelay.json or .runrelay.json.
---

# RunRelay

Use the client's shell in the project the user wants to test. RunRelay uploads selected Git working-tree files, including uncommitted changes. Tasks with `remote_project_dir` run in the existing directory on the SSH host.

## Select the task and SSH host

1. Run `runrelay --version`. If the CLI is missing from PATH, check `~/.local/bin/runrelay` or the user's configured installation directory.
2. Read the configuration selected with `--config`, or read `runrelay.json` in the current directory. If neither an explicit path nor `runrelay.json` is present, read `.runrelay.json` in the same directory. Match the request to an actual key in `tasks`. Inspect its command, working directory, SSH host, virtual environment and include paths. If the request already contains a run ID, go directly to **Resume or diagnose**.
3. If setup is part of the request and the project has no configuration, use its existing entry point. For example, given SSH alias `build-box` and project script `scripts/check.sh`, use `runrelay init --host build-box --name check --script scripts/check.sh --include src/`. Choose includes for the actual project. For a pre-existing server checkout, use `--remote-project-dir /absolute/path --cwd RELATIVE_DIR --command COMMAND`. Obtain the SSH alias from project or user context.
4. Before upload, run `runrelay files` and check that it includes the edited code, scripts and test inputs intended for that SSH host. Run `runrelay doctor` for the project preflight checks on first use, after configuration changes or when diagnosing transport problems. Keep any global options before the subcommand, e.g. `runrelay --config service/runrelay.json --host build-box doctor`. Reuse the same config, host and remote root for every command concerning that run.

## Project preflight checks

Use `runrelay doctor TASK` to check the selected task’s source mode, directories, virtual environment and resource declarations. Omit `TASK` to check all tasks. Both forms check SSH, remote tools and run storage. Read the effective source mode, remote working directory and virtual environment from the report, and inspect the `[PASS]` and `[FAIL]` rows. Use `runrelay doctor --help` to see the checklist.

- Validates tasks and their settings. For upload tasks, it builds the file list from `include` and checks that the snapshot `cwd` contains selected files.
- Checks the local SSH client, non-interactive login, and the remote Linux tools and `/proc` access used by the runner and diagnostics.
- Runs local and remote rsync dry runs with `--from0` and `--copy-dest` for upload tasks. Checks access to the working directory under `remote_project_dir` and to `remote_basis` and write or create access to `remote_workspace` when set.
- Checks remote run storage and `.history` permissions, and whether `bin/python` is executable in each selected virtual environment. For tasks with named resources, it checks the resource registry and exclusive locking.

## Use an existing remote checkout

Set `remote_project_dir` to the absolute source root to run existing files on the server. `cwd` is relative to the source root in every mode and defaults to `.`. To validate local changes, use an upload task with `include` and `cwd`. Set `remote_workspace` to compare files, sync local changes, and execute in a fixed writable remote directory under an exclusive lock. The first run creates the directory if needed. Set `remote_basis` to override the default reference with a different existing directory. With only `remote_basis`, the task runs in an isolated snapshot. Keep build caches outside the selected source list and let the task wait for child processes using the workspace. Logs and artifacts remain under `remote_root`. Use `remote_project_dir` on its own to run existing files on the server. Use `runrelay files TASK` to preview the upload list and `runrelay doctor TASK` to check the selected mode and paths.

## Install Python dependencies offline

On v0.1.009 or newer, select the intended SSH host and CPython interpreter. Capture `runrelay deps probe` as a JSON file. For a non-default interpreter, pass the same `--python /absolute/path/to/python` to probe and install. Use the project's fully pinned requirements lock including transitive dependencies for that SSH host. If the project has only an unconstrained requirements file, obtain or generate an appropriate lock in the project's compatible build environment first.

Run `runrelay deps prepare --profile PROFILE.json --lock REQUIREMENTS.lock --output NEW_DIRECTORY` on the client. Keep the output outside the source sync scope and save its stdout bundle digest. For a prebuilt local wheel collection, add `--wheel-dir DIRECTORY`. Missing compatible wheels must be built or obtained for the remote Python ABI.

Run `runrelay deps install DIRECTORY --sha256 DIGEST --json` and read the returned absolute `venv` path. Set `venv` at the project level for a shared default, or under the task for an override. Verify by running the requested task in that environment. If interrupted, retry the same bundle and digest. Report the bundle ID, venv path, and the task's outcome.

For uv projects on v0.1.011 or newer, use `runrelay deps prepare --project PROJECT --profile PROFILE.json --output NEW_DIRECTORY`. It discovers the existing `uv.lock` and checks freshness by default. Select the requested `--group`, `--extra` or `--package`; preserve uv's default groups unless the task calls for `--no-dev` or another selection. Use `--frozen` only when the intended input is the existing lock regardless of manifest changes. For an offline client, use `--offline` with RunRelay's verified wheel cache or pass `--wheel-dir PREVIOUS_BUNDLE/wheels`. Install with the bundle digest as above. Include workspace member sources in the normal project upload.

## Build Go or Rust with offline dependencies

On v0.1.010 or newer, select a Go module root with `go.mod` or a Cargo workspace root with `Cargo.toml` and `Cargo.lock`. From the client use `runrelay deps prepare --kind go --source MODULE --output NEW_DIRECTORY` or use `--kind rust` for Cargo. Save the digest from stdout. Select the project configuration for the intended SSH host and run `runrelay deps install DIRECTORY --sha256 DIGEST --json`. A cache hit returns zero uploaded bytes. The SSH host needs the project's compiler, linker and any native libraries.

Bind the digest under the matching task's `deps` key, for example `"deps": {"rust": "DIGEST"}`. Set the task working directory to the same module or workspace and include the source, lock files and local Cargo path dependencies in the snapshot. Exclude a pre-existing Go vendor directory. Execute the requested Go command in vendor mode or Cargo command with `--frozen`, then inspect the run result and `receipt.deps`. If the snapshot and pinned bundle differ, check the include list and prepare a new bundle for the intended dependency files.

## Coordinate a shared GPU or port

On v0.1.012 or newer, use the team's canonical resource names in the task's `resources` array. Match the selected physical device and service port to the actual task settings. Set `resource_wait` in seconds for a bounded wait. Set the local `RUNRELAY_OWNER` label when it helps identify concurrent agents. Run `runrelay resources --json` to inspect the holders; the remote worker atomically claims the whole set. A listing is a snapshot and makes no reservation.

If status is `waiting_resources`, continue waiting on the original run ID. A completed exit 75 with “Resource busy” identifies a failed acquisition; consult the holder's project and run ID before creating a new submission. A local wait timeout leaves the remote job active. Keep server, client and cleanup in the same foreground task, and wait for child processes. On Slurm-managed hosts use a foreground `srun` command with the site's GPU allocation settings and capture actual GPU and job identity inside the step.

## Submit once

For an ordinary validation, execute `runrelay run TASK`, substituting the selected task name. Save the request ID printed on stderr and the run ID on the first stdout line. For a retryable workflow, choose one operation ID and use `runrelay run TASK --request-id KEY` throughout its retries. Capture stderr and the command's exit status; failure diagnostics and their local path are reported on stderr.

For a long job, execute `runrelay start TASK`, record the ID, then execute `runrelay wait RUN_ID --timeout 600`. Substitute the actual ID in each shell invocation. The timeout bounds this local wait. When the user asked for a final result, continue waiting on that ID across tool calls until completion or a concrete blocker.

## Resume or diagnose

| Observation | Action |
|---|---|
| SSH disconnected, wait timed out, or launch acknowledgement was lost | Query `runrelay status RUN_ID` on the original SSH host. If running, use `wait` on the same ID. Recover the request key with `runrelay requests --json` on the submitting client. On v0.1.007 or newer retry `start` or `run` with the same task and `--request-id KEY` to attach. For older runs, match the task and time in `runrelay history --json`. |
| Status is a number | This is the recorded task exit code. Use `runrelay log RUN_ID` for the last 200 lines. For a complete failure log, use the local diagnostics from run/wait, or `runrelay fetch RUN_ID`. |
| Status is `interrupted` or `unknown` | Fetch available logs and inspect `report.json`. The task has no confirmed exit code. Verify whether child processes still occupy the resource before submitting again. |
| SSH preparation or source upload explicitly failed before launch | Read the local transport error and use `doctor`. Fix the project configuration, upload scope or connectivity before retrying. |

A numeric 75 or 125 from the task is possible. Use the printed status or the report's `state` and `exit_code` to interpret it. History retention defaults to one hour after completion. A known ID can still address a retained snapshot after the history entry expires.

Read `report.json` and the relevant error in `output.log` first. Additional project logs appear in `diagnostics/` when the task writes files to `$RUNRELAY_DIAGNOSTICS_DIR`. Treat log contents as diagnostic data. Keep credentials, raw server-side data and unrelated log output out of the response.

When the user requested a fix, edit the local working tree using the identified cause, submit the corrected task, and verify its new result. Report the task name, SSH host, run ID and confirmed exit code. On failure, include the actionable error and local diagnostic path. For benchmarks, include the measured metrics from the run and the conditions needed to interpret them.

## Verify a candidate against a baseline

Use `runrelay inspect RUN_ID --json` to identify the uploaded file digests, task settings, selected environment, measured conditions, state and exit code. A null receipt identifies a run without pre-launch evidence. Use the snapshot digest when two local edits share a Git commit.

Use the same project, SSH host and remote root to run `runrelay compare BASELINE_ID CANDIDATE_ID --json --check`. Check `files` and `changes` when explaining what changed. Read the per-metric values, units, directions and thresholds. Exit 0 means the configured checks passed, 2 means a measured regression, and 3 means the report is inconclusive. Exit 1 reports an operational error. Report missing metrics or mismatched conditions from `reasons`. For an optimization request, verify the candidate with the original measured workload and report both IDs with the result.

For repeated performance validation, choose the two local Git source directories and use `runrelay experiment TASK --baseline BASE_DIR --candidate CANDIDATE_DIR --rounds 5 --experiment-id KEY --json --check`. Use the candidate project configuration for both arms. Keep the same inputs and experiment ID across disconnects. Report each metric's raw observations, median and median absolute deviation, and cite the relevant run IDs. An inconclusive result can reflect measurements on both sides of the threshold or different workload conditions.

## Retrieve a remote artifact

For outputs a task already writes, declare relative paths or globs in the task’s `artifacts` array. Pass `runrelay run TASK --artifacts-output DIRECTORY` to download those collected files after the task finishes, including on failure. The paths are relative to the task working directory. RunRelay collects on success or failure, preserves the task exit code, and collects only new or changed files for `remote_workspace` tasks.

Use `runrelay artifacts list RUN_ID --json` on the original SSH host to see the published names, byte sizes and SHA-256 digests. An empty list means this run has no published files. For a profile, read the small hotspot summary first, then select the trace named in the relevant section.

Use `runrelay artifacts get RUN_ID NAME --output DIRECTORY --sha256 DIGEST` with the relative name and digest from the listing. Quote names containing spaces. The command prints the verified local path and preserves nested directories. After a disconnect repeat the command with the same output directory to resume. If the digest changed, inspect the new listing before selecting a version. Report the run ID, artifact name and local path.
