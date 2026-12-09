"""Unit tests for deterministic S-A-B-C-D-F model rankings, canonical deduplication, filters, and fleet advisor."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from magpie import publish as P
from magpie import rankings as R
from magpie import schema as S


ROOT = Path(__file__).resolve().parent.parent


class TestRankingsDeterministic(unittest.TestCase):
    def test_tier_assignment_boundaries(self) -> None:
        self.assertEqual(R.assign_tier(100.0), "S")
        self.assertEqual(R.assign_tier(86.0), "S")
        self.assertEqual(R.assign_tier(85.9), "A")
        self.assertEqual(R.assign_tier(74.0), "A")
        self.assertEqual(R.assign_tier(73.9), "B")
        self.assertEqual(R.assign_tier(62.0), "B")
        self.assertEqual(R.assign_tier(61.9), "C")
        self.assertEqual(R.assign_tier(50.0), "C")
        self.assertEqual(R.assign_tier(49.9), "D")
        self.assertEqual(R.assign_tier(36.0), "D")
        self.assertEqual(R.assign_tier(35.9), "F")
        self.assertEqual(R.assign_tier(0.0), "F")
        # Debunked/withdrawn doubt level 3 forces F regardless of benchmark score.
        self.assertEqual(R.assign_tier(95.0, doubt_level=3), "F")
        self.assertEqual(R.assign_tier(88.0, doubt_level=2), "S")

    def test_canonical_deduplication_and_quant_rejection(self) -> None:
        self.assertTrue(R.is_quant_or_finetune("unsloth/Qwen4-35B-A3B-GGUF"))
        self.assertTrue(R.is_quant_or_finetune("Qwen/Qwen4-35B-A3B-FP8"))
        self.assertTrue(R.is_quant_or_finetune("orcarouter/Qwen4-35B-A3B-abliterated-GGUF"))
        self.assertTrue(R.is_quant_or_finetune("OBLITERATUS/Qwen4-35B-A3B-OBLITERATED"))
        self.assertFalse(R.is_quant_or_finetune("qwen4-35b-a3b"))
        self.assertFalse(R.is_quant_or_finetune("claude-fable-5-2"))

        aliases = {"claude fable 5.2": "claude-fable-5-2"}
        self.assertEqual(R.canonical_family_id("claude-fable-5-2", "", aliases), "claude-fable-5-2")
        self.assertEqual(R.canonical_family_id("claude-fable-5-2-xhigh", "", aliases), "claude-fable-5-2")
        self.assertEqual(R.canonical_family_id("claude-fable-5-2-high", "", aliases), "claude-fable-5-2")
        self.assertEqual(R.canonical_family_id("claude-fable-5-2-medium", "", aliases), "claude-fable-5-2")
        self.assertEqual(R.canonical_family_id("deepseek-v4-1-flash-1017", "", aliases), "deepseek-v4-1-flash")

        aa_models = {
            "claude-fable-5-2": {
                "slug": "claude-fable-5-2",
                "name": "Claude Fable 5.2 (Max)",
                "release_date": "2026-11-09",
                "model_creator": {"name": "Anthropic"},
                "evaluations": {"artificial_analysis_intelligence_index": 65},
            },
            "claude-fable-5-2-high": {
                "slug": "claude-fable-5-2-high",
                "name": "Claude Fable 5.2 (High)",
                "release_date": "2026-11-09",
                "model_creator": {"name": "Anthropic"},
                "evaluations": {"artificial_analysis_intelligence_index": 62},
            },
            "unsloth-qwen4-35b-a3b-gguf": {
                "slug": "unsloth/Qwen4-35B-A3B-GGUF",
                "name": "unsloth/Qwen4-35B-A3B-GGUF",
                "release_date": "2026-12-04",
                "model_creator": {"name": "Unsloth"},
                "evaluations": {"artificial_analysis_intelligence_index": 24},
            },
        }
        cfg = {
            "aa_family_overrides": {
                "claude-fable-5-2": {"name": "Claude Fable 5.2", "creator": "Anthropic", "categories": ["reasoning_chat"]}
            }
        }
        selected = R._select_aa_families(aa_models, cfg, aliases)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["id"], "claude-fable-5-2")
        self.assertEqual(selected[0]["collapsed_variants"], 2)
        self.assertEqual(selected[0]["row"]["evaluations"]["artificial_analysis_intelligence_index"], 65)

    def test_hardware_floor_mapping(self) -> None:
        self.assertEqual(R.hardware_floor(False)["badge"], "API / Cloud Only")
        self.assertEqual(R.hardware_floor(True, params_b=0.02, vram_gb=0.4, accelerators=["hailo-10h"])["badge"], "Min: 8 GB / NPU")
        self.assertEqual(R.hardware_floor(True, params_b=3.0)["badge"], "Min: 8 GB Edge")
        self.assertEqual(R.hardware_floor(True, params_b=12.0)["badge"], "Min: 16 GB MacBook Air")
        # MoE total params (35B) determine the RAM floor, not active params (3B).
        self.assertEqual(R.hardware_floor(True, params_b=35.0)["badge"], "Min: 32 GB Mac / GPU")
        self.assertEqual(R.hardware_floor(True, params_b=70.0)["badge"], "Min: 64 GB Mac / Pro")
        self.assertEqual(R.hardware_floor(True, params_b=123.0)["badge"], "Min: 128 GB Studio / Workstation")
        self.assertEqual(R.hardware_floor(True, params_b=230.0)["badge"], "Min: 256 GB Ultra / Studio")
        self.assertEqual(R.hardware_floor(True, params_b=550.0)["badge"], "Min: 512 GB+ Multi-GPU")

    def test_filter_predicates(self) -> None:
        sample = [
            {
                "id": "frontier-paid",
                "name": "Frontier Paid",
                "creator": "Lab A",
                "local_capable": False,
                "open_weights": False,
                "free_tier": False,
                "license": "Proprietary API",
                "categories": ["reasoning_chat", "coding_agents"],
                "hardware": {"badge": "API / Cloud Only"},
            },
            {
                "id": "frontier-free",
                "name": "Frontier Free",
                "creator": "Lab B",
                "local_capable": False,
                "open_weights": False,
                "free_tier": True,
                "license": "Proprietary API",
                "categories": ["reasoning_chat"],
                "hardware": {"badge": "API / Cloud Only"},
            },
            {
                "id": "local-edge",
                "name": "Local Edge",
                "creator": "Lab C",
                "local_capable": True,
                "open_weights": True,
                "free_tier": True,
                "license": "Apache-2.0",
                "categories": ["edge_local", "vision"],
                "hardware": {"badge": "Min: 8 GB Edge"},
            },
        ]
        self.assertEqual(len(R.filter_models(sample, deployment="all")), 3)
        self.assertEqual([m["id"] for m in R.filter_models(sample, deployment="local")], ["local-edge"])
        self.assertEqual(
            [m["id"] for m in R.filter_models(sample, deployment="frontier_api")],
            ["frontier-paid", "frontier-free"],
        )
        self.assertEqual(
            [m["id"] for m in R.filter_models(sample, deployment="free")],
            ["frontier-free", "local-edge"],
        )
        self.assertEqual([m["id"] for m in R.filter_models(sample, weights="open")], ["local-edge"])
        self.assertEqual(
            [m["id"] for m in R.filter_models(sample, weights="proprietary")],
            ["frontier-paid", "frontier-free"],
        )
        self.assertEqual([m["id"] for m in R.filter_models(sample, category="coding_agents")], ["frontier-paid"])
        self.assertEqual([m["id"] for m in R.filter_models(sample, category="vision")], ["local-edge"])
        self.assertEqual([m["id"] for m in R.filter_models(sample, query="apache-2.0")], ["local-edge"])

    def test_x_sweep_ingestion_and_ranking_hints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            xdir = Path(td)
            sweep = {
                "ran_at": "2026-12-09T15:25:00Z",
                "items": [
                    {
                        "title": "Qwen4 35B A3B benchmarked",
                        "summary": "Strong local coding speed",
                        "url": "https://x.com/example/status/1",
                        "handle": "@builder",
                        "vendor": "Qwen",
                        "kind": "model",
                        "evidence": "measured",
                        "links": ["https://huggingface.co/Qwen/Qwen4-35B-A3B"],
                        "posted_at": "2026-12-09T14:00:00Z",
                        "metrics": {"likes": 900, "reposts": 120},
                        "doubt": {"level": 0, "community_note": None, "pushback": None},
                        "reception": {"sentiment": "positive", "summary": "Fast on 32 GB Macs."},
                        "ranking_hints": {
                            "model_family": "qwen4-35b-a3b",
                            "modalities": ["reasoning_chat", "coding_agents"],
                            "params_b": 35,
                            "active_params_b": 3,
                            "min_ram_gb": 32,
                            "open_weights": True,
                            "license": "Apache-2.0",
                            "sentiment_score": 0.9,
                        },
                    },
                    {
                        "title": "Suspicious benchmark claim",
                        "summary": "Flagged for benchmark contamination",
                        "url": "https://x.com/example/status/2",
                        "handle": "@hype",
                        "kind": "model",
                        "posted_at": "2026-12-09T14:30:00Z",
                        "doubt": {"level": 1, "community_note": "Trained on test set"},
                        "ranking_hints": {"model_family": "bad-model"},
                    },
                ],
            }
            (xdir / "2026-12-09T15-25.json").write_text(json.dumps(sweep))
            sigs = R.parse_x_signals(xdir, days=30, as_of="2026-12-09")
            self.assertEqual(len(sigs), 2)
            self.assertEqual(sigs[0]["ranking_hints"]["model_family"], "qwen4-35b-a3b")
            self.assertEqual(sigs[0]["sentiment"], "positive")
            # Community note bumps doubt_level to at least 2.
            self.assertEqual(sigs[1]["doubt_level"], 2)

    def test_fleet_upgrade_advisor_four_nodes(self) -> None:
        hw_cfg = json.loads((ROOT / "config/hardware.json").read_text())
        models = [
            {
                "id": "nanbeige4-3-3b",
                "name": "Nanbeige4.3 3B",
                "tier": "A",
                "overall_score": 76.0,
                "categories": ["edge_local", "reasoning_chat"],
                "category_scores": {"edge_local": 76.0, "reasoning_chat": 76.0},
                "category_tiers": {"edge_local": "A", "reasoning_chat": "A"},
                "local_capable": True,
                "params_b": 3.0,
                "active_params_b": 3.0,
                "accelerators": ["metal", "cuda", "cpu"],
                "hardware": {"estimated_gb": 2.4},
            },
            {
                "id": "qwen4-35b-a3b",
                "name": "Qwen4 35B A3B",
                "tier": "D",
                "overall_score": 45.2,
                "categories": ["reasoning_chat", "coding_agents", "edge_local"],
                "category_scores": {"reasoning_chat": 45.2, "coding_agents": 48.3, "edge_local": 80.9},
                "category_tiers": {"reasoning_chat": "D", "coding_agents": "D", "edge_local": "A"},
                "local_capable": True,
                "params_b": 35.0,
                "active_params_b": 3.0,
                "accelerators": ["cuda", "metal", "cpu"],
                "hardware": {"estimated_gb": 22.1},
            },
            {
                "id": "nemotron-3-5-lightning",
                "name": "Nemotron 3.5 Lightning",
                "tier": "F",
                "overall_score": 19.6,
                "categories": ["reasoning_chat", "coding_agents", "edge_local"],
                "category_scores": {"reasoning_chat": 19.6, "coding_agents": 28.4, "edge_local": 46.6},
                "category_tiers": {"reasoning_chat": "F", "coding_agents": "F", "edge_local": "D"},
                "local_capable": True,
                "params_b": 30.0,
                "active_params_b": 3.0,
                "accelerators": ["cuda", "metal", "cpu"],
                "hardware": {"estimated_gb": 19.0},
            },
            {
                "id": "lfm3-1-7b",
                "name": "Liquid LFM3 1.7B",
                "tier": "D",
                "overall_score": 48.9,
                "categories": ["edge_local"],
                "category_scores": {"edge_local": 48.9},
                "category_tiers": {"edge_local": "D"},
                "local_capable": True,
                "params_b": 1.7,
                "active_params_b": 1.7,
                "accelerators": ["cpu", "metal", "cuda"],
                "hardware": {"estimated_gb": 1.1},
            },
            {
                "id": "deepseek-v4-1-flash",
                "name": "DeepSeek V4.1 Flash",
                "tier": "C",
                "overall_score": 55.0,
                "categories": ["reasoning_chat", "coding_agents"],
                "category_scores": {"reasoning_chat": 55.0, "coding_agents": 57.0},
                "category_tiers": {"reasoning_chat": "C", "coding_agents": "C"},
                "local_capable": True,
                "params_b": 230.0,
                "active_params_b": 21.0,
                "accelerators": ["cuda", "metal"],
                "hardware": {"estimated_gb": 145.5},
            },
        ]
        advice = R.evaluate_fleet(models, hw_cfg)
        self.assertEqual([n["id"] for n in advice], ["pi5-hailo-10h", "mac-mini-32gb", "dgx-spark-128gb", "mac-studio-256gb"])
        by_id = {n["id"]: n for n in advice}
        # Strict RAM envelope enforcement: 22.1 GB and 145.5 GB never appear on Pi 5 (6 GB) or Mac Mini (10 GB).
        for small_id in ("pi5-hailo-10h", "mac-mini-32gb"):
            for up in by_id[small_id]["upgrades"]:
                self.assertLessEqual(up["estimated_gb"], by_id[small_id]["usable_memory_gb"])
        # DGX Spark (96 GB) sees Qwen4 35B A3B as test_alongside pinned Nemotron 3.5 Lightning (and never 145.5 GB DeepSeek).
        spark_ups = {u["model_id"]: u for u in by_id["dgx-spark-128gb"]["upgrades"]}
        self.assertIn("qwen4-35b-a3b", spark_ups)
        self.assertEqual(spark_ups["qwen4-35b-a3b"]["posture"], "test_alongside")
        self.assertEqual(spark_ups["qwen4-35b-a3b"]["action"], "test")
        self.assertNotIn("deepseek-v4-1-flash", spark_ups)
        # Pi 5 sees Nanbeige4.3 3B as an unpinned swap over Liquid LFM3 1.7B.
        pi_ups = {u["model_id"]: u for u in by_id["pi5-hailo-10h"]["upgrades"]}
        self.assertEqual(pi_ups["nanbeige4-3-3b"]["posture"], "swap")
        self.assertEqual(pi_ups["nanbeige4-3-3b"]["action"], "swap")
        # Mac Studio (200 GB usable) sees DeepSeek V4.1 Flash as unlock.
        studio_ups = {u["model_id"]: u for u in by_id["mac-studio-256gb"]["upgrades"]}
        self.assertIn("deepseek-v4-1-flash", studio_ups)
        self.assertEqual(studio_ups["deepseek-v4-1-flash"]["posture"], "unlock")
        self.assertEqual(studio_ups["deepseek-v4-1-flash"]["action"], "add")
        # Cloud models never appear in fleet upgrades.
        for node in advice:
            for up in node["upgrades"]:
                self.assertIn(up["posture"], ("unlock", "test_alongside", "swap"))

    def test_published_rankings_schema_scrub_and_no_emdash(self) -> None:
        rankings_path = ROOT / "data/v1/rankings.json"
        self.assertTrue(rankings_path.exists(), "Run `python3 -m magpie rankings` to generate data/v1/rankings.json")
        raw = rankings_path.read_text(encoding="utf-8")
        self.assertNotIn("\u2014", raw)
        payload = json.loads(raw)
        P.scrub(payload)
        self.assertEqual(S.problems(payload, "rankings.schema.json"), [])
        self.assertEqual(len(payload["fleet_advisor"]), 4)
        self.assertGreaterEqual(len(payload["models"]), 40)


if __name__ == "__main__":
    unittest.main()
