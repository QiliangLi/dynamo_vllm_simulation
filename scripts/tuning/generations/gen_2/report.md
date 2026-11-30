# 第 2 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0006 | llm | c0006: 快照全超限时直接跑最轻候选，并把全超限门槛下调 20% 带宽 | demand_sum/bytes × order/hold · schedule · closed_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, admission.all_over_pick=smallest, admission.headroom_reserve_fraction=0.2, launch.heavy_spread=5 | rejected | 第 0 级 | - | 静态门禁未通过：signature 的每一项需要 workload（408/540/synthetic720/synthetic770/coldchat540 或 *）、metric（overload_s/near_overload_s/layer_overload_s/saturated_s/peak_demand_GBs/idle_s/starved_idle_s/longest_idle_s/busy_s/read_wait_s/read_stretch_median/read_stretch_p95/mean_ttft_s/makespan_s/blocked_total_s/blocked_requests/denied/peak_held/heavy_hints/admission_wait_mean_s/link_utilization/light_ttft_mean_s/heavy_ttft_mean_s/first_layer_wait_mean_s）、direction（up/down）；signature 的每一项需要 workload（408/540/synthetic720/synthetic770/coldchat540 或 *）、metric（overload_s/near_overload_s/layer_overload_s/saturated_s/peak_demand_GBs/idle_s/starved_idle_s/longest_idle_s/busy_s/read_wait_s/read_stretch_median/read_st |
| c0007 | llm | 参照档 + 账本覆盖全部超过均分份额的读（去掉分位线）+ 预算 1.2 | bytes/demand_sum × admit/hold · arrival/schedule · closed_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, admission.heavy_needs_quantile=False, admission.permit_budget_factor=1.2, launch.heavy_spread=5 | rejected | 第 0 级 | - | 静态门禁未通过：signature 的每一项需要 workload（408/540/synthetic720/synthetic770/coldchat540 或 *）、metric（overload_s/near_overload_s/layer_overload_s/saturated_s/peak_demand_GBs/idle_s/starved_idle_s/longest_idle_s/busy_s/read_wait_s/read_stretch_median/read_stretch_p95/mean_ttft_s/makespan_s/blocked_total_s/blocked_requests/denied/peak_held/heavy_hints/admission_wait_mean_s/link_utilization/light_ttft_mean_s/heavy_ttft_mean_s/first_layer_wait_mean_s）、direction（up/down）；signature 的每一项需要 workload（408/540/synthetic720/synthetic770/coldchat540 或 *）、metric（overload_s/near_overload_s/layer_overload_s/saturated_s/peak_demand_GBs/idle_s/starved_idle_s/longest_idle_s/busy_s/read_wait_s/read_stretch_median/read_st |
| c0008 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 fair_share_factor=0.5 | demand_sum × admit · schedule · closed_loop | admission.fair_share_factor=0.5 | rejected | 第 1 级 | -6.4% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 17.3%（噪声带 6.7%） |
| c0009 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.25 | demand_sum × admit/order · schedule · closed_loop | admission.light_limit_factor=0.25 | rejected | 第 2 级 | +9.9% | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-3.18%） |
| c0010 | param | 重提（第 2 代提案 c0006，因卡片格式被门禁淘汰）：快照全超限时直接跑最轻候选，余量再留 20%｜调参 headroom_reserve_fraction=0.2，all_over_pick=smallest，heavy_spread=5 | demand_sum × order · schedule · closed_loop | admission.headroom_reserve_fraction=0.2, admission.all_over_pick=smallest, launch.heavy_spread=5 | rejected | 第 1 级 | -4.3% | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的完成时间低了 3.9%（噪声带 1.6%） |
| c0011 | param | 重提（第 2 代提案 c0007，因卡片格式被门禁淘汰）：去掉分位线 + 许可预算 1.2｜调参 heavy_needs_quantile=False，permit_budget_factor=1.2，heavy_spread=5 | demand_sum × admit · schedule · closed_loop | admission.heavy_needs_quantile=False, admission.permit_budget_factor=1.2, launch.heavy_spread=5 | rejected | 第 1 级 | -26.0% | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的平均 TTFT低了 59.8%（噪声带 16.0%）；synthetic720 的完成时间低了 11.9%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 39.7%（噪声带 12.9%）；synthetic770 的完成时间低了 9.1%（噪声带 5.0%）；coldchat540 的平均 TTFT低了 41.1%（噪声带 18.8%） |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0009（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.25）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.0% | +3.9% | 5 |  |
| 540 | +48.9% | +19.3% | 5 |  |
| synthetic720 | +29.8% | +0.6% | 5 |  |
| synthetic770 | +25.5% | +6.3% | 5 |  |
| coldchat540 | +2.1% | +5.6% | 5 |  |

### c0008（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 fair_share_factor=0.5）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +5.2% | +0.4% | 1 |  |
| 540 | +46.9% | +18.2% | 1 |  |
| synthetic720 | +30.0% | +0.4% | 1 |  |
| synthetic770 | +21.5% | +4.4% | 1 |  |
| coldchat540 | +0.0% | +6.5% | 1 |  |

### c0010（重提（第 2 代提案 c0006，因卡片格式被门禁淘汰）：快照全超限时直接跑最轻候选，余量再留 20%｜调参 headroom_reserve_fraction=0.2，all_over_pick=smallest，heavy_spread=5）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +30.4% | -2.1% | 1 | 是 |
| 540 | +53.2% | +18.0% | 1 |  |
| synthetic720 | +24.7% | -3.3% | 1 | 是 |
| synthetic770 | +18.9% | +3.3% | 1 |  |
| coldchat540 | -6.7% | +3.4% | 1 | 是 |

### c0011（重提（第 2 代提案 c0007，因卡片格式被门禁淘汰）：去掉分位线 + 许可预算 1.2｜调参 heavy_needs_quantile=False，permit_budget_factor=1.2，heavy_spread=5）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +19.2% | +4.0% | 1 |  |
| 540 | +50.3% | +19.7% | 1 |  |
| synthetic720 | -9.1% | -11.3% | 1 | 是 |
| synthetic770 | -6.3% | -2.8% | 1 | 是 |
| coldchat540 | -41.6% | -1.3% | 1 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0008 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 17.3%（噪声带 6.7%） |
| c0009 | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-3.18%） |
| c0010 | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的完成时间低了 3.9%（噪声带 1.6%） |
| c0011 | 第 1 级淘汰（参照 factory:spread5）：synthetic720 的平均 TTFT低了 59.8%（噪声带 16.0%）；synthetic720 的完成时间低了 11.9%（噪声带 1.6%）；synthetic770 的平均 TTFT低了 39.7%（噪声带 12.9%）；synthetic770 的完成时间低了 9.1%（噪声带 5.0%）；coldchat540 的平均 TTFT低了 41.1%（噪声带 18.8%） |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0006（c0006: 快照全超限时直接跑最轻候选，并把全超限门槛下调 20% 带宽）

原因链：被改变的可观测量：快照判定『全部候选超限』的时刻数（prefill_bandwidth_selected 事件里 all_over_budget=true 的条数），以及这些时刻里被选中的候选的需求。规则：余量 = 参考带宽 − 其他实例已登记的需求 − 0.2 × 参考带宽；最轻候选都放不下时，不再按队列顺序先试第一条重读，而是直接取需求最小的候选（通常是零读取请求）。为什么影响平均 TTFT：(1) 链路已被其他实例占用 80% 以上时，再启动一条重读会把所有在途读取一起拉伸，而重读本身也被拉伸，首 token 更晚；改跑零读取请求只占本实例的计算时间，不向链路加需求。(2) 零读取请求的计算时间普遍短于带读取的请求（408 里 C 类 0 bytes，540 里 C 类 0 bytes，Synthetic 的 zero_read 类 0 bytes，见 digest/gen_2/run_digests.md 各表），把短作业排到长作业前面是单机 SPT：平均等待下降，总工作量不变。(3) 账本本来就多半会拒绝这些重读（另一条重读在持时 held+需求 多半超预算），跳过它们省掉一次注定失败的 acquire RPC，少一次墙钟往返。对完成时间：不改任何请求的读取字节和计算量，不改账本的判重和许可规则，重读在账本有空且链路余量充足时仍然先试（非全超限分支未动），所以完成时间预期在噪声内。代价：链路紧张时重读的等待变长（ttft_by_kind.heavy 可能略升），零读取请求的 TTFT 下降。

预设的失败形态：可能不成立的情形：(1) 分析表明本改动只在『快照判全超限、且账本其实会批准这条重读』的罕见时刻改变决策（典型是其他三个实例都在跑中等需求、没有重读在持）；若这种时刻在 Synthetic 里也很少，本候选与参照对象在噪声内不可区分，门禁的排序分下界大概率不过。(2) 如果 Synthetic 的分位线 θ 明显低于 12.5 GB/s，账本会允许两条小重读并行，此时跳过重读会降低重读的吞吐，完成时间在 720（噪声带只有 0.8%）上可能超出噪声回退。(3) 把重读推后可能让尾部更重，synthetic770 的完成时间回退（噪声带 2.5%）。(4) headroom_reserve_fraction 在 408 上把全超限门槛从『其他实例需求 ≥ 25』降到『≥ 20』：两条 A 类（20.4 GB/s）在别的实例上预填充时，本实例会直接选最轻而不去试第三条 A；第三条 A 本来就会被账本拒绝（30.6 > 25），所以预期无影响，但若 A 类需求估计与 10.19 GB/s 有出入，这一点待验证。

全文见 `candidates/c0006/CARD.md`。

### c0007（参照档 + 账本覆盖全部超过均分份额的读（去掉分位线）+ 预算 1.2）

原因链：在参照档（带宽加权 + 上报感知 + 分散 5%）之上改两个取值。代码事实：sim/stack/read_admission.py on_arrivals 里，重读 = 需求 > 均分份额 且（需求 ≥ 分位线 θ，或 heavy_needs_quantile 为否）；θ 是已到达请求需求的 P75（sim/admission.py on_arrivals）。 Synthetic 720/770 上远端读占 67%，θ 落在远端读内部的前 37%，其余约 306 条需求在 6.25 GB/s 到 θ 之间的读不受账本约束，可以四条并发，链路 25 GB/s 被顶到 100 到 200 GB/s（run_digests.md 时间线），读取拉伸直接拉长服务时间，再通过排队放大成平均 TTFT 与无争用参考之间 1.3 s 到 2.3 s 的差距。把 heavy_needs_quantile 关掉后，所有需求 > 均分份额的读都要过账本，在持需求之和不超过预算，可观测量 overload.overload_s 与 overload.read_stretch_median 下降，服务时间回到参考附近，平均 TTFT 下降。permit_budget_factor 从 1.0 提到 1.2 是为了给这次扩容配预算：账本是整条计入的，一条需求 20 GB/s 的读会占掉 25 GB/s 预算的 80%，剩下的装不下第二条；预算放到 30 GB/s 后多数时候能再装一条较小的读，减少实例等许可的空转。代价：被纳入账本的读变多，账本满时实例空转（workers.starved_idle_s 上升），完成时间可能变差；在持需求上限从 25 升到 30 GB/s，装满时拉伸略高于 1。408 与 540 上预计接近中性：A 类需求 10.19 与 35.2 GB/s 本来就超过均分份额且不低于 θ，B 类 3.39 与 0.91 GB/s 仍低于均分份额 7.5 GB/s。

预设的失败形态：主要风险是把竞争换成了排队：Synthetic 与 Coldchat 上被纳入账本的读多出两到三倍，账本满时实例只能空等许可，workers.starved_idle_s 上升，完成时间变差。Synthetic 720 的完成时间噪声带只有 0.8%（约 0.33 s，digest/baseline.md），最容易在这里被淘汰。其次是分位线去掉后 θ 不再起作用，如果 408 的 A 类需求其实有分布，最小的那部分 A 类也会被纳入账本，408 上的在持条数与空转会略增。如果自测或回放显示 overload_s 没有下降，说明这些负载的超载主要来自需求低于均分份额的读或零读请求的计算，本机制不成立。

全文见 `candidates/c0007/CARD.md`。

### c0008（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 fair_share_factor=0.5）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.fair_share_factor = 0.5（均分份额 = 参考带宽 ÷（k × 实例数）。需求严格大于它，才算重读的候选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0008/CARD.md`。

### c0009（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.25）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.light_limit_factor = 0.25（被拒后的轻读上限 = min（剩余额度，它 × 均分份额））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0009/CARD.md`。

### c0010（重提（第 2 代提案 c0006，因卡片格式被门禁淘汰）：快照全超限时直接跑最轻候选，余量再留 20%｜调参 headroom_reserve_fraction=0.2，all_over_pick=smallest，heavy_spread=5）

原因链：在「重提（第 2 代提案 c0006，因卡片格式被门禁淘汰）：快照全超限时直接跑最轻候选，余量再留 20%」的基础上改一个或几个取值：admission.headroom_reserve_fraction = 0.2（快照余量再减去 它 × 参考带宽）、admission.all_over_pick = smallest（快照里全部候选都超限时选哪条：第一条重读、需求最小、原队列顺序）、launch.heavy_spread = 5（重读分散：候选的原分不超过最低分的百分之几才可改选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0010/CARD.md`。

### c0011（重提（第 2 代提案 c0007，因卡片格式被门禁淘汰）：去掉分位线 + 许可预算 1.2｜调参 heavy_needs_quantile=False，permit_budget_factor=1.2，heavy_spread=5）

原因链：在「重提（第 2 代提案 c0007，因卡片格式被门禁淘汰）：去掉分位线 + 许可预算 1.2」的基础上改一个或几个取值：admission.heavy_needs_quantile = False（需求超过均分份额后，是否还要达到分位线才算重读）、admission.permit_budget_factor = 1.2（许可预算 = 它 × 参考带宽）、launch.heavy_spread = 5（重读分散：候选的原分不超过最低分的百分之几才可改选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0011/CARD.md`。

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

冠军：无。连续没有候选通过第 2 级：0 代（满 5 代复盘一次）。停滞阶梯：第 0 级。已放开到第二梯队第 0 档。

| 任务 | 角色 | 状态 | 用时 min | 步数 |
|---|---|---|---|---|
| `proposer_g2_A` | proposer | ok | 7.4 | 13 |
| `proposer_g2_B` | proposer | ok | 3.6 | 10 |

## 经验教训（供你修订）

（还没有）

## 假设库（供你修订）

```
[]
```
