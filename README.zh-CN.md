# RunRelay

[English](README.md) · **简体中文**

[![CI](https://github.com/jiweibo/RunRelay/actions/workflows/test.yml/badge.svg)](https://github.com/jiweibo/RunRelay/actions/workflows/test.yml)

RunRelay 让你在 macOS 或 Linux 上编辑代码，用一条命令把选定的工作树文件送到 Linux 服务器，运行测试并取回结果。适合代码经常改动，而 GPU、数据集或构建环境只能在服务器上使用的项目。开发者、Codex 和 Pi 共用同一套 CLI。

每次新运行都有独立的源码目录和运行 ID。本地改动可以直接验证，无需先提交或推送到 Git。服务器通过 SSH 接收文件和命令，无需常驻 RunRelay 服务；任务依赖、模型及数据可以预先放在内网。普通 Bash 脚本即可接入；仓库也提供一个完整的 vLLM 压测与 Perfetto 分析示例。[示例说明](examples/vllm/README.md)

[安装依赖](#安装依赖) · [安装 RunRelay](#安装) · [快速开始](#快速开始) · [项目运行前检查](#项目运行前检查) · [项目配置](#项目配置) · [共享 GPU 与命名资源](#共享-gpu-与命名资源) · [Python 离线依赖包](#python-离线依赖包) · [Go 和 Rust 离线构建](#go-和-rust-离线构建) · [复用远端已有仓库](#复用远端已有仓库) · [运行与诊断](#运行与诊断) · [按需下载产物](#按需下载产物) · [性能实验](#性能实验) · [Codex 与 Pi](#codex-与-pi) · [参与开发](#参与开发)

## 安装依赖

运行 RunRelay 的**客户端**需要 Python 3.8+、Git、OpenSSH 客户端和 rsync。在线安装还需要 curl 和访问 GitHub 的网络。如果从 Mac 向 Ubuntu GPU 服务器提交任务，在 Mac 上执行客户端步骤，在 GPU 服务器上执行远端步骤。

### macOS 客户端

macOS 自带 OpenSSH 客户端和 curl。已安装 Homebrew 时，可用下面的命令准备 Python 3、Git 和 rsync，并让当前终端优先使用 Homebrew 的程序。[Homebrew 安装说明](https://brew.sh/)

```sh
brew install python git rsync
export PATH="$(brew --prefix)/bin:$PATH"
python3 --version
command -v rsync
```

确认 Python 版本满足要求，并检查 `command -v rsync` 是否显示 Homebrew 安装目录中的路径。已有工具满足版本和参数要求时，可以直接安装 RunRelay。

### Ubuntu 客户端

在用于编辑代码、发起任务的 Ubuntu 电脑上执行。以下 apt 命令适用于 Ubuntu 22.04 和 24.04，curl 和 CA 证书供安装器通过 HTTPS 访问 GitHub。

```sh
sudo apt-get update
sudo apt-get install python3 git openssh-client rsync curl ca-certificates
```

### Ubuntu 远端服务器

在执行任务的服务器上执行。生产网限制外网访问时，可使用内网 Ubuntu 软件源。已能通过 SSH 登录的服务器可以沿用现有 SSH 服务。

```sh
sudo apt-get update
sudo apt-get install openssh-server bash rsync coreutils findutils util-linux
```

`coreutils` 提供 `nohup`、`sha256sum`、`stat` 和 `dd`，`findutils` 提供 GNU `find`，`util-linux` 提供 `flock`。远端账号还需能读取 Linux 的 `/proc`，并能写入支持文件锁和目录原子重命名的运行目录。远端 Git、Python 环境、GPU 驱动及 vLLM 等依赖按项目任务准备。

上传源码时，两端的 rsync 都需要支持 `--from0` 和 `--copy-dest`。生成 `runrelay.json` 后，用 `runrelay doctor` 执行[项目运行前检查](#项目运行前检查)。

## 安装

在**客户端**运行以下命令。公开仓库支持匿名安装。低于 `v0.1.013` 的版本也可通过重新执行安装命令来升级。

```sh
curl -fsSL https://raw.githubusercontent.com/jiweibo/RunRelay/main/install.sh | sh
```

默认安装到 `~/.local/bin/runrelay`。如果该目录还没有加入 PATH，按安装器提示执行 `export PATH="$HOME/.local/bin:$PATH"`，再运行 `runrelay --version`。安装器会校验下载内容，试运行版本命令，再原子替换旧程序。可在安装前导出 `RUNRELAY_INSTALL_DIR` 修改目的目录，或导出 `RUNRELAY_REF` 指定 CLI 的提交 SHA 或分支，默认取 `main`。离线客户端可从源码目录执行 `mkdir -p "$HOME/.local/bin" && install -m 755 runrelay "$HOME/.local/bin/runrelay"`。

### 更新 CLI

从 `v0.1.013` 起，在客户端运行 `runrelay update` 即可更新。要指定 GitHub 分支、标签或提交，使用 `runrelay update --ref REF`。省略 `--ref` 时，优先使用环境变量 `RUNRELAY_REF`，否则使用 `main`。需要认证时，更新命令与安装器一样支持 `GH_TOKEN` 或 `GITHUB_TOKEN`。

更新命令会替换当前调用的可执行文件并保留其权限。下载内容通过校验且新程序的 `--version` 检查通过后才会原子替换。文件内容相同时会跳过替换。

## 快速开始

下面用一个 CPU 测试验证上传、执行和失败回传。将 `build-box` 换成你在 `~/.ssh/config` 中配置的主机别名。首次连接时核对主机指纹。

```sh
ssh build-box 'uname -s'
ssh -o BatchMode=yes build-box true
```

在客户端新建一个临时 Git 工作目录。下面的脚本和输入文件都可以保持未提交状态。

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

看到 `check passed` 即表示本地工作树中的两个文件已在服务器执行和读取。将输入改为 `pending` 可以验证失败路径。

```sh
echo pending > input.txt
runrelay run smoke
```

这次 CLI 返回退出码 `7`，标准错误中会出现 `Expected ready, got <pending>` 和本机诊断目录。打开其中的 `output.log` 可查看完整输出。

## 项目运行前检查

首次运行项目，或更改主机、任务或运行环境后，可用 `runrelay doctor` 检查全部任务。用 `runrelay doctor unit` 时，源码方式、目录、虚拟环境和资源配置只检查 `unit` 任务。两种用法都会检查 SSH、远端工具和运行存储。在终端用 `runrelay doctor --help` 查看检查清单。

报告会列出每个选中任务的源码方式、远端工作目录和实际使用的虚拟环境。对 rsync 快照，路径里的 `<run_id>` 表示正式启动时分配的运行 ID。每个实际执行的检查标为 `[PASS]` 或 `[FAIL]`，有检查失败时命令返回退出码 1。

- **项目配置**。校验命令、工作目录和环境变量等任务配置。对上传任务，按 `include` 生成源码清单，并检查指定的 `cwd` 下是否有选中的文件。
- **SSH 与 Linux 工具**。检查本地 SSH 客户端并尝试非交互登录。在远端检查执行任务、记录结果和取回诊断所需的 Bash、GNU 工具、`flock` 和 `/proc` 访问权限。
- **源码准备**。对上传任务，在两端用 `--from0` 和 `--copy-dest` 试跑 rsync。检查 `remote_project_dir` 下实际的工作目录以及 `remote_basis` 参考目录能否进入。对 `remote_workspace`，还检查写入或创建权限。
- **存储与任务环境**。检查远端运行存储和 `.history` 目录的权限，以及任务选用的虚拟环境中的 `bin/python` 是否可执行。如果任务声明了命名资源，还会检查资源登记目录能否访问，以及独占锁是否有效。

## 项目配置

`runrelay init` 默认在当前目录生成 `runrelay.json`。需要写入其他路径时，使用 `runrelay --config PATH init ...`。

读取项目配置时，RunRelay 优先使用 `--config` 指定的路径，该文件读取或解析失败时直接报错。省略 `--config` 时，先读取当前目录的 `runrelay.json`，文件缺失时再读取同目录的 `.runrelay.json`。

将 `host` 设为 `~/.ssh/config` 中的主机别名。文件清单、任务和运行环境统一写入 `runrelay.json`。下面的配置在远端运行 pytest。[通用配置模板](runrelay.json.example)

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

| 配置项 | 行为 |
| --- | --- |
| `project`、`host` | 远端存储按项目名区分。`host` 指定 SSH 主机别名。 |
| `include` | 相对于配置目录的 Git pathspec，选择已跟踪文件和未被 Git 忽略的新增文件。`runrelay files` 预览本次上传范围。 |
| `tasks` | 字符串命令交给 Bash，`command` 数组逐项传递字面参数。`cwd` 相对于源码根目录，默认为 `.`。源码根目录可以是上传快照、固定同步目录 `remote_workspace`，或服务器上的已有目录 `remote_project_dir`。任务应等待子工作完成并返回实际退出码。 |
| `env`、`venv` | 顶层配置是项目默认值。任务可以覆盖单个 `env` 变量，也可以用 Linux 绝对路径指定自己的 `venv`。任务设为 `venv: null` 时跳过虚拟环境配置。RunRelay 先把选中环境的 `bin` 加到 `PATH` 前面，再应用任务级 `env`。 |
| `remote_root`、`history_retention` | 在项目顶层设置。默认根目录为 `~/.runrelay`，默认完成历史保留 `1h`，也接受正整数秒数或 `30m`、`7d` 等时长。 |
| `inspect_env`、`metrics` | 按名单记录环境变量，并定义性能指标的单位、方向和容忍度。命令和选中变量会明文保存，请勿将凭据写入其中。 |

用 `runrelay --host build-staging run unit` 临时切换 SSH 主机。另一台服务器的路径或运行环境不同，可以用 `--config` 选择另一份项目配置。查询已有运行时，沿用原来的 SSH 主机、项目名和远端存储根目录。

## 共享 GPU 与命名资源

从 v0.1.012 起，多个项目、终端或 Agent 可以在同一台 Linux 主机上协调 GPU、端口等独占资源。任务在远端取得所声明的全部资源后才开始执行。下面的任务预留第 0 张卡和服务端口，最多等 120 秒。使用 `runrelay init` 创建任务时，也可传入 `--resource gpu0 --resource port:18901 --resource-wait 120`。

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

- **查询占用。** `runrelay resources` 每行展示一项已占用资源及其提交者、SSH 用户、项目、任务、运行 ID 和取得时间。`--json` 还包含请求 ID 和远端运行目录。在 `resources` 前加 `--host` 可从项目目录之外查询。使用跨账号登记目录时，同时传入 `resources --resource-dir PATH`。`RUNRELAY_OWNER` 是便于联系的提交者标签，默认取客户端用户名。
- **冲突与等待。** `resource_wait` 默认为 `0`。冲突时用户命令不会启动，运行退出码为 `75`，日志给出持有者及运行 ID。正整数表示在远端等待的秒数，等待状态为 `waiting_resources`。等待期间保留已有 run ID，不占用所申请资源中的任何一项。多个等待者轮询竞争，顺序不保证先进先出。`wait --timeout` 只限制本地观察时间，之后可继续等待同一 ID。已因资源冲突结束的任务若需重试，请使用新的请求 ID。
- **释放。** 远端 worker 用 Linux `flock` 持有整组资源。SSH 断线后，已启动的任务继续持锁。最后一个持有该文件描述符的进程退出时，内核释放锁；后续申请或查询会清理闲置记录。历史保留时间与锁的有效期独立。保留存活任务的锁文件，删除它可能破坏互斥。
- **作用域。** 默认登记在远端登录用户的 `~/.runrelay/.resources/<boot-id>/`，同机同账号即使使用不同项目、SSH 别名或 `remote_root` 也能协调。需要不同 SSH 账号互相可见时，把各项目的 `resource_dir` 指向同一个主机本地目录。命名资源只协调使用同一登记目录、并且声明了相同名称的 RunRelay 任务。

**跨账号配置。** 例如由管理员给已有的受信任 Unix 组 `gpu-team` 准备专用目录，再将各项目的 `resource_dir` 指向这个目录。setgid 位让新建锁继承团队的组。目录需支持 `flock` 且对组成员可写。源码、日志、虚拟环境仍保存在各项目自己的 `remote_root` 中。

```sh
# 服务器，管理员执行一次
sudo install -d -o root -g gpu-team -m 2770 /var/lib/runrelay-gpu-locks

# 客户端
runrelay --host gpu-box resources --resource-dir /var/lib/runrelay-gpu-locks --json
```

**压测实践**

1. 团队统一命名并核对实际设备。用 `nvidia-smi -L` 建立稳定的 GPU UUID 对照；例如全队都使用 `gpu:<UUID>`，并将任务的 `CUDA_VISIBLE_DEVICES` 设为对应设备。资源名忽略大小写，`gpu0` 和 `gpu:<UUID>` 仍是两个不同的键。RunRelay 不会自动设置 CUDA 变量、探测空卡或绑定端口。开测前可用 `nvidia-smi` 和 `ss -ltn` 排查登记之外的进程与监听端口。
2. 将服务启动、预热、压测、采样和清理放在同一前台任务内。一次声明所有会用到的卡和端口。用 `trap` 停止本任务启动的服务并 `wait`，避免后台进程超出资源使用周期。多卡并行任务声明每一张卡；整卡与 MIG 分片混用时，要求物理卡独占的基准测试和可能干扰它的任务应约定公共的物理卡键。
3. 基线和候选使用相同的物理 GPU、驱动、功耗设置、并发度、输入长度和预热方案。把设备与负载条件记录到 `inspect_env` 或指标的 `conditions`。分开运行 profile 和正式计时，再用 `experiment` 做成对重复测量。`inspect --json` 的 `receipt.resources` 记录本次声明；两次运行的资源集合或登记目录不同，`compare` 会给出不可比结果。

**已有 Slurm 的集群。** 从允许提交作业的节点，用 RunRelay 任务以前台 `srun` 申请 GPU。将服务和 client 放在同一个 Slurm job step 内，让 Slurm 设置实际的 CUDA 可见设备。下面的任务只使用调度器分配，无需声明登录节点的 `gpu0`。

```json
{
  "tasks": {
    "bench-slurm": {
      "command": ["srun", "--nodes=1", "--ntasks=1", "--gres=gpu:1", "--time=00:20:00", "bash", "scripts/benchmark.sh"]
    }
  }
}
```

按站点配置补充 partition 和 account，确保计算节点能访问上传快照、虚拟环境、数据和诊断目录。脚本在 job step 内记录 `SLURM_JOB_ID`、节点名和实际 GPU UUID，端口使用站点分配或预留的端口。严格对比可按集群政策申请独占节点。前台 `srun` 会将作业退出码带回 RunRelay；后台提交后立即返回的脚本记录的是提交结果。[Slurm srun 文档](https://slurm.schedmd.com/srun.html)

## Python 离线依赖包

从 v0.1.009 起，可以在办公网的 macOS 或 Linux 客户端为生产网的 Linux CPython 准备 wheelhouse。客户端需要在运行 RunRelay 的 Python 中安装 pip 22+。服务器需要 CPython 3.8+、pip 22+，以及能创建带 pip 的虚拟环境的 `venv` 和 `ensurepip`。Ubuntu 默认 Python 的对应软件包为 `python3-pip` 和 `python3-venv`，可以通过内网软件源预装。可用 `python3 -m pip --version` 检查两端选用的解释器。

下面沿用快速开始中的项目和 `build-box` 主机，安装 `idna` 并用一个任务检查远端版本。将 wheelhouse 放在源码同步范围之外。接入实际项目时，把示例锁文件换成适用于远端 Python 环境的依赖锁。

```sh
printf 'idna==3.10\n' > wheelhouse-example.lock
runrelay deps probe > linux-python.json
bundle_id=$(runrelay deps prepare --profile linux-python.json \
  --lock wheelhouse-example.lock --output ../wheelhouse-idna)
env_path=$(runrelay deps install ../wheelhouse-idna --sha256 "$bundle_id")

# 将安装好的虚拟环境设为项目默认值。
runrelay --config wheel-check.json init --host build-box --venv "$env_path" --name check \
  --include wheelhouse-example.lock --command 'python -m pip show idna'
rid=$(runrelay --config wheel-check.json run check)
runrelay --config wheel-check.json log "$rid"
```

- **保存远端 Python 环境信息。** `deps probe` 记录远端架构、Python 版本、SOABI、libc 和兼容 wheel 标签。默认使用项目顶层的 `venv/bin/python`，未配置时使用 `python3`。需要其他解释器时，在 `probe` 和 `install` 上指定同一个 `--python /绝对路径/bin/python`。保存的 JSON 可以带到另一台办公网机器上执行 `prepare`。省略 `--profile` 时会实时探测项目的 SSH 主机。
- **准备依赖。** 锁文件使用 pip requirements 格式，每项固定为 `包名==版本`，包含适用于远端 Python 环境的全部间接依赖。支持 extras、环境标记和每项一个或多个 SHA-256。使用哈希时，所有生效的条目都要提供哈希。准备阶段会根据 Python 环境信息求值环境标记，并检查 wheel 元数据与依赖是否齐全。支持配置在客户端的 pip 软件源，也支持加 `--wheel-dir /本地/wheels` 完全从已有 wheel 目录选包。只有源码分发的包需先在兼容的 Linux 构建环境编译成 wheel。CUDA 驱动和动态库等系统依赖仍由服务器环境提供。
- **安装和重试。** `prepare` 输出包清单的 SHA-256。`install` 通过 SSH 发送远端缺少的 wheel，核验摘要后在独立虚拟环境中执行 `pip install --no-index --require-hashes` 和 `pip check`。成功后 stdout 仅输出远端环境绝对路径。项目有专用 `env` 或存储根目录时，可以将项目或任务的 `venv` 设为该路径。
- **复用和保留。** `runrelay deps install ../wheelhouse-idna --json` 可查看 `venv`、`reused`、`uploaded_wheels` 和 `uploaded_bytes`。同一远端账号和 `remote_root` 下的项目按 SHA-256 共享 wheel。重试会跳过已完整接收的 wheel。同一包和解释器可直接复用已安装环境。缓存位于 `<remote_root>/.deps/wheelhouse/`，独立于运行历史的保留时间。请把已发布的虚拟环境视为只读，依赖变更后用新的输出目录准备并安装新包。

### 从 uv 项目准备 wheelhouse

从 v0.1.011 起，含有 `pyproject.toml` 和 `uv.lock` 的项目可以直接准备依赖。办公网客户端需要支持 `uv export --format pylock.toml` 的 uv，以及上述 wheelhouse 客户端依赖。在 macOS 上可以用 `brew install uv`。服务器沿用 Python、pip 和 venv，uv 只在客户端运行。[uv 安装文档](https://docs.astral.sh/uv/getting-started/installation/)

在已配置 RunRelay 的项目中执行。省略 `--lock` 时会从当前目录向上寻找 `uv.lock`。需要指定其他项目时使用 `--project DIR`，也可以显式传入 `--lock path/to/uv.lock`。项目的首次锁定和后续依赖更新使用 `uv lock`。

```sh
# 保存远端 Python 的版本、ABI 和兼容标签
runrelay deps probe > linux-python.json

# 读取现有 uv.lock，为服务器打包运行依赖
bundle_id=$(runrelay deps prepare --locked --no-dev \
  --profile linux-python.json --output ../uv-wheels)

# 在远端离线安装，返回的路径可用于项目或任务的 venv
runrelay deps install ../uv-wheels --sha256 "$bundle_id" --json
```

| 需求 | 用法 |
| --- | --- |
| 沿用项目的默认依赖组 | 省略组参数。uv 按项目配置选择默认组，通常包含 `dev`。 |
| 选择可选功能、测试组或工作区成员 | 例如 `--extra cuda --group test`、`--only-group docs` 或 `--package worker --no-dev`。这些选择交给 `uv export`，可重复传入 `--group` 和 `--extra`。 |
| 检查锁文件是否最新 | 默认使用 `--locked`。清单与锁不一致时准备失败。显式使用 `--frozen` 可按现有锁导出，跳过新鲜度检查。 |
| 办公网客户端也断网 | 使用 `--offline`。HTTP(S) 下载的原始 wheel 按 SHA-256 缓存在 `$XDG_CACHE_HOME/runrelay/uv-wheels`，默认位于 `~/.cache/runrelay/uv-wheels`。也可传入 `--wheel-dir ../uv-wheels/wheels` 从已有 wheelhouse 取包。冷缓存、缺文件或校验失败都会报告具体的 wheel。 |

RunRelay 按远端的 Python 版本、Linux 架构和 ABI 从 uv 导出的候选 wheel 中选择文件，使用锁定来源和 SHA-256 下载并校验。客户端用 pip 获取具体的 wheel URL，需要认证的下载可使用该主机的 `.netrc` 或提供 `--wheel-dir`。本地 find-links 的哈希由 uv 导出时计算。包清单记录原始 `uv.lock` 的 SHA-256 和组选择；安装和远端缓存复用沿用 `deps install`。

项目本身和 workspace 成员随源码同步。所选第三方依赖需要有与远端 Python 环境兼容的 wheel。Git、仅源码分发或外部目录依赖可先在兼容环境构建 wheel，并将其作为项目的锁定来源。客户端的 RunRelay 缓存保存完整 wheel，与 uv 自己的缓存分别管理。

## Go 和 Rust 离线构建

从 v0.1.010 起，办公网客户端可以用 Go 或 Cargo 将第三方依赖源码打成 vendor 包。服务器通过 SSH 接收一次，之后多个任务可以复用。编译发生在远端 Linux 服务器上，因此两端可以使用不同的 CPU 架构。

**准备工具。** Go 模块需要客户端 Go 1.18+，Rust 项目需要支持 `cargo vendor` 的 Cargo。服务器需提供 Python 3.8+ 标准库以接收依赖包，以及与项目匹配的 Go 或 Rust 工具链、链接器和系统开发库。macOS 可用 `brew install go` 或 `brew install rust`。Ubuntu 可用 `golang-go` 或 `cargo rustc build-essential`，请按项目的 `go.mod`、Rust edition 或 `rust-toolchain.toml` 核对工具链版本。

**在客户端准备和上传。** 在 RunRelay 项目配置所在的目录执行相应命令。将 `--source` 指向 Go 模块根目录或含 `Cargo.lock` 的 Rust 工作区根目录。只准备依赖时，可以在任意目录运行，无需 SSH。输出请选择新目录，放在源码同步范围外。

```sh
# Go 项目
go_id=$(runrelay deps prepare --kind go --source . --output ../go-bundle)
runrelay deps install ../go-bundle --sha256 "$go_id" --json

# Rust 项目
rust_id=$(runrelay deps prepare --kind rust --source . --output ../rust-bundle)
runrelay deps install ../rust-bundle --sha256 "$rust_id" --json
```

**绑定到任务。** 从安装结果复制实际的 `bundle_id` 到对应任务的 `deps`。下面是两个可分别使用的任务条目。项目位于子目录时，给任务设置 `cwd`，指向上述模块或工作区。源码、清单、锁文件及 Rust 本地 path 依赖仍需包含在 `include` 中。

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

用 `runrelay run go-test` 或 `runrelay run rust-build` 提交任务。`runrelay inspect RUN_ID --json` 的 `receipt.deps` 会记录使用的包 ID。

| | Go | Rust |
| --- | --- | --- |
| 打包依据 | 对单个 `go.mod` 执行 `go mod vendor`，绑定 `go.mod` 及存在的 `go.sum`。有 `go.work` 的项目按模块准备。本地 `replace` 依赖内容变更后需要重新打包。 | 按 `Cargo.lock` 执行 `cargo vendor --locked`，保存 Cargo 生成的 source replacement 配置，支持 registry 和 Git 依赖。 |
| 远端执行 | 核对清单后将 `vendor/` 放入任务的模块目录，启用 `-mod=vendor`、`GOPROXY=off`、`GOWORK=off` 和 `GOTOOLCHAIN=local`。源码上传范围应排除已有的 `vendor/`。 | 核对根 `Cargo.toml` 和 `Cargo.lock`，为本次运行创建专用 `CARGO_HOME` 并启用离线模式。`--frozen` 会在构建需要更改锁文件时失败。Rust 工作区成员和 path 依赖随项目源码同步。 |

如果项目自己的 `.cargo/config.toml` 指向办公网镜像，可以在任务的 shell 命令中使用 `cargo --config "$CARGO_HOME/config.toml" build --frozen`，让本次运行的源替换配置优先。

同一账号和 `remote_root` 下，重复安装相同 ID 会返回 `reused: true` 和 `uploaded_bytes: 0`。锁文件变化后，重新准备、安装并更新任务的 ID。新 ID 上传完整压缩包，中断时可重新执行安装。远端仅在 SHA-256 校验和解包成功后发布到 `<remote_root>/.deps/vendor/`。构建使用独立副本，支持 reflink 的文件系统可共享底层数据块。缓存独立于运行历史的保留时间。

## 复用远端已有仓库

用 `remote_project_dir` 指定 SSH 主机上已有的源码根目录。可以在客户端任意目录生成配置，再检查并运行任务。

```sh
runrelay init --host build-box --project app-on-server --name unit \
  --remote-project-dir /srv/git/app --cwd services/api --command 'python -m pytest -q tests'
runrelay doctor
runrelay run unit
```

如果已有 `runrelay.json`，在 `tasks` 中加入以下配置即可。

```json
"unit": {
  "remote_project_dir": "/srv/git/app",
  "cwd": "services/api",
  "command": ["python", "-m", "pytest", "-q", "tests"]
}
```

`remote_project_dir` 接受 Linux 绝对路径。上例在 `/srv/git/app/services/api` 运行，直接使用服务器上的现有文件，包括服务器上的未提交改动。省略 `cwd` 时从 `/srv/git/app` 运行。RunRelay 跳过源码上传，每次运行仍有独立的运行 ID，日志、诊断和产物保存在 `remote_root` 下。

`inspect` 会记录远端源码根目录和相对的 `cwd`。共享目录可能在两次运行之间变化，因此 `compare` 会将此类比较标为 `inconclusive`。`experiment` 需要使用源码快照的任务。

### 用远端目录减少源码上传

上传任务只设置 `remote_basis` 时，rsync 会参考该目录，每次仍从独立源码快照运行。参考目录可以是 Git 检出，也可以是与本地项目布局相同的普通目录。rsync 比较内容并在服务器上复制相同的文件。本地 `include` 仍决定新快照包含哪些文件，`cwd` 相对于新快照。参考目录在传输期间应保持稳定。服务器上已有 RunRelay 上传快照时，也会检查最近一次快照。

```sh
runrelay init --host build-box --name unit --remote-basis /srv/git/app \
  --include services/api/ --cwd services/api --command 'python -m pytest -q'
runrelay run unit
```

直接运行远端已有代码时，使用 `remote_project_dir`，同一项目可以混用这些模式。

### 在固定远端目录同步并执行

给上传任务配置 `remote_workspace`，RunRelay 默认在同一个远端目录比对、同步并执行。需要使用另一个比对目录时，再配置 `remote_basis`。`remote_workspace` 是可写的 Linux 绝对路径，需与 RunRelay 的运行记录目录分开。路径不存在时，首次运行会自动创建缺失的目录。`cwd` 相对于这个固定目录，省略时从目录根启动。例如下面的 `serve` 会始终在 `/srv/dev/app/services/api` 执行。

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

创建任务时也可用 `runrelay init --remote-workspace PATH`，也可以加 `--remote-basis PATH` 覆盖比对目录。提交前用 `runrelay doctor serve` 确认固定执行路径及其写入或创建权限。新提交会分别打印 `Remote run directory`（日志和产物目录）和 `Remote task working directory`（任务配置的执行路径）。`runrelay log RUN_ID` 中的 `Task working directory` 会显示解析符号链接后的实际路径。

每次提交先生成独立源码快照，再用 rsync 按内容把变动应用到固定目录。RunRelay 会移除上次同步、本次清单中已消失的文件，保留清单以外的构建目录和缓存。把缓存目录排除在 `include` 之外，或用 Git 忽略规则排除未跟踪的缓存文件。日志、诊断和产物仍保存在 `remote_root/<项目名>/<运行 ID>`。

同一个物理目录使用同一把远端文件锁。任务从应用同步到前台命令结束一直持锁，后续任务等待释放。命令应等待使用该目录的子进程完成。同步失败时任务退出 125。默认以固定目录本身作为比对目录。目录不存在时，首次运行会创建它，并从空目录开始同步。另行指定的 `remote_basis` 需要事先存在。读取固定目录中的参考文件时，会等待正在执行的任务释放锁。`.runrelay-sync/` 保存锁和同步清单，请勿改动。通过 `remote_project_dir` 或手动命令操作这个目录时，也需要和这些任务自行串行。

## 运行与诊断

| 目的 | 命令 |
| --- | --- |
| 运行并等待，失败时下载诊断 | `runrelay run TASK` |
| 后台提交，稍后等待 | `runrelay start TASK`，然后 `runrelay wait RUN_ID --timeout 600` |
| 查状态、结果、最近 200 行日志 | `runrelay status RUN_ID`、`runrelay result RUN_ID`、`runrelay log RUN_ID` |
| 手动取回诊断快照 | `runrelay fetch RUN_ID --output ~/run-errors` |
| 查询远端完成和运行历史 | `runrelay history --json` |
| 查询本机保存的提交请求 | `runrelay requests --json` |
| 查看本次上传的文件摘要、任务设置、状态和指标 | `runrelay inspect RUN_ID --json` |

**网络中断。** 发起昂贵任务前，可以指定 `runrelay run bench --request-id gpu-check-42`。启动确认丢失后，用同一 SSH 主机、项目、远端存储根目录和任务重试原命令，会接回已发布的运行。上传尚未完成时，重试会从当前本地工作树重新上传。主动开启另一轮测试时使用新请求 ID。普通提交会自动生成请求 ID，写入标准错误，运行 ID 输出到标准输出。`start` 或 `run` 确认提交后，会在本地标准错误打印 `Remote run directory: 主机:/远端绝对路径`。`wait --timeout` 限制本机的等待时长，后台任务可以稍后接回。

**结果与日志。** `status` 输出数字时，该数字是远端退出码，`result` 返回相同退出码；执行中输出 `running`，等待命名资源时输出 `waiting_resources`，两种状态下 `result` 都返回 75。输出 `interrupted` 或 `unknown` 表示没有确认的退出码，`result` 返回 125。`run` 和 `wait` 在任务失败后把日志尾部及本地路径写到标准错误。下载包含 `output.log` 和 `report.json`，并在可用时包含元数据和退出记录。项目日志可写入 `$RUNRELAY_DIAGNOSTICS_DIR`；下载按文件名顺序选择顶层最多 12 个符合命名规则的普通文件，文件名须匹配 `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`，每个保留末尾最多 1 MiB。大文件的原始和下载大小可在 `report.json` 中核对。

**存储与保留。** 远端源码默认位于 `~/.runrelay/<项目>/<运行ID>/src/`。执行 `history` 或提交新任务时，RunRelay 会清理当前项目过期的历史索引。默认保留期从任务结束起算，运行目录、日志和 profile 由使用者管理，索引过期后仍可用已知 ID 查询保留的目录。远端 `.requests/` 单独保存重试绑定。本机请求记录默认在 `~/.local/state/runrelay/`，诊断在 `~/.cache/runrelay/<主机>/<项目>/`，分别遵循 `XDG_STATE_HOME` 和 `XDG_CACHE_HOME`。

遇到常见的环境问题时，可以先做这些检查。

| 症状 | 检查方法 |
| --- | --- |
| `doctor` 报 SSH 登录失败 | 用相同别名执行 `ssh -o BatchMode=yes build-box true`，检查主机指纹和 ssh-agent 中的密钥。 |
| `doctor` 报 rsync 参数不可用 | 在报错的一端检查 `rsync --version` 和 PATH。远端以 SSH 登录环境中的 rsync 为准。 |
| 本机改动在远端没有生效 | 用 `files` 检查上传清单，用 `inspect RUN_ID --json` 核对文件摘要。对于 Python 项目，还可在任务里打印实际导入模块的 `__file__`。 |

## 按需下载产物

从 v0.1.008 开始，远端任务可将报告、构建产物或 profile trace 发布到 `$RUNRELAY_ARTIFACTS_DIR`。每次运行都有独立的目录。`run`、`wait` 和 `fetch` 继续按原规则取回诊断。产物可以手动下载，也可以用 `run --artifacts-output` 下载任务配置指定的产物。

在 `runrelay.json` 的任务条目里设置 `artifacts`，即可在任务结束后自动收集。例如，以下任务会把报告和 trace 收进本次运行的产物目录，并保留相对于 `benchmarks/` 的目录结构。

```json
{
  "cwd": "benchmarks",
  "command": ["bash", "./run.sh"],
  "artifacts": ["results/summary.json", "traces/**/*.json.gz"]
}
```

- 路径和 glob 都以任务实际工作目录为基准。`*` 匹配一层，`**` 可以跨多层目录。只收集普通文件，跳过隐藏路径、符号链接及经符号链接访问的文件。没有匹配项时产物清单可以为空。
- 任务失败后也会收集，`run` 和 `wait` 保留任务原始退出码。收集错误会写入运行日志。任务脚本已手动发布的同名产物优先。
- 使用 `remote_workspace` 时，只收集命令执行期间新增或改动的匹配文件。RunRelay 在同步后、执行前记录原有文件的状态，在释放工作目录锁前完成收集。

要在任务结束后立即下载配置收集到的产物，运行 `runrelay run bench --artifacts-output ./downloads`。例如，`results/summary.json` 会保存为 `./downloads/results/summary.json`。成功和失败的任务都会尝试下载。单个文件下载失败时继续处理其余产物，已有的不同内容不会被覆盖。任务失败时保留原退出码。任务成功但下载失败时，CLI 返回 1。`--output` 仍用于诊断包。

需要在任务还在运行时发布产物，可以直接写入 `$RUNRELAY_ARTIFACTS_DIR`。例如，先写隐藏临时文件，写完再重命名。

```sh
mkdir -p "$RUNRELAY_ARTIFACTS_DIR/reports"
cp report.json "$RUNRELAY_ARTIFACTS_DIR/reports/.summary.tmp"
mv "$RUNRELAY_ARTIFACTS_DIR/reports/.summary.tmp" "$RUNRELAY_ARTIFACTS_DIR/reports/summary.json"
```

在客户端用运行 ID 查询和下载。清单按名称排序，JSON 每项包含相对路径 `name`、字节数 `size_bytes` 和 `sha256`。首次查询会在服务器读取文件计算摘要，后续查询可复用缓存。成功和失败的运行均可查询，旧运行没有发布目录时返回空清单。

```sh
runrelay artifacts list "$rid" --json
runrelay artifacts get "$rid" reports/summary.json --output ./downloads
```

- **选取文件。** 上例将验证后的文件保存到 `./downloads/reports/summary.json`，并将本地路径输出到标准输出。省略 `--output` 时使用 `~/.cache/runrelay/<主机>/<项目>/<运行ID>/artifacts/`，遵循 `XDG_CACHE_HOME`。本地输出目录需支持文件锁和硬链接，例如 APFS 或 ext4 上的目录。清单包含产物目录下的普通文件，跳过符号链接和点开头的路径。
- **中断后续传。** 在相同输出目录重试同一条 `get` 命令，CLI 会从已保存的字节位置继续。部分数据保存在下载文件旁的隐藏 `.runrelay-*.part` 中，下载结束时核对完整长度、SHA-256 和 SSH 退出状态后才发布文件。远端内容发生变化时会按新摘要重新下载。确认不再续传且没有进行中的下载时，可删除遗留的部分文件。
- **固定版本。** 在 `get` 命令后加 `--sha256 "$digest"` 可要求下载先前清单中的那个版本。下载文件已存在且摘要相同时直接返回其路径；同名文件内容不同时会提示选择其他输出目录。

## 性能实验

任务将测量值写到 `$RUNRELAY_DIAGNOSTICS_DIR/metrics.json`，上限 1 MiB。可以直接写数值对象，也可附上数据集版本、并发数等测量条件。例如，先写临时文件，再重命名发布。

```sh
printf '%s\n' '{"values":{"throughput":1200},"conditions":{"dataset":"sample-v2","batch":8}}' \
  > "$RUNRELAY_DIAGNOSTICS_DIR/metrics.tmp"
mv "$RUNRELAY_DIAGNOSTICS_DIR/metrics.tmp" "$RUNRELAY_DIAGNOSTICS_DIR/metrics.json"
```

在项目配置顶层加入规则。下例允许吞吐量比基线下降最多 3%；延迟指标可设为 `"direction": "lower"`。运行凭证在任务启动前记录上传内容的 SHA-256，因此同一 Git 提交下的两份未提交改动也可以区分。

```json
{
  "inspect_env": ["CUDA_VISIBLE_DEVICES"],
  "metrics": {
    "throughput": {"unit": "items/s", "direction": "higher", "max_regression_pct": 3}
  }
}
```

- **比较已有运行。** 执行 `runrelay compare BASELINE_ID CANDIDATE_ID --json --check`，可查看文件、命令、环境、测量条件及逐项指标差异。`--check` 成功返回 0，确认回退返回 2，证据不足返回 3，操作失败返回 1。
- **运行多轮对照。** 以下命令用同一份项目配置和指标规则，固定两份本地工作树的选定代码，串行执行五对实验，相邻轮次交换顺序。报告包含各轮运行 ID、原始值、中位数和中位绝对偏差（MAD）。至少三对完整、可比的样本才做判定；同一指标的测量落在阈值两侧时返回证据不足。断线后保持输入和实验 ID 相同即可续跑。

```sh
runrelay experiment bench --baseline ../project-baseline --candidate . \
  --rounds 5 --experiment-id scheduler-test-01 --json --check
```

服务启动、预热、压测、采集 trace 和 Perfetto SQL 都放在示例项目中，可以替换成自己的基准程序。[vLLM 与 Perfetto 示例](examples/vllm/README.md)

## Codex 与 Pi

将共享 Skill 安装在运行 RunRelay 的客户端。以下命令适用于已安装 CLI 的用户；已有源码检出时，也可直接复制同一份文件。[查看 Skill](.agents/skills/runrelay/SKILL.md)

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

在已配置 RunRelay 的项目中新建 Codex 会话，或在 Pi 中执行 `/reload`，然后指定真实任务名。例如，Codex 可输入 `$runrelay 运行 unit，若失败就取回错误并修复重测。`，Pi 可输入 `/skill:runrelay 运行 unit，报告运行 ID 和结果。`

## 参与开发

欢迎通过 Issue 提交问题或讨论功能。报告故障时，请附上 `runrelay --version`、客户端与服务器系统、复现命令和已脱敏的错误输出。提交 Pull Request 前可在仓库根目录运行以下检查。[Issues](https://github.com/jiweibo/RunRelay/issues) · [Pull requests](https://github.com/jiweibo/RunRelay/pulls)

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tools/package.py --output-dir ../dist
```

版本格式为 `v0.1.xxx`，打包命令生成对应的 `runrelay-v0.1.xxx.zip`。Linux 上安装 OpenSSH 服务端、rsync、Python pip、venv、libseccomp2、uv、Go、Cargo、rustc 和 C 链接器后，还可执行 `bash tests/loopback.sh`。临时回环 SSH 服务会验证真实传输、诊断、提交恢复和多轮实验，并在禁止构建进程联网时验证 wheelhouse 安装、Go 和 Rust 离线编译及缓存复用。macOS CI 检查项目初始化、文件清单、Linux wheel 选择，以及 Go 和 Rust vendor 包准备。[测试工作流](.github/workflows/test.yml)

**许可证状态**　当前仓库尚未声明开源许可证。
