"""HTML and Markdown changelog parsers for major AI labs without native RSS feeds.

Each parser returns the same entry shape as `feeds.parse_feed`:
    [{"title", "url", "published", "author", "summary", "body"}]
with `published` formatted as `YYYY-MM-DDT00:00:00Z` for `magpie.util.parse_time`.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import re
from collections.abc import Callable
from urllib.parse import urljoin

from ..util import now_utc

_INVISIBLE_MARKS = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_TAG_RE = re.compile(r"<[^>]+>")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")

MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_PATTERN = (
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December"
    r"|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
)


def _clean_text(raw: str) -> str:
    """Strip HTML tags, unescape entities, and normalize whitespace/punctuation."""
    text = _TAG_RE.sub(" ", raw or "")
    text = htmllib.unescape(text)
    text = _INVISIBLE_MARKS.sub("", text)
    text = text.replace("\u2014", " - ").replace("\u2013", "-")
    return " ".join(text.split())


def _clean_markdown(raw: str) -> str:
    """Convert inline Markdown to readable plain text matching house style."""
    text = htmllib.unescape(raw or "")
    text = _MD_LINK_RE.sub(r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return _clean_text(text)


def _slugify(text: str, limit: int = 40) -> str:
    """Build a short ASCII anchor slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:limit].strip("-") or "update"


def _iso_date(year: int, month: int, day: int) -> str | None:
    try:
        return dt.date(year, month, day).isoformat() + "T00:00:00Z"
    except ValueError:
        return None


def _parse_month_day_year(text: str) -> str | None:
    m = re.search(rf"\b({_MONTH_PATTERN})\s+(\d{{1,2}}),?\s+(\d{{4}})\b", text)
    if not m:
        return None
    month = MONTHS[m.group(1).lower()]
    return _iso_date(int(m.group(3)), month, int(m.group(2)))


def _short_title(text: str, prefix: str = "", limit: int = 140) -> str:
    """Pick the first sentence or clause as a clean title, optionally prefixed."""
    clean = text.strip()
    sentence = re.split(r"(?<=[.!?])\s+", clean, maxsplit=1)[0]
    candidate = sentence if len(sentence) <= limit else clean[:limit].rsplit(" ", 1)[0]
    if prefix and not candidate.lower().startswith(prefix.lower()):
        joined = f"{prefix}: {candidate}"
        return joined if len(joined) <= limit + 20 else candidate
    return candidate


def openai_changelog(raw: bytes, base_url: str) -> list[dict]:
    """Parse https://developers.openai.com/api/docs/changelog/ HTML into feed entries."""
    html = raw.decode("utf-8", "replace")
    sec_re = re.compile(
        rf'<h3[^>]*_ChangelogSectionTitle[^>]*>\s*({_MONTH_PATTERN}),?\s*(\d{{4}})\s*</h3>',
        re.I,
    )
    sections = list(sec_re.finditer(html))
    entries: list[dict] = []
    seen_urls: set[str] = set()

    for idx, sec in enumerate(sections):
        year = int(sec.group(2))
        start = sec.end()
        end = sections[idx + 1].start() if idx + 1 < len(sections) else len(html)
        chunk = html[start:end]

        blocks = re.split(r'<div class="mt-5">', chunk)
        for block_idx, block in enumerate(blocks[1:], start=1):
            date_m = re.search(
                rf'data-variant="outline"[^>]*>\s*({_MONTH_PATTERN})\s+(\d{{1,2}})\s*<',
                block,
                re.I,
            )
            md_m = re.search(r'class="[^"]*_ChangelogMarkdown_[^"]*"[^>]*>(.*)', block, re.S)
            if not date_m or not md_m:
                continue

            month = MONTHS[date_m.group(1).lower()]
            published = _iso_date(year, month, int(date_m.group(2)))
            if not published:
                continue

            body_html = md_m.group(1)
            body_text = _clean_text(body_html)
            if not body_text:
                continue

            tags = [
                _clean_text(t)
                for t in re.findall(r'data-variant="soft"[^>]*>(.*?)</div>', block, re.S)
                if _clean_text(t)
            ]
            prefix = " / ".join(tags[:2]) if tags else ""

            link_m = re.search(r'<a[^>]+href="(https?://[^"]+)"', body_html)
            date_iso = published[:10]
            if link_m and link_m.group(1) not in seen_urls:
                entry_url = link_m.group(1)
            else:
                entry_url = f"{base_url.rstrip('/')}#{date_iso}-{_slugify(body_text)}-{block_idx}"
            seen_urls.add(entry_url)

            entries.append({
                "title": _short_title(body_text, prefix=prefix),
                "url": entry_url,
                "published": published,
                "author": "OpenAI",
                "summary": body_text[:420],
                "body": body_text,
            })

    return entries


def gemini_changelog(raw: bytes, base_url: str) -> list[dict]:
    """Parse https://ai.google.dev/gemini-api/docs/changelog Markdown-in-HTML page."""
    text = htmllib.unescape(raw.decode("utf-8", "replace"))
    marker = text.find("# Release notes")
    if marker != -1:
        text = text[marker:]
    # Trim trailing HTML/JSON tags after the Markdown payload if present.
    end_tag = re.search(r"\n</(?:pre|code|div|main|article|script|body|section)", text)
    if end_tag:
        text = text[:end_tag.start()]

    sec_re = re.compile(
        rf'^##\s+({_MONTH_PATTERN})\s+(\d{{1,2}}),\s+(\d{{4}})(?:[^\n]*?id=["\']([^"\']+)["\'])?[^\n]*$',
        re.M,
    )
    sections = list(sec_re.finditer(text))
    entries: list[dict] = []

    for idx, sec in enumerate(sections):
        month = MONTHS[sec.group(1).lower()]
        published = _iso_date(int(sec.group(3)), month, int(sec.group(2)))
        if not published:
            continue
        sec_id = sec.group(4) or published[:10]
        body = text[sec.end(): (sections[idx + 1].start() if idx + 1 < len(sections) else len(text))].strip()

        bullets = re.split(r"(?m)^[*+-]\s+", body)
        items = [b.strip() for b in bullets if b.strip()]
        if not items and body:
            items = [body]

        for b_idx, item in enumerate(items, start=1):
            bold_m = re.match(r"\*\*([^*]+)\*\*[:\s-]*(.*)", item, re.S)
            if bold_m:
                title = _clean_markdown(bold_m.group(1))
                rest = _clean_markdown(bold_m.group(2)) or title
                full_text = f"{title}: {rest}" if rest != title else title
            else:
                full_text = _clean_markdown(item)
                title = _short_title(full_text)
            if not title:
                continue

            anchor = sec_id if len(items) == 1 else f"{sec_id}-{_slugify(title)}-{b_idx}"
            entries.append({
                "title": title[:220],
                "url": f"{base_url.split('#')[0]}#{anchor}",
                "published": published,
                "author": "Google",
                "summary": full_text[:420],
                "body": full_text,
            })

    return entries


def xai_release_notes(raw: bytes, base_url: str) -> list[dict]:
    """Parse https://docs.x.ai/docs/release-notes HTML into feed entries."""
    html = raw.decode("utf-8", "replace")
    marker_re = re.compile(
        rf'<h2[^>]*>(?:<a[^>]*>)?\s*({_MONTH_PATTERN})\s*(?:</a>)?</h2>'
        rf'|<div class="relative">\s*({_MONTH_PATTERN})\s+(\d{{1,2}})\s*<span',
        re.I,
    )
    matches = list(marker_re.finditer(html))
    today = now_utc().date()
    inferred_year = today.year
    prev_month: int | None = None
    entries: list[dict] = []

    for idx, m in enumerate(matches):
        if m.group(1):
            m_num = MONTHS[m.group(1).lower()]
            if prev_month is None and m_num > today.month:
                inferred_year -= 1
            elif prev_month is not None and m_num > prev_month:
                inferred_year -= 1
            prev_month = m_num
            continue

        m_num = MONTHS[m.group(2).lower()]
        day_num = int(m.group(3))
        if prev_month is None and m_num > today.month:
            inferred_year -= 1
        elif prev_month is not None and m_num > prev_month:
            inferred_year -= 1
        prev_month = m_num

        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else min(len(html), start + 6000)
        chunk = html[start:end]

        h3_m = re.search(r'<h3[^>]*id="([^"]+)"[^>]*>(.*?)</h3>(.*)', chunk, re.S)
        if not h3_m:
            continue

        anchor = h3_m.group(1)
        title = _clean_text(h3_m.group(2))
        body_html = re.split(r"<h2\b|<section\b|<footer\b", h3_m.group(3), maxsplit=1)[0]
        body_text = _clean_text(body_html)

        year_m = re.search(rf"\b{_MONTH_PATTERN}\s+{day_num},?\s+(20\d{{2}})\b", body_text)
        year = int(year_m.group(1)) if year_m else inferred_year
        published = _iso_date(year, m_num, day_num)
        if not published or not title:
            continue

        entries.append({
            "title": title[:220],
            "url": f"{base_url.split('#')[0]}#{anchor}",
            "published": published,
            "author": "xAI",
            "summary": (body_text or title)[:420],
            "body": body_text or title,
        })

    return entries


def deepseek_updates(raw: bytes, base_url: str) -> list[dict]:
    """Parse https://api-docs.deepseek.com/updates Docusaurus changelog HTML."""
    html = raw.decode("utf-8", "replace")
    h2_re = re.compile(
        r'<h2[^>]*id="([^"]+)"[^>]*>\s*Date:\s*(\d{4}-\d{2}-\d{2})\b.*?</h2>',
        re.S | re.I,
    )
    sections = list(h2_re.finditer(html))
    entries: list[dict] = []

    for idx, sec in enumerate(sections):
        date_str = sec.group(2)
        try:
            published = dt.date.fromisoformat(date_str).isoformat() + "T00:00:00Z"
        except ValueError:
            continue
        start = sec.end()
        end = sections[idx + 1].start() if idx + 1 < len(sections) else len(html)
        chunk = re.split(r"</article\b|</main\b|<footer\b", html[start:end], maxsplit=1)[0]

        h3_re = re.compile(r'<h3[^>]*id="([^"]+)"[^>]*>(.*?)</h3>', re.S)
        subs = list(h3_re.finditer(chunk))
        if subs:
            for s_idx, sub in enumerate(subs):
                sub_end = subs[s_idx + 1].start() if s_idx + 1 < len(subs) else len(chunk)
                title = _clean_text(re.sub(r"<a\b[^>]*>.*?</a>", "", sub.group(2), flags=re.S))
                body_text = _clean_text(chunk[sub.end():sub_end])
                if not title:
                    title = _short_title(body_text)
                if not title:
                    continue
                entries.append({
                    "title": title[:220],
                    "url": f"{base_url.rstrip('/')}#{sub.group(1)}",
                    "published": published,
                    "author": "DeepSeek",
                    "summary": (body_text or title)[:420],
                    "body": body_text or title,
                })
        else:
            body_text = _clean_text(chunk)
            if body_text:
                entries.append({
                    "title": _short_title(body_text),
                    "url": f"{base_url.rstrip('/')}#{sec.group(1)}",
                    "published": published,
                    "author": "DeepSeek",
                    "summary": body_text[:420],
                    "body": body_text,
                })

    return entries


def mistral_release_notes(raw: bytes, base_url: str) -> list[dict]:
    """Parse https://docs.mistral.ai/resources/release-notes HTML card feed."""
    html = raw.decode("utf-8", "replace")
    link_re = re.compile(r'<a[^>]+href="(/resources/release-notes/[^"]+)"[^>]*>(.*?)</a>', re.S)
    matches = list(link_re.finditer(html))
    entries: list[dict] = []
    seen: set[str] = set()

    for idx, m in enumerate(matches):
        href = m.group(1)
        full_url = urljoin(base_url, href)
        if full_url in seen:
            continue

        # Cards use an empty overlay <a> followed by sibling divs until the next card link.
        next_start = matches[idx + 1].start() if idx + 1 < len(matches) else len(html)
        inner = m.group(2).strip() or html[m.end(): min(next_start, m.end() + 3500)]
        inner_clean = _clean_text(inner)
        published = _parse_month_day_year(inner_clean)
        if not published:
            continue

        title_m = re.search(r'<p[^>]*text-body-large[^>]*>(.*?)</p>', inner, re.S)
        title = _clean_text(title_m.group(1)) if title_m else inner_clean
        badge_m = re.search(r'<span[^>]*text-eyebrow-small[^>]*>(.*?)</span>', inner, re.S)
        badge = _clean_text(badge_m.group(1)) if badge_m else ""
        if badge and not title.lower().startswith(badge.lower()):
            title = f"{badge}: {title}"

        if not title:
            continue
        seen.add(full_url)
        entries.append({
            "title": title[:220],
            "url": full_url,
            "published": published,
            "author": "Mistral",
            "summary": title[:420],
            "body": title,
        })

    return entries


PARSERS: dict[str, Callable[[bytes, str], list[dict]]] = {
    "openai_changelog": openai_changelog,
    "gemini_changelog": gemini_changelog,
    "xai_release_notes": xai_release_notes,
    "deepseek_updates": deepseek_updates,
    "mistral_release_notes": mistral_release_notes,
}


def parse_page(parser_name: str, raw: bytes, base_url: str) -> list[dict]:
    """Dispatch an HTML/Markdown changelog page to a named parser."""
    fn = PARSERS.get(parser_name)
    if fn is None:
        raise ValueError(f"unknown changelog parser: {parser_name}")
    return fn(raw, base_url)
