# A2 读算配对基准

在交付目录根部执行下列命令。客户端沿用服务器的 `benchmark.py` 和 `engine.py`。与服务器相同，补丁向 `replay` 加入组批参数。这里只提供默认 FCFS 和 V2.5.0。客户端不负责启停服务。

## 安装客户端补丁

```bash
TOOLS=benchmark_tools_20261116
BENCH="$TOOLS/benchmark.py"
python3 "$TOOLS/install.py" --check &&
python3 "$TOOLS/install.py" --apply &&
python3 "$BENCH" replay --help
```

`--check` 只预检。`--apply` 仅修改同目录的 `benchmark.py`，重复执行不会再次修改。服务端需要另行部署调度插件和 OD 适配层。两组都使用 `OD_INFLIGHT_ADAPT=paired`，保持 Dynamo、central 和各 worker 配置一致。

## 用同一份输入对照

目录中只有负载规格，不含历史请求正文、模型文件或测试结果。指定 `--benchmark` 后，客户端通过本地模型的 tokenizer 生成新文本。生成需要 `transformers`。模型目录不同时设置环境变量 `MODEL`，或给 `prepare` 或 `run` 加 `--tokenizer /path/to/model`。已有冻结请求时可用 `--trace /path/to/trace` 代替 `--benchmark ...`，该目录须包含 `manifest.json` 和 `requests.jsonl`。如已有有效的 `replay_seed.json` 和对应缓存，直接复用 seed 即可。

| 负载 | 总请求 | 需准备的前缀 | 原发送时长 |
| --- | ---: | ---: | ---: |
| `pilot24` | 24 | 22 | 18 s |
| `agentx_mooncake_540_50s` | 540 | 527 | 50 s |
| `mooncake_synthetic_720_30s` | 720 | 459 | 30 s |
| `mooncake_synthetic_3993_300s` | 3993 | 1762 | 300 s |

先准备前缀。以下命令在 Bash 中使用。若只生成新前缀，可省略 `--reindex-od-hits`。已有 OD 数据需要向 Dynamo 补索引时保留此参数。

```bash
mkdir -p "$TOOLS/results"
OUT=$(mktemp -d "$PWD/$TOOLS/results/compare_XXXXXX")
python3 -u "$BENCH" prepare --benchmark mooncake_synthetic_720_30s \
  --prepare-concurrency 1 --force-light --reindex-od-hits \
  --label shared_prepare --output "$OUT/shared"
SEED="$OUT/shared/replay_seed.json"
```

确认准备完成后，顺序回放两次。两组都给 central 发送强制轻读标记，保留命中画像。V2.5.0 在 worker 上独立判定重读。两组的 `--label` 只用于标记结果。

```bash
COMMON=(--seed "$SEED" --concurrency 720 --force-light --tfs-policy tfs)
python3 -u "$BENCH" replay "${COMMON[@]}" --label fcfs --output "$OUT/fcfs" &&
python3 -u "$BENCH" replay "${COMMON[@]}" --prefill-pairing v2.5.0 \
  --label v250 --output "$OUT/v250"
```

V2.5.0 请求在 `kv_transfer_params` 中增加 `prefill_pairing=true` 和 `prefill_pairing_version="v2.5.0"`。两组都发送相同的策略头 `X-TFS-Policy: tfs`、`X-TFS-Force-Light: 1`，各自使用独立的 `X-TFS-Run-Id`。3993 条的 275 秒档使用 300 秒的 seed，给两组都加 `--time-scale 0.9166666666666666`，并将并发上限设为 1024。

## 回放写入

`prepare` 开启写入。`replay` 为复用 seed 固定关闭写入。要测写入，按服务器原有方式使用 `run` 或 `send`。下面的 FCFS 命令会先准备前缀，再执行正式请求，两阶段都写入。改成 `--replay-phase2-dump off` 可只在正式请求阶段关闭写入。两次 `run` 生成的请求正文不同。

```bash
python3 -u "$BENCH" run --benchmark mooncake_synthetic_720_30s \
  --prepare-concurrency 1 --concurrency 720 --force-light \
  --replay-phase2-dump on --label fcfs_720_write
```

## 结果核对

检查两组的 `replay/summary.md` 和 `replay/summary.json`。比较前核对 trace ID、成功数、失败数、准备失败跳过数。HTTP 请求失败会记入报告，命令仍可能正常退出。HTTP 成功也无法证明前缀已落盘，实际读写需核对 OD 日志。

- 首 token 延迟（TTFT）从实际发出到第一次收到可见文本。P99 取排序后第 `ceil(0.99 × N)` 个已测值。单请求平均完成耗时统计所有成功请求。
- 客户服务目标（SLO）按完整输入长度分档。上限依次为 4096、8192、16384、32768、51200、65536、131072 token，对应 2、10、20、30、40、45、60 秒，更长的请求为 100 秒。等于上限也达标。已发送失败计未达标，成功但无可见文本计未知。两者均计入有目标请求的分母。跳过的请求单独列出。
- 四个 worker 完成时间使用本机 `/tmp/dynamo-logs/worker{0..3}.log` 关联结果，计时起点是首条正式请求实际发出。关联不完整时不报告四实例均值。

本地测试用 `python3 -m unittest discover -s benchmark_tools_20261116 -p test_tools.py`。测试在临时目录应用补丁，使用本机 HTTP 测试服务验证请求参数和统计。
