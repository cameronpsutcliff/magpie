"""Deterministic S-A-B-C-D-F model rankings from Artificial Analysis benchmarks, Magpie editions, and X scout sweeps.

Every score, tier placement, canonical deduplication, public hardware floor, and personal fleet upgrade callout is
computed deterministically by code from structured inputs (never ungrounded LLM guesses).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any

from .util import ROOT, iso, load_json, now_utc, parse_time, write_json

SCHEMA_VERSION = "magpie.rankings/1"
TIERS: tuple[str, ...] = ("S", "A", "B", "C", "D", "F")
TIER_CUTOFFS: tuple[tuple[str, float], ...] = (
    ("S", 86.0),
    ("A", 74.0),
    ("B", 62.0),
    ("C", 50.0),
    ("D", 36.0),
)
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("reasoning_chat", "Reasoning / Chat"),
    ("coding_agents", "Coding & Agents"),
    ("vision", "Vision / Image-to-Text"),
    ("image_gen", "Image Gen"),
    ("audio_voice", "Audio / Voice (TTS / STT)"),
    ("video_gen", "Video Gen"),
    ("embeddings_rag", "Embeddings / RAG"),
    ("edge_local", "Edge / Small Local"),
)
CATEGORY_IDS = {cid for cid, _ in CATEGORIES}

GB_PER_B_4BIT = 0.55
RUNTIME_OVERHEAD = 1.15
USABLE_RAM_SHARE = 0.80

AA_SNAPSHOT_DEFAULT = (
    ROOT.parent / "compound-ai" / "fleet-routing" / "src" / "compound_fleet_routing" / "data" / "aa-snapshot.json"
)
AA_SNAPSHOT_STATE = ROOT / "state" / "aa-snapshot.json"

_QUANT_NOISE_RE = re.compile(
    r"(^|/)(unsloth|bartowski|lmstudio-community|orcarouter|atomicchat|openuncensored|obliteratus|ista-daslab|sc117|sergiogmn|strata-engine|sliderforthewin)/"
    r"|-(gguf|awq|gptq|exl2|exl3|mlx|fp8|fp4|nvfp4|4bit|8bit|abliterated|uncensored|obliterated|ud-gguf|gsq-rco-gguf|cyber-gguf|pi-adapted)\b"
    r"|\b(gguf|exl2|exl3|awq|gptq|abliterated|obliterated|uncensored)\b",
    re.I,
)
_EFFORT_SUFFIX_RE = re.compile(
    r"(?:-(?:xhigh|high|medium|low|max|minimal|non-reasoning|reasoning|default-fallback|preview|instruct|0902|1017|0813|0520))+$"
)


def is_quant_or_finetune(name_or_slug: str) -> bool:
    """True when an entry represents a community quant, repack, or abliterated fine-tune rather than a canonical family."""
    s = (name_or_slug or "").strip()
    if not s:
        return False
    return bool(_QUANT_NOISE_RE.search(s))


def canonical_family_id(slug: str, name: str = "", aliases: dict[str, str] | None = None) -> str:
    """Collapse effort tiers, dated snapshots, and formatting variants into one canonical family id."""
    alias_map = aliases or {}
    for probe in (slug, name):
        key = (probe or "").strip().lower()
        if key in alias_map:
            return alias_map[key]
    raw = (slug or name or "").strip().lower()
    raw = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    prev = None
    while raw != prev:
        prev = raw
        raw = _EFFORT_SUFFIX_RE.sub("", raw)
    return raw or "unknown"


def assign_tier(score: float, doubt_level: int = 0) -> str:
    """Map a 0-100 score deterministically to S-A-B-C-D-F. Doubt level >= 3 caps placement at F."""
    if doubt_level >= 3:
        return "F"
    for tier, cutoff in TIER_CUTOFFS:
        if score >= cutoff:
            return tier
    return "F"


def hardware_floor(
    local_capable: bool,
    params_b: float | None = None,
    vram_gb: float | None = None,
    accelerators: list[str] | None = None,
) -> dict[str, Any]:
    """Compute one concise public minimum hardware floor badge for a model."""
    if not local_capable:
        return {
            "tier_id": "cloud",
            "min_ram_gb": None,
            "estimated_gb": None,
            "badge": "API / Cloud Only",
        }
    est_gb: float | None = None
    if isinstance(vram_gb, (int, float)) and vram_gb > 0:
        est_gb = round(float(vram_gb), 1)
    elif isinstance(params_b, (int, float)) and params_b > 0:
        est_gb = round(float(params_b) * GB_PER_B_4BIT * RUNTIME_OVERHEAD, 1)

    if est_gb is None:
        return {
            "tier_id": "workstation_128gb",
            "min_ram_gb": 128,
            "estimated_gb": None,
            "badge": "Min: 128 GB Studio / Workstation",
        }

    accel = {a.lower() for a in (accelerators or [])}
    if est_gb <= 8 * USABLE_RAM_SHARE:
        badge = "Min: 8 GB / NPU" if "hailo-10h" in accel else "Min: 8 GB Edge"
        return {"tier_id": "edge_8gb", "min_ram_gb": 8, "estimated_gb": est_gb, "badge": badge}
    if est_gb <= 16 * USABLE_RAM_SHARE:
        return {"tier_id": "laptop_16gb", "min_ram_gb": 16, "estimated_gb": est_gb, "badge": "Min: 16 GB MacBook Air"}
    if est_gb <= 32 * USABLE_RAM_SHARE:
        return {"tier_id": "desktop_32gb", "min_ram_gb": 32, "estimated_gb": est_gb, "badge": "Min: 32 GB Mac / GPU"}
    if est_gb <= 64 * USABLE_RAM_SHARE:
        return {"tier_id": "pro_64gb", "min_ram_gb": 64, "estimated_gb": est_gb, "badge": "Min: 64 GB Mac / Pro"}
    if est_gb <= 128 * USABLE_RAM_SHARE:
        return {
            "tier_id": "workstation_128gb",
            "min_ram_gb": 128,
            "estimated_gb": est_gb,
            "badge": "Min: 128 GB Studio / Workstation",
        }
    if est_gb <= 256 * USABLE_RAM_SHARE:
        return {"tier_id": "ultra_256gb", "min_ram_gb": 256, "estimated_gb": est_gb, "badge": "Min: 256 GB Ultra / Studio"}
    return {"tier_id": "cluster_512gb", "min_ram_gb": 512, "estimated_gb": est_gb, "badge": "Min: 512 GB+ Multi-GPU"}


def _ref_date(as_of: str | None) -> dt.date:
    if as_of:
        try:
            return dt.date.fromisoformat(as_of[:10])
        except ValueError:
            pass
    return now_utc().date()


def parse_x_signals(inbox_x_dir: Path, days: int = 30, as_of: str | None = None) -> list[dict[str, Any]]:
    """Read Grokbot Magpie Scout X sweeps from inbox/x/ within the rolling window."""
    if not inbox_x_dir.is_dir():
        return []
    cutoff_date = _ref_date(as_of) - dt.timedelta(days=days)
    seen_urls: set[str] = set()
    out: list[dict[str, Any]] = []
    for path in sorted(inbox_x_dir.glob("*.json"), reverse=True):
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        ran = parse_time(payload.get("ran_at"))
        if ran and ran.date() < cutoff_date:
            continue
        for item in payload.get("items") or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url") or ""
            if not isinstance(url, str) or not url.startswith("https://") or url in seen_urls:
                continue
            seen_urls.add(url)
            posted = parse_time(item.get("posted_at"))
            if posted and posted.date() < cutoff_date:
                continue
            doubt = item.get("doubt") if isinstance(item.get("doubt"), dict) else {}
            try:
                doubt_level = max(0, min(3, int(doubt.get("level") or 0)))
            except (TypeError, ValueError):
                doubt_level = 0
            if doubt.get("community_note"):
                doubt_level = max(doubt_level, 2)
            hints = item.get("ranking_hints") if isinstance(item.get("ranking_hints"), dict) else {}
            reception = item.get("reception") if isinstance(item.get("reception"), dict) else {}
            metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
            out.append(
                {
                    "title": str(item.get("title") or "").strip(),
                    "summary": str(item.get("summary") or "").strip(),
                    "url": url,
                    "handle": str(item.get("handle") or "").strip(),
                    "vendor": str(item.get("vendor") or "").strip(),
                    "kind": str(item.get("kind") or "").strip(),
                    "evidence": str(item.get("evidence") or "").strip(),
                    "links": [u for u in (item.get("links") or []) if isinstance(u, str) and u.startswith("https://")],
                    "posted_at": (posted.date().isoformat() if posted else (ran.date().isoformat() if ran else None)),
                    "likes": int(metrics.get("likes") or 0),
                    "reposts": int(metrics.get("reposts") or 0),
                    "confirmed_by": len(item.get("confirmed_by") or []),
                    "doubt_level": doubt_level,
                    "doubt_note": str(doubt.get("community_note") or doubt.get("pushback") or "").strip(),
                    "sentiment": str(reception.get("sentiment") or "").strip().lower(),
                    "ranking_hints": hints,
                }
            )
    return out


def parse_magpie_evidence(
    data_dir: Path, days: int = 30, as_of: str | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Load recent published Magpie edition events and element index entries."""
    cutoff = (_ref_date(as_of) - dt.timedelta(days=days)).isoformat()
    events: list[dict[str, Any]] = []
    editions = 0
    days_dir = data_dir / "days"
    if days_dir.is_dir():
        for path in sorted(days_dir.glob("*.json"), reverse=True):
            if path.stem < cutoff:
                continue
            day = load_json(path, None)
            if not isinstance(day, dict) or not isinstance(day.get("date"), str):
                continue
            editions += 1
            d_str = day["date"]
            for ev in day.get("events") or []:
                if not isinstance(ev, dict):
                    continue
                brief = ev.get("brief") if isinstance(ev.get("brief"), dict) else {}
                events.append(
                    {
                        "id": ev.get("id"),
                        "key": ev.get("key") or "",
                        "date": d_str,
                        "kind": ev.get("kind") or "",
                        "title": brief.get("headline") or ev.get("title") or "",
                        "raw_title": ev.get("title") or "",
                        "maker": ev.get("maker") or "",
                        "signal": float(ev.get("signal") or 0),
                        "url": ev.get("url") or "",
                        "page_url": ev.get("page_url") or "",
                        "doubt_level": int(((ev.get("doubt") or {}).get("level")) or 0),
                    }
                )
    el_index = load_json(data_dir / "elements" / "index.json", {})
    elements = [e for e in (el_index.get("elements") or []) if isinstance(e, dict)]
    return events, elements, editions


def _build_alias_lookup(cfg: dict[str, Any]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for slug, meta in (cfg.get("aa_family_overrides") or {}).items():
        cid = meta.get("canonical_id") or slug
        aliases[slug.lower()] = cid
        aliases[str(meta.get("name") or "").lower()] = cid
        for al in meta.get("aliases") or []:
            if isinstance(al, str) and al.strip():
                aliases[al.strip().lower()] = cid
    for entry in cfg.get("curated_non_llm_models") or []:
        cid = entry["id"]
        aliases[cid.lower()] = cid
        aliases[str(entry.get("name") or "").lower()] = cid
        for al in entry.get("aliases") or []:
            if isinstance(al, str) and al.strip():
                aliases[al.strip().lower()] = cid
    return aliases


def _match_terms_for(cid: str, name: str, aliases: list[str] | None) -> list[str]:
    terms: list[str] = []
    for raw in [cid.replace("-", " "), name, *(aliases or [])]:
        t = (raw or "").strip().lower()
        if len(t) >= 4 and t not in terms:
            terms.append(t)
    return terms


def _text_matches_family(text: str, terms: list[str]) -> bool:
    low = text.lower()
    for t in terms:
        if len(t) <= 6:
            if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", low):
                return True
        elif t in low:
            return True
    return False


def _collect_family_evidence(
    cid: str,
    name: str,
    aliases: list[str] | None,
    x_signals: list[dict[str, Any]],
    magpie_events: list[dict[str, Any]],
    elements: list[dict[str, Any]],
) -> dict[str, Any]:
    terms = _match_terms_for(cid, name, aliases)
    matched_x: list[dict[str, Any]] = []
    for x in x_signals:
        hint_family = str((x.get("ranking_hints") or {}).get("model_family") or "").strip().lower()
        blob = " ".join([x["title"], x["summary"], *x["links"]])
        if (hint_family and hint_family == cid) or _text_matches_family(blob, terms):
            matched_x.append(x)

    matched_events: list[dict[str, Any]] = []
    quant_count = 0
    seen_event_dates: set[str] = set()
    for ev in magpie_events:
        blob = f"{ev['key']} {ev['raw_title']} {ev['title']}"
        if _text_matches_family(blob, terms):
            if is_quant_or_finetune(ev["key"]) or is_quant_or_finetune(ev["raw_title"]):
                quant_count += 1
                continue
            dedupe = f"{ev['date']}:{ev['id']}"
            if dedupe not in seen_event_dates:
                seen_event_dates.add(dedupe)
                matched_events.append(ev)

    matched_element = None
    for el in elements:
        blob = f"{el.get('key', '')} {el.get('name', '')}"
        if _text_matches_family(blob, terms):
            if is_quant_or_finetune(el.get("key", "")) or is_quant_or_finetune(el.get("name", "")):
                quant_count += 1
            elif matched_element is None:
                matched_element = el

    doubt_levels = [x["doubt_level"] for x in matched_x] + [ev["doubt_level"] for ev in matched_events]
    max_doubt = max(doubt_levels) if doubt_levels else 0
    doubt_note = next((x["doubt_note"] for x in matched_x if x["doubt_level"] >= 2 and x["doubt_note"]), None)

    pos_x = sum(1 for x in matched_x if x["sentiment"] == "positive" or x["likes"] >= 500)
    neg_x = sum(1 for x in matched_x if x["doubt_level"] >= 2 or x["sentiment"] == "negative")
    magpie_bonus = min(25.0, len(matched_events) * 8.0 + min(3, quant_count) * 2.0 + (5.0 if matched_element else 0.0))
    x_bonus = min(25.0, pos_x * 6.0 + min(3, len(matched_x)) * 3.0) - (25.0 if max_doubt >= 2 else neg_x * 10.0)
    evidence_score = max(0.0, min(100.0, round(50.0 + magpie_bonus + x_bonus, 1)))

    links: list[dict[str, str]] = []
    if matched_element and matched_element.get("slug"):
        links.append(
            {
                "kind": "element",
                "label": f"Magpie element: {matched_element.get('name') or name}",
                "url": f"/magpie/e/{matched_element['slug']}",
                "date": str(matched_element.get("last_seen") or ""),
            }
        )
    for ev in sorted(matched_events, key=lambda e: (e["date"], e["signal"]), reverse=True)[:2]:
        u = ev.get("page_url") or ev.get("url")
        if u:
            links.append(
                {
                    "kind": "magpie",
                    "label": f"Edition {ev['date']}: {ev['title'][:80]}",
                    "url": u,
                    "date": ev["date"],
                }
            )
    for x in sorted(matched_x, key=lambda item: item["likes"], reverse=True)[:2]:
        links.append(
            {
                "kind": "x",
                "label": f"X ({x['handle']}): {x['title'][:76]}",
                "url": x["url"],
                "date": str(x.get("posted_at") or ""),
            }
        )

    return {
        "evidence_score": evidence_score,
        "magpie_mentions": len(matched_events),
        "x_mentions": len(matched_x),
        "quant_variants_collapsed": quant_count,
        "doubt_level": max_doubt,
        "doubt_note": doubt_note,
        "links": links,
    }


def _resolve_aa_snapshot_path(aa_snapshot_path: Path | None) -> Path | None:
    for candidate in (aa_snapshot_path, AA_SNAPSHOT_DEFAULT, AA_SNAPSHOT_STATE):
        if candidate is not None and candidate.exists():
            return candidate
    return None


def _aa_domain_mean(ev: dict[str, Any]) -> float | None:
    vals = [
        float(ev[k])
        for k in (
            "artificial_analysis_finance_and_accounting_index",
            "artificial_analysis_strategy_and_ops_index",
            "artificial_analysis_legal_index",
            "artificial_analysis_healthcare_and_medical_index",
            "artificial_analysis_economics_index",
        )
        if isinstance(ev.get(k), (int, float))
    ]
    return sum(vals) / len(vals) if vals else None


def _pricing_summary(pricing: dict[str, Any]) -> str:
    pin = pricing.get("price_1m_input_tokens")
    pout = pricing.get("price_1m_output_tokens")
    if isinstance(pin, (int, float)) and isinstance(pout, (int, float)):
        if pin == 0 and pout == 0:
            return "$0.00 / 1M tokens"
        return f"${pin:g} in / ${pout:g} out per 1M"
    return "Subscription / API"


def _is_recent(release_date: str | None, ref: dt.date, days: int = 30) -> bool:
    if not release_date:
        return False
    try:
        rel = dt.date.fromisoformat(release_date[:10])
    except ValueError:
        return False
    return (ref - rel).days <= days


def _select_aa_families(
    aa_models: dict[str, dict[str, Any]],
    cfg: dict[str, Any],
    aliases: dict[str, str],
) -> list[dict[str, Any]]:
    overrides = cfg.get("aa_family_overrides") or {}
    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for slug, row in aa_models.items():
        if is_quant_or_finetune(slug) or is_quant_or_finetune(row.get("name", "")):
            continue
        ev = row.get("evaluations") or {}
        intel = ev.get("artificial_analysis_intelligence_index")
        if not isinstance(intel, (int, float)):
            continue
        cid = canonical_family_id(slug, row.get("name", ""), aliases)
        # Only keep AA models in the curated family roster so we never dump uncurated clutter.
        if slug not in overrides and cid not in overrides:
            continue
        grouped.setdefault(cid, []).append((slug, row))

    selected: list[dict[str, Any]] = []
    for cid, entries in grouped.items():
        # Pick the highest intelligence variant (tie-break by slug matching cid, then newer release).
        entries.sort(
            key=lambda item: (
                float((item[1].get("evaluations") or {}).get("artificial_analysis_intelligence_index") or 0),
                1 if item[0] == cid else 0,
                str(item[1].get("release_date") or ""),
            ),
            reverse=True,
        )
        best_slug, best_row = entries[0]
        meta = overrides.get(best_slug) or overrides.get(cid) or {}
        selected.append(
            {
                "id": meta.get("canonical_id") or cid,
                "aa_slug": best_slug,
                "row": best_row,
                "meta": meta,
                "collapsed_variants": len(entries),
            }
        )
    return selected


def filter_models(
    models: list[dict[str, Any]],
    *,
    deployment: str = "all",
    weights: str = "all",
    category: str = "all",
    query: str = "",
) -> list[dict[str, Any]]:
    """Deterministic filter predicate matching the frontend #rankings controls."""
    q = query.strip().lower()
    out: list[dict[str, Any]] = []
    for m in models:
        if deployment == "local" and not m.get("local_capable"):
            continue
        if deployment == "frontier_api" and m.get("local_capable"):
            continue
        if deployment == "free" and not (m.get("free_tier") or m.get("open_weights")):
            continue
        if weights == "open" and not m.get("open_weights"):
            continue
        if weights == "proprietary" and m.get("open_weights"):
            continue
        if category != "all" and category not in (m.get("categories") or []):
            continue
        if q:
            haystack = " ".join(
                [
                    str(m.get("name") or ""),
                    str(m.get("creator") or ""),
                    str(m.get("id") or ""),
                    str(m.get("license") or ""),
                    str((m.get("hardware") or {}).get("badge") or ""),
                    " ".join(m.get("categories") or []),
                ]
            ).lower()
            if q not in haystack:
                continue
        out.append(m)
    return out


def evaluate_fleet(
    models: list[dict[str, Any]],
    hardware_cfg: dict[str, Any],
    fleet_aliases: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate ranked local-capable models against each fleet hardware envelope."""
    model_by_id = {m["id"]: m for m in models}
    profiles = hardware_cfg.get("fleet_profiles") or []
    aliases = fleet_aliases or {}
    advice_list: list[dict[str, Any]] = []

    for prof in profiles:
        pid = str(prof["id"])
        usable = float(prof.get("usable_memory_gb") or (float(prof.get("memory_gb") or 0) * USABLE_RAM_SHARE))
        bw = float(prof.get("bandwidth_gbs") or 100)
        node_accels = {a.lower() for a in (prof.get("accelerators") or [])}
        node_cats = list(prof.get("categories") or [])
        current = list(prof.get("current_models") or [])
        baseline_by_cat: dict[str, dict[str, Any]] = {}
        current_ids = {c.get("id") for c in current if c.get("id")}
        for c in current:
            cat = c.get("category")
            if not cat:
                continue
            live_m = model_by_id.get(str(c.get("id") or ""))
            live_score = (
                float((live_m.get("category_scores") or {}).get(cat) or live_m.get("overall_score") or c.get("baseline_score") or 0)
                if live_m
                else float(c.get("baseline_score") or 0)
            )
            entry = {**c, "effective_score": live_score}
            if cat not in baseline_by_cat or live_score > baseline_by_cat[cat]["effective_score"]:
                baseline_by_cat[cat] = entry

        swaps: list[dict[str, Any]] = []
        tests: list[dict[str, Any]] = []
        adds_by_cat: dict[str, dict[str, Any]] = {}
        for m in models:
            if not m.get("local_capable"):
                continue
            hw = m.get("hardware") or {}
            est_gb = hw.get("estimated_gb")
            if not isinstance(est_gb, (int, float)) or est_gb > usable:
                continue
            m_accels = {a.lower() for a in (m.get("accelerators") or ["cuda", "metal", "cpu"])}
            if node_accels and not (node_accels & m_accels):
                continue
            m_cats = list(m.get("categories") or [])
            primary_cat = m_cats[0] if m_cats else None
            shared_cats = [c for c in node_cats if c in m_cats]
            if not shared_cats or m["id"] in current_ids:
                continue

            active_b = m.get("active_params_b") or m.get("params_b")
            active_gb = (float(active_b) * GB_PER_B_4BIT) if isinstance(active_b, (int, float)) and active_b > 0 else float(est_gb)
            est_tps = max(1, round(bw / max(0.5, active_gb)))
            cat_label = dict(CATEGORIES).get(primary_cat or "", primary_cat or "")

            # Check swap or test_alongside against an existing baseline whose primary modality matches directly.
            matched_swap_cat = next((c for c in shared_cats if c in baseline_by_cat and c == primary_cat), None)
            if matched_swap_cat:
                baseline = baseline_by_cat[matched_swap_cat]
                cand_score = float((m.get("category_scores") or {}).get(matched_swap_cat) or m.get("overall_score") or 0)
                base_score = float(baseline["effective_score"])
                delta = round(cand_score - base_score, 1)
                if delta >= 5.0:
                    is_pinned = bool(baseline.get("pinned"))
                    slot_name = str(baseline.get("slot") or dict(CATEGORIES).get(matched_swap_cat, matched_swap_cat))
                    if is_pinned:
                        tests.append(
                            {
                                "model_id": m["id"],
                                "model_name": m["name"],
                                "tier": (m.get("category_tiers") or {}).get(matched_swap_cat, m["tier"]),
                                "category": matched_swap_cat,
                                "category_label": dict(CATEGORIES).get(matched_swap_cat, matched_swap_cat),
                                "action": "test",
                                "posture": "test_alongside",
                                "slot": slot_name,
                                "install_hint": m.get("install_hint"),
                                "replaces": baseline["name"],
                                "candidate_score": round(cand_score, 1),
                                "score_delta": delta,
                                "estimated_gb": float(est_gb),
                                "estimated_tps": est_tps,
                                "reason": (
                                    f"Test alongside pinned {baseline['name']} for deeper jobs "
                                    f"({cand_score:.1f} vs {base_score:.1f}, {est_gb:g} GB of {usable:g} GB usable, ~{est_tps} tok/s)."
                                ),
                            }
                        )
                    else:
                        swaps.append(
                            {
                                "model_id": m["id"],
                                "model_name": m["name"],
                                "tier": (m.get("category_tiers") or {}).get(matched_swap_cat, m["tier"]),
                                "category": matched_swap_cat,
                                "category_label": dict(CATEGORIES).get(matched_swap_cat, matched_swap_cat),
                                "action": "swap",
                                "posture": "swap",
                                "slot": slot_name,
                                "install_hint": m.get("install_hint"),
                                "replaces": baseline["name"],
                                "candidate_score": round(cand_score, 1),
                                "score_delta": delta,
                                "estimated_gb": float(est_gb),
                                "estimated_tps": est_tps,
                                "reason": (
                                    f"{m['name']} ({cand_score:.1f}) outperforms {baseline['name']} "
                                    f"({base_score:.1f}) by +{delta:.1f} pts within {usable:g} GB usable RAM."
                                ),
                            }
                        )
                continue

            # Otherwise consider adding to an unallocated primary category on this node.
            if primary_cat and primary_cat in shared_cats and primary_cat not in baseline_by_cat:
                cand_score = float((m.get("category_scores") or {}).get(primary_cat) or m.get("overall_score") or 0)
                min_add_score = 54.0 if usable >= 100.0 else 68.0
                if cand_score < min_add_score:
                    continue
                item = {
                    "model_id": m["id"],
                    "model_name": m["name"],
                    "tier": (m.get("category_tiers") or {}).get(primary_cat, m["tier"]),
                    "category": primary_cat,
                    "category_label": cat_label,
                    "action": "add",
                    "posture": "unlock",
                    "slot": cat_label,
                    "install_hint": m.get("install_hint"),
                    "replaces": None,
                    "candidate_score": round(cand_score, 1),
                    "score_delta": round(cand_score, 1),
                    "estimated_gb": float(est_gb),
                    "estimated_tps": est_tps,
                    "reason": (
                        f"Unlocks {cat_label} ({est_gb:g} GB of {usable:g} GB usable) at ~{est_tps} tok/s."
                    ),
                }
                prev = adds_by_cat.get(primary_cat)
                if prev is None or (item["candidate_score"], item["estimated_gb"]) > (prev["candidate_score"], prev["estimated_gb"]):
                    adds_by_cat[primary_cat] = item

        swaps.sort(key=lambda u: (-u["score_delta"], -u["candidate_score"], u["estimated_gb"], u["model_name"]))
        tests.sort(key=lambda u: (-u["score_delta"], -u["candidate_score"], u["estimated_gb"], u["model_name"]))
        adds = sorted(adds_by_cat.values(), key=lambda u: (-u["candidate_score"], -u["estimated_gb"], u["model_name"]))
        upgrades = (swaps + tests + adds)[:4]
        advice_list.append(
            {
                "id": pid,
                "label": aliases.get(pid) or prof.get("label") or pid,
                "hardware": prof.get("hardware") or "",
                "memory_gb": prof.get("memory_gb"),
                "usable_memory_gb": usable,
                "bandwidth_gbs": prof.get("bandwidth_gbs"),
                "npu_tops": prof.get("npu_tops"),
                "role": prof.get("role") or "",
                "current_models": current,
                "upgrades": upgrades,
            }
        )
    return advice_list


def build_rankings(
    data_dir: Path,
    state_dir: Path,
    aa_snapshot_path: Path | None = None,
    as_of: str | None = None,
    fleet_aliases: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the full deterministic magpie.rankings/1 payload."""
    cfg = load_json(ROOT / "config/rankings.json", {})
    hw_cfg = load_json(ROOT / "config/hardware.json", {})
    snap_path = _resolve_aa_snapshot_path(aa_snapshot_path)
    snap = load_json(snap_path, {}) if snap_path else {}
    aa_models = snap.get("models") if isinstance(snap.get("models"), dict) else {}

    ref = _ref_date(as_of)
    ref_iso = ref.isoformat()
    aliases = _build_alias_lookup(cfg)
    x_signals = parse_x_signals(ROOT / "inbox/x", days=30, as_of=ref_iso)
    magpie_events, elements, editions_scanned = parse_magpie_evidence(data_dir, days=30, as_of=ref_iso)

    aa_selected = _select_aa_families(aa_models, cfg, aliases)
    frontier_intel = max(
        [65.0]
        + [
            float((item["row"].get("evaluations") or {}).get("artificial_analysis_intelligence_index") or 0)
            for item in aa_selected
        ]
    )
    frontier_eng = max(
        [73.0]
        + [
            float(
                (item["row"].get("evaluations") or {}).get("artificial_analysis_coding_index")
                or (item["row"].get("evaluations") or {}).get("artificial_analysis_engineering_index")
                or 0
            )
            for item in aa_selected
        ]
    )
    edge_intel_ceiling = max(
        [25.0]
        + [
            float((item["row"].get("evaluations") or {}).get("artificial_analysis_intelligence_index") or 0)
            for item in aa_selected
            if "edge_local" in (item["meta"].get("categories") or [])
        ]
    )

    ranked: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for item in aa_selected:
        cid = item["id"]
        seen_ids.add(cid)
        row = item["row"]
        meta = item["meta"]
        ev = row.get("evaluations") or {}
        pr = row.get("pricing") or {}
        name = str(meta.get("name") or row.get("name") or cid)
        creator = str(meta.get("creator") or (row.get("model_creator") or {}).get("name") or "Unknown")
        cats = [c for c in (meta.get("categories") or ["reasoning_chat"]) if c in CATEGORY_IDS]

        intel = float(ev.get("artificial_analysis_intelligence_index") or 0)
        eng_raw = ev.get("artificial_analysis_coding_index") or ev.get("artificial_analysis_engineering_index")
        eng = float(eng_raw) if isinstance(eng_raw, (int, float)) else intel
        dom_mean = _aa_domain_mean(ev)
        tps = row.get("median_output_tokens_per_second")
        ttft = row.get("median_time_to_first_token_seconds")

        norm_intel = min(100.0, (intel / frontier_intel) * 94.0)
        norm_eng = min(100.0, (eng / frontier_eng) * 94.0)
        norm_dom = min(100.0, ((dom_mean if dom_mean is not None else intel) / frontier_intel) * 94.0)
        speed_score = min(100.0, (float(tps) / 160.0) * 100.0) if isinstance(tps, (int, float)) and tps > 0 else 50.0

        ev_info = _collect_family_evidence(cid, name, meta.get("aliases"), x_signals, magpie_events, elements)
        ev_score = ev_info["evidence_score"]

        cat_scores: dict[str, float] = {}
        for c in cats:
            if c == "coding_agents":
                cat_scores[c] = round(0.50 * norm_eng + 0.30 * norm_intel + 0.10 * speed_score + 0.10 * ev_score, 1)
            elif c == "vision":
                cat_scores[c] = round(0.64 * norm_intel + 0.18 * norm_eng + 0.08 * speed_score + 0.10 * ev_score, 1)
            elif c == "edge_local":
                norm_edge = min(100.0, (intel / edge_intel_ceiling) * 92.0)
                active_b = float(meta.get("active_params_b") or meta.get("params_b") or 12.0)
                eff_score = max(45.0, min(100.0, 100.0 - active_b * 1.4))
                cat_scores[c] = round(0.60 * norm_edge + 0.22 * eff_score + 0.10 * speed_score + 0.08 * ev_score, 1)
            else:
                cat_scores[c] = round(0.72 * norm_intel + 0.14 * norm_dom + 0.06 * speed_score + 0.08 * ev_score, 1)

        overall_score = round(0.72 * norm_intel + 0.14 * norm_dom + 0.06 * speed_score + 0.08 * ev_score, 1)
        doubt_lvl = int(ev_info["doubt_level"])
        tier = assign_tier(overall_score, doubt_lvl)
        cat_tiers = {c: assign_tier(sc, doubt_lvl) for c, sc in cat_scores.items()}

        local_capable = bool(meta.get("local_capable"))
        open_weights = bool(meta.get("open_weights"))
        params_b = meta.get("params_b")
        active_params_b = meta.get("active_params_b")
        accels = list(meta.get("accelerators") or (["cuda", "metal", "cpu"] if local_capable else ["cloud"]))
        hw = hardware_floor(local_capable, params_b=params_b, vram_gb=meta.get("vram_gb"), accelerators=accels)

        tps_str = f"{int(round(tps))} tok/s" if isinstance(tps, (int, float)) and tps > 0 else "n/a tok/s"
        just = (
            f"AA Intelligence {intel:g} (Engineering {eng:g}), {tps_str}, "
            f"collapsed {item['collapsed_variants']} AA variant(s), "
            f"{ev_info['magpie_mentions']} Magpie and {ev_info['x_mentions']} X signal(s)."
        )

        links = [
            {
                "kind": "benchmark",
                "label": f"Artificial Analysis: {name}",
                "url": f"https://artificialanalysis.ai/models/{item['aa_slug']}",
                "date": str(snap.get("fetched_at") or "")[:10],
            },
            *ev_info["links"],
        ]

        ranked.append(
            {
                "id": cid,
                "name": name,
                "creator": creator,
                "tier": tier,
                "overall_score": overall_score,
                "categories": cats,
                "category_scores": cat_scores,
                "category_tiers": cat_tiers,
                "deployment": "local" if local_capable else "frontier_api",
                "local_capable": local_capable,
                "open_weights": open_weights,
                "free_tier": bool(meta.get("free_tier") or open_weights),
                "license": str(meta.get("license") or ("Open Weights" if open_weights else "Proprietary API")),
                "pricing_summary": "Open weights (local free)" if open_weights else _pricing_summary(pr),
                "price_1m_input": float(pr["price_1m_input_tokens"]) if isinstance(pr.get("price_1m_input_tokens"), (int, float)) else None,
                "price_1m_output": float(pr["price_1m_output_tokens"]) if isinstance(pr.get("price_1m_output_tokens"), (int, float)) else None,
                "tps": round(float(tps), 1) if isinstance(tps, (int, float)) else None,
                "ttft_s": round(float(ttft), 2) if isinstance(ttft, (int, float)) else None,
                "params_b": float(params_b) if isinstance(params_b, (int, float)) else None,
                "active_params_b": float(active_params_b) if isinstance(active_params_b, (int, float)) else None,
                "accelerators": accels,
                "hardware": hw,
                "install_hint": meta.get("install_hint"),
                "release_date": row.get("release_date"),
                "is_new": _is_recent(row.get("release_date"), ref, days=21),
                "justification": just,
                "score_components": {
                    "benchmark": round(norm_intel, 1),
                    "engineering": round(norm_eng, 1),
                    "speed": round(speed_score, 1),
                    "evidence": round(ev_score, 1),
                },
                "doubt_level": doubt_lvl,
                "doubt_note": ev_info["doubt_note"],
                "magpie_mentions": ev_info["magpie_mentions"],
                "x_mentions": ev_info["x_mentions"],
                "quant_variants_collapsed": ev_info["quant_variants_collapsed"],
                "evidence_links": links,
            }
        )

    for entry in cfg.get("curated_non_llm_models") or []:
        cid = entry["id"]
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        cats = [c for c in (entry.get("categories") or []) if c in CATEGORY_IDS]
        ev_info = _collect_family_evidence(
            cid,
            entry["name"],
            entry.get("aliases"),
            x_signals,
            magpie_events,
            elements,
        )
        bench = float(entry.get("benchmark_score") or 50.0)
        ev_score = ev_info["evidence_score"]
        overall_score = round(0.85 * bench + 0.15 * ev_score, 1)
        doubt_lvl = int(ev_info["doubt_level"])
        tier = assign_tier(overall_score, doubt_lvl)
        cat_scores = {c: overall_score for c in cats}
        cat_tiers = {c: tier for c in cats}
        local_capable = bool(entry.get("local_capable"))
        open_weights = bool(entry.get("open_weights"))
        accels = list(entry.get("accelerators") or (["cuda", "metal", "cpu"] if local_capable else ["cloud"]))
        hw = hardware_floor(
            local_capable,
            params_b=entry.get("params_b"),
            vram_gb=entry.get("vram_gb"),
            accelerators=accels,
        )
        links: list[dict[str, str]] = []
        if isinstance(entry.get("url"), str) and entry["url"].startswith("https://"):
            links.append(
                {
                    "kind": "benchmark",
                    "label": f"Reference: {entry['name']}",
                    "url": entry["url"],
                    "date": str(entry.get("release_date") or ""),
                }
            )
        links.extend(ev_info["links"])
        just = (
            f"{entry.get('benchmark_basis') or 'Published modality benchmark'} (base {bench:g}), "
            f"{ev_info['magpie_mentions']} Magpie and {ev_info['x_mentions']} X signal(s)."
        )
        ranked.append(
            {
                "id": cid,
                "name": entry["name"],
                "creator": entry["creator"],
                "tier": tier,
                "overall_score": overall_score,
                "categories": cats,
                "category_scores": cat_scores,
                "category_tiers": cat_tiers,
                "deployment": "local" if local_capable else "frontier_api",
                "local_capable": local_capable,
                "open_weights": open_weights,
                "free_tier": bool(entry.get("free_tier") or open_weights),
                "license": str(entry.get("license") or ("Open Weights" if open_weights else "Proprietary API")),
                "pricing_summary": str(entry.get("pricing_summary") or ("Open weights (local free)" if open_weights else "API")),
                "price_1m_input": None,
                "price_1m_output": None,
                "tps": None,
                "ttft_s": None,
                "params_b": entry.get("params_b"),
                "active_params_b": entry.get("active_params_b"),
                "accelerators": accels,
                "hardware": hw,
                "install_hint": entry.get("install_hint"),
                "release_date": entry.get("release_date"),
                "is_new": _is_recent(entry.get("release_date"), ref, days=21),
                "justification": just,
                "score_components": {
                    "benchmark": round(bench, 1),
                    "engineering": None,
                    "speed": None,
                    "evidence": round(ev_score, 1),
                },
                "doubt_level": doubt_lvl,
                "doubt_note": ev_info["doubt_note"],
                "magpie_mentions": ev_info["magpie_mentions"],
                "x_mentions": ev_info["x_mentions"],
                "quant_variants_collapsed": ev_info["quant_variants_collapsed"],
                "evidence_links": links,
            }
        )

    ranked.sort(key=lambda m: (-m["overall_score"], m["name"].lower()))
    fleet_advisor = evaluate_fleet(ranked, hw_cfg, fleet_aliases=fleet_aliases)

    return {
        "schema": SCHEMA_VERSION,
        "updated": ref_iso,
        "generated_at": iso(now_utc()),
        "sources": {
            "aa_fetched_at": snap.get("fetched_at"),
            "aa_model_count": len(aa_models),
            "x_sweeps_scanned": len(list((ROOT / "inbox/x").glob("*.json"))) if (ROOT / "inbox/x").is_dir() else 0,
            "editions_scanned": editions_scanned,
        },
        "tiers": list(TIERS),
        "tier_cutoffs": {t: int(c) for t, c in TIER_CUTOFFS} | {"F": 0},
        "categories": [{"id": cid, "label": label} for cid, label in CATEGORIES],
        "models": ranked,
        "fleet_advisor": fleet_advisor,
        "methodology": (
            "Deterministic placement combining Artificial Analysis language benchmarks, curated modality baselines, "
            "published Magpie editions, and Grokbot X scout sweeps (with Community Note / doubt penalties). "
            "Effort variants and Hugging Face quant repacks collapse into canonical families. Local hardware floors "
            "reserve 20% memory headroom for KV cache and runtime overhead."
        ),
    }


def refresh(
    data_dir: Path,
    state_dir: Path,
    aa_snapshot_path: Path | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Build, scrub, schema-validate, and publish data/v1/rankings.json. Never raises during daily publish."""
    try:
        from .publish import scrub
        from .schema import publishable

        payload = build_rankings(data_dir, state_dir, aa_snapshot_path=aa_snapshot_path, as_of=as_of)
        scrub(payload)
        valid = publishable(payload, "rankings.schema.json", "rankings.json")
        if valid:
            write_json(Path(data_dir) / "rankings.json", payload, compact=True)
        return {
            "models": len(payload["models"]) if valid else "not published: failed its schema",
            "fleet_nodes": len(payload["fleet_advisor"]),
        }
    except (Exception, SystemExit) as ex:
        print(f"rankings not updated: {type(ex).__name__}: {str(ex)[:160]}", file=sys.stderr)
        return {"error": type(ex).__name__}


def run(aa_snapshot: str | None = None, show_fleet: bool = False, as_of: str | None = None) -> None:
    """CLI entry point: rebuild data/v1/rankings.json and optionally print the personal fleet advisor summary."""
    from .publish import DATA, STATE

    snap = Path(aa_snapshot).expanduser() if aa_snapshot else None
    result = refresh(DATA, STATE, aa_snapshot_path=snap, as_of=as_of)
    print(f"rankings: {result}", file=sys.stderr)
    if show_fleet:
        local_cfg = load_json(ROOT / "config/fleet.local.json", {})
        aliases = local_cfg.get("aliases") if isinstance(local_cfg, dict) else None
        payload = build_rankings(DATA, STATE, aa_snapshot_path=snap, as_of=as_of, fleet_aliases=aliases)
        for node in payload["fleet_advisor"]:
            print(f"\n[{node['id']}] {node['label']} ({node['usable_memory_gb']} GB usable)")
            if not node["upgrades"]:
                print("  No higher-scoring local swaps within envelope.")
            for u in node["upgrades"]:
                print(
                    f"  - {u['action'].upper()}: {u['model_name']} [{u['tier']} {u['candidate_score']}] "
                    f"({u['estimated_gb']} GB, ~{u['estimated_tps']} tok/s) -> {u['reason']}"
                )
