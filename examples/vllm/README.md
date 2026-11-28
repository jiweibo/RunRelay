# vLLM 压测和 Perfetto 分析

这个示例在同一台 Linux 上启动临时 vLLM 服务和压测客户端，监听 127.0.0.1。bench 与 profile 使用同一组合成请求。bench 给出输出吞吐量和延迟，profile 单独采集 Torch profiler trace 并用 Perfetto SQL 汇总热点。

## 运行示例

在 Mac 上安装 RunRelay，将此目录作为 Git 工作目录使用。如果从压缩包解压且目录不在 Git 仓库中，先在此目录执行 `git init`。示例的 runrelay.json 只同步 vllm.sh 和 hotspots.sql。

Linux 目标需要可用的 GPU，已下载的模型权重及 tokenizer，Bash 4+、setsid、GNU coreutils、curl、python3，以及支持 `vllm serve` 和 `vllm bench serve` 的 vLLM 环境。profile 还需要支持 `--profiler-config`、`/start_profile` 和 `/stop_profile` 的 vLLM 版本，以及 PATH 中的 `trace_processor_shell`。按远端实际路径和 GPU 分配修改以下命令。

```bash
runrelay add-target vllm-lab --host gpu-lab --venv /opt/venvs/vllm \
  --env MODEL_DIR=/srv/models/test --env CUDA_VISIBLE_DEVICES=0
cd examples/vllm
runrelay doctor
runrelay files
runrelay run bench
profile_id=$(runrelay run profile)
```

`gpu-lab` 是 Mac 上的 SSH 别名。已有目标也可以用 `runrelay --target 已有目标 run bench` 选择，确保它提供 MODEL_DIR 和 vllm 命令。doctor 检查通用执行环境。先跑 bench 可验证模型加载和客户端参数，再跑 profile 验证采集接口。使用租用的 GPU 或作业调度系统时，需在已有分配内运行。

示例配置从 v0.1.012 起为 bench 和 profile 声明同一组 `gpu0`、`port:18901`。若改用其他卡或修改 `PORT`，请同步更新两个任务的资源名称及实际设备、端口设置。运行期间可用 `runrelay resources` 查看持有者和运行 ID。在 Slurm 上请使用计算节点分配的 GPU 和端口。[共享 GPU 与 Slurm 配置](../../README.zh-CN.md#共享-gpu-与命名资源)

## 放进自己的 Git 项目

将 vllm.sh 和 hotspots.sql 一起复制到项目的 scripts/perf/ 下，在该项目 runrelay.json 的 include 中加入这两个文件和所需源码。在 tasks 中加入以下两个条目。脚本会在自身目录读取 SQL。

```json
{
  "bench": {
    "env": {"PYTHONPATH": "."},
    "resources": ["gpu0", "port:18901"],
    "resource_wait": 120,
    "command": ["bash", "scripts/perf/vllm.sh", "bench"]
  },
  "profile": {
    "env": {"PYTHONPATH": "."},
    "resources": ["gpu0", "port:18901"],
    "resource_wait": 120,
    "command": ["bash", "scripts/perf/vllm.sh", "profile"]
  }
}
```

上述 PYTHONPATH 适用于 Python 包位于项目根目录的布局。若位于 src/，改为 src。核对远端 `python -c 'import vllm; print(vllm.__file__)'` 的结果，确保本次同步的代码实际参与运行。项目包含 C++ 或 CUDA 改动时，应在项目任务脚本中按项目的构建流程重新编译，确认本轮服务加载了新产物，再测量性能。

## 指标与诊断

任务先做四个请求的预热，然后打印正式测量结果，包括当前 vLLM 版本提供的 completed、output_throughput、p99_ttft_ms、p99_tpot_ms、p99_e2el_ms。可通过项目任务的 env 调整 PROMPTS、CONCURRENCY、PORT、START_TIMEOUT 和 CLIENT_TIMEOUT。基线与候选使用相同环境、相同负载，分别多次运行 bench。再根据 profile 的算子、GPU kernel 和拷贝耗时提出候选改动，回到 bench 验证实际收益。

示例将正式测量的吞吐量和可用延迟写入 RunRelay 的 `metrics.json`。预热数据仅用于检查。项目示例将输出吞吐量的回退阈值设为 3%，P99 首 token 延迟的回退阈值设为 5%，可根据环境的测量波动调整。模式、并发数、请求数、种子和输入输出长度随测量记录，目标模型目录和 CUDA_VISIBLE_DEVICES 随运行凭证记录。分别保存改动前后两次 `runrelay run bench` 打印的 ID，再运行以下命令。比较 bench 和 profile 时，报告会标明测量条件不同。

```bash
runrelay inspect "$candidate" --json
runrelay compare "$baseline" "$candidate" --check
```

在候选配置目录中，将 BASELINE_WORKTREE 设为基线工作树的绝对路径，两份配置都包含待测代码的上传清单时，可以使用同一项目配置分别提交五轮。若压测期间 SSH 断开，用同一实验 ID 和同一输入重试。查看 JSON 中每轮的原始吞吐、延迟以及总体中位数和 MAD。

```bash
runrelay experiment bench --baseline "$BASELINE_WORKTREE/examples/vllm" --candidate . \
  --rounds 5 --experiment-id vllm-bench-01 --json --check
```

完整的结果 JSON、日志和 trace 保存在启动输出 `Artifacts` 给出的远端目录。每份 trace 的 Perfetto 统计包含调用次数、累计耗时和单次最大耗时，跨线程及重叠区间的累计值可能超过实际经过的时间。若统计为空，先检查 trace 的 slice.category 并调整 hotspots.sql。

服务退出时，示例将 server.log、warmup.log、measure.log 和热点摘要 hotspots.log 中已有文件的末尾各最多 1 MiB 写入 RunRelay 的诊断目录。`runrelay run` 会在任务失败时取回诊断，手工获取可执行 `runrelay fetch 运行ID`。若要限制日志中的业务数据，请在测试脚本和服务日志配置中做脱敏处理。

## 先查看热点，再取回选定的 trace

使用 v0.1.008 或更新的客户端提交任务后，示例会在服务端进程结束时发布已有的 `vllm/measure.json`、`vllm/hotspots.log` 和 `vllm/traces/` 下的 trace。发布使用同一文件系统上的硬链接，数 GB 的 trace 只占用一份文件数据。失败运行也可以查询已经生成的产物。

```sh
runrelay artifacts list "$profile_id" --json
summary=$(runrelay artifacts get "$profile_id" vllm/hotspots.log)
head -n 40 "$summary"
```

摘要中每个 `Trace:` 行给出对应的产物名称。将要查看的一项复制给 `trace_name`，即可只下载该文件并在本地 Perfetto 中打开。任务日志也会打印热点摘要的前 8 KiB，可通过 `runrelay log "$profile_id"` 查看。

```sh
# 使用本次清单里的实际名称
trace_name='vllm/traces/rank 0/gpu.json.gz'
runrelay artifacts get "$profile_id" "$trace_name" --output ./profiles
```

连接中断时，保留部分文件并重试最后一条命令，即可续传和校验。模型和数据集仍由服务器就地读取。
