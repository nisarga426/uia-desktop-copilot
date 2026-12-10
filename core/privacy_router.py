"""Deterministic 3-Tier Hybrid Privacy Router (Blocked / Private / General)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Iterable

from config.settings import EXCLUDED_APPS_PATH, PRIVATE_APPS_PATH


class PrivacyTier(str, Enum):
    """Privacy classification tiers for extracted window or document context."""

    TIER_1_BLOCKED = "TIER_1_BLOCKED"
    TIER_2_PRIVATE = "TIER_2_PRIVATE"
    TIER_3_GENERAL = "TIER_3_GENERAL"


@dataclass(frozen=True)
class RoutingDecision:
    """Result of deterministic privacy classification."""

    tier: PrivacyTier
    reasons: list[str] = field(default_factory=list)
    detected_pii_types: list[str] = field(default_factory=list)
    allow_read: bool = True
    allow_cloud: bool = False


@dataclass(frozen=True)
class _RuleSet:
    process_names: set[str]
    url_domains: list[str]
    title_patterns: list[re.Pattern[str]]


# Deterministic PII detection patterns (Tier 2 triggers)
_PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "phone": re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\d)"),
    "card_number": re.compile(r"(?<!\d)(?:\d{4}[\s-]?){3}\d{4}(?!\d)"),
    "ssn_like": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "aadhaar_like": re.compile(r"\b\d{4}\s\d{4}\s\d{4}\b"),
    "pan_like": re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),
}


def _load_ruleset(path: Path) -> _RuleSet:
    """Load process names, domains, and compiled title regexes from JSON."""
    if not path.exists():
        return _RuleSet(process_names=set(), url_domains=[], title_patterns=[])

    raw = json.loads(path.read_text(encoding="utf-8"))
    processes = {str(p).strip().lower() for p in raw.get("process_names", []) if p}
    domains = [str(d).strip().lower() for d in raw.get("url_domains", []) if d]
    patterns = [re.compile(str(pat)) for pat in raw.get("title_patterns", []) if pat]
    return _RuleSet(process_names=processes, url_domains=domains, title_patterns=patterns)


def detect_pii(text: str) -> list[str]:
    """Return a sorted list of PII categories found in the given text."""
    if not text:
        return []
    found = [label for label, regex in _PII_PATTERNS.items() if regex.search(text)]
    return sorted(found)


def _matches_domain(url_or_text: str, domains: Iterable[str]) -> str | None:
    """Check if any configured domain appears in the URL or title hint."""
    lowered = url_or_text.lower()
    for domain in domains:
        if domain in lowered:
            return domain
    return None


def classify_metadata(
    process_name: str,
    window_title: str,
    url_hint: str | None = None,
    excluded_path: Path = EXCLUDED_APPS_PATH,
    private_path: Path = PRIVATE_APPS_PATH,
) -> RoutingDecision:
    """Classify window metadata BEFORE walking the UIA tree.

    If Tier 1 (Blocked) matches, `allow_read` is False so the UIA reader
    never inspects child controls or text.
    """
    proc = (process_name or "").strip().lower()
    title = window_title or ""
    url = url_hint or ""
    combined_url = f"{url} {title}".strip()

    excluded = _load_ruleset(excluded_path)
    tier1_reasons: list[str] = []

    if proc and proc in excluded.process_names:
        tier1_reasons.append(f"excluded_process:{proc}")
    matched_excl_domain = _matches_domain(combined_url, excluded.url_domains)
    if matched_excl_domain:
        tier1_reasons.append(f"excluded_domain:{matched_excl_domain}")
    for pat in excluded.title_patterns:
        if pat.search(title):
            tier1_reasons.append("excluded_title_pattern")
            break

    if tier1_reasons:
        return RoutingDecision(
            tier=PrivacyTier.TIER_1_BLOCKED,
            reasons=tier1_reasons,
            allow_read=False,
            allow_cloud=False,
        )

    private = _load_ruleset(private_path)
    tier2_reasons: list[str] = []

    if proc and proc in private.process_names:
        tier2_reasons.append(f"private_process:{proc}")
    matched_priv_domain = _matches_domain(combined_url, private.url_domains)
    if matched_priv_domain:
        tier2_reasons.append(f"private_domain:{matched_priv_domain}")
    for pat in private.title_patterns:
        if pat.search(title):
            tier2_reasons.append("private_title_pattern")
            break

    if tier2_reasons:
        return RoutingDecision(
            tier=PrivacyTier.TIER_2_PRIVATE,
            reasons=tier2_reasons,
            allow_read=True,
            allow_cloud=False,
        )

    return RoutingDecision(
        tier=PrivacyTier.TIER_3_GENERAL,
        reasons=["default_general"],
        allow_read=True,
        allow_cloud=True,
    )


def classify_context(
    process_name: str,
    window_title: str,
    text_content: str = "",
    url_hint: str | None = None,
    manual_private: bool = False,
    excluded_path: Path = EXCLUDED_APPS_PATH,
    private_path: Path = PRIVATE_APPS_PATH,
) -> RoutingDecision:
    """Full deterministic 3-tier classification including PII scan and manual toggle."""
    meta_decision = classify_metadata(
        process_name=process_name,
        window_title=window_title,
        url_hint=url_hint,
        excluded_path=excluded_path,
        private_path=private_path,
    )
    if meta_decision.tier == PrivacyTier.TIER_1_BLOCKED:
        return meta_decision

    reasons = list(meta_decision.reasons) if meta_decision.tier == PrivacyTier.TIER_2_PRIVATE else []
    if manual_private:
        reasons.append("manual_private_toggle")

    pii_types = detect_pii(text_content)
    if pii_types:
        reasons.append(f"pii_detected:{','.join(pii_types)}")

    if reasons:
        return RoutingDecision(
            tier=PrivacyTier.TIER_2_PRIVATE,
            reasons=reasons,
            detected_pii_types=pii_types,
            allow_read=True,
            allow_cloud=False,
        )

    return RoutingDecision(
        tier=PrivacyTier.TIER_3_GENERAL,
        reasons=["default_general"],
        detected_pii_types=[],
        allow_read=True,
        allow_cloud=True,
    )
