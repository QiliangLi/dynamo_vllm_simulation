# 第 17 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0061 | llm | c0061 快照选队按最短服务时间排序（SJF 回填） | bytes/demand_sum × order · schedule · open_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, admission.service_order=True, launch.heavy_spread=5 | rejected | 第 0 级 | - | 筛选阶段回放失败：synthetic720 screen：RunError: replay exited with 1 \| admission_rpc_status.py:65 collect: ms': 32, 'failed_streams': 0, 'pending_streams': 0, 'peak_pending_streams': 1, 'max_pending_streams': 64, 'failure': None, 'error': "ConnectionError('closed or inherited admission Runtime client')"}]} |
| c0062 | llm | 窗口放宽一成：许可预算 1.1 × 参考带宽，快照余量 1.1 | demand_sum × admit · schedule · closed_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, admission.permit_budget_factor=1.1, admission.headroom_factor=1.1, launch.heavy_spread=5 | rejected | 第 1 级 | -3.5% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -1.8%，完成时间改进 -0.8%，方向不全对 |
| c0063 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.125 | demand_sum × admit/order · schedule · closed_loop | admission.light_limit_factor=0.125 | rejected | 第 1 级 | -4.6% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -2.0%，完成时间改进 -0.6%，方向不全对 |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0062（窗口放宽一成：许可预算 1.1 × 参考带宽，快照余量 1.1）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.4% | +2.0% | 2 |  |
| 540 | +48.6% | +17.9% | 2 |  |
| synthetic720 | +28.3% | -0.1% | 2 |  |
| synthetic770 | +23.8% | +5.1% | 2 |  |
| coldchat540 | -7.8% | +4.6% | 2 | 是 |

### c0063（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.125）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.3% | +3.6% | 2 |  |
| 540 | +49.3% | +17.6% | 2 |  |
| synthetic720 | +27.8% | +0.3% | 2 |  |
| synthetic770 | +23.8% | +6.8% | 2 |  |
| coldchat540 | -9.4% | +2.3% | 2 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0062 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -1.8%，完成时间改进 -0.8%，方向不全对 |
| c0063 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -2.0%，完成时间改进 -0.6%，方向不全对 |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0061（c0061 快照选队按最短服务时间排序（SJF 回填））

原因链：代码事实：快照选队开启时 select_waiting 完全被 select_snapshot 取代，候选按队列顺序（skipped_waiting 后 waiting，即 FCFS）扫描，取第一条重读或第一条放得下余量的轻读；light_limit_factor 与 light_pick 在这条路径上是死键。一条长的零读取请求排在队头时，即使后面有一条短的重读在等许可，实例也会先去做长请求，许可空等。改动：账本在到达时把画像里已冻结的无争用服务时间 reference_service_s 写进提示（新字段 service_s，不参与判重与许可规则）；worker 在 admission.service_order 为真时按 (service_s, arrival_time) 排序候选，过滤规则不变（重读照旧走许可，轻读照旧要放得下余量），所以它是「最短作业优先 + 带宽回填」。可观测量：heavy_ttft_mean_s 下降、starved_idle_s 下降（许可空等的时长变短）、许可持有空档变短。为什么决定平均 TTFT：单实例一次只跑一条，平均等待时间由队列里前序作业的长度之和决定，SJF 是它的最优排序；在 synthetic720/770 上重读约 64 ms、零读取约 330–390 ms（由 digest 里读取字节÷需求与计算下界推算），FCFS 让短重读排在长零读取后面。代价：长作业被推迟，light_ttft_mean_s 在 synthetic720/770 上会上升；连续短作业到达时长作业可能饥饿（P95 变差）。

预设的失败形态：失败模式：(1) 408 上类 A（约 132 ms，重读）比类 B（90 ms）和类 C（约 50 ms）都长，SJF 把 A 排到最后，若 B/C 持续到达 A 会饥饿，A 的 TTFT 大幅上升，平均 TTFT 可能不降反升，P95 变差；(2) synthetic720/770 上零读取被推迟，light_ttft_mean_s 上升，若超过重读侧的收益则平均 TTFT 变差；(3) reference_service_s 是画像估计，不是实测，估错时排序退化成按估计值排队；(4) 提示新增字段 service_s 若与校验脚本对提示的逐字段比对不一致，整轮失败（已读 check_read_admission.py：它只比对两份提示相等并重算 pressure_Bps 与 is_heavy_read，不检查键集合；未验证）。自测：未运行仿真，机制是否成立待验证。

全文见 `candidates/c0061/CARD.md`。

### c0062（窗口放宽一成：许可预算 1.1 × 参考带宽，快照余量 1.1）

原因链：参照对象是出厂「带宽加权 + 上报感知 + 分散 5%」。它有两道字节闸门，都是按参考带宽（25 GB/s）的 1.0 倍设的：账本批许可要求「在持 + 本条 ≤ 1.0 × 参考带宽」（base/dynamo_vllm_cpu_sim/sim/stack/read_admission.py acquire，bandwidth_limit_Bps = permit_budget_factor × reference_bandwidth_Bps）；快照选队放轻读要求「需求 ≤ 1.0 ×（参考带宽 − 其他实例已登记需求）」（sim/stack/scheduler_admission.py select_snapshot，headroom_factor）。本候选把两道闸门都放宽到 1.1 倍，其他取值不变。按代码事实推各负载受影响的环节：（a）408：A 类平均需求 10.19 GB/s（digest/gen_17/run_digests.md 408 的类表），2 条 20.4 ≤ 27.5、3 条 30.56 > 27.5，账本的判决在预算 1.0 到 1.2 之间不变；均分份额 6.25 → 6.875 GB/s 仍低于 θ = 10.19，判重不变。受影响的只有快照闸门：2 条 A 在登记时余量从 4.6 升到 5.0 GB/s，B 类（3.39）本来就放得下，所以变化只在快照过期（登记还没销账）时的误挡变少。（b）540 与 coldchat540：A 类 35.2 / AgentX 28.5 GB/s 都超过预算，账本为空时独跑、不为空时一律拒，预算 1.0 到 1.2 之间不变；540 的均分份额仍高于 θ = 0.91，判重不变。coldchat 的均分份额 6.25 → 6.875，判重集合里需求落在这 0.6 GB/s 区间内的请求会从重读变轻读，预期极少（待验证）。（c）synthetic720/770：remote_read 平均 22.94 GB/s，两条重读之和在 25 到 27.5 之间的现在可以同飞；快照余量多一成。这是本候选主要起作用的负

预设的失败形态：（1）两个取值单独都是第 2 级淘汰（c0052 平均 TTFT +1.1% / 完成时间 −0.2%；c0041 +0.3% / −0.1%），淘汰原因是方向不全对：408 与 540 各有 −1 到 −2 的小回退。按上面的代码事实分析，这两个负载上账本判决不变，−1 到 −2 应是噪声，但如果余量放宽让 408 上 2 条 A + 2 条 B 同飞更频繁（需求 27.2 GB/s），A 类的拉伸增加可能超出噪声带（408 3.4% / 4.7%）就淘汰；c0054 正是在 408 上以这种方式在第 3 级淘汰，本候选只把余量从 1.2 降到 1.1，不保证避开。（2）预算从 1.1 到 1.2 时 720/770 由好变坏（c0052 对 c0029、c0048），说明响应对取值不平滑，1.1 上的 +5% 可能只是一轮噪声（720 噪声带 8.0%）；如果 synthetic 上的收益不兑现，本候选就和 c0052 一样止步第 2 级。（3）若机制成立的方向是拉伸而不是排队，overload_s 与 read_stretch_p95 上升而 blocked_total_s 没降，平均 TTFT 持平或变差，signature 不兑现即判机制不成立。（4）coldchat540 上均分份额从 6.25 升到 6.875 可能把少量重读变成轻读，它们不再受账本约束也不再受重读分散路由影响；数量未知（待验证），方向不确定。（5）没有自测数据：只改取值，没有代码与单测，也未申请 smoke；以上全部是假设。

全文见 `candidates/c0062/CARD.md`。

### c0063（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.125）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.light_limit_factor = 0.125（被拒后的轻读上限 = min（剩余额度，它 × 均分份额））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0063/CARD.md`。

## 评价规则（冻结，不能修改；写在这里，免得靠猜）

参照对象：有冠军时是冠军的确认轮次；没有冠军时是出厂参考里总分最高的一档。改进 =（参照均值 − 候选均值）/ 参照均值，正数是改进。
- 每个负载的得分 = 0.5 × 平均 TTFT 改进 + 0.5 × 完成时间改进。排序分 = 0.5 ×（各负载得分的平均值）+ 0.5 ×（最差负载的得分）。
- 第 1 级（每个负载 1 轮）：任何一个负载上，一项指标比参照对象差出噪声带的两倍，即淘汰。
- 第 2 级（合计 2 轮）：相对参照对象，平均 TTFT 改进 > 0 且平均完成时间改进 > 0，并且任何一个负载上任何一个指标不低于 -10%。
- 第 3 级（合计 5 轮，分不出高低时加到 15 轮；同时跑压力套）：
  - 相对参照对象：排序分的 95% 单侧下界 > 0，并且没有任何负载上任何指标出现超出噪声的回退；
  - 相对默认策略 light：两个指标的平均改进都 > 0，并且没有任何负载上任何指标出现超出噪声的回退。
  回退 = 候选均值 − 参照均值 > max(0.5% × 参照均值, 1.645 × 标准误)。
- 冠军前审查：通过第 3 级后，红队审查一次并跑它指定的攻击负载。红队要求修改或否决，即淘汰。压力套上不得比 light 差；留一法：去掉任何一个负载后仍在前三；卡片里承诺的诊断量要兑现，否则记为未解释收益。
- 门禁不过、冒烟失败、回放失败两次：直接淘汰，没有修订。
- 噪声带 = 第 0 代各参考档在该负载该指标上相对标准差的最大值，不低于 0.5%。

冠军：无。连续没有候选通过第 2 级：1 代（满 5 代复盘一次）。停滞阶梯：第 5 级。已放开到第二梯队第 2 档。

| 任务 | 角色 | 状态 | 用时 min | 步数 |
|---|---|---|---|---|
| `proposer_g17_A` | proposer | ok | 10.2 | 36 |
| `proposer_g17_B` | proposer | ok | 2.8 | 15 |

## 经验教训（供你修订）

（还没有）

## 假设库（供你修订）

```
[]
```
