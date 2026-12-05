"""Deterministic SDLC stage tagging (`spec`, `build`, `test`, `review`, `deploy`, `operate`, `govern`).

Tags Magpie capabilities and intraday breaking alerts with canonical software lifecycle
stages using topics, item kinds, and word-bounded keyword rules with zero LLM calls.
"""
from __future__ import annotations

import re

STAGES = ("spec", "build", "test", "review", "deploy", "operate", "govern")
MAX_STAGES = 3

_STAGE_RULES: dict[str, re.Pattern[str]] = {
    "spec": re.compile(
        r"\b(?:spec(?:ification)?s?|architecture|rfc\b|design doc|requirements?|"
        r"planning|schema|system instructions?|prompt engineering)\b",
        re.I,
    ),
    "build": re.compile(
        r"\b(?:sdk|cli|ide|coding|agent harness|refactor\w*|framework|compiler|"
        r"tool calling|library|libraries|plugin|code generation)\b",
        re.I,
    ),
    "test": re.compile(
        r"\b(?:test(?:ing|s)?|eval(?:s|uation)?|benchmarks?|mutation testing|"
        r"fuzz(?:ing)?|property[- ]based|qa\b|verif\w*|red team|sandbox\w*)\b",
        re.I,
    ),
    "review": re.compile(
        r"\b(?:code review|pr review|pull request review|static analysis|"
        r"lint(?:er|ing)?|sast\b|audit(?:ing|s)?|diff review)\b",
        re.I,
    ),
    "deploy": re.compile(
        r"\b(?:ci/cd|github actions|deploy\w*|docker|containers?|kubernetes|workers|"
        r"release|rollout|migrat\w*|deprecat\w*|end of life|retir\w*|pricing|caching)\b",
        re.I,
    ),
    "operate": re.compile(
        r"\b(?:inference|serving|latency|throughput|observability|monitoring|tracing|"
        r"telemetry|alerts?|runtime|cve-\d{4}-\d+|ghsa-|malware|exploit\w*|"
        r"supply[- ]chain|incident|outage)\b",
        re.I,
    ),
    "govern": re.compile(
        r"\b(?:policy|regulat\w*|compliance|export control\w*|prohibit\w*|ban(?:s|ned)?|"
        r"sanction\w*|entity list|privacy|zero data retention|zdr\b|licen[cs]e|"
        r"governance|access control)\b",
        re.I,
    ),
}

_TOPIC_MAP: dict[str, tuple[str, ...]] = {
    "coding": ("build",),
    "agents": ("build",),
    "mcp": ("build",),
    "evals": ("test",),
    "infra": ("operate",),
    "local": ("operate",),
}

_CATEGORY_MAP: dict[str, tuple[str, ...]] = {
    "security_cve": ("operate",),
    "api_contract": ("deploy",),
    "pricing_caching": ("deploy",),
    "regulatory_exclusion": ("govern",),
}


def classify_stages(
    title: str,
    summary: str = "",
    *,
    topics: list[str] | None = None,
    kind: str | None = None,
    category: str | None = None,
) -> list[str]:
    """Return up to `MAX_STAGES` canonical SDLC stage names for an event or breaking item."""
    text = f"{title or ''} {summary or ''}".strip()
    matched: set[str] = set()

    for topic in topics or []:
        matched.update(_TOPIC_MAP.get(topic, ()))
    if category:
        matched.update(_CATEGORY_MAP.get(category, ()))
    if kind == "constraint":
        matched.add("govern")

    for stage, pattern in _STAGE_RULES.items():
        if pattern.search(text):
            matched.add(stage)

    return [s for s in STAGES if s in matched][:MAX_STAGES]


def annotate_day(day: dict) -> int:
    """Attach deterministic `sdlc_stages` to events in `day` and return tagged event count."""
    tagged = 0
    for event in day.get("events") or []:
        if not isinstance(event, dict):
            continue
        stages = classify_stages(
            event.get("title") or "",
            event.get("summary") or "",
            topics=event.get("topics"),
            kind=event.get("kind"),
        )
        if stages:
            event["sdlc_stages"] = stages
            tagged += 1
        else:
            event.pop("sdlc_stages", None)
    return tagged
