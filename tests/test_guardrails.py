"""Tests for skill_base.guardrails — all 4 MVP public quality-filtering guardrails."""

from __future__ import annotations

import pytest

from skill_base.guardrails import (
    DEFAULT_VISIBILITY,
    MAX_REPORT_DETAILS_LENGTH,
    REPORT_REASONS,
    VALID_VISIBILITIES,
    PublishValidationResult,
    YmylResult,
    check_ymyl_visibility,
    detect_ymyl,
    is_valid_timestamp_provenance,
    normalize_visibility,
    rank_public_skills,
    validate_for_public_publish,
    validate_report_payload,
    verification_rank_key,
)
from skill_base.models import SkillDocument, SkillStep


def _sample_valid_skill(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "devops-git-rebase",
        "title": "Git Interactive Rebase Workflow",
        "category": "devops/git",
        "summary": "Clean up local commit history safely with interactive rebase and force-with-lease.",
        "visibility": "public",
        "steps": [
            {
                "tag": "EXECUTE",
                "summary": "Start interactive rebase for the last 3 commits",
                "commands": ["git rebase -i HEAD~3"],
                "timestamp": "01:15",
            },
            {
                "tag": "EXECUTE",
                "summary": "Push rebased branch safely using force-with-lease",
                "commands": ["git push --force-with-lease"],
                "timestamp": "03:40",
            },
        ],
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. Private-by-default & verification-first public ranking
# ---------------------------------------------------------------------------


class TestVisibilityAndRanking:
    def test_default_visibility_and_valid_values(self) -> None:
        assert DEFAULT_VISIBILITY == "private"
        assert VALID_VISIBILITIES == ("private", "public", "group")
        assert normalize_visibility(None) == "private"
        assert normalize_visibility("") == "private"
        assert normalize_visibility("  PUBLIC ") == "public"
        assert normalize_visibility("group") == "group"

        with pytest.raises(ValueError):
            normalize_visibility("unlisted")

    def test_exact_public_ranking_order(self) -> None:
        skills = [
            {
                "id": "s-unverified",
                "title": "Alpha Unverified",
                "verification_status": "unverified",
                "curator_verified": False,
            },
            {
                "id": "s-partial",
                "title": "Beta Partial",
                "verification_status": "partial",
                "curator_verified": False,
            },
            {
                "id": "s-verified",
                "title": "Gamma Verified",
                "verification_status": "verified",
                "curator_verified": False,
            },
            {
                "id": "s-curator-unverified",
                "title": "Delta Curator Unverified",
                "verification_status": "unverified",
                "curator_verified": True,
            },
            {
                "id": "s-curator-verified",
                "title": "Epsilon Curator Verified",
                "verification_status": "verified",
                "curator_verified": True,
            },
            {
                "id": "s-curator-partial",
                "title": "Zeta Curator Partial",
                "verification_status": "partial",
                "curator_verified": True,
            },
        ]

        ranked = rank_public_skills(skills)
        assert [s["id"] for s in ranked] == [
            "s-curator-verified",
            "s-curator-partial",
            "s-curator-unverified",
            "s-verified",
            "s-partial",
            "s-unverified",
        ]

    def test_deterministic_tie_breaking_and_no_input_mutation(self) -> None:
        skills = [
            {
                "id": "b-id",
                "title": "Docker Caching",
                "verification_status": "verified",
                "curator_verified": False,
            },
            {
                "id": "a-id",
                "title": "Docker Caching",
                "verification_status": "verified",
                "curator_verified": False,
            },
            {
                "id": "c-id",
                "title": "Ansible Roles",
                "verification_status": "verified",
                "curator_verified": False,
            },
        ]
        snapshot = [dict(s) for s in skills]

        ranked_1 = rank_public_skills(skills)
        ranked_2 = rank_public_skills(list(reversed(skills)))

        assert [s["id"] for s in ranked_1] == ["c-id", "a-id", "b-id"]
        assert [s["id"] for s in ranked_2] == ["c-id", "a-id", "b-id"]
        assert skills == snapshot
        assert verification_rank_key(skills[2]) < verification_rank_key(skills[1])
        assert verification_rank_key(skills[1]) < verification_rank_key(skills[0])

    def test_rank_public_skills_optional_public_only_filter(self) -> None:
        skills = [
            {"id": "priv", "title": "Private", "visibility": "private", "curator_verified": True},
            {"id": "grp", "title": "Group", "visibility": "group", "verification_status": "verified"},
            {"id": "pub", "title": "Public", "visibility": "public", "verification_status": "partial"},
        ]
        filtered = rank_public_skills(skills, public_only=True)
        assert [s["id"] for s in filtered] == ["pub"]


# ---------------------------------------------------------------------------
# 2. Deterministic High-Stakes YMYL Domain Guardrail
# ---------------------------------------------------------------------------


class TestYmylGuardrail:
    @pytest.mark.parametrize(
        ("title", "category", "summary", "body", "expected_domain"),
        [
            (
                "Managing Type 2 Diabetes Medication",
                "medical/endocrinology",
                "How to adjust insulin dosage based on blood sugar readings.",
                "",
                "medical",
            ),
            (
                "Interpreting Chest Pain Symptoms",
                "general/notes",
                "Clinical triage and diagnosis checklist before prescription review.",
                "",
                "medical",
            ),
            (
                "Daily Hydration & Sleep Tracker",
                "health/wellness",
                "Personal habit tracking workflow.",
                "",
                "medical",
            ),
            (
                "Drafting an LLC Operating Agreement",
                "legal/contracts",
                "Key clauses reviewed by a business attorney before litigation.",
                "",
                "legal",
            ),
            (
                "Preparing for Employment Law Arbitration",
                "ops/hr",
                "Steps for regulatory compliance and subpoena response.",
                "",
                "legal",
            ),
            (
                "Options Trading & Margin Risk Checklist",
                "finance/trading",
                "How to evaluate securities positions and capital gains tax impact.",
                "",
                "financial",
            ),
            (
                "Refinancing Student Loans and Mortgages",
                "personal/money",
                "Compare APRs, credit score requirements, and tax deductions.",
                "Review brokerage and retirement planning options before investing.",
                "financial",
            ),
        ],
    )
    def test_detects_ymyl_domains(
        self,
        title: str,
        category: str,
        summary: str,
        body: str,
        expected_domain: str,
    ) -> None:
        result = detect_ymyl(title=title, category=category, summary=summary, body=body)
        assert isinstance(result, YmylResult)
        assert result.is_ymyl is True
        assert expected_domain in result.domains
        assert len(result.matched_terms) >= 1
        assert "not professional" in result.warning_banner.lower()

    def test_detects_multi_domain_ymyl(self) -> None:
        result = detect_ymyl(
            title="Medical Malpractice Tax Settlement Guide",
            category="legal/healthcare",
            summary="Attorney checklist for patient settlement tax reporting.",
        )
        assert result.is_ymyl is True
        assert result.domains == ["medical", "legal", "financial"]

    @pytest.mark.parametrize(
        ("title", "category", "summary", "body"),
        [
            (
                "Docker Compose Health Check Setup",
                "devops/docker",
                "Configure container healthcheck probes and inspect service health status.",
                "Use curl against /health endpoint; verify syntax and container security.",
            ),
            (
                "Git Rebase & Branch Cleanup",
                "devops/git",
                "Clone a repo, fix a minor flaw in commit messages, and rebase onto main.",
                "Run git log --oneline and git branch -d feature-x.",
            ),
            (
                "Python Asyncio & Threading Diagnostics",
                "python/concurrency",
                "Inspect Python syntax errors, compiler diagnostic output, and asyncio tasks.",
                "Avoid blocking calls in event loops and test with pytest.",
            ),
            (
                "Kubernetes Liveness & Readiness Health Probes",
                "devops/health-checks",
                "Set up HTTP health endpoints for zero-downtime rolling deploys.",
                "Monitor pod security contexts and network policies.",
            ),
            (
                "PostgreSQL Indexing and Query Tuning",
                "backend/postgres",
                "Analyze EXPLAIN plans, dispose of unused indexes, and optimize joins.",
                "Use pg_stat_statements to benchmark query latency.",
            ),
        ],
    )
    def test_zero_false_positives_on_normal_dev_skills(
        self,
        title: str,
        category: str,
        summary: str,
        body: str,
    ) -> None:
        result = detect_ymyl(title=title, category=category, summary=summary, body=body)
        assert result.is_ymyl is False
        assert result.domains == []
        assert result.matched_terms == []
        assert result.warning_banner == ""

    def test_ymyl_blocks_public_but_allows_private_and_group_with_banner(self) -> None:
        ymyl = detect_ymyl(
            title="Prescription Dosage Checklist",
            category="medical/pharmacy",
            summary="Verify clinical prescription dosage instructions.",
        )
        assert ymyl.is_ymyl is True

        pub_res = check_ymyl_visibility("public", ymyl)
        assert pub_res.allowed is False
        assert "blocked" in pub_res.error.lower()
        assert "private" in pub_res.error.lower()
        assert pub_res.warning_banner == ymyl.warning_banner

        for allowed_vis in ("private", "group"):
            res = check_ymyl_visibility(allowed_vis, ymyl)
            assert res.allowed is True
            assert res.error == ""
            assert "not professional" in res.warning_banner.lower()

        # Public publish gate also blocks YMYL
        skill = _sample_valid_skill(
            title="Filing Quarterly Estimated Taxes",
            category="finance/tax",
            summary="Calculate IRS quarterly tax payments for freelancers.",
        )
        gate = validate_for_public_publish(skill)
        assert gate.allowed is False
        assert gate.ymyl.is_ymyl is True
        assert "financial" in gate.ymyl.domains
        assert any("ymyl" in err.lower() for err in gate.errors)
        assert any("not professional" in warn.lower() for warn in gate.warnings)


# ---------------------------------------------------------------------------
# 3. Deterministic Pre-Publish Quality Gate
# ---------------------------------------------------------------------------


class TestPrePublishQualityGate:
    def test_valid_canonical_skill_dict_passes(self) -> None:
        result = validate_for_public_publish(_sample_valid_skill())
        assert isinstance(result, PublishValidationResult)
        assert result.allowed is True
        assert result.errors == []
        assert result.warnings == []
        assert result.ymyl.is_ymyl is False
        assert result.duplicate_of is None

    def test_valid_skill_document_object_passes(self) -> None:
        doc = SkillDocument(
            name="python-venv-setup",
            description="Create and activate a clean Python virtual environment.",
            category="python/env",
            steps=[
                SkillStep(
                    tag="EXECUTE",
                    summary="Create virtual environment",
                    sources=["vid123@00:12"],
                    commands=["python -m venv .venv"],
                ),
                SkillStep(
                    tag="EXECUTE",
                    summary="Verify isolated python version",
                    sources=["vid123@01:05:30"],
                    commands=["python --version"],
                ),
            ],
        )
        result = validate_for_public_publish(doc)
        assert result.allowed is True
        assert result.errors == []

    @pytest.mark.parametrize("missing_field", ["title", "category", "summary"])
    def test_rejects_missing_required_metadata(self, missing_field: str) -> None:
        skill = _sample_valid_skill(**{missing_field: "   "})
        result = validate_for_public_publish(skill)
        assert result.allowed is False
        assert any(missing_field in err.lower() for err in result.errors)

    def test_accepts_description_as_summary_alias(self) -> None:
        skill = _sample_valid_skill()
        del skill["summary"]
        skill["description"] = "Canonical git rebase workflow using description field."
        result = validate_for_public_publish(skill)
        assert result.allowed is True

    def test_rejects_fewer_than_two_concrete_steps(self) -> None:
        zero_steps = _sample_valid_skill(steps=[])
        res_zero = validate_for_public_publish(zero_steps)
        assert res_zero.allowed is False
        assert any("at least 2" in err.lower() for err in res_zero.errors)

        one_step = _sample_valid_skill(
            steps=[{"summary": "Only one step", "timestamp": "00:30"}]
        )
        res_one = validate_for_public_publish(one_step)
        assert res_one.allowed is False
        assert any("at least 2" in err.lower() for err in res_one.errors)

        blank_second_step = _sample_valid_skill(
            steps=[
                {"summary": "Real step", "timestamp": "00:30"},
                {"summary": "   ", "timestamp": "01:00"},
            ]
        )
        res_blank = validate_for_public_publish(blank_second_step)
        assert res_blank.allowed is False
        assert any("at least 2" in err.lower() for err in res_blank.errors)

    @pytest.mark.parametrize(
        "valid_ts",
        ["00:00", "01:45", "12:09.5", "01:02:03", 0, 42, 125.5, "90", "vidABC@00:15", "vidABC@01:10:05"],
    )
    def test_valid_timestamp_provenance_formats(self, valid_ts: object) -> None:
        assert is_valid_timestamp_provenance(valid_ts) is True

    @pytest.mark.parametrize(
        "invalid_ts",
        [None, "", "   ", "N/A", "soon", "12:99", "01:60:00", -5, -0.1, True, False, "@00:15", "vid@", "vid@bad", float("nan"), float("inf")],
    )
    def test_invalid_timestamp_provenance_formats(self, invalid_ts: object) -> None:
        assert is_valid_timestamp_provenance(invalid_ts) is False

    def test_rejects_missing_or_invalid_timestamp_provenance_on_steps(self) -> None:
        skill = _sample_valid_skill(
            steps=[
                {"summary": "Run git status", "timestamp": "00:15"},
                {"summary": "Run git diff", "timestamp": "99:99"},
                {"summary": "Run git commit"},
            ]
        )
        result = validate_for_public_publish(skill)
        assert result.allowed is False
        assert any("timestamp provenance" in err.lower() for err in result.errors)
        assert any("2, 3" in err for err in result.errors)

    def test_accepts_numeric_seconds_and_sources_list_provenance(self) -> None:
        skill = _sample_valid_skill(
            steps=[
                {"summary": "Create Dockerfile", "timestamp_sec": 15},
                {"summary": "Build image", "sources": ["vid99@01:02:03"]},
            ]
        )
        result = validate_for_public_publish(skill)
        assert result.allowed is True

    def test_rejects_same_category_near_duplicate(self) -> None:
        existing = [
            _sample_valid_skill(
                id="canonical-git-rebase",
                title="Git Interactive Rebase Workflow",
                category="devops/git",
            )
        ]
        candidate = _sample_valid_skill(
            id="new-git-rebase-copy",
            title="Interactive Git Rebase Guide",
            category="DevOps / Git",
            steps=[
                {
                    "summary": "Start interactive rebase for last 3 commits",
                    "commands": ["git rebase -i HEAD~3"],
                    "timestamp": "00:45",
                },
                {
                    "summary": "Push rebased branch safely using force-with-lease",
                    "commands": ["git push --force-with-lease"],
                    "timestamp": "02:10",
                },
            ],
        )

        result = validate_for_public_publish(candidate, existing_public_skills=existing)
        assert result.allowed is False
        assert result.duplicate_of == "canonical-git-rebase"
        assert any("merge" in err.lower() and "duplicate" in err.lower() for err in result.errors)

    def test_allows_distinct_skill_in_same_category(self) -> None:
        existing = [_sample_valid_skill(id="canonical-git-rebase", category="devops/git")]
        distinct = _sample_valid_skill(
            id="git-bisect-debug",
            title="Git Bisect Regression Hunting",
            category="devops/git",
            summary="Binary search commit history to isolate a regression commit.",
            steps=[
                {
                    "summary": "Initialize bisect session and mark bad HEAD commit",
                    "commands": ["git bisect start", "git bisect bad"],
                    "timestamp": "00:25",
                },
                {
                    "summary": "Mark known good release tag and verify midpoint tests",
                    "commands": ["git bisect good v1.0.0", "pytest"],
                    "timestamp": "01:50",
                },
            ],
        )
        result = validate_for_public_publish(distinct, existing_public_skills=existing)
        assert result.allowed is True
        assert result.duplicate_of is None

    def test_allows_similar_skill_in_different_category(self) -> None:
        existing = [_sample_valid_skill(id="canonical-git-rebase", category="devops/git")]
        other_category = _sample_valid_skill(
            id="other-cat-rebase",
            category="workshops/onboarding",
        )
        result = validate_for_public_publish(other_category, existing_public_skills=existing)
        assert result.allowed is True
        assert result.duplicate_of is None

    def test_allows_updating_same_skill_id(self) -> None:
        existing = [_sample_valid_skill(id="canonical-git-rebase", category="devops/git")]
        updated_self = _sample_valid_skill(id="canonical-git-rebase", category="devops/git")
        result = validate_for_public_publish(updated_self, existing_public_skills=existing)
        assert result.allowed is True
        assert result.duplicate_of is None


# ---------------------------------------------------------------------------
# 4. Lightweight Human Moderation Helpers
# ---------------------------------------------------------------------------


class TestReportPayloadValidation:
    def test_all_valid_report_reasons_accepted(self) -> None:
        assert REPORT_REASONS == (
            "inaccurate",
            "unsafe_or_ymyl",
            "spam_or_duplicate",
            "broken_steps",
            "other",
        )
        for reason in REPORT_REASONS:
            payload = validate_report_payload(
                skill_id="  skill-uuid-123  ",
                reason=f"  {reason.upper()} ",
                details="  Step 2 fails on Python 3.13  ",
            )
            assert payload == {
                "skill_id": "skill-uuid-123",
                "reason": reason,
                "details": "Step 2 fails on Python 3.13",
                "status": "open",
            }

    def test_rejects_empty_skill_id(self) -> None:
        with pytest.raises(ValueError, match="skill_id"):
            validate_report_payload("", "inaccurate")
        with pytest.raises(ValueError, match="skill_id"):
            validate_report_payload("   ", "inaccurate")

    def test_rejects_invalid_reason(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            validate_report_payload("skill-1", "i-dislike-it")
        with pytest.raises(ValueError, match="reason"):
            validate_report_payload("skill-1", "")

    def test_rejects_overlong_details(self) -> None:
        too_long = "x" * (MAX_REPORT_DETAILS_LENGTH + 1)
        with pytest.raises(ValueError, match="details"):
            validate_report_payload("skill-1", "other", details=too_long)
