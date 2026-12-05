"""Tests for deterministic SDLC stage tagging, Radar breaking join, and parser-drift canary."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from magpie import breaking, canary, radar, schema, sdlc
from magpie.util import write_json


class SdlcTests(unittest.TestCase):
    def test_classify_stages_canonical_order_and_cap(self) -> None:
        stages = sdlc.classify_stages(
            "Architecture RFC and SDK mutation testing with CI/CD Docker rollout and CVE-2026-1234",
            "Includes compliance audit policy.",
            topics=["coding", "evals", "infra"],
            kind="constraint",
        )
        self.assertEqual(len(stages), sdlc.MAX_STAGES)
        self.assertEqual(stages, ["spec", "build", "test"])

        gov = sdlc.classify_stages("BIS Final Rule prohibiting frontier weights", kind="constraint")
        self.assertIn("govern", gov)

        ops = sdlc.classify_stages("Latency monitoring and serving throughput telemetry", topics=["infra"])
        self.assertIn("operate", ops)

    def test_annotate_day_validates_against_day_schema(self) -> None:
        day = {
            "schema": "magpie.day/1",
            "date": "2026-12-04",
            "generated_at": "2026-12-04T12:00:00Z",
            "run": {"where": "test", "editor": None, "enriched": 0, "seconds": 1.0},
            "edition": {"headline": "Test"},
            "coverage": {"events": 1, "items": 1, "sources_ok": 1, "sources_total": 1},
            "top": ["abc123def456"],
            "events": [
                {
                    "id": "abc123def456",
                    "key": "gh:example/agent-test",
                    "kind": "repo",
                    "title": "Mutation testing harness and code review linter",
                    "summary": "Runs PR review checks and sandboxed tests.",
                    "url": "https://github.com/example/agent-test",
                    "topics": ["coding", "evals"],
                    "evidence": "reported",
                    "signal": 60,
                    "impact": 3,
                    "sources": [{"name": "GitHub", "url": "https://github.com/example/agent-test", "title": "Repo"}],
                    "mentions": [],
                }
            ],
            "topics": {"coding": "Coding tools", "evals": "Evals"},
        }
        count = sdlc.annotate_day(day)
        self.assertEqual(count, 1)
        self.assertEqual(day["events"][0]["sdlc_stages"], ["build", "test", "review"])
        self.assertEqual(schema.problems(day, "day.schema.json"), [])


class BreakingRadarJoinTests(unittest.TestCase):
    def test_breaking_attaches_sdlc_and_radar_refs_and_preserves_etag(self) -> None:
        fixed_now = dt.datetime(2026, 12, 4, 18, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir, inbox_dir, cfg = root / "data", root / "inbox", root / "sources.json"
            data_dir.mkdir()
            inbox_dir.mkdir()
            write_json(cfg, {"feeds": [], "policy_feeds": []})
            write_json(
                data_dir / "radar.json",
                {
                    "schema": "magpie.radar/1",
                    "source": "thoughtworks-tech-radar",
                    "volume": 35,
                    "published": "2026-11",
                    "url": radar.BASE_URL,
                    "pdf_url": None,
                    "fetched_at": "2026-12-04T12:00:00Z",
                    "summary": {"blips": 1, "by_ring": {"Adopt": 1}, "by_quadrant": {"tools": 1}},
                    "blips": [
                        {
                            "id": "202604001",
                            "name": "OpenCode",
                            "slug": "opencode",
                            "quadrant": "tools",
                            "ring": "Adopt",
                            "movement": "c",
                            "status": "c",
                            "is_new": False,
                            "url": "https://www.thoughtworks.com/radar/tools/summary/opencode",
                        }
                    ],
                },
            )
            write_json(
                inbox_dir / "2026-12-04T17-00.json",
                {
                    "ran_at": "2026-12-04T17:00:00Z",
                    "items": [],
                    "security_forwarded": [
                        {
                            "url": "https://x.com/security/status/1",
                            "matched": "CVE-2026-99999: remote code execution in OpenCode MCP OAuth flow.",
                        }
                    ],
                },
            )

            changed1, count1 = breaking.run(
                skip_network=True, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=fixed_now
            )
            self.assertTrue(changed1)
            self.assertEqual(count1, 1)
            doc = json.loads((data_dir / "breaking.json").read_text(encoding="utf-8"))
            self.assertEqual(schema.problems(doc, "breaking.schema.json"), [])
            item = doc["items"][0]
            self.assertIn("operate", item["sdlc_stages"])
            self.assertEqual([r["ring"] for r in item["radar_refs"]], ["Adopt"])

            sha_before = hashlib.sha256((data_dir / "breaking.json").read_bytes()).hexdigest()
            changed2, _ = breaking.run(
                skip_network=True, data_dir=data_dir, inbox_dir=inbox_dir, sources_path=cfg, now=fixed_now + dt.timedelta(hours=1)
            )
            self.assertFalse(changed2)
            self.assertEqual(hashlib.sha256((data_dir / "breaking.json").read_bytes()).hexdigest(), sha_before)


class CanaryTests(unittest.TestCase):
    def test_canary_passes_and_fails_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "sources.json"
            write_json(
                cfg,
                {
                    "feeds": [
                        {
                            "id": "deepseek-api-changelog",
                            "url": "https://api-docs.deepseek.com/updates",
                            "parser": "deepseek_updates",
                        }
                    ]
                },
            )

            overview_html = (
                b'<html><h1>Technology Radar Volume 35</h1>'
                b'<a href="/content/dam/thoughtworks/documents/radar/2026/11/tr_technology_radar_vol_35_en.pdf">PDF</a></html>'
            )

            def make_quad(q: str, idx: int) -> bytes:
                return (
                    f'<ul><li class="radar-blip"><area class="blip-link" data-blip-id="202611{idx}" '
                    f'data-name="Tool {q}" data-quadrant="{q}" data-ring="Adopt" '
                    f'data-movement="c" data-blip-status="c" data-url-selector="tool-{q}"/></li></ul>'
                ).encode()

            deepseek_html = (
                b'<article><h2 id="date-2026-11-13">Date: 2026-11-13</h2>'
                b'<h3 id="api-update">App API release</h3><p>Updated endpoints.</p></article>'
            )

            def good_fetch(url: str, **kw) -> bytes:
                if "deepseek.com" in url:
                    return deepseek_html
                for idx, q in enumerate(radar.QUADRANTS):
                    if url.endswith(f"/{q}"):
                        return make_quad(q, idx)
                return overview_html

            ok, results = canary.run_checks(sources_path=cfg, fetcher=good_fetch)
            self.assertTrue(ok)
            self.assertEqual(len(results), 2)

            def broken_fetch(url: str, **kw) -> bytes:
                if "deepseek.com" in url:
                    return b"<html><body>Changed layout</body></html>"
                return good_fetch(url, **kw)

            ok2, results2 = canary.run_checks(sources_path=cfg, fetcher=broken_fetch)
            self.assertFalse(ok2)
            self.assertFalse(results2[0]["ok"])


if __name__ == "__main__":
    unittest.main()
