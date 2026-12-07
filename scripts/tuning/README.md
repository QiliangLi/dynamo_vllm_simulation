# 读调度策略自动调优工作流

按[新策略自动调优任务说明-20261128.md](../../docs/新策略自动调优任务说明-20261128.md)（v0.1.1）实现的无人值守调优。它在四个实例共享 25 GB/s 的仿真上，持续提出、评价、更替带宽加权准入、开工上报与快照选队、重读分散这三份策略的通用配置，直到用户叫停。上一轮的设计（[TFS自动调优工作流设计-20261125.md](../../docs/TFS自动调优工作流设计-20261125.md)）里，范围清单、门禁、运行队列、账本、看板、暂停与停止沿用；每代的流程按任务说明第六节精简。

## 一代怎么走

1. **提案。** 两组并行，各出一个候选，直接读程序生成的逐负载摘要。只有一次机会。先交的那个不等另一组，交付后立刻进门禁和筛选。
2. **门禁与冒烟。** 静态门禁（范围清单、禁用词、参数登记表、启动参数）。只改取值的候选，取值与已经跑完的某个候选完全相同就不再回放；`python tune.py gate <候选>` 离线给出同样的结论，并写明那一次的结果。改了代码的候选再跑单元测试和一次冒烟。不过就淘汰，没有修订。
3. **逐级评价。** 第 1 级每个负载 1 轮，比参照对象差出噪声带两倍即淘汰；第 2 级合计 2 轮，两个指标方向都对才通过；第 3 级合计 5 轮并跑压力套，相对参照对象、相对默认策略、相对出厂参考都要过。点估计已更好的候选若差距还在噪声内，自动加轮到最多 15 轮，只加给还不确定的负载；其余负载保持 5 轮。参照是出厂档时（第一次用到就钉住那一档，不跟着排名变；可用 `requests\reference_arm.json` 改指），它只有第 0 代的 3 轮：机器没有别的回放排队时一次补一轮；有候选在第 3 级等到它时，把剩余轮次一次排进队列，判定等它补齐，此前的各级不等。
4. **冠军前审查。** 通过第 3 级后，红队审查一次并跑它指定的攻击负载。通过才更替冠军。
5. **记账。** 账本、看板、每代小结提交到调优分支。

模型写提案的这段时间，回放队列不空等：程序按参数登记表生成只改取值的候选，一次一个负载地评。连续 5 代没有候选通过第 2 级，元策略师复盘一次。评价规则写在给模型读的代码地图和每代报告里（`tuning/report.py` 的 `EVALUATION_RULES`）。

## 组成

| 位置 | 作用 |
|---|---|
| `tune.py` | 入口：部署工作区、运行守护进程、状态、暂停/继续/停止、给 Agent 用的辅助命令 |
| `tuning/daemon.py` | 守护进程：控制与恢复、运行队列、第 0 代、WSL 常驻会话与存活检查 |
| `tuning/search.py` | 一代的流程：提案、门禁与冒烟、三级评价、冠军前审查、记账、停滞复盘；收尾 |
| `tuning/param_search.py` | 参数候选：从冠军或出厂参考出发，先逐个参数粗扫，再细扫，再组合 |
| `tuning/evaluator.py` | 统计与裁决规则（含第 1 级的噪声带判据）。冻结：启动时比对哈希 |
| `tuning/scope.py`、`gates.py` | 候选可以改什么、参数登记表的取值检查、静态门禁。冻结 |
| `tuning/config.py` | 五个负载、出厂参考、参数登记表、评价阈值、压力套清单。冻结 |
| `tuning/roles.py`、`llm.py` | 三个角色（提案人、红队、元策略师）、提示词、任务书；经 opencode 调用模型 |
| `tuning/report.py` | 给 Agent 读的摘要、代码地图、参数登记表；看板 |
| `tuning/gitops.py`、`guard.py` | 在独立工作树里登记冠军与每代小结；任务后还原越界改动 |
| `wsl/run_tuning.py` | WSL 侧的运行器：复刻 `scripts/run_4w25.sh`，harness 永远带四个策略补丁，策略档由配置决定；叠加候选覆盖层；汇总并导出 |
| `wsl/digest.py` | 逐轮诊断摘要 |
| `wsl/stress_gen.py` | 由冻结输入派生 12 个压力负载，只放沙箱 |
| `tests/` | 单元测试，不需要 WSL 和 opencode：`python -m unittest discover -s tests` |

## 使用

```bash
# 1. 在 lql_1128_opt 上提交流程代码之后，从这里新建守护进程用的分支
git branch lql_1128_tuning lql_1128_opt

# 2. 部署（把分支导入 WSL 作为冻结基线，再把打过补丁的包取回工作区的 base/）。工作区放在仓库之外。
python scripts/tuning/tune.py --workspace D:\Coding\tfs-tuning-1128 init

# 3. 启动（双击工作区里的 守护.vbs，或命令行）
python D:\Coding\tfs-tuning-1128\tune.py daemon

# 状态；暂停、继续、停止并收尾；安全重启；登记冻结区的新哈希
python D:\Coding\tfs-tuning-1128\tune.py status
python D:\Coding\tfs-tuning-1128\tune.py control pause | resume | stop | restart | unfreeze
```

工作区里的三个双击脚本：`暂停.cmd`、`继续.cmd`、`停止并收尾.cmd`。看板是 `dashboard\index.html`，每分钟自动刷新。部署不会放登录自启的快捷方式。

守护进程崩溃后由 `supervisor.vbs` 在一分钟内重启。停止它的正规办法是「停止并收尾」，不要直接杀 WSL 里的回放进程。

**「需要人工处理」怎么退出。** 守护进程为安全原因挂起时写 `NEEDS_HUMAN.md`。处理后双击「继续」或运行 `control resume`：它写 `control\RESUME`，守护进程看到后回到中断前的阶段。上一轮没有这条路径，挂起后只能杀进程。

**被搁置的候选。** 流程处理某个候选时连续 5 次出错，会把它标成 `stuck` 并在看板上报警。这是流程自己的缺陷，不是候选的。带着不同的代码启动时，它会自动放回原处再走一次；同一份代码的重启不改变它。

**手工塞一个候选。** 往工作区的 `requests\` 放一个 `candidate_<名字>.json`，内容是 `{"name": "…", "policy": {"admission": {"bandwidth_permits": true, "fair_share_factor": 2.0}}}`。它作为只改取值的候选加入当前这一代，门禁和评价与其它候选相同；取值不在登记表里会被拒绝并把原因显示在看板上。没有开启中的一代时（例如第 0 代），文件留着等到一代开启。干跑用它放入「开关全关、行为应等于普通 TFS」的已知答案候选。

## 运行中的注意事项

- **WSL 会空闲停机。** 没有会话挂着时，WSL 会在十几秒后停掉整个发行版，连同里面的回放。守护进程持有一个常驻会话防止这一点，并每分钟检查运行器是否还活着；消失就记失败并补跑。
- **opencode 的项目目录取自环境变量 `PWD`/`OLDPWD`**，不是子进程的工作目录；每个任务使用私有服务（`--standalone`）。角色定义必须按 LF 写入。
- **回放一次只跑一轮。** 两路并行时 light 基线在 408 上 TTFT 高 7.7%（2026-11-26 实测），而晋升规则不允许任何一个负载有超出噪声的回退。不要手工调并行度。
- **只用 GLM。** `tune.py init` 和 `tune.py daemon` 启动时核对 `config.MODELS`，出现不是 GLM 的模型 ID 就拒绝启动。Kimi 系列的额度已用完。模型 ID 里的 `kimi/` 是网关提供商的名字，GLM 也挂在它下面；看板按 opencode 的会话记录显示实际使用的模型。
- **导出给 WSL 的树必须是 LF。** `git archive` 会按 `core.autocrlf` 转换，导出时要加 `-c core.autocrlf=false`，否则负载目录里未受保护的 `.gitattributes` 哈希对不上，`manage.py export` 失败。
- **普通 TFS 在 `synthetic720` 上跑不出有效轮次**（账本事件约 12300 条，超过入口保留的 10000 条）。它只是参考：第 0 代在它失败两次后不再测该负载，其余负载照测。light 约 7900 条，不受影响。
- **重新部署**：改了 `scripts/tuning/` 之后提交并推送 `lql_1128_opt`，再把 `lql_1128_tuning` 跟上（`git -C <工作区>\repo merge lql_1128_opt`；守护进程在这个分支上有自己的小结提交，所以是合并而不是快进），推送；然后运行 `python scripts/tuning/tune.py --workspace D:\Coding\tfs-tuning-1128 init --skip-wsl`，改了 WSL 侧的代码时去掉 `--skip-wsl`，最后 `python D:\Coding\tfs-tuning-1128\tune.py control restart`。守护进程只把工作区里的 `tuning\` 和 `tune.py` 当作自己的代码，`init` 会重新拷贝它们。
- **动了冻结区**（`evaluator.py`、`config.py`、`scope.py`、`gates.py`），部署后还要 `control unfreeze`。不要在守护进程运行时直接改写 `state.json`。

## 硬规则在哪里

- **冻结区**：`tuning/evaluator.py`、`config.py`、`scope.py`、`gates.py`。
- **冻结基线是打过补丁的包**：`base/dynamo_vllm_cpu_sim/` 带 `stack.patch` 和四个策略补丁。候选的覆盖层相对它计算，运行器搭的 harness 与它逐文件比对。
- **候选只能改什么**：`tuning/scope.py` 的文件清单、`tuning/config.py` 的参数登记表和三个开关、启动参数只有 `--heavy-spread`。改到 Rust 侧的候选被拒绝，运行器不会重新编译 Dynamo。
- **开着带宽账本的轮次，判重和许可规则只能用配置键改**：校验脚本按同一份配置重算规则。要改规则，把 `bandwidth_permits` 关掉另记一本账。详见代码地图第 3 节。
- **每一轮回放都要过仓库自带的校验**：`scripts/run_tfs_stack.py` 的 `verify`、`scripts/check_read_admission.py`。
- **Agent 的权限**：写权限限于任务的输出路径；命令先全部拒绝，再放行该角色需要的。提案角色可以运行 `python tune.py` 和只读命令；红队和元策略师只能读。
- **状态与账本**：`state.json`（原子写入）、`ledger.jsonl`（只追加）。
