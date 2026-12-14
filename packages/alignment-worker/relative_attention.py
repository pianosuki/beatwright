"""Compute w2v-BERT relative attention by gathering learned distances."""

from __future__ import annotations

import math
from types import MethodType

import torch
from transformers.models.wav2vec2_bert.modeling_wav2vec2_bert import (
    Wav2Vec2BertForCTC,
    Wav2Vec2BertSelfAttention,
)


def _forward(
    self: Wav2Vec2BertSelfAttention,
    hidden_states: torch.Tensor,
    attention_mask: torch.Tensor | None = None,
    relative_position_embeddings: torch.Tensor | None = None,
    output_attentions: bool = False,
    **kwargs: object,
) -> tuple[torch.Tensor, torch.Tensor]:
    batch, length, width = hidden_states.shape

    def project(layer: torch.nn.Module) -> torch.Tensor:
        return (
            layer(hidden_states).view(batch, length, self.num_heads, self.head_size).transpose(1, 2)
        )

    q, k, v = map(project, (self.linear_q, self.linear_k, self.linear_v))
    indices = torch.arange(length)
    span = self.left_max_position_embeddings
    offsets = (
        (indices[None, :] - indices[:, None])
        .clamp_(-span, self.right_max_position_embeddings)
        .add_(span)
    )
    relative = q @ self.distance_embedding.weight.T
    logits = q @ k.transpose(-1, -2)
    logits.add_(relative.gather(-1, offsets.expand_as(logits))).mul_(1 / math.sqrt(self.head_size))
    if attention_mask is not None:
        logits += attention_mask
    attention = logits.softmax(-1)
    return self.linear_out((attention @ v).transpose(1, 2).reshape(batch, length, width)), attention


def patch(model: Wav2Vec2BertForCTC) -> None:
    """Replace attention on the loaded model instance."""
    for layer in model.modules():
        if hasattr(layer, "distance_embedding") and hasattr(layer, "linear_q"):
            layer.forward = MethodType(_forward, layer)
