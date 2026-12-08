# Ascend 950 PyTorch eager baseline for packed raw-gate KDA

The comparator is the FP32, token-by-token PyTorch recurrence supplied with `KDAAscFwdOp` in TileOPs PR #158. It reads the original packed inputs and raw gates and produces both the BF16 sequence output and the FP32 final state. Each measured case is checked against the independent FP64 reference with the workload’s original numerical policy. [Operator PR](https://github.com/yyttt6/TileOPs/pull/158)

`isolated-release.json` lists the exact case ID, workload parameters, seed, device time in microseconds, all 15 samples, correctness, and evidence hashes for each qualified row. Device time is the arithmetic mean of per-window hardware task durations across the complete eager call. Each case has three warmups and 15 measured windows with a 1 GiB cache flush before each window. The per-token PyTorch loop can issue thousands of device tasks. Speedups computed with these rows are relative to this specific eager implementation.

`operator-comparisons.json` pairs each baseline measurement ID with the corresponding TileOPs timing and guard receipt digest. It also gives the average device time spent in the prepare, state and output kernels, and in any additional device work.

## Reconstruct the measured source

Start with a clone of yyttt6/TileOPs containing commit `59c1cbd443404817538f8d02430450a319cf7e45`. Run the following commands in Bash from this catalog directory, with `TILEOPS_REPO` set to that clone. Keep the shell variables for the replay and measurement examples.

```bash
set -euo pipefail
catalog_dir=$PWD
work_dir=$(mktemp -d)
src_dir="$work_dir/core"
git -C "$TILEOPS_REPO" worktree add --detach "$src_dir" 59c1cbd443404817538f8d02430450a319cf7e45
gzip -dc "$catalog_dir/baseline-source.patch.gz" | git -C "$src_dir" apply --index -
test "$(git -C "$src_dir" write-tree)" = 5a61861a5c4e4dee87b66a7a427bba18b674ca12
export PYTHONPATH="$src_dir/src:$src_dir:$src_dir/scripts/ci:$src_dir/scripts/ci/nightly_support"
```

`source-rebuild.json` records the original PR head, the base, the reconstructed tree, and the patch digests. The author adopted the kernel layout fix in `8a3d2c62`. Merging that head with target `59c1cbd4` gives tree `f5aedcabd2e18fd1ecc8bf83e86fc17ef178cb0d`, identical to the tested TileOPs candidate. The PyTorch baseline measurements retain the source identity above. [Operator fix](https://github.com/yyttt6/TileOPs/commit/8a3d2c6232e18385e0f8cc8f39a8f49b4c6ebf37)

## Replay a measured case on CPU

Download the portable archive named by the row's `portable_asset` and set `ARCHIVE` to its path. The example checks the file against the release index and recomputes all 15 durations from the original hardware timing records. Use a Python 3.12 environment with TileOPs' CPU dependencies. [Download the per-case timing archives](https://github.com/yyttt6/tileops-ascend-baselines/releases/tag/kda158-torch-eager-20261208).

```bash
asset=$(basename "$ARCHIVE")
hash=$(jq -er --arg name "$asset" '.rows[] | select(.portable_asset == $name) | .portable_sha256' "$catalog_dir/isolated-release.json")
printf '%s  %s\n' "$hash" "$ARCHIVE" | sha256sum -c -
TORCH_DEVICE_BACKEND_AUTOLOAD=0 python "$catalog_dir/replay_portable.py" "$ARCHIVE"
```

Each archive contains the FFTS and STARS records, task tracking and kernel name dictionaries, device clock and platform values used by the decoder, and a file integrity manifest. The release index also records independent digests for the original full captures and guard receipt.

## Reproduce an isolated NPU measurement

Use the Ascend 950 environment recorded in `baseline-runtime.json`. The reference machine has 32 Cube and 64 Vector cores. Choose an exact case ID from the index. The timer executes the complete candidate-independent `case.torch` callable on the NPU and verifies its retained output and the workload controls.

```bash
case_id=boundary-s1-float32-float32
output_dir=$(mktemp -d)
cd "$src_dir"
OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 npu-guard run \
  --owner "baseline/kda158/$case_id" --wait 3600 --timeout 14400 \
  --receipt "$output_dir/guard.json" -- \
  python "$catalog_dir/measure_release_case.py" KDAAscFwdOp "$output_dir/evidence" --case-id "$case_id"
```

Check the finished guard receipt, both verified outputs and all repeat windows before using a measurement. This catalog supports PR-specific review of the new interface.
