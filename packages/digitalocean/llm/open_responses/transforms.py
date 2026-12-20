"""Model-list transform for the DigitalOcean Responses lane.

``POST /v1/responses`` answers the same chat-capable models as
``/v1/chat/completions`` (verified live 2026-12-20 on mistral-3-14B,
deepseek-v4.1-flash, openai-gpt-oss-120b, glm-5.3-flash, kimi-k2.6,
qwen3.8-max, minimax-m3.1-flash and nemotron-3.5-super-vl; a tier-gated model
answers 403).  The catalogue carries no capability type, so the ids that are
not chat models are excluded here; everything else passes through unchanged.
New non-chat models DigitalOcean adds later will slip through until this
list is updated.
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
