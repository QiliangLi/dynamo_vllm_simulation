# 第 21 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0094 | llm | 参照档 + 快照选队里重读按「字节减去等待折抵」排序（有上限的让位） | bytes/wait_time × order · schedule · closed_loop | admission.snapshot_order=queue | rejected | 第 1 级 | -1.3% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -0.5%，完成时间改进 -0.3%，方向不全对 |
| c0095 | llm | c0095_all_over_native | demand_sum/queue_length × order/hold · schedule · open_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, admission.all_over_pick=native, launch.heavy_spread=5 | rejected | 第 0 级 | - | 取值与已经跑过的候选 c0045 完全相同，不再回放。那一次：第 1 级淘汰（参照 factory:spread5）：540 的平均 TTFT低了 29.3%（噪声带 9.2%）；synthetic720 的平均 TTFT低了 30.1%（噪声带 16.0%）；synthetic720 的完成时间低了 2.7%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 21.1%（噪声带 12.9%） |
| c0096 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 quantile=0.8 | demand_sum × admit · schedule · closed_loop | admission.quantile=0.8 | rejected | 第 1 级 | -3.7% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -4.1%，完成时间改进 -0.4%，方向不全对 |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0094（参照档 + 快照选队里重读按「字节减去等待折抵」排序（有上限的让位））

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +16.5% | +1.7% | 2 |  |
| 540 | +48.2% | +16.1% | 2 |  |
| synthetic720 | +28.9% | +0.6% | 2 |  |
| synthetic770 | +23.7% | +5.6% | 2 |  |
| coldchat540 | -0.8% | +8.5% | 2 |  |

### c0096（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 quantile=0.8）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.9% | +3.9% | 2 |  |
| 540 | +41.6% | +15.0% | 2 |  |
| synthetic720 | +29.5% | +1.9% | 2 |  |
| synthetic770 | +19.8% | +4.8% | 2 |  |
| coldchat540 | -3.5% | +6.8% | 2 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0094 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -0.5%，完成时间改进 -0.3%，方向不全对 |
| c0096 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -4.1%，完成时间改进 -0.4%，方向不全对 |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0094（参照档 + 快照选队里重读按「字节减去等待折抵」排序（有上限的让位））

原因链：参照档（带宽加权 + 上报感知 + 分散 5%）的快照选队按队列顺序取「第一条重读」，被拒的重读被前插到 skipped_waiting，所以最常被再次提交给账本的是最近被拒的那条，与它的大小无关。本候选只改 select_snapshot 里的选法（代码地图第 3 节明说快照选队不受逐事件校验）：在等待的重读里，取「有效字节 = 估计读取字节 − heavy_age_rate × 已等待秒数 × 参考带宽」最小的一条提交给账本；平局保留原队列顺序（最近被跳过的在前）；轻读的位置和放得下的判定一字不改；全部超限且 all_over_pick=first_heavy 时同样提交这条重读。账本规则、判重规则、许可生命周期不动。heavy_age_rate 从 admission 配置读取，默认 0.1（登记表外的键不能写进 policy.json，所以由代码默认值生效）。可观测量：重读被提交给账本的顺序从「最近被拒」变成「小者先、但最多让位（字节差 ÷（0.1 × 25 GB/s））秒」，所以重读之间的平均等待下降（最短作业优先对单服务台等待队列的平均等待是严格下降的），平均 TTFT 下降；被让位的大重读最多晚（字节差 ÷ 2.5 GB/s）秒，3 GB 对 1 GB 是 0.8 s，这就是完成时间的代价上限。408 的 A 类重读字节全同，平局规则与基线相同，预期不变。代价：大重读的 TTFT 变长、尾部变差；若让位上限太松，coldchat540 与 synthetic720 的完成时间会被最长的作业拖尾。

预设的失败形态：换序家族的统一失败形态：平均 TTFT 升、完成时间降在长作业决定尾部的负载上（c0019：coldchat 完成时间 -2%、408 -2%）。折抵率 0.1 太松时 synthetic720 完成时间超出 1.6% 的淘汰线、coldchat540 完成时间回退；太紧时机制退化成基线、只有噪声。等待时钟从第一次出现在等待队列起算，是到达时刻的近似。若 vLLM 的调度步长时间不跑，等待折抵不更新，排序停留在旧的 有效字节 上。自测与冒烟只能看到 408，而 408 恰好是预期不变的负载。

全文见 `candidates/c0094/CARD.md`。

### c0095（c0095_all_over_native）

原因链：参照规则在快照候选全部超限时，先取候选顺序里的第一条重读去申请许可（scheduler_admission.py select_snapshot 第 212-217 行），账本按冻结规则拒绝（read_admission.py acquire 第 130-136 行），然后这一步里剩下的重读因 full 标志被跳过，最后跑压力最小的轻读。被拒的 acquire 是同步 RPC（allow 第 269 行），仿真时钟就是墙钟（wall_time_scale 1），所以每次必然被拒的探测都把同一步里轻读的开工推迟一个 RPC 往返。把全部超限时的选法改为 native：取原生 FCFS 队头。队头是重读时行为与参照完全一致（被拒过的重读被 prepend 到 skipped_waiting，就是队头，探测保留，账本一空就能抢到）；队头是轻读时不再越过它去探测后面的重读，直接跑队头轻读。改变的观测量：denied（被拒的 acquire 次数）下降，每个被省掉的探测让一条轻读早开工一个 RPC 往返。它决定平均 TTFT 的途径：轻读的 TTFT 里排队占大头（408 参照 1.666 s 对无争用 0.799 s），开工时刻提前多少 TTFT 就提前多少。代价：快照过期时（账本实际已空、快照仍显示满）且队头是轻读，后面的重读要等这条轻读跑完才被探测，许可空置最多一条轻读的时长（408 的 B 约 0.09 s，720 的零读取约 0.33 s）。与已淘汰的 all_over_pick=smallest（c0012，720 完成时间 -1.9%）的区别：smallest 在队头是重读时也不探测，许可空置更久；native 只在队头是轻读时才省探测。

预设的失败形态：两种失败形态。(1) 快照过期比预期更普遍：队头是轻读、账本已空时，重读被压后一条轻读的时长；在 720/770 上零读取的计算约 0.33 s，等于许可空置，serialized 的重读流水线出现空档，完成时间变差（c0012 的形态，720 完成时间只能比参照差 0.2 s）。(2) 省掉的 RPC 往返很小（duration_ns 待验证，冒烟里看 denied 的降幅与 read_admission.jsonl 的 duration_ns）：那 denied 下降但 TTFT 不动，机制方向对、幅度不足，属于噪声内，按第 2 级规则会被淘汰。诚实预估：平均 TTFT 与完成时间的变化都在噪声带内，408 TTFT 预期 +0 到 +1%，不满足经验教训第 2 节「平均 TTFT 预测 ≥ +5%」的提交门槛。

全文见 `candidates/c0095/CARD.md`。

### c0096（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 quantile=0.8）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.quantile = 0.8（判重分位线的分位）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0096/CARD.md`。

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

冠军：无。连续没有候选通过第 2 级：1 代（满 5 代复盘一次）。停滞阶梯：第 6 级。已放开到第二梯队第 2 档。

| 任务 | 角色 | 状态 | 用时 min | 步数 |
|---|---|---|---|---|
| `proposer_g21_A` | proposer | ok | 7.2 | 28 |
| `proposer_g21_B` | proposer | ok | 5.0 | 9 |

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
