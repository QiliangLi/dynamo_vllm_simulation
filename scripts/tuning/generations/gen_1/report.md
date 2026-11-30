# 第 1 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0002 | llm | 带宽账本｜被拒后按需求最小回填，重试间隔 20 ms | demand_sum/bytes × admit/order · schedule · closed_loop | admission.fair_share_factor=1.0, admission.quantile=0.75, admission.heavy_needs_quantile=True, admission.permit_budget_factor=1.0, admission.max_heavy_permits=0, admission.light_pick=smallest, admission.retry_interval_wall_s=0.02 | rejected | 第 1 级 | -0.1% | 第 1 级淘汰（参照 默认策略）：synthetic720 的完成时间低了 3.3%（噪声带 1.6%）；coldchat540 的平均 TTFT低了 18.9%（噪声带 13.1%） |
| c0003 | llm | 带宽加权账本｜判重分位 0.95，只串行化极端尾部 | demand_sum/bytes × admit/hold · schedule · closed_loop | admission.bandwidth_permits=True, admission.quantile=0.95 | rejected | 第 2 级 | +3.6% | 第 3 级淘汰：相对默认策略：相对默认策略有超出噪声的回退：408；相对参照对象 factory:spread5：排序分下界不高于参考（-20.37%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408、coldchat540、synthetic720、synthetic770；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408、coldchat540、synthetic720、synthetic770 |
| c0004 | param | 出厂 带宽加权准入｜调参 fair_share_factor=4.0 | demand_sum × admit · schedule · closed_loop | admission.fair_share_factor=4.0 | rejected | 第 1 级 | +3.6% | 第 2 级淘汰（参照 默认策略）：coldchat540 上有一项回退超过 10% |
| c0005 | param | 已知答案：四个补丁全打、开关全关，应等于普通 TFS | demand_sum × admit · schedule · closed_loop | 无 | rejected | 第 0 级 | - | 筛选阶段回放失败：synthetic720 screen：RunError: replay exited with 1 \| load_observation.py:91 with_local_observations: KeyError: '108ca9054b5b4beca67bf8917ded0d5f' |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0004（出厂 带宽加权准入｜调参 fair_share_factor=4.0）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +23.9% | +1.2% | 2 |  |
| 540 | +47.8% | +17.6% | 2 |  |
| synthetic720 | +26.4% | -0.5% | 2 |  |
| synthetic770 | +18.5% | +4.7% | 2 |  |
| coldchat540 | -14.2% | +3.1% | 2 | 是 |

### c0003（带宽加权账本｜判重分位 0.95，只串行化极端尾部）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +6.3% | -3.4% | 5 | 是 |
| 540 | +47.0% | +18.3% | 5 |  |
| synthetic720 | +3.3% | -0.1% | 5 |  |
| synthetic770 | -0.0% | -0.2% | 5 |  |
| coldchat540 | +5.5% | -3.2% | 5 |  |

### c0002（带宽账本｜被拒后按需求最小回填，重试间隔 20 ms）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +22.6% | +0.6% | 1 |  |
| 540 | +47.3% | +16.4% | 1 |  |
| synthetic720 | +16.4% | -3.3% | 1 | 是 |
| synthetic770 | +19.2% | +5.0% | 1 |  |
| coldchat540 | -18.9% | -2.1% | 1 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0002 | 第 1 级淘汰（参照 默认策略）：synthetic720 的完成时间低了 3.3%（噪声带 1.6%）；coldchat540 的平均 TTFT低了 18.9%（噪声带 13.1%） |
| c0003 | 第 3 级淘汰：相对默认策略：相对默认策略有超出噪声的回退：408；相对参照对象 factory:spread5：排序分下界不高于参考（-20.37%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408、coldchat540、synthetic720、synthetic770；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408、coldchat540、synthetic720、synthetic770 |
| c0004 | 第 2 级淘汰（参照 默认策略）：coldchat540 上有一项回退超过 10% |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0002（带宽账本｜被拒后按需求最小回填，重试间隔 20 ms）

原因链：只改取值，代码不动。开关 admission.bandwidth_permits=true：需求严格大于均分份额（参考带宽 ÷（k × 实例数），k=fair_share_factor=1.0，即 6.25 GB/s）并且达到 P75 分位线（quantile=0.75，heavy_needs_quantile=true）的请求才是重读；重读在账本里已有重读时，只有「在持需求 + 本条 ≤ 预算（permit_budget_factor=1.0 × 参考带宽 = 25 GB/s）」才批，条数不限（max_heavy_permits=0）。改变的可观测量一：同时在途的大读取的需求之和（permits.peak_held、overload.overload_s），因此链路被超订的时长和读取拉伸（overload.read_stretch_median）下降，每条请求等 KV 的时间（read_wait_s、first_layer_wait_mean_s）下降，平均 TTFT 下降。代价：被拒的重读要等许可（permits.denied、permits 的等待时间上升），所在实例若没有可回填的轻读就空转。所以第二个取值 light_pick=smallest：被拒后在本实例的轻读里选需求最小的（零读取优先，其次小读取），让实例在等许可期间有活干，并且回填的那条几乎不占链路，在持的重读能按独占速率读完、更早释放许可。可观测量二：workers.starved_idle_s 与 read_stretch 下降，完成时间随之下降。冒烟（408，一轮，smoke_agent.json）的读法：平均 TTFT 2.069 → 1.554 s（−25%），其中约九成来自 C 类（零读取）平均 TTFT 1.928 → 0.606 s，即回填把零读取请求排到了被拒的重读前面；账本对读取拉伸的作用小（中位 3.5 → 3.23），超载时长 4.43 → 2.68 s；代价是 A 类 TTFT +5.7%、实例空转 5.0 → 6.5 s，完成时间 12.041 → 11.896 s（噪声内）

预设的失败形态：一、把竞争换成排队：重读等许可的时间超过轻读少受的拉伸，平均 TTFT 回退；在合成负载和 Coldchat 上，分位线以下的中等读取不受账本约束，链路仍可能被它们超订，收益小于预期。二、实例空转：被拒的重读所在的实例队列里没有轻读时实例只能等许可（starved_idle_s 上升），计算受限的 408 和 Coldchat 的完成时间回退；已知反例是固定 cap=1 让 408 的完成时间从 12.2 s 变到 20.5 s，本候选在 408 上允许两条 A 类（2 × 10.19 = 20.4 GB/s ≤ 25 GB/s）同时在持，正是为了避开它，但 A 类需求若有长尾，仍可能退化为一次一条。三、light_pick=smallest 假设零读取请求的计算不长；若零读取其实是长提示词的整体预填，回填会占用实例更久，重读等到许可时实例还被占着，这时 largest_fit 或 earliest 更合适。四、重试间隔 20 ms 在重读密集、许可周转快的负载上会让许可空置，重读 TTFT 略升。

全文见 `candidates/c0002/CARD.md`。

### c0003（带宽加权账本｜判重分位 0.95，只串行化极端尾部）

原因链：代码事实：sim/stack/read_admission.py 的 on_arrivals 里，带宽账本开启时 is_heavy = 需求 > 均分份额 且（需求 ≥ 分位线 θ，或 heavy_needs_quantile 为否）；θ 是全部已到达画像压力的 quantile 分位（sim/admission.py on_arrivals）。acquire 里，账本非空时要求 在持 + 本条 ≤ permit_budget_factor × 参考带宽（25 GB/s），否则拒绝（reason full）。许可从授予持有到首 token 才释放（release_on first_token），也就是整段 prefill。所以需求超过 12.5 GB/s 的重读会被串行化成一次一条。性能观察（digest/baseline.md、digest/gen_1/run_digests.md）：普通 TFS 在 coldchat540 上 θ=32.44、额度 1、重读提示 182 条，平均 TTFT 8.996 对 light 8.408（+7.0%，噪声带 6.6%），完成时间 65.714 对 66.892（−1.8%，噪声带 3.7%）；408 上 θ=10.19、额度 2，TTFT 1.781 对 2.069（−13.9%），完成时间 12.225 对 12.041（+1.5%）。假设：把分位从 0.75 提到 0.95，重读集合缩到压力最高的约 5% 请求（是分位 0.75 时的子集）。408 与 540 的压力集中（408 的 P75 分位线 10.19 等于 A 类均值；540 的 θ 0.91 等于 B 类均值），分位线仍落在 A 类里，A 仍全部判重，行为与出厂 bandwidth 档相同。coldchat540 与两个 synthetic 的压力分散，重读提示数按比例减少，被串行化的请求数减少，重读在账本外的排队和账本满时的实例空转减少。改变的可观测量：permits.heavy_hints、permits.blocked_requests、permits

预设的失败形态：（1）如果 408/540 的 A 类压力其实有离散，分位 0.95 的分位线可能高过一部分 A，这些 A 变成轻读不再受限，408/540 的收益缩水甚至消失（此时行为退回 light，不会更差）。（2）heavy_hints 的三条承诺只相对带宽类参照（出厂 bandwidth、snapshot-tfs）成立；如果参照是 snapshot-light，它的重读提示是 0，方向相反。（3）两个 synthetic 的远端读取压力若都集中在 22.94 GB/s 附近，5% 的重读串行化后其余轻读仍会互相叠加，拉伸不降，收益为零。（4）coldchat540 的 mean_ttft_s 承诺依据的是普通 TFS 的反例，相对 light 预期持平，可能不成立。

全文见 `candidates/c0003/CARD.md`。

### c0004（出厂 带宽加权准入｜调参 fair_share_factor=4.0）

原因链：在「出厂 带宽加权准入」的基础上改一个或几个取值：admission.fair_share_factor = 4.0（均分份额 = 参考带宽 ÷（k × 实例数）。需求严格大于它，才算重读的候选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0004/CARD.md`。

### c0005（已知答案：四个补丁全打、开关全关，应等于普通 TFS）

原因链：在「已知答案：四个补丁全打、开关全关，应等于普通 TFS」的基础上改一个或几个取值：。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0005/CARD.md`。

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
| `proposer_g1_A` | proposer | ok | 7.3 | 42 |
| `proposer_g1_B` | proposer | ok | 7.9 | 21 |

## 经验教训（供你修订）

（还没有）

## 假设库（供你修订）

```
[]
```
