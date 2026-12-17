# A2 四实例读算配对 · V2.5.0

本分支只交付服务器的 FCFS 对照和 V2.5.0。两个方案使用同一套 Dynamo、vLLM 插件和客户 OD KV Connector。用同一份 prepare 结果回放两次，第二轮加 `--prefill-pairing v2.5.0`。算法选的是下一条进入 vLLM 原调度流程的请求，实际命中查询、KV 块分配、失败处理和执行仍由原路径完成。

## 从哪里开始读

| 想确认的问题 | 对应代码 |
| --- | --- |
| 客户端传了什么 | [benchmark 增量补丁](benchmark_tools_20261116/install.py) 与 [客户端统计](benchmark_tools_20261116/engine.py) |
| 前端如何登记、路由和透传 | [Dynamo 补丁](dynamo/a2.patch)、[Rust 入口](dynamo/overlay/lib/llm/src/http/service/tfs_ingress.rs)、[central](runtime/tfs_runtime/ingress_control.py) |
| 如何接入 vLLM 和 Ascend | [插件](runtime/tfs_runtime/worker.py) → [调度器兼容层](runtime/tfs_runtime/scheduler_compat.py) → [ReadGate](runtime/sim/stack/scheduler_admission.py) → [选批注入](runtime/sim/stack/prefill_pairing.py) |
| 谁先入批，何时切换轻重读 | [分类和 A/B 切换](runtime/sim/stack/pairing_versions.py)、[短批和轻读 FCFS](runtime/sim/stack/pairing_v23.py)、[计算估时](runtime/sim/stack/minimax_prefill_batch.py) |
| 何时更新、释放带宽 | [四实例共享账本](runtime/sim/stack/pairing_bandwidth.py) 与 [TP 读事件](od_inflight_a2_profile/_a2_customer/adapter/worker.py) |
| 哪些是客户代码 | [客户原始 8 个模块](od_inflight_a2_profile/_a2_customer/upstream)、[A2 适配](od_inflight_a2_profile/_a2_customer/adapter)、[模块选择器](od_inflight_a2_profile/selector.py) |
| 如何看 GET、PUT 和 MoE 时间 | [轻量采集](od_inflight_a2_profile/README.md)、[统计代码](od_inflight_a2_profile/profile_stats.py)、[设备采集工具](profile_tools) |

`pairing_v23.py` 和 `V23Batch` 沿用服务器实际文件名和类名。该类只实现 V2.5.0。`runtime/sim` 是插件和 central 使用的运行时依赖。本分支没有模拟设备或历史调度器的入口。

## 一轮调度怎样发生

1. 两轮都使用 `--force-light --tfs-policy tfs`。central 保留预计远端读取字节，关闭重读准入等待。V2.5.0 的 worker 独立计算本地重读线。FCFS 保持原队列顺序。
2. 插件启动时检查 `Scheduler.schedule` 的源码签名，通过抽象语法树注入选批和入批记账。Ascend 的 BalanceScheduler 只支持关闭 balance 的路径。
3. 若本步尚无计算任务且至少有 3 个空位，先检查短批。候选须为零读、输入不超过 1,536 token、单条估时不超过 60 ms。至少 3 条且合批估时不超过 120 ms 才单独成批。
4. 常规批扫描队列前 128 条。用预计远端字节除以首步预计计算时间，取正需求的第 75 百分位与 6.25 GB/s 中的较大值作为本批重读线。首选可调度的最早重读，没有重读时按到达顺序选。
5. A 阶段按到达顺序寻找加入后整批需求仍在预算内的重读。转入 B 阶段时记录未选重读里需求最低的候选。B 只按到达顺序取可接纳的轻读。若入批后有余量、记录的重读又放得下，就回到 A。没有老化抢占。没有轻读可选时 B 可以结束本批。
6. 组批完成后，把本批读需求和标签放入 OD 元数据。worker 提交首个读包前登记，两个张量并行进程都结束本批读取后释放。零读批由 rank 0 刷新。首次预算为 18 GB/s。后续缓存取 `max(25 − S, 25 / (N + 1))` GB/s，S 是其他在读实例的需求之和，N 是它们的数量。该值是异步选批的估计，不能代表设备实测速率。

## 部署环境

面向同机 4 个实例，每实例两张卡，MiniMax M2.5 量化 16 层，Eager，异步调度，8 个运行名额，单步 49,152 token，块长 128，单请求最大长度 98,000。本地前缀缓存关闭，保留 OD KV 事件。central 配置里的 50,000 是参考模型预算，实际执行上限来自 worker 命令行。Dynamo 路由排队阈值为 100，流超时为 300 秒。测试环境将三个 busy 阈值设为 `None`。它会关闭这些过载保护，请在独立压测环境复现。

| 组件 | 复现基线与接入方式 |
| --- | --- |
| Dynamo | [1.2.0 源码及构建说明](dynamo/README.md)，Rust wheel 加 Python 组件 |
| vLLM | [v0.20.2 调度器参考源码](https://github.com/vllm-project/vllm/blob/bc150f50299199599673614f80d12a196f377655/vllm/v1/core/sched/scheduler.py)，保留安装环境中已有的 A2 版本 |
| vLLM-Ascend | [0.20.2rc1 参考源码](https://github.com/vllm-project/vllm-ascend/tree/367b8e62da799870a7476ce34f5f7658589a8aad)，沿用原容器及算子库 |
| OD | [pyxyzc/vllm 固定提交](https://github.com/pyxyzc/vllm/tree/f5a346f02c2cafcb6b98aa3eb1125c982947786b/vllm/distributed/kv_transfer/kv_connector/v1/od_kv_storage)，保留原实现与独立适配层。前端使用 Dynamo |
| 存储边界 | [xpu_interface.py](od_inflight_a2_profile/_a2_customer/upstream/xpu_interface.py) 调用 `rdma`。需现场提供 NIDS RDMA SDK、Python 绑定、端点和盘框服务 |

此目录对应服务器的 `drt_dev`。由已有真机源码、发布补丁与实测参数整理。未收录运行镜像、权重、原始请求正文、历史日志、设备库或现场凭据。参考上游与服务器内部版本存在差异，不能把上游 checkout 当成服务器镜像。保留原容器的 Python 3.11、CANN、PyTorch、torch-npu、vLLM、Ascend、Dynamo 依赖、etcd 和 NATS。

## 安装

在隔离的服务副本上操作。先按 [Dynamo 说明](dynamo/README.md) 复用已部署的兼容 release 或构建新副本。以下命令在交付根目录执行，使用同一个 Python 环境。安装器会修改指定 vLLM 包的入口和本地 benchmark 文件，无需先装旧策略。

```bash
python3 -m pip install --no-deps --no-build-isolation -e ./runtime
export VLLM_ROOT=/vllm-workspace/vllm
OD="$VLLM_ROOT/vllm/distributed/kv_transfer/kv_connector/v1/od_kv_storage"
PKG=od_inflight_a2_profile
python3 "$PKG/install.py" --od "$OD" --check &&
python3 "$PKG/install.py" --od "$OD" --apply
python3 benchmark_tools_20261116/install.py --check &&
python3 benchmark_tools_20261116/install.py --apply
```

安装器把客户代码和适配层放在独立目录。保留原 worker、scheduler 和 factory 注册。回滚时在停止 worker 后执行 `python3 "$PKG/install.py" --od "$OD" --rollback`。如需回到原服务，恢复启动时使用的 runtime、Dynamo release 和原启动脚本。

## 启动

使用现场已有的 4 份 RDMA 配置。`RDMA_CONFIG_DIR` 下需要 `config0` 至 `config3`，各含 `rdma_example.cfg` 和 `rdma_endpoint.cfg`。[模板](test_config)只说明字段，地址、端口和 KV 命名空间必须使用实际值。保留每进程每 IP 1,024、每队列对 256 的配置值，实际限制也受服务端协商值影响。模板中 `num_layers` 属于 SDK 示例项，模型层数由加载的权重决定。

先设置环境变量。多终端启动时要保证各终端使用相同的配置，central 和 frontend 共用同一个本地令牌。重复启动前先确认没有旧进程占用同一张卡、端口或共享文件。

```bash
export HEAD_NODE_IP='<本机服务地址>' GLOO_SOCKET_IFNAME='<网卡名>'
export MODEL='<16 层模型目录>'
export NIDS_LIB_DIR='<librdma 所在目录>' NIDS_PYBIND_DIR='<rdma Python 绑定目录>'
export RDMA_CONFIG_DIR='<现场 test_config 绝对路径>'
export DYN_TIER_PROFILE_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
export OD_INFLIGHT_ADAPT=paired
# 需要轻量采集时，在启动 worker 之前设置 OD_INFLIGHT_PROFILE=1。
bash 5.run_tfs_central.bash --tfs on --idle-bypass off
bash 4.run_dynamo.bash --tfs on
for w in 0 1 2 3; do
  DYN_SYSTEM_PORT=$((18200+w)) bash "$w.run_vllm_single_minimax_m2.5.bash" --tfs on --batch-size 8 --idle-bypass off
done
```

每个脚本都在后台启动一个进程组。若需要逐个启动，将循环换成单条，例如 `DYN_SYSTEM_PORT=18202 bash 2.run_vllm_single_minimax_m2.5.bash --tfs on --batch-size 8 --idle-bypass off`。日志在 `/tmp/dynamo-logs/`。检查四个 worker 各自的两个 rank 都有本次启动的 `[OD_INFLIGHT] active` 记录，并确认 frontend 已发现四个实例。`curl -fsS http://127.0.0.1:8000/v1/models` 应显示 `minimax`。停止单个实例用 `bash stop_dynamo.sh worker2`。

## 同一份 720 请求的对照

```bash
TOOLS=benchmark_tools_20261116
BENCH="$TOOLS/benchmark.py"
mkdir -p "$TOOLS/results"
OUT=$(mktemp -d "$PWD/$TOOLS/results/a2_XXXXXX")
python3 -u "$BENCH" prepare --benchmark mooncake_synthetic_720_30s \
  --prepare-concurrency 1 --force-light --reindex-od-hits --label shared_prepare \
  --output "$OUT/shared" &&
SEED="$OUT/shared/replay_seed.json" &&
bash od_inflight_a2_profile/compare.sh --seed "$SEED" --concurrency 720 --force-light --tfs-policy tfs
```

prepare 只准备 459 条有前缀的请求，完整回放为 720 条。该对照保持两组 replay 禁写，依次跑 FCFS 与 V2.5.0。`verify.py` 检查完成数、组批版本以及两卡首次 GET 成功标记。任一组失败或跳过请求时，先检查服务日志。请求成功不保证所有 PUT 持久化。

[客户端说明](benchmark_tools_20261116/README.md)含每组单独运行、540 和 3,993 条负载、写回实验及 SLO 口径。`--replay-phase2-dump on` 用于 `run` 或 `send`。保留原始 `replay` 的禁写行为。启用轻量采集后，可用 `python3 od_inflight_a2_profile/profile_write_720.py --dump on` 观察 FCFS 写回。该脚本保持原实验的 prepare 并发 2。已知存储异常可能同时影响后续读写，需单独核对 SDK 日志。

## 本地验证

```bash
python3 -m unittest discover -s tests
python3 -m unittest discover -s od_inflight_a2_profile
python3 -m unittest discover -s benchmark_tools_20261116
python3 -m unittest discover -s profile_tools/tests
```

设置 `VLLM_ROOT` 后，调度器测试读取对应版本的真实 `Scheduler.schedule`。没有源码会跳过该项。Dynamo 透传测试在应用补丁后运行。测试使用模拟的设备与存储，不能代替 A2 上的完整回放。
