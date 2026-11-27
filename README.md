# RunRelay

RunRelay 让你在 macOS 或 Linux 上编辑 Git 项目，在另一台 Linux 服务器上执行任务。它通过 SSH 和 rsync 上传选定文件，在独立目录运行已有的 Bash 命令或脚本，并在失败时把日志取回本机。开发者、Codex CLI 和 Pi 都可以使用同一套命令。远端可以只开放 SSH，运行任务所需的工具和数据由项目提供。

## 安装和连接

客户端需要 Python 3.8+、Git、OpenSSH 和 rsync。Linux 服务器需要 SSH 服务端、Bash、rsync、nohup、GNU stat/dd 和可读的 Linux procfs。两端的 rsync 均须支持 `--from0` 和 `--copy-dest`。下列安装命令可从解压后的发布目录或本仓库根目录执行。

```bash
mkdir -p "$HOME/.local/bin"
install -m 755 runrelay "$HOME/.local/bin/runrelay"
export PATH="$HOME/.local/bin:$PATH"
runrelay --version
```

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
- **预检**　`doctor` 校验清单、任务、非交互 SSH、两端 rsync 参数、远端 Bash、nohup、GNU stat/dd 和 procfs，以及配置的虚拟环境解释器。项目依赖由任务验证。工具会指出失败端和失败步骤。

注册第二个环境后，用全局 `--target` 临时切换。之后查询该运行时继续使用提交时的目标。目标文件位于 `~/.config/runrelay/targets/`，设置 `XDG_CONFIG_HOME` 时跟随该目录。

```bash
runrelay add-target staging --host build-staging --venv /opt/venvs/service --env DATA_ROOT=/srv/testdata
runrelay --target staging doctor
runrelay --target staging run unit
```

需要服务器就地读取大数据或使用专门环境时，配置远端路径并提前准备依赖即可。仓库也提供服务压测和性能分析的可选项目示例。[vLLM 与 Perfetto 示例](examples/vllm/README.md)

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

新运行存放在服务器登录账号的 `~/.runrelay/<项目>/<运行ID>/`，其中 `src/` 为本次源码快照。rsync 可以复用上一次上传的文件作为比对基础。旧运行保留，按服务器的空间预算清理。外部数据库、共享目录及端口的并发使用由项目安排。

`start` 和 `run` 会先输出 ID，成功提交后任务在远端后台继续执行。SSH 准备或上传失败时，可根据本机标准错误中的阶段和原始错误修复。若启动后丢失确认，先用原目标和 ID 查询状态。断线、Ctrl-C 或 `run`、`wait` 的轮询超时后，可以用 `wait` 重连已提交任务。轮询间隔从 1 秒逐步增长到 15 秒。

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

在客户端的项目会话中，可以把以下指令交给 Codex 或 Pi。

> 修改本地代码，先用 runrelay files 核对上传清单，然后用 runrelay run unit 验证。若测试失败，读取本机 report.json、output.log 以及项目诊断，定位原因后修复重测。若 SSH 断开，用原目标和运行 ID 恢复 wait。完成后报告变更、最终运行 ID 和退出码。

## 从 agent-remote 迁移

新安装使用 `runrelay`。已有脚本引用 `agent-remote` 时，请将发布包中的兼容入口与主程序安装到同一目录。

```bash
install -m 755 agent-remote "$HOME/.local/bin/agent-remote"
```

默认优先读取项目的 `runrelay.json`，缺少时读取 `agent-remote.json`。同名目标优先使用新目录中的配置，缺少时读取旧的 `~/.config/agent-remote/targets/`。显式 `--config` 指定的文件按原路径使用。旧项目逐个迁移即可，也可保留已有字符串任务和内联 `host` 设置。

查询已有 ID 时，优先使用新运行目录，缺少时查找同一主机和项目的 `~/.agent-remote/` 旧目录。旧运行的主日志、状态和已有退出码仍可取回。旧 vLLM 任务单独写出的辅助日志留在服务器原目录。原先 `init --vllm` 的流程已移至可选示例。[vLLM 迁移与使用方法](examples/vllm/README.md)

## 版本、测试与打包

`runrelay --version` 输出当前版本。版本格式为 `v0.1.xxx`，末三位是从 001 开始递增的补丁序号。CLI 中的 `VERSION` 同时用于新运行的元数据和发布包名。在仓库根目录可以运行回归测试并生成发布包。

```bash
./runrelay --version
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tools/package.py --output-dir ../dist
```

打包工具检查版本格式并生成 `runrelay-v0.1.xxx.zip`。Linux 测试环境装好 OpenSSH 服务端和 rsync 后，可用 `bash tests/loopback.sh` 通过临时密钥验证真实 SSH 上传、失败回传和第二次提交。GitHub Actions 中的 Linux 作业运行集成测试和打包检查，macOS 作业检查本地初始化与文件清单。
