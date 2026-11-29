"""Constants of the tuning workflow. Nothing here is learned or tuned at run time.

The design is docs/新策略自动调优任务说明-20261128.md (v0.1); section numbers in the comments refer
to it. What it kept from docs/TFS自动调优工作流设计-20261125.md (scope, gates, the ledger, the
dashboard, control) is commented with that document's sections.
"""
from collections import OrderedDict
from itertools import product

# Section 2.3. The key is the name used everywhere in the workflow; ``entry`` is what run_4w25.sh takes.
WORKLOADS = OrderedDict([
    ("408", dict(bench="synthetic_abchalfb_408_8s_4_25GBps", title="ABC408", entry="408")),
    ("540", dict(bench="synthetic_abclonghit_540_12s_4_25GBps", title="ABC540", entry="540")),
    ("synthetic720", dict(bench="mooncake_syntheticp625_720_35s_4_25GBps", title="Synthetic 720", entry="synthetic720")),
    ("synthetic770", dict(bench="mooncake_synthetictail_770_35s_4_25GBps", title="Synthetic 770", entry="synthetic770")),
    ("coldchat540", dict(bench="agentxmooncake_coldchat_540_50s_4_25GBps", title="Coldchat 540", entry="agentx-mooncake540")),
])

# Section 6.3. GLM only, through the user's opencode gateway. The provider is called "kimi" for every
# model it carries, GLM included, so only the model id tells them apart. The Kimi models' quota is used up
# (the user's instruction, 2026-11-30): ``non_glm_models`` names any role whose model is not GLM, and the
# daemon refuses to start on one. opencode's own default is a Kimi model, which is why every task passes
# ``--model``.
GLM = "kimi/zhipu/glm-5.4#high"
MODELS = dict(proposer=GLM, redteam=GLM, meta=GLM)
# Minutes one task may run before it is stopped. A proposal gets one attempt: section 十 caps it at 45
# minutes, and a generation goes on with the groups that finished.
TIMEOUT_MIN = dict(proposer=45, redteam=30, meta=60)


def non_glm_models(models=None):
    """Roles whose model id does not name a GLM model."""
    bad = []
    for role, model in (models or MODELS).items():
        name = str(model).split("#")[0].rsplit("/", 1)[-1].lower()
        if "glm" not in name:
            bad.append("%s=%s" % (role, model))
    return bad


# Section 4, frozen.
LEVEL1_RUNS = 1            # level 1: one round per workload, rejected only when clearly worse
SCREEN_RUNS = 2            # level 2: the screening rule of the previous design
CONFIRM_RUNS = 5           # level 3
MAX_CONFIRM_RUNS = 15
FINAL_RUNS = 10
CONTROL_EVERY = 10
Z95 = 1.645
LEVEL1_NOISE_MULTIPLE = 2.0   # worse than the reference by more than twice the noise band
NOISE_FLOOR = 0.005           # a noise band is never below 0.5 %
STRESS_BASELINE_RUNS = 3
ATTACK_RUNS = 2

# Section 8, stage 0.
BASELINE_LIGHT_RUNS = 7
BASELINE_TFS_RUNS = 5
FACTORY_RUNS = 3
# Two replays side by side read 7.7 % slower in TTFT on 408 (measured 2026-11-26), and no workload may
# regress beyond noise. Replays are always measured one at a time.
PARALLEL = 1

# Section 6.1.
PROPOSAL_GROUPS = 2        # proposal groups per generation, one candidate each
STALL_GENERATIONS = 5      # generations without a candidate past level 2 before the meta-strategist reviews
PARAM_CANDIDATES_ACTIVE = 1
# Each proposal group starts from its own lens and never shares one with the other group of the same
# generation (previous design, section 8).
LABS = ("A", "B")
LENSES = ["排队论", "控制论（反馈、滞回、自适应）", "调度理论（回填、最短作业优先、截止期）", "网络流控（令牌桶、窗口、信用）",
          "运筹学（装箱、整数规划直觉）", "经济学（定价、拍卖、预算分配）", "在线学习与多臂老虎机", "测量与估计（估计误差、滤波）"]

# The entry's strategy arms at their default settings (section 4, "出厂参考"). The harness of the workflow
# always carries the four strategy patches; an arm is the config the entry writes for it. ``heavy_spread``
# is its launch flag; arms that need it also need the Dynamo build that has it (``needs``).
FACTORY_ARMS = OrderedDict([
    ("bandwidth", dict(title="带宽加权准入", policy=dict(admission=dict(bandwidth_permits=True)))),
    ("snapshot-light", dict(title="上报感知，全轻读", policy=dict(
        admission=dict(prefill_bandwidth_selection=True, force_light=True)))),
    ("snapshot-tfs", dict(title="带宽加权准入 + 上报感知", policy=dict(
        admission=dict(bandwidth_permits=True, prefill_bandwidth_selection=True)))),
    ("spread5", dict(title="带宽加权 + 上报感知 + 分散 5%", policy=dict(
        admission=dict(bandwidth_permits=True, prefill_bandwidth_selection=True)), heavy_spread="5", needs="heavy_spread")),
    ("spread10", dict(title="带宽加权 + 上报感知 + 分散 10%", policy=dict(
        admission=dict(bandwidth_permits=True, prefill_bandwidth_selection=True)), heavy_spread="10", needs="heavy_spread")),
    ("spread100", dict(title="带宽加权 + 上报感知 + 分散不设上限", policy=dict(
        admission=dict(bandwidth_permits=True, prefill_bandwidth_selection=True)), heavy_spread="100", needs="heavy_spread")),
])

# Section 3.1. Every value a candidate may set, with its range. ``key`` is a dotted path into policy.json;
# ``launch.heavy_spread`` is the launch flag --heavy-spread, kept in policy.json under "launch".
# ``needs`` names the capability the value only makes sense with. Bandwidth-like values are ratios: an
# absolute GB/s would fail the scale-invariance check.
PARAMS = OrderedDict([
    ("admission.fair_share_factor", dict(unit="ratio", range=(0.5, 4.0), factory=1.0,
                                         meaning="均分份额 = 参考带宽 ÷（k × 实例数）。需求严格大于它，才算重读的候选")),
    ("admission.quantile", dict(unit="quantile", range=(0.5, 0.95), factory=0.75, meaning="判重分位线的分位")),
    ("admission.heavy_needs_quantile", dict(unit="bool", range=(False, True), factory=True,
                                             meaning="需求超过均分份额后，是否还要达到分位线才算重读")),
    ("admission.permit_budget_factor", dict(unit="ratio", range=(0.5, 1.2), factory=1.0,
                                            meaning="许可预算 = 它 × 参考带宽")),
    ("admission.max_heavy_permits", dict(unit="count", range=(0, 8), factory=0,
                                         meaning="同时在持许可的重读条数上限，0 为不限")),
    ("admission.light_limit_factor", dict(unit="ratio", range=(0.0, 2.0), factory=1.0, needs="bandwidth",
                                          meaning="被拒后的轻读上限 = min（剩余额度，它 × 均分份额）")),
    ("admission.light_pick", dict(unit="enum", range=("largest_fit", "smallest", "earliest"), factory="largest_fit",
                                  needs="bandwidth", meaning="被拒后，放得下的轻读里选哪条：需求最大、需求最小、最早到达")),
    ("admission.retry_interval_wall_s", dict(unit="s", range=(0.001, 0.05), factory=0.002,
                                             meaning="被拒后的重试间隔，墙钟秒")),
    ("admission.headroom_factor", dict(unit="ratio", range=(0.5, 1.2), factory=1.0, needs="snapshot",
                                       meaning="快照余量 = 它 ×（参考带宽 − 其他实例已登记的需求）")),
    ("admission.headroom_reserve_fraction", dict(unit="ratio", range=(0.0, 0.3), factory=0.0, needs="snapshot",
                                                 meaning="快照余量再减去 它 × 参考带宽")),
    ("admission.all_over_pick", dict(unit="enum", range=("first_heavy", "smallest", "native"), factory="first_heavy",
                                     needs="snapshot", meaning="快照里全部候选都超限时选哪条：第一条重读、需求最小、原队列顺序")),
    ("admission.snapshot_order", dict(unit="enum", range=("queue", "pressure"), factory="queue", needs="snapshot",
                                      meaning="快照候选的扫描顺序：先 skipped_waiting 后 waiting，或按需求从小到大")),
    ("launch.heavy_spread", dict(unit="enum", range=("off", "5", "10", "100"), factory="off", needs="heavy_spread",
                                 meaning="重读分散：候选的原分不超过最低分的百分之几才可改选")),
    ("routing_accounting.waiting_factor", dict(unit="ratio", range=(0.0, 1.0), factory=0.1,
                                               meaning="路由计分里等待重读条数的权重 α")),
])
# The three strategy switches of the entry (section 2.1).
SWITCHES = OrderedDict([
    ("admission.bandwidth_permits", dict(meaning="带宽加权的许可账本")),
    ("admission.prefill_bandwidth_selection", dict(meaning="开工上报与快照选队")),
    ("admission.force_light", dict(meaning="全部请求按轻读处理。只在快照选队开启时有意义")),
])
POLICY_SECTIONS = ("admission", "routing_accounting", "request_profile")

# Section 3.2 and the previous design's section 8. The ladder is climbed while the champion stays the
# same; each rung says what opens or changes.
LADDER = [
    "放开当前机制的全部参数",
    "组合已验证有效的机制",
    "规则层面：在核心范围内换环节。用实测速率或观测到的拉伸记账和选队；账本按实例分桶或加公平性约束；等待队列的老化与防饿死；快照候选的顺序与过期处理",
    "第二梯队 1：重读分散规则本身。在 Rust 里，运行器不重新编译 Dynamo，暂不搜索",
    "第二梯队 2：逐层预取深度",
    "第二梯队 3：等待队列的基础排序",
    "第二梯队 4：路由评分的 Rust 侧。运行器不重新编译 Dynamo，暂不搜索",
    "复活曾被淘汰、失败原因可修的候选",
    "引入外部思路：检索文献",
    "提高测量精度",
]
# Rung index at which each tier-2 scope tier opens (0-based). scope.TIER2[3] is the Rust side and never opens.
TIER2_RUNG = {1: 4, 2: 5}
STAGNATION_GENERATIONS = 3

# Mechanism map of the previous design's section 8: what a proposal says it uses and does.
SIGNALS = ("count", "bytes", "demand_sum", "measured_rate", "observed_stretch", "wait_time",
           "arrival_rate", "queue_length", "waiting_heavies")
ACTIONS = ("admit", "hold", "release", "order", "route")
TIMINGS = ("arrival", "schedule", "layer", "finish")
FEEDBACKS = ("open_loop", "closed_loop")
MECHANISM_CELLS = ["/".join(cell) for cell in product(SIGNALS, ACTIONS, TIMINGS, FEEDBACKS)]

# Metrics a candidate may promise to move (G5). ``down`` means smaller is better unless stated.
# Must stay in step with gates.METRIC_PATHS (a unit test checks).
SIGNATURE_METRICS = ("overload_s", "near_overload_s", "layer_overload_s", "saturated_s", "peak_demand_GBs", "idle_s",
                     "starved_idle_s", "longest_idle_s", "busy_s", "read_wait_s", "read_stretch_median", "read_stretch_p95",
                     "mean_ttft_s", "makespan_s", "blocked_total_s", "blocked_requests", "denied", "peak_held",
                     "heavy_hints", "admission_wait_mean_s", "link_utilization", "light_ttft_mean_s",
                     "heavy_ttft_mean_s", "first_layer_wait_mean_s")
SMOKE_WORKLOAD = "408"

# The stress suite (G4). Built once in stage 0 from the frozen inputs; never enters benchmark/.
# A mix takes requests of one or two classes out of ONE frozen trace and re-spaces them uniformly.
STRESS_SPECS = OrderedDict([
    ("bw10_540", dict(kind="bandwidth", source="540", factor=0.4)),
    ("bw50_540", dict(kind="bandwidth", source="540", factor=2.0)),
    ("bw10_coldchat540", dict(kind="bandwidth", source="coldchat540", factor=0.4)),
    ("arr_fast_540", dict(kind="arrival", source="540", factor=0.5)),
    ("arr_slow_540", dict(kind="arrival", source="540", factor=2.0)),
    ("arr_fast_coldchat540", dict(kind="arrival", source="coldchat540", factor=0.5)),
    ("heavy_only", dict(kind="mix", source="540", classes=["A"])),
    ("light_only", dict(kind="mix", source="540", classes=["B"])),
    ("zero_read", dict(kind="mix", source="540", classes=["C"])),
    ("bimodal", dict(kind="mix", source="408", classes=["A", "C"])),
    ("workers2_408", dict(kind="workers", source="408", workers=2)),
    ("workers8_540", dict(kind="workers", source="540", workers=8)),
])
MIX_WINDOW_S = 12.0
