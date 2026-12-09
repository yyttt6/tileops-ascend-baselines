# QSAFwdOp 的 Ascend 950 baseline 测量草稿（GBSA 主标杆 + 独立 torch-eager 对照）

对应 [TileOPs PR #155](https://github.com/yyttt6/TileOPs/pull/155)。用例从其提交 `b10481908cdf72e6cb8366e5608b84c78d0c31c0` 的 manifest 枚举，`cases.json` 保存全部 8 个 case 的完整参数和 seed。建议先测 `decode-24k` 验证端到端链路，再覆盖其余 7 个用例。

本目录提供两个**完全独立、绝不静默回退**的显式 provider（通过 `--provider` 指定，各自单独产出证据与归因）：

1. **`--provider gbsa`（`provider="cann-gbsa-tnd"`，主性能标杆）**
   - 调用 `cann_ops_transformer` 的 AscendC `GenericBlockSparseAttention`（参考基线：`ops-transformer@6945d02b7d229ca2932e7dadd3bce3037a3c5d75`，TND 布局、`24Q / 2KV / D=256`、BF16、`block_shape=[1, 4]`、`mask_mode=0`、`residual_block_mode=0`、`softmax_precision=0`、`softmax_scale=0.0625`）。
   - 被计时调用内完整包含：2176 逻辑槽转 513 块索引与 `sparse_counts` 打包、Metadata 构建、GBSA 主算子、连续 TND 输出及空选择行清零。固定形状的 `cu_seqlens_q` / `cu_seqlens_kv` 在计时前准备。
   - **严禁回退**：若环境缺少支持 TND `[1, 4]` 规格的 GBSA 绑定，脚本直接显式报错并记录环境与库版本信息，待维护者确认站点可用库。

2. **`--provider torch`（`provider="torch-eager"`，零外部依赖设备端对照）**
   - 复用 TileOPs `workloads.attention.qsa.qsa_torch_device`，全程在 NPU 设备端执行 2176 逻辑槽 mask/合法化、分块 gather、FP32 QK/softmax/PV、空行置零与连续 BF16 输出。
   - 无需定制 GBSA OPP 即可在规范 32 核环境立即采集完整 8 个 case；当快照中同时收录 `cann-gbsa-tnd` 与 `torch-eager` 时，CI 自动按每个 case 的最快合格 baseline 计算加速比。

所有正确性校验均统一由 `QSAFwdOp` 的独立 CPU FP32 oracle（`QSAWorkload.ref_program`）完成，校验全部输出与输入保持性。

## 测量与回放

使用站点认可的二号机 32 Cube / 64 Vector（`Ascend950DT_9582`）配置。

### 1. 主标杆：GBSA（`--provider gbsa`）

```bash
CORE=/path/to/TileOPs
BASE=/path/to/tileops-ascend-baselines
REV=b10481908cdf72e6cb8366e5608b84c78d0c31c0
GBSA_RELEASE='ops-transformer@6945d02b7d229ca2932e7dadd3bce3037a3c5d75'  # 替换为站点实际加载版本
export PYTHONPATH="$CORE/src:$CORE:$CORE/scripts/ci:$CORE/scripts/ci/nightly_support:$BASE/catalog/qsa"
DRIVER="$BASE/catalog/qsa"
OP=QSAFwdOp
CASE_ID=decode-24k
RUN=$(mktemp -d)

npu-guard run --owner "baseline/$OP/gbsa/$CASE_ID" --wait 3600 --timeout 3600 \
  --receipt "$RUN/guard.json" -- \
  python "$DRIVER/measure_release_case.py" "$OP" "$RUN/evidence" \
    --provider gbsa --case-id "$CASE_ID" --core "$CORE" --revision "$REV" \
    --gbsa-release "$GBSA_RELEASE"

TORCH_DEVICE_BACKEND_AUTOLOAD=0 python "$DRIVER/replay_case.py" "$RUN" "$CASE_ID" \
  --provider cann-gbsa-tnd
```

### 2. 独立设备端 PyTorch 对照（`--provider torch`）

```bash
CORE=/path/to/TileOPs
BASE=/path/to/tileops-ascend-baselines
REV=b10481908cdf72e6cb8366e5608b84c78d0c31c0
export PYTHONPATH="$CORE/src:$CORE:$CORE/scripts/ci:$CORE/scripts/ci/nightly_support:$BASE/catalog/qsa"
DRIVER="$BASE/catalog/qsa"
OP=QSAFwdOp
CASE_ID=decode-24k
RUN=$(mktemp -d)

npu-guard run --owner "baseline/$OP/torch/$CASE_ID" --wait 3600 --timeout 3600 \
  --receipt "$RUN/guard.json" -- \
  python "$DRIVER/measure_release_case.py" "$OP" "$RUN/evidence" \
    --provider torch --case-id "$CASE_ID" --core "$CORE" --revision "$REV"

TORCH_DEVICE_BACKEND_AUTOLOAD=0 python "$DRIVER/replay_case.py" "$RUN" "$CASE_ID" \
  --provider torch-eager
```

首个 case（`decode-24k`）通过后，按 `cases.json` 其余 7 个 case ID 各开新 `RUN` 目录执行同一命令。driver 通过官方测量器采集 **3 次预热、15 个原始设备窗口与 1 GiB flush**，并校验最后一次计时的完整输出与输入保持性。

## 交付证据与当前状态

- 已核对全部 8 个 manifest case 参数与 seed，并通过 `pack_gbsa_blocks` / `gbsa_adapter` CPU 模拟校验与 `torch_adapter` 在 `Ascend950DT_9582`（32 AIC / 64 AIV）上的端到端正确性校验。
- 二号机正式 `npu-guard` 预约测量、15 窗口原始 profiler 归档与实际 GBSA 二进制哈希待站点复跑补齐。
- 若二号机尚未部署支持 TND `[1, 4]` 的 GBSA OPP，建议先运行 `--provider torch` 验证 8 项链路，同时记录 `--provider gbsa` 的版本缺失信息待维护者确认可用 GBSA 库。
