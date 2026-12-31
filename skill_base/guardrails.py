"""Standalone quality-filtering guardrails for public skill publishing.

Implements the four lean MVP quality-filtering guardrails using Python 3.13
standard library only (zero third-party dependencies):

1. Private-by-default visibility & verification-first public ranking.
2. Deterministic high-stakes YMYL domain guardrail (medical, legal, financial).
3. Deterministic pre-publish quality gate (metadata, YMYL, steps, provenance,
   and same-category near-duplicate detection).
4. Lightweight human moderation report payload validation.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from skill_base.models import SkillDocument, SkillStep
from skill_base.utils import normalize_category

# ---------------------------------------------------------------------------
# 1. Private-by-default visibility & verification-first public ranking
# ---------------------------------------------------------------------------

DEFAULT_VISIBILITY: str = "private"
VALID_VISIBILITIES: tuple[str, ...] = ("private", "public", "group")

_VERIFICATION_STATUS_ORDER: dict[str, int] = {
    "verified": 0,
    "partial": 1,
    "unverified": 2,
}


def normalize_visibility(visibility: str | None = None) -> str:
    """Validate and normalize a visibility setting, defaulting to 'private'."""
    if visibility is None:
        return DEFAULT_VISIBILITY
    if not isinstance(visibility, str):
        raise ValueError(
            f"Invalid visibility {visibility!r}; expected one of {VALID_VISIBILITIES}."
        )
    cleaned = visibility.strip().lower()
    if not cleaned:
        return DEFAULT_VISIBILITY
    if cleaned not in VALID_VISIBILITIES:
        raise ValueError(
            f"Invalid visibility {visibility!r}; expected one of {VALID_VISIBILITIES}."
        )
    return cleaned


def _extract_verification_status(skill: Mapping[str, Any]) -> str:
    raw = skill.get("verification_status")
    if raw is None:
        raw = skill.get("status")
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in _VERIFICATION_STATUS_ORDER:
            return cleaned
    return "unverified"


def verification_rank_key(skill_dict: Mapping[str, Any]) -> tuple[int, int, str, str]:
    """Return a deterministic sort key ranking public skills verification-first.

    Ordering priority:
    1. ``curator_verified=True`` before ``False``.
    2. ``verification_status``: ``"verified"`` > ``"partial"`` > ``"unverified"``.
    3. Deterministic tie-breakers: normalized title/name ascending, then id/slug ascending.
    """
    curator_flag = 0 if bool(skill_dict.get("curator_verified", False)) else 1
    status = _extract_verification_status(skill_dict)
    status_rank = _VERIFICATION_STATUS_ORDER.get(status, 2)
    title = str(skill_dict.get("title") or skill_dict.get("name") or "").strip().lower()
    ident = str(skill_dict.get("id") or skill_dict.get("slug") or "").strip().lower()
    return (curator_flag, status_rank, title, ident)


def rank_public_skills(
    skills: Iterable[Mapping[str, Any]],
    *,
    public_only: bool = False,
) -> list[dict[str, Any]]:
    """Return a new list of skills sorted verification-first.

    When ``public_only=True``, skills whose ``visibility`` is not ``"public"``
    are filtered out before ranking.
    """
    items: list[dict[str, Any]] = []
    for skill in skills:
        entry = dict(skill)
        if public_only:
            vis = str(entry.get("visibility") or DEFAULT_VISIBILITY).strip().lower()
            if vis != "public":
                continue
        items.append(entry)
    return sorted(items, key=verification_rank_key)


# ---------------------------------------------------------------------------
# 2. Deterministic High-Stakes YMYL Domain Guardrail
# ---------------------------------------------------------------------------

YMYL_DOMAINS: tuple[str, ...] = ("medical", "legal", "financial")

# Category path tokens strongly indicative of a YMYL domain
_YMYL_CATEGORY_TOKENS: dict[str, frozenset[str]] = {
    "medical": frozenset(
        {
            "medical",
            "medicine",
            "healthcare",
            "clinical",
            "pharmacy",
            "pharmacology",
            "nursing",
            "diagnosis",
            "prescription",
            "psychiatry",
            "therapy",
            "cardiology",
            "oncology",
            "pediatrics",
            "surgery",
            "dental",
            "dentistry",
            "first-aid",
            "firstaid",
            "mental-health",
            "public-health",
        }
    ),
    "legal": frozenset(
        {
            "legal",
            "law",
            "laws",
            "attorney",
            "lawyer",
            "litigation",
            "compliance",
            "regulatory",
            "contracts",
            "immigration",
            "bankruptcy",
            "probate",
            "arbitration",
            "patent",
            "trademark",
            "copyright",
        }
    ),
    "financial": frozenset(
        {
            "financial",
            "finance",
            "tax",
            "taxes",
            "taxation",
            "investing",
            "investment",
            "investments",
            "trading",
            "securities",
            "loans",
            "loan",
            "mortgage",
            "mortgages",
            "banking",
            "retirement",
            "accounting",
            "bookkeeping",
            "insurance",
            "wealth",
            "brokerage",
            "forex",
        }
    ),
}

# Tech/infra category markers used to avoid false-positive on "devops/health-check"
_TECH_CATEGORY_MARKERS: frozenset[str] = frozenset(
    {
        "devops",
        "sre",
        "ops",
        "infra",
        "infrastructure",
        "docker",
        "kubernetes",
        "k8s",
        "backend",
        "frontend",
        "cloud",
        "monitoring",
        "observability",
        "software",
        "engineering",
        "python",
        "git",
        "linux",
        "networking",
        "web",
        "api",
        "microservices",
    }
)

# Word-boundary regexes per YMYL domain (carefully scoped against software terms:
# e.g., avoids "health check", "syntax", "security", "diagnostic", "claw", "flaw").
_YMYL_KEYWORD_PATTERNS: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "medical": tuple(
        (label, re.compile(pattern, re.IGNORECASE))
        for label, pattern in (
            ("medical", r"\bmedical\b"),
            ("medicine", r"\bmedicine\b"),
            ("healthcare", r"\bhealth\s*care\b"),
            ("mental health", r"\bmental\s+health\b"),
            ("public health", r"\bpublic\s+health\b"),
            ("health advice", r"\bhealth\s+advice\b"),
            ("health condition", r"\bhealth\s+conditions?\b"),
            ("health insurance", r"\bhealth\s+insurance\b"),
            ("clinical", r"\bclinical\b"),
            ("clinician", r"\bclinicians?\b"),
            ("diagnosis", r"\bdiagnos(?:is|es|e|ing)\b"),
            ("prescription", r"\bprescriptions?\b"),
            ("prescribe", r"\bprescrib(?:e|ed|ing)\b"),
            ("dosage", r"\bdosages?\b"),
            ("medication", r"\bmedications?\b"),
            ("pharmaceutical", r"\bpharmaceuticals?\b"),
            ("pharmacy", r"\bpharmac(?:y|ist|ists)\b"),
            ("symptom", r"\bsymptoms?\b"),
            ("patient", r"\bpatients?\b"),
            ("physician", r"\bphysicians?\b"),
            ("surgery", r"\bsurger(?:y|ies)\b"),
            ("surgical", r"\bsurgical\b"),
            ("antibiotic", r"\bantibiotics?\b"),
            ("antidepressant", r"\bantidepressants?\b"),
            ("insulin", r"\binsulin\b"),
            ("chemotherapy", r"\bchemotherapy\b"),
            ("vaccine", r"\bvaccin(?:e|es|ation|ations)\b"),
            ("triage", r"\btriage\b"),
            ("first aid", r"\bfirst[\s-]+aid\b"),
            ("cpr", r"\bcpr\b"),
            ("blood pressure", r"\bblood\s+pressure\b"),
            ("hypertension", r"\bhypertension\b"),
            ("diabetes", r"\bdiabetes\b"),
            ("cardiology", r"\bcardiology\b"),
            ("oncology", r"\boncology\b"),
            ("psychiatry", r"\bpsychiatr(?:y|ic|ist)\b"),
            ("psychotherapy", r"\bpsychotherapy\b"),
            ("treatment plan", r"\btreatment\s+plans?\b"),
        )
    ),
    "legal": tuple(
        (label, re.compile(pattern, re.IGNORECASE))
        for label, pattern in (
            ("legal", r"\blegal(?:ly)?\b"),
            ("law", r"\blaws?\b"),
            ("lawyer", r"\blawyers?\b"),
            ("lawsuit", r"\blawsuits?\b"),
            ("attorney", r"\battorneys?\b"),
            ("litigation", r"\blitigation\b"),
            ("compliance", r"\bcompliance\b"),
            ("statute", r"\bstatut(?:e|es|ory)\b"),
            ("subpoena", r"\bsubpoenas?\b"),
            ("deposition", r"\bdepositions?\b"),
            ("plaintiff", r"\bplaintiffs?\b"),
            ("defendant", r"\bdefendants?\b"),
            ("jurisdiction", r"\bjurisdictions?\b"),
            ("fiduciary", r"\bfiduciary\b"),
            ("bankruptcy", r"\bbankruptcy\b"),
            ("malpractice", r"\bmalpractice\b"),
            ("probate", r"\bprobate\b"),
            ("arbitration", r"\barbitration\b"),
            ("estate planning", r"\bestate\s+planning\b"),
            ("power of attorney", r"\bpower\s+of\s+attorney\b"),
            ("immigration", r"\bimmigration\b"),
            ("hipaa", r"\bhipaa\b"),
            ("gdpr", r"\bgdpr\b"),
            ("contract dispute", r"\bcontract\s+disputes?\b"),
            ("court filing", r"\bcourt\s+filings?\b"),
            ("notary", r"\bnotar(?:y|ize|ized|ization)\b"),
        )
    ),
    "financial": tuple(
        (label, re.compile(pattern, re.IGNORECASE))
        for label, pattern in (
            ("financial", r"\bfinancial(?:ly)?\b"),
            ("finance", r"\bfinance\b"),
            ("tax", r"\btax(?:es|ation)?\b"),
            ("irs", r"\birs\b"),
            ("investing", r"\binvesting\b"),
            ("investment", r"\binvestments?\b"),
            ("investor", r"\binvestors?\b"),
            ("trading", r"\btrading\b"),
            ("securities", r"\bsecurities\b"),
            ("loan", r"\bloans?\b"),
            ("mortgage", r"\bmortgages?\b"),
            ("refinance", r"\brefinanc(?:e|ing)\b"),
            ("credit score", r"\bcredit\s+scores?\b"),
            ("debt consolidation", r"\bdebt\s+consolidation\b"),
            ("retirement planning", r"\bretirement\s+planning\b"),
            ("401k", r"\b401\(?k\)?\b"),
            ("roth ira", r"\broth\s+ira\b"),
            ("brokerage", r"\bbrokerage\b"),
            ("capital gains", r"\bcapital\s+gains?\b"),
            ("dividend", r"\bdividends?\b"),
            ("mutual fund", r"\bmutual\s+funds?\b"),
            ("hedge fund", r"\bhedge\s+funds?\b"),
            ("etf", r"\betfs?\b"),
            ("forex", r"\bforex\b"),
            ("asset allocation", r"\basset\s+allocation\b"),
            ("portfolio management", r"\bportfolio\s+management\b"),
            ("wealth management", r"\bwealth\s+management\b"),
            ("insurance policy", r"\binsurance\s+polic(?:y|ies)\b"),
            ("annuity", r"\bannuit(?:y|ies)\b"),
            ("underwriting", r"\bunderwriting\b"),
            ("bookkeeping", r"\bbookkeeping\b"),
            ("payroll tax", r"\bpayroll\s+tax(?:es)?\b"),
        )
    ),
}

# Software/DevOps phrases containing "health" that are NOT medical
_NON_MEDICAL_HEALTH_RE = re.compile(
    r"\bhealth[\s_-]*(?:check|checks|endpoint|endpoints|probe|probes|status|monitor|monitoring)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class YmylResult:
    """Structured result of deterministic YMYL domain detection."""

    is_ymyl: bool
    domains: list[str] = field(default_factory=list)
    matched_terms: list[str] = field(default_factory=list)
    warning_banner: str = ""


@dataclass(frozen=True)
class VisibilityCheckResult:
    """Result of checking a skill's target visibility against YMYL policy."""

    allowed: bool
    visibility: str
    error: str = ""
    warning_banner: str = ""


def _build_ymyl_warning_banner(domains: Sequence[str]) -> str:
    domain_list = ", ".join(domains)
    return (
        f"High-Stakes (YMYL) Non-Advice Notice [{domain_list}]: "
        f"This skill touches regulated {domain_list} topics and is for informational "
        f"reference only — it is NOT professional medical, legal, or financial advice. "
        f"Public publishing is disabled in MVP; private and invite-only group use is "
        f"permitted at your own discretion. Always consult a qualified professional."
    )


def detect_ymyl(
    title: str,
    category: str,
    summary: str = "",
    body: str = "",
) -> YmylResult:
    """Deterministically detect high-stakes YMYL domains (medical, legal, financial).

    Uses category-segment matching and word-boundary regexes so ordinary
    software/DevOps terms (such as ``health check``, ``syntax``, ``security``,
    or ``diagnostic``) do not trigger false positives.
    """
    cat_segments = [
        seg.strip().lower()
        for seg in re.split(r"[/\\>\s]+", (category or "").strip())
        if seg.strip()
    ]
    cat_subtokens = {
        tok
        for seg in cat_segments
        for tok in re.split(r"[-_]+", seg)
        if tok
    }
    is_tech_category = bool(cat_subtokens & _TECH_CATEGORY_MARKERS)

    combined_text = "\n".join(
        part for part in (title or "", category or "", summary or "", body or "") if part
    )
    # Strip benign DevOps/infra "health check" phrases before keyword scanning
    sanitized_text = _NON_MEDICAL_HEALTH_RE.sub(" ", combined_text)

    matched_domains: list[str] = []
    matched_terms: list[str] = []
    seen_terms: set[str] = set()

    def _record_term(term: str) -> None:
        if term not in seen_terms:
            seen_terms.add(term)
            matched_terms.append(term)

    for domain in YMYL_DOMAINS:
        domain_hit = False

        # 1. Category token matching
        cat_vocab = _YMYL_CATEGORY_TOKENS[domain]
        for seg in cat_segments:
            if seg in cat_vocab:
                domain_hit = True
                _record_term(f"category:{seg}")
            else:
                for sub in re.split(r"[-_]+", seg):
                    if sub in cat_vocab:
                        domain_hit = True
                        _record_term(f"category:{sub}")

        # Special-case bare "health" category segment only when not a tech/ops category
        if (
            domain == "medical"
            and not is_tech_category
            and ("health" in cat_segments or "health" in cat_subtokens)
            and "check" not in cat_subtokens
            and "checks" not in cat_subtokens
        ):
            domain_hit = True
            _record_term("category:health")

        # 2. Word-boundary regex matching across title, category, summary, and body
        for label, pattern in _YMYL_KEYWORD_PATTERNS[domain]:
            if pattern.search(sanitized_text):
                domain_hit = True
                _record_term(label)

        if domain_hit:
            matched_domains.append(domain)

    is_ymyl = bool(matched_domains)
    banner = _build_ymyl_warning_banner(matched_domains) if is_ymyl else ""
    return YmylResult(
        is_ymyl=is_ymyl,
        domains=matched_domains,
        matched_terms=matched_terms,
        warning_banner=banner,
    )


def check_ymyl_visibility(
    visibility: str | None,
    ymyl: YmylResult,
) -> VisibilityCheckResult:
    """Enforce MVP YMYL visibility policy.

    - Hard-blocks ``visibility == "public"`` when ``ymyl.is_ymyl`` is ``True``.
    - Permits ``"private"`` and ``"group"`` with the explicit non-advice warning banner.
    """
    norm_vis = normalize_visibility(visibility)
    if ymyl.is_ymyl and norm_vis == "public":
        domain_str = ", ".join(ymyl.domains)
        return VisibilityCheckResult(
            allowed=False,
            visibility=norm_vis,
            error=(
                f"Public publishing is blocked for high-stakes YMYL domain(s) "
                f"({domain_str}). Use 'private' or 'group' visibility instead; "
                f"non-advice warning banner will be shown."
            ),
            warning_banner=ymyl.warning_banner,
        )
    return VisibilityCheckResult(
        allowed=True,
        visibility=norm_vis,
        error="",
        warning_banner=ymyl.warning_banner if ymyl.is_ymyl else "",
    )


# ---------------------------------------------------------------------------
# 3. Deterministic Pre-Publish Quality Gate
# ---------------------------------------------------------------------------

MIN_PUBLIC_STEPS: int = 2
DEFAULT_DUPLICATE_SIMILARITY_THRESHOLD: float = 0.65

_MM_SS_RE = re.compile(r"^\d{1,3}:[0-5]\d(?:\.\d+)?$")
_HH_MM_SS_RE = re.compile(r"^\d{1,2}:[0-5]\d:[0-5]\d(?:\.\d+)?$")
_NUMERIC_SEC_RE = re.compile(r"^\d+(?:\.\d+)?$")

_SIMILARITY_STOPWORDS: frozenset[str] = frozenset(
    {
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
        "into",
        "using",
        "use",
        "is",
        "are",
        "be",
        "as",
        "it",
        "how",
        "guide",
        "tutorial",
        "workflow",
        "step",
        "steps",
        "run",
        "execute",
    }
)


@dataclass(frozen=True)
class PublishValidationResult:
    """Structured result of the deterministic pre-publish quality gate."""

    allowed: bool
    errors: list[str]
    warnings: list[str]
    ymyl: YmylResult
    duplicate_of: str | None = None


def is_valid_timestamp_provenance(value: Any) -> bool:
    """Return True if ``value`` is valid timestamp provenance.

    Accepts:
    - Non-negative finite ``int`` or ``float`` seconds (excluding ``bool``).
    - ``MM:SS`` or ``HH:MM:SS`` strings (optional fractional seconds).
    - Non-negative numeric seconds strings (e.g. ``"0"``, ``"45"``, ``"120.5"``).
    - Source-prefixed provenance strings of the form ``<source_id>@<timestamp>``
      (e.g. ``"vid1@00:15"`` or ``"hwP7WQkmECE@01:02:03"``).
    """
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value >= 0
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    if "@" in text:
        source_id, _, ts_part = text.rpartition("@")
        if not source_id.strip():
            return False
        text = ts_part.strip()
        if not text:
            return False
    return bool(
        _MM_SS_RE.match(text)
        or _HH_MM_SS_RE.match(text)
        or _NUMERIC_SEC_RE.match(text)
    )


def _extract_step_text(step: Any) -> str:
    """Extract actionable text from a structured step (SkillStep or Mapping)."""
    if isinstance(step, SkillStep):
        parts = [step.summary.strip(), step.details.strip(), " ".join(step.commands).strip()]
        return " ".join(p for p in parts if p).strip()
    if isinstance(step, Mapping):
        parts: list[str] = []
        for key in ("summary", "title", "action", "instruction", "text", "description", "details"):
            val = step.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
        cmds = step.get("commands")
        if isinstance(cmds, Sequence) and not isinstance(cmds, (str, bytes)):
            for cmd in cmds:
                if isinstance(cmd, str) and cmd.strip():
                    parts.append(cmd.strip())
        elif isinstance(step.get("command"), str) and step["command"].strip():
            parts.append(step["command"].strip())
        return " ".join(parts).strip()
    return ""


def _step_has_valid_timestamp(step: Any) -> bool:
    """Check whether a structured step carries at least one valid timestamp provenance."""
    if isinstance(step, SkillStep):
        return bool(step.sources) and any(
            is_valid_timestamp_provenance(src) for src in step.sources
        )
    if isinstance(step, Mapping):
        for key in ("timestamp", "timestamp_sec", "start_sec", "seconds", "provenance", "source"):
            if key in step and step[key] is not None:
                if is_valid_timestamp_provenance(step[key]):
                    return True
        sources = step.get("sources")
        if isinstance(sources, Sequence) and not isinstance(sources, (str, bytes)):
            if any(is_valid_timestamp_provenance(src) for src in sources):
                return True
        elif isinstance(sources, str):
            if is_valid_timestamp_provenance(sources):
                return True
    return False


def _coerce_skill_fields(skill: Mapping[str, Any] | SkillDocument) -> dict[str, Any]:
    """Normalize either a dict/Mapping or a SkillDocument into a uniform view."""
    if isinstance(skill, SkillDocument):
        return {
            "id": skill.name,
            "title": skill.name,
            "category": skill.category,
            "summary": skill.description or skill.overview,
            "body": skill.overview,
            "steps": list(skill.steps),
        }
    return {
        "id": str(skill.get("id") or skill.get("slug") or "").strip(),
        "title": str(skill.get("title") or skill.get("name") or "").strip(),
        "category": str(skill.get("category") or "").strip(),
        "summary": str(
            skill.get("summary") or skill.get("description") or skill.get("overview") or ""
        ).strip(),
        "body": str(skill.get("body") or skill.get("content") or "").strip(),
        "steps": list(skill.get("steps") or ()),
    }


def _tokenize_for_similarity(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9_.-]+", text.lower())
    filtered = {tok for tok in tokens if len(tok) > 1 and tok not in _SIMILARITY_STOPWORDS}
    return filtered or set(tokens)


def _jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union)


def _find_same_category_duplicate(
    candidate: dict[str, Any],
    existing_public_skills: Sequence[Mapping[str, Any] | SkillDocument],
    similarity_threshold: float,
) -> tuple[str | None, float]:
    """Detect same-category near-duplicates via normalized title & step token Jaccard."""
    if not candidate["category"]:
        return None, 0.0

    cand_cat = normalize_category(candidate["category"])
    cand_id = candidate["id"]
    cand_title = candidate["title"]
    cand_norm_title = re.sub(r"\s+", " ", cand_title.lower()).strip()
    cand_title_tokens = _tokenize_for_similarity(cand_title)
    cand_steps_text = " ".join(_extract_step_text(s) for s in candidate["steps"]).strip()
    cand_steps_tokens = _tokenize_for_similarity(cand_steps_text)
    cand_combined_tokens = _tokenize_for_similarity(f"{cand_title} {cand_steps_text}")

    best_id: str | None = None
    best_score: float = 0.0

    for raw_existing in existing_public_skills:
        existing = _coerce_skill_fields(raw_existing)
        if not existing["category"]:
            continue
        if normalize_category(existing["category"]) != cand_cat:
            continue

        existing_id = existing["id"]
        # Skip self-comparison when updating an existing skill with the same explicit ID
        if cand_id and existing_id and cand_id == existing_id:
            continue

        ex_title = existing["title"]
        ex_norm_title = re.sub(r"\s+", " ", ex_title.lower()).strip()
        ex_title_tokens = _tokenize_for_similarity(ex_title)
        ex_steps_text = " ".join(_extract_step_text(s) for s in existing["steps"]).strip()
        ex_steps_tokens = _tokenize_for_similarity(ex_steps_text)
        ex_combined_tokens = _tokenize_for_similarity(f"{ex_title} {ex_steps_text}")

        if cand_norm_title and cand_norm_title == ex_norm_title:
            score = 1.0
        else:
            title_sim = _jaccard_similarity(cand_title_tokens, ex_title_tokens)
            steps_sim = (
                _jaccard_similarity(cand_steps_tokens, ex_steps_tokens)
                if cand_steps_tokens and ex_steps_tokens
                else 0.0
            )
            combined_sim = _jaccard_similarity(cand_combined_tokens, ex_combined_tokens)
            score = max(title_sim, steps_sim, combined_sim)

        if score >= similarity_threshold and score > best_score:
            best_score = score
            best_id = existing_id or ex_title or "existing-canonical-skill"

    return best_id, best_score


def validate_for_public_publish(
    skill: Mapping[str, Any] | SkillDocument,
    existing_public_skills: Sequence[Mapping[str, Any] | SkillDocument] = (),
    *,
    similarity_threshold: float = DEFAULT_DUPLICATE_SIMILARITY_THRESHOLD,
) -> PublishValidationResult:
    """Run the deterministic pre-publish quality gate for public skill publishing.

    Checks:
      (a) Non-empty ``title``, ``category``, and ``summary`` (or ``description``).
      (b) YMYL public block via :func:`detect_ymyl`.
      (c) At least 2 concrete structured actionable steps.
      (d) Valid timestamp provenance on every concrete step.
      (e) Same-category near-duplicate check against ``existing_public_skills``.
    """
    fields = _coerce_skill_fields(skill)
    errors: list[str] = []
    warnings: list[str] = []

    # (a) Required metadata fields
    if not fields["title"]:
        errors.append("Missing required field: 'title' must be non-empty.")
    if not fields["category"]:
        errors.append("Missing required field: 'category' must be non-empty.")
    if not fields["summary"]:
        errors.append("Missing required field: 'summary' (or 'description') must be non-empty.")

    # Extract concrete structured steps for both YMYL scanning and step checks
    raw_steps = fields["steps"]
    concrete_steps: list[Any] = []
    step_texts: list[str] = []
    for step in raw_steps:
        text = _extract_step_text(step)
        if text:
            concrete_steps.append(step)
            step_texts.append(text)

    # (b) YMYL public block
    full_body = "\n".join(part for part in (fields["body"], *step_texts) if part)
    ymyl = detect_ymyl(
        title=fields["title"],
        category=fields["category"],
        summary=fields["summary"],
        body=full_body,
    )
    if ymyl.is_ymyl:
        vis_check = check_ymyl_visibility("public", ymyl)
        if not vis_check.allowed and vis_check.error:
            errors.append(vis_check.error)
        if ymyl.warning_banner:
            warnings.append(ymyl.warning_banner)

    # (c) Minimum concrete actionable steps (>= 2 structured steps)
    if len(concrete_steps) < MIN_PUBLIC_STEPS:
        errors.append(
            f"Public skills require at least {MIN_PUBLIC_STEPS} concrete structured steps "
            f"(found {len(concrete_steps)})."
        )

    # (d) Valid timestamp provenance on steps
    missing_ts_indices = [
        idx
        for idx, step in enumerate(concrete_steps, start=1)
        if not _step_has_valid_timestamp(step)
    ]
    if missing_ts_indices:
        joined = ", ".join(str(i) for i in missing_ts_indices)
        errors.append(
            f"Every step must include valid timestamp provenance (MM:SS, HH:MM:SS, "
            f"numeric seconds, or <source>@<timestamp>); missing/invalid on step(s): {joined}."
        )

    # (e) Same-category near-duplicate / high-overlap check
    duplicate_of: str | None = None
    if existing_public_skills and fields["category"]:
        dup_id, dup_score = _find_same_category_duplicate(
            fields,
            existing_public_skills,
            similarity_threshold=similarity_threshold,
        )
        if dup_id is not None:
            duplicate_of = dup_id
            errors.append(
                f"Near-duplicate detected in category '{normalize_category(fields['category'])}' "
                f"(overlap {dup_score:.0%} with '{dup_id}'). Merge or update the existing "
                f"canonical skill instead of publishing a duplicate."
            )

    return PublishValidationResult(
        allowed=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        ymyl=ymyl,
        duplicate_of=duplicate_of,
    )


# ---------------------------------------------------------------------------
# 4. Lightweight Human Moderation Helpers
# ---------------------------------------------------------------------------

REPORT_REASONS: tuple[str, ...] = (
    "inaccurate",
    "unsafe_or_ymyl",
    "spam_or_duplicate",
    "broken_steps",
    "other",
)

MAX_REPORT_DETAILS_LENGTH: int = 2000


def validate_report_payload(
    skill_id: str,
    reason: str,
    details: str = "",
) -> dict[str, str]:
    """Validate and normalize a lightweight moderation report payload.

    Returns a normalized dict ``{"skill_id", "reason", "details", "status"}``
    ready for persistence in ``public.skill_reports``, or raises ``ValueError``.
    """
    if not isinstance(skill_id, str) or not skill_id.strip():
        raise ValueError("skill_id must be a non-empty string.")
    clean_skill_id = skill_id.strip()

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(
            f"reason must be one of {REPORT_REASONS}."
        )
    clean_reason = reason.strip().lower()
    if clean_reason not in REPORT_REASONS:
        raise ValueError(
            f"Invalid report reason {reason!r}; expected one of {REPORT_REASONS}."
        )

    if details is None:
        clean_details = ""
    elif isinstance(details, str):
        clean_details = details.strip()
    else:
        raise ValueError("details must be a string.")

    if len(clean_details) > MAX_REPORT_DETAILS_LENGTH:
        raise ValueError(
            f"details exceeds maximum length of {MAX_REPORT_DETAILS_LENGTH} characters."
        )

    return {
        "skill_id": clean_skill_id,
        "reason": clean_reason,
        "details": clean_details,
        "status": "open",
    }


__all__ = [
    "DEFAULT_DUPLICATE_SIMILARITY_THRESHOLD",
    "DEFAULT_VISIBILITY",
    "MAX_REPORT_DETAILS_LENGTH",
    "MIN_PUBLIC_STEPS",
    "PublishValidationResult",
    "REPORT_REASONS",
    "VALID_VISIBILITIES",
    "VisibilityCheckResult",
    "YMYL_DOMAINS",
    "YmylResult",
    "check_ymyl_visibility",
    "detect_ymyl",
    "is_valid_timestamp_provenance",
    "normalize_visibility",
    "rank_public_skills",
    "validate_for_public_publish",
    "validate_report_payload",
    "verification_rank_key",
]
