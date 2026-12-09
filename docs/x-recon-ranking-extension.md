# Magpie Scout (`x-recon`) Optional Ranking Hints Extension

Magpie's `#rankings` pipeline (`magpie/rankings.py`) already parses existing `inbox/x/*.json` sweep items directly (`title`, `summary`, `links`, `metrics`, `doubt`, `reception`, `vendor`, `evidence`).

To give newly launched open-weight or multimodal models immediate hardware-floor and modality accuracy before Artificial Analysis publishes an evaluation row, Grokbot's **Magpie Scout** can optionally emit a `ranking_hints` object on any `kind: "model"` item in `inbox/x/<timestamp>.json`.

## Proposed Optional Schema

```json
{
  "title": "Qwen4 35B A3B open weights released",
  "kind": "model",
  "ranking_hints": {
    "model_family": "qwen4-35b-a3b",
    "modalities": ["reasoning_chat", "coding_agents", "vision", "edge_local"],
    "params_b": 35,
    "active_params_b": 3,
    "min_ram_gb": 32,
    "open_weights": true,
    "license": "Apache-2.0",
    "sentiment_score": 0.85
  }
}
```

## Field Definitions

- `model_family` (`string | null`): Canonical kebab-case family slug so posts about LoRAs, GGUF quants, or EXL3 checkpoints link back to the parent family instead of spawning duplicate cards.
- `modalities` (`string[]`): Zero or more of `reasoning_chat`, `coding_agents`, `vision`, `image_gen`, `audio_voice`, `video_gen`, `embeddings_rag`, `edge_local`.
- `params_b` (`number | null`): Total parameter count in billions (governs memory floor).
- `active_params_b` (`number | null`): Active parameters per token for MoE models (governs tok/s decode estimate).
- `min_ram_gb` (`number | null`): Explicit minimum RAM/VRAM floor reported in the release notes or community verification.
- `open_weights` (`boolean | null`): Whether downloadable weights exist.
- `license` (`string | null`): SPDX or stated weight license (`Apache-2.0`, `MIT`, `Gemma Terms`, `Non-Commercial`).
- `sentiment_score` (`number | null`): Normalized `-1.0` to `1.0` community reception summary across verified replies.

All fields are strictly optional. Sweeps without `ranking_hints` continue to parse identically.
