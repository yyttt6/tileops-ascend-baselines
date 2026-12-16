"""GBSA TND adapter for TileOPs QSAFwdOp.

Explicit AscendC GenericBlockSparseAttention comparator with zero fallback:
converts the 2176 logical token slots into packed 4-token block lists, builds
GBSA metadata, runs TND sparse attention, and zeros empty-selection rows inside
the timed invocation.
"""

from functools import partial

import torch

NUM_HEADS = 24
NUM_KV_HEADS = 2
HEAD_DIM = 256
BLOCK_SIZE = 4
# Up to 512 complete 4-token blocks plus 1 optional trailing partial block (S_kv % 4).
MAX_BLOCKS = 513
SOFTMAX_SCALE = 0.0625


def pack_gbsa_blocks(
    indices: torch.Tensor, total_kv: int
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Pack logical 2176-slot token indices into GBSA [2, T, 513] block ids and [2, T] counts."""
    slot_starts = indices[:, : MAX_BLOCKS * BLOCK_SIZE : BLOCK_SIZE]
    total_blocks = (total_kv + BLOCK_SIZE - 1) // BLOCK_SIZE
    valid = slot_starts >= 0
    block_ids = torch.where(
        valid,
        torch.div(slot_starts, BLOCK_SIZE, rounding_mode="floor"),
        total_blocks,
    )
    packed = block_ids.sort(dim=-1).values
    counts = valid.sum(dim=-1, dtype=torch.int32)
    slots = torch.arange(MAX_BLOCKS, device=indices.device)
    packed = torch.where(slots < counts.unsqueeze(-1), packed, -1).to(torch.int32)
    sparse_ids = packed.unsqueeze(0).expand(NUM_KV_HEADS, -1, -1).contiguous()
    sparse_counts = counts.unsqueeze(0).expand(NUM_KV_HEADS, -1).contiguous()
    return sparse_ids, sparse_counts, counts


def gbsa_entry(ops, q: torch.Tensor, k: torch.Tensor):
    """Prepare shape-only TND sequence descriptors once before timed invocations."""
    total_q = q.shape[0]
    total_kv = k.shape[0]
    common = dict(
        layout_q="TND",
        layout_kv="TND",
        mask_mode=0,
        quant_mode=0,
        softmax_precision=0,
        residual_block_mode=0,
        cu_seqlens_q=torch.tensor((0, total_q), device=q.device, dtype=torch.int64),
        cu_seqlens_kv=torch.tensor((0, total_kv), device=q.device, dtype=torch.int64),
    )
    return partial(_run, ops, total_q, total_kv, common)


def _run(
    ops,
    total_q: int,
    total_kv: int,
    common: dict,
    q: torch.Tensor,
    k: torch.Tensor,
    v: torch.Tensor,
    indices: torch.Tensor,
) -> torch.Tensor:
    """Execute end-to-end GBSA from QSAFwdOp's public logical TND inputs."""
    sparse_ids, sparse_counts, counts = pack_gbsa_blocks(indices, total_kv)
    block_shape = [1, BLOCK_SIZE]
    metadata = ops.generic_block_sparse_attention_metadata(
        sparse_ids,
        sparse_counts,
        NUM_HEADS,
        NUM_KV_HEADS,
        HEAD_DIM,
        block_shape,
        max_seqlen_q=total_q,
        max_seqlen_kv=total_kv,
        **common,
    )
    output, _ = ops.generic_block_sparse_attention(
        q,
        k,
        v,
        sparse_ids,
        sparse_counts,
        block_shape,
        metadata=metadata,
        softmax_scale=SOFTMAX_SCALE,
        return_softmax_lse=False,
        **common,
    )
    output = output.contiguous()
    # The public QSAFwdOp contract defines exact zero output for all-(-1) rows.
    output.masked_fill_(counts.eq(0).unsqueeze(-1).unsqueeze(-1), 0)
    return output
