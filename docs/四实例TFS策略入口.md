# 四实例 TFS 策略入口

使用 `bash scripts/run_4w25.sh 负载 策略 新输出目录`。以下策略共用四个 worker、每实例批大小 1、MiniMax 16 层和六盘共享 25 GB/s 的 CPU 仿真环境。

## 选择策略

| 参数 | 启用的策略 |
| --- | --- |
| `tfs` | 普通 TFS，P75 判重和整数额度。 |
| `bandwidth` | 带宽加权准入。重读需求须超过均分份额（参考带宽 ÷ 实例数，默认 6.25 GB/s）且达到 P75。central 按需求记账。账本为空时允许一条超过总容量的重读独占许可。 |
| `snapshot-light` | 强制全轻读，开启全量开工上报和本地带宽快照选队。 |
| `snapshot-tfs` | 带宽加权准入加全量开工上报与本地带宽快照选队。它是重读分散对照的 TFS 基线。 |
| `spread5`、`spread10` | 在 `snapshot-tfs` 基础上，重读从 KV 命中相同且原评分在最低分 5% 或 10% 以内的候选中，优先选等待重读少的 worker。 |
| `spread100` | 在 `snapshot-tfs` 基础上，取消候选分差上限。在 KV 命中相同的可用候选中优先减少等待重读条数。 |

开工上报覆盖普通请求，包括低于 1 GB/s 和零外部读的请求。重读分散在 Dynamo 首次路由时读取现有账本中的等待条数。原 α=0.1 路由继续使用同一账本中的等待 token 数。

## 可调参数

策略里的规则常数都从运行配置的 `admission` 节读取，默认值等于上表的出厂行为。入口各档不设这些键；自动调优通过配置下发。取值在 `dynamo_vllm_cpu_sim/sim/request_profile.py` 的 `normalize_config` 里校验。带宽相关的值一律是比例。

| 键 | 默认 | 含义 |
| --- | --- | --- |
| `fair_share_factor` | 1.0 | 均分份额 = 参考带宽 ÷（它 × 实例数）。需求严格大于它才算重读的候选 |
| `quantile` | 0.75 | 判重分位线的分位（已有的键） |
| `heavy_needs_quantile` | true | 需求超过均分份额后，是否还要达到分位线才算重读 |
| `permit_budget_factor` | 1.0 | 许可预算 = 它 × 参考带宽 |
| `max_heavy_permits` | 0 | 同时在持许可的重读条数上限，0 为不限 |
| `light_limit_factor` | 1.0 | 被拒后的轻读上限 = min（剩余额度，它 × 均分份额） |
| `light_pick` | `largest_fit` | 被拒后放得下的轻读里选哪条：`largest_fit`、`smallest`、`earliest` |
| `headroom_factor` | 1.0 | 快照余量 = 它 ×（参考带宽 − 其他实例已登记的需求） |
| `headroom_reserve_fraction` | 0.0 | 快照余量再减去 它 × 参考带宽 |
| `all_over_pick` | `first_heavy` | 快照里全部候选都超限时选哪条：`first_heavy`、`smallest`、`native` |
| `snapshot_order` | `queue` | 快照候选的扫描顺序：`queue`（先 `skipped_waiting` 后 `waiting`）、`pressure`（按需求从小到大） |

已有的键 `admission.retry_interval_wall_s` 和 `routing_accounting.waiting_factor` 照旧可用。校验脚本 `check_read_admission.py` 按同一份配置重算判重和许可规则，所以这些键怎么取值都能过校验。

单元测试在 `scripts/four_worker/test_tuning_params.py`：每个键至少动一次，核对账本、worker 的选队和离线校验三者一致；默认值下其余四个测试文件不变。

## 构建和启动

在 Linux 或 WSL 进入仓库根目录。按 [CPU 环境与 Dynamo 构建说明](服务器三实例仿真.md#构建与启动) 准备 vLLM、Rust 1.96.1 与 NIXL。启用 `spread*` 前，用本分支的 `source_dev/dynamo` 重新构建一次。四个策略档可以共用一个构建。

`$BUILD/python` 里有一个点开头的目录 `.nixl_cu12.mesonpy.libs`，装着 `libnixl.so` 等库。从一个构建目录拼装另一个时必须带上它：`ls` 不带 `-A` 会漏掉点目录，漏掉后每轮回放都在启动时报 `NIXL Python bindings must be installed`。

```bash
export DV_PYTHON="$PWD/dynamo_vllm_cpu_sim/.venv/bin/python"
export RUSTUP_TOOLCHAIN=1.96.1
BUILD="$HOME/.cache/dynamo-server-sim/build-heavy-spread"
bash dynamo_vllm_cpu_sim/scripts/build_server_dynamo.sh "$PWD/source_dev/dynamo" "$BUILD" "$DV_PYTHON"
"$DV_PYTHON" -m pip install --target "$BUILD/python" --no-deps nixl==0.10.1 nixl-cu12==0.10.1
export DYNAMO_PYTHON_DIR="$BUILD/python"
RESULTS=$(mktemp -d "$HOME/four-worker-tfs.XXXXXX")
```

```bash
# 单独运行加权准入或带宽上报
bash scripts/run_4w25.sh synthetic770 bandwidth "$RESULTS/770-bandwidth"
bash scripts/run_4w25.sh synthetic770 snapshot-tfs "$RESULTS/770-snapshot-tfs"

# 重跑两条负载的重读分散对照
for CASE in synthetic770 agentx-mooncake540; do
  for ARM in snapshot-tfs spread5 spread10 spread100; do
    bash scripts/run_4w25.sh "$CASE" "$ARM" "$RESULTS/$CASE-$ARM"
  done
done
```

各轮共用本机监听端口，依次运行。输出目录须是新路径。770 使用 35 秒冻结到达。混合 540 使用 50 秒冻结到达，含 AgentX 360 条和 Mooncake Chat 180 条。`synthetic720` 是 `mooncake_syntheticp625_720_35s_4_25GBps`，35 秒到达，720 条。其他负载名见 [四实例运行指南](四实例25GB运行指南.md)。通过 `benchmark/manage.py` 可独立校验或导出冻结 trace。

**普通 TFS 档跑不了 `synthetic720`。** 回放本身能完成，但它的账本事件约 12300 条，超过入口保留的 10000 条，收尾校验以 `KeyError` 失败。light 约 7900 条，不受影响。开了带宽账本或快照选队的档位改读完整事件日志，也不受影响。

## 输出与报告

- `summary.json` 汇总成功请求数、首 token 延迟、整批以及四实例各自完成时间。整批和实例完成时间以最后一个完整响应计。
- `run/routing.launch.json` 记录 frontend 启动参数。`run/frontend.log` 中的 `TFS_HEAVY_SPREAD` 记录重读候选原分、等待条数和最终落点。
- `run/admission.events.jsonl` 记录重读许可与带宽上报。`run/check.json`、`run/layer_check.json` 和 `run/read_admission.check.json` 保存验收结果。

两份报告均为每档一轮的 CPU 仿真。[Synthetic770 报告](../report/mooncake_synthetictail_770_35s_4_25GBps/README.md) · [混合 540 报告](../report/agentxmooncake_coldchat_540_50s_4_25GBps/README.md)
