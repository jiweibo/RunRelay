# RunRelay

RunRelay 让你在 macOS 或 Linux 上编辑 Git 项目，在另一台 Linux 服务器上执行任务。它通过 SSH 和 rsync 上传选定文件，在独立目录运行已有的 Bash 命令或脚本，并在失败时把日志取回本机。开发者、Codex CLI 和 Pi 都可以使用同一套命令。远端可以只开放 SSH，运行任务所需的工具和数据由项目提供。

## 安装和连接

在办公网的 Mac 或 Linux 客户端运行安装命令。安装器需要 Python 3.8+，默认将 CLI 写入 `~/.local/bin/runrelay`。重复运行同一命令即可升级，无需 sudo。

**公开仓库**可直接通过 curl 安装：

```sh
curl -fsSL https://raw.githubusercontent.com/jiweibo/RunRelay/main/install.sh | sh
```

**私有仓库**需要有本仓库 Contents 读取权限的 GitHub 凭据。先在本机导出 `GH_TOKEN`（已登录 GitHub CLI 时可用 `export GH_TOKEN="$(gh auth token)"`），再运行：

```sh
curl -fsSL -H "Authorization: Bearer $GH_TOKEN" -H 'Accept: application/vnd.github.raw+json' https://api.github.com/repos/jiweibo/RunRelay/contents/install.sh | sh
```

如果安装器提示设置 PATH，执行它打印的 export 命令，并用 `runrelay --version` 验证。需要在新终端也生效时，可将该命令加入自己的 shell 配置。可在安装前导出 `RUNRELAY_INSTALL_DIR` 自定义安装目录，或导出 `RUNRELAY_REF` 选择 CLI 的 Git 提交或分支（默认 main）。安装器校验下载的文件并试运行版本命令，成功后原子替换旧程序。离线安装仍可在解压后的源码目录运行 `mkdir -p "$HOME/.local/bin" && install -m 755 runrelay "$HOME/.local/bin/runrelay"`。

执行远端任务时，客户端还需要 Git、OpenSSH 和 rsync。Linux 服务器需要 SSH 服务端、Bash、rsync、nohup、flock（util-linux）、GNU find、sha256sum、stat、dd 和可读的 Linux procfs。两端的 rsync 均须支持 `--from0` 和 `--copy-dest`。

在客户端的 `~/.ssh/config` 配置自己的主机别名，例如 `build-box`。首次手动连接并核对主机指纹，密钥有口令时先通过 ssh-agent 加载。确认可以免交互登录后，使用同一别名注册目标，供多个项目复用。

```bash
ssh -o BatchMode=yes build-box 'uname -s'
runrelay add-target lab --host build-box
```

## 用一个 CPU 测试验证连接和错误回传

在客户端运行以下命令。示例只使用 Bash 和一个文本文件，故意提供一个会失败的输入。

```bash
demo_dir=$(mktemp -d)
cd "$demo_dir"
git init -q
cat > check.sh <<'SH'
read -r actual < input.txt
if [[ "$actual" != ready ]]; then
    printf 'Expected ready, got <%s>\n' "$actual" >&2
    exit 7
fi
echo 'check passed'
SH
echo pending > input.txt
runrelay init --target lab --project first-run --name smoke --script check.sh --include input.txt
runrelay files
runrelay doctor
runrelay run smoke
```

第一次运行应返回退出码 7，并在本机显示 `Expected ready, got <pending>` 以及诊断目录。打开目录中的 `output.log` 可看到完整输出。将输入改为 ready 后即可再次提交。

```bash
echo ready > input.txt
runrelay run smoke
```

第二次运行应返回 0，且有自己的运行 ID。上传包含符合清单的工作树改动，无需先提交到 Git。

## 接入项目任务

在项目根目录运行 `init` 创建 `runrelay.json`。上例的 `--script` 接受项目内已有的 Bash 脚本，并将它自动加入清单。用 `--include` 补充脚本依赖的文件。使用 `--command` 可以直接配置远端命令。下例适用于已安装 pytest 的目标环境。

```bash
runrelay init --target lab --name unit --include services/api/ --cwd services/api \
  --command 'python -m pytest -q tests' --env DATASET=sample
runrelay doctor
runrelay run unit
```

省略 `--name` 时任务名为 `test`。已有项目配置可以直接编辑，下例定义两个可独立提交的任务。

```json
{
  "project": "service-dev",
  "target": "lab",
  "include": ["services/api/", "scripts/"],
  "tasks": {
    "unit": {
      "cwd": "services/api",
      "command": ["python", "-m", "pytest", "-q", "tests"],
      "env": {"DATASET": "sample"}
    },
    "check": "bash scripts/check.sh"
  }
}
```

- **文件清单**　`include` 使用 Git pathspec。`files` 列出匹配的已跟踪文件和未被 Git 忽略的新增文件，已删除的文件会从新快照中消失。已跟踪文件即使后来加入 .gitignore 也会被同步。
- **命令和目录**　`cwd` 相对于新快照，默认为快照根目录。使用子目录时，清单须包含该目录中的文件。`command` 数组逐项传递字面参数。字符串交给 Bash 执行，可以使用变量、重定向和管道。项目任务应等到工作结束并返回实际退出码。
- **目标和环境**　项目名、清单和任务可以随源码提交。将服务器别名、数据路径和虚拟环境保存在客户端目标文件中，便于项目换机。任务会继承目标的 `env`，任务同名变量优先。环境变量的值按字面字符串传递。`--venv` 会将指定虚拟环境的 bin 目录加入远端 PATH。
- **预检**　`doctor` 校验清单、任务、非交互 SSH、两端 rsync 参数、远端 Bash、nohup、flock、GNU find、sha256sum、stat、dd 和 procfs，以及配置的虚拟环境解释器。项目依赖由任务验证。工具会指出失败端和失败步骤。

注册第二个环境后，用全局 `--target` 临时切换。之后查询该运行时继续使用提交时的目标。目标文件位于 `~/.config/runrelay/targets/`，设置 `XDG_CONFIG_HOME` 时跟随该目录。

```bash
runrelay add-target staging --host build-staging --venv /opt/venvs/service --env DATA_ROOT=/srv/testdata
runrelay --target staging doctor
runrelay --target staging run unit
```

需要服务器就地读取大数据或使用专门环境时，配置远端路径并提前准备依赖即可。仓库也提供服务压测和性能分析的可选项目示例。[vLLM 与 Perfetto 示例](examples/vllm/README.md)

## 远端同步目录

默认将代码上传到 Linux 账号的 `~/.runrelay/<项目>/<运行ID>/src/`。服务器有专用数据盘时，可以给目标配置同步根目录和历史保留时间。例如，把同一台服务器上的多个项目放到 /mnt/ssd/runrelay 下：

```bash
runrelay add-target lab-ssd --host build-box --remote-root /mnt/ssd/runrelay --history-retention 6h
runrelay --target lab-ssd doctor
runrelay --target lab-ssd run unit
runrelay --target lab-ssd history
```

已有目标可以直接编辑本机的 `~/.config/runrelay/targets/<目标名>.json`。项目的 `runrelay.json` 也支持可选的 `remote_root` 和 `history_retention`，同名设置以项目为准。`init` 接受同样的两个选项。根目录可以是绝对 Linux 路径、以 `~/` 开头的路径或相对远端登录目录的路径，支持空格。RunRelay 会在根目录下按项目和运行 ID 分开存放文件。

查询历史、等待、看日志和下载诊断时使用提交时的目标、项目和根目录。之后修改了默认目录，也可以对单次命令指定旧路径，例如 `runrelay --remote-root /mnt/ssd/runrelay log <运行ID>`。这一全局选项放在子命令前。

## 运行历史与保留时间

```bash
runrelay history
runrelay history --json
```

新版本在远端按项目记录已启动的任务。历史按提交时间从新到旧列出运行 ID、任务、状态和退出码。JSON 同时提供主机、远端目录、UTC 提交时间、可确定的完成时间和过期时间。上传或连接失败且任务尚未启动的尝试由提交命令直接报告。新建历史之前的 RunRelay 快照仍可按原来的 ID 查询。

默认在任务**结束后保存历史记录 1 小时**。每次提交使用当时生效的保留时间，可以填正整数秒数或 `30m`、`1h`、`7d`。运行中的任务一直可见。确认 runner 异常消失时，从首次观测到中断起计算保留期，报告的实际完成时间留空。

执行 `history` 或提交新运行时，RunRelay 清理当前项目已到期的历史索引，空闲期间无需常驻进程。保留期作用于运行列表。源码快照、退出记录、远端日志、profile 和本机取回的诊断由使用者管理，过期后仍可在相同目录用运行 ID 读取已有文件。

## 检查一次运行，比较两次实验

`inspect` 可以回答“服务器当时跑了哪份代码”。从 v0.1.006 开始，每次上传完成后、启动任务前，RunRelay 在服务器上计算每个普通文件的 SHA-256，并记录路径、类型和权限。符号链接的摘要取自链接目标字符串。凭证同时保存提交时客户端的 Git HEAD（无提交时为 null）、目标、任务命令和工作目录。报告将这份凭证与查询时的状态、退出码和任务指标放在一起。即使任务改写源码，或历史索引已经过期，保留的运行目录仍可按 ID 查询。较早版本的运行会显示已有元数据和状态，JSON 中的 `receipt` 为 null。

```bash
baseline=$(runrelay run bench)
# 在本地修改代码，再对同一目标和负载运行同一任务
candidate=$(runrelay run bench)
runrelay inspect "$candidate" --json
runrelay compare "$baseline" "$candidate"
runrelay compare "$baseline" "$candidate" --json --check
```

对已有的 `runrelay.json` 可以增加以下顶层配置。默认记录的环境变量列表为空。`inspect_env` 中的变量在任务启动时、目标和任务环境都生效后读取，能区分未设置（null）和空字符串。命令及选中变量的值会明文保存在运行目录中，请将口令、令牌放在清单和命令参数之外。

```json
{
  "inspect_env": ["DATASET", "CUDA_VISIBLE_DEVICES"],
  "metrics": {
    "throughput": {"unit": "items/s", "direction": "higher", "max_regression_pct": 3},
    "p99_ms": {"unit": "ms", "direction": "lower", "max_regression_pct": 5}
  }
}
```

构建、测试或压测脚本都可写入 `$RUNRELAY_DIAGNOSTICS_DIR/metrics.json`。下面的示例发布两项测量和本次负载条件。实际任务应填入测量值。临时文件与最终文件放在同一目录，重命名后查询端就能读到完整 JSON。

```bash
printf '%s\n' '{"values":{"throughput":1200,"p99_ms":18.5},"conditions":{"dataset":"sample-v2","batch":8}}' \
  > "$RUNRELAY_DIAGNOSTICS_DIR/metrics.tmp"
mv "$RUNRELAY_DIAGNOSTICS_DIR/metrics.tmp" "$RUNRELAY_DIAGNOSTICS_DIR/metrics.json"
```

- **文件和参数**　`compare` 列出新增、删除和修改的文件，以及任务、命令、环境、工作目录等字段的前后值。同一 Git 提交内的两份未提交改动也可以区分。选中环境变量、数据版本、GPU 型号或请求负载等需要保持一致的条件，可通过 `inspect_env` 或任务输出的 `conditions` 记录。
- **指标格式**　文件上限为 1 MiB，指标值为有限数值。简单任务可以直接写 `{"throughput":1200,"p99_ms":18.5}`。`conditions` 中的值支持字符串、数值和布尔值。没有配置规则的指标仍显示两次数值。
- **如何判定**　两次任务均成功、任务设置和测量条件一致时，使用提交时保存的指标规则判断。吞吐量从 100 降至 97，容忍 3%，仍为 `pass`；降至 96 则为 `regressed`。基线为零时百分比留空，向不利方向变化即算回退。未指定 `max_regression_pct` 时容忍度为零。
- **自动验证**　默认输出比较报告。加 `--check` 后，退出码 0 表示通过，2 表示至少一项可判定的指标回退，3 表示证据不足（例如旧运行、任务失败、规则变更或指标缺失）。连接或读取失败返回 1。JSON 的 `reasons` 给出无法判定的原因，`metrics` 提供逐项结果。

## 多轮性能实验

准备两个本地 Git 工作树。下面的命令从当前候选项目读取 `runrelay.json`，对两个目录使用同一条任务命令、上传清单、目标和指标规则。基线可以是另一个 worktree，也可以带未提交的改动。省略 `--candidate` 时使用配置文件所在目录。

```bash
runrelay experiment bench --baseline ../project-baseline --candidate . \
  --rounds 5 --experiment-id scheduler-test-01 --json --check > experiment.json
```

RunRelay 在本机临时目录各复制一份选定源码，一轮内串行运行基线与候选，相邻轮次对调先后顺序。五轮共十次执行。JSON 给出每轮的顺序、两个运行 ID、源码摘要、原始指标和测量条件，并按版本汇总指标中位数及中位绝对偏差（MAD）。

至少三对完整且条件一致的样本才能判定。某项指标每一对都越过回退阈值时判为回退，每一对都在容忍范围内时通过。样本落在阈值两侧时，该指标为 `inconclusive`。这是逐对判断阈值的一致性检查。通过表示满足配置的回退容忍度；要声称提速，还需结合原始值和波动幅度。任务执行失败会保留已取得的样本、取回诊断并停止后续轮次。`--check` 的退出码与 `compare` 相同。

SSH 断开或某次 `--timeout` 到期时，用原参数和相同实验 ID 再运行一次，已启动的样本会接回原运行。请保留两份输入和配置。更换代码、任务或轮数时使用新实验 ID。省略 `--experiment-id` 会创建新实验并在标准错误输出 ID。

## 弱网下恢复同一次提交

例如，给一次昂贵的 GPU 压测指定请求 ID。第一次提交和断线恢复可以使用完全相同的命令。

```bash
runrelay run bench --request-id gpu-check-42
runrelay requests --json
```

同一远端账号、存储根目录和项目内，多台客户端使用同一个请求 ID 和任务时，共用一个运行 ID。已上传并发布的任务直接返回原运行及状态。上传中断时，重试会从当前本地工作树重新上传到独立暂存目录。服务端校验完整的启动消息后发布目录，并在用户命令执行前领取一次性标记。若服务器在领取标记后异常停机，状态可能为 `unknown` 或 `interrupted`，此时可按运行 ID 取回诊断。

未指定请求 ID 时，每次命令会生成新 ID。可用 `runrelay requests` 在本机按时间找回请求 ID 和任务名。请求 ID 最长 128 个字符，以字母或数字开头，可含点、下划线和连字符。重试沿用同一 ID；有意启动另一份任务时换用新 ID。

本机记录默认在 `~/.local/state/runrelay`，支持 `XDG_STATE_HOME`。服务器把请求绑定保存在项目目录的 `.requests/`，需要支持 `flock` 和目录原子重命名的文件系统。请求绑定独立于默认一小时的运行历史索引。手工移走运行目录后，旧请求仍能阻止重跑。请在这个项目还有重试需求时保留 `.requests/`。

## 提交、断线恢复与状态

| 用途 | 命令 |
|---|---|
| 提交并等待，失败时自动取回诊断 | `runrelay run unit` |
| 仅提交，保存首行输出的运行 ID | `runrelay start unit` |
| 查询运行状态 | `runrelay status <运行ID>` |
| 查看日志末尾 200 行 | `runrelay log <运行ID>` |
| 继续等待，最多在本机轮询 600 秒 | `runrelay wait <运行ID> --timeout 600` |
| 读取一次状态及对应的命令退出码 | `runrelay result <运行ID>` |
| 将当前诊断快照取回指定父目录 | `runrelay fetch <运行ID> --output ~/run-errors` |

新运行存放在配置的远端根目录内，其中 `<项目>/<运行ID>/src/` 为本次源码快照。rsync 可以复用上一次上传的文件作为比对基础。旧运行保留，按服务器的空间预算清理。外部数据库、共享目录及端口的并发使用由项目安排。

`start` 和 `run` 在首次连接前将请求 ID 写入本机状态目录并打印到标准错误，服务端分配的运行 ID 仍在标准输出首行。任务成功提交后在远端后台继续执行。断线、Ctrl-C 或轮询超时后，已有运行 ID 可用 `wait` 继续等待。

| status 输出 | 含义 | result 退出码 |
|---|---|---|
| 数字 | 远端已记录最终退出码 | 相同的数字 |
| `running` | 根据启动 ID、PID 和进程启动时间确认 runner 仍存活 | 75 |
| `interrupted` | runner 已消失、PID 被复用或服务器重启，缺少最终退出记录 | 125 |
| `unknown` | 目前无法核实 runner 身份，例如没有身份记录的旧运行 | 125 |

`interrupted` 和 `unknown` 会让 `wait` 结束轮询、尝试拉取已有日志，并返回 125。报告中的 `exit_code` 为 null。重新提交前检查远端子进程，尤其是仍可能占用服务端口的任务。脚本也可自行退出 75 或 125，自动化应结合状态文本判断。

## 取回错误与项目诊断

失败时 `run` 和 `wait` 返回远端退出码，向本机标准错误打印诊断路径和日志尾部（最多 30 行，取自末尾 16 KiB）。诊断下载失败时仍保留任务退出码，可以用 `fetch` 重试。下载目录发布前会确认记录完整且 SSH 成功退出，每次成功下载都产生独立快照。

- `output.log` 保存任务已产生的完整标准输出和标准错误。`report.json` 记录主机、项目、状态、运行 ID、退出码和文件字节数。`metadata.json` 和 `exit` 在远端生成后也会下载。元数据记录提交时间、任务名和客户端版本。
- 项目可以将额外日志写入环境变量 `RUNRELAY_DIAGNOSTICS_DIR` 指向的远端绝对目录。例如在 pytest 任务中执行 `python -m pytest --junitxml="$RUNRELAY_DIAGNOSTICS_DIR/junit.xml"`。下载时按 ASCII 顺序选择该目录顶层最多 12 个普通文件，文件名须匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`，忽略符号链接。每个文件保留末尾最多 1 MiB，存放在本机快照的 `diagnostics/` 子目录。较大的结构化报告可能被截断，可查看 `report.json` 中的原始和下载字节数。
- 默认父目录为 `~/.cache/runrelay/<主机>/<项目>/`，遵循 `XDG_CACHE_HOME`。使用 `--output` 可将快照放到源码工作树外的其他位置。`fetch` 可以在任务运行中使用，待完成后再取一次即可获得最终记录。

## 让 Codex 或 Pi 调用 RunRelay

仓库和源码包包含一份两者共用的 Agent Skill。它会引导 agent 从项目配置选择任务，在本地调用 RunRelay，保存运行 ID，并在断线或失败时恢复等待、读取诊断。Skill 运行在能使用 SSH 和 RunRelay 的客户端。[查看 SKILL.md](.agents/skills/runrelay/SKILL.md)

在 RunRelay 仓库中启动 agent 时，可以通过项目目录 `.agents/skills/runrelay/` 发现它。若希望在自己的业务项目中也能使用，从 RunRelay 仓库或解压后的源码目录执行：

```sh
mkdir -p "$HOME/.agents/skills/runrelay"
install -m 644 .agents/skills/runrelay/SKILL.md "$HOME/.agents/skills/runrelay/SKILL.md"
```

如果之前只通过 curl 安装了 CLI，也可以单独下载 Skill。下面的命令使用已登录、对仓库有读取权限的 GitHub CLI：

```sh
mkdir -p "$HOME/.agents/skills/runrelay"
( set -e
  tmp=$(mktemp)
  trap 'rm -f "$tmp"' EXIT
  gh api -H 'Accept: application/vnd.github.raw+json' \
    repos/jiweibo/RunRelay/contents/.agents/skills/runrelay/SKILL.md > "$tmp"
  install -m 644 "$tmp" "$HOME/.agents/skills/runrelay/SKILL.md"
)
```

在包含 `runrelay.json` 的业务项目中开启新的 Codex 会话，或在 Pi 中执行 `/reload`，然后按下面的方式调用。将 `unit` 替换为该项目实际定义的任务名。

| Agent | 输入示例 |
|---|---|
| Codex | `$runrelay 在项目配置的目标机运行 unit，失败时定位原因并修复重测。` |
| Pi | `/skill:runrelay 在项目配置的目标机运行 unit，告诉我运行 ID 和结果。` |

## 版本、测试与打包

`runrelay --version` 输出当前版本。版本格式为 `v0.1.xxx`，末三位是从 001 开始递增的补丁序号。CLI 中的 `VERSION` 同时用于新运行的元数据和发布包名。在仓库根目录可以运行回归测试并生成发布包。

```bash
./runrelay --version
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tools/package.py --output-dir ../dist
```

打包工具检查版本格式并生成 `runrelay-v0.1.xxx.zip`。Linux 测试环境装好 OpenSSH 服务端和 rsync 后，可用 `bash tests/loopback.sh` 通过临时密钥验证真实 SSH 上传、失败回传和第二次提交。GitHub Actions 中的 Linux 作业运行集成测试和打包检查，macOS 作业检查本地初始化与文件清单。
