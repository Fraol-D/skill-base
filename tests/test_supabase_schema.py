"""Tests for Supabase free-tier schema, RLS policies, and .env.example configuration."""

from __future__ import annotations

import re
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "supabase" / "schema.sql"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"


class TestSupabaseSchemaAndEnv(unittest.TestCase):
    def test_schema_file_exists_and_defines_required_tables(self) -> None:
        self.assertTrue(SCHEMA_PATH.is_file(), f"Missing {SCHEMA_PATH}")
        sql = SCHEMA_PATH.read_text(encoding="utf-8").lower()

        for table in ("profiles", "skills", "groups", "group_members", "group_skills", "skill_reports"):
            self.assertRegex(
                sql,
                rf"create\s+table\s+if\s+not\s+exists\s+public\.{table}\b",
                f"Expected table public.{table} in supabase/schema.sql",
            )

    def test_rls_enabled_on_all_tables_with_strict_visibility_policies(self) -> None:
        sql = SCHEMA_PATH.read_text(encoding="utf-8").lower()

        for table in ("profiles", "skills", "groups", "group_members", "group_skills", "skill_reports"):
            self.assertRegex(
                sql,
                rf"alter\s+table\s+public\.{table}\s+enable\s+row\s+level\s+security",
                f"Expected RLS enabled on public.{table}",
            )
            self.assertRegex(
                sql,
                rf"create\s+policy\s+\"[^\"]+\"\s+on\s+public\.{table}\b",
                f"Expected at least one RLS policy on public.{table}",
            )

        # Visibility check constraint + auth.uid() enforcement
        self.assertIn("visibility in ('private', 'public', 'group')", sql)
        self.assertGreaterEqual(sql.count("auth.uid()"), 12)
        self.assertIn("visibility = 'public'", sql)
        self.assertIn("visibility = 'group'", sql)
        self.assertIn("public.is_group_member", sql)
        self.assertIn("join_group_by_invite", sql)

    def test_schema_includes_guardrails_columns_curator_protection_and_skill_reports_rls(self) -> None:
        sql = SCHEMA_PATH.read_text(encoding="utf-8").lower()

        # curator_verified + ymyl_flagged columns & partial indexes on skills
        self.assertIn("curator_verified boolean not null default false", sql)
        self.assertIn("ymyl_flagged boolean not null default false", sql)
        self.assertIn("idx_skills_curator_verified", sql)
        self.assertIn("idx_skills_ymyl_flagged", sql)

        # Curator-only protection via is_curator(), trigger guard, and RLS policy
        self.assertIn("create or replace function public.is_curator()", sql)
        self.assertIn("create or replace function public.guard_curator_verified()", sql)
        self.assertIn("create trigger trg_skills_guard_curator_verified", sql)
        self.assertIn('create policy "skills_curator_update"', sql)

        # skill_reports constraints & RLS policies
        self.assertIn(
            "reason in ('inaccurate', 'unsafe_or_ymyl', 'spam_or_duplicate', 'broken_steps', 'other')",
            sql,
        )
        self.assertIn("status in ('open', 'reviewing', 'resolved', 'dismissed')", sql)
        for policy_name in (
            "skill_reports_insert_own",
            "skill_reports_select_own",
            "skill_reports_curator_select",
            "skill_reports_curator_update",
        ):
            self.assertIn(f'create policy "{policy_name}"', sql)

        # Standalone patch has been folded cleanly into supabase/schema.sql
        self.assertFalse((REPO_ROOT / "supabase" / "guardrails_patch.sql").exists())

    def test_env_example_contains_supabase_keys(self) -> None:
        self.assertTrue(ENV_EXAMPLE_PATH.is_file(), f"Missing {ENV_EXAMPLE_PATH}")
        text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
        self.assertTrue(re.search(r"^SUPABASE_URL=", text, flags=re.MULTILINE))
        self.assertTrue(re.search(r"^SUPABASE_ANON_KEY=", text, flags=re.MULTILINE))


if __name__ == "__main__":
    unittest.main()
