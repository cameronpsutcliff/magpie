"""Tests for the intraday breaking feed (`magpie/breaking.py` and `breaking.schema.json`)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from magpie import breaking, schema
from magpie.items import Item
from magpie.util import write_json

_FIXED_NOW = dt.datetime(2026, 12, 4, 18, 0, tzinfo=dt.timezone.utc)
_LATER = dt.datetime(2026, 12, 4, 21, 0, tzinfo=dt.timezone.utc)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BreakingFeedTests(unittest.TestCase):
    def test_schema_accepts_valid_and_rejects_invalid(self) -> None:
        valid = {
            "schema_version": "magpie.breaking/1",
            "generated_at": "2026-12-04T18:00:00Z",
            "window_hours": 24,
            "items": [
                {
                    "id": "ghsa:GHSA-6355-R8VW-9P69",
                    "published_at": "2026-12-04T17:00:00Z",
                    "category": "security_cve",
                    "severity": "critical",
                    "title": "GHSA-6355-R8VW-9P69: npm malware targeting Claude Code SessionStart",
                    "summary": "Typosquatted npm packages drop an ELF via SessionStart hooks.",
                    "components": ["claude-code", "npm"],
                    "jurisdiction_scopes": [],
                    "affected_vendors_or_models": ["Anthropic"],
                    "source_url": "https://github.com/advisories/GHSA-6355-R8VW-9P69",
                }
            ],
        }
        self.assertEqual(schema.problems(valid, "breaking.schema.json"), [])

        bad = json.loads(json.dumps(valid))
        bad["items"][0]["category"] = "blog_post"
        self.assertTrue(schema.problems(bad, "breaking.schema.json"))

        bad2 = json.loads(json.dumps(valid))
        bad2["items"][0]["severity"] = "low"
        self.assertTrue(schema.problems(bad2, "breaking.schema.json"))

    def test_noop_sweep_preserves_generated_at_and_file_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir, inbox_dir, cfg = root / "data", root / "inbox", root / "sources.json"
            data_dir.mkdir()
            inbox_dir.mkdir()
            write_json(cfg, {"feeds": [], "policy_feeds": []})

            write_json(
                inbox_dir / "2026-12-04T17-00.json",
                {
                    "ran_at": "2026-12-04T17:00:00Z",
                    "items": [
                        {
                            "title": "PreTrainBench leaderboard benchmarks base models",
                            "url": "https://x.com/example/status/1",
                            "summary": "Interesting eval benchmark results.",
                            "kind": "eval",
                            "posted_at": "2026-12-04T16:30:00Z",
                        }
                    ],
                    "security_forwarded": [],
                },
            )

            changed1, count1 = breaking.run(
                skip_network=True, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=_FIXED_NOW
            )
            self.assertTrue(changed1)
            self.assertEqual(count1, 0)

            out_path = data_dir / "breaking.json"
            first_bytes = _sha256(out_path)
            first_doc = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(first_doc["generated_at"], "2026-12-04T18:00:00Z")

            changed2, count2 = breaking.run(
                skip_network=True, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=_LATER
            )
            self.assertFalse(changed2)
            self.assertEqual(count2, 0)
            self.assertEqual(_sha256(out_path), first_bytes)
            second_doc = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(second_doc["generated_at"], "2026-12-04T18:00:00Z")

    def test_low_signal_items_never_trigger_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir, inbox_dir, cfg = root / "data", root / "inbox", root / "sources.json"
            data_dir.mkdir()
            inbox_dir.mkdir()
            write_json(
                cfg,
                {
                    "feeds": [
                        {
                            "id": "gemini-api-changelog",
                            "kind": "changelog",
                            "url": "https://ai.google.dev/gemini-api/docs/changelog",
                            "parser": "gemini_changelog",
                            "vendor": "Google",
                            "product": "Gemini API",
                            "window_hours": 24,
                        }
                    ],
                    "policy_feeds": [],
                },
            )
            breaking.run(skip_network=True, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=_FIXED_NOW)
            out_path = data_dir / "breaking.json"
            baseline_sha = _sha256(out_path)

            low_sec = Item(
                source_id="osv",
                source_kind="security",
                source_name="OSV.dev",
                url="https://osv.dev/vulnerability/GHSA-1111-2222-3333",
                title="Moderate issue in helper lib",
                summary="Medium severity issue.",
                published_at="2026-12-04T17:30:00Z",
                extra={"source_severity": "medium", "ids": ["GHSA-1111-2222-3333"]},
            )
            low_changelog = Item(
                source_id="gemini-api-changelog",
                source_kind="changelog",
                source_name="Gemini API changelog",
                url="https://ai.google.dev/gemini-api/docs/changelog#new-ui",
                title="Added dashboard filter pill in playground",
                summary="New UI sorting options.",
                published_at="2026-12-04T17:00:00Z",
            )
            non_binding_policy = Item(
                source_id="federal-register",
                source_kind="policy",
                source_name="Federal Register",
                url="https://www.federalregister.gov/d/2026-99999",
                title="Request for comment on draft AI evaluation guidelines",
                summary="Public consultation open for 60 days.",
                published_at="2026-12-04T12:00:00Z",
                extra={"jurisdiction": "US", "action": "Notice of public comment"},
            )

            with (
                patch.object(breaking.security, "kev", return_value=[]),
                patch.object(breaking.security, "osv", return_value=[low_sec]),
                patch.object(breaking.security, "threats_inbox", return_value=[]),
                patch.object(breaking.feeds, "collect_feed", return_value=[low_changelog]),
                patch.object(breaking.policy, "federal_register", return_value=[non_binding_policy]),
                patch.object(breaking.policy, "constraints_inbox", return_value=[]),
            ):
                changed, count = breaking.run(
                    skip_network=False, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=_LATER
                )

            self.assertFalse(changed)
            self.assertEqual(count, 0)
            self.assertEqual(_sha256(out_path), baseline_sha)

    def test_high_impact_items_dedupe_and_prune_on_morning_edition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir, inbox_dir, cfg = root / "data", root / "inbox", root / "sources.json"
            data_dir.mkdir()
            inbox_dir.mkdir()
            write_json(
                cfg,
                {
                    "feeds": [
                        {
                            "id": "openai-api-changelog",
                            "kind": "changelog",
                            "url": "https://developers.openai.com/api/docs/changelog/",
                            "parser": "openai_changelog",
                            "vendor": "OpenAI",
                            "product": "OpenAI API",
                            "window_hours": 24,
                        },
                        {
                            "id": "gemini-api-changelog",
                            "kind": "changelog",
                            "url": "https://ai.google.dev/gemini-api/docs/changelog",
                            "parser": "gemini_changelog",
                            "vendor": "Google",
                            "product": "Gemini API",
                            "window_hours": 24,
                        },
                    ],
                    "policy_feeds": [],
                },
            )

            # X sweep injects a critical GHSA supply-chain notice
            write_json(
                inbox_dir / "2026-12-04T17-30.json",
                {
                    "ran_at": "2026-12-04T17:30:00Z",
                    "items": [],
                    "security_forwarded": [
                        {
                            "url": "https://github.com/advisories/GHSA-6355-r8vw-9p69",
                            "matched": "Claude Code (stack.json) supply chain malware via npm preinstall hook (OSV MAL-2026-3650).",
                        }
                    ],
                },
            )

            # Duplicate critical OSV advisory + pricing/caching + contract EOL + binding rule
            osv_dup = Item(
                source_id="osv",
                source_kind="security",
                source_name="OSV.dev",
                url="https://osv.dev/vulnerability/GHSA-6355-R8VW-9P69",
                title="GHSA-6355-R8VW-9P69 malicious npm package",
                summary="Critical malware package.",
                published_at="2026-12-04T17:45:00Z",
                extra={
                    "source_severity": "critical",
                    "category": "supply-chain",
                    "ids": ["GHSA-6355-R8VW-9P69"],
                    "affects": [{"name": "ms-graph-types"}],
                },
            )
            pricing_item = Item(
                source_id="gemini-api-changelog",
                source_kind="changelog",
                source_name="Gemini API changelog",
                url="https://ai.google.dev/gemini-api/docs/changelog#12-04-2026",
                title="Durable implicit caching (SSD) for Gemini 4 models",
                summary="Implicit caching prefix storage up to 12 hours.",
                published_at="2026-12-04T12:00:00Z",
            )
            eol_item = Item(
                source_id="openai-api-changelog",
                source_kind="changelog",
                source_name="OpenAI API changelog",
                url="https://developers.openai.com/api/docs/changelog#eol-legacy",
                title="Deprecation: gpt-legacy end of life on API",
                summary="Endpoint is no longer served after today.",
                published_at="2026-12-04T14:00:00Z",
            )
            binding_rule = Item(
                source_id="federal-register",
                source_kind="policy",
                source_name="Federal Register",
                url="https://www.federalregister.gov/d/2026-88888",
                title="BIS Final Rule: Export Controls on Frontier Weight Checkpoints",
                summary="Mandatory licensing restrictions effective immediately.",
                published_at="2026-12-04T12:00:00Z",
                extra={"jurisdiction": "US", "issuer": "Bureau of Industry and Security", "action": "Final rule"},
            )

            def fake_collect_feed(src: dict) -> list[Item]:
                if src["id"] == "openai-api-changelog":
                    return [eol_item]
                return [pricing_item]

            with (
                patch.object(breaking.security, "kev", return_value=[]),
                patch.object(breaking.security, "osv", return_value=[osv_dup]),
                patch.object(breaking.security, "threats_inbox", return_value=[]),
                patch.object(breaking.feeds, "collect_feed", side_effect=fake_collect_feed),
                patch.object(breaking.policy, "federal_register", return_value=[binding_rule]),
                patch.object(breaking.policy, "constraints_inbox", return_value=[]),
            ):
                changed, count = breaking.run(
                    skip_network=False, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=_FIXED_NOW
                )

            self.assertTrue(changed)
            # 4 distinct items: GHSA deduped across X sweep + OSV, plus EOL, pricing/caching, binding rule
            self.assertEqual(count, 4)
            doc = json.loads((data_dir / "breaking.json").read_text(encoding="utf-8"))
            self.assertEqual(schema.problems(doc, "breaking.schema.json"), [])
            ids = [x["id"] for x in doc["items"]]
            self.assertIn("ghsa:GHSA-6355-R8VW-9P69", ids)
            cats = {x["category"] for x in doc["items"]}
            self.assertEqual(cats, {"security_cve", "pricing_caching", "api_contract", "regulatory_exclusion"})

            # Simulate next morning edition rolling in the GHSA threat + BIS final rule
            day = {
                "date": "2026-12-05",
                "threats": [
                    {
                        "id": "threat-1",
                        "title": "npm malware",
                        "doc": "https://github.com/advisories/GHSA-6355-r8vw-9p69",
                        "ids": ["GHSA-6355-R8VW-9P69"],
                    }
                ],
                "constraints": {
                    "items": [
                        {
                            "title": "BIS Final Rule",
                            "url": "https://www.federalregister.gov/d/2026-88888",
                        }
                    ]
                },
                "events": [],
            }
            pruned_changed = breaking.prune_for_edition(day, data_dir, window_hours=24, now=_LATER)
            self.assertTrue(pruned_changed)
            after = json.loads((data_dir / "breaking.json").read_text(encoding="utf-8"))
            self.assertEqual(len(after["items"]), 2)
            self.assertNotIn("ghsa:GHSA-6355-R8VW-9P69", [x["id"] for x in after["items"]])
            self.assertEqual(schema.problems(after, "breaking.schema.json"), [])

            # Calling prune again with same day is a byte-identical no-op
            sha_before = _sha256(data_dir / "breaking.json")
            self.assertFalse(breaking.prune_for_edition(day, data_dir, window_hours=24, now=_LATER))
            self.assertEqual(_sha256(data_dir / "breaking.json"), sha_before)


if __name__ == "__main__":
    unittest.main()
