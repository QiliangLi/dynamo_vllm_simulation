# 第 19 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0087 | llm | 参照档 + 重试间隔 0.005 s｜减少被拒重读的同步 RPC 轮询开销 | count × hold · schedule · closed_loop | admission.retry_interval_wall_s=0.005 | rejected | 第 1 级 | -2.0% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -1.5%，完成时间改进 -0.2%，方向不全对 |
| c0088 | llm | c0088-waiting-factor-0.2 | waiting_heavies × route · arrival · closed_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, launch.heavy_spread=5, routing_accounting.waiting_factor=0.2 | rejected | 第 2 级 | +10.3% | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-3.81%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408 |
| c0089 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 fair_share_factor=4.0 | demand_sum × admit · schedule · closed_loop | admission.fair_share_factor=4.0 | rejected | 第 1 级 | -4.2% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 12.8%（噪声带 6.7%） |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0088（c0088-waiting-factor-0.2）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.4% | +3.9% | 5 |  |
| 540 | +45.8% | +16.0% | 5 |  |
| synthetic720 | +28.5% | +0.6% | 5 |  |
| synthetic770 | +22.5% | +5.9% | 5 |  |
| coldchat540 | +3.6% | +7.3% | 5 |  |

### c0087（参照档 + 重试间隔 0.005 s｜减少被拒重读的同步 RPC 轮询开销）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +16.9% | +2.2% | 2 |  |
| 540 | +47.1% | +16.5% | 2 |  |
| synthetic720 | +26.7% | +0.0% | 2 |  |
| synthetic770 | +22.6% | +5.9% | 2 |  |
| coldchat540 | +0.6% | +8.4% | 2 |  |

### c0089（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 fair_share_factor=4.0）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +9.1% | +2.5% | 1 |  |
| 540 | +43.2% | +16.0% | 1 |  |
| synthetic720 | +33.2% | +1.4% | 1 |  |
| synthetic770 | +23.1% | +6.6% | 1 |  |
| coldchat540 | -4.6% | +6.2% | 1 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0087 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -1.5%，完成时间改进 -0.2%，方向不全对 |
| c0088 | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-3.81%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408 |
| c0089 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 12.8%（噪声带 6.7%） |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0087（参照档 + 重试间隔 0.005 s｜减少被拒重读的同步 RPC 轮询开销）

原因链：代码事实：重读被账本拒绝（reason=full）后，worker 把 self.full 置真并设 full_until = now + retry_interval_wall_s（base/dynamo_vllm_cpu_sim/sim/stack/scheduler_admission.py 的 allow）；full_until 过期后再次发同步 acquire RPC，每次 RPC 都是一条账本事件。wall_time_scale = 1，RPC 的墙钟耗时直接计入模型时间（digest/code_map.md 第 6 节）。观察：参照档在 408 冒烟里 denied 约 1062 次、账本事件约 6977 条（candidates/c0065/CARD.md 转引 c0055 冒烟）；被拒的重读每 2 ms 轮询一次，每次都占用 worker 调度循环的时间，推迟同一轮里排在它后面的轻读开工。c0060 把间隔调到 0.05 s：408 平均 TTFT +3%、540 +5%，但 synthetic720 平均 TTFT -4%、完成时间 -2.7%（digest/gen_19/context_A.md 已试过的候选表）。改动：只把 admission.retry_interval_wall_s 从 0.002 改为 0.005（2.5 倍）。改变的可观测量：denied 与账本事件总数下降（每次授予前的轮询次数减少约 60%），被拒重读占用的调度循环时间下降，排在它后面的轻读更早开工，blocked_total_s 与 read_wait_s 略降，408/540 的平均 TTFT 略降；代价是许可释放后等待的重读最多晚 3 ms 才重试，486 条重读的 synthetic720 多出约 1 s 实例时间（估算：486 × 0.003 s），平摊到 4 个实例后 makespan_s 的变化预期在 0.3% 内。预期效应小，大概率在噪声带内，见 failure。

预设的失败形态：机制可能不成立或不够大：(1) 预期效应小。c0060 在 0.05 s（25 倍）上的平均 TTFT 改进是 408 +3、540 +5、720 -4、770 +1、coldchat 0；按间隔线性折算到 0.005 s（2.5 倍），各项约 +0.3、+0.5、-0.4、+0.1、0，都在噪声带内（baseline.md：408 3.4%、540 4.6%、720 8.0%）。很可能第 2 级以「方向不全对」淘汰。(2) RPC 开销的收益可能是非线性的：若调度循环的时间主要由别的东西决定（如 10000 条事件日志的写盘），减少 RPC 次数并不缩短轻读的等待，只剩 720 上晚重试的代价。(3) synthetic720 完成时间是最紧的格（淘汰线 1.6%，参照 40.90 s）；晚重试的代价若比线性估算大（例如重试正好错过一次释放，叠加链路空窗），这一格会回退。(4) 408 的 starved_idle_s 可能略升：等许可的实例多等最多 3 ms 才重试。(5) 本候选只改一个取值，无法解决参照档在 coldchat540 平均 TTFT 相对 light 为负的问题。

全文见 `candidates/c0087/CARD.md`。

### c0088（c0088-waiting-factor-0.2）

原因链：只改一个取值：routing_accounting.waiting_factor（α）从出厂 0.1 改为 0.2，其余与参照对象 factory:spread5 相同。代码事实：路由计分账本的 α 就是 waiting_factor（digest/code_map.md 第 4 节 routing_accounting.py、async_score.py；digest/params.md 登记「路由计分里等待重读条数的权重 α」）；启动参数 --heavy-spread=5 让新到的重读在原分不超过最佳原分 5% 的候选里改选等待重读少的实例（code_map 第 2 节）。可观测的量：每个实例等待队列里的重读条数（waiting_heavies）。α 翻倍后，一条实例每多排一条重读，对重读候选的扣分翻倍，新到的重读更容易被分到没有重读在等的实例。为什么决定平均 TTFT：带宽账本一次只放一条重读（synthetic 重读均值 22.94 GB/s，两条放不进 25 GB/s；540 的 A 35.2 GB/s、coldchat 的 AgentX 28.49 GB/s 都超过链路，run_digests.md），所以两条重读排在同一实例时，后面那条要同时等前面的重读和账本；排到另一条空实例时只等账本。把重读摊开减少的是 starved_idle_s（有请求在等却空转：light 在 720/770 上是 10.0/9.4 s）和 heavy_ttft_mean_s。代价：改选的实例 KV 命中可能差一点（不超过原分 5%），多读一些字节；重读更分散也可能让账本被拒的次数（denied）略升。预期效应小：同族已测 α=0.5（c0059：720 +10、770 +2、540 -8、coldchat -8、408 -3）、0.075/0.05/0.025 都在噪声内，说明 0.1 到 0.5 之间响应平缓，0.2 落在两者之间。

预设的失败形态：机制可能不成立的情形：(1) 效应在噪声带内。同族的 α=0.075、0.05、0.025、0.5 四个取值都没有过第 2 级「方向不全对」，α=0.5 在 540 与 coldchat 上各低 8%（c0059），说明方向并不随 α 单调；0.2 很可能只是一次噪声抽样。(2) 账本一次只放一条重读，重读分散到空实例只是把等待从「排队等前面的重读」换成「等账本」，总等待不变，starved_idle_s 不降。(3) 改选的实例 KV 命中差，多读的字节加重链路争用，read_stretch_p95 与 overload_s 上升，轻读 TTFT 变差。(4) 408 的 A 类重读大小全同（p75 = max = 10.187 GB/s，经验教训第 4 节），两条 A 能同时放进 25 GB/s，分散对 408 没有帮助，只剩改选的代价。(5) coldchat 的 AgentX 360 条几乎全是重读，每个实例都排着重读，α 再大也无处分。任一负载的平均 TTFT 或完成时间相对参照对象回退超出噪声，候选应被淘汰。

全文见 `candidates/c0088/CARD.md`。

### c0089（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 fair_share_factor=4.0）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.fair_share_factor = 4.0（均分份额 = 参考带宽 ÷（k × 实例数）。需求严格大于它，才算重读的候选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0089/CARD.md`。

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

冠军：无。连续没有候选通过第 2 级：0 代（满 5 代复盘一次）。停滞阶梯：第 6 级。已放开到第二梯队第 2 档。

| 任务 | 角色 | 状态 | 用时 min | 步数 |
|---|---|---|---|---|
| `proposer_g19_A` | proposer | ok | 6.1 | 27 |
| `proposer_g19_B` | proposer | ok | 5.1 | 17 |

## 经验教训（供你修订）

# 经验教训（第 11 代后停滞复盘）

出处约定：各代 `generations/gen_<n>/report.md` 的主表「原因」列、「本代候选的逐负载结果」表、「第 1 级淘汰的明细」表；`digest/gen_11/context_A.md`「已试过的候选」表；`digest/factory.md` 逐负载表；`digest/params.md`。标「卡片」的是提案人在 `candidates/<id>/CARD.md` 里写的话，没有复核。标「估算」「推断」的是我算的。

## 0. 总账

- 43 个候选（c0002 到 c0044）：第 0 级 5 个，第 1 级 23 个，第 2 级 10 个，第 3 级 5 个。出处：各代 report.md 主表「到达」列。
- 到过第 3 级的 5 个：c0003、c0009、c0019、c0022、c0023。全部因「排序分下界不高于参考」淘汰；c0003、c0019、c0023 另有超出噪声的回退（408、coldchat540）。
- 红队从未介入：没有候选通过第 3 级，11 份报告里没有红队修改点可引用。

## 1. 读规则：淘汰线与被钉住的格

- 推断：report.md「原因」列括号里的「噪声带」是淘汰线，等于 2 × 相对标准差。证据：c0007、c0016 卡片写 synthetic720 完成时间噪声带 0.8%，报告写 1.6%；c0019 卡片写 408 TTFT 3.4%，报告写 6.7%。
- 最紧的格是 synthetic720 完成时间：淘汰线 1.6%，参照 40.90 s（factory.md），约 0.65 s。死在这里的：c0002（-3.3）、c0010（-3.9）、c0012（-1.9）、c0030（-1.6）。出处：gen_1、gen_2、gen_3、gen_8 的 report.md。
- 第 3 级「无超出噪声的回退」带 0.5% 下限，所以 720 完成时间最多比参照差 0.2 s。参照相对 light 只有 +0.5%（factory.md）。这格基本被钉死：任何把长作业推到 720 尾部的机制都会撞上它。
- 估算：排序分下界的半宽约 2.3 到 3 个百分点。由 c0019（点估计约 +0.9 → 下界 -1.45）、c0022（约 0 → -2.61）、c0023（约 -2.4 → -5.33）反推，逐负载数字取自 context_A（取整）。要点估计 ≥ 约 3% 才能过；排序分含最差负载，所以最差负载（通常是 408 或 coldchat540）也要 ≥ 约 2%。

## 2. 第 2 级对小效应是抛硬币

- 8 个候选死在第 2 级「方向不全对」，平均效应都在 ±3.5% 内：c0014、c0017、c0020、c0024、c0029、c0033、c0038、c0041。0/8。出处：gen_3、gen_4、gen_5、gen_6、gen_8、gen_10 的 report.md 主表。
- 估算：2 轮对 3 轮参照、5 负载平均，TTFT 改进的标准误约 6%，完成时间约 3%（1 × 噪声带按卡片 3.4/4.6/8.0/6.4/9.4% 与 4.7/4.15/0.8/2.5/3.7%，假设各负载独立）。真效应 < 4% 的候选，过不过主要看运气。
- 避开条件：卡片对 5 个负载逐一写出相对参照的预测；平均 TTFT 预测 < +5% 或完成时间预测 < +3% 的，不要提交。

## 3. 已关死的取值（不要再提）

| 键 | 试过的值 | 结果与出处 |
|---|---|---|
| admission.quantile | 0.5、0.6、0.6、0.8、0.9、0.95 | 全淘汰。0.6：c0021 与 c0035 完全重复，都是 720 TTFT 约 -30%；0.5：c0028 720 TTFT -80%；0.8：c0024 第 2 级 -1.2/+0.7；0.9：c0027 720/770 TTFT -23.5/-21.7；0.95：c0031 720 -22.3。0.75 是局部最优 |
| admission.heavy_needs_quantile=False | 3 次 | c0007/c0011、c0016、c0026：720 TTFT -60% 到 -76%，coldchat -38% 到 -49% |
| admission.permit_budget_factor | 0.5、1.2 | 0.5：c0032 408 -31/-64；1.2：c0023 第 3 级下界 -5.33%，coldchat 相对 light -7.3%；1.2 捆绑 fair_share 1.2 与 headroom 1.2：c0029 第 2 级 |
| admission.headroom_factor | 0.5、1.2 | c0040 770 TTFT -19.5；c0041 +0.3/-0.1 |
| admission.headroom_reserve_fraction | 0.2 | c0013 770 TTFT -13.7；c0010（捆绑 all_over_pick）720 完成时间 -3.9 |
| admission.all_over_pick | smallest | c0012 720 完成时间 -1.9；c0010 |
| admission.fair_share_factor | 0.5、4.0 | c0008 408 TTFT -17.3；c0020 -2.0/-0.2，c0004 对 light coldchat -14.2 |
| launch.heavy_spread | off、10、100 | 枚举只有这四档（params.md）。c0033 -1.7/-0.7；c0036 720 TTFT -17.0；c0037 540 TTFT -10.7。取值层面已穷尽 |
| admission.max_heavy_permits | 1 | c0044 408 完成时间 -61.7。≥ 2 未测；预期空操作（408 两条 A 20.4 GB/s ≤ 25 本就放行；synthetic 重读均值 22.94 GB/s，两条放不进 25），这是假设 |
| admission.snapshot_order | pressure | c0042 一轮 7 格超线（770 TTFT -44.1、720 TTFT -27.6、coldchat TTFT -31.6、540 完成时间 -20.5）；c0015 同向 |
| admission.light_pick（被拒后补位） | largest_fit（代码） | c0039 720/770 TTFT -26.3/-16.7 |
| routing_accounting.waiting_factor | 1.0 | c0025 540 TTFT -20.3 |

- snapshot_order=pressure 失败的原因（卡片 c0015、c0022）：synthetic 的零读取请求计算长（约 0.33 s 对 0.064 s，推算），按需求排序把它们排到最前；408/540 的重读被推到队尾，账本一次只放 2 条。
- 纯调参 light_pick 在参照档下可能是空操作（卡片 c0034：快照路径不读 light_pick）。待验证。

## 4. 换序家族的统一失败形态

- 性能观察：所有「短作业优先」类候选都是平均 TTFT 升、完成时间降，降在长作业决定尾部的那个负载上。
  - c0019（重读按字节，5 轮）：720 +13、770 +9、540 +5；408 -2、coldchat 完成 -2 → 第 3 级。
  - c0022（首条重读前的轻读按计算时间，5 轮）：540 +9；408 -0/-2 → 第 3 级。
  - c0034（被拒后回填最短轻读）：相对 light 平均 TTFT +5.9、完成 -2.5；coldchat TTFT +12.9、完成 -1.8 → 第 2 级。
  - c0038（首条重读前轻读按需求最小）：-3.3/-0.6，coldchat -9.4 → 第 2 级。
- 408 上平局规则有影响：408 的 A 类重读大小全同（p75 = max = 10.187 GB/s），c0019 卡片记录 base 的「最近被跳过的在前」比「按到达先后」好（冒烟 +9.5% TTFT）。
- 避开条件：换序类候选必须带「长作业推迟有上限」的规则，并且冒烟跑 coldchat540 与 synthetic720，不只跑 408。

## 5. 快照门控在单条轻读的时间尺度上不可靠

- 代码事实（卡片 c0043，未复核）：快照是异步回复，worker 跑一条轻读期间不刷新。c0043 冒烟 r00725：408 完成时间 -7.4%，有请求在等却空转 8.1 s（light 3.2 s），链路中段需求只有 15 到 19 GB/s。
- 避开条件：不要用快照里的「链路忙闲」做单条轻读时间尺度上的门控。

## 6. 第 0 级是自伤

- 5/43 没有被评价：c0005（回放 KeyError）、c0006 与 c0007（signature 格式）、c0018（540 账本事件 9389 条）、c0043（540 上 11768 条）。出处：gen_1、gen_2、gen_5、gen_11 的 report.md 主表。
- c0010、c0011 修卡片后重提，进了评价。
- 账本事件上限 10000 条，540 是最紧的负载；c0018 的配置接近参照也在 540 上到 9389。参照档自身在 540 上的事件数：待验证（输入里没有）。
- 避开条件：动账本或快照的候选，冒烟先跑 540 并记录事件数；signature 每项写 workload、metric、direction，metric 用 report.md 里列出的名字。

## 7. 冒烟要放在预测会失败的负载上

- c0043 冒烟已显示 408 完成时间 -7.4%（超线）仍提交，结果死在第 0 级。
- c0034、c0038、c0030 只冒烟 408，死在 coldchat540 或 synthetic720。
- 对应表：换序 → coldchat540、synthetic720；账本与预算 → 408；路由 → 540；快照与余量 → synthetic770、synthetic720。

## 8. 不要借用规则不同的变体的证据

- c0042 卡片用 c0019、c0022 的数字预测 synthetic 不会差，实际 770 TTFT -44%。c0019 保持了轻读位置，c0042 是 base 的整体排序。

## 9. 参照均值自身有晃动（性能观察，不是结论）

- 5 轮候选在 coldchat 完成时间上稳定在相对 light +4.4 到 +7.3（c0009、c0019、c0022、c0023），参照 3 轮是 +7.7；408 完成时间近中性候选多在 +3.2 到 +4.0，参照 +2.5。出处：各代 report.md 逐负载表，factory.md。
- 方向：coldchat 完成时间的参照可能偏乐观，408 完成时间偏悲观。幅度在噪声带内，解释「方向不全对」时要记得。

## 10. 机制地图的大片空白

- context_A 机制地图：信号 count、measured_rate、observed_stretch、wait_time、arrival_rate、queue_length 全部 0 格；动作 release 全部 0 格；route 只有 waiting_heavies 一格。已试 16/360。
- 停滞阶梯放开的「重读分散规则本身」在 Rust 里，运行器不重编译，搜不了（context_A 第 3 行）。可搜索的是 Python 侧：read_admission.py、scheduler_admission.py、storage_hint.py（c0015、c0022、c0034 改过的三份文件）。

## BLOCKERS

- 红队没有留下修改点：没有候选通过第 3 级。
- digest/code_map.md、digest/baseline.md、reviews/ 不在任务书输入里。关于释放时机（有没有读取完成事件）、冒烟事件上限的具体数值、各格 1 × 噪声带，都来自卡片或由报告淘汰线除 2 反推，已标待验证。


## 假设库（供你修订）

```
[
 {
  "family": "判重线下移：quantile < 0.75 或 heavy_needs_quantile=False（扩大重读集合）",
  "status": "refuted",
  "priority": "low",
  "note": "c0021 与 c0035（0.6，重复）、c0028（0.5）、c0011/c0016/c0026（False）：720 TTFT -29% 到 -80%，第 1 级。synthetic 远端读均值 22.94 GB/s，全部入账本后串行排队压过拉伸收益。"
 },
 {
  "family": "判重线上移：quantile > 0.75（缩小重读集合）",
  "status": "refuted",
  "priority": "low",
  "note": "c0024（0.8）第 2 级 -1.2/+0.7；c0027（0.9）720 -23.5、770 -21.7；c0031（0.95）720 -22.3；c0003（0.95，对 light）第 3 级下界 -20.37%。0.75 是局部最优。"
 },
 {
  "family": "fair_share_factor",
  "status": "refuted",
  "priority": "low",
  "note": "0.5 → 408 TTFT -17.3（c0008）；4.0 → 第 2 级 -2.0/-0.2（c0020）、对 light coldchat -14.2（c0004）。中间值未测，机制与 quantile 重叠，预期 < 噪声。"
 },
 {
  "family": "permit_budget_factor",
  "status": "refuted",
  "priority": "low",
  "note": "0.5 → 408 -31/-64（c0032）；1.2 → 第 3 级下界 -5.33%、coldchat 相对 light -7.3%（c0023）；1.2 捆绑 fair_share 1.2 与 headroom 1.2 → 第 2 级（c0029）。"
 },
 {
  "family": "max_heavy_permits",
  "status": "refuted",
  "priority": "low",
  "note": "=1 → 408 完成时间 -61.7（c0044）。≥2 未测，预期空操作（408 两条 A 20.4 ≤ 25 本就放行；synthetic 两条重读放不进 25），假设。"
 },
 {
  "family": "light_limit_factor",
  "status": "tested",
  "priority": "low",
  "note": "0.0 第 2 级（c0014）；0.25 第 3 级下界 -3.18（c0009，唯一到第 3 级的纯调参：540/770 完成时间约 +1.9/+0.5，408/720 TTFT 约 -1.5/-1.2，coldchat 完成时间约 -2.1，相对 light 口径估算）；2.0 第 2 级（c0017）。0.5 未测，预期 < 噪声。"
 },
 {
  "family": "light_pick 与被拒后轻读回填",
  "status": "tested",
  "priority": "low",
  "note": "c0034（回填最短，代码）：+5.9/-2.5，coldchat TTFT +12.9 但完成 -1.8；c0039（largest_fit 补位，代码）：720/770 TTFT -26.3/-16.7。卡片 c0034：快照路径不读 light_pick，纯调参该键是空操作（待验证）。earliest 未测。"
 },
 {
  "family": "headroom_factor",
  "status": "refuted",
  "priority": "low",
  "note": "0.5 → 770 TTFT -19.5（c0040）；1.2 → +0.3/-0.1（c0041）。两侧都试过。"
 },
 {
  "family": "headroom_reserve_fraction",
  "status": "refuted",
  "priority": "low",
  "note": "0.2 → 770 TTFT -13.7（c0013）、720 完成时间 -3.9（c0010，捆绑 all_over_pick=smallest）。≤0.1 未测，预期只是更小的负效应。"
 },
 {
  "family": "all_over_pick",
  "status": "refuted",
  "priority": "low",
  "note": "smallest → 720 完成时间 -1.9（c0012）、-3.9（c0010）。native 未测，预期接近 first_heavy。"
 },
 {
  "family": "snapshot_order=pressure（base 整体按需求排序）",
  "status": "refuted",
  "priority": "low",
  "note": "c0042 一轮 7 格超线（770 TTFT -44.1、720 TTFT -27.6、coldchat TTFT -31.6、540 完成时间 -20.5）；c0015 同向。零读取先出队，synthetic 零读取计算长（卡片推算 0.33 s）；408/540 重读被推到队尾。"
 },
 {
  "family": "快照门控的 pressure 排序",
  "status": "refuted",
  "priority": "low",
  "note": "c0043：第 0 级（540 事件 11768 条）；冒烟 408 完成时间 -7.4%、空转 8.1 s。快照异步不刷新，门控在单条轻读时间尺度上失真（卡片）。"
 },
 {
  "family": "launch.heavy_spread 取值",
  "status": "refuted",
  "priority": "low",
  "note": "枚举只有 off/5/10/100（params.md）。off -1.7/-0.7（c0033）；10 → 720 TTFT -17.0（c0036）；100 → 540 TTFT -10.7（c0037）。取值穷尽；规则本身在 Rust，搜不了。"
 },
 {
  "family": "routing_accounting.waiting_factor",
  "status": "tested",
  "priority": "medium",
  "note": "只试过 1.0 → 540 TTFT -20.3（c0025），但 540 相对 light 从 +46.7 掉到 +35.8 说明这项杠杆大。0.2、0.3、0 未测。先冒烟 540。"
 },
 {
  "family": "retry_interval_wall_s",
  "status": "open",
  "priority": "medium",
  "note": "从未单独测（范围 0.001 到 0.05，出厂 0.002；c0002 用 0.02 但捆绑其他键且参照是 light）。调大 → 少 RPC、少账本事件（540 事件上限）；调小 → 许可释放后少空转。效应大小未知，冒烟记录 540 事件数。"
 },
 {
  "family": "重读换序（重读位置不变，按字节最短优先，无推迟上限）",
  "status": "tested",
  "priority": "low",
  "note": "c0019（5 轮）：720 +13、770 +9、540 +5，408 -2、coldchat 完成 -2 → 第 3 级下界 -1.45。c0030（平局改先到先出）：720 完成 -1.6，一轮淘汰。无老化上限的版本已两次失败；408 的平局规则有影响（c0019 卡片）。"
 },
 {
  "family": "重读换序 + 等待上限（wait_time × order）",
  "status": "open",
  "priority": "high",
  "note": "机制地图 0 格。c0019 的 720/770 TTFT +13/+9 是迄今最大的 5 轮确认收益，代价只在 408 与 coldchat 完成时间。加等待上限并保留 base 的平局规则（最近被跳过的在前）是未试路径。"
 },
 {
  "family": "轻读换序（首条重读前 SJF、回填最短轻读）",
  "status": "refuted",
  "priority": "low",
  "note": "c0022 下界 -2.61；c0038 -3.3/-0.6，coldchat -9.4；c0034 +5.9/-2.5。都是 TTFT 升、长作业所在负载的完成时间降。"
 },
 {
  "family": "许可释放时机（bytes 或 measured_rate × release · finish）",
  "status": "open",
  "priority": "high",
  "note": "机制地图 0 格。卡片 c0003：许可持有到首 token（release_on first_token），即整段预填充。若 sim 有读取完成事件，提前释放让下一条重读的读取与当前条的计算重叠，目标是 720/770 完成时间（被钉住的格）。前提待验证：有没有读取完成事件。"
 },
 {
  "family": "路由计入全部等待条数（count 或 queue_length × route）",
  "status": "open",
  "priority": "medium",
  "note": "机制地图 0 格；route 只试过 waiting_heavies。c0025 显示路由项杠杆大，但 α=1.0 伤 540。"
 },
 {
  "family": "按实测拉伸反馈（observed_stretch 或 measured_rate × admit/hold · closed_loop）",
  "status": "open",
  "priority": "medium",
  "note": "机制地图 0 格。账本现在按名义需求整条计入（卡片 c0007）。风险：更多被拒 → 540 事件数。"
 },
 {
  "family": "第 2 级对小效应是抛硬币",
  "status": "tested",
  "priority": "high",
  "note": "8 个 |效应| ≤ 3.5% 的候选 0/8 过第 2 级。估算标准误：平均 TTFT 约 6%、完成时间约 3%。流程规则：预测 < +5% TTFT 且 < +3% 完成时间的不提交。"
 },
 {
  "family": "过第 3 级需要的量级",
  "status": "tested",
  "priority": "high",
  "note": "由 c0019、c0022、c0023 反推：排序分下界半宽约 2.3 到 3 个百分点，点估计要 ≥ 约 3%，且 20 个格零回退。最差负载通常是 408 或 coldchat540。"
 },
 {
  "family": "第 0 级自伤（事件上限、signature 格式）",
  "status": "tested",
  "priority": "high",
  "note": "5/43：c0005、c0006、c0007、c0018（540 事件 9389）、c0043（11768）。参照档在 540 上的事件数待验证。"
 },
 {
  "family": "参照均值自身晃动（coldchat 与 408 的完成时间）",
  "status": "open",
  "priority": "low",
  "note": "5 轮候选 coldchat 完成时间 +4.4 到 +7.3，参照 +7.7；408 完成时间候选 +3.2 到 +4.0，参照 +2.5。在噪声带内，只是解释「方向不全对」时的提醒。"
 }
]
```
