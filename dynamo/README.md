# Dynamo 1.2.0 接入

基线为 [ai-dynamo/dynamo 30b7c5c](https://github.com/ai-dynamo/dynamo/tree/30b7c5c38a5fa0fb2acecd66086de7963eee0e35)。[a2.patch](a2.patch) 改动原有 29 个文件，[overlay](overlay) 补充 6 个源文件。补丁保留原生 HTTP 入口、KV 路由记账、外部 KV 事件、参数透传、按 run 登记与后端流超时。去掉了已停用的重读分散选路。调度器决定重读和轻读的逻辑在 [runtime](../runtime/sim/stack)。

### 复用已部署的运行环境

如果已有支持 TFS 原生入口、带宽画像和 `kv_transfer_params` 的 Dynamo 1.2.0，可直接指定其原生库和 Python 组件。前端应包含 `DYN_TFS_STREAM_TIMEOUT_S`。不同 release 的进程可在各自启动终端指定对应路径。

```bash
export DYN_STAGE='<解压 wheel 的 stage 绝对路径>'
export DYN_COMPONENTS='<已应用补丁的 dynamo/components/src 绝对路径>'
```

`DYN_STAGE` 应含 `dynamo/_core.abi3.so`。`DYN_COMPONENTS` 应含 `dynamo/vllm/tfs_metadata.py`。启动脚本把本分支的 runtime 放在这两个目录之前，避免同名插件指向旧版。

### 从固定版本构建

在交付根目录执行。第一步需要 Git 和网络，也可以给两个脚本都传入同一份干净的本地 Dynamo checkout 绝对路径。`prepare.sh` 会直接修改该 checkout，请使用独立副本。默认准备到 `.build/dynamo`，只执行一次。

```bash
bash dynamo/prepare.sh
PYTHONPATH="$PWD/runtime" python3 .build/dynamo/components/src/dynamo/vllm/tests/test_kv_transfer_passthrough.py
bash dynamo/build.sh
```

构建沿用 A2 的 Rust 1.92、maturin、Python 3.11、`tfs-admission` 特性和 dev opt-level 2。构建脚本按服务器习惯离线运行，需要已有 Cargo 依赖缓存、系统构建依赖及 Swagger UI v5.17.14 资源。必要时配置 `CARGO_HOME`、`CARGO_TARGET_DIR` 和 `SWAGGER_UI_DOWNLOAD_URL=file:///实际路径/v5.17.14.zip`。选择解释器用 `TFS_BUILD_PYTHON`。运行环境要有 Dynamo Python 依赖及 fastokens。脚本将 wheel 解压至 `.build/stage`，校验新进程导入的库路径和超时开关，不覆盖系统安装。若自定义源码目录，启动前使用构建输出的 `DYN_COMPONENTS` 路径。

### 请求路径

- [HTTP 入口](overlay/lib/llm/src/http/service/tfs_ingress.rs) 与 central 使用同一主机的单调时钟。回放使用流式文本请求，`max_tokens=1`、`n=1`。
- [分层命中画像](overlay/lib/llm/src/kv_router/tier_admission.rs) 把索引命中转成元数据请求。[记账模块](overlay/lib/kv-router/src/pending_score.rs) 处理等待负载。
- [元数据转换](overlay/components/src/dynamo/vllm/tfs_metadata.py) 把 `storage_hint` 写入采样参数。`handlers.py` 的合并逻辑在补丁内，保留 `kv_transfer_params`。central 的 `is_heavy_read=false` 与本地组批分类可同时成立。
- 使用 `--force-light` 仍有入口注册和画像。worker 的带宽反馈走共享文件，不经过 Dynamo 或盘框 RPC。
