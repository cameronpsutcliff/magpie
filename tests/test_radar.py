"""Tests for Thoughtworks Technology Radar capture, schema validation, and event tagging."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from magpie import radar, schema
from magpie.util import ROOT, load_json, write_json

_SAMPLE_OVERVIEW = """
<html><body>
  <h1>Technology Radar Volume 35</h1>
  <a href="/content/dam/thoughtworks/documents/radar/2026/11/tr_technology_radar_vol_35_en.pdf">Download PDF</a>
</body></html>
"""

_SAMPLE_QUADRANT = """
<ul>
  <li class="radar-blip">
    <area class="blip-link" id="blip-link-202611003" data-name="Agent sandboxing"
      data-display-name="Agent sandboxing" data-quadrant="techniques" data-ring="Adopt"
      data-blip-id="202611003" data-movement="t" data-blip-status="t"
      data-url-selector="agent-sandboxing"
      data-href="https://www.thoughtworks.com/radar/techniques/summary/agent-sandboxing"/>
    <div class="cmp-blip-accordion__list--description" id="blip-description-202611003">
      <p>Isolate coding agents&#39; shell execution &#8212; file systems&#8288; and network included.</p>
    </div>
  </li>
  <li class="radar-blip">
    <area class="blip-link" id="blip-link-202604092" data-name="Mutation testing"
      data-display-name="Mutation testing" data-quadrant="techniques" data-ring="Trial"
      data-blip-id="202604092" data-movement="t" data-blip-status="move_in"
      data-url-selector="mutation-testing"
      data-href="https://www.thoughtworks.com/radar/techniques/summary/mutation-testing"/>
    <div class="cmp-blip-accordion__list--description" id="blip-description-202604092">
      <p>Score suite rigor by injecting small defects.</p>
    </div>
  </li>
  <li class="radar-blip">
    <area class="blip-link" id="blip-link-202501010" data-name="uv"
      data-display-name="uv" data-quadrant="tools" data-ring="Adopt"
      data-blip-id="202501010" data-movement="c" data-blip-status="c"
      data-url-selector="uv"
      data-href="https://www.thoughtworks.com/radar/tools/summary/uv"/>
    <div class="cmp-blip-accordion__list--description" id="blip-description-202501010">
      <p>Fast Python package installer and resolver.</p>
    </div>
  </li>
</ul>
"""


def _minimal_day(events: list[dict]) -> dict:
    return {
        "schema": "magpie.day/1",
        "date": "2026-12-03",
        "generated_at": "2026-12-03T12:00:00Z",
        "run": {"where": "test", "editor": None, "enriched": 0, "seconds": 1.0},
        "edition": {"headline": "Test edition"},
        "coverage": {"events": len(events), "items": len(events), "sources_ok": 1, "sources_total": 1},
        "top": [e["id"] for e in events[:1]],
        "events": events,
        "topics": {"agents": "Agents"},
    }


def _event(eid: str, key: str, title: str, summary: str) -> dict:
    return {
        "id": eid,
        "key": key,
        "kind": "repo",
        "title": title,
        "summary": summary,
        "url": "https://github.com/example/project",
        "topics": ["agents"],
        "evidence": "reported",
        "signal": 50,
        "impact": 2,
        "sources": [{"name": "GitHub", "url": "https://github.com/example/project", "title": title}],
        "mentions": [],
    }


class RadarTests(unittest.TestCase):
    def test_parse_overview_extracts_volume_date_and_pdf(self) -> None:
        volume, published, pdf_url = radar.parse_overview_html(_SAMPLE_OVERVIEW)
        self.assertEqual(volume, 35)
        self.assertEqual(published, "2026-11")
        self.assertEqual(
            pdf_url,
            "https://www.thoughtworks.com/content/dam/thoughtworks/documents/radar/2026/11/tr_technology_radar_vol_35_en.pdf",
        )

    def test_parse_quadrant_scrubs_em_dash_and_status(self) -> None:
        blips = radar.parse_quadrant_html(_SAMPLE_QUADRANT, "techniques")
        self.assertEqual(len(blips), 3)
        first, second, third = blips
        self.assertEqual(first["id"], "202611003")
        self.assertTrue(first["is_new"])
        self.assertNotIn("\u2014", first["summary"])
        self.assertIn(" - ", first["summary"])
        self.assertFalse(second["is_new"])
        self.assertEqual(second["status"], "move_in")
        self.assertFalse(third["is_new"])
        self.assertEqual(third["ring"], "Adopt")

    def test_annotate_day_precision_and_schema(self) -> None:
        asset = {
            "schema": "magpie.radar/1",
            "source": "thoughtworks-tech-radar",
            "volume": 35,
            "published": "2026-11",
            "url": radar.BASE_URL,
            "pdf_url": None,
            "fetched_at": "2026-12-03T12:00:00Z",
            "summary": {"blips": 3, "by_ring": {"Adopt": 2, "Trial": 1}, "by_quadrant": {"techniques": 2, "tools": 1}},
            "blips": radar.parse_quadrant_html(_SAMPLE_QUADRANT, "techniques"),
        }
        self.assertEqual(schema.problems(asset, "radar.schema.json"), [])

        e_match = _event("a1", "url:example.com/1", "Agent Sandboxing Runner", "Practical guide to agent sandboxing.")
        e_slug = _event("b2", "gh:astral-sh/uv", "Fast Python toolchain", "Single binary package manager.")
        e_miss = _event("c3", "url:example.com/3", "UV coating sensor", "No matching uv token; generic prose only.")
        e_false_prose = _event("d4", "url:example.com/4", "EU AI Act guidance", "Benchmarks temporal consistency across Act workflows.")
        blips = radar.parse_quadrant_html(_SAMPLE_QUADRANT, "techniques") + [
            {
                "id": "202501011",
                "name": "Act",
                "slug": "act",
                "quadrant": "tools",
                "ring": "Trial",
                "movement": "c",
                "status": "c",
                "is_new": False,
                "url": "https://www.thoughtworks.com/radar/tools/summary/act",
            },
            {
                "id": "202501012",
                "name": "Temporal",
                "slug": "temporal",
                "quadrant": "platforms",
                "ring": "Trial",
                "movement": "c",
                "status": "c",
                "is_new": False,
                "url": "https://www.thoughtworks.com/radar/platforms/summary/temporal",
            },
        ]
        asset["blips"] = blips
        asset["summary"] = {"blips": 5, "by_ring": {"Adopt": 2, "Trial": 3}, "by_quadrant": {"techniques": 2, "tools": 2, "platforms": 1}}
        day = _minimal_day([e_match, e_slug, e_miss, e_false_prose])
        e_miss["radar"] = [{"name": "Stale", "slug": "stale", "quadrant": "tools", "ring": "Hold", "is_new": False, "url": radar.BASE_URL, "volume": 34}]

        matched = radar.annotate_day(day, asset)
        self.assertEqual(matched, 2)
        self.assertEqual([h["slug"] for h in e_match["radar"]], ["agent-sandboxing"])
        self.assertEqual([h["slug"] for h in e_slug["radar"]], ["uv"])
        self.assertNotIn("radar", e_miss)
        self.assertNotIn("radar", e_false_prose)
        self.assertEqual(day["radar"]["matched_events"], 2)
        self.assertEqual(schema.problems(day, "day.schema.json"), [])

    def test_radar_schema_rejects_invalid_ring(self) -> None:
        bad = {
            "schema": "magpie.radar/1",
            "source": "thoughtworks-tech-radar",
            "volume": 35,
            "published": "2026-11",
            "url": radar.BASE_URL,
            "pdf_url": None,
            "fetched_at": "2026-12-03T12:00:00Z",
            "summary": {"blips": 1, "by_ring": {"Skip": 1}, "by_quadrant": {"tools": 1}},
            "blips": [{
                "id": "1",
                "name": "Example",
                "slug": "example",
                "quadrant": "tools",
                "ring": "Skip",
                "movement": "c",
                "is_new": False,
                "url": radar.BASE_URL,
            }],
        }
        self.assertTrue(schema.problems(bad, "radar.schema.json"))

    def test_load_or_refresh_fail_soft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir, state_dir = root / "data", root / "state"
            stale_asset = {
                "schema": "magpie.radar/1",
                "source": "thoughtworks-tech-radar",
                "volume": 35,
                "published": "2026-11",
                "url": radar.BASE_URL,
                "pdf_url": None,
                "fetched_at": "2020-01-01T00:00:00Z",
                "summary": {"blips": 1, "by_ring": {"Adopt": 1}, "by_quadrant": {"techniques": 1}},
                "blips": radar.parse_quadrant_html(_SAMPLE_QUADRANT, "techniques")[:1],
            }
            write_json(data_dir / "radar.json", stale_asset)

            def broken_fetch(url: str, **kw) -> bytes:
                raise OSError("offline")

            res = radar.load_or_refresh(data_dir, state_dir, fetcher=broken_fetch)
            self.assertEqual(res["volume"], 35)

            empty_res = radar.load_or_refresh(root / "empty-data", state_dir, fetcher=broken_fetch)
            self.assertIsNone(empty_res)

    def test_live_radar_asset_validates_if_present(self) -> None:
        asset_path = ROOT / "data" / "v1" / "radar.json"
        if not asset_path.exists():
            self.skipTest("live radar.json not yet captured")
        asset = load_json(asset_path, None)
        self.assertEqual(schema.problems(asset, "radar.schema.json"), [])
        self.assertGreaterEqual(asset["volume"], 35)
        self.assertGreater(len(asset["blips"]), 0)
        for blip in asset["blips"]:
            self.assertNotIn("\u2014", blip.get("summary", ""))
            self.assertNotIn("\u2014", blip["name"])


if __name__ == "__main__":
    unittest.main()
