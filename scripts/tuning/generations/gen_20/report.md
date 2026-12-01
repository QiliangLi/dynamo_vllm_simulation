# 第 20 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0090 | llm | c0090 重读块内按需求从小到大，被越过两次后提升 | bytes/wait_time × order · schedule · open_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, launch.heavy_spread=5 | rejected | 第 1 级 | -1.0% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 1.7%，完成时间改进 -0.8%，方向不全对 |
| c0091 | llm | c0091-aged-smallest-heavy | bytes/wait_time × order · schedule · closed_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, launch.heavy_spread=5 | rejected | 第 0 级 | - | 静态门禁未通过：sim/stack/scheduler_admission.py 改动了受保护的函数 patch_schedule，必须保持与基线一致 |
| c0092 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 heavy_needs_quantile=False | demand_sum × admit · schedule · closed_loop | admission.heavy_needs_quantile=False | rejected | 第 1 级 | -38.9% | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的平均 TTFT低了 90.4%（噪声带 16.0%）；synthetic720 的完成时间低了 14.5%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 69.1%（噪声带 12.9%）；synthetic770 的完成时间低了 14.0%（噪声带 5.0%）；coldchat540 的平均 TTFT低了 52.9%（噪声带 18.8%）；coldchat540 的完成时间低了 14.3%（噪声带 12.3%） |
| c0093 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 quantile=0.6 | demand_sum × admit · schedule · closed_loop | admission.quantile=0.6 | rejected | 第 1 级 | -17.4% | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的平均 TTFT低了 41.4%（噪声带 16.0%）；synthetic720 的完成时间低了 7.6%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 31.2%（噪声带 12.9%）；synthetic770 的完成时间低了 8.1%（噪声带 5.0%） |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0090（c0090 重读块内按需求从小到大，被越过两次后提升）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +16.7% | +1.1% | 2 |  |
| 540 | +46.9% | +16.2% | 2 |  |
| synthetic720 | +34.6% | +0.7% | 2 |  |
| synthetic770 | +28.0% | +5.0% | 2 |  |
| coldchat540 | -1.1% | +7.2% | 2 |  |

### c0093（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 quantile=0.6）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.4% | +3.7% | 1 |  |
| 540 | +43.9% | +15.6% | 1 |  |
| synthetic720 | +2.2% | -6.9% | 1 | 是 |
| synthetic770 | +0.3% | -1.7% | 1 | 是 |
| coldchat540 | -6.4% | +4.7% | 1 | 是 |

### c0092（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 heavy_needs_quantile=False）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.8% | +5.6% | 1 |  |
| 540 | +45.5% | +17.4% | 1 |  |
| synthetic720 | -31.6% | -13.7% | 1 | 是 |
| synthetic770 | -28.5% | -7.4% | 1 | 是 |
| coldchat540 | -54.6% | -5.1% | 1 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0090 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 1.7%，完成时间改进 -0.8%，方向不全对 |
| c0092 | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的平均 TTFT低了 90.4%（噪声带 16.0%）；synthetic720 的完成时间低了 14.5%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 69.1%（噪声带 12.9%）；synthetic770 的完成时间低了 14.0%（噪声带 5.0%）；coldchat540 的平均 TTFT低了 52.9%（噪声带 18.8%）；coldchat540 的完成时间低了 14.3%（噪声带 12.3%） |
| c0093 | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的平均 TTFT低了 41.4%（噪声带 16.0%）；synthetic720 的完成时间低了 7.6%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 31.2%（噪声带 12.9%）；synthetic770 的完成时间低了 8.1%（噪声带 5.0%） |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0090（c0090 重读块内按需求从小到大，被越过两次后提升）

原因链：代码事实：参照档（带宽加权 + 上报感知 + 分散 5%）下 worker 的选队走 ReadGate.select_snapshot，候选顺序是 skipped_waiting（最近被拒的在前）后 waiting；选「第一条重读，或第一条放得下余量的轻读」。重读之间按队列顺序，不按大小。账本把重读串行化（在持 + 本条 ≤ 25 GB/s；synthetic 重读均值 22.94 GB/s，几乎一次一条），所以每个实例等待队列里的重读是在争同一个链路槽位，谁先被尝试谁先读。本候选只改重读块内部：被尝试的重读取需求最小的那条（读取最短，SRPT 的方向），需求相同时保留 base 的顺序（最近被跳过的在前）。重读块在队列里的位置不变：放得下的轻读若排在第一条重读之前，仍先取轻读。被更小的重读越过 heavy_bypass_limit（默认 2，读 admission 配置，未登记所以用默认）次的重读提升到最小需求类，类内按 base 顺序。可观测的量：重读从进入候选到被尝试的等待（heavy_ttft_mean_s 的队列部分）下降，read_stretch_median 不变（账本规则不动），denied 不升（被尝试的重读更小，更容易放得进剩余预算）。为什么决定平均 TTFT：平均 TTFT = 等待 + 读取 + 计算；重读被串行化后等待由「前面还有几条重读 × 每条的读取时间」决定，短的重读先读使这部分的平均等待下降（Kleinberg 的 SRPT 短作业优先结论），完成时间只在被推迟的大重读决定尾部时才受影响，越过上限把这种推迟限制在两条短重读之内。代价：大重读的 TTFT 上升，上限约 2 × 一条短重读的读取时间（synthetic 约 2 × 60 ms）。预测（相对参照对象，TTFT / 完成时间）：408 +0/+0（A 类重读需求全同，代码路径与 base 完全一致）；540 +2/+0；synthetic720 +4/+0；synthetic770 +4/+0；coldchat540 +0/+0。假设，不是观察。

预设的失败形态：机制不成立的形态：(1) synthetic 上被尝试的重读变小但 denied 不降——说明被拒主要由链路被其他实例的登记需求占满决定，而不是本条的大小，此时换序不改变谁在等，TTFT 不动；(2) heavy_ttft_mean_s 下降但 mean_ttft_s 不动——说明均值由零读取请求的排队决定，重读换序只是重读内部再分配；(3) coldchat540 完成时间下降超过噪声带（6.2%）——说明大重读被推迟决定了尾部，越过上限 2 次不够；(4) 408 任何方向的变化——说明 A 类需求并非逐条相同，或提升逻辑改变了平局，这与预测矛盾，应视为机制外效应。已知风险：c0019（重读按字节，无上限）与 c0065（改 scheduler_admission.py）都在 408 上 -2 到 -3%，本候选用「需求相同保留 base 顺序」针对这一点，但没有证据证明那就是它们在 408 上变差的原因。

全文见 `candidates/c0090/CARD.md`。

### c0091（c0091-aged-smallest-heavy）

原因链：policy.json 与参照对象 factory:spread5 完全相同，只改 select_snapshot「不是全部超限」分支里选到重读之后的顺序（overlay/sim/stack/scheduler_admission.py 新增 select_aged_heavy）。代码事实：账本对重读一次只放得下一条（synthetic 重读均值 22.94 GB/s、540 的 A 35.2、coldchat 的 AgentX 28.49 都接近或超过 25 GB/s 链路，digest/gen_20/run_digests.md 类表），所以重读在链路门口是一条单服务队列，服务顺序由各实例队列顺序决定（skipped_waiting 最近被跳过的在前），与请求大小和已等多久无关。改动：base 规则本来要选某条重读时，(a) 已等待 ≥ heavy_aging_factor（默认 3，admission 配置读取）× 自身在满链路下的读取时间（提示里的 estimated_remote_read_bytes ÷ 参考带宽）的重读算「超时」，超时的按 base 候选顺序先走；(b) 没有超时的，选读取字节最小的重读，平局保持 base 顺序。轻读位置、轻读是否放得下、全部超限分支、余量公式、许可与判重规则、登记与销账一字不改。改变的可观测量：每次授予的字节变小、重读等待（heavy_ttft_mean_s、blocked_total_s）下降；单服务队列里最短作业优先对平均等待严格不劣，超时项是积分式的防饿死反馈，让大重读最多被插队到「等了 3 倍自身读取时间」为止。平均 TTFT 里重读的 TTFT 高于轻读，所以 mean_ttft_s 下降。代价：未超时的大重读多等一会儿；多一次 hint 读取与单调时钟读取；账本事件数不变（选谁都要申请一次）。与前人的关系：c0019 做的是无上限的「重读按字节从小到大、平局按到达先后」，5 轮拿到 720 +13、770 +9、540 +5，但 408 -2、coldchat 完成 -2 而在第 3 级淘汰（digest/g

预设的失败形态：机制可能不成立的情形：(1) 408 预期与参照完全相同：A 类 120 条重读的读取字节全同（pressure p75 = max = 10.187 GB/s，digest/gen_20/run_digests.md），平局保持 base 顺序，排序是空操作；408 既不会好也不会坏，所以本候选在最差负载上拿不到经验教训估算的过线所需的 +2%（第 1 节）。(2) 其他负载的重读字节分布若很窄（待验证，输入里只有均值），收益同样接近零，只剩噪声；TTFT 噪声带 720 为 8.0%、coldchat 为 9.4%。(3) 等待上限 3 倍自身读取时间在 coldchat 上可能太短：AgentX 每条约 2.31 GB，满链路读 0.09 s，等 0.28 s 就算超时，而 coldchat 重读平均等好几秒，于是几乎全部超时、退回 base 顺序，机制在该负载上等于关闭；若反而把大重读推到尾部，coldchat 完成时间会回退（c0019 的 -2%）。(4) 快照只在本实例内换序，链路门口的实际服务顺序仍由四个实例谁先重试决定，本地最短作业优先只能拿到部分收益。(5) 「最近被跳过的在前」的 base 顺序在 408 上被 c0019 的冒烟认为优于按到达先后（+9.5%），但那只是一轮冒烟，不能排除是噪声。(6) 新增的 heavy_aging_factor 与 heavy_aging 不在登记表里，policy.json 不能翻转它们，只能用代码默认值。任一负载的平均 TTFT 或完成时间相对参照对象回退超出噪声，候选应被淘汰。

全文见 `candidates/c0091/CARD.md`。

### c0092（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 heavy_needs_quantile=False）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.heavy_needs_quantile = False（需求超过均分份额后，是否还要达到分位线才算重读）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0092/CARD.md`。

### c0093（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 quantile=0.6）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.quantile = 0.6（判重分位线的分位）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0093/CARD.md`。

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
| `proposer_g20_A` | proposer | ok | 9.5 | 30 |
| `proposer_g20_B` | proposer | ok | 6.5 | 42 |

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
