"""DigitalOcean model-list transform.

The ``GET /v1/models`` catalogue mixes chat models with embeddings, rerank,
image, TTS and video models and carries no capability type, so the chat
picker would offer models that cannot serve ``/chat/completions``.  The ids
below were observed in the live catalogue on 2026-12-20 and are excluded;
everything else passes through unchanged.  New non-chat models DigitalOcean
adds later will slip through until this list is updated.
"""

from __future__ import annotations

from typing import Any

#: Ids observed in the live catalogue (2026-12-20) that are not chat models.
NON_CHAT_IDS = frozenset(
    {
        # embeddings
        "all-mini-lm-l6-v2",
        "bge-m3",
        "e5-large-v2",
        "gte-large-en-v1.5",
        "multi-qa-mpnet-base-dot-v1",
        "qwen3-embedding-0.6b",
        # rerank
        "bge-reranker-v2-m3",
        # image
        "openai-gpt-image-2",
        "stable-diffusion-3.5-large",
        # text to speech
        "qwen3-tts-voicedesign",
        # video
        "wan2-2-t2v-a14b",
    }
)


def model_list_transform(
    entries: list[dict[str, Any]],
) -> tuple[list[str], dict[str, str]]:
    """Drop the known non-chat ids; ids pass through unchanged."""
    ids = []
    for entry in entries:
        model_id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(model_id, str) and model_id and model_id not in NON_CHAT_IDS:
            ids.append(model_id)
    return ids, {}
