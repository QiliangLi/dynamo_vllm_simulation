# 四实例 prefill 读算配对运行入口

各版本共用一个 CPU 仿真入口。把版本作为第一个参数传入，第二个参数给冻结的 trace，第三个参数给新的结果目录。Dynamo 负责路由，组批发生在目标 worker 的 vLLM 等待队列中。候选选中后，原生调度器继续查 KV 命中、分配块并扣除 token 预算。

## 版本和代码位置

| 仿真版本参数 | 首条与后续搭档的选择 | 仿真策略源码 | 已有真机 replay 参数 |
|---|---|---|---|
| `v0` | 固定 6.25 GB/s 判重，空批选读字节最多的重读。随后选正收益搭档，按两条重读的历史规则限制补批。无重读时走 FCFS。 | [V0](../scripts/prefill_pairing/v0/prefill_batching.py) | `--prefill-pairing v0` |
| `v1` | 每步按本地候选正需求的 P75 与 6.25 GB/s 取较大值。空批选最早到达的重读，保留两条重读限制和正收益要求。 | [V1](../scripts/prefill_pairing/v1/prefill_batching.py) | 仅有仿真实现 |
| `v2` | 本步首次从 waiting 选取时优先最老重读。取消两条上限，后续找正收益搭档。某次选不到时，尝试 FCFS 队首。 | [V2](../scripts/prefill_pairing/v2/pairing_v2.py) | `--prefill-pairing v2` |
| `v2.2.1` | 首条优先最老重读。之后按 FCFS 加入合批后仍放得进带宽预算的重读。转到轻读评分后，本批只选轻读。 | [V2.2 共用选批代码](../scripts/prefill_pairing/v22/pairing_v2.py) | `--prefill-pairing v2.2.1` |
| `v2.2.2` | 进入轻读阶段时记下需求最小的可选重读。轻读入批后，如果这条重读重新放得下，就切回重读阶段。 | [V2.2 阶段切换](../scripts/prefill_pairing/v22/pairing_v2.py) | `--prefill-pairing v2.2.2` |
| `v2.3` | 在 V2.2.2 上增加轻读老化和短零读快跑。符合条件的轻读被跳过至少四轮后可在轻读阶段优先。空批有至少三条合格短零读时，先尝试独立成批。 | [V2.3 短批和老化](../scripts/prefill_pairing/v22/pairing_v2.py) | `--prefill-pairing v2.3` |
| `v2.4.1` | 异步原策略。保留 V2.3 轻读收益评分、老化和短零读快跑。批次开始执行时上报带宽需求，保留读完反馈。 | [执行开始上报](../scripts/prefill_pairing/v2/prefill_batching.py) | 仅有仿真实现 |
| `v2.5.0` | 异步轻读 FCFS。B 阶段按到达时间选轻读，关闭轻读老化。沿用 V2.4.1 的带宽反馈、短零读快跑以及由 B 切回重读阶段的规则。 | [轻读 FCFS](../scripts/prefill_pairing/v22/pairing_v2.py) | 仅有仿真实现 |

从 V1 开始，P75 指本 worker 本步队首最多 128 条可选请求中的正带宽需求分位数。配对评分使用同一步的可用带宽估计，对比已有批和候选分开执行、合批执行的预计耗时。V2.2 的带宽约束用于判断是否继续加重读。首条重读可以独自超过预算。

## 运行仿真

在 Linux 或 WSL 的交付仓库根目录运行。环境沿用已有的 CPU vLLM 和 Dynamo 1.2 构建。首次安装步骤见[服务器仿真环境说明](服务器三实例仿真.md)。[多批次 benchmark](../benchmark/mutibatch/README.md)提供 540、720 和 3,993 条冻结输入。下面用 720 条、30 秒档演示。运行器从 JSONL 或 gzip 文件读取计划到达时间。

```bash
export DV_PYTHON="$PWD/dynamo_vllm_cpu_sim/.venv/bin/python"
export DYNAMO_PYTHON_DIR="$HOME/.cache/dynamo-server-sim/build-1.2/python"
# 如果 Ascend 上游源码单独安装，设置 DV_UPSTREAM 为包含 ascend/ 的目录
TRACE="$PWD/benchmark/mutibatch/mooncake_synthetic_720_30s_4_25GBps/trace.jsonl.gz"
OUT=$(mktemp -d "$HOME/prefill-pairing.XXXXXX")

(
set -e
for VERSION in v0 v1 v2 v2.2.1 v2.2.2 v2.3 v2.4.1 v2.5.0; do
    bash scripts/prefill_pairing/run.sh "$VERSION" "$TRACE" "$OUT/$VERSION"
done
)
```

只跑一版时，直接执行 `bash scripts/prefill_pairing/run.sh v2.3 "$TRACE" "$OUT/v23-single"`。各轮顺序启动四个 worker，共用固定端口。运行器在每轮输出下准备独立的 `harness/`。请求结果位于 `run/report.json`，调度步骤位于 `run/worker*.steps.jsonl`，存储统计位于 `run/storage.final.json`。

这套配置使用四实例、共享 25 GB/s、每实例最多 8 条序列、每步 49,152 token 和 125 个工况的 MiniMax Hmax 批计算模型。仿真的 Dynamo 排队阈值为 100。V2.4.1 和 V2.5.0 都使用异步调度，每实例批次队列深度为 2。[运行入口](../scripts/prefill_pairing/run.sh) · [仿真配置](../scripts/prefill_pairing/config.json)

## 服务器上复用已 prepare 的 seed

本节适用于已经部署四 worker OD、TFS ReadGate，并支持 `--force-light --tfs-policy tfs` 的服务器环境。基础安装器接入回放脚本、worker 的 ReadGate 和 OD 完成反馈。V2.3 增量安装器在此基础上接入短批和老化。源码在[真机基础包](../server/prefill_pairing/prefill_pairing_275)和[V2.3 增量包](../server/prefill_pairing/prefill_pairing_v23)。

首次安装时，在服务器上将 `PKGS` 设为本仓库检出目录中的 `server/prefill_pairing` 绝对路径。在服务空闲时运行。下例先在交付仓库根目录记录包的位置，再进入服务目录。已安装 V2.2.2 时从增量包开始。已安装 V2.3 时直接回放。

```bash
PKGS="$PWD/server/prefill_pairing"
cd /home/lql_agent/auto_deploy_vllm/drt_dev
python3 "$PKGS/prefill_pairing_275/install.py" --check &&
    python3 "$PKGS/prefill_pairing_275/install.py" --apply &&
    python3 "$PKGS/prefill_pairing_v23/install.py" --check &&
    python3 "$PKGS/prefill_pairing_v23/install.py" --apply
```

安装完成后，按原启动命令重启四个 vLLM worker，等模型重新注册。若安装器无法从进程或 worker 启动脚本定位 TFS runtime，可给安装命令加 `--runtime /实际路径/source/tfs-runtime`。切换版本通过请求携带的参数生效。下面的 `SEED` 使用 prepare 打印的 `replay_seed.json` 绝对路径。

```bash
BENCH=benchmark_tools_20261116/benchmark.py
COMMON=(--seed "${SEED:?请先设置 prepare 输出的 replay_seed.json}" --mode paced
        --concurrency 1024 --force-light --tfs-policy tfs)
(
set -e
for VERSION in v0 v2 v2.2.1 v2.2.2 v2.3; do
    python3 -u "$BENCH" replay "${COMMON[@]}" \
        --prefill-pairing "$VERSION" --label "pair_$VERSION"
done
)
```

所有版本使用同一条 seed、并发和时间缩放。若使用 300 秒档的 seed 复现 275 秒实验，在 `COMMON` 中追加 `--time-scale 0.9166666666666666`。默认 FCFS 对照使用同一组公共参数，省略 `--prefill-pairing`。检查 worker 日志中的 `prefill_pairing_step.pairing_version` 可以确认实际策略。V2.3 还可运行 `python3 "$PKGS/prefill_pairing_v23/verify.py" "$OUTPUT"`，其中 `OUTPUT` 为该次 replay 打印的结果目录。
