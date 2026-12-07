# Benchmark目录

本表从各文件夹的 manifest.json 生成。新增负载后运行 python benchmark/manage.py --collection mutibatch catalog 更新。

| Benchmark（点击查看说明） | 来源 / 特征 | 请求数 / 窗口 | 实例 / 带宽 | 新计算 token（比例） | 读取 GB | 类别数量 | 计算模型 / 反馈 | 支持状态 |
|---|---|---|---|---|---|---|---|---|
| [agentxmooncake_coldchat_540_50s_4_25GBps](agentxmooncake_coldchat_540_50s_4_25GBps/README.md) | agentxmooncake / coldchat | 540 / 50s | 4 / 25 GB/s | 2984132（18.893948%） | 839.515111 | AgentX:360/Mooncake Chat:180 | prefill_fit / first_token | [配对仿真入口](../../docs/prefill-pairing.md) |
| [mooncake_synthetic_720_30s_4_25GBps](mooncake_synthetic_720_30s_4_25GBps/README.md) | mooncake / synthetic | 720 / 30s | 4 / 25 GB/s | 2076788（16.790945%） | 674.477638 | remote_read:459/zero_read:261 | prefill_fit / first_token | [配对仿真入口](../../docs/prefill-pairing.md) |
| [mooncake_syntheticfull_3993_275s_4_25GBps](mooncake_syntheticfull_3993_275s_4_25GBps/README.md) | mooncake / syntheticfull | 3993 / 275s | 4 / 25 GB/s | 21193515（35.154881%） | 2561.973158 | remote_read:1762/zero_read:2231 | prefill_fit / first_token | [配对仿真入口](../../docs/prefill-pairing.md) |

## 来源与构造说明

- **agentxmooncake_coldchat_540_50s_4_25GBps**：AgentX 和 Mooncake Chat 分别冷启动，复用已发布 540 条 trace。 来源：AgentX 360 + Mooncake Chat 180，原行号 1—540。输入 SHA256：6676c26c71a9fc28438909f4ea56f0124e9a323d735b23a5b6cbea6a2164d669。
- **mooncake_synthetic_720_30s_4_25GBps**：复用多批次回放的 30 秒 Synthetic 输入。 来源：Mooncake Synthetic，原行号 1—720。输入 SHA256：a00dae0398ca1740638f23abc0e0b6ac8509e14d1b510e5f27ce0da19efea398。
- **mooncake_syntheticfull_3993_275s_4_25GBps**：保留 3,993 条全量输入按首次出现推导的冷启动命中，沿用 275 秒到达计划。 来源：Mooncake Synthetic，原行号 1—3993。输入 SHA256：b1b772a9edadb394e5ff3c2fae5b2bdfdd39144daa075428ab089db611c13374。

## 附录：字段与类别

- server_stack_v1：本次四实例MiniMax固定输入，保留原始token和计划到达，不重采样。窗口表示0到标称截止时刻，末次请求可早于截止。目录标有四实例入口的用例可用专用运行器。仅校验、导出条目见各自说明。
- 名称顺序：数据来源_数据特征_请求总数_发送窗口_计算实例数_存储带宽。时间用 s；GBps 表示十进制 GB/s，1 GB = 10^9 B。带宽指单共享池，不是每实例独享带宽。
- random：未按 ABC/ABCD 人为分配请求类别。不表示随机打乱、无采样或命中未处理。两份 random 的命中规则不同，见来源说明及各自 manifest。
- mooncake 来源的 abc / abcd：总 input 的约 4% 为全局新算预算。A 重读轻计算（新算 1—16 token）；B 轻读重计算（承接剩余额度）；C 零读（短请求全部重算）；D 重读重计算（最长 20 条各新算 2033—2046 token）。按长度选类别后恢复原 trace 顺序，不按类别重排。
- synthetic 来源的 abc：固定三种请求形状，A 重读轻计算、B 较轻读且计算更重、C 零读且计算时间接近 A。h/u 取自 manifest 的 class_shapes，不使用 Mooncake 全局 4% 规则；保留 seed416 原到达顺序。
- 表中 A/B/C/D 是人工或离线展示标签，不是运行期 TFS P75 轻重分类。random 的 A/B 不按 ABC 构造解释。
- 新计算比例 = sum(u)/sum(input)。逐请求约 4% 与整批全局约 4% 不等价；block16 影响取整。h 为有效远端命中 token，u 为新计算 token，input=h+u。
- 默认窗口是首个计划到达到最后一个计划到达的间隔；manifest 有 arrival_mapping 时按其时间原点到末次计划到达定义，保留首请求之前的间隔。实际发送迟到和整轮完成时间另行统计。实例数为逻辑实例数，不等于物理 GPU/NPU 数量。
- config.json 是本负载运行配置，config.historical.json 只用于追溯。模型版本、反馈、block、SLO 以配置及合同为准，不从名称猜测。T0/期限按当前配置重算，不能复用另一模型或带宽下的旧期限。
- 可运行：当前交付运行器支持。仅校验、导出：不得套用其他负载默认条件。AgentX 有 39 条超过 131072 token，最长 300480，涉及公式外推。所有计算时间均为解析仿真，不是实机测量。
