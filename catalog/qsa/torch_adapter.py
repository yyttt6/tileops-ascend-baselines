"""Explicit on-device PyTorch eager comparator for TileOPs QSAFwdOp.

Runs the full logical 2176-slot contract (index validation/masking, chunked gather,
FP32 QK/softmax/PV, empty-row zeroing, and contiguous BF16 output) directly on
the input device with zero CPU transfers and zero fallback to/from GBSA.
"""

import torch

from workloads.attention.qsa import qsa_torch_device


def torch_entry():
    """Return the callable measured under provider ``torch-eager``."""
    return _run


def _run(
    q: torch.Tensor,
    k: torch.Tensor,
    v: torch.Tensor,
    indices: torch.Tensor,
) -> torch.Tensor:
    if q.device.type != "npu":
        raise RuntimeError(f"Expected NPU inputs for torch-eager comparator, found {q.device}")
    return qsa_torch_device(q, k, v, indices)
