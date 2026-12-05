"""Parser-drift canary for HTML changelog scrapers and Thoughtworks Tech Radar pages.

Verifies every configured HTML changelog parser and all four Radar quadrant pages fetch
cleanly and yield > 0 valid records. Exits non-zero if any source drifts to 0 results.
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import radar
from .collectors import changelogs
from .util import ROOT, fetch, load_json, parse_time

_HEADERS = {"User-Agent": "Mozilla/5.0"}


def check_changelogs(sources: dict, *, fetcher=fetch) -> list[dict]:
    """Verify every HTML changelog parser listed in `sources.json` parses live entries."""
    results: list[dict] = []
    for src in sources.get("feeds", []):
        parser_name = src.get("parser")
        if not parser_name:
            continue
        url = src.get("url") or ""
        try:
            raw = fetcher(url, headers=_HEADERS)
            entries = changelogs.parse_page(parser_name, raw, url)
            valid = [e for e in entries if parse_time(e.get("published")) and e.get("title") and e.get("url")]
            ok = len(valid) > 0
            results.append({
                "id": src["id"],
                "parser": parser_name,
                "ok": ok,
                "count": len(valid),
                "error": None if ok else "parsed 0 valid dated entries",
            })
        except Exception as exc:
            results.append({
                "id": src["id"],
                "parser": parser_name,
                "ok": False,
                "count": 0,
                "error": f"{type(exc).__name__}: {str(exc)[:140]}",
            })
    return results


def check_radar(*, fetcher=fetch) -> dict:
    """Verify the public Radar overview page and all four quadrants return blips."""
    try:
        asset = radar.fetch_radar(fetcher=fetcher)
        by_quadrant = asset.get("summary", {}).get("by_quadrant", {})
        missing = [q for q in radar.QUADRANTS if by_quadrant.get(q, 0) <= 0]
        ok = len(missing) == 0 and len(asset.get("blips") or []) > 0
        return {
            "id": "thoughtworks-tech-radar",
            "parser": "radar",
            "ok": ok,
            "count": len(asset.get("blips") or []),
            "error": None if ok else f"empty quadrant(s): {', '.join(missing)}",
        }
    except Exception as exc:
        return {
            "id": "thoughtworks-tech-radar",
            "parser": "radar",
            "ok": False,
            "count": 0,
            "error": f"{type(exc).__name__}: {str(exc)[:140]}",
        }


def run_checks(*, sources_path: Path | None = None, fetcher=fetch) -> tuple[bool, list[dict]]:
    """Run all parser-drift canary checks and log one status line per check to stderr."""
    sources = load_json(sources_path or (ROOT / "config" / "sources.json"), {})
    results = check_changelogs(sources, fetcher=fetcher)
    results.append(check_radar(fetcher=fetcher))
    all_ok = bool(results) and all(r["ok"] for r in results)

    for r in results:
        status = "OK" if r["ok"] else "FAIL"
        detail = f"{r['count']} entries" if r["ok"] else (r.get("error") or "failed")
        print(f"canary {status:4} | {r['id']} ({r['parser']}): {detail}", file=sys.stderr)
    return all_ok, results


def cli() -> None:
    """CLI entrypoint that exits non-zero when any HTML parser canary fails."""
    all_ok, _ = run_checks()
    if not all_ok:
        raise SystemExit(1)
