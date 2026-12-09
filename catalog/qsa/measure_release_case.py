"""Run one QSAFwdOp manifest case with the official isolated Ascend baseline timer.

Supports two explicit, independent providers selected by ``--provider`` with
zero silent fallback between them:

- ``gbsa`` (provider ``cann-gbsa-tnd``): AscendC GenericBlockSparseAttention
  in TND layout via ``cann_ops_transformer`` (requires ``--gbsa-release``).
- ``torch`` (provider ``torch-eager``): on-device PyTorch eager comparator
  executing the full logical 2176-slot contract on NPU.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path

from benchmarks.ascend.guard import require_reservation

OP = "QSAFwdOp"
PROVIDER_NAMES = {
    "gbsa": "cann-gbsa-tnd",
    "torch": "torch-eager",
}


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def provenance(torch, torch_npu, binding=None) -> dict:
    roots = {
        key: os.environ[key]
        for key in (
            "ASCEND_HOME_PATH",
            "ASCEND_RUNTIME_ROOT",
            "ASCEND_TOOLKIT_HOME",
            "ASCEND_OPP_PATH",
        )
        if os.environ.get(key)
    }
    version_files = {}
    for root in {Path(value).resolve() for value in roots.values()}:
        candidates = list(root.glob("*-linux/ascend_*_install.info"))
        candidates += list(root.glob("share/info/runtime/version.info"))
        candidates += list(root.glob("share/info/ops_transformer/version.info"))
        candidates += list(root.glob("opp/version.info"))
        for path in sorted(candidates):
            version_files[str(path)] = path.read_text(errors="replace").strip()
    paths = {
        Path(columns[-1])
        for line in Path("/proc/self/maps").read_text().splitlines()
        if len(columns := line.split(maxsplit=5)) == 6 and columns[-1].startswith("/")
    }
    libs = {}
    for path in sorted(paths):
        name = path.name.lower()
        if path.is_file() and (
            "generic_block_sparse_attention" in name
            or name.startswith(("libopapi", "libcust_opapi", "libnnopbase", "libascendcl"))
        ):
            libs[str(path)] = sha256(path)
    info = dict(
        python=sys.version.split()[0],
        torch=torch.__version__,
        torch_npu=torch_npu.__version__,
        device=torch.npu.get_device_name(0),
        cann_roots=roots,
        version_files=version_files,
        loaded_binary_sha256=libs,
        custom_opp=os.environ.get("ASCEND_CUSTOM_OPP_PATH"),
    )
    if binding is not None:
        source = Path(binding.__file__).resolve()
        info["binding"] = str(source)
        info["binding_sha256"] = sha256(source)
    return info


def run(args) -> int:
    if args.provider == "gbsa" and not args.gbsa_release:
        raise ValueError("--gbsa-release is required when --provider gbsa is selected")

    require_reservation()
    import tilelang
    import torch
    import torch_npu
    from measured_correctness import measure_profile_and_verify

    import tileops
    from benchmarks.api import Implementation, cases
    from workloads.device import set_run_device

    torch.npu.set_device(0)
    props = torch.npu.get_device_properties(0)
    device = torch.npu.get_device_name(0)
    if "Ascend950" not in device or (props.cube_core_num, props.vector_core_num) != (32, 64):
        raise RuntimeError(f"Expected canonical 32 Cube / 64 Vector Ascend 950, found {device}")
    set_run_device("npu:0")

    core = args.core.resolve()
    if not Path(tileops.__file__).resolve().is_relative_to(core / "src"):
        raise RuntimeError(f"TileOPs imported outside the measured checkout: {tileops.__file__}")
    revision = subprocess.check_output(
        ["git", "-C", str(core), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != args.revision:
        raise RuntimeError(f"Expected TileOPs revision {args.revision}, found {revision}")
    if subprocess.check_output(
        ["git", "-C", str(core), "status", "--porcelain", "--untracked-files=no"],
        text=True,
    ).strip():
        raise RuntimeError("The measured TileOPs checkout has tracked changes")

    selected = [case for case in cases(OP) if case.id == args.case_id]
    if len(selected) != 1:
        raise ValueError(f"Expected one manifest case named {args.case_id!r}")
    (case,) = selected
    seed = int.from_bytes(hashlib.sha256(f"{OP}::{case.id}".encode()).digest()[:4], "little")
    torch.manual_seed(seed)

    provider_name = PROVIDER_NAMES[args.provider]
    binding = None
    ops = None
    if args.provider == "gbsa":
        import cann_ops_transformer
        from gbsa_adapter import gbsa_entry

        binding = cann_ops_transformer
        ops = getattr(cann_ops_transformer, "ops", cann_ops_transformer)
        for name in (
            "generic_block_sparse_attention_metadata",
            "generic_block_sparse_attention",
        ):
            if not callable(getattr(ops, name, None)):
                raise RuntimeError(f"GBSA binding does not expose {name}")
    else:
        from torch_adapter import torch_entry

    args.output.mkdir(parents=True, exist_ok=False)
    row = dict(
        op=OP,
        case_id=case.id,
        params=case.params,
        seed=seed,
        provider=provider_name,
        tileops_revision=revision,
        warmup=3,
        repeats=15,
        flush_bytes=1 << 30,
    )
    if args.provider == "gbsa":
        row["gbsa_release"] = args.gbsa_release

    try:
        inputs = case.inputs
        if args.provider == "gbsa":
            implementation = Implementation(run=gbsa_entry(ops, *inputs[:2]))
        else:
            implementation = Implementation(run=torch_entry())
        evidence, measurement = measure_profile_and_verify(
            case,
            implementation,
            torch,
            torch_npu,
            inputs,
            args.output / "profiles" / OP / case.id,
            mode="isolated",
        )
        if evidence["checked_outputs"] != evidence["total_outputs"] or evidence.get(
            "unchecked_reason"
        ):
            raise AssertionError(f"Incomplete output validation: {evidence}")
        if len(measurement["latency_samples_ms"]) != 15:
            raise AssertionError("Expected 15 raw profiling windows")
        row.update(status="passed", correctness=evidence, measurement=measurement)
    except Exception:
        row.update(status="failed", error=traceback.format_exc())
    finally:
        try:
            row["provenance"] = provenance(torch, torch_npu, binding=binding)
            row["provenance"].update(
                tilelang=tilelang.__version__,
                cube_cores=props.cube_core_num,
                vector_cores=props.vector_core_num,
            )
        except Exception:
            row["status"] = "failed"
            row["error"] = row.get("error", "") + traceback.format_exc()
        (args.output / f"{OP}.jsonl").write_text(json.dumps(row, default=str) + "\n")
        print(case.id, provider_name, row["status"], flush=True)
        if row["status"] != "passed":
            print(row["error"], flush=True)
        case._release()
    return int(row["status"] != "passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("op", choices=(OP,))
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--provider",
        choices=tuple(PROVIDER_NAMES),
        required=True,
        help="Explicit baseline provider to measure (no fallback between providers)",
    )
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--revision", required=True, help="Full SHA of the measured TileOPs commit")
    parser.add_argument(
        "--gbsa-release",
        default=None,
        help="Exact approved GBSA package release or source revision (required for --provider gbsa)",
    )
    raise SystemExit(run(parser.parse_args()))
