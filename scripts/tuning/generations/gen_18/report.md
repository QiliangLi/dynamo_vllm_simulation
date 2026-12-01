# 第 18 代报告

| 候选 | 类型 | 名称 | 机制：信号 × 动作 · 时机 · 反馈 | 参数 | 状态 | 到达 | 排序分 | 原因 |
|---|---|---|---|---|---|---|---|---|
| c0064 | llm | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 quantile=0.8 | demand_sum × admit · arrival · open_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, admission.quantile=0.8, launch.heavy_spread=5 | rejected | 第 2 级 | +9.2% | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-6.38%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408、synthetic720、synthetic770；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408、synthetic720、synthetic770 |
| c0065 | llm | c0065-link-first-snapshot | bytes/demand_sum × order · schedule · closed_loop | admission.bandwidth_permits=True, admission.prefill_bandwidth_selection=True, launch.heavy_spread=5 | rejected | 第 2 级 | +9.5% | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-2.58%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408 |
| c0066 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.625 | demand_sum × admit/order · schedule · closed_loop | admission.light_limit_factor=0.625 | rejected | 第 1 级 | -0.1% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 2.5%，完成时间改进 -0.9%，方向不全对 |
| c0067 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_factor=1.095445 | demand_sum × order · schedule · closed_loop | admission.headroom_factor=1.095445 | rejected | 第 1 级 | -0.7% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 0.6%，完成时间改进 -0.2%，方向不全对 |
| c0068 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.05 | waiting_heavies × route · arrival · open_loop | routing_accounting.waiting_factor=0.05 | rejected | 第 1 级 | -1.3% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -0.2%，完成时间改进 -0.1%，方向不全对 |
| c0069 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.025 | waiting_heavies × route · arrival · open_loop | routing_accounting.waiting_factor=0.025 | rejected | 第 1 级 | -3.4% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -2.8%，完成时间改进 -2.3%，方向不全对 |
| c0070 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.075 | waiting_heavies × route · arrival · open_loop | routing_accounting.waiting_factor=0.075 | rejected | 第 1 级 | -4.0% | 第 1 级淘汰（参照 factory:spread5）：coldchat540 的完成时间低了 15.9%（噪声带 12.3%） |
| c0071 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 fair_share_factor=2.0 | demand_sum × admit · schedule · closed_loop | admission.fair_share_factor=2.0 | rejected | 第 1 级 | -4.1% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.9%，完成时间改进 -0.7%，方向不全对 |
| c0072 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.15 | demand_sum × order · schedule · closed_loop | admission.headroom_reserve_fraction=0.15 | rejected | 第 1 级 | -4.9% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -4.6%，完成时间改进 -0.6%，方向不全对 |
| c0073 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.075 | demand_sum × order · schedule · closed_loop | admission.headroom_reserve_fraction=0.075 | rejected | 第 1 级 | -0.8% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 1.2%，完成时间改进 -0.5%，方向不全对 |
| c0074 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.0375 | demand_sum × order · schedule · closed_loop | admission.headroom_reserve_fraction=0.0375 | rejected | 第 1 级 | -2.8% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.1%，完成时间改进 -0.2%，方向不全对 |
| c0075 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.1875 | demand_sum × order · schedule · closed_loop | admission.headroom_reserve_fraction=0.1875 | rejected | 第 1 级 | -3.8% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.2%，完成时间改进 -0.2%，方向不全对 |
| c0076 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.707107 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.707107 | rejected | 第 1 级 | -26.7% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 25.3%（噪声带 6.7%）；408 的完成时间低了 63.4%（噪声带 9.5%） |
| c0077 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.594604 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.594604 | rejected | 第 1 级 | -30.0% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 32.6%（噪声带 6.7%）；408 的完成时间低了 64.6%（噪声带 9.5%） |
| c0078 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.840897 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.840897 | rejected | 第 1 级 | -4.4% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -4.7%，完成时间改进 -1.2%，方向不全对 |
| c0079 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.64842 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.64842 | rejected | 第 1 级 | -28.1% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 28.2%（噪声带 6.7%）；408 的完成时间低了 62.9%（噪声带 9.5%） |
| c0080 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.917004 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.917004 | rejected | 第 1 级 | -1.9% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -0.8%，完成时间改进 -0.4%，方向不全对 |
| c0081 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.677128 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.677128 | rejected | 第 1 级 | -27.8% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 27.6%（噪声带 6.7%）；408 的完成时间低了 64.1%（噪声带 9.5%） |
| c0082 | param | 出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.957603 | demand_sum × admit · schedule · closed_loop | admission.permit_budget_factor=0.957603 | rejected | 第 1 级 | -3.7% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.2%，完成时间改进 -0.4%，方向不全对 |
| c0083 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=0.25 | demand_sum × admit/order · schedule · closed_loop | admission.light_limit_factor=0.25 | rejected | 第 1 级 | -5.8% | 第 1 级淘汰（参照 factory:spread5）：540 的平均 TTFT低了 9.2%（噪声带 9.2%） |
| c0084 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=0.0 | demand_sum × admit/order · schedule · closed_loop | admission.light_limit_factor=0.0 | rejected | 第 1 级 | -2.0% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -2.0%，完成时间改进 0.2%，方向不全对 |
| c0085 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=2.0 | demand_sum × admit/order · schedule · closed_loop | admission.light_limit_factor=2.0 | rejected | 第 1 级 | -3.4% | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.6%，完成时间改进 -0.3%，方向不全对 |
| c0086 | param | 出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 fair_share_factor=0.5 | demand_sum × admit · schedule · closed_loop | admission.fair_share_factor=0.5 | rejected | 第 1 级 | -7.4% | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 19.1%（噪声带 6.7%）；540 的平均 TTFT低了 12.4%（噪声带 9.2%） |

## 本代候选的逐负载结果

相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。

### c0073（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.075）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +16.8% | +1.7% | 2 |  |
| 540 | +48.4% | +16.9% | 2 |  |
| synthetic720 | +32.0% | +1.3% | 2 |  |
| synthetic770 | +24.3% | +5.0% | 2 |  |
| coldchat540 | +2.0% | +6.8% | 2 |  |

### c0066（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.625）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.3% | +3.2% | 2 |  |
| 540 | +48.2% | +16.1% | 2 |  |
| synthetic720 | +34.9% | +1.6% | 2 |  |
| synthetic770 | +24.4% | +6.1% | 2 |  |
| coldchat540 | +4.0% | +3.1% | 2 |  |

### c0065（c0065-link-first-snapshot）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +16.8% | +2.5% | 15 |  |
| 540 | +48.2% | +17.4% | 5 |  |
| synthetic720 | +36.7% | +1.6% | 5 |  |
| synthetic770 | +31.1% | +6.8% | 5 |  |
| coldchat540 | -2.2% | +7.1% | 15 |  |

### c0064（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 quantile=0.8）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.5% | +3.3% | 5 |  |
| 540 | +48.0% | +16.6% | 5 |  |
| synthetic720 | +23.5% | +1.3% | 5 |  |
| synthetic770 | +19.7% | +5.4% | 5 |  |
| coldchat540 | +0.2% | +6.9% | 5 |  |

### c0067（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_factor=1.095445）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.8% | +3.9% | 2 |  |
| 540 | +48.4% | +16.3% | 2 |  |
| synthetic720 | +30.8% | +1.0% | 2 |  |
| synthetic770 | +24.2% | +6.0% | 2 |  |
| coldchat540 | -1.6% | +5.7% | 2 |  |

### c0084（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=0.0）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +19.5% | +4.7% | 2 |  |
| 540 | +42.8% | +16.9% | 2 |  |
| synthetic720 | +27.7% | +0.3% | 2 |  |
| synthetic770 | +24.8% | +6.4% | 2 |  |
| coldchat540 | -1.7% | +6.4% | 2 |  |

### c0074（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.0375）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.4% | +3.9% | 2 |  |
| 540 | +46.0% | +16.4% | 2 |  |
| synthetic720 | +25.7% | -0.2% | 2 |  |
| synthetic770 | +19.9% | +6.7% | 2 |  |
| coldchat540 | -1.0% | +6.2% | 2 |  |

### c0068（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.05）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +19.0% | +3.3% | 2 |  |
| 540 | +48.7% | +16.9% | 2 |  |
| synthetic720 | +30.6% | +1.4% | 2 |  |
| synthetic770 | +22.4% | +6.0% | 2 |  |
| coldchat540 | -3.8% | +5.8% | 2 |  |

### c0085（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=2.0）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +14.2% | +3.9% | 2 |  |
| 540 | +42.0% | +15.3% | 2 |  |
| synthetic720 | +30.8% | +1.1% | 2 |  |
| synthetic770 | +22.8% | +6.2% | 2 |  |
| coldchat540 | -3.2% | +6.6% | 2 |  |

### c0075（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.1875）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.0% | +3.0% | 2 |  |
| 540 | +49.3% | +17.5% | 2 |  |
| synthetic720 | +27.3% | +0.2% | 2 |  |
| synthetic770 | +16.2% | +4.7% | 2 |  |
| coldchat540 | -4.5% | +7.6% | 2 |  |

### c0080（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.917004）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.6% | +3.8% | 2 |  |
| 540 | +47.5% | +16.5% | 2 |  |
| synthetic720 | +29.9% | +0.3% | 2 |  |
| synthetic770 | +24.0% | +5.7% | 2 |  |
| coldchat540 | -5.0% | +5.9% | 2 | 是 |

### c0071（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 fair_share_factor=2.0）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.4% | +2.5% | 2 |  |
| 540 | +45.8% | +15.6% | 2 |  |
| synthetic720 | +30.4% | +0.8% | 2 |  |
| synthetic770 | +15.3% | +5.8% | 2 |  |
| coldchat540 | -5.4% | +6.2% | 2 | 是 |

### c0069（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.025）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +14.8% | +1.1% | 2 |  |
| 540 | +49.2% | +14.9% | 2 |  |
| synthetic720 | +27.2% | -0.1% | 2 |  |
| synthetic770 | +18.7% | +4.7% | 2 |  |
| coldchat540 | -2.8% | +2.6% | 2 |  |

### c0086（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 fair_share_factor=0.5）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +4.1% | +0.9% | 1 |  |
| 540 | +39.6% | +15.1% | 1 |  |
| synthetic720 | +25.4% | +0.5% | 1 |  |
| synthetic770 | +26.8% | +6.6% | 1 |  |
| coldchat540 | -4.8% | +5.9% | 1 | 是 |

### c0070（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.075）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +15.0% | +3.9% | 1 |  |
| 540 | +46.8% | +15.2% | 1 |  |
| synthetic720 | +30.9% | +0.9% | 1 |  |
| synthetic770 | +16.4% | +5.1% | 1 |  |
| coldchat540 | +5.0% | -6.4% | 1 | 是 |

### c0082（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.957603）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +16.4% | +3.2% | 2 |  |
| 540 | +48.1% | +16.9% | 2 |  |
| synthetic720 | +27.8% | +0.7% | 2 |  |
| synthetic770 | +22.5% | +4.9% | 2 |  |
| coldchat540 | -10.6% | +6.3% | 2 | 是 |

### c0078（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.840897）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +17.3% | +1.5% | 2 |  |
| 540 | +47.9% | +15.1% | 2 |  |
| synthetic720 | +24.7% | -0.3% | 2 |  |
| synthetic770 | +20.4% | +5.2% | 2 |  |
| coldchat540 | -11.5% | +7.0% | 2 | 是 |

### c0072（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.15）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +18.7% | +3.1% | 2 |  |
| 540 | +45.6% | +16.6% | 2 |  |
| synthetic720 | +26.2% | +0.1% | 2 |  |
| synthetic770 | +21.5% | +5.8% | 2 |  |
| coldchat540 | -12.4% | +5.3% | 2 | 是 |

### c0083（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=0.25）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | +15.3% | +4.1% | 1 |  |
| 540 | +41.3% | +16.4% | 1 |  |
| synthetic720 | +34.4% | +1.8% | 1 |  |
| synthetic770 | +24.6% | +5.7% | 1 |  |
| coldchat540 | -17.0% | +5.8% | 1 | 是 |

### c0076（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.707107）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | -0.9% | -59.5% | 1 | 是 |
| 540 | +48.8% | +18.1% | 1 |  |
| synthetic720 | +33.0% | +0.5% | 1 |  |
| synthetic770 | +19.1% | +6.3% | 1 |  |
| coldchat540 | -6.2% | +7.5% | 1 | 是 |

### c0081（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.677128）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | -2.7% | -60.2% | 1 | 是 |
| 540 | +46.7% | +17.5% | 1 |  |
| synthetic720 | +30.9% | +0.9% | 1 |  |
| synthetic770 | +22.9% | +6.6% | 1 |  |
| coldchat540 | -8.6% | +7.6% | 1 | 是 |

### c0079（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.64842）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | -3.2% | -59.0% | 1 | 是 |
| 540 | +48.0% | +18.2% | 1 |  |
| synthetic720 | +26.9% | +0.9% | 1 |  |
| synthetic770 | +16.5% | +6.3% | 1 |  |
| coldchat540 | -5.9% | +8.1% | 1 | 是 |

### c0077（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.594604）

| 负载 | 平均TTFT 改进 | 完成时间 改进 | 轮次 | 回退 |
|---|---|---|---|---|
| 408 | -6.8% | -60.7% | 1 | 是 |
| 540 | +47.6% | +16.4% | 1 |  |
| synthetic720 | +29.8% | +1.0% | 1 |  |
| synthetic770 | +19.2% | +4.1% | 1 |  |
| coldchat540 | -8.0% | +5.4% | 1 | 是 |

## 第 1 级淘汰的明细

| 候选 | 淘汰原因 |
|---|---|
| c0064 | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-6.38%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408、synthetic720、synthetic770；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408、synthetic720、synthetic770 |
| c0065 | 第 3 级淘汰：相对参照对象 factory:spread5：排序分下界不高于参考（-2.58%）；相对参照对象 factory:spread5：这些负载上有超出噪声的回退：408；相对出厂参考 带宽加权 + 上报感知 + 分散 5% 有超出噪声的回退：408 |
| c0066 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 2.5%，完成时间改进 -0.9%，方向不全对 |
| c0067 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 0.6%，完成时间改进 -0.2%，方向不全对 |
| c0068 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -0.2%，完成时间改进 -0.1%，方向不全对 |
| c0069 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -2.8%，完成时间改进 -2.3%，方向不全对 |
| c0070 | 第 1 级淘汰（参照 factory:spread5）：coldchat540 的完成时间低了 15.9%（噪声带 12.3%） |
| c0071 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.9%，完成时间改进 -0.7%，方向不全对 |
| c0072 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -4.6%，完成时间改进 -0.6%，方向不全对 |
| c0073 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 1.2%，完成时间改进 -0.5%，方向不全对 |
| c0074 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.1%，完成时间改进 -0.2%，方向不全对 |
| c0075 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.2%，完成时间改进 -0.2%，方向不全对 |
| c0076 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 25.3%（噪声带 6.7%）；408 的完成时间低了 63.4%（噪声带 9.5%） |
| c0077 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 32.6%（噪声带 6.7%）；408 的完成时间低了 64.6%（噪声带 9.5%） |
| c0078 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -4.7%，完成时间改进 -1.2%，方向不全对 |
| c0079 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 28.2%（噪声带 6.7%）；408 的完成时间低了 62.9%（噪声带 9.5%） |
| c0080 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -0.8%，完成时间改进 -0.4%，方向不全对 |
| c0081 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 27.6%（噪声带 6.7%）；408 的完成时间低了 64.1%（噪声带 9.5%） |
| c0082 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.2%，完成时间改进 -0.4%，方向不全对 |
| c0083 | 第 1 级淘汰（参照 factory:spread5）：540 的平均 TTFT低了 9.2%（噪声带 9.2%） |
| c0084 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -2.0%，完成时间改进 0.2%，方向不全对 |
| c0085 | 第 2 级淘汰（参照 factory:spread5）：平均 TTFT 改进 -3.6%，完成时间改进 -0.3%，方向不全对 |
| c0086 | 第 1 级淘汰（参照 factory:spread5）：408 的平均 TTFT低了 19.1%（噪声带 6.7%）；540 的平均 TTFT低了 12.4%（噪声带 9.2%） |

## 本代候选的卡片自述（提案人写的，不是结论）

### c0064（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 quantile=0.8）

原因链：只改取值：admission.quantile 从 0.75 提到 0.8，其余与参照对象（出厂 带宽加权 + 上报感知 + 分散 5%）相同。代码事实：is_heavy = 需求 > 均分份额 且 需求 ≥ 分位线 θ（base/dynamo_vllm_cpu_sim/sim/stack/read_admission.py on_arrivals 第 54-55 行）；θ 是所有已到达请求压力的 Pq（sim/admission.py on_arrivals 第 86 行）。θ 抬高后，原来处在分位线附近、需求最小的那批「边际重读」变成轻读，不再申请许可，到达即可开工。改变的可观测量：heavy_hints、denied、blocked_total_s 下降，starved_idle_s 下降（实例不再因为队列里全是被扣住的重读而空转）。为什么决定平均 TTFT：性能观察（digest/gen_18/context_A.md c0035）：quantile 从 0.75 降到 0.6，即把更多中等需求划为重读，synthetic720 平均 TTFT 低 29%、synthetic770 低 24%、混合540 低 27%，而 408、540 不变。这说明在 720/770 上分位线附近的重读被扣住的代价（排队 + 空转）大于它们对链路的保护作用；假设：反方向把分位线抬到 0.8 能省掉这部分代价。408 和 540 的类内需求相同（run_digests 里 θ 恰等于类 A / 类 B 的平均需求），q 在 0.71 到 1 之间 θ 不变，所以这两个负载上判重不变。代价：变成轻读的中等需求请求不再受账本约束，在途需求之和上升，overload_s 和读取拉伸可能上升，light_ttft_mean_s 可能变差。

预设的失败形态：机制不成立的表现：synthetic720/770 上 heavy_hints 下降了，但 starved_idle_s 没降，或 mean_ttft_s 反而上升——说明分位线附近的重读对链路的保护是必要的，抬线后多出来的轻读把在途需求推高，读取拉伸抵消了排队减少的收益。另一个风险是 408/540/混合540：如果这些负载里类内需求并不相同，θ 会随 q 变化，判重集合改变，结果不可预测；混合540 的类构成在摘要里没有给出（待验证）。也可能最优点就在 0.75 附近，0.8 已经过了头。

全文见 `candidates/c0064/CARD.md`。

### c0065（c0065-link-first-snapshot）

原因链：代码事实：默认 select_snapshot 在不是全部超限时取「候选顺序里第一条重读或第一条放得下的轻读」（scheduler_admission.py）；零读取请求的压力为 0，永远放得下，所以只要它排在队首就先跑，哪怕链路空着、后面排着一条要用链路的读取。每条请求的提示里带 pressure_Bps（read_admission.py 的 on_arrivals），大于 0 就是要用链路的读取；快照里的 other_active_Bps 是其他实例全部已登记的需求，零读取登记为 0（admission_service.py 的 register_active_prefill 第 166 行）。观察：synthetic720 有 234 条零读取、486 条远程读取，计算下界 26.97 s、链路下界 28.44 s，两种资源都紧（digest/gen_18/run_digests.md）；零读取的计算时长约 0.33 s，远程读取约 0.064 s，四个实例若同时都在算零读取，链路整段空转。改动：不是全部超限、并且快照里其他实例已登记需求为 0（链路空闲）时，先在候选顺序里找第一条压力 > 0 且（重读，或放得下余量）的请求；找不到、或链路有人用，再按原规则取。读取之间仍是队列顺序，放得下的判据与重读的账本规则都不变；全部超限分支不变。读取一开工就登记需求，之后链路不再空闲，所以一条零读取每个空窗最多被插队一次，不会被饿死。可观测量的变化：synthetic720/770 的 link_utilization 上升、链路空转减少，远程读取不再等一整条零读取，mean_ttft_s 与 makespan_s 小幅下降；零读取多等一条读取（约 0.06 s），换远程读取少等 0.33 s，均值净降。代价：408/540 里零读取 C 是最短作业（约 0.05 s），被插队时均值略升，但只在链路空闲的瞬间发生，预期在噪声内。经济学的说法：链路时间是稀缺品，零读取不为它出价；链路闲着时让出价者先来。

预设的失败形态：机制可能不成立的情形：(1) 收益可能很小。规则只在「实例空出来、队首是零读取、后面有用链路的读取、并且快照里链路空闲」时与默认不同；synthetic720/770 的改善可能在噪声带（TTFT 8.0% / 6.4%）内，408/540 预期与默认几乎相同。(2) 本候选的第一版（链路只要放得下就让读取插队，不要求链路空闲）在 408 冒烟（r00955）上平均 TTFT 1.878 s，比参照对象的 1.666 ± 0.015 s 低 12.7%，超出噪声带 3.4%：A 类 TTFT 从约 3.0 s 降到 2.10 s、链路利用率 0.66 升到 0.72、完成时间 11.42 s（+2.3%），但零读取 C 被 A/B 反复插队，TTFT 从约 0.63 s 升到 2.23 s，B 也从约 0.98 s 升到 1.34 s。零读取被饿死是真实风险；现在这一版加了「链路空闲」的条件，插队次数有界，但修订后没有再回放，408 以外的效果没有实测。(3) 「链路空闲」按快照判断，快照有延迟：别的实例刚开工一条读取还没登记进来时，本实例也会让读取插队，偶尔两三条读取叠在一起，overload_s 可能略升。(4) 快照长期为 0 的负载（其他实例都在算零读取）里，零读取仍可能被多次插队，尾部 TTFT 上升；没有老化保护。(5) 重读排到零读取前面会立刻申请许可，账本满时多一次被拒事件，denied 略升；第一版在 408 上的账本事件是 6167 条（c0055 冒烟 6977 条），离 9200 条的上限有余量。(6) coldchat540 两类都有读取，没有零读取，预期与默认完全相同，只剩噪声（该负载 TTFT 噪声带 9.4%）。任一负载的平均 TTFT 或完成时间相对参照对象回退超出噪声，候选应被淘汰。

全文见 `candidates/c0065/CARD.md`。

### c0066（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 light_limit_factor=0.625）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.light_limit_factor = 0.625（被拒后的轻读上限 = min（剩余额度，它 × 均分份额））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0066/CARD.md`。

### c0067（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_factor=1.095445）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.headroom_factor = 1.095445（快照余量 = 它 ×（参考带宽 − 其他实例已登记的需求））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0067/CARD.md`。

### c0068（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.05）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：routing_accounting.waiting_factor = 0.05（路由计分里等待重读条数的权重 α）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0068/CARD.md`。

### c0069（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.025）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：routing_accounting.waiting_factor = 0.025（路由计分里等待重读条数的权重 α）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0069/CARD.md`。

### c0070（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 waiting_factor=0.075）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：routing_accounting.waiting_factor = 0.075（路由计分里等待重读条数的权重 α）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0070/CARD.md`。

### c0071（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 fair_share_factor=2.0）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.fair_share_factor = 2.0（均分份额 = 参考带宽 ÷（k × 实例数）。需求严格大于它，才算重读的候选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0071/CARD.md`。

### c0072（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.15）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.headroom_reserve_fraction = 0.15（快照余量再减去 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0072/CARD.md`。

### c0073（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.075）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.headroom_reserve_fraction = 0.075（快照余量再减去 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0073/CARD.md`。

### c0074（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.0375）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.headroom_reserve_fraction = 0.0375（快照余量再减去 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0074/CARD.md`。

### c0075（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 headroom_reserve_fraction=0.1875）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.headroom_reserve_fraction = 0.1875（快照余量再减去 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0075/CARD.md`。

### c0076（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.707107）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.707107（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0076/CARD.md`。

### c0077（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.594604）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.594604（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0077/CARD.md`。

### c0078（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.840897）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.840897（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0078/CARD.md`。

### c0079（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.64842）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.64842（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0079/CARD.md`。

### c0080（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.917004）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.917004（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0080/CARD.md`。

### c0081（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.677128）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.677128（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0081/CARD.md`。

### c0082（出厂 带宽加权 + 上报感知 + 分散 5%｜调参 permit_budget_factor=0.957603）

原因链：在「出厂 带宽加权 + 上报感知 + 分散 5%」的基础上改一个或几个取值：admission.permit_budget_factor = 0.957603（许可预算 = 它 × 参考带宽）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0082/CARD.md`。

### c0083（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=0.25）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.light_limit_factor = 0.25（被拒后的轻读上限 = min（剩余额度，它 × 均分份额））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0083/CARD.md`。

### c0084（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=0.0）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.light_limit_factor = 0.0（被拒后的轻读上限 = min（剩余额度，它 × 均分份额））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0084/CARD.md`。

### c0085（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 light_limit_factor=2.0）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.light_limit_factor = 2.0（被拒后的轻读上限 = min（剩余额度，它 × 均分份额））。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0085/CARD.md`。

### c0086（出厂 带宽加权 + 上报感知 + 分散不设上限｜调参 fair_share_factor=0.5）

原因链：在「出厂 带宽加权 + 上报感知 + 分散不设上限」的基础上改一个或几个取值：admission.fair_share_factor = 0.5（均分份额 = 参考带宽 ÷（k × 实例数）。需求严格大于它，才算重读的候选）。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。

预设的失败形态：取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。

全文见 `candidates/c0086/CARD.md`。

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

冠军：无。连续没有候选通过第 2 级：2 代（满 5 代复盘一次）。停滞阶梯：第 5 级。已放开到第二梯队第 2 档。

| 任务 | 角色 | 状态 | 用时 min | 步数 |
|---|---|---|---|---|
| `proposer_g18_A` | proposer | ok | 3.4 | 14 |
| `proposer_g18_B` | proposer | ok | 13.8 | 44 |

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
