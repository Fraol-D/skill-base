"""Phase 4: Canonical Skill Merging (Cycle 1 scope).

Merges a newly ingested video's SkillDocument into an existing canonical
category skill folder without creating duplicate SKILL.md files per video.
Deduplicates identical/overlapping steps while preserving ALL source timestamps.

Explicitly out of scope (deferred to Cycle 2):
- Provenance-based conflict resolution rules
- Cross-skill graph
- Execution feedback loop
"""

from __future__ import annotations

import copy
import re

from skill_base.models import SkillDocument, SkillStep
from skill_base.skill_io import build_description
from skill_base.utils import utc_now_iso

_STOPWORDS = {
    "a",
    "an",
    "the",
    "to",
    "for",
    "of",
    "in",
    "on",
    "at",
    "by",
    "with",
    "and",
    "or",
    "from",
    "your",
    "our",
    "this",
    "that",
    "then",
    "first",
    "next",
    "run",
    "execute",
    "command",
    "step",
    "using",
    "use",
    "is",
    "are",
    "be",
}


def _normalize_command(cmd: str) -> str:
    return re.sub(r"\s+", " ", cmd.strip()).lower()


def _tokenize_summary(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9_.-]+", text.lower())
    filtered = {t for t in tokens if len(t) > 1 and t not in _STOPWORDS}
    return filtered or set(tokens)


def _jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union)


def steps_overlap(existing: SkillStep, incoming: SkillStep) -> bool:
    """Return True if two steps represent the same/overlapping action for deduplication."""
    if existing.tag != incoming.tag:
        return False

    # For EXECUTE steps: matching normalized commands is a strong canonical match
    if existing.tag == "EXECUTE" and existing.commands and incoming.commands:
        ex_cmds = [_normalize_command(c) for c in existing.commands]
        in_cmds = [_normalize_command(c) for c in incoming.commands]
        if ex_cmds == in_cmds:
            return True
        if set(ex_cmds) == set(in_cmds):
            return True

    # Exact normalized summary match
    ex_norm = re.sub(r"\s+", " ", existing.summary.strip().lower())
    in_norm = re.sub(r"\s+", " ", incoming.summary.strip().lower())
    if ex_norm == in_norm:
        return True

    # Token Jaccard similarity for overlapping wording
    ex_tokens = _tokenize_summary(existing.summary)
    in_tokens = _tokenize_summary(incoming.summary)
    threshold = 0.65 if existing.tag == "EXECUTE" else 0.55
    if _jaccard_similarity(ex_tokens, in_tokens) >= threshold:
        # For EXECUTE with differing non-empty commands, avoid conflating distinct commands
        if existing.tag == "EXECUTE" and existing.commands and incoming.commands:
            ex_set = {_normalize_command(c) for c in existing.commands}
            in_set = {_normalize_command(c) for c in incoming.commands}
            return bool(ex_set & in_set)
        return True

    return False


def _merge_provenance(existing_sources: list[str], incoming_sources: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for src in [*existing_sources, *incoming_sources]:
        cleaned = src.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            merged.append(cleaned)
    return merged


def _merge_sources_metadata(
    existing_sources: list[dict[str, str]],
    incoming_sources: list[dict[str, str]],
) -> list[dict[str, str]]:
    merged = [dict(s) for s in existing_sources]
    by_id = {s.get("video_id", ""): idx for idx, s in enumerate(merged) if s.get("video_id")}
    for inc in incoming_sources:
        vid = inc.get("video_id", "")
        if vid and vid in by_id:
            merged[by_id[vid]] = dict(inc)
        else:
            merged.append(dict(inc))
            if vid:
                by_id[vid] = len(merged) - 1
    return merged


def merge_skill_documents(existing: SkillDocument, incoming: SkillDocument) -> SkillDocument:
    """Merge `incoming` into `existing` canonical SkillDocument."""
    merged_sources = _merge_sources_metadata(existing.sources, incoming.sources)
    merged_steps: list[SkillStep] = [copy.deepcopy(s) for s in existing.steps]

    for inc_step in incoming.steps:
        matched: SkillStep | None = None
        for ex_step in merged_steps:
            if steps_overlap(ex_step, inc_step):
                matched = ex_step
                break

        if matched is not None:
            matched.sources = _merge_provenance(matched.sources, inc_step.sources)
            # Add any missing commands while preserving verification status if unchanged
            existing_norm_cmds = {_normalize_command(c) for c in matched.commands}
            added_cmd = False
            for cmd in inc_step.commands:
                if _normalize_command(cmd) not in existing_norm_cmds:
                    matched.commands.append(cmd)
                    existing_norm_cmds.add(_normalize_command(cmd))
                    added_cmd = True
            if added_cmd:
                matched.status = "unverified"
                matched.verification_note = ""
        else:
            merged_steps.append(copy.deepcopy(inc_step))

    # Merge references preserving order without duplicates
    refs: list[str] = []
    for ref in [*existing.references, *incoming.references]:
        if ref not in refs:
            refs.append(ref)

    now = utc_now_iso()
    return SkillDocument(
        name=existing.name,
        description=build_description(existing.category, merged_sources),
        category=existing.category,
        sources=merged_sources,
        updated_at=now,
        steps=merged_steps,
        overview=existing.overview or incoming.overview,
        references=refs,
        verification_summary=existing.verification_summary or incoming.verification_summary,
        extra_metadata={**existing.extra_metadata, **incoming.extra_metadata},
    )
