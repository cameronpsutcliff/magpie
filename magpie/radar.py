"""Thoughtworks Technology Radar capture and deterministic cross-reference tagging.

Fetches the public Thoughtworks Technology Radar volume metadata and quadrant pages
(`techniques`, `tools`, `platforms`, `languages-and-frameworks`), stores the validated
asset at `data/v1/radar.json` (plus `state/radar.json` receipt), and tags matching
Magpie capabilities with their Radar ring without injecting promotional noise.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from . import schema
from .util import fetch, iso, load_json, now_utc, write_json

BASE_URL = "https://www.thoughtworks.com/radar"
ORIGIN = "https://www.thoughtworks.com"
QUADRANTS = ("techniques", "tools", "platforms", "languages-and-frameworks")
VALID_RINGS = frozenset({"Adopt", "Trial", "Assess", "Caution", "Hold"})
RING_ORDER = {"Adopt": 0, "Trial": 1, "Assess": 2, "Caution": 3, "Hold": 4}
STALE_AFTER_DAYS = 14
_HEADERS = {"User-Agent": "Magpie/1.0 (+https://www.cameronsutcliff.com/magpie)"}
_BLOCK_TAGS = frozenset({"p", "br", "li", "div", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6"})
_MONTH_NAMES = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
}


_INVISIBLE_MARKS = re.compile(r"[\u200b-\u200d\u2060\ufeff]")


def clean_text(raw: str) -> str:
    """Normalize whitespace, unescape HTML entities, and remove em dashes and invisible marks."""
    text = htmllib.unescape(raw or "")
    text = _INVISIBLE_MARKS.sub("", text)
    text = text.replace("\u2014", " - ").replace("\u2013", "-")
    return " ".join(text.split())


def parse_overview_html(page_html: str) -> tuple[int, str, str | None]:
    """Extract (volume, published YYYY-MM, pdf_url) from the public /radar landing page."""
    pdf_match = re.search(r'href=["\']([^"\']*tr_technology_radar_vol_(\d+)[^"\']*\.pdf)["\']', page_html, re.I)
    pdf_url: str | None = None
    volume: int | None = None
    published: str | None = None

    if pdf_match:
        pdf_url = urljoin(ORIGIN, pdf_match.group(1))
        volume = int(pdf_match.group(2))
        ym = re.search(r"/radar/(\d{4})/(\d{2})/", pdf_url)
        if ym:
            published = f"{ym.group(1)}-{ym.group(2)}"

    if volume is None:
        vol_match = re.search(r"\bVolume\s+(\d+)\b", page_html, re.I)
        if not vol_match:
            raise ValueError("could not find Radar volume number on overview page")
        volume = int(vol_match.group(1))

    if published is None:
        date_match = re.search(
            r"\b(" + "|".join(_MONTH_NAMES) + r")\s+(\d{4})\b",
            page_html,
            re.I,
        )
        if date_match:
            published = f"{date_match.group(2)}-{_MONTH_NAMES[date_match.group(1).lower()]}"
        else:
            published = now_utc().strftime("%Y-%m")

    return volume, published, pdf_url


class _QuadrantHTMLParser(HTMLParser):
    """Collect Radar blip metadata from <area class='blip-link'> and descriptions."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.areas: list[dict[str, str]] = []
        self.descriptions: dict[str, str] = {}
        self._active_id: str | None = None
        self._div_depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        cls = attr_map.get("class", "").split()

        if tag == "area" and "blip-link" in cls:
            self.areas.append(attr_map)
            return

        if tag == "div":
            if self._active_id is not None:
                self._div_depth += 1
                self._buf.append(" ")
            else:
                el_id = attr_map.get("id", "")
                if "cmp-blip-accordion__list--description" in cls and el_id.startswith("blip-description-"):
                    self._active_id = el_id.removeprefix("blip-description-")
                    self._div_depth = 1
                    self._buf = []
        elif self._active_id is not None and tag in _BLOCK_TAGS:
            self._buf.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag == "div" and self._active_id is not None:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._active_id is None:
            return
        if tag in _BLOCK_TAGS:
            self._buf.append(" ")
        if tag == "div":
            self._div_depth -= 1
            if self._div_depth <= 0:
                self.descriptions[self._active_id] = clean_text("".join(self._buf))
                self._active_id = None
                self._div_depth = 0
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._active_id is not None:
            self._buf.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._active_id is not None:
            self._buf.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._active_id is not None:
            self._buf.append(f"&#{name};")


def parse_quadrant_html(page_html: str, quadrant: str) -> list[dict]:
    """Parse one Thoughtworks Technology Radar quadrant page into blip records."""
    if quadrant not in QUADRANTS:
        raise ValueError(f"unsupported Radar quadrant: {quadrant}")

    parser = _QuadrantHTMLParser()
    parser.feed(page_html)
    parser.close()

    blips: list[dict] = []
    seen: set[str] = set()
    for attrs in parser.areas:
        blip_id = clean_text(attrs.get("data-blip-id", ""))
        name = clean_text(attrs.get("data-display-name") or attrs.get("data-name") or "")
        slug = clean_text(attrs.get("data-url-selector", ""))
        ring = clean_text(attrs.get("data-ring", ""))
        item_quadrant = clean_text(attrs.get("data-quadrant", "")) or quadrant
        movement = clean_text(attrs.get("data-movement", ""))
        status = clean_text(attrs.get("data-blip-status", ""))
        href = clean_text(attrs.get("data-href", ""))

        if not (blip_id and name and slug) or ring not in VALID_RINGS:
            continue
        if item_quadrant not in QUADRANTS or blip_id in seen:
            continue
        seen.add(blip_id)

        url = urljoin(ORIGIN, href) if href else f"{BASE_URL}/{item_quadrant}/summary/{slug}"
        summary = parser.descriptions.get(blip_id, "")
        record = {
            "id": blip_id,
            "name": name,
            "slug": slug,
            "quadrant": item_quadrant,
            "ring": ring,
            "movement": movement or "c",
            "status": status or movement or "c",
            "is_new": status == "t",
            "url": url,
        }
        if summary:
            record["summary"] = summary
        blips.append(record)

    return blips


def fetch_radar(*, fetcher=fetch) -> dict:
    """Fetch the public Thoughtworks Technology Radar asset across all four quadrants."""
    overview_bytes = fetcher(BASE_URL, headers=_HEADERS)
    overview_html = overview_bytes.decode("utf-8", "replace")
    volume, published, pdf_url = parse_overview_html(overview_html)

    all_blips: list[dict] = []
    for quadrant in QUADRANTS:
        quad_html = fetcher(f"{BASE_URL}/{quadrant}", headers=_HEADERS).decode("utf-8", "replace")
        all_blips.extend(parse_quadrant_html(quad_html, quadrant))

    if not all_blips:
        raise ValueError("parsed zero Radar blips across all quadrants")

    all_blips.sort(key=lambda b: (QUADRANTS.index(b["quadrant"]), RING_ORDER[b["ring"]], b["name"].lower()))

    by_ring: dict[str, int] = {}
    by_quadrant: dict[str, int] = {}
    for blip in all_blips:
        by_ring[blip["ring"]] = by_ring.get(blip["ring"], 0) + 1
        by_quadrant[blip["quadrant"]] = by_quadrant.get(blip["quadrant"], 0) + 1

    asset = {
        "schema": "magpie.radar/1",
        "source": "thoughtworks-tech-radar",
        "volume": volume,
        "published": published,
        "url": BASE_URL,
        "pdf_url": pdf_url,
        "fetched_at": iso(now_utc()),
        "summary": {
            "blips": len(all_blips),
            "by_ring": by_ring,
            "by_quadrant": by_quadrant,
        },
        "blips": all_blips,
    }
    return asset


def update_asset(data_dir: Path, state_dir: Path, *, fetcher=fetch) -> dict:
    """Capture the public Radar asset, validate it against radar.schema.json, and persist it."""
    asset = fetch_radar(fetcher=fetcher)
    if not schema.publishable(asset, "radar.schema.json", "radar asset"):
        raise ValueError("captured Radar asset failed schema validation")

    write_json(data_dir / "radar.json", asset, compact=True)
    receipt = {
        "fetched_at": asset["fetched_at"],
        "volume": asset["volume"],
        "published": asset["published"],
        "url": asset["url"],
        "pdf_url": asset.get("pdf_url"),
        "summary": asset["summary"],
        "ok": True,
    }
    write_json(state_dir / "radar.json", receipt)
    return asset


def _is_fresh(asset: dict | None, max_age_days: int) -> bool:
    """Return True when the cached Radar asset is valid and newer than max_age_days."""
    if not asset or schema.problems(asset, "radar.schema.json"):
        return False
    fetched = asset.get("fetched_at")
    if not isinstance(fetched, str):
        return False
    try:
        ts = dt.datetime.fromisoformat(fetched.replace("Z", "+00:00"))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return (now_utc() - ts) <= dt.timedelta(days=max_age_days)


def load_or_refresh(
    data_dir: Path,
    state_dir: Path,
    *,
    max_age_days: int = STALE_AFTER_DAYS,
    fetcher=fetch,
) -> dict | None:
    """Load the cached Radar asset or refresh it fail-soft when missing or stale."""
    cached = load_json(data_dir / "radar.json", None)
    if _is_fresh(cached, max_age_days):
        return cached
    try:
        return update_asset(data_dir, state_dir, fetcher=fetcher)
    except Exception as exc:
        print(f"radar refresh skipped: {exc}", file=sys.stderr)
        if cached and not schema.problems(cached, "radar.schema.json"):
            return cached
        return None


def _compile_blip_matcher(blip: dict) -> re.Pattern[str] | None:
    """Build a word-bounded regex for a Radar blip name, or None for repo-slug-only tokens."""
    name = blip["name"].strip()
    is_single_word = " " not in name and "-" not in name
    if is_single_word and len(name) < 4 and not name.isupper():
        # Short lowercase/titlecase words like "uv", "Pi", or "Act" match repo slug only.
        return None
    escaped = re.escape(name).replace(r"\-", r"[-\s]+").replace(r"\ ", r"\s+")
    pattern = rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
    # Single-word blips match case-sensitively so "Temporal" skips prose like "temporal".
    flags = 0 if is_single_word else re.IGNORECASE
    return re.compile(pattern, flags)


def _blip_matches_event(blip: dict, matcher: re.Pattern[str] | None, event: dict) -> bool:
    """Return True when an event's own title, summary, or key clearly names the blip."""
    key = event.get("key") or ""
    repo_tail = key.split("/")[-1].lower() if "/" in key else ""
    slug = blip["slug"].lower()
    if repo_tail and repo_tail == slug and len(slug) >= 2:
        return True
    if matcher is None:
        return False

    title = event.get("title") or ""
    summary = event.get("summary") or ""
    return bool(matcher.search(f"{title} {summary}".strip()))


def annotate_day(day: dict, radar: dict) -> int:
    """Attach Radar ring tags to matching events and record Radar volume metadata on `day`."""
    blips = radar.get("blips") or []
    matchers = [(b, _compile_blip_matcher(b)) for b in blips]
    volume = radar["volume"]
    matched_events = 0

    for event in day.get("events") or []:
        hits: list[dict] = []
        seen_slugs: set[str] = set()
        for blip, pattern in matchers:
            if blip["slug"] in seen_slugs:
                continue
            if _blip_matches_event(blip, pattern, event):
                seen_slugs.add(blip["slug"])
                hits.append({
                    "name": blip["name"],
                    "slug": blip["slug"],
                    "quadrant": blip["quadrant"],
                    "ring": blip["ring"],
                    "is_new": bool(blip["is_new"]),
                    "url": blip["url"],
                    "volume": volume,
                })
        if hits:
            hits.sort(key=lambda h: (RING_ORDER[h["ring"]], h["name"].lower()))
            event["radar"] = hits[:3]
            matched_events += 1
        else:
            event.pop("radar", None)

    day["radar"] = {
        "volume": volume,
        "published": radar["published"],
        "url": radar["url"],
        "pdf_url": radar.get("pdf_url"),
        "blips": len(blips),
        "matched_events": matched_events,
    }
    return matched_events


def run_for(date: str | None = None, *, refresh: bool = False) -> dict:
    """Capture or load the Radar asset and tag matching capabilities on an edition."""
    from .publish import DATA, STATE, index_entry, scrub, write_feed

    asset = update_asset(DATA, STATE) if refresh else load_or_refresh(DATA, STATE)
    if asset is None:
        raise SystemExit("no Thoughtworks Technology Radar asset available")

    target_path = DATA / "days" / f"{date}.json" if date else DATA / "latest.json"
    day = load_json(target_path, None)
    if day:
        matched = annotate_day(day, asset)
        scrub(day)
        if not schema.publishable(day, "day.schema.json", f"day {day['date']} (radar)"):
            raise SystemExit(f"day {day['date']} failed schema validation after radar annotation")
        day_path = DATA / "days" / f"{day['date']}.json"
        if day_path.exists() or date:
            write_json(day_path, day, compact=True)
        index = load_json(DATA / "index.json", {"schema": "magpie.index/1", "days": []})
        if date is None or index.get("latest") == day["date"]:
            write_json(DATA / "latest.json", day, compact=True)
        if index.get("days"):
            index["days"] = [index_entry(day) if d.get("date") == day["date"] else d for d in index["days"]]
            write_json(DATA / "index.json", index)
        write_feed()
        print(
            f"radar vol {asset['volume']} ({asset['summary']['blips']} blips): tagged {matched} events on {day['date']}",
            file=sys.stderr,
        )
    else:
        print(
            f"radar vol {asset['volume']} ({asset['summary']['blips']} blips): saved to {DATA / 'radar.json'}",
            file=sys.stderr,
        )
    return asset
