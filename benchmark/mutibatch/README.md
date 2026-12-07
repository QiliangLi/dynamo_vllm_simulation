# 四实例多批次 benchmark

这三份冻结 trace 用于同一组 prefill 读算配对实验。四个 worker 共享 25 GB/s。每个 worker 的批次队列深度为 2，最多 8 条运行序列，每步最多计算 49,152 token。KV 按 16 层流水读取，Dynamo 排队阈值为 100。

| 输入 | 请求数 | 计划发送窗口 | 远端 KV 读取量 |
| --- | ---: | ---: | ---: |
| [AgentX 360 + Mooncake Chat 180](agentxmooncake_coldchat_540_50s_4_25GBps/README.md) | 540 | 50 秒 | 839.52 GB |
| [Mooncake Synthetic](mooncake_synthetic_720_30s_4_25GBps/README.md) | 720 | 30 秒 | 674.48 GB |
| [Mooncake Synthetic 全量](mooncake_syntheticfull_3993_275s_4_25GBps/README.md) | 3,993 | 275 秒 | 2,561.97 GB |

540 条直接复用仓库已有的压缩 trace 和请求明细。720 条使用多批次回放的 30 秒冻结版本。全量版的到达时间已冻结为 275 秒。目录中的行号指冻结输入内的位置。逐请求 ID、输入 token、计划到达时间和远端前缀命中均保留。

## 校验与回放

在仓库根目录执行。校验输出会核对三份 trace 的 SHA-256、请求明细和读取量。每个用例的 `config.json` 保存研究回放配置。

```bash
python3 benchmark/manage.py --collection mutibatch list
python3 benchmark/manage.py --collection mutibatch verify
python3 benchmark/manage.py --collection mutibatch catalog --check
```

按[读算配对仿真指南](../../docs/prefill-pairing.md)准备 Dynamo 和 CPU vLLM 环境，再把任意一个用例的 `trace.jsonl.gz` 直接传给运行器。例如：

```bash
TRACE=benchmark/mutibatch/mooncake_synthetic_720_30s_4_25GBps/trace.jsonl.gz
bash scripts/prefill_pairing/run.sh v2.3 "$TRACE" "$HOME/mutibatch-720-v23"
```

旧 benchmark 运行器中的 `export_only` 指通用入口只负责校验和导出。配对仿真使用上面的专用入口。[集合目录](benchmark目录.md)
