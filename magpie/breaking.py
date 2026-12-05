"""Lightweight intraday high-impact feed (`data/v1/breaking.json`).

Captures only strict high-impact signals between morning editions:
- critical/high CVEs and active supply-chain malware (`security_cve`)
- breaking provider API/SDK contract or deprecation changes (`api_contract`)
- prompt/implicit caching or API pricing changes (`pricing_caching`)
- binding regulatory bans, export controls, or model exclusions (`regulatory_exclusion`)

Writes `data/v1/breaking.json` ONLY when the normalized item list changes, so `generated_at`
and HTTP ETags stay stable (`304 Not Modified`) across quiet sweeps. Items already rolled into
the latest morning edition or registers are pruned automatically.
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import json
import re
import sys
from pathlib import Path

from . import radar, schema, sdlc
from .collectors import changelogs, feeds, policy, security
from .util import ROOT, iso, load_json, now_utc, parse_time, short_hash, url_key, write_json

SCHEMA_VERSION = "magpie.breaking/1"
SCHEMA_NAME = "breaking.schema.json"
DEFAULT_WINDOW_HOURS = 24
MAX_ITEMS = 50
SEVERITY_RANK = {"critical": 0, "high": 1}

PLATFORM_CHANGELOG_IDS = frozenset({
    "claude-platform-notes",
    "vertex-ai-notes",
    "aws-bedrock-notes",
    "perplexity-api-changelog",
    "fireworks-changelog",
})

_INVISIBLE_MARKS = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_TAG_RE = re.compile(r"<[^>]+>")
_ADV_ID_RE = re.compile(r"\b(?:CVE-\d{4}-\d{4,7}|GHSA-[0-9a-z]{4}-[0-9a-z]{4}-[0-9a-z]{4}|MAL-\d{4}-\d+)\b", re.I)

_CRITICAL_SEC_RE = re.compile(
    r"\b(?:critical|remote code execution|rce|zero[- ]day|actively exploited|known exploited|kev|"
    r"malware|malicious|backdoor|typosquat\w*|preinstall|trojan|worm)\b",
    re.I,
)
_FLEET_NOISE_RE = re.compile(
    r"\b(?:stack\.json|event bus|on the bus|to the bus|the Mini|the Spark|csdesktop|"
    r"immediate runner triggered|HTTP 201|Other machines unchecked|no new bus post)\b",
    re.I,
)
_ROUTING_PREFIX_RE = re.compile(r"^(?:(?:always_forward|stack\.json)\b[^:]*:\s*)+", re.I)
_PRICING_CACHING_RE = re.compile(
    r"\b(?:prompt cach\w*|implicit cach\w*|context cach\w*|cache(?:d)? tokens?|cache ttl|cache hit|"
    r"cach\w+ billing|cach\w+ storage|token pric\w*|per million (?:input|output)|price drop|pricing change|"
    r"cost reduction|rate increase)\b",
    re.I,
)
_API_CONTRACT_RE = re.compile(
    r"\b(?:breaking change|deprecated|deprecation|end of life|eol\b|retir(?:e|ed|ing|ement)|"
    r"sunset(?:ting)?|shutting down|shutdown|discontinu\w*|no longer served|removed field|"
    r"removed endpoint|dropped support|incompatible|migration required)\b",
    re.I,
)
_BINDING_POLICY_RE = re.compile(
    r"\b(?:final rule|executive order|prohibit\w*|ban(?:s|ned|ning)?|export control\w*|"
    r"entity list|sanction\w*|restrict\w*|exclud\w*|exclusion|enforcement|"
    r"compliance deadline|effective immediately|mandatory)\b",
    re.I,
)
_NON_BINDING_POLICY_RE = re.compile(
    r"\b(?:consultation|request for comment|public comment|proposed rule|draft guideline|"
    r"hearing|symposium|workshop)\b",
    re.I,
)

_KNOWN_COMPONENTS = (
    ("claude-code", re.compile(r"\bClaude Code\b", re.I)),
    ("codex", re.compile(r"\bCodex\b", re.I)),
    ("nodejs", re.compile(r"\bNode\.?js\b", re.I)),
    ("npm", re.compile(r"\bnpm\b", re.I)),
    ("pypi", re.compile(r"\bPyPI\b", re.I)),
    ("docker", re.compile(r"\bDocker\b", re.I)),
    ("gemini-cli", re.compile(r"\bGemini CLI\b", re.I)),
    ("openai-api", re.compile(r"\b(?:OpenAI API|Responses API)\b", re.I)),
    ("gemini-api", re.compile(r"\bGemini API\b", re.I)),
    ("claude-api", re.compile(r"\bClaude (?:API|Platform)\b", re.I)),
    ("grok-api", re.compile(r"\bGrok API|xAI API\b", re.I)),
    ("deepseek-api", re.compile(r"\bDeepSeek API\b", re.I)),
    ("bedrock", re.compile(r"\bAmazon Bedrock|Bedrock\b", re.I)),
    ("vertex-ai", re.compile(r"\bVertex AI\b", re.I)),
    ("mcp", re.compile(r"\bMCP\b")),
)


def _clean_text(raw: str | None, limit: int = 0) -> str:
    text = _TAG_RE.sub(" ", str(raw or ""))
    text = htmllib.unescape(text)
    text = _INVISIBLE_MARKS.sub("", text)
    text = text.replace("\u2014", " - ").replace("\u2013", "-")
    text = " ".join(text.split())
    if limit and len(text) > limit:
        return text[:limit].rsplit(" ", 1)[0].strip()
    return text


def _public_security_text(raw: str) -> str:
    """Strip internal Scout routing prefixes and private fleet-bus sentences for public output."""
    text = _clean_text(raw)
    text = _ROUTING_PREFIX_RE.sub("", text).strip()
    text = re.sub(r"\s*Seen via https?://\S+\.?", "", text).strip()
    kept = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip() and not _FLEET_NOISE_RE.search(s)]
    result = _ROUTING_PREFIX_RE.sub("", " ".join(kept)).strip()
    return result or "High-impact security advisory."


def _normalize_slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9._/@-]+", "-", raw.lower()).strip("-")


def _extract_advisory_ids(*texts: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for t in texts:
        for m in _ADV_ID_RE.findall(t or ""):
            up = m.upper()
            if up not in seen:
                seen.add(up)
                found.append(up)
    return found


def _deterministic_id(source_url: str, *texts: str) -> str:
    ids = _extract_advisory_ids(source_url, *texts)
    if ids:
        lead = ids[0]
        if lead.startswith("CVE-"):
            return f"cve:{lead}"
        if lead.startswith("GHSA-"):
            return f"ghsa:{lead}"
        return f"osv:{lead}"
    return f"url:{short_hash(url_key(source_url) or source_url)}"


def _format_ts(ts: dt.datetime | str | None, fallback: dt.datetime) -> str:
    if isinstance(ts, dt.datetime):
        parsed = ts
    else:
        parsed = parse_time(ts) if ts else None
    if parsed is None:
        parsed = fallback
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _extract_components(*texts: str, seed: list[str] | None = None) -> list[str]:
    joined = " ".join(t for t in texts if t)
    out: list[str] = []
    seen: set[str] = set()
    for s in seed or []:
        slug = _normalize_slug(s)
        if slug and slug not in seen:
            seen.add(slug)
            out.append(slug)
    for slug, pat in _KNOWN_COMPONENTS:
        if slug not in seen and pat.search(joined):
            seen.add(slug)
            out.append(slug)
    return out[:10]


def _make_item(
    *,
    source_url: str,
    published_at: dt.datetime | str | None,
    category: str,
    severity: str,
    title: str,
    summary: str,
    components: list[str] | None = None,
    jurisdiction_scopes: list[str] | None = None,
    affected_vendors_or_models: list[str] | None = None,
    extra_id_text: str = "",
    fallback_ts: dt.datetime | None = None,
) -> dict | None:
    clean_url = (source_url or "").strip()
    if not clean_url.startswith("https://"):
        return None
    clean_title = _clean_text(title, 200)
    clean_summary = _clean_text(summary, 500) or clean_title
    if not clean_title:
        return None
    if severity not in SEVERITY_RANK:
        return None

    now = fallback_ts or now_utc()
    comps = _extract_components(clean_title, clean_summary, seed=components)
    jurs = sorted({_clean_text(j, 40) for j in (jurisdiction_scopes or []) if _clean_text(j, 40)})
    vendors = []
    seen_v: set[str] = set()
    for v in affected_vendors_or_models or []:
        cv = _clean_text(v, 80)
        if cv and cv.lower() not in seen_v:
            seen_v.add(cv.lower())
            vendors.append(cv)

    record = {
        "id": _deterministic_id(clean_url, clean_title, clean_summary, extra_id_text),
        "published_at": _format_ts(published_at, now),
        "category": category,
        "severity": severity,
        "title": clean_title,
        "summary": clean_summary,
        "components": comps,
        "jurisdiction_scopes": jurs,
        "affected_vendors_or_models": vendors[:10],
        "source_url": clean_url,
    }
    stages = sdlc.classify_stages(clean_title, clean_summary, category=category)
    if stages:
        record["sdlc_stages"] = stages
    return record


def collect_x_breaking(
    inbox_dir: Path | None = None,
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> list[dict]:
    """Promote urgent `security_forwarded` notices and binding exclusions from recent X sweeps."""
    root = inbox_dir or (ROOT / "inbox" / "x")
    if not root.is_dir():
        return []
    ref_now = now or now_utc()
    cutoff = ref_now - dt.timedelta(hours=window_hours)
    out: list[dict] = []

    for path in sorted(root.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        ran = parse_time(data.get("ran_at"))
        if ran is not None and ran < cutoff:
            continue
        batch_ts = ran or ref_now

        for sec in data.get("security_forwarded") or []:
            if not isinstance(sec, dict):
                continue
            url = str(sec.get("url") or "").strip()
            raw_matched = _clean_text(sec.get("matched") or "")
            if not url.startswith("https://") or not raw_matched:
                continue
            matched = _public_security_text(raw_matched)
            sev = "critical" if _CRITICAL_SEC_RE.search(matched) else "high"
            adv_ids = _extract_advisory_ids(url, matched)
            lead = matched.split(":")[0].strip() if ":" in matched[:100] else matched
            lead = re.split(r"(?<=[.!?])\s+", lead, maxsplit=1)[0].strip()
            if adv_ids and adv_ids[0] not in lead:
                title = f"{adv_ids[0]}: {lead}"
            else:
                title = lead
            vendors = []
            if "Claude" in raw_matched:
                vendors.append("Anthropic")
            if "Node" in raw_matched:
                vendors.append("Node.js")
            item = _make_item(
                source_url=url,
                published_at=batch_ts,
                category="security_cve",
                severity=sev,
                title=title,
                summary=matched,
                components=sec.get("components") if isinstance(sec.get("components"), list) else None,
                affected_vendors_or_models=vendors or sec.get("vendors"),
                extra_id_text=raw_matched,
                fallback_ts=batch_ts,
            )
            if item:
                out.append(item)

        for post in data.get("items") or []:
            if not isinstance(post, dict) or post.get("kind") != "constraint":
                continue
            text = f"{post.get('title') or ''} {post.get('summary') or ''}"
            if not _BINDING_POLICY_RE.search(text) or _NON_BINDING_POLICY_RE.search(text):
                continue
            item = _make_item(
                source_url=str(post.get("url") or ""),
                published_at=post.get("posted_at") or batch_ts,
                category="regulatory_exclusion",
                severity="high",
                title=post.get("title") or "",
                summary=post.get("summary") or "",
                jurisdiction_scopes=[post["jurisdiction"]] if post.get("jurisdiction") else [],
                affected_vendors_or_models=[v for v in (post.get("vendor"), post.get("issuer")) if v],
                fallback_ts=batch_ts,
            )
            if item:
                out.append(item)

    return out


def collect_security_breaking(
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> list[dict]:
    """Collect critical/high KEV, OSV, and security inbox items published inside `window_hours`."""
    ref_now = now or now_utc()
    cutoff = ref_now - dt.timedelta(hours=window_hours)
    days = max(1, (window_hours + 23) // 24 + 1)
    raw_items = []

    for fn in (lambda: security.kev(days=days), lambda: security.osv(days=days), lambda: security.threats_inbox(days=days)):
        try:
            raw_items.extend(fn())
        except Exception as exc:
            print(f"breaking security check skipped: {exc}", file=sys.stderr)

    out: list[dict] = []
    for it in raw_items:
        extra = it.extra or {}
        if extra.get("update_only") or extra.get("withdrawn"):
            continue
        pub_dt = parse_time(it.published_at)
        if pub_dt is not None and pub_dt < cutoff:
            continue
        if pub_dt is None and it.source_id != "threats-inbox":
            continue

        src_sev = str(extra.get("source_severity") or "").lower()
        is_kev = bool(extra.get("kev"))
        is_mal = extra.get("category") == "supply-chain" or any(i.startswith("MAL-") for i in (extra.get("ids") or []))
        if not (is_kev or is_mal or src_sev in ("critical", "high")):
            continue

        severity = "critical" if (is_kev or is_mal or src_sev == "critical") else "high"
        comps = [a.get("name", "") for a in (extra.get("affects") or []) if isinstance(a, dict) and a.get("name")]
        adv_text = " ".join(extra.get("ids") or [])
        item = _make_item(
            source_url=it.url,
            published_at=pub_dt or ref_now,
            category="security_cve",
            severity=severity,
            title=it.title,
            summary=it.summary or it.title,
            components=comps,
            affected_vendors_or_models=comps[:4],
            extra_id_text=adv_text,
            fallback_ts=ref_now,
        )
        if item:
            out.append(item)

    return out


def classify_changelog_item(title: str, summary: str) -> tuple[str, str] | None:
    """Return `(category, severity)` only for breaking API/SDK contract or pricing/caching changes."""
    text = f"{title} {summary}"
    if _API_CONTRACT_RE.search(text):
        sev = "critical" if re.search(r"\b(?:end of life|eol\b|no longer served|shutting down|breaking change)\b", text, re.I) else "high"
        return "api_contract", sev
    if _PRICING_CACHING_RE.search(text):
        return "pricing_caching", "high"
    return None


def collect_changelog_breaking(
    sources: dict | None = None,
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> list[dict]:
    """Check direct API changelog feeds cleanly and keep only breaking contract/pricing/caching changes."""
    reg = sources if sources is not None else load_json(ROOT / "config/sources.json", {})
    ref_now = now or now_utc()
    out: list[dict] = []

    for src in reg.get("feeds", []):
        if src.get("parser") not in changelogs.PARSERS and src.get("id") not in PLATFORM_CHANGELOG_IDS:
            continue
        try:
            items = feeds.collect_feed({**src, "window_hours": window_hours})
        except Exception as exc:
            print(f"breaking changelog check skipped ({src.get('id')}): {exc}", file=sys.stderr)
            continue

        for it in items:
            verdict = classify_changelog_item(it.title, it.summary)
            if not verdict:
                continue
            category, severity = verdict
            vendors = [v for v in (src.get("vendor"), src.get("product")) if v]
            item = _make_item(
                source_url=it.url,
                published_at=it.published_at,
                category=category,
                severity=severity,
                title=it.title,
                summary=it.summary or it.title,
                components=[c for c in (src.get("product"), src.get("id")) if c],
                affected_vendors_or_models=vendors,
                fallback_ts=ref_now,
            )
            if item:
                out.append(item)

    return out


def classify_policy_item(title: str, summary: str, extra: dict | None = None) -> str | None:
    """Return `'regulatory_exclusion'` only for binding regulatory/export/ban/exclusion actions."""
    text = f"{title} {summary} {(extra or {}).get('action') or ''}"
    if _NON_BINDING_POLICY_RE.search(text):
        return None
    if _BINDING_POLICY_RE.search(text):
        return "regulatory_exclusion"
    return None


def collect_policy_breaking(
    sources: dict | None = None,
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> list[dict]:
    """Check official regulatory/policy feeds and keep only binding restrictions/exclusions."""
    reg = sources if sources is not None else load_json(ROOT / "config/sources.json", {})
    ref_now = now or now_utc()
    cutoff = ref_now - dt.timedelta(hours=window_hours)
    days = max(1, (window_hours + 23) // 24 + 1)
    raw_items = []

    for fn in (lambda: policy.federal_register(days=days), lambda: policy.constraints_inbox(days=days)):
        try:
            raw_items.extend(fn())
        except Exception as exc:
            print(f"breaking policy check skipped: {exc}", file=sys.stderr)

    for src in reg.get("policy_feeds", []):
        try:
            raw_items.extend(policy.policy_feed({**src, "window_hours": max(window_hours, 48)}))
        except Exception as exc:
            print(f"breaking policy feed skipped ({src.get('id')}): {exc}", file=sys.stderr)

    out: list[dict] = []
    for it in raw_items:
        pub_dt = parse_time(it.published_at)
        if pub_dt is not None and pub_dt < cutoff:
            continue
        extra = it.extra or {}
        cat = classify_policy_item(it.title, it.summary, extra)
        if not cat:
            continue
        severity = "critical" if re.search(r"\b(?:executive order|prohibit\w*|ban(?:s|ned|ning)?|entity list)\b", f"{it.title} {it.summary}", re.I) else "high"
        jur = [extra["jurisdiction"]] if extra.get("jurisdiction") else []
        vendors = [v for v in (extra.get("issuer"), it.vendor_hint) if v]
        item = _make_item(
            source_url=it.url,
            published_at=pub_dt or ref_now,
            category=cat,
            severity=severity,
            title=it.title,
            summary=it.summary or it.title,
            jurisdiction_scopes=jur,
            affected_vendors_or_models=vendors,
            fallback_ts=ref_now,
        )
        if item:
            out.append(item)

    return out


def edition_known_keys(data_dir: Path, day: dict | None = None) -> tuple[set[str], set[str]]:
    """Return `(url_keys, advisory_ids)` already captured by the morning edition or registers."""
    urls: set[str] = set()
    adv_ids: set[str] = set()

    def record_url(u: str | None) -> None:
        if u:
            uk = url_key(u)
            if uk:
                urls.add(uk)
            adv_ids.update(_extract_advisory_ids(u))

    def record_threat(t: dict) -> None:
        if not isinstance(t, dict):
            return
        record_url(t.get("doc"))
        record_url(t.get("url"))
        for s in t.get("sources") or []:
            if isinstance(s, dict):
                record_url(s.get("url"))
        for val in (t.get("ids") or []) + (t.get("cves") or []):
            adv_ids.update(_extract_advisory_ids(str(val)))

    def record_constraint(c: dict) -> None:
        if not isinstance(c, dict):
            return
        record_url(c.get("url"))
        for s in c.get("sources") or []:
            if isinstance(s, dict):
                record_url(s.get("url"))

    edition = day if day is not None else load_json(data_dir / "latest.json", None)
    if isinstance(edition, dict):
        for t in edition.get("threats") or []:
            record_threat(t)
        cons = edition.get("constraints")
        for c in (cons.get("items") if isinstance(cons, dict) else cons) or []:
            record_constraint(c)
        for ev in edition.get("events") or []:
            if isinstance(ev, dict):
                record_url(ev.get("url"))
                for s in ev.get("sources") or []:
                    if isinstance(s, dict):
                        record_url(s.get("url"))

    threats_reg = load_json(data_dir / "threats.json", None)
    if isinstance(threats_reg, dict):
        for t in threats_reg.get("threats") or []:
            record_threat(t)

    cons_reg = load_json(data_dir / "constraints.json", None)
    if isinstance(cons_reg, dict):
        for c in (cons_reg.get("items") or cons_reg.get("actions") or []):
            record_constraint(c)

    return urls, adv_ids


def prune_items(
    items: list[dict],
    *,
    data_dir: Path,
    day: dict | None = None,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> list[dict]:
    """Deduplicate, drop stale or edition-rolled items, sort deterministically, and cap to MAX_ITEMS."""
    ref_now = now or now_utc()
    cutoff = ref_now - dt.timedelta(hours=window_hours)
    known_urls, known_adv = edition_known_keys(data_dir, day=day)
    by_id: dict[str, dict] = {}

    for item in items:
        if not isinstance(item, dict) or not item.get("id") or not item.get("source_url"):
            continue
        pub_dt = parse_time(item.get("published_at"))
        if pub_dt is None or pub_dt < cutoff:
            continue
        uk = url_key(item["source_url"])
        item_advs = set(_extract_advisory_ids(item["id"], item["source_url"], item.get("title", ""), item.get("summary", "")))
        if (uk and uk in known_urls) or (item_advs & known_adv):
            continue

        prev = by_id.get(item["id"])
        if prev is None:
            by_id[item["id"]] = item
        else:
            prev_rank = (SEVERITY_RANK.get(prev["severity"], 9), -(parse_time(prev["published_at"]) or pub_dt).timestamp())
            cur_rank = (SEVERITY_RANK.get(item["severity"], 9), -pub_dt.timestamp())
            if cur_rank < prev_rank:
                by_id[item["id"]] = item

    ordered = sorted(
        by_id.values(),
        key=lambda x: (
            SEVERITY_RANK.get(x["severity"], 9),
            -(parse_time(x["published_at"]) or ref_now).timestamp(),
            x["id"],
        ),
    )
    return ordered[:MAX_ITEMS]


def attach_radar_refs(items: list[dict], data_dir: Path) -> None:
    """Attach opt-in `radar_refs` metadata to matching breaking items from local `radar.json`."""
    asset = load_json(data_dir / "radar.json", None)
    blips = asset.get("blips") if isinstance(asset, dict) else None
    if not blips:
        for item in items:
            item.pop("radar_refs", None)
        return

    matchers = [(b, radar._compile_blip_matcher(b)) for b in blips]
    volume = asset["volume"]
    for item in items:
        event_proxy = {"title": item.get("title") or "", "summary": item.get("summary") or "", "key": ""}
        hits: list[dict] = []
        seen: set[str] = set()
        for blip, pattern in matchers:
            if blip["slug"] in seen:
                continue
            if radar._blip_matches_event(blip, pattern, event_proxy):
                seen.add(blip["slug"])
                hits.append({
                    "name": blip["name"],
                    "slug": blip["slug"],
                    "quadrant": blip["quadrant"],
                    "ring": blip["ring"],
                    "url": blip["url"],
                    "volume": volume,
                })
        if hits:
            hits.sort(key=lambda h: (radar.RING_ORDER[h["ring"]], h["name"].lower()))
            item["radar_refs"] = hits[:3]
        else:
            item.pop("radar_refs", None)


def write_breaking_if_changed(
    items: list[dict],
    data_dir: Path,
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> bool:
    """Write `data/v1/breaking.json` only if `items` or `window_hours` changed (preserves HTTP ETag)."""
    from .publish import scrub

    path = data_dir / "breaking.json"
    existing = load_json(path, None)
    if (
        isinstance(existing, dict)
        and not schema.problems(existing, SCHEMA_NAME)
        and existing.get("window_hours") == window_hours
        and existing.get("items") == items
    ):
        return False

    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _format_ts(None, now or now_utc()),
        "window_hours": window_hours,
        "items": items,
    }
    scrub(payload)
    if not schema.publishable(payload, SCHEMA_NAME, "breaking.json"):
        raise ValueError("breaking.json failed schema validation")
    write_json(path, payload, compact=True)
    return True


def prune_for_edition(
    day: dict,
    data_dir: Path,
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    now: dt.datetime | None = None,
) -> bool:
    """Prune items from `data/v1/breaking.json` that are already rolled into `day`."""
    existing = load_json(data_dir / "breaking.json", None)
    if not isinstance(existing, dict):
        return False
    pruned = prune_items(
        existing.get("items") or [],
        data_dir=data_dir,
        day=day,
        window_hours=window_hours,
        now=now,
    )
    return write_breaking_if_changed(pruned, data_dir, window_hours=window_hours, now=now)


def run(
    *,
    window_hours: int = DEFAULT_WINDOW_HOURS,
    skip_network: bool = False,
    prune_only: bool = False,
    data_dir: Path | None = None,
    inbox_dir: Path | None = None,
    sources_path: Path | None = None,
    now: dt.datetime | None = None,
) -> tuple[bool, int]:
    """Execute one lightweight intraday breaking sweep and update `breaking.json` if changed."""
    ref_now = now or now_utc()
    d_dir = data_dir or (ROOT / "data" / "v1")
    i_dir = inbox_dir or (ROOT / "inbox" / "x")
    s_path = sources_path or (ROOT / "config" / "sources.json")

    existing = load_json(d_dir / "breaking.json", {})
    candidates: list[dict] = list(existing.get("items") or []) if isinstance(existing, dict) else []

    if not prune_only:
        candidates.extend(collect_x_breaking(i_dir, window_hours=window_hours, now=ref_now))
        if not skip_network:
            sources = load_json(s_path, {})
            candidates.extend(collect_security_breaking(window_hours=window_hours, now=ref_now))
            candidates.extend(collect_changelog_breaking(sources, window_hours=window_hours, now=ref_now))
            candidates.extend(collect_policy_breaking(sources, window_hours=window_hours, now=ref_now))

    final_items = prune_items(candidates, data_dir=d_dir, window_hours=window_hours, now=ref_now)
    attach_radar_refs(final_items, d_dir)
    changed = write_breaking_if_changed(final_items, d_dir, window_hours=window_hours, now=ref_now)
    print(f"breaking: {len(final_items)} item(s) ({'updated' if changed else 'unchanged'})", file=sys.stderr)
    return changed, len(final_items)
