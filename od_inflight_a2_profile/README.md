# A2 上的 OD 跨层传输适配

使用 pyxyzc/vllm 的 feature_nids_inflight_adapt，固定提交 f5a346f02c2cafcb6b98aa3eb1125c982947786b。上游地址为 https://github.com/pyxyzc/vllm/tree/f5a346f02c2cafcb6b98aa3eb1125c982947786b 。随包附上 Apache 2.0 许可证。

本包将客户提供的 OD 实现放在独立目录。实验适配沿用 A2 现有四实例、每实例 TP=2、16 层、共享 OD 的配置。在已经具备 TFS 与参数透传的环境中，单独安装 OD 适配层无需重编 Dynamo、驱动或 vLLM。

## 选择运行方式

所有相关进程使用相同的 OD_INFLIGHT_ADAPT 值。切换时重启 worker。

| 环境变量值 | 使用的 Connector | 使用场景 |
| --- | --- | --- |
| `customer` | 客户原版 8 个模块 | 核对原版 OD 行为。不加载本包的调度和事件扩展 |
| `paired` 或 `1` | 客户原版及 A2 扩展 | 在相同的客户读写实现和索引条件下对比 FCFS 和 V2.5 |
| `0` 或未设置 | 服务器之前的 OD | 仅限原环境中已存在的实现 |

该开关只选择 OD 模块。它不会改变 Dynamo 路由、TFS 插件配置或请求中的调度参数。纯客户模式不附带我们的禁写、补索引、带宽反馈，不要在该模式使用依赖这些行为的复用 seed 流程。对比调度收益时两组都用 paired，只有第二组传 --prefill-pairing v2.5.0。若要单独测客户版，请使用客户自己的读写配置，不要混用回放数据。

## 变更范围

- _a2_customer/upstream 含原始 8 个 Python 模块。reference 含原始 factory.py 与 3 份客户测试，测试不安装到 vLLM。包内没有示例 Proxy。安装器校验清单，在 OD 包入口选择模块路径。保留服务器的 factory.py，只有缺少同名注册时才按原版补齐 OdKvStorageConnector 或 MockConnector，且只对新模式生效。服务器原 worker.py 等 8 个文件均不覆盖。
- 客户版的跨层 GET、逐层 PUT、分片回收、错误判定和 PD 早返回协议保持原样。单个 TP 进程的读写共享 1024 个描述符。原 OD_LAYER_SUBMIT_BATCH_SIZE 不控制新实现。PD 分离仍需要调用方提供客户协议中的共享内存和管道参数。
- paired 仅在本批有 PD prefill 请求的最后一个分块、调度器已安排监听时发送早返回通知。普通批次仍更新共享层号和 KV 事件，不创建无人接收的 DEALER 连接。即使 replay 禁写，修复前也可能在层索引 12 关闭连接时等待约 5 秒。保留客户的 linger=5000 和 wait_for_save()，customer 模式完全不变。
- paired 通过子类扩展 3 个入口。保留原命中查询和块规划。仅当非 PD 请求明确指定 enable_phase2_dump=false 时，实验适配层才移除该请求的写回块。PD 交接保留原始写回。补索引需显式指定 reindex_od_hits。正值分片状态可阻止本方确认，原始状态原样交还客户代码，客户决定失败块。
- paired 提交首包前登记带宽，最后一个读取包回收后按 rank 结束。零读批继续由 TP0 刷新。两卡都结束后释放账本。完整写入或按要求补录的块由两卡确认后发布。原 worker_timeline 依赖旧的 _load_input，不能据此推算跨层包的逐层 GET。

## 安装和启动

从[交付根目录](../README.md)安装。保持此目录结构，安装器读取 manifest.json，对原始文件做校验。切换模式前先停止 worker。安装器不修改 vLLM 的调度器，组批由 TFS 插件注入。

## 轻量采集

适用范围为 A2、MiniMax M2.5、16 层、TP=2、Eager、NPUModelRunner V1、paired 模式的 prefill。每个实例应出现本次启动的 rank=0 和 rank=1。OD_INFLIGHT_PROFILE=1 只安装探针。一次启动后可以多次采集。普通 replay 不会自动开始采集。要完全移除探针开销，下次启动 worker 时去掉 OD_INFLIGHT_PROFILE=1，保留 paired。

下面的脚本接管原命令中 benchmark.py replay 的位置。它先等所选实例的日志都已打开，再回放，最后关闭采集并汇总。原参数保留，去掉 --output。每次回放使用新目录。若已有 COMMON 数组，沿用相同的 seed、发送窗口和并发数。没有 COMMON 时可参考下节。不要同时运行其他流量或旧版 worker_timeline 采集。

```bash
PKG=od_inflight_a2_profile
bash "$PKG/profile_replay.sh" "${COMMON[@]}" --label fcfs_profile
bash "$PKG/profile_replay.sh" "${COMMON[@]}" --prefill-pairing v2.5.0 --label v250_profile
```

默认采集四个实例。仅观察 worker0 时，在 bash 命令前加 OD_PROFILE_WORKERS=0。这只控制采集范围，路由仍按在线实例执行。默认控制目录为 /tmp/od_inflight_profile_ctrl。自定义 WORKER_TIMELINE_CTRL 时，启动 worker 和采集脚本要使用相同的绝对路径。保持原来的 NIDS_IO_TIMING_ENABLE 配置即可。

回放输出的 CAPTURE 目录包含以下文件。

- run/replay/summary.md 保留客户端结果。先核对成功条数。summary.json 的 status=ok 只表示采集检查通过。
- summary.json 按实例和整轮汇总。A2 真机报告使用 `total_kv_wait_ms` 和 `net_compute_ms`。时间取 TP0，GET 包数和字节数统计两张卡。
  - KV 等待合计为 `first_wait_ms + later_wait_ms + moe_get_wait_overlap_us / 1000`。首层与后 15 层继续单列显式等待。跨层 GET 的重叠单列，不分摊到某一层。
  - 净计算时间为 `compute_ms - moe_get_wait_overlap_us / 1000`。重叠原本包含在计算区间中，转入 KV 等待后总时长保持不变。
  - 先用原始精度汇总，再换算为秒显示。ALL 行按实例累加。缺少时钟校准时，重叠、等待合计及净计算均记为 null。
- layers.csv 保留每步每层的原始分项。compute_ms 已含 MoE。kv_wait_ms 是 wait_for_layer_load 前后的设备事件间隔。moe_us 是 DeviceOperator.npu_moe_init_routing 前后的设备事件间隔。moe_host_us 是该接口的主机耗时。moe_get_wait_overlap_us 根据起止时钟校准，估计本卡 MoE 区间与主机 GET 等待的重叠。将重叠计入 KV 等待是本实验的统计约定，单凭时间重叠无法确定设备阻塞的因果关系。
- packets.csv 按 worker、rank、step 和 io 追踪实际跨层 GET。layer_bytes 表示各层涉及的字节。wait_layer 表示哪个层触发回收。submit_us 包括提交调用，before_wait_us 包括等待异步提交就绪，host_wait_us 是主机回收调用耗时。回收返回仅给出完成时间上界。跨层包只记录一次。
- compute-*.jsonl 和 get-*.jsonl 保留原始事件及请求关联。设备计时只在采集开始和结束时同步时钟，不逐层同步。事件和写日志会改变时序。确定 npu_aiv_wait_kernel 与 MoeInitRoutingCustom 的真实设备起止及先后关系仍需短段 msprof 核对。

只要脚本能正常收尾，回放非零退出也会触发停止。手动控制时，先启动采集，再执行你原来的回放命令，结束后停止。若异常中断，使用当时打印的 CAPTURE 路径作为 CAP 再执行 stop。已关闭的采集可用 summary 单独重新汇总。

```bash
mkdir -p temp/worker_trace
CAP=$(mktemp -d "$PWD/temp/worker_trace/od_profile_XXXXXXXX")
python3 "$PKG/timeline.py" start "$CAP" --workers 0 1 2 3
# 此处运行原来的 replay 命令
python3 "$PKG/timeline.py" stop "$CAP"
# 需要重新汇总时再执行下一行
python3 "$PKG/timeline.py" summary "$CAP"
```

## 同 seed 对比

已配置好原 COMMON 数组时执行以下命令。COMMON 只含相同的公共参数，不能含 --output、--label、--prefill-pairing。第一轮运行默认 FCFS，成功后第二轮运行 V2.5.0。脚本在新目录输出两组结果。

```bash
PKG=od_inflight_a2_profile
bash "$PKG/compare.sh" "${COMMON[@]}"
```

若重新配置 COMMON，下面是原 300 秒的 3993 条 seed 缩放至 275 秒的例子。对已经缩放到 275 秒的 seed 或原速 720 条改用 --time-scale 1，并沿用原并发设置。

```bash
COMMON=(--seed "${SEED:?请先设置 replay_seed.json}" --mode paced --time-scale 0.9166666666666666 --concurrency 1024 --force-light --tfs-policy tfs)
bash "$PKG/compare.sh" "${COMMON[@]}"
```

verify.py 核对两轮成功数、第二轮的调度版本和各读实例两张卡在本轮首次成功回收整批 GET 的记录。日志检查使用 /tmp/tfs_read_*.log 和 /tmp/dynamo-logs/worker*.log。首次成功标记不保证随后每次 I/O 均成功。实际命中和性能仍应通过真机核对。
