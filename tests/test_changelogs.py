"""Unit tests for HTML/Markdown changelog parsers and feeds integration."""
from __future__ import annotations

import datetime as dt
import unittest
from unittest.mock import patch

from magpie.collectors import changelogs, feeds

_OPENAI_HTML = """
<div>
  <h3 class="mt-0 mb-4 _ChangelogSectionTitle_pvkq8_43">December, 2026</h3>
  <div class="mt-5">
    <div class="grid">
      <div><div class="_Badge_10t5o_1" data-variant="outline">Dec 3</div></div>
      <div>
        <div class="flex"><div class="_Badge_10t5o_1" data-variant="soft">Feature</div></div>
        <div class="_MarkdownContent_13d6z_1 _ChangelogMarkdown_pvkq8_19">
          <p>Released <a href="https://developers.openai.com/api/docs/guides/health-alerts">Health alerts</a> for API errors &#8212; webhooks included.</p>
        </div>
      </div>
    </div>
  </div>
  <div class="mt-5">
    <div class="grid">
      <div><div class="_Badge_10t5o_1" data-variant="outline">Dec 1</div></div>
      <div>
        <div class="_MarkdownContent_13d6z_1 _ChangelogMarkdown_pvkq8_19">
          <p>Higher rate limits for batch endpoints.</p>
        </div>
      </div>
    </div>
  </div>
</div>
"""

_GEMINI_HTML = """
<html><body><pre>
# Release notes

This page documents updates to the Gemini API.

## December 4, 2026  {% id=&quot;12-04-2026&quot; %}

*   **Durable implicit caching (SSD)**: Gemini 4 models persist cache prefixes.

## December 2, 2026  {% id=&quot;12-02-2026&quot; %}

*   **[Gemini 4 Live](/docs/live)**: Low-latency bidirectional audio.
*   **Context window update**: Raised default session TTL.
</pre></body></html>
"""

_XAI_HTML = """
<div>
  <h2><a href="#january">January</a></h2>
  <div class="relative">January 5<span class="dot"></span></div>
  <div><h3 id="grok-fast"><a href="#grok-fast">grok-fast release</a></h3><p>Launched fast tier.</p></div>
  <h2><a href="#december">December</a></h2>
  <div class="relative">December 20<span class="dot"></span></div>
  <div><h3 id="grok-voice"><a href="#grok-voice">Grok Voice update</a></h3><p>Lower latency streaming.</p></div>
</div>
"""

_DEEPSEEK_HTML = """
<article>
  <h2 id="date-2026-11-13">Date: 2026-11-13<a href="#date-2026-11-13">#</a>&#8203;</h2>
  <h3 id="full-app-apis">Releasing the full suite of application APIs<a href="#full-app-apis">#</a>&#8203;</h3>
  <p>Web search, URL reading, and file input in API.</p>
  <h3 id="pricing-update">Off-peak pricing cut<a href="#pricing-update">#</a></h3>
  <p>Reduced Flash token cost.</p>
</article>
"""

_MISTRAL_HTML = """
<div>
  <div class="card">
    <a class="size-full" href="/resources/release-notes/vibe-slides-public-preview"></a>
    <div><p>December 3, 2026</p><span class="text-eyebrow-small">Vibe Work</span></div>
    <p class="text-body-large">Vibe Slides: generate PowerPoint decks</p>
  </div>
</div>
"""


class ChangelogParserTests(unittest.TestCase):
    def test_openai_changelog_parses_sections_and_scrubs_em_dash(self) -> None:
        entries = changelogs.openai_changelog(
            _OPENAI_HTML.encode(),
            "https://developers.openai.com/api/docs/changelog/",
        )
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["published"], "2026-12-03T00:00:00Z")
        self.assertEqual(entries[0]["url"], "https://developers.openai.com/api/docs/guides/health-alerts")
        self.assertTrue(entries[0]["title"].startswith("Feature: "))
        self.assertNotIn("\u2014", entries[0]["summary"])
        self.assertIn(" - ", entries[0]["summary"])
        self.assertEqual(entries[1]["published"], "2026-12-01T00:00:00Z")
        self.assertIn("#2026-12-01-", entries[1]["url"])

    def test_gemini_changelog_unescapes_and_splits_bullets(self) -> None:
        entries = changelogs.gemini_changelog(
            _GEMINI_HTML.encode(),
            "https://ai.google.dev/gemini-api/docs/changelog",
        )
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]["published"], "2026-12-04T00:00:00Z")
        self.assertEqual(entries[0]["url"], "https://ai.google.dev/gemini-api/docs/changelog#12-04-2026")
        self.assertEqual(entries[1]["title"], "Gemini 4 Live")
        self.assertNotEqual(entries[1]["url"], entries[2]["url"])

    def test_xai_release_notes_infers_year_across_boundary(self) -> None:
        fixed_now = dt.datetime(2026, 2, 10, 12, 0, tzinfo=dt.timezone.utc)
        with patch.object(changelogs, "now_utc", return_value=fixed_now):
            entries = changelogs.xai_release_notes(_XAI_HTML.encode(), "https://docs.x.ai/docs/release-notes")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["published"], "2026-01-05T00:00:00Z")
        self.assertEqual(entries[1]["published"], "2025-12-20T00:00:00Z")
        self.assertEqual(entries[0]["url"], "https://docs.x.ai/docs/release-notes#grok-fast")

    def test_deepseek_updates_strips_zwsp_and_splits_subheadings(self) -> None:
        entries = changelogs.deepseek_updates(
            _DEEPSEEK_HTML.encode(),
            "https://api-docs.deepseek.com/updates",
        )
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["published"], "2026-11-13T00:00:00Z")
        self.assertEqual(entries[0]["title"], "Releasing the full suite of application APIs")
        self.assertNotIn("\u200b", entries[0]["title"])
        self.assertEqual(entries[1]["url"], "https://api-docs.deepseek.com/updates#pricing-update")

    def test_mistral_release_notes_reads_sibling_card(self) -> None:
        entries = changelogs.mistral_release_notes(
            _MISTRAL_HTML.encode(),
            "https://docs.mistral.ai/resources/release-notes",
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["published"], "2026-12-03T00:00:00Z")
        self.assertEqual(entries[0]["title"], "Vibe Work: Vibe Slides: generate PowerPoint decks")
        self.assertEqual(
            entries[0]["url"],
            "https://docs.mistral.ai/resources/release-notes/vibe-slides-public-preview",
        )

    def test_collect_feed_routes_parser_and_matches_amazon_ergo(self) -> None:
        fixed_now = dt.datetime(2026, 12, 4, 18, 0, tzinfo=dt.timezone.utc)
        rss = b"""<?xml version="1.0"?><rss version="2.0"><channel>
          <item><title>Introducing Amazon Ergo-1.0 for software agents</title>
            <link>https://www.amazon.science/blog/ergo</link>
            <pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate>
            <description>Trained on Trainium3.</description></item>
          <item><title>Retail warehouse robotics update</title>
            <link>https://www.amazon.science/blog/warehouse</link>
            <pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate>
            <description>Conveyor throughput sorting.</description></item>
        </channel></rss>"""

        with (
            patch.object(feeds, "now_utc", return_value=fixed_now),
            patch.object(feeds, "fetch", return_value=rss) as mock_fetch,
        ):
            items = feeds.collect_feed({
                "id": "amazon-science",
                "name": "Amazon Science blog",
                "kind": "blog",
                "url": "https://www.amazon.science/index.rss",
                "ai_only": True,
                "vendor": "Amazon",
                "window_hours": 72,
            })
        self.assertEqual(len(items), 1)
        self.assertIn("Ergo", items[0].title)
        mock_fetch.assert_called_once_with("https://www.amazon.science/index.rss", headers=None)

        with (
            patch.object(feeds, "now_utc", return_value=fixed_now),
            patch.object(feeds, "fetch", return_value=_DEEPSEEK_HTML.encode()) as mock_fetch2,
        ):
            api_items = feeds.collect_feed({
                "id": "deepseek-api-changelog",
                "name": "DeepSeek API changelog",
                "kind": "changelog",
                "url": "https://api-docs.deepseek.com/updates",
                "parser": "deepseek_updates",
                "vendor": "DeepSeek",
                "product": "DeepSeek API",
                "window_hours": 720,
            })
        self.assertEqual(len(api_items), 2)
        mock_fetch2.assert_called_once_with(
            "https://api-docs.deepseek.com/updates",
            headers={"User-Agent": "Mozilla/5.0"},
        )

        with self.assertRaises(ValueError):
            changelogs.parse_page("missing_parser", b"", "https://example.com")


if __name__ == "__main__":
    unittest.main()
